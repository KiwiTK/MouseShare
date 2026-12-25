"""Cross-screen drag & drop: the handoff is the drop, no edge hint."""
import os
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from mouseshare.config import Settings
from mouseshare.cross_drop import CrossScreenDrop
from mouseshare.drop_overlay import EdgePortal
from mouseshare.protocol import valid_input

A, B = 'a' * 64, 'b' * 64


@pytest.fixture
def rig(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.settings = Settings(tmp_path)
    window.settings.set(edge_drop=False)
    offers, messages, sends, actions, pastes = [], [], [], [], []
    peer = SimpleNamespace(peer_id=B, peer_name='Windows 台式机', connected=True,
                           peer_features=['sharing-v1'],
                           send=lambda m: messages.append(m) or True)
    window.demo = False
    window.identity = SimpleNamespace(id=A)
    window.backend = SimpleNamespace(buttons={1})
    window.engine = SimpleNamespace(state='local', flow=None, availability={B: True}, session=None)
    window.ui_state = dict(state='local', peer_available=True)
    window.network = SimpleNamespace(session=peer, sessions={B: peer})
    window.network.peer_session = window.network.sessions.get
    window.sharing = SimpleNamespace(enabled=lambda kind: True,
                                     send_files=lambda paths, **kw: sends.append((paths, kw)))
    window.share_panel = SimpleNamespace(status=QLabel())
    control = SimpleNamespace(allowed=lambda: True,
                              offer_files=lambda paths, sessions=None, **kw: offers.append(paths) or 'f'*32,
                              action=lambda *a, **kw: (actions.append(a), pastes.append(kw)))
    window.file_clipboard = control
    portal = EdgePortal(window)
    portal.timer.stop()
    receiver = CrossScreenDrop(window)
    monkeypatch.setattr('mouseshare.cross_drop.QTimer.singleShot',
                        lambda ms, fn: actions.append(('timer', fn)))
    yield SimpleNamespace(portal=portal, window=window, peer=peer, offers=offers,
                          messages=messages, sends=sends, actions=actions, pastes=pastes,
                          receiver=receiver, app=app)
    portal.close()
    window.close()


def test_cross_screen_mode_is_default_and_old_hint_is_opt_in(rig):
    assert rig.portal.cross_screen_mode()
    rig.window.settings.set(edge_drop=True)
    assert not rig.portal.cross_screen_mode()
    rig.window.settings.set(edge_drop=False, cross_screen_drag=False)
    assert not rig.portal.cross_screen_mode()


def test_native_drag_arms_edge_crossing_and_waits_for_release(rig):
    portal, window = rig.portal, rig.window
    assert not portal.cross_drag_armed()
    assert portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    assert portal.cross_drag_armed()
    window.engine.state, window.engine.session = 'sending', rig.peer
    portal.refresh()
    assert portal.active and portal.drag_paths and not rig.offers
    released = []
    window.backend.button = lambda button, down: released.append((button, down))
    portal.handle_event({'type': 'drag_release'})
    assert released == [(1, False)]
    assert len(rig.offers) == 1 and not portal.active and not portal.cross_drag_armed()


def test_handoff_delivers_files_without_showing_edge_hint(rig):
    portal, window, peer = rig.portal, rig.window, rig.peer
    assert portal.begin_drag(peer, ['/tmp/photo.png', '/tmp/notes.txt'])
    assert not portal.surface.isVisible()
    assert portal.drag_paths
    window.engine.state, window.engine.session = 'sending', peer
    assert portal._crossed()
    portal.refresh()
    assert not rig.offers, '仍按着鼠标键时只是在远端移动，不应提前投递'
    portal.handle_event({'type': 'drag_release'})
    assert rig.offers == [['/tmp/photo.png', '/tmp/notes.txt']]
    assert not rig.sends, '按需链路可用时不应直接落到接收目录'
    drop = [m for m in rig.messages if m.get('type') == 'drag_drop']
    assert len(drop) == 1 and drop[0]['count'] == 2 and drop[0]['names'] == ['photo.png', 'notes.txt']
    assert valid_input(drop[0])
    assert not portal.active and portal.drag_paths is None
    assert not portal.surface.isVisible()


def test_no_handoff_means_no_delivery(rig):
    assert rig.portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    rig.portal.refresh()  # 仍在本机
    assert not rig.offers and not rig.sends and not rig.messages


def test_falls_back_to_direct_send_when_file_clipboard_is_disabled(rig):
    rig.window.file_clipboard.allowed = lambda: False
    assert rig.portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    rig.window.engine.state, rig.window.engine.session = 'sending', rig.peer
    rig.portal.handle_event({'type': 'drag_release'})
    assert not rig.offers and len(rig.sends) == 1
    assert rig.sends[0][1]['peer_id'] == B


def test_receiver_requests_on_demand_paste_on_drop(rig):
    message = dict(type='drag_drop', drop='d'*32, count=1, names=['photo.png'])
    rig.receiver.handle_event(dict(type='control_message', session=rig.peer, message=message))
    timers = [a for a in rig.actions if a and a[0] == 'timer']
    assert len(timers) == 1
    timers[0][1]()
    assert ('paste',) in rig.actions


def test_receiver_ignores_other_control_messages(rig):
    rig.receiver.handle_event(dict(type='control_message', session=rig.peer,
                                   message=dict(type='file_offer', offer='a'*32, names=['x'], count=1)))
    assert not rig.actions


@pytest.mark.parametrize('message', [
    dict(type='drag_drop', drop='nope', count=1, names=['x']),
    dict(type='drag_drop', drop='d'*32, count=0, names=['x']),
    dict(type='drag_drop', drop='d'*32, count=5000, names=['x']),
    dict(type='drag_drop', drop='d'*32, count=1, names=[]),
])
def test_protocol_rejects_malformed_drop(message):
    assert not valid_input(message)


def test_pending_handoff_does_not_cancel_the_drag(rig):
    """Engine goes local -> pending -> sending; the old context check killed it."""
    portal, window = rig.portal, rig.window
    assert portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    window.engine.state = 'pending'
    window.engine.flow = 'f' * 32
    portal.refresh()
    assert portal.active and portal.drag_paths, 'pending 时不能把待投递的文件清掉'
    assert not rig.offers
    window.engine.state, window.engine.session = 'sending', rig.peer
    portal.refresh()
    assert portal.active and portal.drag_paths
    portal.handle_event({'type': 'drag_release'})
    assert len(rig.offers) == 1


def test_handoff_is_cancelled_when_peer_disconnects(rig):
    portal, window = rig.portal, rig.window
    assert portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    window.engine.state = 'pending'
    rig.peer.connected = False
    portal.refresh()
    assert not portal.active and portal.drag_paths is None


def test_pending_handoff_delivers_on_release_once_peer_is_set(rig):
    """A slow 'enter' handshake must not swallow the drop."""
    portal, window = rig.portal, rig.window
    assert portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    window.engine.state, window.engine.session = 'pending', rig.peer
    assert portal._crossed()
    portal.refresh()
    assert portal.active and not rig.offers
    portal.handle_event({'type': 'drag_release'})
    assert len(rig.offers) == 1 and not portal.active


def test_ole_drag_arms_edge_sensors_without_raw_input_buttons(rig, monkeypatch):
    """Windows OLE owns the button state during a native file drag."""
    from PySide6.QtCore import QRect, Qt
    import mouseshare.drop_overlay as overlay

    monkeypatch.setattr(overlay.QApplication, 'mouseButtons',
                        lambda: Qt.MouseButton.LeftButton)
    monkeypatch.setattr(rig.portal, 'screen', lambda: SimpleNamespace(
        geometry=lambda: QRect(0, 0, 1920, 1080),
        virtualGeometry=lambda: QRect(0, 0, 1920, 1080)))
    rig.window.backend.buttons = set()
    rig.portal.cooldown = 0
    rig.portal.refresh()
    assert rig.portal.sensors and all(s.isVisible() for s in rig.portal.sensors)


def test_explicit_drag_release_event_delivers_without_a_timer(rig):
    """Engine forwards the physical button-up; Qt's OLE button state is stuck."""
    from PySide6.QtCore import Qt
    import mouseshare.drop_overlay as overlay

    portal, window = rig.portal, rig.window
    assert portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    window.engine.state, window.engine.session = 'sending', rig.peer
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(overlay.QApplication, 'mouseButtons',
                            lambda: Qt.MouseButton.LeftButton)
        # Qt still claims the button is held: only the explicit event fires.
        portal.refresh()
        assert not rig.offers
        portal.handle_event(dict(type='drag_release'))
        assert len(rig.offers) == 1 and not portal.active
        assert [m['type'] for m in rig.messages].count('drag_release') == 1
        assert [m['type'] for m in rig.messages].count('drag_drop') == 1
    finally:
        monkeypatch.undo()


def test_drag_enter_announces_before_any_bytes_and_shows_preview(rig):
    portal, window = rig.portal, rig.window
    assert portal.begin_drag(rig.peer, ['/tmp/photo.png', '/tmp/notes.txt'])
    window.engine.state, window.engine.session = 'sending', rig.peer
    portal.refresh()
    enter = next(m for m in rig.messages if m['type'] == 'drag_enter')
    assert enter['count'] == 2 and enter['names'] == ['photo.png', 'notes.txt']
    assert valid_input(enter)
    assert not rig.offers, 'bytes are requested only after the release'
    rig.receiver.handle_event(dict(type='control_message', session=rig.peer, message=enter))
    assert rig.receiver.preview.isVisible(), 'the peer keeps showing the drag'
    timers = [a for a in rig.actions if a and a[0] == 'timer']
    assert not timers, 'the preview alone must not trigger a paste'


def test_receiver_pastes_once_on_release_and_hides_preview(rig, monkeypatch):
    # The destination snapshot is a platform API (Quartz / Win32). Mock it so
    # this test checks that the release-time snapshot reaches the paste call
    # instead of depending on the CI runner's OS (Linux has no drop-target API).
    captured = []
    snapshot = dict(platform='test', kind='folder', folder=None)
    monkeypatch.setattr('mouseshare.cross_drop.capture_drop_target',
                        lambda: captured.append(True) or snapshot)
    enter = dict(type='drag_enter', drop='d'*32, count=1, names=['photo.png'])
    release = dict(type='drag_release', drop='d'*32)
    drop = dict(type='drag_drop', drop='d'*32, count=1, names=['photo.png'])
    for message in (enter, release, drop):
        rig.receiver.handle_event(dict(type='control_message', session=rig.peer, message=message))
    timers = [a for a in rig.actions if a and a[0] == 'timer']
    assert len(timers) == 2, 'release waits briefly for drag_drop, then pastes'
    for _, timer in timers:
        timer()
    assert rig.actions.count(('paste',)) == 1, 'release and drop are one logical drop'
    assert captured == [True], 'the destination is captured once, at dispatch'
    assert rig.pastes[-1].get('drop') == snapshot, 'target is captured at release time'
    assert not rig.receiver.preview.isVisible()


def test_drag_cancel_hides_preview_without_pasting(rig):
    rig.receiver.handle_event(dict(type='control_message', session=rig.peer,
                                   message=dict(type='drag_enter', drop='d'*32,
                                               count=1, names=['photo.png'])))
    assert rig.receiver.preview.isVisible()
    rig.receiver.handle_event(dict(type='control_message', session=rig.peer,
                                   message=dict(type='drag_cancel', drop='d'*32)))
    assert not rig.receiver.preview.isVisible() and not rig.actions


@pytest.mark.parametrize('message', [
    dict(type='drag_release', drop='nope'),
    dict(type='drag_cancel', drop='d'*31),
    dict(type='drag_enter', drop='d'*32, count=1, names=['x', 3]),
])
def test_protocol_validates_new_drag_frames(message):
    assert not valid_input(message)


def test_drop_carries_the_exact_offer_and_offers_only_to_the_target(rig):
    """oink's DragKey: a hub must never claim a different peer's offer."""
    portal, window = rig.portal, rig.window
    assert portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    window.engine.state, window.engine.session = 'sending', rig.peer
    portal.handle_event(dict(type='drag_release'))
    drop = next(m for m in rig.messages if m['type'] == 'drag_drop')
    assert drop['offer'] == 'f' * 32 and valid_input(drop)
    assert rig.offers == [['/tmp/photo.png']]


def test_offer_is_targeted_at_the_drag_destination(rig):
    portal, window = rig.portal, rig.window
    assert portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    window.engine.state, window.engine.session = 'sending', rig.peer
    targeted = []
    window.file_clipboard.offer_files = lambda paths, sessions=None, **kw: targeted.append((sessions, kw.get('drag')))
    portal.handle_event(dict(type='drag_release'))
    assert targeted == [([rig.peer], True)]


def test_receiver_binds_the_paste_to_the_announcing_peer(rig):
    other = SimpleNamespace(peer_id='c'*64, connected=True)
    enter = dict(type='drag_enter', drop='d'*32, count=1, names=['photo.png'])
    release = dict(type='drag_release', drop='d'*32)
    drop = dict(type='drag_drop', drop='d'*32, offer='f'*32, count=1, names=['photo.png'])
    for message in (enter, release, drop):
        rig.receiver.handle_event(dict(type='control_message', session=other, message=message))
    timers = [a for a in rig.actions if a and a[0] == 'timer']
    assert len(timers) == 2
    for _, timer in timers:
        timer()
    assert rig.pastes and rig.pastes[-1]['offer'] == 'f'*32
    assert rig.pastes[-1]['session'] is other


def test_release_before_drop_still_uses_the_offer_that_arrives_in_the_hop(rig):
    enter = dict(type='drag_enter', drop='d'*32, count=1, names=['photo.png'])
    release = dict(type='drag_release', drop='d'*32)
    drop = dict(type='drag_drop', drop='d'*32, offer='a'*32, count=1, names=['photo.png'])
    rig.receiver.handle_event(dict(type='control_message', session=rig.peer, message=enter))
    rig.receiver.handle_event(dict(type='control_message', session=rig.peer, message=release))
    # drag_drop lands after the release frame, within the short waiting hop.
    rig.receiver.handle_event(dict(type='control_message', session=rig.peer, message=drop))
    timers = [a for a in rig.actions if a and a[0] == 'timer']
    for _, timer in timers:
        timer()
    assert rig.pastes[-1]['offer'] == 'a'*32


def test_protocol_rejects_a_malformed_offer_on_the_drop_frame():
    assert not valid_input(dict(type='drag_drop', drop='d'*32, offer='nope',
                                count=1, names=['photo.png']))


def _fake_drag_board(monkeypatch, paths, generation):
    board = SimpleNamespace(changeCount=lambda: generation)
    monkeypatch.setattr('mouseshare.drop_overlay.mac_drag_board', lambda: board)
    monkeypatch.setattr('mouseshare.drop_overlay.mac_drag_paths', lambda b=None: list(paths))
    monkeypatch.setattr('mouseshare.drop_overlay.native_button_held', lambda: True)
    return board


def test_native_drag_board_arms_the_cross_screen_drag(rig, monkeypatch, tmp_path):
    """A Finder drag that never reaches a Qt sensor still arms the protocol drag."""
    portal = rig.portal
    source = tmp_path / 'photo.png'
    source.write_text('x', encoding='utf-8')
    _fake_drag_board(monkeypatch, [str(source)], 7)
    regions = [(rig.peer.peer_id, 'right', None)]
    assert portal.arm_from_native_drag(regions) is True
    assert portal.drag_paths == [str(source)] and portal.session is rig.peer
    assert portal.cross_drag_armed()
    assert portal._native_drag_generation == 7
    assert not portal.arm_from_native_drag(regions), 'one generation arms at most one drag'


def test_stale_drag_pasteboard_does_not_arm_a_plain_button_hold(rig, monkeypatch, tmp_path):
    portal = rig.portal
    source = tmp_path / 'photo.png'
    source.write_text('x', encoding='utf-8')
    _fake_drag_board(monkeypatch, [str(source)], 7)
    portal._native_drag_generation = 7  # baseline recorded on the previous release
    regions = [(rig.peer.peer_id, 'right', None)]
    assert not portal.arm_from_native_drag(regions)
    assert portal.drag_paths is None and not portal.cross_drag_armed()


def test_native_drag_release_records_the_generation_baseline(rig, monkeypatch, tmp_path):
    portal = rig.portal
    source = tmp_path / 'photo.png'
    source.write_text('x', encoding='utf-8')
    _fake_drag_board(monkeypatch, [str(source)], 11)
    monkeypatch.setattr('mouseshare.drop_overlay.native_button_held', lambda: False)
    assert not portal.arm_from_native_drag([(rig.peer.peer_id, 'right', None)])
    assert portal._native_drag_generation == 11
    assert portal.drag_paths is None


def test_armed_native_drag_survives_an_incoming_hub_handoff(rig):
    """A hub 'enter' changes the engine flow; it must not disarm the drag."""
    portal, window = rig.portal, rig.window
    assert portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    assert portal.control_context == ('local', None)
    window.engine.state, window.engine.flow = 'receiving', 'e' * 32
    portal.refresh()
    assert portal.cross_drag_armed(), 'incoming handoff canceled the armed drag'
    assert portal.drag_paths == ['/tmp/photo.png']
    window.engine.state, window.engine.session = 'sending', rig.peer
    portal.refresh()
    assert portal.active and portal.drag_paths


def test_native_drag_without_an_edge_target_is_not_armed(rig, monkeypatch, tmp_path):
    portal = rig.portal
    source = tmp_path / 'photo.png'
    source.write_text('x', encoding='utf-8')
    _fake_drag_board(monkeypatch, [str(source)], 21)
    assert not portal.arm_from_native_drag([])
    assert portal.drag_paths is None


def test_native_drag_arm_requires_a_drag_board(rig, monkeypatch):
    """Non-macOS platforms have no NSDragPboard and must never arm from it."""
    monkeypatch.setattr('mouseshare.drop_overlay.native_button_held', lambda: True)
    monkeypatch.setattr('mouseshare.drop_overlay.mac_drag_board', lambda: None)
    assert not rig.portal.arm_from_native_drag([(B, 'right', None)])
    assert rig.portal.drag_paths is None


def test_native_drag_arm_uses_injected_button_while_receiving(rig, monkeypatch, tmp_path):
    """A peer dragging our mouse can arm a real NSDragPboard drag, but not a stale one."""
    source = tmp_path / 'photo.png'
    source.write_text('x', encoding='utf-8')
    _fake_drag_board(monkeypatch, [str(source)], 33)
    monkeypatch.setattr('mouseshare.drop_overlay.native_button_held', lambda: False)
    regions = [(rig.peer.peer_id, 'right', None)]
    rig.window.engine.state = 'receiving'
    assert not rig.portal.arm_from_native_drag(regions), 'button not held must not arm'
    rig.window.backend.injected_buttons = {1}
    assert rig.portal.arm_from_native_drag(regions)
    assert rig.portal.drag_paths == [str(source)]
    rig.portal.cancel()
    rig.window.backend.injected_buttons = set()
    rig.window.engine.state = 'local'
    assert not rig.portal.arm_from_native_drag(regions)


def test_native_cursor_pump_feeds_moves_when_the_hid_tap_is_silent(rig, monkeypatch, tmp_path):
    """Finder's drag session can starve the tap of mouse-dragged events."""
    import time as clock
    source = tmp_path / 'photo.png'
    source.write_text('x', encoding='utf-8')
    _fake_drag_board(monkeypatch, [str(source)], 41)
    positions = iter([(1880.0, 500.0), (1910.0, 500.0)])
    monkeypatch.setattr('mouseshare.drop_overlay.mac_cursor_position', lambda: next(positions))
    assert rig.portal.arm_from_native_drag([(rig.peer.peer_id, 'right', None)])
    moves = []
    monkeypatch.setattr(rig.window.engine, 'physical', moves.append, raising=False)
    now = clock.monotonic()
    rig.window.backend.last_local = now  # tap alive: pump must stay out of the way
    rig.portal._pump_native_drag_cursor(now)
    rig.window.backend.last_local = 0.0  # tap silent: pump takes over
    rig.portal._pump_native_drag_cursor(now)
    rig.portal._pump_native_drag_cursor(now)
    assert len(moves) == 1
    assert moves[0]['x'] == 1910.0 and moves[0]['dx'] == 30.0


def test_native_cursor_pump_is_inert_without_a_cursor_source(rig, monkeypatch):
    """Non-macOS hosts have no Quartz cursor position and must never synthesize moves."""
    monkeypatch.setattr('mouseshare.drop_overlay.mac_cursor_position', lambda: None)
    moves = []
    monkeypatch.setattr(rig.window.engine, 'physical', moves.append, raising=False)
    rig.portal._pump_native_drag_cursor(0.0)
    assert moves == []


def test_ole_drag_survives_hidden_button_without_early_edge_delivery(rig, monkeypatch):
    """Windows OLE hides the button too; the arm and the handoff must both survive."""
    monkeypatch.setattr('mouseshare.drop_overlay.native_button_held', lambda: False)
    monkeypatch.setattr('mouseshare.drop_overlay.native_cursor_position', lambda: None)
    rig.window.backend.buttons = set()
    assert rig.portal.begin_drag(rig.peer, ['/tmp/photo.png'])
    rig.portal.refresh()
    assert rig.portal.active and rig.portal.drag_paths, 'arm canceled despite grace window'
    rig.window.engine.state, rig.window.engine.session = 'sending', rig.peer
    rig.portal.refresh()
    assert rig.portal.active and not rig.offers, 'delivered at the edge before release'
    rig.portal.handle_event({'type': 'drag_release'})
    assert len(rig.offers) == 1 and not rig.portal.active


def test_finder_drag_survives_hidden_button_while_drag_board_is_alive(rig, monkeypatch, tmp_path):
    """NSDragPboard keeps a Finder drag armed when macOS reports no button at all."""
    import time as clock
    source = tmp_path / 'photo.png'
    source.write_text('x', encoding='utf-8')
    _fake_drag_board(monkeypatch, [str(source)], 7)
    native = [True]
    monkeypatch.setattr('mouseshare.drop_overlay.native_button_held', lambda: native[0])
    rig.window.backend.buttons = set()
    positions = iter([(1880.0, 500.0)] + [(1910.0, 500.0)] * 4)
    monkeypatch.setattr('mouseshare.drop_overlay.mac_cursor_position', lambda: next(positions))
    moves = []
    monkeypatch.setattr(rig.window.engine, 'physical', moves.append, raising=False)
    assert rig.portal.arm_from_native_drag([(rig.peer.peer_id, 'right', None)])
    native[0] = False  # macOS stops reporting the button during NSDraggingSession
    rig.window.backend.last_local = 0.0
    now = clock.monotonic()
    for _ in range(4):
        now += 0.2  # well past the 0.18s button-release grace period
        monkeypatch.setattr('mouseshare.drop_overlay.time.monotonic', lambda: now)
        rig.portal.refresh()
    assert rig.portal.active and rig.portal.drag_paths == [str(source)]
    assert rig.portal.released_at is None
    assert moves and moves[0]['x'] == 1910.0


def test_finder_drag_cancels_when_drag_board_ends(rig, monkeypatch, tmp_path):
    """A drop or Finder cancellation ends the drag board and clears the arm."""
    source = tmp_path / 'photo.png'
    source.write_text('x', encoding='utf-8')
    generation = [7]
    board = SimpleNamespace(changeCount=lambda: generation[0])
    monkeypatch.setattr('mouseshare.drop_overlay.mac_drag_board', lambda: board)
    monkeypatch.setattr('mouseshare.drop_overlay.mac_drag_paths',
                        lambda b=None: [str(source)] if generation[0] == 7 else [])
    native = [True]
    monkeypatch.setattr('mouseshare.drop_overlay.native_button_held', lambda: native[0])
    rig.window.backend.buttons = set()
    assert rig.portal.arm_from_native_drag([(rig.peer.peer_id, 'right', None)])
    native[0] = False
    rig.portal.refresh()
    assert rig.portal.active
    generation[0] = 8
    rig.portal.refresh()
    assert rig.portal.active, 'single lost sample must not cancel immediately'
    rig.portal.released_at -= 1.0
    rig.portal.refresh()
    assert not rig.portal.active and rig.portal.drag_paths is None


def test_native_button_held_falls_back_to_drag_session_sources(monkeypatch):
    """A Finder drag session may hide the button from the raw HID event source."""
    import sys
    import types
    from unittest.mock import patch

    from mouseshare.engine import native_button_held

    quartz = types.SimpleNamespace(
        kCGEventSourceStateHIDSystemState=1,
        kCGEventSourceStateCombinedSessionState=2,
        CGEventSourceButtonState=lambda state, button: state == 2)
    appkit = types.SimpleNamespace(
        NSEvent=types.SimpleNamespace(pressedMouseButtons=lambda: 1))
    monkeypatch.setitem(sys.modules, 'Quartz', quartz)
    monkeypatch.setitem(sys.modules, 'AppKit', appkit)
    with patch.object(sys, 'platform', 'darwin'):
        assert native_button_held()  # combined session state sees the drag
        quartz.CGEventSourceButtonState = lambda state, button: False
        assert native_button_held()  # NSEvent sees the drag
        appkit.NSEvent.pressedMouseButtons = lambda: 0
        assert not native_button_held()


def test_win_cursor_position_uses_wintypes_point_signature(monkeypatch):
    """input/windows.py sets GetCursorPos.argtypes to POINTER(wintypes.POINT).

    A locally defined POINT struct is a different ctypes type and makes Windows
    raise ctypes.ArgumentError (expected LP_POINT instance).
    """
    import ctypes
    import sys
    import types
    from ctypes import wintypes
    from unittest.mock import patch

    from mouseshare.drop_overlay import win_cursor_position

    def fake_get_cursor_pos(ptr):
        point = getattr(ptr, '_obj', None)
        assert type(point) is wintypes.POINT
        point.x, point.y = 123, 456
        return 1

    monkeypatch.setattr(ctypes, 'windll', types.SimpleNamespace(
        user32=types.SimpleNamespace(GetCursorPos=fake_get_cursor_pos)), raising=False)
    with patch.object(sys, 'platform', 'win32'):
        assert win_cursor_position() == (123.0, 456.0)
