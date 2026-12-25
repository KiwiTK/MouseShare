"""Speaker sharing: role control, PCM streaming over the data lane, playback."""
import os
import threading
import time
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PySide6.QtWidgets import QApplication, QWidget

import mouseshare.audio as audio_module
from mouseshare.audio import (CHANNELS, CHUNK_BYTES, ROLES, SAMPLE_RATE, AudioShare,
                              capability, valid_role)
from mouseshare.audio_capture import (AudioCaptureError, MacScreenCapture,
                                      float_to_pcm16, create_capture, loopback_microphone)
from mouseshare.audio_playback import (MAX_BUFFERED_CHUNKS, MAX_PLAYER_BLOCKSIZE,
                                        SpeakerPlayback, player_blocksize)
from mouseshare.audio_ui import AudioPanel
from mouseshare.config import Settings
from mouseshare.protocol import decode, frame, valid_input

A, B = 'a' * 64, 'b' * 64


def wait_for(condition, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class FakeCapture:
    def __init__(self, on_chunk, on_error):
        self.on_chunk, self.on_error = on_chunk, on_error
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def alive(self):
        return self.started and not self.stopped


class FakePlayback:
    def __init__(self, rate, channels):
        self.rate, self.channels = rate, channels
        self.chunks = []
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def feed(self, pcm):
        self.chunks.append(pcm)

    def stop(self):
        self.stopped = True


class FakeSocket:
    def __init__(self, incoming=b''):
        self.incoming = bytearray(incoming)
        self.sent = []

    def sendall(self, data):
        self.sent.append(bytes(data))

    def recv(self, size):
        if not self.incoming:
            return b''
        data = bytes(self.incoming[:size])
        del self.incoming[:size]
        return data


class FakeChannel:
    def __init__(self, incoming=b''):
        self.sock = FakeSocket(incoming)
        self.stopped = threading.Event()
        self.kind = None
        self.peer_id = B

    def stop(self):
        self.stopped.set()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_module, 'capture_supported', lambda: (True, ''))
    monkeypatch.setattr(audio_module, 'playback_supported', lambda: (True, ''))
    monkeypatch.setattr(audio_module, 'screen_capture_allowed', lambda: True)
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.settings = Settings(tmp_path)
    window.identity = SimpleNamespace(id=A)
    messages, data_calls = [], []
    gate = threading.Event()
    peer = SimpleNamespace(peer_id=B, peer_name='Windows 台式机', connected=True, peer_features=['sharing-v1'],
                           send=lambda m: messages.append(m) or True)
    window.network = SimpleNamespace(
        sessions={B: peer}, peer_session=lambda key: peer if key == B else None,
        data_connection=lambda work, peer_id: (data_calls.append((peer_id, work)), gate.wait(10)))
    share = AudioShare(window)
    window.audio_share = share
    share.capture_factory = lambda on_chunk, on_error: FakeCapture(on_chunk, on_error)
    share.playback_factory = lambda rate, channels: FakePlayback(rate, channels)
    panel = AudioPanel(window)
    window.audio_panel = panel
    yield SimpleNamespace(window=window, share=share, panel=panel, peer=peer,
                          messages=messages, data_calls=data_calls, gate=gate, app=app)
    share.stop()
    gate.set()
    window.close()


def start_input(rig):
    rig.window.settings.set(audio_sharing=True)
    rig.share.set_local_role('input')
    rig.share.set_peer_role(B, 'output')


def test_protocol_accepts_only_well_formed_roles():
    assert valid_input(dict(type='audio_role', role='input', target=A))
    assert valid_input(dict(type='audio_role', role='local', target=B, enabled=True))
    assert valid_input(dict(type='audio_role', role='output', target=A, enabled=False))
    for bad in [dict(type='audio_role', role='speaker', target=A),
                dict(type='audio_role', role='input', target='short'),
                dict(type='audio_role', target=A),
                dict(type='audio_role', role='input', target=A, enabled='yes')]:
        assert not valid_input(bad)


def test_roles_are_limited_to_the_documented_set():
    assert ROLES == ('off', 'input', 'output', 'local')
    assert valid_role('output') and not valid_role('speaker')
    text = capability()
    assert any(fragment in text for fragment in ('ScreenCaptureKit', 'WASAPI', 'Windows 与 macOS', '暂不支持'))


def test_local_role_persists_and_is_announced(rig):
    rig.panel.local.setCurrentIndex(rig.panel.local.findData('input'))
    assert rig.share.local_role == 'input'
    assert rig.window.settings.get('audio_role') == 'input'
    assert any(m.get('type') == 'audio_role' and m['role'] == 'input' and m['target'] == A
               and m.get('enabled') is False for m in rig.messages)
    labels = [rig.panel.local.itemText(i) for i in range(rig.panel.local.count())]
    assert any('扬声器源' in label for label in labels)
    assert any('扬声器端' in label for label in labels)


def test_assigning_a_peer_role_sends_it_to_that_computer(rig):
    assert B in rig.panel.rows
    combo = rig.panel.rows[B][1]
    combo.setCurrentIndex(combo.findData('output'))
    assert rig.share.peer_role(B) == 'output'
    assert rig.window.settings.get('audio_peer_roles')[B] == 'output'
    assert any(m.get('type') == 'audio_role' and m['role'] == 'output' and m['target'] == B
               for m in rig.messages)


def test_remote_role_change_updates_this_computer(rig):
    rig.share.handle_event(dict(type='control_message', session=rig.peer,
                                message=dict(type='audio_role', role='output', target=A)))
    assert rig.share.local_role == 'output'
    assert rig.panel.local.currentData() == 'output'
    assert rig.window.settings.get('audio_role') == 'output'


def test_remote_enabled_flag_gates_the_sender(rig):
    start_input(rig)
    rig.share.handle_event(dict(type='control_message', session=rig.peer,
                                message=dict(type='audio_role', role='output', target=B, enabled=False)))
    assert B not in rig.share.senders
    assert '对方未开启共享音频' in rig.share.status()
    rig.share.handle_event(dict(type='control_message', session=rig.peer,
                                message=dict(type='audio_role', role='output', target=B, enabled=True)))
    assert B in rig.share.senders


def test_input_role_starts_capture_and_streams_pcm_to_output_peer(rig):
    start_input(rig)
    assert B in rig.share.senders
    capture = rig.share.capture
    assert isinstance(capture, FakeCapture) and capture.started

    sender = rig.share.senders[B]
    channel = FakeChannel(frame(dict(type='accept', accepted=True)))
    worker = threading.Thread(target=sender._work, args=(channel,), daemon=True)
    worker.start()
    assert wait_for(lambda: sender.state == 'streaming')

    capture.on_chunk(b'pcm-chunk')
    assert wait_for(lambda: b'pcm-chunk' in b''.join(channel.sock.sent))
    header = frame(dict(type='audio', version=1, rate=SAMPLE_RATE, channels=CHANNELS, bits=16,
                        chunk=CHUNK_BYTES))
    assert channel.sock.sent[0] == header and channel.kind == 'audio'
    assert '正在把本机系统声音发送到' in rig.share.status()

    sender.stop()
    worker.join(timeout=2)
    assert not worker.is_alive()


def test_sender_reports_refusal_without_streaming(rig):
    start_input(rig)
    sender = rig.share.senders[B]
    channel = FakeChannel(frame(dict(type='accept', accepted=False)))
    sender._work(channel)
    assert sender.state == 'refused'
    assert sender.detail


def test_receiver_accepts_and_plays_each_chunk(rig):
    share = rig.share
    share.set_enabled(True)
    share.set_local_role('output')
    made = []
    share.playback_factory = lambda rate, channels: made.append(FakePlayback(rate, channels)) or made[-1]
    pcm1, pcm2 = b'\x01\x00' * 480, b'\x02\x00' * 480
    channel = FakeChannel(pcm1 + pcm2)
    share.receive_stream(channel, dict(type='audio', version=1, rate=SAMPLE_RATE,
                                       channels=CHANNELS, bits=16, chunk=len(pcm1)))
    assert decode(channel.sock.sent[0][4:]) == dict(type='accept', accepted=True, reason='')
    assert len(made) == 1 and made[0].rate == SAMPLE_RATE and made[0].channels == CHANNELS
    assert made[0].chunks == [pcm1, pcm2] and made[0].started and made[0].stopped
    assert share.incoming == {}
    assert share.status().startswith('等待扬声器源连接')


def test_receiver_rejects_unknown_role_or_bad_format(rig):
    share = rig.share
    channel = FakeChannel()
    share.receive_stream(channel, dict(type='audio', version=1, rate=SAMPLE_RATE,
                                       channels=CHANNELS, bits=16, chunk=CHUNK_BYTES))
    answer = decode(channel.sock.sent[0][4:])
    assert answer['accepted'] is False and answer['reason']

    share.set_enabled(True)
    share.set_local_role('output')
    for bad in [dict(type='audio', version=2, rate=SAMPLE_RATE, channels=CHANNELS, bits=16, chunk=CHUNK_BYTES),
                dict(type='audio', version=1, rate=SAMPLE_RATE, channels=3, bits=16, chunk=CHUNK_BYTES),
                dict(type='audio', version=1, rate=SAMPLE_RATE, channels=CHANNELS, bits=8, chunk=CHUNK_BYTES),
                dict(type='audio', version=1, rate=SAMPLE_RATE, channels=CHANNELS, bits=16, chunk=7)]:
        channel = FakeChannel()
        share.receive_stream(channel, bad)
        answer = decode(channel.sock.sent[0][4:])
        assert answer['accepted'] is False and '格式' in answer['reason']


def test_status_texts_cover_roles_and_streams(rig):
    share = rig.share
    assert '未开启' in share.status()
    rig.panel.enabled.setChecked(True)
    rig.panel.local.setCurrentIndex(rig.panel.local.findData('input'))
    assert '请把另一台电脑设为「扬声器端」' in share.status()
    rig.panel.rows[B][1].setCurrentIndex(rig.panel.rows[B][1].findData('output'))
    assert B in share.senders
    assert '正在连接扬声器端' in share.status()
    rig.panel.local.setCurrentIndex(rig.panel.local.findData('output'))
    assert '等待扬声器源连接' in share.status()
    share.incoming = {B: FakePlayback(SAMPLE_RATE, CHANNELS)}
    assert '正在播放 Windows 台式机 的声音' in share.status()
    rig.panel.local.setCurrentIndex(rig.panel.local.findData('local'))
    assert '本机声音留在本机' in share.status()


def test_disabling_stops_capture_and_senders(rig):
    start_input(rig)
    capture = rig.share.capture
    sender = rig.share.senders[B]
    rig.panel.enabled.setChecked(True)
    rig.panel.enabled.setChecked(False)
    assert capture.stopped
    assert not rig.share.senders and not rig.share.capture
    assert sender._stop.is_set()


def test_tick_reconciles_after_peer_disconnects(rig):
    start_input(rig)
    capture = rig.share.capture
    rig.peer.connected = False
    rig.share.tick()
    assert not rig.share.senders and not rig.share.capture and capture.stopped


def test_missing_screen_permission_is_reported_and_not_started(rig, monkeypatch):
    monkeypatch.setattr(audio_module.sys, 'platform', 'darwin')
    monkeypatch.setattr(audio_module, 'screen_capture_allowed', lambda: False)
    rig.share.set_enabled(True)
    rig.share.set_local_role('input')
    rig.share.set_peer_role(B, 'output')
    assert rig.share.capture is None
    assert rig.share.needs_screen_permission()
    assert '屏幕录制' in rig.share.status()
    rig.panel.update_status()
    # Permission acquisition lives in the unified "系统权限" guide, not here.
    assert not hasattr(rig.panel, 'permission')
    assert '系统权限' in rig.panel.status.text()


def test_float_to_pcm16_clips_and_packs_little_endian():
    np = pytest.importorskip('numpy')
    data = np.array([[0.5, -0.5], [2.0, -2.0]], dtype='<f4')
    values = np.frombuffer(float_to_pcm16(data), dtype='<i2')
    assert values.tolist() == [16383, -16383, 32767, -32767]


def test_mac_capture_permission_error_text():
    capture = MacScreenCapture(lambda pcm: None, lambda message: None)
    assert '屏幕录制' in capture._error_text(2, 'permission_denied')
    assert 'ScreenCaptureKit' in capture._error_text(3, 'no_display')


def test_platform_capture_selection():
    import sys
    if sys.platform == 'darwin':
        assert isinstance(create_capture(lambda pcm: None, lambda message: None), MacScreenCapture)
    elif sys.platform == 'win32':
        assert type(create_capture(lambda pcm: None, lambda message: None)).__name__ == 'WindowsLoopbackCapture'
    else:
        with pytest.raises(AudioCaptureError):
            create_capture(lambda pcm: None, lambda message: None)


def test_speaker_playback_drops_oldest_when_buffer_fills():
    playback = SpeakerPlayback(SAMPLE_RATE, CHANNELS)
    for index in range(MAX_BUFFERED_CHUNKS + 3):
        playback.feed(bytes([index % 256]))
    assert len(playback.chunks) == MAX_BUFFERED_CHUNKS
    assert playback.chunks[0] == bytes([3])


def test_player_blocksize_fits_coreaudio_range():
    assert player_blocksize(SAMPLE_RATE) == MAX_PLAYER_BLOCKSIZE == 512
    assert player_blocksize(8000) == 160
    assert 14 <= player_blocksize(SAMPLE_RATE) <= 512


def test_windows_loopback_microphone_prefers_same_speaker():
    speaker = SimpleNamespace(name='Speakers (Realtek Audio)')

    class FakeSC:
        def __init__(self):
            self.lookup = []

        def all_microphones(self, include_loopback=False):
            assert include_loopback
            return [SimpleNamespace(name='Microphone Array', isloopback=False),
                    SimpleNamespace(name=speaker.name, isloopback=True)]

        def get_microphone(self, name, include_loopback=False):
            self.lookup.append(name)
            return SimpleNamespace(name=name, isloopback=True, fallback=True)

    sc = FakeSC()
    picked = loopback_microphone(sc, speaker)
    assert picked.isloopback and picked.name == speaker.name
    assert not sc.lookup

    class EmptySC(FakeSC):
        def all_microphones(self, include_loopback=False):
            return []

    sc = EmptySC()
    picked = loopback_microphone(sc, speaker)
    assert picked.fallback and sc.lookup == [speaker.name]


def test_capture_error_is_shown_and_not_retried_until_user_retries(rig):
    start_input(rig)
    capture = rig.share.capture
    capture.on_error('屏幕录制权限不足')
    assert rig.share.capture is None
    assert '屏幕录制权限不足' in rig.share.status()
    rig.share.tick()
    assert rig.share.capture is None, '失败后不应每两秒反复拉起采集'
    assert '屏幕录制权限不足' in rig.share.status()
    rig.share.set_local_role('input')
    assert rig.share.capture is not None


def test_playback_failure_replaces_playing_status(rig):
    rig.share.set_enabled(True)
    rig.share.set_local_role('output')
    playback = FakePlayback(SAMPLE_RATE, CHANNELS)
    playback.error = 'Error 0x800401f0'
    rig.share.incoming = {B: playback}
    assert rig.share.status() == 'Error 0x800401f0'
    rig.share._playback_failed('没有找到默认扬声器，无法播放共享声音')
    assert '没有找到默认扬声器' in rig.share.status()


def test_prepare_audio_thread_is_safe_on_any_platform():
    from mouseshare.audio_capture import prepare_audio_thread
    prepare_audio_thread()


def test_sender_surfaces_receiver_refusal_reason(rig):
    from mouseshare.protocol import frame as make_frame
    share = rig.share
    share.set_enabled(True)
    share.set_local_role('input')
    share.set_peer_role(B, 'output')
    wait_for(lambda: B in share.senders)
    sender = share.senders[B]
    channel = FakeChannel(make_frame(dict(type='accept', accepted=False,
                                          reason='扬声器端未开启共享音频')))
    sender._work(channel)
    assert sender.state == 'refused'
    assert '扬声器端未开启共享音频' in share.status()


def test_audio_diagnostics_report_covers_capture_and_playback(monkeypatch):
    from mouseshare import audio_diag
    monkeypatch.setattr(audio_diag, 'probe_capture', lambda duration=2.0: dict(
        supported=True, reason='', allowed=True, helper='x', method='test', chunks=5, peak=900, errors=[]))
    monkeypatch.setattr(audio_diag, 'probe_playback', lambda duration=0.6: dict(
        supported=True, reason='', error='', chunks=8))
    result = audio_diag.diagnose()
    assert result['report'] and '采集结果' in result['report'] and '结论' in result['report']
    assert audio_diag.tone_chunk(0)
