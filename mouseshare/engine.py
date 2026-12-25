"""Input ownership: one physical source, many authenticated peers, explicit flow tokens."""
import collections
import json
import os
import sys
import threading
import time
import uuid

from .i18n import tr
from .displays import crossing, native, normalized, project, rectangles as rect_displays
from .protocol import OPPOSITE
from .topology import layout_key, neighbor, validate_layout


def at_edge(side, x, y, bounds, margin=2):
    left, top, width, height = bounds
    return {'left': x <= left+margin, 'right': x >= left+width-1-margin,
            'top': y <= top+margin, 'bottom': y >= top+height-1-margin}[side]


def outward(side, dx, dy):
    return {'left': dx < 0, 'right': dx > 0, 'top': dy < 0, 'bottom': dy > 0}[side]


def push_distance(side, dx, dy):
    return abs(dx) if side in {'left', 'right'} else abs(dy)


def entry_point(edge, ratio, bounds, inset=8):
    x, y, width, height = bounds
    if edge in {'left', 'right'}:
        return (x+inset if edge == 'left' else x+width-1-inset, y+ratio*(height-1))
    return x+ratio*(width-1), y+inset if edge == 'top' else y+height-1-inset


def peer_id(session):
    return getattr(session, 'peer_id', '') if session else ''


def native_button_held():
    """Left button state straight from the HID source, without Qt's event loop.

    A native Finder/Explorer drag is owned by the source application, so the
    low-level hook may not report the button that the OS itself sees. Quartz on
    macOS and GetAsyncKeyState on Windows are authoritative for the press.
    """
    try:
        if sys.platform == 'darwin':
            import Quartz as Q
            # A Finder NSDraggingSession can stop reporting the held button on
            # the raw HID source while the drag is very much alive. Quartz's
            # combined session state and AppKit's pressedMouseButtons track the
            # OS drag session itself, so consult all three before giving up.
            for state in (Q.kCGEventSourceStateHIDSystemState,
                          Q.kCGEventSourceStateCombinedSessionState):
                if Q.CGEventSourceButtonState(state, 0):
                    return True
            try:
                import AppKit
                return bool(AppKit.NSEvent.pressedMouseButtons() & 1)
            except (AttributeError, OSError, ValueError, TypeError, ImportError):
                return False
        if sys.platform == 'win32':
            import ctypes
            return bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return False
    return False


# Bare modifier keys (both sides) plus Caps Lock. Holding one of these is how
# multi-select is performed, so it must never be read as "give me control back".
MODIFIER_KEYS = frozenset({57, 224, 225, 226, 227, 228, 229, 230, 231})


def supports(session, feature):
    return feature in getattr(session, 'peer_features', []) if session else False


class Engine:
    def __init__(self, settings, notify=lambda state: None, clock=time.monotonic, *, local_id='', auxiliary=lambda e: None):
        self.settings, self.notify, self.clock = settings, notify, clock
        self.local_id, self.auxiliary = local_id, auxiliary
        self.backend = self.session = None
        self.sessions, self.availability, self.paste_ready = {}, {}, {}
        self.participants = set()
        self.flow = None
        self.controller = False
        self.state = 'local'
        self.peer_available = self.paused = self.system_blocked = False
        self.desktop_live = True
        self.error = ''
        # A backend OSError used to latch paused=True for good, so a locked
        # Windows desktop left the UI saying 'connected but sharing stopped'
        # until someone clicked resume or restarted the app. Remember when a
        # pause was automatic: tick() can lift it, a user's own pause stays.
        self.auto_paused = False
        self.auto_paused_at = 0.0
        self.last_failure = ''
        self.route_edge = None
        # Optional predicate set by the window: True while the user is dragging
        # files toward another computer. A native file drag holds the left
        # button, which normally vetoes edge crossing; this lets the drag (not
        # an ordinary held click) carry the pointer across.
        self.cross_drag = None
        self.input_epoch = 0
        self.last_position = self.remote_position = (0, 0)
        self.remote_pending = [0.0, 0.0]
        self.remote_flush = 0.0
        # Received motion is summed and injected once per this interval. Shorter
        # trades smoothness for processor time on the receiving side; at 4 ms a
        # burst collapses to 250 injections a second, well past what either
        # Windows or macOS applies without building a backlog.
        self.move_interval = 0.004
        self.incoming_edge = 'left'
        self.handoff_side, self.handoff_ratio = settings.get('side'), 0.5
        self.push = {}
        self.local_push = (0.0, 0.0)
        self.pending_since = self.last_auto = 0
        self.pending_events = []
        self.last_status = None
        self.activity_counter = 0
        self.edge_target = None
        self._armed_logged = 0.0
        self.handoff_point = None
        self.last_screen = None
        self.last_tick = self.clock()
        self.handoff_attempts = self.handoff_timeouts = 0
        self.handoff_durations = collections.deque(maxlen=64)
        self.pending_moves_discarded = 0
        self.health_transitions = collections.deque(maxlen=32)
        self.events = collections.deque()
        self.condition = threading.Condition()
        self.stopped = False
        self.thread = None
        self._edge_debug_checked = 0.0
        self._edge_debug = False
        self._edge_directory = None
        self._contact_signature = None
        self._last_reset = 0.0
        self._blocked_logged = 0.0

    @property
    def available(self):
        return bool(self.backend and self.backend.ready() and not self.paused and not self.system_blocked)

    def layout(self):
        value = self.settings.get('desktop_layout', {})
        return value if self.local_id and value.get('enabled') and self.local_id in value.get('nodes', {}) else None

    def enqueue(self, event):
        with self.condition:
            if self.stopped:
                return False
            if len(self.events) > 2048:
                self.events.clear()
                self.events.append({'type': 'command', 'action': 'panic'})
                self.condition.notify()
                return False
            if event.get('type') == 'move':
                event = dict(event, _epoch=self.input_epoch,
                             _captured=bool(self.backend and self.backend.captured),
                             _last_dx=event['dx'], _last_dy=event['dy'])
            if (event.get('type') == 'move' and self.events and self.events[-1].get('type') == 'move'
                    and self.events[-1].get('_epoch') == event.get('_epoch')
                    and self.events[-1].get('_captured') == event.get('_captured')):
                previous = self.events[-1]
                event = {**event, 'dx': previous['dx']+event['dx'], 'dy': previous['dy']+event['dy']}
                self.events[-1] = event
            else:
                self.events.append(event)
            self.condition.notify()
        return True

    def command(self, action, **extra):
        self.enqueue(dict(type='command', action=action, **extra))

    def start(self):
        self.thread = threading.Thread(target=self.run, daemon=True, name='input-owner')
        self.thread.start()

    def run(self):
        while not self.stopped:
            try:
                with self.condition:
                    if not self.events:
                        self.condition.wait(0.012)
                    batch = [self.events.popleft() for _ in range(min(128, len(self.events)))]
                self.tick()
                for event in batch:
                    self.handle(event)
                self.tick()
            except Exception as exc:
                self.handle_failure(exc)

    def desktop_ok(self):
        """Best-effort input-desktop check that never raises from a stub backend."""
        try:
            return bool(self.backend and self.backend.desktop_active())
        except Exception:
            return True

    def handle_failure(self, exc):
        """Contain a backend failure without killing the input-owner thread.

        Win+L moves Windows to the Winlogon secure desktop. There, user-mode
        SendInput is rejected and the Qt cursor shield cannot create its
        windows, so an in-flight handoff raises OSError. That is a temporary
        desktop condition, not a revoked permission: flag the desktop blocked
        (tick() clears it on unlock) instead of latching a permanent pause.
        """
        self.last_failure = f'{type(exc).__name__}: {str(exc)[:160]}'
        # A locked desktop turns every SendInput / relay attempt into OSError.
        # Whether or not the user opted into lock-screen control, that is a
        # temporary desktop condition: flag it blocked (tick() re-evaluates in
        # half a second and lifts the flag immediately when allow_locked keeps
        # the machine announceable) instead of latching the 5 s auto-pause,
        # which used to make every retry during lock feel like a dead edge.
        if isinstance(exc, OSError) and not self.desktop_ok():
            self.desktop_live = False
            if not self.system_blocked:
                self.system_blocked = True
                self.announce()
            self.release(True)
            self.status()
            return
        self.error = tr('共享已安全停止（{p0}），请重新检查权限', p0=type(exc).__name__)
        self.paused = True
        self.auto_paused = True
        self.auto_paused_at = self.clock()
        self.release(True)
        self.status()

    def send(self, message):
        if self.flow and message['type'] not in {'available', 'blocked'}:
            message = {**message, 'flow': self.flow}
        if self.session and self.session.send(message):
            return True
        if self.edge_debug():
            self.edge_log(f"send-FAILED type={message['type']} state={self.state} "
                          f"connected={getattr(self.session, 'connected', None)} session={bool(self.session)}")
        if self.state != 'local':
            self.release(True)
        return False

    def announce(self):
        message = {'type': 'available' if self.available else 'blocked'}
        targets = list(self.sessions.values()) or ([self.session] if self.session else [])
        for session in targets:
            session.send(message)

    def broadcast(self, message, feature, exclude=None):
        for session in list(self.sessions.values()):
            if session is not exclude and supports(session, feature):
                session.send(message)

    def release(self, tell_peer=True, *, return_edge=None, return_ratio=None, return_point=None):
        prior, flow = self.state, self.flow
        if self.edge_debug():
            self.edge_log(f"release prior={prior} tell={bool(tell_peer)} controller={self.controller} "
                          f"participants={len(self.participants)} session={bool(self.session)}")
        targets = [self.sessions[k] for k in self.participants if k in self.sessions] if self.controller else []
        if self.session and self.session not in targets:
            targets.append(self.session)
        self.state = 'local'
        self.input_epoch += 1
        self.route_edge = None
        self.edge_target = None
        self.push.clear()
        self.local_push = (0.0, 0.0)
        self.pending_events.clear()
        self.backend.capture(False)
        self.backend.cursor_hidden(False)
        self.backend.virtual_cursor(False, 0, 0)
        try:
            self.backend.release_all()
        except OSError:
            self.error = tr('系统阻止了按键释放，请检查目标程序权限')
        if prior in {'sending', 'pending'}:
            edge = return_edge or self.handoff_side
            ratio = self.handoff_ratio if return_ratio is None else return_ratio
            point = return_point or (self.handoff_point if return_ratio is None else None)
            screen = self.backend.screen_info()
            position = (native(point, screen) if point else
                        project(entry_point(edge, ratio, self.backend.bounds()), screen))
            try:
                self.backend.move(*position)
            except OSError:
                # The secure desktop rejects SendInput. Failing to park the
                # cursor must not escape: run() calls release() from its own
                # exception handler, and a second OSError would kill the
                # input-owner thread outright (only a restart would help).
                pass
            self.last_position = position
        if tell_peer:
            for session in targets:
                message = {'type': 'release'}
                if flow and supports(session, 'multi-v1'):
                    message['flow'] = flow
                session.send(message)
        self.participants.clear()
        self.controller = False
        self.flow = None

    def apply_layout(self, value, session=None):
        value = validate_layout(value)
        if self.local_id not in value['nodes']:
            if session:
                return
            raise ValueError(tr('布局必须包含本机'))
        if session and (peer_id(session) not in value['nodes'] or layout_key(value) <= layout_key(
                self.settings.get('desktop_layout', {}))):
            return
        self.release(True)
        self.settings.set(desktop_layout=value)
        self.broadcast(dict(type='layout', layout=value), 'layout-v1', exclude=session)
        self.auxiliary(dict(type='layout_applied', layout=value))

    def handle(self, event):
        kind = event['type']
        if kind == 'command':
            self.handle_command(event)
        elif kind == 'connected':
            session = event['session']
            self.sessions[peer_id(session)] = session
            self.availability[peer_id(session)] = False
            if self.session is None:
                self.session = session
                self.peer_available = False
            self.announce()
            layout = self.layout()
            if layout and supports(session, 'layout-v1'):
                session.send(dict(type='layout', layout=layout))
            self.auxiliary(dict(type='peer_connected', session=session))
        elif kind == 'disconnected':
            session = event['session']
            key = peer_id(session)
            if self.session is session or key in self.participants:
                self.release(True)
            if self.sessions.get(key) is session:
                self.sessions.pop(key, None)
                self.availability.pop(key, None)
                self.paste_ready.pop(key, None)
            if self.session is session:
                self.session = next(iter(self.sessions.values()), None)
                self.peer_available = self.availability.get(peer_id(self.session), False)
        elif kind == 'network':
            session = event['session']
            if session in self.sessions.values() or session is self.session:
                self.receive(event['message'], session)
        else:
            self.physical(event)
        self.status()

    def handle_command(self, event):
        action = event['action']
        if action == 'pause':
            self.paused = not self.paused
            self.auto_paused = False  # explicit user intent; never auto-resume
            self.release(True)
            self.announce()
        elif action == 'panic':
            self.release(True)
        elif action == 'changed':
            self.release(True)
            self.announce()
        elif action == 'select_peer':
            if self.state == 'local' and event.get('peer') in self.sessions:
                self.session = self.sessions[event['peer']]
                self.peer_available = self.availability.get(event['peer'], False)
        elif action == 'switch_peer':
            if self.state != 'local':
                self.release(True)
            elif self.available:
                target = self.sessions.get(event.get('peer')) if event.get('peer') else self.session
                if target and self.availability.get(peer_id(target), self.peer_available):
                    for key in list(self.backend.keys):
                        self.backend.key(key, False)
                    self.handoff_side = self.settings.get('side')
                    self.handoff_ratio = 0.5
                    self.handoff_point = None
                    self.begin(target, self.handoff_side, 0.5)
        elif action == 'layout':
            self.apply_layout(event['layout'])
        elif action in {'share_copy', 'share_paste'} and self.available:
            operation = 'copy' if action == 'share_copy' else 'paste'
            if self.state == 'sending' and supports(self.session, 'file-offer-v1'):
                self.send(dict(type='clipboard_action', action=operation))
            elif self.state in {'local', 'receiving'}:
                self.auxiliary(dict(type='clipboard_action', action=operation, session=None))
        elif action == 'permissions':
            self.backend.start()
            self.error = self.backend.error
            self.announce()
        elif action == 'stop':
            self.release(True)
            self.stopped = True

    def activity(self, event):
        kind = event['type']
        if ((kind in {'move', 'scroll'} and (event.get('dx') or event.get('dy')))
                or kind == 'button' and event.get('down')
                or kind == 'key' and event.get('down') and event.get('key', 0) < 224):
            self.activity_counter += 1

    def reset_peer(self, session=None):
        """Clear a peer out of a handoff it cannot leave on its own.

        'available' and 'blocked' are the two message types deliberately exempt
        from the flow token, so they are the only ones that still get through
        once the two sides disagree about which handoff is current. A peer left
        behind in 'sending' drops every flow-scoped release we send, so it keeps
        refusing our handoffs forever while its own cursor stays frozen — which
        is why sharing only recovered after the layout was re-applied, that
        message being unscoped too.
        """
        target = session or self.session
        if target is None:
            return
        now = self.clock()
        if now - self._last_reset < 1.0:
            return
        self._last_reset = now
        target.send({'type': 'blocked'})
        target.send({'type': 'available'})

    def edge_debug(self):
        """Instrument that runs while a marker file sits next to the settings.

        Create an empty file named `.edge-debug` beside the configuration — on
        Windows `%LOCALAPPDATA%\\MouseShare\\.edge-debug`, on macOS
        `~/Library/Application Support/MouseShare/.edge-debug` — and every edge
        decision lands in `edge-debug.log` next to it. Delete the marker to stop.
        """
        now = self.clock()
        if now - self._edge_debug_checked > 2:
            self._edge_debug_checked = now
            marker, _ = self.edge_paths()
            self._edge_debug = os.path.exists(marker)
        return self._edge_debug

    def edge_paths(self):
        from .config import data_dir
        directory = self._edge_directory or data_dir()
        self._edge_directory = directory
        return directory / '.edge-debug', directory / 'edge-debug.log'

    def edge_log(self, line):
        try:
            _, target = self.edge_paths()
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, 'a') as stream:
                stream.write('%.3f %s\n' % (time.time(), line))
        except OSError:
            pass

    def edge_candidates(self, position, bounds):
        return [side for side in ('left', 'right', 'top', 'bottom') if at_edge(side, *position, bounds)]

    def edge_margin(self):
        """How close to the border a sample counts as having arrived (user setting)."""
        return max(2, int(self.settings.get('edge_margin', 2) or 2))

    def local_pressure(self, event):
        """Whether our own mouse has moved enough to mean "give me my pointer back".

        Turning reclaim-on-input off should mean "a nudge on the desk does not
        yank control away from the peer", not "this machine can never take its
        pointer back while a peer is driving it". A desk bump is a pixel or two
        and dies out; reaching for the mouse is dozens of pixels over a few
        frames. Measuring travel over the same window as the edge push keeps the
        two decisions consistent, and a single big sample still counts so a fast
        flick is not missed.
        """
        kind = event['type']
        if kind in {'key', 'button'}:
            # A keypress or click is a deliberate act; there is no jitter to guard against.
            return True
        window = max(0.05, float(self.settings.get('push_window', 0.25) or 0.25))
        threshold = max(1.0, float(self.settings.get('push_pixels', 10) or 10))
        now = self.clock()
        amount = abs(event.get('dx', 0)) + abs(event.get('dy', 0))
        total, since = self.local_push
        total = (0.0 if now - since > window else total) + amount
        self.local_push = (total, now)
        if total < threshold:
            return False
        self.local_push = (0.0, now)
        return True

    def push_total(self, side, position, bounds, dx, dy, now):
        """Outward travel accumulated over a short window, toward one edge.

        Native backends disagree on what a mouse delta means once the cursor is
        pinned against the border: Windows raw input keeps the hardware delta,
        while a clamped pointer reports zero screen displacement. Judging a
        crossing by "this single event sits on the edge and points outward"
        therefore drops fast pushes almost every time, because the sample that
        lands on the border is exactly the one whose delta collapses to zero.
        Accumulating travel over a short window makes the decision depend on
        intent instead of on how many samples the pointer happened to produce.
        """
        window = max(0.05, float(self.settings.get('push_window', 0.25) or 0.25))
        amount = push_distance(side, dx, dy)
        previous = self.push.get(side)
        total = previous[0] if previous and now - previous[1] <= window else 0.0
        if outward(side, dx, dy):
            total += amount
        elif amount:
            total = 0.0  # Pulling back cancels the push; a clamped zero delta keeps it alive.
        if total <= 0:
            self.push.pop(side, None)
            return 0.0
        self.push[side] = (total, now)
        return total

    def edge_ratio(self, side, position, bounds):
        x, y = position
        left, top, width, height = bounds
        return max(0, min(1, (y-top)/max(1, height-1) if side in {'left', 'right'} else (x-left)/max(1, width-1)))

    def target_at(self, side, ratio):
        layout = self.layout()
        if not layout:
            return (peer_id(self.session), ratio) if side == self.settings.get('side') and self.session else None
        return neighbor(layout['nodes'], self.local_id, side, ratio)

    def screens(self):
        screens = {key: getattr(session, 'peer_screen', {}) or dict(w=1920, h=1080)
                   for key, session in self.sessions.items()}
        screens[self.local_id] = self.backend.screen_info()
        return screens

    def crossing(self, source, side, point):
        layout = self.layout()
        if not layout:
            return None
        monitors = layout.get('monitors')
        screens = self.screens()
        if self.edge_debug() and monitors:
            self.log_contacts(monitors, screens)
        return crossing(layout['nodes'], screens, source, side, point, monitors)

    def log_contacts(self, monitors, screens):
        """Record the rectangles actually used, whenever the placement changes.

        The question behind most "it crosses the wrong way" reports is simply
        which rectangles were in force, so print them rather than guess.
        """
        signature = json.dumps({'m': monitors, 's': {k: v.get('monitors') for k, v in screens.items()}},
                               sort_keys=True, ensure_ascii=False)
        if signature == self._contact_signature:
            return
        self._contact_signature = signature
        for key, placed in monitors.items():
            system = screens.get(key, {})
            for index, rect in enumerate(placed):
                origin = rect_displays(system)[index] if index < len(rect_displays(system)) else {}
                self.edge_log(f"placement {key[:8]} disp{index} system="
                              f"({origin.get('x')},{origin.get('y')}) {origin.get('w')}x{origin.get('h')}"
                              f" -> canvas ({rect['x']},{rect['y']}) {rect['w']}x{rect['h']}")

    def physical(self, event):
        if event['type'] == 'move' and (event.get('_epoch', self.input_epoch) != self.input_epoch
                or self.state == 'local' and event.get('_captured', False)):
            return
        self.activity(event)
        kind = event['type']
        if self.state in {'receiving', 'standby'}:
            # An armed local file drag is unambiguous physical intent: the
            # source application (Finder / Explorer) owns the drag session, so
            # a remote injected click cannot arm it. Give the pointer back at
            # once and let this very sample reach the edge check; otherwise a
            # drag armed during a hub handoff stalls forever with reclaim-on-
            # input off, because every local move is dropped here.
            if self.cross_drag is not None and bool(self.cross_drag()):
                self.release(True)
            else:
                # A locked or secure desktop means someone is at this machine, so
                # local input always wins there even when reclaim-on-input is off:
                # otherwise their own pointer stays frozen behind a screen they
                # cannot see, with no way back but a restart.
                reclaim = self.settings.get('reclaim_on_input', True) or not self.desktop_live
                if not reclaim:
                    reclaim = self.local_pressure(event)
                if reclaim and not (kind == 'key' and event.get('key') in MODIFIER_KEYS):
                    self.release(True)
                # This sample is spent either way. Driving it straight into the edge
                # check would use wherever the hand happened to leave the mouse —
                # often the very edge the remote cursor came in through — and bounce
                # control back to the peer on the same movement that took it away.
                # The next sample is routed normally, once the pointer is ours again.
                return
        if self.state in {'sending', 'pending'}:
            message = {k: v for k, v in event.items() if k not in {'x', 'y'} and not k.startswith('_')}
            # oink's DndSourceButton: a physical left-button release is an
            # explicit protocol event, not something the GUI guesses from a
            # 40 ms timer. During a Windows OLE drag Qt keeps reporting the
            # left button as held forever (the drag loop owns the mouse), so
            # QApplication.mouseButtons() can never detect the release. The
            # low-level hook still sees it and forwards it here.
            if (kind == 'button' and event.get('button') == 1 and event.get('down') is False
                    and self.cross_drag is not None and bool(self.cross_drag())):
                self.auxiliary(dict(type='drag_release'))
            if kind in {'move', 'scroll'}:
                limit = 8192 if kind == 'move' else 100
                for axis in ('dx', 'dy'):
                    message[axis] = max(-limit, min(limit, message[axis]))
            if self.state == 'pending':
                if kind == 'move':
                    self.pending_moves_discarded += 1
                    return
                if len(self.pending_events) >= 256:
                    self.release(True)
                else:
                    self.pending_events.append(message)
            else:
                self.send(message)
            return
        if kind == 'move':
            self.last_position = event['x'], event['y']
            bounds = self.backend.monitor_at(self.last_position) if self.layout() else self.backend.bounds()
            screen = self.backend.screen_info()
            candidates = []
            dx, dy = event.get('_last_dx', event['dx']), event.get('_last_dy', event['dy'])
            now = self.clock()
            threshold = max(1.0, float(self.settings.get('push_pixels', 10) or 10))
            margin = self.edge_margin()
            x, y = self.last_position
            trace = []
            for side in ('left', 'right', 'top', 'bottom'):
                on_border = at_edge(side, x, y, bounds)
                # This sample may be the one that carries the pointer over the border.
                arriving = at_edge(side, x+dx, y+dy, bounds, margin)
                pushed = self.push_total(side, self.last_position, bounds, dx, dy, now)
                if not (on_border or arriving):
                    continue
                # Classic rule: the border sample itself points outward.
                heading_out = (on_border and outward(side, dx, dy)
                               and push_distance(side, dx, dy) >= 1)
                # Clamped rule: macOS zeroes the displacement of a pointer pinned
                # against the border, so fall back to the travel that led here.
                if not (heading_out or pushed >= threshold):
                    trace.append(f"{side}:on={int(on_border)}arr={int(arriving)}p={pushed:.0f}")
                    continue
                ratio = self.edge_ratio(side, self.last_position, self.backend.bounds())
                point = normalized(self.last_position, screen)
                mapped = self.crossing(self.local_id, side, point)
                target = mapped[:2] if mapped else (self.target_at(side, ratio) if not self.layout() else None)
                if target:
                    key, target_ratio = target
                    available = self.availability.get(key, self.peer_available if key == peer_id(self.session) else False)
                    if available:
                        candidates.append((key, side, ratio, target_ratio, mapped[2] if mapped else None, point))
                    elif self.edge_debug():
                        trace.append(f"{side}:target={key[:8]}unavail")
                elif self.edge_debug():
                    trace.append(f"{side}:no-target")
            if self.edge_debug():
                self.edge_log(f"move state={self.state} pos=({x:.0f},{y:.0f}) d=({dx},{dy}) "
                              f"bounds={tuple(round(v) for v in bounds)} thr={threshold:.0f} "
                              f"{' '.join(trace) or 'off-edge'}"
                              + (f" CAND={[(c[0][:8], c[1]) for c in candidates]}" if candidates else ""))
            target = candidates[0] if len(candidates) == 1 else None
            self.edge_target = target
            armed_drag = self.cross_drag is not None and bool(self.cross_drag())
            native_held = native_button_held() if armed_drag else False
            if armed_drag and self.edge_debug() and now - self._armed_logged > .4:
                self._armed_logged = now
                self.edge_log(f"armed-move state={self.state} pos=({x:.0f},{y:.0f}) "
                              f"d=({dx},{dy}) buttons={sorted(self.backend.buttons)} "
                              f"native={int(native_held)} cand={[(c[0][:8], c[1]) for c in candidates]}")
            drag_crossing = (armed_drag and (self.backend.buttons == {1}
                                             or (not self.backend.buttons and native_held)))
            if target and self.available and not self.backend.keys and (
                    not self.backend.buttons or drag_crossing):
                key, side, source_ratio, target_ratio, target_point, source_point = target
                session = self.sessions.get(key) or (self.session if key == peer_id(self.session) else None)
                if session:
                    self.handoff_side, self.handoff_ratio = side, source_ratio
                    monitor = self.backend.monitor_at(self.last_position)
                    self.handoff_point = (normalized(entry_point(side, self.edge_ratio(side, self.last_position, monitor),
                                                                monitor), screen) if len(screen['monitors']) > 1 else None)
                    self.begin(session, side, target_ratio, point=target_point)
            elif target and self.available and now-self._blocked_logged > 1:
                # A mapped target existed but held input vetoed the crossing.
                # Without this line the refusal is invisible, which is exactly
                # how a single phantom key reads as "edge switching is broken".
                self._blocked_logged = now
                self.edge_log(f"cross-blocked keys={sorted(self.backend.keys)} "
                              f"buttons={sorted(self.backend.buttons)} target={target[0][:8]} side={target[1]}")
        elif kind in {'key', 'button'}:
            self.edge_target = None
            # A drag that started on the peer and crossed back to this machine
            # is completed by a physical button-up on *this* desktop, not by a
            # remote drag_release frame. Let the receiver deliver at the exact
            # pointer position instead of waiting for a frame nobody sends.
            if kind == 'button' and event.get('button') == 1 and event.get('down') is False:
                self.auxiliary(dict(type='local_button_up'))

    def begin(self, session, side, ratio, *, keep_capture=False, point=None):
        self.handoff_attempts += 1
        if self.edge_debug():
            self.edge_log(f"begin -> {peer_id(session)[:8]} side={side} ratio={ratio:.2f} "
                          f"keys={sorted(self.backend.keys)} buttons={sorted(self.backend.buttons)}")
        if not keep_capture:
            self.input_epoch += 1
            self.flow = uuid.uuid4().hex if supports(session, 'multi-v1') else None
            self.controller = True
            self.participants = {peer_id(session)}
            # Capture belongs to a confirmed handoff, not to the attempt. While
            # 'pending' the local machine keeps its own mouse and keyboard, so a
            # refused or slow handoff can never freeze this desktop. A capture
            # left over from an earlier attempt is dropped here too.
            self.backend.capture(False)
        self.session = session
        self.peer_available = self.availability.get(peer_id(session), self.peer_available)
        self.state, self.pending_since = 'pending', self.clock()
        self.pending_events.clear()
        self.edge_target = None
        self.push.clear()
        self.local_push = (0.0, 0.0)
        layout = self.layout()
        if layout and supports(session, 'layout-v1'):
            session.send(dict(type='layout', layout=layout))
        message = dict(type='enter', edge=side, position=ratio)
        if point and supports(session, 'monitors-v1'):
            message['point'] = point
        self.send(message)

    def tick(self):
        now = self.clock()
        self.last_tick = now
        # Release whatever motion is still owed: without this the last few
        # pixels stay in the accumulator until the next sample arrives.
        self.flush_remote_move()
        if self.backend.captured and (self.state not in {'sending', 'pending'} or not self.available):
            # A capture that outlived its handoff swallows every local mouse and
            # keyboard event, which reads as a completely dead desktop: nothing
            # can be clicked or typed, and any application opened meanwhile
            # looks like it failed to start. Drop it the moment the engine no
            # longer claims a confirmed handoff, or sharing became unavailable
            # (permission revoked, paused, locked, game mode).
            if self.state == 'local':
                self.backend.capture(False)
                self.backend.cursor_hidden(False)
            else:
                self.release(True)
        if now-self.last_auto > 0.5:
            self.last_auto = now
            if self.state == 'local' and (self.backend.keys or self.backend.buttons):
                self.backend.reconcile_physical()
            screen = self.backend.screen_info()
            if screen != self.last_screen:
                if self.last_screen is not None:
                    self.release(True)
                self.last_screen = screen
                self.broadcast(dict(type='screen', screen=screen), 'monitors-v1')
                self.auxiliary(dict(type='screens_changed'))
            allow_locked = bool(self.settings.get('allow_locked', False))
            self.backend.relay_enabled = allow_locked
            active = self.backend.desktop_active()
            was_blocked = self.system_blocked
            self.desktop_live = active
            blocked = not active and not allow_locked
            if blocked != self.system_blocked:
                self.system_blocked = blocked
                self.release(True)
                self.announce()
            elif not active and self.state in {'sending', 'pending'}:
                # "Handoff while locked" only ever means: stay open to being
                # controlled. Driving another machine from a locked screen is
                # impossible, and it is the sending state that detaches the
                # local cursor — so without this, opting in strands the local
                # pointer and makes the machine refuse every incoming handoff.
                self.release(True)
            if self.auto_paused and ((active and was_blocked)
                                    or now - self.auto_paused_at > 5):
                # The backend failed while the desktop was unavailable (or a
                # transient GUI stall timed out the cursor shield). Retry once
                # the desktop is back instead of requiring a manual resume.
                self.paused = self.auto_paused = False
                self.error = ''
                self.announce()
        if self.state == 'pending' and now-self.pending_since > 1.5:
            self.handoff_timeouts += 1
            self.release(True)
            self.reset_peer()
        self.status()

    def health(self):
        """Local operational state, without key values, pointer paths or device IDs."""
        now = self.clock()
        if self.state != 'local':
            blocker = self.state
        elif not self.available:
            blocker = 'local-blocked'
        elif not self.session:
            blocker = 'disconnected'
        elif self.backend.keys or self.backend.buttons:
            blocker = 'held-input'
        elif not self.peer_available and not any(self.availability.values()):
            blocker = 'peer-blocked'
        else:
            blocker = 'away-from-connected-edge'
        return dict(blocker=blocker, engine_age_ms=round(max(0, now-self.last_tick)*1000),
                    physical_keys=len(self.backend.keys), physical_buttons=len(self.backend.buttons),
                    injected_keys=len(self.backend.injected_keys), injected_buttons=len(self.backend.injected_buttons),
                    attempts=self.handoff_attempts, timeouts=self.handoff_timeouts,
                    handoff_ms=list(self.handoff_durations), pending_moves_discarded=self.pending_moves_discarded,
                    edge_pressure_moves=getattr(self.backend, 'edge_pressure_moves', 0),
                    stationary_hook_moves=getattr(self.backend, 'stationary_hook_moves', 0),
                    recovered_releases=self.backend.recovered_releases,
                    tap_interruptions=getattr(self.backend, 'tap_interruptions', 0),
                    last_failure=self.last_failure)

    def flow_matches(self, message, session):
        return not supports(session, 'multi-v1') or bool(self.flow and message.get('flow') == self.flow)

    def receive(self, message, session=None):
        session = session or self.session
        kind, key = message['type'], peer_id(session)
        if self.edge_debug() and kind in {'available', 'blocked', 'enter', 'entered', 'release',
                                          'return', 'standby', 'route', 'layout', 'screen'}:
            self.edge_log(f"recv {kind} from={key[:8]} state={self.state} avail={self.available} "
                          f"peer_avail={self.peer_available} known={self.availability.get(key)}")
        if kind == 'screen' and supports(session, 'monitors-v1'):
            from .displays import validate_screen
            screen = validate_screen(message.get('screen'))
            if screen and screen != getattr(session, 'peer_screen', {}):
                if self.state != 'local':
                    self.release(True)
                session.peer_screen = screen
                self.auxiliary(dict(type='screens_changed'))
            return
        if kind in {'available', 'blocked'}:
            self.route_edge = None
            was = self.availability.get(key)
            self.availability[key] = kind == 'available'
            if session is self.session:
                self.peer_available = kind == 'available'
            if kind == 'blocked' and (session is self.session or key in self.participants):
                self.release(True)
            elif kind == 'available' and was is False and self.state == 'pending':
                # A peer that was blocked while we were crossing has already
                # refused the handoff; drop the wait instead of sitting in
                # 'pending' until the timeout, which used to need a manual
                # reset (re-applying the layout) before sharing worked again.
                self.release(True)
            return
        if kind == 'paste_ready':
            self.paste_ready[key] = message['ready']
            return
        if kind == 'layout':
            self.apply_layout(message['layout'], session)
            return
        if kind in {'file_offer', 'file_clear', 'file_request', 'file_error',
                    'drag_enter', 'drag_drop', 'drag_release', 'drag_cancel', 'drag_end',
                    'audio_role', 'mic_role', 'mic_demand'}:
            self.auxiliary(dict(type='control_message', session=session, message=message))
            return
        if kind == 'enter':
            if self.state == 'standby' and session is self.session and self.flow_matches(message, session):
                self.backend.cursor_hidden(False)
                self.state = 'local'
            # tick() samples the desktop every 0.5 s; an enter arriving in
            # that window would otherwise inject into the secure desktop and
            # raise OSError. Ask once more at the moment of acceptance.
            desktop_ok = True if self.settings.get('allow_locked', False) else self.desktop_ok()
            if (not self.available or not desktop_ok or self.backend.keys
                    or self.backend.buttons or self.state != 'local'):
                if self.edge_debug():
                    self.edge_log(f"enter refused peer={key[:8]} state={self.state} available={self.available} "
                                  f"system_blocked={self.system_blocked} desktop={desktop_ok} "
                                  f"keys={sorted(self.backend.keys)} buttons={sorted(self.backend.buttons)}")
                reply = {'type': 'release'}
                if message.get('flow'):
                    reply['flow'] = message['flow']
                if (self.state in {'sending', 'pending'} and session is self.session
                        and message.get('flow') != self.flow):
                    # The machine we are driving just tried to hand off to us.
                    # That handoff of ours can no longer be confirmed, and every
                    # release we send for it is scoped to a token the peer has
                    # just replaced, so nothing we say gets through. Without
                    # dropping it here we would stay captured with a dead local
                    # pointer while refusing every later handoff, until the
                    # layout was re-applied by hand.
                    self.release(True)
                session.send(reply)
                if session is self.session and self.state == 'pending' and not self.flow:
                    self.release(True)
                return
            if supports(session, 'multi-v1') and not message.get('flow'):
                return
            self.session, self.flow = session, message.get('flow') if supports(session, 'multi-v1') else None
            self.peer_available = self.availability.get(key, False)
            self.controller = False
            self.incoming_edge = OPPOSITE[message['edge']]
            screen = self.backend.screen_info()
            self.remote_position = (native(message['point'], screen) if message.get('point')
                                    and supports(session, 'monitors-v1') else
                                    project(entry_point(self.incoming_edge, message['position'], self.backend.bounds()), screen))
            self.remote_pending = [0.0, 0.0]
            self.backend.move(*self.remote_position)
            self.input_epoch += 1
            self.state, self.route_edge = 'receiving', None
            self._sync_virtual_cursor()
            self.send({'type': 'entered'})
            return
        active = session is self.session or self.controller and key in self.participants
        if not active or not self.flow_matches(message, session):
            return
        if kind in {'release', 'return'}:
            ratio = message.get('position') if kind == 'return' else None
            layout = self.layout()
            if ratio is not None and self.controller and layout and not self.flow:
                mapped = neighbor(layout['nodes'], key, OPPOSITE[self.handoff_side], ratio)
                ratio = mapped[1] if mapped and mapped[0] == self.local_id else self.handoff_ratio
            prior = self.state
            leaving_drag = prior == 'receiving' and bool(self.cross_drag and self.cross_drag())
            self.release(self.controller, return_ratio=ratio)
            if leaving_drag:
                # The controller has taken the pointer back while our OS drag
                # session was armed. Control now lives on the far machine, so
                # the far machine's button-up is the only release signal; tell
                # the local portal to publish the drag to it.
                self.auxiliary(dict(type='drag_crossed_out'))
            if prior == 'pending':
                # Our handoff was refused. A receiving side has controller=False,
                # so release() stays silent — the peer then keeps the handoff it
                # just declined, holding both its own cursor and every later
                # attempt. Nudge it out through the unscoped channel.
                self.reset_peer(session)
        elif kind == 'standby' and self.state == 'receiving':
            self.backend.release_all()
            self.state = 'standby'
            self.backend.cursor_hidden(True)
            self.backend.virtual_cursor(False, 0, 0)
        elif kind == 'route':
            self.route(message, session)
        elif kind == 'clipboard_action' and self.state == 'receiving':
            self.backend.release_all()
            self.auxiliary(dict(type='clipboard_action', action=message['action'], session=session, flow=self.flow))
        elif kind == 'entered':
            if self.state == 'pending' and self.available:
                self.handoff_durations.append(round(max(0, self.clock()-self.pending_since)*1000, 3))
                self.state = 'sending'
                self.backend.capture(True)
                buffered, self.pending_events = self.pending_events, []
                for event in buffered:
                    self.send(event)
            else:
                self.send({'type': 'release'})
                self.reset_peer(session)
        elif self.state == 'receiving' and self.available:
            self.activity(message)
            if kind == 'move':
                self.remote_move(message['dx'], message['dy'])
            elif kind == 'key':
                code = message['key']
                if self.settings.get('swap_ctrl_meta', False):
                    code = {224: 227, 227: 224, 228: 231, 231: 228}.get(code, code)
                self.backend.key(code, message['down'])
            elif kind == 'button':
                self.backend.button(message['button'], message['down'])
            elif kind == 'scroll':
                self.backend.scroll(message['dx'], message['dy'])

    def route(self, message, session):
        layout = self.layout()
        if not self.controller or self.state != 'sending' or session is not self.session or not layout:
            return
        mapped = self.crossing(peer_id(session), message['edge'], message['point']) if message.get('point') else None
        target = mapped[:2] if mapped else neighbor(layout['nodes'], peer_id(session), message['edge'], message['position'])
        if message.get('point') and not mapped:
            return
        if not target or target[0] != message['target']:
            return
        key, ratio = target
        if key == self.local_id:
            self.release(True, return_edge=OPPOSITE[message['edge']], return_ratio=ratio,
                         return_point=mapped[2] if mapped else None)
            return
        destination = self.sessions.get(key)
        if not destination or not supports(destination, 'multi-v1') or not self.availability.get(key):
            return
        self.send({'type': 'standby'})
        self.participants.add(key)
        self.begin(destination, message['edge'], ratio, keep_capture=True, point=mapped[2] if mapped else None)

    def _sync_virtual_cursor(self):
        active = (self.state == 'receiving'
                  and bool(self.settings.get('virtual_cursor', True)))
        self.backend.virtual_cursor(active, *self.remote_position)

    def remote_move(self, dx, dy):
        """Queue received motion instead of replaying every sample.

        A fast drag can deliver far more move messages than the far end manages
        to inject, and each unplayed message is another step the cursor still
        owes: Windows then keeps dragging the window after the hand stopped,
        and a rubber-band selection goes on growing by itself. Summing the
        deltas and injecting once per short interval keeps the path (and the
        final position) identical while dropping only the redundant frames.
        """
        if self.state != 'receiving':
            return
        self.remote_pending[0] += dx
        self.remote_pending[1] += dy
        self.flush_remote_move()

    def flush_remote_move(self, force=False):
        now, dx, dy = self.clock(), self.remote_pending[0], self.remote_pending[1]
        if (not dx and not dy) or self.state != 'receiving':
            return
        if not force and now-self.remote_flush < self.move_interval:
            return
        self.remote_pending = [0.0, 0.0]
        self.remote_flush = now
        speed = self.settings.get('sensitivity')
        x, y = self.remote_position
        screen = self.backend.screen_info()
        x, y = project((x+dx*speed, y+dy*speed), screen)
        bounds = self.backend.monitor_at((x, y)) if self.layout() else self.backend.bounds()
        self.remote_position = x, y
        self.backend.move(x, y)
        self._sync_virtual_cursor()
        layout = self.layout()
        candidates = []
        for side in self.edge_candidates((x, y), bounds):
            outward = {'left': dx < 0, 'right': dx > 0, 'top': dy < 0, 'bottom': dy > 0}[side]
            ratio = self.edge_ratio(side, (x, y), self.backend.bounds())
            mapped = self.crossing(self.local_id, side, normalized((x, y), screen))
            target = mapped[:2] if mapped else None
            if outward and (target if layout else side == self.incoming_edge):
                candidates.append((side, ratio, target))
        # A native file drag on this receiving machine was started by the
        # controlling peer injecting button 1. That injected button must not
        # veto routing the pointer back across the edge — this is exactly why
        # secondary -> hub drags never left the secondary screen while hub ->
        # secondary drags worked fine.
        armed_drag = bool(self.cross_drag and self.cross_drag())
        blocking_buttons = (self.backend.injected_buttons - {1}) if armed_drag else self.backend.injected_buttons
        if len(candidates) == 1 and not self.backend.injected_keys and not blocking_buttons:
            side, ratio, target = candidates[0]
            contact = (side, target[0] if target else '')
            if self.route_edge != contact:
                self.route_edge = contact
                if layout and self.flow:
                    message = dict(type='route', edge=side, position=ratio, target=target[0])
                    if supports(self.session, 'monitors-v1'):
                        message['point'] = normalized((x, y), screen)
                    self.send(message)
                elif side == self.incoming_edge:
                    self.send(dict(type='return', position=ratio))
                    self.release(False)
                    if armed_drag:
                        self.auxiliary(dict(type='drag_crossed_out'))
        else:
            self.route_edge = None

    def status(self):
        health = self.health()
        if not self.health_transitions or self.health_transitions[-1]['blocker'] != health['blocker']:
            self.health_transitions.append(dict(blocker=health['blocker'], at=round(self.clock(), 3)))
        self.backend.switch_shortcut_enabled = bool(self.available and (self.peer_available or any(self.availability.values())))
        state = dict(state=self.state,
                     paused=self.paused, system_blocked=self.system_blocked,
                     connected=bool(self.session), peer_name=self.session.peer_name if self.session else '',
                     peer_available=self.peer_available, ready=bool(self.backend and self.backend.ready()),
                     error=self.error or (self.backend.error if self.backend else ''), active_peer=peer_id(self.session),
                     peers=len(self.sessions), native_paste_ready=self.paste_ready.get(peer_id(self.session), False))
        if state != self.last_status:
            self.last_status = state
            self.notify(state)

    def stop(self):
        self.command('stop')
        if self.thread:
            self.thread.join(2)
        self.backend.stop()
