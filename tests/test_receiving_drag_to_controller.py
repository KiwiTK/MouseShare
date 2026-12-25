"""End-to-end: a file drag started on a *receiving* peer reaches the controller.

This is the asymmetric case that used to fail forever: the controlling machine
injects button 1 into the receiving peer to start Finder/Explorer's native
drag, then moves its own physical pointer back across the edge. The receiving
peer must be allowed to route that edge crossing despite the injected button,
hand the pointer back, publish its file offer, and let the controller's own
physical button-up complete the drop at the controller's cursor.
"""
import os
import time
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from mouseshare.config import Settings
from mouseshare.cross_drop import CrossScreenDrop
from mouseshare.drop_overlay import EdgePortal
from mouseshare.engine import Engine
from mouseshare.input.base import NullBackend
from mouseshare.network import Network
from mouseshare.security import Identity


def wait_for(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError('cross-screen drag handoff timed out')


def make_node(path, name, side, monkeypatch, pastes):
    QApplication.instance() or QApplication([])
    settings = Settings(path)
    settings.set(name=name, side=side, edge_drop=False, cross_screen_drag=True)
    identity = Identity(settings.directory)
    host = QWidget()
    host.demo = False
    host.settings = settings
    host.identity = identity
    host.ui_state = dict(state='local', peer_available=True)
    host.share_panel = SimpleNamespace(status=QLabel())
    window_events = []

    engine = Engine(settings, local_id=identity.id,
                    auxiliary=lambda e: window_events.append(e))
    host.engine = engine
    host.backend = NullBackend(engine.enqueue)
    host.backend.running = True
    engine.backend = host.backend

    def deliver(event):
        if getattr(host, 'file_clipboard', None):
            host.file_clipboard.handle_event(event)
        if getattr(host, 'cross_drop', None):
            host.cross_drop.handle_event(event)
        if getattr(host, 'edge_portal', None):
            if (event.get('type') in {'drag_release', 'drag_crossed_out'}
                    or (event.get('message') or {}).get('type') == 'drag_end'):
                host.edge_portal.handle_event(event)

    def process_events():
        while window_events:
            deliver(window_events.pop(0))

    network = Network(identity, settings, lambda s: s.approve(True),
                      lambda s: engine.enqueue({'type': 'connected', 'session': s}),
                      lambda s, m: engine.enqueue({'type': 'network', 'session': s, 'message': m}),
                      lambda s, m: engine.enqueue({'type': 'disconnected', 'session': s}),
                      port=0, bind_host='127.0.0.1')
    host.network = network
    host.sharing = SimpleNamespace(enabled=lambda kind: True,
                                   send_files=lambda paths, **kw: None)
    host.file_clipboard = SimpleNamespace(
        handle_event=lambda e: None,
        allowed=lambda: True,
        offer_files=lambda paths, sessions=None, **kw: 'f' * 32,
        action=lambda *a, **kw: pastes.append((a, kw)))
    portal = EdgePortal(host)
    portal.timer.stop()
    host.edge_portal = portal
    engine.cross_drag = portal.cross_drag_armed
    host.cross_drop = CrossScreenDrop(host)
    engine.start()
    network.start()
    monkeypatch.setattr('mouseshare.cross_drop.QTimer.singleShot', lambda ms, fn: fn())
    monkeypatch.setattr('mouseshare.cross_drop.capture_drop_target',
                        lambda: {'platform': 'win32', 'kind': 'folder', 'folder': 'C:\\Desktop'})
    return SimpleNamespace(host=host, engine=engine, network=network,
                           portal=portal, process_events=process_events)


def test_secondary_to_hub_drag_completes_on_controller_release(tmp_path, monkeypatch):
    monkeypatch.setattr('mouseshare.drag_diag.data_dir', lambda: tmp_path)
    controller_pastes, secondary_pastes = [], []
    hub = make_node(tmp_path / 'hub', 'Hub', 'right', monkeypatch, controller_pastes)
    secondary = make_node(tmp_path / 'secondary', 'Secondary', 'left', monkeypatch, secondary_pastes)

    def pump_wait_for(predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            secondary.process_events()
            hub.process_events()
            if predicate():
                return
            time.sleep(0.01)
        raise AssertionError('cross-screen drag handoff timed out')

    try:
        hub.network.connect('127.0.0.1', secondary.network.port, secondary.network.identity.id)
        wait_for(lambda: hub.engine.peer_available and secondary.engine.peer_available)
        for session in list(hub.network.sessions.values()) + list(secondary.network.sessions.values()):
            session.peer_features = list(set(getattr(session, 'peer_features', [])) | {'sharing-v1'})

        # Hub's physical pointer crosses onto the secondary peer.
        hub.engine.enqueue({'type': 'move', 'x': 1919, 'y': 500, 'dx': 8, 'dy': 0})
        wait_for(lambda: hub.engine.state == 'sending' and secondary.engine.state == 'receiving')
        hub.engine.enqueue({'type': 'button', 'button': 1, 'down': True})
        wait_for(lambda: 1 in secondary.host.backend.injected_buttons)
        secondary.process_events()

        session = secondary.network.peer_session(hub.network.identity.id)
        assert session is not None
        assert secondary.portal.begin_drag(session, ['/tmp/photo.png'])
        assert secondary.portal.cross_drag_armed()

        # Hub drags back toward its own screen while still holding button 1.
        # The injected button used to veto the receiving peer's route message.
        for _ in range(6):
            hub.engine.enqueue({'type': 'move', 'x': 0, 'y': 0, 'dx': -60, 'dy': 0})
            secondary.process_events()
        pump_wait_for(lambda: hub.engine.state == 'local' and secondary.engine.state == 'local')
        pump_wait_for(lambda: hub.host.cross_drop.awaiting_local_release)
        assert secondary.portal._awaiting_remote_release

        # Hub's physical button-up is the drop, at the hub's current cursor.
        hub.engine.enqueue({'type': 'button', 'button': 1, 'down': False})
        pump_wait_for(lambda: bool(controller_pastes))
        assert controller_pastes[0][1]['offer'] == 'f' * 32
        assert controller_pastes[0][1]['session'] is not None
        assert hub.host.cross_drop.delivered
        assert not secondary_pastes
        pump_wait_for(lambda: not secondary.portal._awaiting_remote_release
                      and not secondary.portal.active)
    finally:
        hub.engine.stop()
        secondary.engine.stop()
        hub.network.stop()
        secondary.network.stop()
        hub.portal.close()
        secondary.portal.close()
        hub.host.close()
        secondary.host.close()


def test_secondary_to_hub_drag_with_layout_uses_route_branch(tmp_path, monkeypatch):
    """With a configured desktop layout the return trip sends 'route', not 'return'."""
    monkeypatch.setattr('mouseshare.drag_diag.data_dir', lambda: tmp_path)
    controller_pastes, secondary_pastes = [], []
    hub = make_node(tmp_path / 'hub', 'Hub', 'right', monkeypatch, controller_pastes)
    secondary = make_node(tmp_path / 'secondary', 'Secondary', 'left', monkeypatch, secondary_pastes)
    hub.engine.settings.set(desktop_layout=dict(
        enabled=True, revision=1, author=hub.network.identity.id,
        nodes={hub.network.identity.id: dict(x=0, y=0, w=1920, h=1080),
               secondary.network.identity.id: dict(x=1920, y=0, w=1920, h=1080)}))

    def pump_wait_for(predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            secondary.process_events()
            hub.process_events()
            if predicate():
                return
            time.sleep(0.01)
        raise AssertionError('cross-screen drag handoff timed out')

    try:
        hub.network.connect('127.0.0.1', secondary.network.port, secondary.network.identity.id)
        wait_for(lambda: hub.engine.peer_available and secondary.engine.peer_available)
        for session in list(hub.network.sessions.values()) + list(secondary.network.sessions.values()):
            session.peer_features = list(set(getattr(session, 'peer_features', [])) | {'sharing-v1'})

        hub.engine.enqueue({'type': 'move', 'x': 1919, 'y': 500, 'dx': 8, 'dy': 0})
        wait_for(lambda: hub.engine.state == 'sending' and secondary.engine.state == 'receiving')
        pump_wait_for(lambda: bool(secondary.engine.layout()))
        hub.engine.enqueue({'type': 'button', 'button': 1, 'down': True})
        wait_for(lambda: 1 in secondary.host.backend.injected_buttons)
        secondary.process_events()

        session = secondary.network.peer_session(hub.network.identity.id)
        assert secondary.portal.begin_drag(session, ['/tmp/photo.png'])

        for _ in range(6):
            hub.engine.enqueue({'type': 'move', 'x': 0, 'y': 0, 'dx': -60, 'dy': 0})
            secondary.process_events()
        pump_wait_for(lambda: hub.host.cross_drop.awaiting_local_release)
        assert secondary.portal._awaiting_remote_release

        hub.engine.enqueue({'type': 'button', 'button': 1, 'down': False})
        pump_wait_for(lambda: bool(controller_pastes))
        assert controller_pastes[0][1]['offer'] == 'f' * 32
        assert not secondary_pastes
        pump_wait_for(lambda: not secondary.portal._awaiting_remote_release
                      and not secondary.portal.active)
    finally:
        hub.engine.stop()
        secondary.engine.stop()
        hub.network.stop()
        secondary.network.stop()
        hub.portal.close()
        secondary.portal.close()
        hub.host.close()
        secondary.host.close()
