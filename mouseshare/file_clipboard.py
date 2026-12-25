"""On-demand file clipboard. A local paste intent authorizes exactly one transfer."""
import os
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication

from .clipboard import wayland_session
from .config import data_dir
from .drag_diag import log
from .engine import peer_id, supports
from .i18n import exception_text, tr
from .paste_target import (activate_window_at_cursor, deliver_to_desktop,
                           deliver_to_folder, finder_paste_pending,
                           paste_files_at_cursor, raise_finder_window)

# 按需粘贴的文件先落在隐藏中转目录，粘贴后立即清理，避免污染可见接收目录，
# 也避免下一次粘贴因同名文件残留被自动加上（1）。
STAGING_TTL = 20.0
# 注入系统粘贴键后给资源管理器留出的读取窗口，随后强制清空中转目录。
PASTE_CLEANUP_MS = 2500


def staging_dir(base=None):
    path = Path(base) / 'paste-staging' if base is not None else data_dir() / 'paste-staging'
    path.mkdir(parents=True, exist_ok=True)
    if os.name != 'nt':
        path.chmod(0o700)
    return path


class FileClipboard(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.engine, self.backend = window.engine, window.backend
        self.sync, self.service = window.clipboard_sync, window.sharing
        self.local = None
        self.offers, self.pending, self.staged = {}, {}, {}
        self._staged_sequence = None
        self.lock = threading.RLock()
        self.copy_wait = None
        self.ready_sent = None
        self.sync.files_handler = self.offer_files
        self.sync.on_content = self.content_changed
        self.service.authorize_request = self.claim
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def allowed(self):
        return (self.service.enabled('files') and self.service.enabled('clipboard')
                and self.window.settings.get('clipboard_files', True))

    def sessions(self):
        return [s for s in list(self.window.network.sessions.values()) if s.connected and supports(s, 'file-offer-v1')]

    def send(self, session, message):
        if session and session.connected and supports(session, 'file-offer-v1'):
            return session.send(message)
        return False

    def clear_local(self, sessions=None):
        if self.local:
            for session in (self.sessions() if sessions is None else sessions):
                self.send(session, dict(type='file_clear', offer=self.local['id']))
        self.local = None

    def content_changed(self, paths, sequence):
        # An OLE drag ending changes the local clipboard (CF_HDROP / Qt mime)
        # right after the source published its targeted drag offer. That change
        # has nothing to do with the offer and must not retract it.
        if not (self.local or {}).get('drag'):
            self.clear_local()
        for offer in self.offers.values():
            offer['eligible'] = False

    def offer_files(self, paths, sessions=None, *, drag=False):
        """Publish paths as an on-demand offer and return its id.

        ``sessions`` narrows the offer to one peer for a cross-screen drag. A
        broadcast offer on a hub with several peers leaves stale offers in the
        receiver's table, so the drop must name the exact offer it consumes.
        ``drag`` pins the offer against clipboard-sequence churn caused by the
        native OLE drag loop finishing on the source machine.
        """
        if not self.allowed():
            return ''
        paths = [str(Path(p).absolute()) for p in paths]
        if not paths or len(paths) > 4096:
            raise ValueError(tr('每次最多复制 4096 个文件或文件夹'))
        names = [Path(p).name for p in paths[:12]]
        if any(not name or len(name) > 255 or any(ord(c) < 32 for c in name) for name in names):
            raise ValueError(tr('文件名无法共享'))
        peers = self.sessions() if sessions is None else [s for s in sessions if s is not None]
        self.clear_local(peers)
        self.local = dict(id=uuid.uuid4().hex, paths=paths, sequence=self.sync.sequence(),
                          names=names, drag=drag)
        self.sync.last_sequence = self.sync.sequence_provider()
        self.sync.active = True
        message = dict(type='file_offer', offer=self.local['id'], count=len(paths), names=names)
        for session in peers:
            self.send(session, message)
        # Older clients retain the explicit receive workflow.
        selected = self.window.network.session
        if sessions is None and selected and selected.connected and not supports(selected, 'file-offer-v1'):
            self.service.send_files(paths, clipboard=True)
        self.sync.status(tr('文件已共享：在目标窗口按 Ctrl+Alt+V 接收并粘贴'))
        self.tick()
        return self.local['id']

    def handle_event(self, event):
        kind = event['type']
        if kind == 'control_message':
            self.receive(event['session'], event['message'])
        elif kind == 'clipboard_action':
            session = event.get('session')
            if session and (self.engine.state != 'receiving' or self.engine.session is not session
                            or event.get('flow') != self.engine.flow):
                return
            if session is None and self.engine.state not in {'local', 'receiving'}:
                return
            self.action(event['action'])
        elif kind == 'peer_connected':
            self.send(event['session'], dict(type='paste_ready', ready=bool(self.ready_sent)))

    def receive(self, session, message):
        kind, key = message['type'], peer_id(session)
        if kind == 'file_clear':
            if self.offers.get(key, {}).get('id') == message['offer']:
                self.offers.pop(key, None)
        elif kind == 'file_offer':
            ok = self.allowed()
            log('recv file_offer', peer=key, offer=message['offer'],
                count=message.get('count'), allowed=ok,
                offers=list(self.offers))
            if ok:
                self.offers[key] = dict(id=message['offer'], names=message['names'], stamp=time.monotonic(),
                                        eligible=True, sequence=self.sync.sequence(), session=session)
                self.sync.status(tr('{p0} 已复制 {p1} 项；在目标窗口按共享粘贴键', p0=session.peer_name, p1=message['count']))
        elif kind == 'file_request':
            current = self.local
            reason = ('not_allowed' if not self.allowed() else 'no_local' if not current
                      else 'offer_mismatch' if current['id'] != message['offer']
                      else 'sequence_changed' if (not current.get('drag')
                                                   and current['sequence'] != self.sync.sequence()) else '')
            if reason:
                log('file_request refused', peer=key, offer=message['offer'], reason=reason,
                    local=(current or {}).get('id', ''), sequence=self.sync.sequence())
                self.send(session, dict(type='file_error', request=message['request'], message=tr('源剪贴板已变化，请重新复制')))
                return
            log('file_request accepted', peer=key, offer=message['offer'])
            try:
                self.service.send_files(current['paths'], clipboard=True, peer_id=key,
                                        request=message['request'], offer=message['offer'])
            except (ValueError, OSError) as exc:
                self.send(session, dict(type='file_error', request=message['request'], message=exception_text(exc)[:160]))
        elif kind == 'file_error':
            with self.lock:
                pending = self.pending.get(message['request'])
                if pending and pending['peer'] == key:
                    self.pending.pop(message['request'])
                    self.sync.status(message['message'])
        self.tick()

    def choose_offer(self, native=False, *, offer=None, session=None):
        values = [value for key, value in self.offers.items()
                  if self.window.network.peer_session(key) is value['session']
                  and (session is None or value['session'] is session)
                  and (offer is None or value['id'] == offer)
                  and (not native or value['eligible'] and value['sequence'] == self.sync.sequence())]
        return max(values, key=lambda o: o['stamp'], default=None)

    def context(self):
        return self.engine.state, self.engine.flow, peer_id(self.engine.session)

    def snapshot(self):
        return dict(focus=self.backend.focus_token(), activity=self.engine.activity_counter,
                    sequence=self.sync.sequence(), context=self.context())

    def unchanged(self, pending):
        return (self.allowed() and self.backend.desktop_active() and not wayland_session()
                and pending['focus'] is not None and QApplication.activeWindow() is None
                and pending['focus'] == self.backend.focus_token()
                and pending['activity'] == self.engine.activity_counter
                and pending['sequence'] == self.sync.sequence() and pending['context'] == self.context())

    def action(self, action, destination=None, *, offer=None, session=None, drop=None):
        """Paste, optionally bound to an exact offer/source session (DragKey).

        ``drop`` is the release-instant target snapshot from CrossScreenDrop;
        it lets the bytes land at the folder that was under the pointer instead
        of re-reading the pointer seconds later.
        """
        if not self.allowed():
            log('action refused', reason='not_allowed', action=action, peer=peer_id(session))
            return
        if destination is not None:
            destination = Path(destination).resolve(strict=True)
            if not destination.is_dir():
                raise ValueError(tr('请选择现有的本地文件夹'))
        if action == 'copy':
            if QApplication.activeWindow() is not None or not self.backend.ready() or wayland_session():
                self.sync.send_current()
                return
            before = self.sync.sequence()
            self.backend.clipboard_shortcut('copy')
            self.copy_wait = (before, time.monotonic()+1.5, self.backend.focus_token())
            return
        chosen = self.choose_offer(offer=offer or None, session=session)
        if chosen is None and session is not None:
            # An older peer may not send the offer id; at least keep the claim
            # on the machine that actually announced the drag.
            chosen = self.choose_offer(session=session)
        log('choose_offer', action=action, requested=offer, session=peer_id(session),
            chosen=(chosen or {}).get('id', ''), offers={k: v['id'] for k, v in self.offers.items()},
            drop=drop)
        offer = chosen
        if not offer:
            log('no offer to claim', action=action, session=peer_id(session))
            if drop is not None:
                self.sync.status(tr('跨屏拖拽未收到文件 offer：请确认源端已开启「共享文件剪贴板」'))
                return
            if destination is not None:
                self.sync.status(tr('请先在另一台电脑复制文件'))
                return
            # Preserve native text/file paste when no remote file offer exists.
            if self.backend.ready() and not wayland_session() and QApplication.activeWindow() is None:
                self.backend.clipboard_shortcut('paste')
            else:
                self.sync.status(tr('请先在另一台电脑复制文件'))
            return
        token = uuid.uuid4().hex
        with self.lock:
            if len(self.pending) >= 2:
                self.sync.status(tr('已有文件正在粘贴，请等待传输完成'))
                return
            self.pending[token] = dict(self.snapshot(), peer=peer_id(offer['session']), offer=offer['id'],
                                       claimed=False, deadline=time.monotonic()+1800,
                                       destination=str(destination) if destination else '',
                                       drop=drop)
        log('file_request sent', request=token, peer=peer_id(offer['session']),
            offer=offer['id'], target=drop)
        if not self.send(offer['session'], dict(type='file_request', offer=offer['id'], request=token)):
            with self.lock:
                self.pending.pop(token, None)
            self.sync.status(tr('目标电脑已断开，请重新连接'))
        else:
            self.sync.status(tr('正在接收文件副本…') if destination
                             else tr('正在取回文件；保持目标窗口即可自动粘贴'))

    def claim(self, peer, offer, request):
        # Called by a data-channel worker; no GUI or native clipboard API here.
        with self.lock:
            pending = self.pending.get(request)
            if (not pending or pending['peer'] != peer or pending['offer'] != offer
                    or pending['claimed'] or pending['deadline'] < time.monotonic()):
                return False
            pending['claimed'] = True
            if pending.get('destination'):
                return dict(destination=pending['destination'], max_bytes=100*1024**3)
            # 每次粘贴都从干净的中转目录开始：上一次没粘贴成功留下的同名
            # 文件会让接收端把新文件改名成 xxx（1）。清理在 worker 线程里
            # 只做磁盘操作，不触碰 GUI 剪贴板。
            self._reset_staging()
            return dict(destination=str(staging_dir(self.window.settings.directory)), max_bytes=100*1024**3)

    def transfer(self, event):
        token = event.get('request')
        if token and event['direction'] == 'send' and event['status'] in {'error', 'cancelled', 'rejected'}:
            self.send(self.window.network.peer_session(event.get('peer')),
                      dict(type='file_error', request=token, message=event.get('detail', tr('文件传输未完成'))[:160]))
            return
        if not token or event['direction'] != 'receive' or event['status'] not in {'complete', 'error', 'cancelled', 'rejected'}:
            return
        with self.lock:
            pending = self.pending.get(token)
            if not pending or pending['peer'] != event.get('peer') or pending['offer'] != event.get('offer'):
                log('transfer pending mismatch', request=token, status=event['status'],
                    peer=event.get('peer'), offer=event.get('offer'),
                    pending=bool(pending),
                    expected_peer=(pending or {}).get('peer', ''),
                    expected_offer=(pending or {}).get('offer', ''),
                    pending_keys=list(self.pending))
                return
            self.pending.pop(token)
        log('transfer event', request=token, status=event['status'],
            peer=event.get('peer'), offer=event.get('offer'),
            paths=len(event['paths']), drop=pending.get('drop'))
        if event['status'] != 'complete':
            self.sync.status(tr('文件粘贴未完成：') + event['detail'])
            return
        if pending.get('destination'):
            self.sync.status(tr('文件已接收到所选文件夹'))
            return
        # 落地在隐藏中转目录，无论能否自动粘贴都登记清理。
        self._stage_paths(event['paths'])
        def cleanup():
            self._cleanup_staged(force=True, ignore_clipboard=True)
            self._staged_sequence = None
        # 跨屏拖拽：落点在松手瞬间已快照，字节到达时（几秒后）指针早已移走、
        # 引擎也可能已退出 receiving，重新解析落点必然指向桌面；而
        # unchanged() 的焦点/活动计数快照在远端持续注入事件时必然失效，
        # 原生粘贴被挡下后只能兜底桌面。这里按快照直接投递。
        drop = pending.get('drop')
        if drop:
            log('drag delivery', target=drop)
            if drop.get('folder'):
                captured = deliver_to_folder(event['paths'], drop['folder'])
                if captured:
                    destination, copied = captured
                    self.sync.status(tr('文件已放到鼠标位置：{p0}（{p1} 项）',
                                       p0=str(destination), p1=len(copied)))
                    log('drag delivered to folder', folder=str(destination), count=len(copied))
                    QTimer.singleShot(PASTE_CLEANUP_MS, cleanup)
                    return
                log('drag folder copy failed', folder=drop['folder'])
            if drop.get('kind') == 'finder_window':
                if raise_finder_window(drop):
                    self.sync.copy_files(event['paths'])
                    self._staged_sequence = self.sync.sequence()
                    def finder_paste():
                        self.backend.clipboard_shortcut('paste')
                        self.sync.status(tr('文件已送到访达窗口'))
                    log('drag finder paste armed')
                    QTimer.singleShot(150, finder_paste)
                    QTimer.singleShot(PASTE_CLEANUP_MS, cleanup)
                    return
                log('drag finder window unavailable', target=drop)
                fallback = deliver_to_desktop(event['paths'])
                if fallback:
                    self.sync.status(tr('文件已放到桌面（访达窗口未就绪）'))
                    QTimer.singleShot(PASTE_CLEANUP_MS, cleanup)
                    return
            # A non-folder application window still wants the native paste, but
            # without the focus/activity snapshot veto that a remote pointer
            # always trips after the transfer has taken a few seconds.
            activate_window_at_cursor()
            self.sync.copy_files(event['paths'])
            self._staged_sequence = self.sync.sequence()
            def forced_paste():
                self.backend.clipboard_shortcut('paste')
                self.sync.status(tr('文件已送到目标窗口'))
            log('drag forced native paste')
            QTimer.singleShot(150, forced_paste)
            QTimer.singleShot(PASTE_CLEANUP_MS, cleanup)
            return
        # 系统粘贴键只送进前台窗口；指针由另一台电脑驱动时前台窗口往往不是
        # 鼠标落点（桌面/资源管理器常被 MouseShare 或其他窗口盖住），此前就
        # 会「文件进了 paste-staging 又消失，桌面上什么都没有」。能解析出
        # 落点文件夹时直接把文件复制过去，完全绕开前台焦点与合成按键。
        placed = None
        try:
            placed = paste_files_at_cursor(event['paths'])
        except (OSError, ValueError):
            placed = None
        if placed is not None:
            destination, copied = placed
            self.sync.status(tr('文件已放到鼠标位置：{p0}（{p1} 项）',
                               p0=str(destination), p1=len(copied)))
            QTimer.singleShot(PASTE_CLEANUP_MS, cleanup)
            return
        if not self.unchanged(pending):
            self.sync.status(tr('文件已接收；窗口或操作已变化，可在目标窗口手动粘贴'))
            QTimer.singleShot(PASTE_CLEANUP_MS, cleanup)
            return
        # 系统粘贴键只会送到前台窗口。指针由另一台电脑驱动时，前台窗口
        # 常常不是鼠标落点的那个窗口，先把落点窗口激活，粘贴才会按预期
        # 落进对应的资源管理器／应用；激活本身会改变焦点令牌，需同步快照。
        if activate_window_at_cursor():
            pending['focus'] = self.backend.focus_token()
            if sys.platform == 'darwin':
                # Raising a Finder window is asynchronous; sample the settled
                # focus token before the 100 ms paste hop checks it.
                QTimer.singleShot(40, lambda: pending.update(focus=self.backend.focus_token()))
        self.sync.copy_files(event['paths'])
        self._staged_sequence = self.sync.sequence()
        pending['sequence'] = self.sync.sequence()
        def paste():
            if self.unchanged(pending):
                self.backend.clipboard_shortcut('paste')
                self.sync.status(tr('文件已送到目标窗口'))
            elif sys.platform == 'darwin' and finder_paste_pending() and deliver_to_desktop(event['paths']):
                # A Finder folder window asked for its own paste; if the
                # synthetic chord was vetoed, never lose the received files.
                self.sync.status(tr('文件已放到桌面（目标窗口未接受粘贴）'))
            else:
                self.sync.status(tr('文件已复制到剪贴板，可在目标窗口手动粘贴'))
        QTimer.singleShot(100, paste)
        QTimer.singleShot(PASTE_CLEANUP_MS, cleanup)

    def _reset_staging(self):
        self._staged_sequence = None
        self._cleanup_staged(force=True, ignore_clipboard=True)

    def _staging_root(self):
        return staging_dir(self.window.settings.directory).resolve()

    def _stage_paths(self, paths):
        root = self._staging_root()
        deadline = time.monotonic() + STAGING_TTL
        with self.lock:
            for raw in paths:
                try:
                    path = Path(raw).resolve()
                    if path.is_relative_to(root):
                        self.staged[str(path)] = deadline
                except OSError:
                    continue

    def _clipboard_files(self):
        try:
            mime = QApplication.clipboard().mimeData()
            if mime is not None and mime.hasUrls():
                return {str(Path(u.toLocalFile()).resolve()) for u in mime.urls() if u.isLocalFile()}
        except OSError:
            pass
        return set()

    def _cleanup_staged(self, now=None, force=False, ignore_clipboard=False):
        now = time.monotonic() if now is None else now
        active = set() if ignore_clipboard else self._clipboard_files()
        with self.lock:
            expired = [p for p, deadline in self.staged.items()
                       if p not in active and (force or deadline <= now)]
            for p in expired:
                self.staged.pop(p, None)
        if not expired:
            return
        root = self._staging_root()
        for raw in expired:
            try:
                path = Path(raw).resolve()
                if not path.is_relative_to(root):
                    continue
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                continue

    def tick(self):
        now = time.monotonic()
        if self.local and ((not self.local.get('drag') and self.local['sequence'] != self.sync.sequence())
                          or not self.allowed()):
            self.clear_local()
        if self.copy_wait:
            sequence, deadline, focus = self.copy_wait
            if focus != self.backend.focus_token() or now > deadline:
                self.copy_wait = None
            elif sequence != self.sync.sequence():
                self.copy_wait = None
                self.sync.send_current()
        with self.lock:
            for key in [k for k, p in self.pending.items() if p['deadline'] < now]:
                self.pending.pop(key)
            for key in [k for k, p in self.pending.items() if self.window.network.peer_session(p['peer']) is None]:
                self.pending.pop(key)
        if (self.staged and self._staged_sequence is not None
                and self.sync.sequence() != self._staged_sequence):
            # 用户已另复制了别的内容：旧中转文件不再被剪贴板引用，立刻清理。
            self._cleanup_staged(force=True)
            self._staged_sequence = None
        self._cleanup_staged(now)
        enabled = (self.allowed() and self.engine.available and self.engine.state in {'local', 'sending', 'receiving'}
                   and not getattr(self.backend, 'shortcut_grab_error', False))
        self.backend.sharing_shortcuts_enabled = bool(enabled)
        ready = bool(enabled and self.choose_offer(native=True) and self.window.settings.get('native_file_paste', True))
        local_ready = ready and self.engine.state in {'local', 'receiving'}
        remote_ready = (enabled and self.engine.state == 'sending' and self.window.settings.get('native_file_paste', True)
                        and self.engine.paste_ready.get(peer_id(self.engine.session), False))
        self.backend.native_file_paste_ready = bool(local_ready or remote_ready)
        if self.ready_sent != ready:
            self.ready_sent = ready
            for session in self.sessions():
                self.send(session, dict(type='paste_ready', ready=ready))

    def stop(self):
        self.timer.stop()
        self.clear_local()
        self.backend.native_file_paste_ready = self.backend.sharing_shortcuts_enabled = False
        with self.lock:
            self.pending.clear()
        self._cleanup_staged(force=True, ignore_clipboard=True)
