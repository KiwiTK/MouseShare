"""Receiver-side virtual cursor gating (Windows hides pointer with no HID mouse)."""
from mouseshare.config import Settings
from mouseshare.engine import Engine
from mouseshare.input.base import NullBackend


class RecordingBackend(NullBackend):
    def __init__(self):
        super().__init__(lambda event: True)
        self.running = True
        self.moves = []
        self.cursor_calls = []

    def move(self, x, y):
        self.moves.append((x, y))

    def virtual_cursor(self, active, x, y):
        super().virtual_cursor(active, x, y)
        self.cursor_calls.append((bool(active), x, y))


class FakeSession:
    peer_name = "Peer"

    def __init__(self):
        self.messages = []

    def send(self, message):
        self.messages.append(message)
        return True


def setup(tmp_path, **defaults):
    settings = Settings(tmp_path)
    for key, value in defaults.items():
        settings.set(**{key: value})
    now = [100.0]
    engine = Engine(settings, clock=lambda: now[0])
    engine.backend = RecordingBackend()
    engine.session = FakeSession()
    engine.peer_available = True
    return engine, now


def test_virtual_cursor_activates_on_receiving_and_tracks_motion(tmp_path):
    engine, now = setup(tmp_path, virtual_cursor=True)
    engine.receive({"type": "enter", "edge": "right", "position": 0.5})
    assert engine.state == "receiving"
    assert engine.backend.virtual_cursor_active is True
    assert engine.backend.cursor_calls[-1][0] is True
    now[0] += 1
    engine.remote_move(40, 20)
    engine.tick()
    active, x, y = engine.backend.cursor_calls[-1]
    assert active is True
    assert (x, y) == engine.remote_position == engine.backend.moves[-1]


def test_virtual_cursor_hidden_when_switch_disabled(tmp_path):
    engine, _ = setup(tmp_path, virtual_cursor=False)
    engine.receive({"type": "enter", "edge": "right", "position": 0.5})
    assert engine.state == "receiving"
    assert engine.backend.virtual_cursor_active is False
    assert all(not active for active, _, _ in engine.backend.cursor_calls)


def test_virtual_cursor_hidden_on_release_and_standby(tmp_path):
    engine, _ = setup(tmp_path, virtual_cursor=True)
    engine.receive({"type": "enter", "edge": "right", "position": 0.5})
    assert engine.backend.virtual_cursor_active is True
    engine.receive({"type": "standby"})
    assert engine.state == "standby"
    assert engine.backend.virtual_cursor_active is False
    assert engine.backend.cursor_calls[-1] == (False, 0, 0)


def test_virtual_cursor_hidden_on_release(tmp_path):
    engine, _ = setup(tmp_path, virtual_cursor=True)
    engine.receive({"type": "enter", "edge": "right", "position": 0.5})
    assert engine.backend.virtual_cursor_active is True
    engine.release(False)
    assert engine.backend.virtual_cursor_active is False
