"""Speaker sharing: stream one computer's system sound to another computer.

Roles, per computer:
  off     - not part of audio sharing
  input   - speaker source: captures this computer's system sound (Windows
            WASAPI loopback / macOS ScreenCaptureKit) and streams 48 kHz stereo
            PCM over an encrypted data lane to every computer set as output
  output  - speaker sink: accepts a source stream and plays it on the default
            speaker
  local   - this computer's sound stays local

Shared microphone capture is not part of this module yet.
"""
import queue
import sys
import threading

from PySide6.QtCore import QObject, Signal

from .audio_capture import (CHANNELS, CHUNK_BYTES, SAMPLE_RATE, capture_method,
                            capture_supported, create_capture, playback_supported,
                            screen_capture_allowed)
from .audio_playback import SpeakerPlayback
from .i18n import tr
from .network import recv_exact, recv_frame
from .protocol import ProtocolError, frame

ROLES = ('off', 'input', 'output', 'local')
ROLE_LABELS = {
    'off': tr('不参与共享'),
    'input': tr('扬声器源 · 采集本机系统声音'),
    'output': tr('扬声器端 · 播放源电脑的声音'),
    'local': tr('本机 · 声音只留在本机'),
}
MAX_AUDIO_CHUNK = 65536
PERMISSION_TEXT = tr('需要开启系统「屏幕录制」权限才能采集本机声音：请点击顶栏「系统权限」，一次性开启辅助功能、输入监控与屏幕录制三项，然后点击「重启 MouseShare」')


def valid_role(value):
    return value in ROLES


def valid_pcm_header(header):
    """Common 16-bit PCM wire header for speaker and microphone streams."""
    rate, channels, bits, chunk = (header.get('rate'), header.get('channels'),
                                   header.get('bits'), header.get('chunk'))
    return (header.get('version') == 1
            and type(rate) is int and 8000 <= rate <= 192000
            and channels in (1, 2) and bits == 16
            and type(chunk) is int and 64 <= chunk <= MAX_AUDIO_CHUNK
            and chunk % (channels * 2) == 0)


def capability():
    """One-line description of how system sound is captured on this OS."""
    return capture_method()


class AudioShare(QObject):
    """Assigns speaker roles and moves the PCM stream between paired computers."""

    changed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.settings = window.settings
        role = self.settings.get('audio_role', 'off')
        self.local_role = role if valid_role(role) else 'off'
        stored = self.settings.get('audio_peer_roles', {}) or {}
        self.peer_roles = {key: value for key, value in stored.items() if valid_role(value)}
        self.peer_enabled = {}
        self.senders = {}
        self.incoming = {}
        self.lock = threading.RLock()
        self.capture = None
        self.capture_error = ''
        self.playback_error = ''
        self.stream_type = 'audio'
        self.channels = CHANNELS
        self.chunk_bytes = CHUNK_BYTES
        self.capture_factory = create_capture
        self.playback_factory = lambda rate, channels: SpeakerPlayback(rate, channels, self._playback_failed)
        sharing = getattr(window, 'sharing', None)
        if sharing is not None:
            sharing.audio_incoming = self.receive_stream

    @property
    def enabled(self):
        return bool(self.settings.get('audio_sharing', False))

    def peer_role(self, peer_id):
        return self.peer_roles.get(peer_id, 'off')

    def needs_screen_permission(self):
        return (sys.platform == 'darwin' and self.enabled and self.local_role == 'input'
                and capture_supported()[0] and not screen_capture_allowed())

    def _sessions(self):
        network = getattr(self.window, 'network', None)
        return list((getattr(network, 'sessions', None) or {}).values())

    def announce(self):
        for session in self._sessions():
            if getattr(session, 'connected', False):
                session.send(dict(type='audio_role', role=self.local_role,
                                  target=self.window.identity.id, enabled=self.enabled))

    def set_enabled(self, value):
        self.settings.set(audio_sharing=bool(value))
        self.capture_error = ''
        self.playback_error = ''
        self.announce()
        self.reconcile()

    def set_local_role(self, role):
        if not valid_role(role):
            return
        self.capture_error = ''
        self.playback_error = ''
        self.local_role = role
        self.settings.set(audio_role=role)
        self.announce()
        self.reconcile()

    def set_peer_role(self, peer_id, role):
        if not valid_role(role):
            return
        roles = dict(self.settings.get('audio_peer_roles', {}) or {})
        roles[peer_id] = role
        self.settings.set(audio_peer_roles=roles)
        self.peer_roles[peer_id] = role
        session = self.window.network.peer_session(peer_id)
        if session and getattr(session, 'connected', False):
            session.send(dict(type='audio_role', role=role, target=peer_id, enabled=self.enabled))
        self.reconcile()

    def handle_event(self, event):
        kind = event.get('type')
        if kind == 'peer_connected':
            self.announce()
            self.reconcile()
            return
        if kind != 'control_message':
            return
        message = event.get('message') or {}
        if message.get('type') != 'audio_role' or not valid_role(message.get('role')):
            return
        session = event.get('session')
        key = getattr(session, 'peer_id', '')
        if 'enabled' in message and isinstance(key, str) and key:
            self.peer_enabled[key] = bool(message.get('enabled'))
        if message.get('target') == self.window.identity.id:
            self.set_local_role(message['role'])
            if hasattr(self.window, 'audio_panel'):
                self.window.audio_panel.refresh_local()
        elif key:
            self.peer_roles[key] = message['role']
            self.reconcile()

    # ---- sender side (this computer is the speaker source) -----------------

    def _wanted(self, peer_id, session):
        if not self.enabled or self.local_role != 'input':
            return False
        if self.peer_roles.get(peer_id) != 'output':
            return False
        if self.peer_enabled.get(peer_id) is False:
            return False
        network = getattr(self.window, 'network', None)
        return (getattr(session, 'connected', False)
                and network is not None and network.peer_session(peer_id) is session)

    def _desired_peers(self):
        if not self.enabled or self.local_role != 'input':
            return {}
        desired = {}
        for session in self._sessions():
            key = getattr(session, 'peer_id', '')
            if key and self._wanted(key, session):
                desired[key] = session
        return desired

    def reconcile(self):
        with self.lock:
            desired = self._desired_peers()
            for key in list(self.senders):
                sender = self.senders[key]
                if key not in desired or sender.session is not desired[key]:
                    self.senders.pop(key).stop()
            for key, session in desired.items():
                if key not in self.senders:
                    sender = AudioSender(self, session)
                    self.senders[key] = sender
                    sender.start()
            want_capture = bool(desired)
            if want_capture and self.capture is None and not self.capture_error:
                self._start_capture()
            elif not want_capture and self.capture is not None:
                self._stop_capture()
            if self.local_role != 'output' or not self.enabled:
                for old in list(self.incoming.values()):
                    old.stop()
                self.incoming.clear()
        self.changed.emit()

    def _start_capture(self):
        ok, reason = capture_supported()
        if not ok:
            self.capture_error = reason
            return
        if self.needs_screen_permission():
            self.capture_error = PERMISSION_TEXT
            return
        self.capture_error = ''
        try:
            capture = self.capture_factory(self._on_chunk, self._on_capture_error)
        except Exception as exc:
            self.capture_error = str(exc) or tr('无法启动系统声音采集')
            return
        self.capture = capture
        capture.start()

    def _stop_capture(self):
        capture, self.capture = self.capture, None
        if capture is not None:
            capture.stop()

    def _on_chunk(self, pcm):
        with self.lock:
            senders = list(self.senders.values())
        for sender in senders:
            sender.feed(pcm)

    def _on_capture_error(self, message):
        self.capture_error = message or tr('系统声音采集已停止')
        with self.lock:
            self.capture = None
        self.changed.emit()

    def _playback_failed(self, message):
        self.playback_error = message or tr('播放共享声音失败')
        self.changed.emit()

    # ---- receiver side (this computer is the speaker sink) -----------------

    def _valid_header(self, header):
        return valid_pcm_header(header)

    def receive_stream(self, channel, header):
        """Data-lane thread: accept and play one PCM stream."""
        channel.kind = 'audio'
        sock = channel.sock
        peer = getattr(channel, 'peer_id', '')
        ok, reason = playback_supported()
        valid = (self.enabled and self.local_role == 'output'
                 and self._valid_header(header) and ok)
        if ok is False and self.enabled and self.local_role == 'output':
            self.playback_error = reason
        # Tell the source exactly why it was refused; the source shows this in
        # its status line, so a silent failure becomes a diagnosable one.
        detail = ''
        if not self.enabled:
            detail = tr('扬声器端未开启共享音频')
        elif self.local_role != 'output':
            detail = tr('扬声器端未设为「扬声器端」角色')
        elif not self._valid_header(header):
            detail = tr('两端音频格式不兼容，请升级到同一版本')
        elif not ok:
            detail = reason
        try:
            sock.sendall(frame(dict(type='accept', accepted=bool(valid), reason=detail)))
        except OSError:
            return
        if not valid:
            return
        try:
            playback = self.playback_factory(header['rate'], header['channels'])
        except Exception as exc:
            self.playback_error = str(exc)
            return
        with self.lock:
            previous = list(self.incoming.values())
            self.incoming.clear()
            self.incoming[peer] = playback
        for old in previous:
            old.stop()
        self.playback_error = ''
        playback.start()
        self.changed.emit()
        stopped = getattr(channel, 'stopped', None)
        try:
            while stopped is None or not stopped.is_set():
                pcm = recv_exact(sock, header['chunk'])
                playback.feed(pcm)
        except (OSError, ProtocolError, ValueError):
            pass
        finally:
            with self.lock:
                if self.incoming.get(peer) is playback:
                    self.incoming.pop(peer, None)
            playback.stop()
            self.changed.emit()

    # ---- UI / lifecycle ----------------------------------------------------

    def tick(self):
        with self.lock:
            desired = self._desired_peers()
            stale = [key for key, sender in self.senders.items()
                     if key not in desired or sender.session is not desired[key]]
            missing = [key for key in desired if key not in self.senders]
            needs_capture = bool(desired) and self.capture is None and not self.capture_error
            loose_playback = (self.local_role != 'output' or not self.enabled) and bool(self.incoming)
        if stale or missing or needs_capture or loose_playback:
            self.reconcile()

    def status(self):
        if not self.enabled:
            return tr('共享音频未开启：打开开关并选择本机角色后开始')
        role = self.local_role
        if role == 'off':
            return tr('本机不参与共享音频；选择「扬声器源」或「扬声器端」后开始')
        if role == 'local':
            return tr('本机声音留在本机，不共享')
        if role == 'input':
            ok, reason = capture_supported()
            if not ok:
                return reason
            if self.capture_error:
                return self.capture_error
            if self.needs_screen_permission():
                return PERMISSION_TEXT
            with self.lock:
                senders = list(self.senders.values())
            active = [s for s in senders if s.state == 'streaming']
            if active:
                names = '、'.join(getattr(s.session, 'peer_name', '') or tr('对方电脑') for s in active)
                return tr('正在把本机系统声音发送到 {p0}', p0=names)
            targets = [key for key, value in self.peer_roles.items() if value == 'output']
            refused = [s.detail for s in senders if s.state in {'refused', 'retry'} and s.detail]
            if refused:
                return tr('无法发送到扬声器端：{p0}', p0=refused[0])
            if senders:
                return tr('正在连接扬声器端…')
            if targets and all(self.peer_enabled.get(key) is False for key in targets):
                return tr('对方未开启共享音频；请在扬声器端打开「共享音频」开关')
            return tr('请把另一台电脑设为「扬声器端」，并在那台电脑开启共享音频')
        ok, reason = playback_supported()
        if not ok:
            return reason
        if not self.playback_error:
            for playback in list(self.incoming.values()):
                if getattr(playback, 'error', None):
                    self.playback_error = playback.error
                    break
        if self.playback_error:
            return self.playback_error
        if self.incoming:
            names = []
            for key in list(self.incoming):
                network = getattr(self.window, 'network', None)
                session = network.peer_session(key) if network is not None else None
                names.append(getattr(session, 'peer_name', '') or tr('源电脑'))
            return tr('正在播放 {p0} 的声音', p0='、'.join(names))
        return tr('等待扬声器源连接；请确保源电脑选择「扬声器源」并开启共享音频')

    def stop(self):
        with self.lock:
            for sender in list(self.senders.values()):
                sender.stop()
            self.senders.clear()
            for playback in list(self.incoming.values()):
                playback.stop()
            self.incoming.clear()
            self._stop_capture()


class AudioSender:
    """Keeps one outbound PCM stream alive to one speaker computer."""

    def __init__(self, share, session):
        self.share = share
        self.session = session
        self.peer_id = getattr(session, 'peer_id', '')
        self.queue = queue.Queue(maxsize=8)
        self.state = 'connecting'
        self.detail = ''
        self._stop = threading.Event()
        self._channel = None
        self._thread = threading.Thread(target=self._run, daemon=True, name='audio-send')

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        channel, self._channel = self._channel, None
        if channel is not None:
            try:
                channel.stop()
            except OSError:
                pass

    def feed(self, pcm):
        if self.state != 'streaming':
            return
        try:
            self.queue.put_nowait(pcm)
        except queue.Full:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                return
            try:
                self.queue.put_nowait(pcm)
            except queue.Full:
                pass

    def _set(self, state, detail=''):
        if self.state != state or self.detail != detail:
            self.state, self.detail = state, detail
            self.share.changed.emit()

    def _run(self):
        backoff = 1.0
        while not self._stop.is_set() and self.share._wanted(self.peer_id, self.session):
            try:
                self.share.window.network.data_connection(self._work, self.peer_id)
            except Exception as exc:
                self._set('retry', str(exc))
            if self._stop.is_set() or not self.share._wanted(self.peer_id, self.session):
                break
            if self.state == 'streaming':
                self.state = 'connecting'
            self._stop.wait(backoff)
            backoff = min(backoff * 2.0, 8.0)

    def _work(self, channel):
        channel.kind = getattr(self.share, 'stream_type', 'audio')
        self._channel = channel
        sock = channel.sock
        try:
            sock.sendall(frame(dict(type=getattr(self.share, 'stream_type', 'audio'),
                                    version=1, rate=SAMPLE_RATE,
                                    channels=getattr(self.share, 'channels', CHANNELS),
                                    bits=16,
                                    chunk=getattr(self.share, 'chunk_bytes', CHUNK_BYTES))))
            answer = recv_frame(sock)
            if answer.get('type') != 'accept' or answer.get('accepted') is not True:
                self._set('refused', answer.get('reason') or tr('对方未开启共享音频或不是扬声器端'))
                return
            self._set('streaming')
            while (not self._stop.is_set() and not channel.stopped.is_set()
                   and self.share._wanted(self.peer_id, self.session)):
                try:
                    chunk = self.queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                sock.sendall(chunk)
        except Exception as exc:
            self._set('retry', str(exc))
        finally:
            self._channel = None
            if self.state == 'streaming':
                self.state = 'connecting'
