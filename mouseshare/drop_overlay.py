"""Transient desktop file drop: invisible while idle, bound to an authenticated peer."""
import sys
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QPainter
from PySide6.QtWidgets import QApplication

from .backdrop import Backdrop
from .drag_diag import log
from .drop_design import DropVisual
from .engine import native_button_held
from .i18n import exception_text, tr
from .i18n_widgets import QWidget
from .topology import Rect
from .displays import contact_rects

EDGE_WIDTH = 20


def local_files(mime):
    urls = mime.urls() if mime and mime.hasUrls() else []
    if not urls or len(urls) > 4096 or not all(url.isLocalFile() and url.toLocalFile() for url in urls):
        return []
    return [url.toLocalFile() for url in urls]


# Both Windows OLE and macOS NSDraggingSession can hide the left button from
# every out-of-process query while a native file drag is active. Both secondary
# host logs showed physical/qt/native all false shortly after begin_drag, so an
# armed drag gets a short grace window to reach the edge on button state alone.
ARM_HOLD_GRACE = 2.5


def mac_cursor_position():
    """Current OS cursor location, independent of the HID event tap."""
    if sys.platform != 'darwin':
        return None
    try:
        import Quartz as Q
        point = Q.CGEventGetLocation(None)
        return float(point.x), float(point.y)
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None


def win_cursor_position():
    """Current OS cursor location on Windows, independent of raw input."""
    if sys.platform != 'win32':
        return None
    import ctypes
    from ctypes import wintypes
    try:
        # input/windows.py sets user32.GetCursorPos.argtypes to POINTER(wintypes.POINT)
        # process-wide. A locally defined POINT class is a different ctypes type and
        # raises ctypes.ArgumentError (expected LP_POINT instance).
        get_cursor_pos = ctypes.windll.user32.GetCursorPos
        get_cursor_pos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        get_cursor_pos.restype = wintypes.BOOL
        point = wintypes.POINT()
        if get_cursor_pos(ctypes.byref(point)):
            return float(point.x), float(point.y)
    except (AttributeError, OSError, ValueError, TypeError, ImportError,
            ctypes.ArgumentError):
        return None
    return None


def native_cursor_position():
    """Cross-platform cursor sample for a drag that starves the HID tap."""
    pos = mac_cursor_position()
    return pos if pos is not None else win_cursor_position()


def mac_drag_board():
    """NSDragPboard: the authoritative source of what Finder is dragging."""
    if sys.platform != 'darwin':
        return None
    try:
        from AppKit import NSPasteboard, NSPasteboardNameDrag
        return NSPasteboard.pasteboardWithName_(NSPasteboardNameDrag)
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None


def mac_drag_paths(board=None):
    """Files on the macOS drag pasteboard while Finder owns a native drag.

    Qt's edge sensors are the normal arming path, but a Tool window that never
    receives dragEnterEvent leaves ``cross_drag_armed()`` false forever, so the
    engine vetoes any held-button crossing (``cross-blocked buttons=[1]``).
    ``changeCount`` distinguishes a fresh drag from stale pasteboard content.
    """
    board = board if board is not None else mac_drag_board()
    if board is None:
        return []
    try:
        from AppKit import NSFilenamesPboardType
        paths = board.propertyListForType_(NSFilenamesPboardType)
        result = [str(p) for p in (paths or []) if isinstance(p, str) and Path(p).exists()]
        return result[:4096]
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return []


def mac_drag_alive(change=None):
    """Whether NSDragPboard still carries the same in-flight Finder drag.

    During an NSDraggingSession macOS stops reporting the left button to every
    out-of-process query (HIDSystemState, CombinedSessionState and NSEvent), so
    button state is not a usable "still dragging" signal. The drag pasteboard
    keeps the same changeCount and file list for the whole session; it changes
    only when the user drops or cancels the drag.
    """
    if change is None:
        return False
    board = mac_drag_board()
    if board is None:
        return False
    try:
        current = getattr(board, 'changeCount', None)
        return callable(current) and current() == change and bool(mac_drag_paths(board))
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return False


def edge_regions(layout, local_id, bounds, peers, legacy_side='right', selected='', *, desktop_bounds=None):
    """Map physical monitor contacts to Qt edge strips on the current display."""
    left, top, width, height = bounds.x(), bounds.y(), bounds.width(), bounds.height()
    result = []
    nodes = layout.get('nodes', {}) if layout and layout.get('enabled') else {}
    if local_id not in nodes:
        peers = {selected: peers[selected]} if selected in peers else {}
        nodes = {}
    if not nodes and desktop_bounds is not None:
        def edge(rect):
            return {'left': rect.left(), 'right': rect.right(),
                    'top': rect.top(), 'bottom': rect.bottom()}[legacy_side]
        if edge(bounds) != edge(desktop_bounds):
            return []
    a = Rect.parse(nodes[local_id]) if nodes else None
    if a and desktop_bounds is not None:
        d = desktop_bounds
        a = Rect(a.x+(bounds.x()-d.x())*a.w/d.width(), a.y+(bounds.y()-d.y())*a.h/d.height(),
                 bounds.width()*a.w/d.width(), bounds.height()*a.h/d.height())
    contacts = []
    for key in peers:
        if nodes and key not in nodes:
            continue
        if nodes:
            screen = getattr(peers[key], 'peer_screen', {}) or dict(w=1920, h=1080)
            rects = contact_rects(key, nodes[key], screen, layout.get('monitors'))
            contacts.extend((key, Rect(**r)) for r in rects)
        else:
            contacts.append((key, None))
    for key, b in contacts:
        for side in ('left', 'right', 'top', 'bottom') if nodes else (legacy_side,):
            vertical = side in {'left', 'right'}
            if nodes:
                distance = {'left': abs(a.x-b.x-b.w), 'right': abs(a.x+a.w-b.x),
                            'top': abs(a.y-b.y-b.h), 'bottom': abs(a.y+a.h-b.y)}[side]
                start, end = ((max(a.y, b.y), min(a.y+a.h, b.y+b.h)) if vertical
                              else (max(a.x, b.x), min(a.x+a.w, b.x+b.w)))
                if distance > 1 or end-start < 8:
                    continue
                offset, span = ((a.y, a.h) if vertical else (a.x, a.w))
                start, end = (start-offset)/span, (end-offset)/span
            else:
                start, end = 0, 1
            if vertical:
                lo, hi = round(start*height), round(end*height)
                geometry = QRect(left if side == 'left' else left+width-EDGE_WIDTH,
                                 top+lo, EDGE_WIDTH, max(1, hi-lo))
            else:
                lo, hi = round(start*width), round(end*width)
                geometry = QRect(left+lo, top if side == 'top' else top+height-EDGE_WIDTH,
                                 max(1, hi-lo), EDGE_WIDTH)
            result.append((key, side, geometry))
    return result


def hint_geometry(bounds, side, anchor=None):
    """A stationary drop target attached to one edge, close to the entry point."""
    if side not in {'left', 'right', 'top', 'bottom'} or not bounds.isValid():
        raise ValueError('Invalid edge hint geometry')
    point = anchor if anchor is not None else bounds.center()
    if side in {'left', 'right'}:
        width = min(212, max(176, round(bounds.width()*.16)), bounds.width()//4)
        height = min(288, bounds.height()//2)
        x = bounds.x() if side == 'left' else bounds.x()+bounds.width()-width
        y = max(bounds.y(), min(point.y()-height//2, bounds.y()+bounds.height()-height))
    else:
        width = min(448, bounds.width()-32)
        height = min(136, max(112, round(bounds.height()*.17)), bounds.height()//4)
        x = max(bounds.x(), min(point.x()-width//2, bounds.x()+bounds.width()-width))
        y = bounds.y() if side == 'top' else bounds.y()+bounds.height()-height
    return QRect(x, y, width, height)


FLAGS = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)


class EdgeSensor(QWidget):
    def __init__(self, owner, session, side, geometry):
        super().__init__(None, FLAGS)
        self.owner, self.session, self.side = owner, session, side
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle(tr('MouseShare 拖放感应区'))
        self.setAcceptDrops(True)
        self.setGeometry(geometry)

    def paintEvent(self, event):
        # Nonzero alpha is required for Windows OLE hit testing. This window is
        # only visible while the physical left mouse button is held.
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        paths = local_files(mime)
        log('sensor dragEnter', peer=getattr(self.session, 'peer_id', '')[:8],
            side=self.side, urls=len(paths), has_urls=bool(mime and mime.hasUrls()),
            formats=list(mime.formats())[:12] if mime else [],
            cross_screen=self.owner.cross_screen_mode())
        if paths and self.owner.cross_screen_mode():
            accepted = self.owner.begin_drag(self.session, paths)
        elif paths:
            accepted = self.owner.begin(self.session, paths, self.side,
                                        self.mapToGlobal(event.position().toPoint()))
        else:
            accepted = False
        log('sensor dragEnter result', accepted=bool(accepted), urls=len(paths))
        if accepted:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if local_files(event.mimeData()) and self.owner.session is self.session and self.owner.active:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = local_files(event.mimeData())
        if paths and self.owner.submit(self.session, paths):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()


class DropSurface(QWidget):
    def __init__(self, owner):
        super().__init__(None, FLAGS)
        self.owner = owner
        self.setWindowTitle(tr('MouseShare · 文件投递'))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAcceptDrops(True)
        self.visual = DropVisual(self)
        self.visual.dismissed.connect(owner.cancel)
        self.backdrop = Backdrop(self)

    def resizeEvent(self, event):
        self.visual.setGeometry(self.rect())
        super().resizeEvent(event)

    def present(self, geometry):
        self.setGeometry(geometry)
        self.visual.setGeometry(self.rect())
        if not self.isVisible():
            self.visual.set_blur_available(False)
            self.show()
            self.visual.set_blur_available(self.backdrop.show())
        self.raise_()

    def dismiss(self):
        self.backdrop.close()
        self.hide()

    def dragEnterEvent(self, event):
        paths = local_files(event.mimeData())
        if not self.owner.previewing and paths and self.owner.valid_session(self.owner.session):
            self.owner.describe(paths)
            self.owner.enter_generation += 1
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if not self.owner.previewing and local_files(event.mimeData()) and self.owner.valid_session(self.owner.session):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.owner.leaving()
        event.accept()

    def dropEvent(self, event):
        paths = local_files(event.mimeData())
        if self.visual.close_button.geometry().contains(event.position().toPoint()):
            self.owner.cancel()
            event.ignore()
            return
        if not self.owner.previewing and paths and self.owner.submit(self.owner.session, paths):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            self.owner.cancel()
            event.ignore()

    def mousePressEvent(self, event):
        if self.owner.previewing:
            self.owner.cancel()
        event.accept()

    def closeEvent(self, event):
        self.backdrop.close()
        super().closeEvent(event)


class EdgePortal(QObject):
    """No idle hint/window; arm native file-drag targets only while dragging."""
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.sensors = []
        self.routes_key = None
        self.surface = DropSurface(self)
        self.active = self.previewing = self.submitted = self.closed = False
        self.session = None
        self.drag_paths, self.drag_peer = None, ''
        self.control_context = None
        self.enter_generation = 0
        self.released_at = None
        self._handoff_notified = False
        # One protocol-level drag identity, mirroring oink's DragKey/DndEnter.
        self.drag_token = ''
        self.drag_entered = False
        self._crossed_at = 0.0
        self._native_drag_generation = None
        self._native_cursor = None
        self._armed_at = 0.0
        # Set when a drag armed on a receiving machine has crossed back to the
        # controlling peer. That peer's physical button-up (not our button
        # state) ends the drag; meanwhile keep the armed paths alive.
        self._awaiting_remote_release = False
        self._crossed_out_at = 0.0
        self.cooldown = 0
        self.preview_deadline = 0
        self.timer = QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        QApplication.instance().installEventFilter(self)

    def cross_screen_mode(self):
        # 旧的「拖到边缘显示投递提示」是显式可选开关；默认走 oink 式的跨屏直接拖放。
        return (self.window.settings.get('cross_screen_drag', True)
                and not self.window.settings.get('edge_drop', False))

    def _crossed(self):
        engine = self.window.engine
        # 'pending' is already a committed handoff (begin() sent 'enter' and
        # set engine.session); waiting for 'sending' meant a drag released
        # during a slow handshake was silently cancelled.
        return (engine.state in {'pending', 'sending'} and self.session is not None
                and engine.session is self.session and self.session.connected)

    def _in_handoff(self):
        """A native file drag that has already started crossing to the peer.

        The engine goes local -> pending -> sending, which changes both its
        flow token and its eligible() answer. Those checks exist to cancel an
        idle hover, not an in-flight handoff; applying them here used to delete
        the drag paths the instant the pointer crossed, so nothing was ever
        delivered on release.
        """
        return bool(self.active and self.drag_paths
                    and self.window.engine.state in {'pending', 'sending'})

    def handle_event(self, event):
        """Explicit physical button-up forwarded by Engine.physical().

        oink sends DndSourceButton with disposition Released instead of polling
        a timer. QApplication.mouseButtons() is useless here: Windows OLE owns
        the drag loop, so Qt never clears the left button until the drag ends,
        which is exactly what kept the drop from ever being delivered.
        """
        message = event.get('message') or {}
        if message.get('type') == 'drag_end' and self._awaiting_remote_release:
            # The controller has delivered (or dismissed) the drag; our OS
            # drag session was already ended by Engine.release() -> release_all().
            log('source drag_end', drop=message.get('drop'))
            self._awaiting_remote_release = False
            self.cancel()
            return
        if event.get('type') == 'drag_crossed_out':
            self.publish_cross_drag()
            return
        if event.get('type') != 'drag_release':
            return
        log('source button release', active=self.active, handoff=self._in_handoff(),
            submitted=self.submitted, state=self.window.engine.state,
            peer=getattr(self.session, 'peer_id', ''))
        if self._in_handoff() and not self.submitted:
            self.finish_local_drag()
            self.deliver_cross_screen()
        elif self._in_handoff():
            log('source release ignored', reason='already submitted')
        else:
            log('source release ignored', reason='not in handoff')

    def announce_drag(self):
        """DndPreview/DndEnter: let the peer show the drag while it is in flight."""
        if self.drag_entered or not self.session or not self.session.connected:
            return
        self.drag_entered = True
        self._crossed_at = time.monotonic()
        names = [Path(p).name for p in self.drag_paths[:12]]
        try:
            self.session.send(dict(type='drag_enter', drop=self.drag_token,
                                   count=len(self.drag_paths), names=names))
            log('source drag_enter', peer=getattr(self.session, 'peer_id', ''),
                drop=self.drag_token, count=len(self.drag_paths), names=names)
        except (OSError, ValueError) as exc:
            log('source drag_enter failed', error=repr(exc))

    def publish_cross_drag(self):
        """Hand an armed drag from a receiving machine to its controller.

        Here the local machine was receiving input: the controller injected
        button 1 to start our native drag, and now its own physical pointer has
        crossed back onto the controller's screen. Engine.release() has already
        sent us 'release' and ended our OS drag session; the controller's
        physical button-up is the only remaining release signal. Publish the
        offer now and announce an external drag so the controller shows the
        preview and delivers at its own pointer when the user lets go.
        """
        if not self.active or not self.drag_paths or not self.session or not self.session.connected:
            return
        self._awaiting_remote_release = True
        self._crossed_out_at = time.monotonic()
        offer_id = ''
        control = getattr(self.window, 'file_clipboard', None)
        if control and control.allowed():
            try:
                offer_id = control.offer_files(self.drag_paths, sessions=[self.session], drag=True)
            except (OSError, ValueError) as exc:
                log('source external offer failed', error=repr(exc))
        names = [Path(p).name for p in self.drag_paths[:12]]
        message = dict(type='drag_enter', drop=self.drag_token,
                       count=len(self.drag_paths), names=names, external=True)
        if offer_id:
            message['offer'] = offer_id
        try:
            self.session.send(message)
            log('source drag_enter external', peer=self.session.peer_id,
                drop=self.drag_token, count=len(self.drag_paths), offer=offer_id, names=names)
        except (OSError, ValueError) as exc:
            log('source drag_enter external failed', error=repr(exc))

    def cancel_drag(self):
        if self.drag_entered and self.session and self.session.connected:
            try:
                self.session.send(dict(type='drag_cancel', drop=self.drag_token))
            except (OSError, ValueError):
                pass
        self.drag_entered = False

    def begin_drag(self, session, paths):
        """Arm a native drag; the handoff to the peer is the drop, not an edge hint."""
        if self.previewing or self.active or time.monotonic() < self.cooldown or not self.valid_session(session):
            log('begin_drag refused', peer=getattr(session, 'peer_id', '')[:8],
                previewing=self.previewing, active=self.active,
                cooldown=round(self.cooldown-time.monotonic(), 2),
                valid_session=bool(self.valid_session(session)),
                eligible=bool(self.eligible()), state=self.window.engine.state,
                ui_state=self.window.ui_state.get('state'))
            return False
        self.active, self.session, self.submitted = True, session, False
        self.control_context = self.context()
        self.drag_paths, self.drag_peer = paths, session.peer_id
        self.drag_token = uuid.uuid4().hex
        self.drag_entered = False
        self.enter_generation += 1
        self.released_at = None
        self._native_cursor = None
        self._armed_at = time.monotonic()
        self.hide_sensors()
        status = getattr(getattr(self.window, 'share_panel', None), 'status', None)
        if status is not None:
            status.setText(tr('跨屏拖拽已就绪，拖进 {p0} 后松手', p0=session.peer_name))
        log('source begin_drag', peer=session.peer_id, drop=self.drag_token,
            count=len(paths), state=self.window.engine.state)
        return True

    def cross_drag_armed(self):
        """Engine predicate: a cross-screen file drag may cross while button 1 is held."""
        return bool(self.cross_screen_mode() and self.active and self.drag_paths
                    and not self.submitted and not self.previewing and self.session is not None)

    def finish_local_drag(self):
        """Release the source OS drag once the pointer has dropped on the peer.

        The physical release is captured and forwarded to the other computer, so
        the local drag loop never sees it. A tagged synthetic mouse-up ends it
        without touching the remote pointer.
        """
        backend = getattr(self.window, 'backend', None)
        button = getattr(backend, 'button', None)
        if button is not None:
            try:
                button(1, False)
            except Exception:
                pass

    def deliver_cross_screen(self):
        self.submitted = True
        self.drag_entered = False
        paths, session = self.drag_paths, self.session
        names = [Path(p).name for p in paths[:12]]
        try:
            control = getattr(self.window, 'file_clipboard', None)
            allowed = bool(control and control.allowed())
            log('source deliver', peer=getattr(session, 'peer_id', ''), drop=self.drag_token,
                count=len(paths), allowed=allowed, names=names)
            if control and control.allowed():
                # Reuse the on-demand paste path, but publish the offer as the
                # drag crosses (oink's Announced/Offered) so the receiver can
                # request bytes the instant the button is released. The offer is
                # *targeted*: a hub with several peers otherwise keeps a stale
                # offer from another machine and claims the wrong one.
                offer_id = control.offer_files(paths, sessions=[session], drag=True)
                session.send(dict(type='drag_release', drop=self.drag_token))
                drop = dict(type='drag_drop', drop=self.drag_token,
                            count=len(paths), names=names)
                if offer_id:
                    drop['offer'] = offer_id
                session.send(drop)
                log('source frames sent', peer=getattr(session, 'peer_id', ''),
                    drop=self.drag_token, offer=offer_id)
                self.window.share_panel.status.setText(
                    tr('已拖到 {p0}，正在投放到鼠标位置', p0=session.peer_name))
            else:
                self.window.sharing.send_files(paths, peer_id=session.peer_id)
                self.window.share_panel.status.setText(
                    tr('已拖到 {p0}，文件将存入其接收目录', p0=session.peer_name))
        except (OSError, ValueError) as exc:
            self.window.share_panel.status.setText(exception_text(exc))
        self.cancel()

    def eligible(self):
        state = getattr(self.window, 'ui_state', {})
        return (not self.closed and not self.window.demo
                and (self.cross_screen_mode() or self.window.settings.get('edge_drop', False))
                and self.window.sharing.enabled('files') and state.get('state') in {'local', 'receiving'}
                and self.window.engine.state in {'local', 'receiving'})

    def context(self):
        return self.window.engine.state, getattr(self.window.engine, 'flow', None)

    def valid_session(self, session):
        if not session or not self.eligible():
            return False
        return (session.connected and self.window.network.peer_session(session.peer_id) is session
                and 'sharing-v1' in getattr(session, 'peer_features', [])
                and self.window.engine.availability.get(session.peer_id, False))

    def screen(self):
        return QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()

    def routes(self):
        """Valid peers and their physical edge strips on the current display."""
        screen = self.screen()
        if not screen:
            return {}, []
        peers = {key: session for key, session in list(self.window.network.sessions.items())
                  if self.valid_session(session)}
        layout = self.window.settings.get('desktop_layout', {})
        selected = getattr(self.window.network.session, 'peer_id', '')
        regions = edge_regions(layout, self.window.identity.id, screen.geometry(), peers,
                              self.window.settings.get('side'), selected,
                              desktop_bounds=screen.virtualGeometry())
        return peers, regions

    def arm_from_native_drag(self, regions):
        """Arm from the OS drag pasteboard when Qt's edge sensors never fired.

        On macOS a Finder drag may never deliver dragEnterEvent to our Tool
        strip; then cross_drag_armed() stays false and the engine refuses the
        held-button crossing. NSDragPboard still lists the files, so we can arm
        the same protocol-level drag without relying on Qt hit testing.
        """
        if (self.active or self.previewing or self.submitted or not self.eligible()
                or self.window.engine.state not in {'local', 'receiving'}):
            return False
        board = mac_drag_board()
        if board is None:
            return False
        change_count = getattr(board, 'changeCount', None)
        if not callable(change_count):
            return False
        change = change_count()
        # On a receiving machine the button is injected by the controller and
        # a Finder NSDraggingSession hides it from native_button_held() anyway;
        # injected_buttons is the reliable signal there.
        injected_held = 1 in getattr(self.window.backend, 'injected_buttons', set())
        holding = native_button_held() or injected_held
        if not holding:
            # Baseline for the next press: stale pasteboard content from a
            # previous drag must not arm an unrelated button-held crossing.
            # On a receiving machine the button press arrives as an injected
            # event with an already-bumped drag board, so consuming the current
            # generation here would swallow the real drag before the injected
            # button is observed.
            if self.window.engine.state != 'receiving':
                self._native_drag_generation = change
            return False
        if change is None or self._native_drag_generation == change:
            return False
        paths = mac_drag_paths(board)
        if not paths:
            return False
        keys = {peer for peer, _, _ in regions}
        controller = getattr(self.window.engine, 'session', None)
        selected = getattr(self.window.network.session, 'peer_id', '')
        key = (getattr(controller, 'peer_id', '')
               if self.window.engine.state == 'receiving' and controller else '')
        if key not in keys:
            key = selected if selected in keys else next(iter(keys), '')
        session = self.window.network.peer_session(key)
        if session is None or key not in keys:
            log('native drag arm no target', keys=sorted(k[:8] for k in keys),
                selected=selected[:8], count=len(paths))
            return False
        armed = self.begin_drag(session, paths)
        log('native drag arm', armed=bool(armed), peer=key[:8], count=len(paths),
            regions=len(regions), generation=change)
        if armed:
            self._native_drag_generation = change
        return armed

    def _native_drag_active(self):
        """True while a Finder drag armed from NSDragPboard is still in flight.

        Returns None for drags armed by Qt sensors (Windows OLE, etc.), where
        the drag session has no out-of-process liveness query.
        """
        if self._native_drag_generation is None:
            return None
        return mac_drag_alive(self._native_drag_generation)

    def _drag_session_alive(self, now, held):
        """Whether an armed drag is still active, even when button queries lie.

        NSDragPboard is authoritative on macOS. On both platforms an armed drag
        gets ARM_HOLD_GRACE seconds to reach the edge without a button signal,
        because Finder's NSDraggingSession and Windows' OLE drag loop both take
        ownership of the button and can make all three button sources report
        false while the user is still dragging.
        """
        board = self._native_drag_active()
        if board is not None:
            return board
        return bool(held) or now - getattr(self, '_armed_at', 0.0) < ARM_HOLD_GRACE

    def _pump_native_drag_cursor(self, now):
        """Feed the engine a move sample when a Finder drag hides mouse events.

        NSDraggingSession can keep the HID tap from delivering
        kCGEventLeftMouseDragged while the file is being dragged. The OS cursor
        location is still readable via Quartz, so an armed drag keeps making
        progress toward the edge instead of stalling forever.
        """
        # Platform gating lives in mac_cursor_position(): on non-macOS hosts it
        # returns None, so no synthetic move is ever produced. Keeping the gate
        # there lets the cursor-pump test exercise the real logic everywhere.
        if self.window.engine.state != 'local':
            return
        if now - getattr(self.window.backend, 'last_local', 0.0) < .08:
            return  # the normal HID tap is already feeding samples
        pos = native_cursor_position()
        if pos is None:
            return
        previous = self._native_cursor
        self._native_cursor = pos
        if previous is None:
            return
        dx, dy = pos[0] - previous[0], pos[1] - previous[1]
        if not dx and not dy:
            return
        self.window.engine.physical({'type': 'move', 'x': pos[0], 'y': pos[1],
                                     'dx': dx, 'dy': dy,
                                     '_last_dx': dx, '_last_dy': dy})
        log('native drag cursor sample', x=round(pos[0]), y=round(pos[1]),
            dx=round(dx), dy=round(dy), state=self.window.engine.state)

    def refresh(self):
        if self.closed:
            return
        now = time.monotonic()
        if self.previewing:
            if now >= self.preview_deadline:
                self.cancel()
            return
        # A native OLE file drag owns the button state on Windows: the raw-input
        # backend may report no buttons at all while the left button is held.
        # Qt still knows, so use it too or the edge sensors never appear and
        # the drag can never be armed in the first place.
        physical_held = (1 in self.window.backend.buttons
                         or 1 in getattr(self.window.backend, 'injected_buttons', set()))
        qt_held = bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
        native_held = native_button_held()
        injected_held = 1 in getattr(self.window.backend, 'injected_buttons', set())
        held = physical_held or qt_held or native_held or injected_held
        # 跨屏拖放：拖着文件把指针推过边缘，指针真正进入另一台电脑后继续由
        # 远端驱动；在远端松手时才把文件投递到当时的鼠标位置，不显示边缘提示。
        # 交接期间（pending/sending）跳过下面的 eligible/context 检查，否则
        # 状态一变就会把 drag_paths 清掉，拖拽永远不投递。
        if self._awaiting_remote_release:
            if (now - self._crossed_out_at > 30 or not self.session
                    or not self.session.connected):
                self.cancel()
            return
        if self._in_handoff():
            if not self.session or not self.session.connected:
                self.cancel()
                return
            if self._crossed():
                # The peer now owns the pointer: show its drag preview, exactly
                # like oink's DndPreview on the target display.
                self.announce_drag()
                # Release detection is event-driven (Engine.physical -> auxiliary
                # -> handle_event). Qt's button state is deliberately ignored
                # here: an OLE drag keeps it pressed until the native loop ends.
                # A Finder drag armed from NSDragPboard stays alive until its
                # drag board changes, even though macOS reports no button.
                board_active = self._native_drag_active()
                # Polling is only a fallback for a tap that never forwards the
                # physical button-up. Don't deliver the instant we cross: the
                # user still needs to move to the target folder on the peer.
                # Engine.physical() -> handle_event(drag_release) is the primary
                # release signal and bypasses this grace window completely.
                released = (board_active is False or (
                    board_active is None
                    and not (physical_held or native_button_held())
                    and now - getattr(self, '_armed_at', 0.0) >= ARM_HOLD_GRACE))
                if released:
                    self.finish_local_drag()
                    self.deliver_cross_screen()
                    return
            if not self._handoff_notified:
                self._handoff_notified = True
                status = getattr(getattr(self.window, 'share_panel', None), 'status', None)
                if status is not None:
                    status.setText(tr('已进入 {p0}，松手即投递', p0=self.session.peer_name))
            return
        # An armed cross-screen drag carries its own paths: the engine's flow
        # token changes on every handoff (and on an incoming 'enter' from the
        # hub), so the legacy context check used to cancel the arm before the
        # pointer could ever reach the edge. Only the edge-hint surface (no
        # drag_paths) still needs the strict context snapshot.
        armed = bool(self.active and self.drag_paths)
        if (not self.eligible() or self.active and (not self.valid_session(self.session)
                or (not armed and self.control_context != self.context()))):
            if armed:
                log('drag arm canceled', reason='eligible_or_session',
                    eligible=bool(self.eligible()),
                    valid_session=bool(self.valid_session(self.session)),
                    state=self.window.engine.state, cooldown=round(self.cooldown-now, 2))
            self.cancel()
            self.hide_sensors()
            return
        if self.active and self.submitted:
            return  # The short completion timer owns dismissal after a drop.
        if self.active and self.drag_paths:
            # Not crossed yet: stay armed while the button is held; releasing
            # before entering the other computer cancels the pending handoff.
            # For a Finder drag armed from NSDragPboard, the drag board is the
            # authority: macOS hides the button from every query during an
            # NSDraggingSession, so button state used to cancel the arm ~0.18s
            # after creation (drag arm hold lost: all three sources false).
            board_active = self._native_drag_active()
            alive = self._drag_session_alive(now, held)
            if not alive:
                if self.released_at is None:
                    log('drag arm hold lost', physical=physical_held, qt=qt_held,
                        native=native_held, injected=injected_held, board=board_active,
                        armed_age=round(now - getattr(self, '_armed_at', 0.0), 2),
                        state=self.window.engine.state,
                        generation=self._native_drag_generation)
                    self.released_at = now
                elif now-self.released_at >= .18:
                    log('drag arm canceled',
                        reason='drag_board_ended' if board_active is False else 'button_not_held',
                        state=self.window.engine.state,
                        generation=self._native_drag_generation)
                    self.cancel()
            else:
                self.released_at = None
                self._pump_native_drag_cursor(now)
            return
        if self.active:
            if not held:
                if self.released_at is None:
                    self.released_at = now
                elif now-self.released_at >= .18:
                    self.cancel()
            else:
                self.released_at = None
        if self.active:
            return
        if not held or now < self.cooldown:
            self.hide_sensors()
            return
        peers, regions = self.routes()
        if not regions:
            self.hide_sensors()
            return
        if self.arm_from_native_drag(regions):
            return  # armed from the OS drag board; the next tick handles the handoff
        key = tuple((peer, side, rect.x(), rect.y(), rect.width(), rect.height(), id(peers[peer]))
                    for peer, side, rect in regions)
        if key != self.routes_key:
            self.destroy_sensors()
            self.routes_key = key
            self.sensors = [EdgeSensor(self, peers[peer], side, rect) for peer, side, rect in regions]
        for sensor in self.sensors:
            sensor.show()

    def destination_edge(self, session):
        settings = getattr(self.window, 'settings', None)
        side = settings.get('side', 'right') if settings else 'right'
        if session and settings:
            key = getattr(session, 'peer_id', '')
            local_id = getattr(getattr(self.window, 'identity', None), 'id', '')
            regions = edge_regions(settings.get('desktop_layout', {}), local_id, self.screen().geometry(),
                                   {key: session}, side, key, desktop_bounds=self.screen().virtualGeometry())
            if regions:
                return regions[0][1], regions[0][2].center()
        return side, None

    def begin(self, session, paths, side=None, anchor=None):
        if self.previewing or time.monotonic() < self.cooldown or not self.valid_session(session):
            return False
        if self.active and self.session is not session:
            return False
        screen = self.screen()
        if not screen:
            return False
        self.active, self.session, self.submitted = True, session, False
        self.control_context = self.context()
        self.enter_generation += 1
        self.released_at = None
        if side is None:
            side, anchor = self.destination_edge(session)
        self.surface.visual.set_edge(side)
        self.describe(paths)
        self.surface.present(hint_geometry(screen.geometry(), side, anchor))
        self.hide_sensors()
        return True

    def describe(self, paths):
        names = [Path(path).name for path in paths[:2]]
        summary = ' · '.join(names)
        if len(paths) > 2:
            summary += tr(' 等 {p0} 项', p0=len(paths))
        elif len(paths) > 1:
            summary = tr('{p0} 项 · ', p0=len(paths))+summary
        self.surface.visual.set_context(self.session.peer_name, len(paths), summary, 'hover')

    def submit(self, session, paths):
        if (self.previewing or self.submitted or not self.active or session is not self.session
                or not self.valid_session(session) or self.control_context != self.context()):
            return False
        self.submitted = True
        try:
            self.window.sharing.send_files(paths, peer_id=session.peer_id)
            self.surface.visual.set_context(session.peer_name, len(paths), state='sending')
            self.window.share_panel.status.setText(tr('已提交文件，传输进度显示在下方记录中'))
        except (OSError, ValueError) as exc:
            self.window.share_panel.status.setText(exception_text(exc))
            self.surface.visual.set_context(session.peer_name, summary=exception_text(exc), state='unavailable')
        token = self.enter_generation
        QTimer.singleShot(450, lambda: self.cancel() if self.enter_generation == token else None)
        return True

    def leaving(self):
        token = self.enter_generation
        QTimer.singleShot(80, lambda: self.cancel() if self.active and not self.submitted
                          and self.enter_generation == token else None)

    def preview(self):
        if self.closed:
            return
        self.cancel()
        screen = self.screen()
        if not screen:
            return
        self.previewing, self.active = True, True
        self.preview_deadline = time.monotonic()+3
        session = self.window.network.session
        name = session.peer_name if session and session.connected else tr('另一台电脑')
        side, anchor = self.destination_edge(session)
        self.surface.visual.set_edge(side)
        self.surface.visual.set_context(name, summary=tr('预览 · 3 秒后自动收起'))
        self.surface.present(hint_geometry(screen.geometry(), side, anchor))

    def eventFilter(self, watched, event):
        if self.active and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            previewing = self.previewing
            self.cancel()
            return previewing
        return False

    def cancel(self):
        self.cancel_drag()
        self.enter_generation += 1
        self.active = self.previewing = self.submitted = False
        self.session, self.released_at = None, None
        self.drag_paths, self.drag_peer = None, ''
        self.drag_token = ''
        self._crossed_at = 0.0
        self._native_cursor = None
        self._armed_at = 0.0
        self._awaiting_remote_release = False
        self._crossed_out_at = 0.0
        self.control_context = None
        self._handoff_notified = False
        self.cooldown = time.monotonic()+.3
        self.surface.dismiss()
        self.hide_sensors()

    def hide_sensors(self):
        for sensor in self.sensors:
            sensor.hide()

    def destroy_sensors(self):
        for sensor in self.sensors:
            sensor.close()
            sensor.deleteLater()
        self.sensors = []
        self.routes_key = None

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.timer.stop()
        self.cancel()
        self.destroy_sensors()
        self.surface.close()
        self.surface.deleteLater()
        QApplication.instance().removeEventFilter(self)


def run_preview(app, smoke=False):
    """A bounded standalone preview: no identity, network, hooks or real files."""
    from types import SimpleNamespace
    host = QWidget()
    host.demo = True
    host.network = SimpleNamespace(session=SimpleNamespace(peer_name=tr('Windows 台式机'), connected=True))
    controller = EdgePortal(host)
    controller.preview()
    controller.preview_deadline = time.monotonic()+12
    app.aboutToQuit.connect(controller.close)
    if smoke:
        visible_deadline = time.monotonic()+3
        def check():
            try:
                # A CI desktop session may map the window slower than the first
                # 100 ms tick; poll for visibility instead of asserting once.
                if not controller.surface.isVisible():
                    if time.monotonic() < visible_deadline:
                        QTimer.singleShot(100, check)
                        return
                    raise AssertionError('surface not visible within 3s')
                bounds = app.primaryScreen().geometry()
                assert bounds.contains(controller.surface.geometry()), \
                    f'surface {controller.surface.geometry()} outside screen {bounds}'
                assert controller.surface.width()*controller.surface.height() \
                    < bounds.width()*bounds.height()*.15, 'surface covers too much of the screen'
                assert not controller.surface.isActiveWindow(), 'surface became the active window'
                assert not controller.surface.backdrop.error, controller.surface.backdrop.error
                for side in ('left', 'right', 'top', 'bottom'):
                    controller.surface.dismiss()
                    controller.surface.visual.set_edge(side)
                    controller.surface.present(hint_geometry(bounds, side))
                    assert not controller.surface.backdrop.error, controller.surface.backdrop.error
                print('MouseShare drop overlay smoke OK; native blur='+str(controller.surface.visual.blur_available), flush=True)
                app.exit(0)
            except Exception as exc:
                print('MouseShare drop overlay smoke failed: '+repr(exc), flush=True)
                app.exit(1)
        QTimer.singleShot(100, check)
    else:
        controller.surface.visual.dismissed.connect(app.quit)
        QTimer.singleShot(12000, app.quit)
    result = app.exec()
    controller.close()
    return result
