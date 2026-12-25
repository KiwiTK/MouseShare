"""Microphone sharing: stream one computer's physical microphone to another.

Roles are independent from speaker sharing so a computer can be a speaker sink
and a microphone source at the same time:
  off     - not part of microphone sharing
  source  - capture this computer's microphone and send it to every sink peer
  sink    - accept a source stream and feed it into a virtual microphone cable
            (VB-CABLE / BlackHole), falling back to the default speaker
"""
import queue
import threading
import time

from PySide6.QtCore import QObject, Signal

from . import mic_codec, mic_demand
from .audio import AudioSender
from .audio_capture import CHANNELS, CHUNK_FRAMES, CHUNK_BYTES, playback_supported
from .i18n import tr
from .mic_capture import (MIC_ROLES, create_mic_capture, mic_capture_method,
                          mic_capture_supported, request_microphone_permission)
from .mic_playback import MicPlayback, choose_mic_output
from .network import recv_exact, recv_frame
from .protocol import ProtocolError, frame

MIC_ROLE_LABELS = {
    'off': tr('不参与共享'),
    'source': tr('麦克风源 · 发送本机麦克风'),
    'sink': tr('麦克风端 · 接收对端麦克风'),
}
VIRTUAL_MIC_SETUP = tr('在「共享麦克风」里点「一键下载并安装」装好虚拟声卡（Windows 为 VB-CABLE，macOS 为 BlackHole 2ch），再在会议软件里选择 CABLE Output / BlackHole 2ch 作为麦克风。')
DEMAND_TTL = 8.0
DEMAND_HEARTBEAT = 6.0


def valid_mic_role(value):
    return value in MIC_ROLES


class MicrophoneShare(QObject):
    """Assigns microphone roles and moves the PCM stream between computers."""

    changed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.settings = window.settings
        role = self.settings.get('mic_role', 'off')
        self.local_role = role if valid_mic_role(role) else 'off'
        stored = self.settings.get('mic_peer_roles', {}) or {}
        self.peer_roles = {key: value for key, value in stored.items()
                           if valid_mic_role(value)}
        self.peer_enabled = {}
        self.peer_demand = {}
        self.senders = {}
        self.incoming = {}
        self.local_consumer = None
        self.demand_device = ''
        self._demand_sent = {}
        self._consumer_checked_at = None
        self.lock = threading.RLock()
        self.capture = None
        self.capture_error = ''
        self.playback_error = ''
        self.stream_type = 'microphone'
        self.channels = CHANNELS
        self.chunk_bytes = CHUNK_BYTES
        self.capture_factory = create_mic_capture
        self.playback_factory = lambda rate, channels, device=None, on_error=None: MicPlayback(
            rate, channels, device=device, on_error=on_error)
        self.probe_consumer = mic_demand.consumer_active
        self.opus_available = mic_codec.opus_available
        self.encoder_factory = mic_codec.OpusEncoder
        self.decoder_factory = mic_codec.OpusDecoder
        sharing = getattr(window, 'sharing', None)
        if sharing is not None:
            sharing.mic_incoming = self.receive_stream

    @property
    def enabled(self):
        return bool(self.settings.get('mic_sharing', False))

    def peer_role(self, peer_id):
        return self.peer_roles.get(peer_id, 'off')

    def output_device(self):
        return str(self.settings.get('mic_device', '') or '')

    def set_output_device(self, value):
        self.settings.set(mic_device=str(value or ''))
        self.changed.emit()

    def _sessions(self):
        network = getattr(self.window, 'network', None)
        return list((getattr(network, 'sessions', None) or {}).values())

    def announce(self):
        for session in self._sessions():
            if getattr(session, 'connected', False):
                session.send(dict(type='mic_role', role=self.local_role,
                                  target=self.window.identity.id, enabled=self.enabled))

    def set_enabled(self, value):
        self.settings.set(mic_sharing=bool(value))
        self.capture_error = ''
        self.playback_error = ''
        if value and self.local_role == 'source':
            request_microphone_permission()
        self.announce()
        self.reconcile()

    def set_local_role(self, role):
        if not valid_mic_role(role):
            return
        self.capture_error = ''
        self.playback_error = ''
        self.local_role = role
        self.settings.set(mic_role=role)
        if role == 'source' and self.enabled:
            request_microphone_permission()
        self.announce()
        self.reconcile()

    def set_peer_role(self, peer_id, role):
        if not valid_mic_role(role):
            return
        roles = dict(self.settings.get('mic_peer_roles', {}) or {})
        roles[peer_id] = role
        self.settings.set(mic_peer_roles=roles)
        self.peer_roles[peer_id] = role
        session = self.window.network.peer_session(peer_id)
        if session and getattr(session, 'connected', False):
            session.send(dict(type='mic_role', role=role, target=peer_id,
                              enabled=self.enabled))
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
        if message.get('type') == 'mic_demand':
            session = event.get('session')
            key = getattr(session, 'peer_id', '')
            if not isinstance(key, str) or not key:
                return
            known = bool(message.get('known'))
            active = message.get('active') if known and type(message.get('active')) is bool else None
            previous = self.peer_demand.get(key)
            self.peer_demand[key] = dict(active=active, known=known, at=time.monotonic())
            if previous is None or previous.get('active') != active or previous.get('known') != known:
                self.reconcile()
            return
        if message.get('type') != 'mic_role' or not valid_mic_role(message.get('role')):
            return
        session = event.get('session')
        key = getattr(session, 'peer_id', '')
        if 'enabled' in message and isinstance(key, str) and key:
            self.peer_enabled[key] = bool(message.get('enabled'))
        if message.get('target') == self.window.identity.id:
            self.set_local_role(message['role'])
            panel = getattr(self.window, 'audio_panel', None)
            if hasattr(panel, 'refresh_local'):
                panel.refresh_local()
        elif key:
            self.peer_roles[key] = message['role']
            self.reconcile()

    # ---- sender side (this computer is the microphone source) -------------

    def _demand_blocked(self, peer_id):
        """True when the sink is connected but no app is using its virtual mic."""
        entry = self.peer_demand.get(peer_id)
        if not entry or not entry.get('known'):
            return False
        if time.monotonic() - entry.get('at', 0.0) > DEMAND_TTL:
            return False
        return entry.get('active') is False

    def _wanted(self, peer_id, session):
        if not self.enabled or self.local_role != 'source':
            return False
        if self.peer_roles.get(peer_id) != 'sink':
            return False
        if self.peer_enabled.get(peer_id) is False:
            return False
        if self._demand_blocked(peer_id):
            return False
        network = getattr(self.window, 'network', None)
        return (getattr(session, 'connected', False)
                and network is not None and network.peer_session(peer_id) is session)

    def _desired_peers(self):
        if not self.enabled or self.local_role != 'source':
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
                    sender = MicrophoneSender(self, session)
                    self.senders[key] = sender
                    sender.start()
            want_capture = bool(desired)
            if want_capture and self.capture is None and not self.capture_error:
                self._start_capture()
            elif not want_capture and self.capture is not None:
                self._stop_capture()
            if self.local_role != 'sink' or not self.enabled:
                for old in list(self.incoming.values()):
                    old.stop()
                self.incoming.clear()
        self.changed.emit()

    def _start_capture(self):
        ok, reason = mic_capture_supported()
        if not ok:
            self.capture_error = reason
            return
        if self.local_role == 'source' and self.enabled:
            request_microphone_permission()
        self.capture_error = ''
        try:
            capture = self.capture_factory(self._on_chunk, self._on_capture_error,
                                           self._on_format)
        except Exception as exc:
            self.capture_error = str(exc) or tr('无法启动麦克风采集')
            return
        self.capture = capture
        capture.start()

    def _stop_capture(self):
        capture, self.capture = self.capture, None
        if capture is not None:
            capture.stop()

    def _on_format(self, channels):
        if channels in (1, 2):
            self.channels = channels
            self.chunk_bytes = CHUNK_FRAMES * channels * 2

    def _on_chunk(self, pcm):
        with self.lock:
            senders = list(self.senders.values())
        for sender in senders:
            sender.feed(pcm)

    def _on_capture_error(self, message):
        self.capture_error = message or tr('麦克风采集已停止')
        with self.lock:
            self.capture = None
        self.changed.emit()

    def _playback_failed(self, message):
        self.playback_error = message or tr('播放共享麦克风失败')
        self.changed.emit()

    # ---- receiver side (this computer is the microphone sink) -------------

    def receive_stream(self, channel, header):
        """Data-lane thread: accept and route one microphone stream (Opus or PCM)."""
        channel.kind = 'microphone'
        sock = channel.sock
        peer = getattr(channel, 'peer_id', '')
        ok, reason = playback_supported()
        header_ok = mic_codec.valid_mic_header(header)
        opus = header_ok and header.get('version') == mic_codec.OPUS_VERSION
        detail = ''
        if not self.enabled:
            detail = tr('麦克风端未开启共享音频')
        elif self.local_role != 'sink':
            detail = tr('麦克风端未设为「麦克风端」角色')
        elif not header_ok:
            detail = tr('两端音频格式不兼容，请升级到同一版本')
        elif not ok:
            detail = reason
        elif opus and not self.opus_available():
            detail = tr('接收端缺少 Opus 解码组件，请使用安装包重新安装本软件')
        valid = not detail
        decoder = None
        if valid and opus:
            try:
                decoder = self.decoder_factory(header['channels'])
            except Exception as exc:
                valid = False
                detail = tr('无法启动 Opus 解码：{p0}', p0=str(exc)[:80])
        try:
            sock.sendall(frame(dict(type='accept', accepted=bool(valid), reason=detail)))
        except OSError:
            return
        if not valid:
            return
        device, is_virtual = choose_mic_output(self.output_device())
        try:
            playback = self.playback_factory(header['rate'], header['channels'],
                                             device=device, on_error=self._playback_failed)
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
        self.changed.emit()
        playback.start()
        stopped = getattr(channel, 'stopped', None)
        try:
            while stopped is None or not stopped.is_set():
                if opus:
                    size = int.from_bytes(recv_exact(sock, 2), 'big')
                    if size < 1 or size > header['chunk']:
                        raise ProtocolError('Invalid Opus packet size')
                    payload = recv_exact(sock, size)
                    pcm = decoder.decode(payload)
                    if pcm:
                        playback.feed(pcm)
                else:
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

    # ---- demand: only capture while a local app uses the virtual mic --------

    def _demand_targets(self):
        if not self.enabled or self.local_role != 'sink':
            return []
        targets = []
        for session in self._sessions():
            key = getattr(session, 'peer_id', '')
            if key and getattr(session, 'connected', False):
                targets.append((key, session))
        return targets

    def _probe_local_consumer(self):
        """Probe once for status + demand; returns (tri_state, device)."""
        device, is_virtual = choose_mic_output(self.output_device())
        self.demand_device = device
        state = None
        if is_virtual:
            try:
                state = self.probe_consumer(device)
            except Exception:
                state = None
        self.local_consumer = state
        self._consumer_checked_at = time.monotonic()
        return state, device

    def _consumer_state(self):
        now = time.monotonic()
        if self._consumer_checked_at is None or now - self._consumer_checked_at > 2.0:
            return self._probe_local_consumer()
        return self.local_consumer, self.demand_device

    def _send_demand(self):
        targets = self._demand_targets()
        if not targets:
            self._demand_sent.clear()
            return
        state, _device = self._probe_local_consumer()
        known = state is not None
        active = bool(state)
        now = time.monotonic()
        alive = set()
        for key, session in targets:
            alive.add(key)
            sent = self._demand_sent.get(key)
            if (sent and sent[0] == active and sent[1] == known
                    and now - sent[2] < DEMAND_HEARTBEAT):
                continue
            try:
                result = session.send(dict(type='mic_demand', target=key,
                                           known=known, active=active))
            except Exception:
                result = False
            if result is not False:
                self._demand_sent[key] = (active, known, now)
        for key in list(self._demand_sent):
            if key not in alive:
                self._demand_sent.pop(key, None)

    # ---- UI / lifecycle ----------------------------------------------------

    def tick(self):
        self._send_demand()
        with self.lock:
            desired = self._desired_peers()
            stale = [key for key, sender in self.senders.items()
                     if key not in desired or sender.session is not desired[key]]
            missing = [key for key in desired if key not in self.senders]
            needs_capture = bool(desired) and self.capture is None and not self.capture_error
            loose_playback = (self.local_role != 'sink' or not self.enabled) and bool(self.incoming)
        if stale or missing or needs_capture or loose_playback:
            self.reconcile()

    def status(self):
        if not self.enabled:
            return tr('共享麦克风未开启：打开「共享音频」开关并选择麦克风角色后开始')
        role = self.local_role
        if role == 'off':
            return tr('本机不参与共享麦克风；选择「麦克风源」或「麦克风端」后开始')
        if role == 'source':
            ok, reason = mic_capture_supported()
            if not ok:
                return reason
            if self.capture_error:
                return self.capture_error
            with self.lock:
                senders = list(self.senders.values())
            active = [s for s in senders if s.state == 'streaming']
            if active:
                names = '、'.join(getattr(s.session, 'peer_name', '') or tr('对方电脑')
                                  for s in active)
                return tr('正在把本机麦克风发送到 {p0}', p0=names)
            refused = [s.detail for s in senders if s.state in {'refused', 'retry'} and s.detail]
            if refused:
                return tr('无法发送到麦克风端：{p0}', p0=refused[0])
            if senders:
                return tr('正在连接麦克风端…')
            targets = [key for key, value in self.peer_roles.items()
                       if value == 'sink' and self.peer_enabled.get(key) is not False]
            if targets and any(self._demand_blocked(key) for key in targets):
                return tr('对端已就绪，正在等待对端的会议/录音软件使用虚拟麦克风；开始使用后会自动采集本机麦克风（当前不会占用麦克风）')
            return tr('请把另一台电脑设为「麦克风端」，并在那台电脑开启共享音频')
        ok, reason = playback_supported()
        if not ok:
            return reason
        if self.playback_error:
            return self.playback_error
        for playback in list(self.incoming.values()):
            if getattr(playback, 'error', None):
                return playback.error
            fallback = getattr(playback, 'fallback_reason', '')
            if fallback:
                return fallback + ' ' + VIRTUAL_MIC_SETUP
            if getattr(playback, 'virtual_active', False):
                return tr('正在把对端麦克风送入虚拟声卡「{p0}」，在会议软件里选择对应麦克风即可',
                          p0=getattr(playback, 'device', ''))
            return tr('正在本机扬声器播放对端麦克风（监听模式）；' + VIRTUAL_MIC_SETUP)
        state, active_device = self._consumer_state()
        if state is False and active_device:
            return tr('已就绪；请打开会议/录音软件并把麦克风选为「{p0}」，软件开始使用后才会接收对端麦克风（未使用时不会采集对端麦克风）',
                      p0=active_device)
        device, is_virtual = choose_mic_output(self.output_device())
        if is_virtual:
            return tr('等待麦克风源连接；将送入虚拟声卡「{p0}」', p0=device)
        return tr('等待麦克风源连接；未检测到虚拟声卡，将先在本机扬声器播放。' + VIRTUAL_MIC_SETUP)

    def stop(self):
        with self.lock:
            for sender in list(self.senders.values()):
                sender.stop()
            self.senders.clear()
            for playback in list(self.incoming.values()):
                playback.stop()
            self.incoming.clear()
            self.peer_demand.clear()
            self._demand_sent.clear()
            self._stop_capture()


def microphone_capability():
    """One-line description of how microphone capture works on this OS."""
    ok, reason = mic_capture_supported()
    return mic_capture_method() if ok else reason


class MicrophoneSender(AudioSender):
    """Keeps one outbound microphone stream alive; Opus when available, else PCM.

    Version 2 Opus packets are length-prefixed on the wire. When PyAV/libopus
    is unavailable (or refuses to initialise) the sender falls back to the
    version 1 raw PCM framing so the link still works.
    """

    def _work(self, channel):
        channel.kind = 'microphone'
        self._channel = channel
        sock = channel.sock
        channels = getattr(self.share, 'channels', CHANNELS)
        if channels not in (1, 2):
            channels = CHANNELS
        encoder = None
        if self.share.opus_available():
            try:
                encoder = self.share.encoder_factory(channels)
            except Exception:
                encoder = None
        use_opus = encoder is not None
        chunk_bytes = CHUNK_FRAMES * channels * 2
        header = (mic_codec.opus_header(channels) if use_opus
                  else mic_codec.pcm_header(channels, chunk_bytes))
        try:
            sock.sendall(frame(header))
            answer = recv_frame(sock)
            if answer.get('type') != 'accept' or answer.get('accepted') is not True:
                self._set('refused', answer.get('reason') or tr('对方未开启共享麦克风或不是麦克风端'))
                return
            self._set('streaming')
            while (not self._stop.is_set() and not channel.stopped.is_set()
                   and self.share._wanted(self.peer_id, self.session)):
                try:
                    chunk = self.queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                if use_opus:
                    try:
                        packets = encoder.encode(chunk)
                    except Exception:
                        packets = []
                    for payload in packets:
                        sock.sendall(mic_codec.pack_frame(payload))
                else:
                    sock.sendall(chunk)
        except Exception as exc:
            self._set('retry', str(exc))
        finally:
            self._channel = None
            if self.state == 'streaming':
                self.state = 'connecting'
