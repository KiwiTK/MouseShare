"""Receiver half of cross-screen drag & drop.

Mirrors oink's DndPreview / DndSourceButton / PrepareDrop sequence: the source
announces the drag on entry (so this display keeps showing a drag), then sends
an explicit button-release frame. Only then do we request the bytes through
the on-demand file clipboard and paste them at the current pointer position.

The drop also carries the exact offer id (oink's DragKey). A hub with several
peers keeps several live file offers; choosing "the newest" used to claim an
offer made by a *different* machine, so the drop never requested any bytes
from the machine being dragged from.

The pointer's drop target is captured here, at the release instant, and travels
with the transfer: resolving it seconds later when the bytes arrive points at
wherever the injected cursor has moved to by then, which is why Finder folder
windows kept resolving to the desktop.
"""
from PySide6.QtCore import QObject, QTimer

from .drag_diag import log
from .drag_preview import DragPreview
from .engine import peer_id
from .i18n import tr
from .paste_target import capture_drop_target


class CrossScreenDrop(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.preview = DragPreview()
        self.delivered = False
        self.awaiting_local_release = False
        self.source = None
        self.offer = ''
        self.token = ''
        self.drop = None

    def handle_event(self, event):
        if event.get('type') == 'local_button_up':
            # A drag that crossed out of a receiving peer comes home with the
            # controlling machine's pointer; its physical release is the drop.
            if self.awaiting_local_release and not self.delivered:
                self._notify_remote_end()
                self._dispatch()
            return
        if event.get('type') != 'control_message':
            return
        message = event.get('message') or {}
        kind = message.get('type')
        session = event.get('session')
        source = peer_id(session)
        if kind == 'drag_enter':
            self.delivered = False
            self.awaiting_local_release = bool(message.get('external'))
            self.source = session
            self.offer = message.get('offer') or ''
            self.drop = None
            self.token = message.get('drop') or ''
            self.preview.show_files(message.get('names') or [], message.get('count') or 0)
            log('recv drag_enter', peer=source, drop=self.token,
                names=message.get('names'), count=message.get('count'),
                external=self.awaiting_local_release, offer=self.offer)
            self._status(tr('文件正拖入本机，松手即放到鼠标位置'))
            return
        if kind == 'drag_cancel':
            log('recv drag_cancel', peer=source, drop=message.get('drop'))
            self._finish_preview()
            self.awaiting_local_release = False
            self.source, self.offer, self.drop = None, '', None
            return
        if kind == 'drag_drop':
            self.offer = message.get('offer') or ''
            if self.source is None:
                self.source = session
            self.token = message.get('drop') or self.token
            log('recv drag_drop', peer=source, drop=self.token, offer=self.offer,
                count=message.get('count'))
            self._dispatch()
            return
        if kind != 'drag_release':
            return
        if self.source is None:
            self.source = session
        self.token = message.get('drop') or self.token
        log('recv drag_release', peer=source, drop=self.token)
        # drag_drop carries the exact offer id and is sent right after this
        # frame. Waiting one short hop prevents an empty-offer paste on a hub
        # when the two frames land in different GUI event-loop turns.
        QTimer.singleShot(150, self._dispatch)

    def _dispatch(self):
        if self.delivered:
            return
        control = getattr(self.window, 'file_clipboard', None)
        if control is None or not control.allowed():
            log('dispatch refused', reason='file_clipboard_not_allowed',
                control=control is not None, peer=peer_id(self.source))
            self._status(tr('跨屏拖拽不可用：请开启「共享文件」与「共享文件剪贴板」开关'))
            self._finish_preview()
            return
        self.delivered = True
        self.awaiting_local_release = False
        self.drop = capture_drop_target()
        log('dispatch', peer=peer_id(self.source), drop=self.token,
            offer=self.offer, target=self.drop)
        self._finish_preview()
        self._status(tr('收到跨屏拖放，正在取回文件'))
        QTimer.singleShot(60, self._paste)

    def _paste(self):
        control = getattr(self.window, 'file_clipboard', None)
        if control is None:
            return
        log('paste action', peer=peer_id(self.source), offer=self.offer,
            target=self.drop)
        control.action('paste', offer=self.offer or None, session=self.source,
                       drop=self.drop)

    def _notify_remote_end(self):
        """Tell the source machine its OS drag session can be cleaned up."""
        if self.source and self.source.connected and self.token:
            try:
                self.source.send(dict(type='drag_end', drop=self.token))
            except (OSError, ValueError):
                pass

    def _finish_preview(self):
        self.preview.hide_preview()

    def _status(self, text):
        status = getattr(getattr(self.window, 'share_panel', None), 'status', None)
        if status is not None:
            status.setText(text)
