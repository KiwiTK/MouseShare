"""Role control plane for sharing microphones / speakers between computers.

Oink-style audio sharing needs two halves: a role assignment (which machine
captures, which one plays, which one stays local) and a real-time audio
transport. This module owns the first half: roles are persisted, exchanged over
the encrypted control channel and exposed to the UI. The transport is plugged
in separately through ``AudioTransport`` once a platform capture backend is
available, so a missing backend never silently pretends to stream.
"""
from PySide6.QtCore import QObject

from .i18n import tr

ROLES = ('off', 'input', 'output', 'local')
ROLE_LABELS = {
    'off': tr('不参与共享'),
    'input': tr('输入端 · 采集本机麦克风／系统声音'),
    'output': tr('输出端 · 播放其他电脑的声音'),
    'local': tr('本机 · 声音只留在本机'),
}


def valid_role(value):
    return value in ROLES


def capability():
    """Report whether a capture/playback backend can stream on this platform."""
    import sys
    try:
        if sys.platform == 'win32':
            import ctypes
            ctypes.windll.winmm.waveOutGetNumDevs  # noqa: B018
        elif sys.platform == 'darwin':
            import AppKit  # noqa: F401
        else:
            return tr('Linux 音频后端待接入')
    except (ImportError, OSError, AttributeError):
        return tr('未检测到音频后端')
    # System loopback capture (WASAPI / ScreenCaptureKit) and a virtual
    # microphone device are still required for real streaming.
    return tr('角色配置已就绪；系统音频采集后端（环回录制／虚拟声卡）尚未接入，暂不会传输声音')


class AudioTransport:
    """Placeholder for the PCM stream; deliberately inert until a backend exists.

    A backend implements start(role, sink) / stop() and pushes 16-bit PCM
    frames into sink(bytes). Keeping this boundary explicit prevents the UI
    from claiming audio is shared when no device can capture it.
    """
    def __init__(self):
        self.backend = None

    def available(self):
        return self.backend is not None

    def start(self, role, sink):
        if self.backend is not None:
            self.backend.start(role, sink)

    def stop(self):
        if self.backend is not None:
            self.backend.stop()


class AudioShare(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.transport = AudioTransport()
        self.peer_roles = {}
        role = window.settings.get('audio_role', 'off')
        self.local_role = role if valid_role(role) else 'off'

    def peer_role(self, peer_id):
        return self.peer_roles.get(peer_id, 'off')

    def set_local_role(self, role):
        if not valid_role(role):
            return
        self.local_role = role
        self.window.settings.set(audio_role=role)
        self.announce()

    def set_peer_role(self, peer_id, role):
        if not valid_role(role):
            return
        roles = self.window.settings.get('audio_peer_roles', {}) or {}
        roles[peer_id] = role
        self.window.settings.set(audio_peer_roles=roles)
        self.peer_roles[peer_id] = role
        session = self.window.network.peer_session(peer_id)
        if session and session.connected:
            session.send(dict(type='audio_role', role=role, target=peer_id))

    def announce(self):
        for session in list(self.window.network.sessions.values()):
            if session.connected:
                session.send(dict(type='audio_role', role=self.local_role,
                                  target=self.window.identity.id))

    def handle_event(self, event):
        if event.get('type') == 'peer_connected':
            self.announce()
            return
        if event.get('type') != 'control_message':
            return
        message = event.get('message') or {}
        if message.get('type') != 'audio_role' or not valid_role(message.get('role')):
            return
        session = event.get('session')
        key = getattr(session, 'peer_id', '')
        if message.get('target') == self.window.identity.id:
            self.set_local_role(message['role'])
            if hasattr(self.window, 'audio_panel'):
                self.window.audio_panel.refresh_local()
        elif key:
            self.peer_roles[key] = message['role']

    def status(self):
        if not self.window.settings.get('audio_sharing', False):
            return tr('共享音频未开启')
        if not self.transport.available():
            return capability()
        inputs = [r for r in [self.local_role, *self.peer_roles.values()] if r == 'input']
        outputs = [r for r in [self.local_role, *self.peer_roles.values()] if r == 'output']
        if not inputs or not outputs:
            return tr('请至少指定一台输入端和一台输出端')
        return tr('共享音频已就绪')
