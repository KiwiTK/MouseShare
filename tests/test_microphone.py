"""Microphone sharing: role control, virtual-cable routing, PCM streaming."""
import os
import threading
import time
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PySide6.QtWidgets import QApplication, QWidget

import mouseshare.mic_share as mic_module
import mouseshare.mic_playback as mic_playback
from mouseshare.audio import AudioShare
from mouseshare.audio_capture import CHANNELS, CHUNK_FRAMES, CHUNK_BYTES, SAMPLE_RATE
from mouseshare.audio_ui import AudioPanel
from mouseshare.config import Settings
from mouseshare.mic_capture import MIC_ROLES
from mouseshare.mic_share import MicrophoneShare, valid_mic_role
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
    def __init__(self, on_chunk, on_error, on_format=None):
        self.on_chunk, self.on_error, self.on_format = on_chunk, on_error, on_format
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def alive(self):
        return self.started and not self.stopped


class FakePlayback:
    def __init__(self, rate, channels, device=None, on_error=None):
        self.rate, self.channels, self.device = rate, channels, device or ''
        self.virtual_active = bool(device)
        self.fallback_reason = ''
        self.error = None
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
    monkeypatch.setattr(mic_module, 'mic_capture_supported', lambda: (True, ''))
    monkeypatch.setattr(mic_module, 'playback_supported', lambda: (True, ''))
    monkeypatch.setattr(mic_module, 'request_microphone_permission', lambda: True)
    monkeypatch.setattr(mic_module, 'choose_mic_output', lambda preferred='': ('CABLE Input', True))
    monkeypatch.setattr('mouseshare.audio_ui.virtual_mic_devices', lambda: ['CABLE Input'])
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.settings = Settings(tmp_path)
    window.identity = SimpleNamespace(id=A)
    messages, data_calls = [], []
    gate = threading.Event()
    peer = SimpleNamespace(peer_id=B, peer_name='Windows 台式机', connected=True,
                           peer_features=['sharing-v1'],
                           send=lambda m: messages.append(m) or True)
    window.network = SimpleNamespace(
        sessions={B: peer}, peer_session=lambda key: peer if key == B else None,
        data_connection=lambda work, peer_id: (data_calls.append((peer_id, work)), gate.wait(10)))
    window.audio_share = AudioShare(window)
    share = MicrophoneShare(window)
    window.mic_share = share
    share.capture_factory = lambda on_chunk, on_error, on_format=None: FakeCapture(
        on_chunk, on_error, on_format)
    playbacks = []
    def make_playback(rate, channels, device=None, on_error=None):
        playback = FakePlayback(rate, channels, device, on_error)
        playbacks.append(playback)
        return playback
    share.playback_factory = make_playback
    panel = AudioPanel(window)
    window.audio_panel = panel
    yield SimpleNamespace(window=window, share=share, panel=panel, peer=peer,
                          messages=messages, data_calls=data_calls, gate=gate,
                          playbacks=playbacks, app=app)
    share.stop()
    gate.set()
    window.close()


def start_source(rig):
    rig.window.settings.set(audio_sharing=True)
    rig.window.settings.set(mic_sharing=True)
    rig.share.set_local_role('source')
    rig.share.set_peer_role(B, 'sink')


def test_mic_role_protocol_validation():
    assert valid_input(dict(type='mic_role', role='source', target=A))
    assert valid_input(dict(type='mic_role', role='sink', target=B, enabled=False))
    for bad in [dict(type='mic_role', role='input', target=A),
                dict(type='mic_role', role='source', target='short'),
                dict(type='mic_role', target=A),
                dict(type='mic_role', role='sink', target=B, enabled='yes')]:
        assert not valid_input(bad)
    assert decode(frame(dict(type='mic_role', role='sink', target=A, enabled=True))[4:]) == dict(
        type='mic_role', role='sink', target=A, enabled=True)


def test_mic_roles_are_independent_from_speaker_roles():
    assert MIC_ROLES == ('off', 'source', 'sink')
    assert valid_mic_role('source') and not valid_mic_role('input')


def test_local_role_persists_and_is_announced(rig):
    rig.panel.mic_local.setCurrentIndex(rig.panel.mic_local.findData('source'))
    assert rig.share.local_role == 'source'
    assert rig.window.settings.get('mic_role') == 'source'
    assert any(m.get('type') == 'mic_role' and m['role'] == 'source' and m['target'] == A
               for m in rig.messages)
    assert rig.window.audio_share.local_role == 'off'


def test_assigning_a_peer_role_sends_it_to_that_computer(rig):
    assert B in rig.panel.mic_rows
    combo = rig.panel.mic_rows[B][1]
    combo.setCurrentIndex(combo.findData('sink'))
    assert rig.share.peer_role(B) == 'sink'
    assert rig.window.settings.get('mic_peer_roles')[B] == 'sink'
    assert any(m.get('type') == 'mic_role' and m['role'] == 'sink' and m['target'] == B
               for m in rig.messages)


def test_remote_role_change_updates_this_computer(rig):
    rig.share.handle_event(dict(type='control_message', session=rig.peer,
                                message=dict(type='mic_role', role='sink', target=A, enabled=True)))
    assert rig.share.local_role == 'sink'
    assert rig.panel.mic_local.currentData() == 'sink'
    assert rig.window.settings.get('mic_role') == 'sink'


def test_remote_enabled_flag_gates_the_sender(rig):
    start_source(rig)
    rig.share.handle_event(dict(type='control_message', session=rig.peer,
                                message=dict(type='mic_role', role='sink', target=B, enabled=False)))
    assert B not in rig.share.senders
    rig.share.handle_event(dict(type='control_message', session=rig.peer,
                                message=dict(type='mic_role', role='sink', target=B, enabled=True)))
    assert B in rig.share.senders


def test_source_starts_capture_and_streams_microphone_pcm(rig):
    start_source(rig)
    assert B in rig.share.senders
    capture = rig.share.capture
    assert isinstance(capture, FakeCapture) and capture.started

    sender = rig.share.senders[B]
    channel = FakeChannel(frame(dict(type='accept', accepted=True)))
    worker = threading.Thread(target=sender._work, args=(channel,), daemon=True)
    worker.start()
    assert wait_for(lambda: sender.state == 'streaming')

    capture.on_chunk(b'mic-chunk')
    assert wait_for(lambda: b'mic-chunk' in b''.join(channel.sock.sent))
    header = frame(dict(type='microphone', version=1, rate=SAMPLE_RATE, channels=CHANNELS,
                        bits=16, chunk=CHUNK_BYTES))
    assert channel.sock.sent[0] == header and channel.kind == 'microphone'
    assert '正在把本机麦克风发送到' in rig.share.status()

    sender.stop()
    worker.join(timeout=2)
    assert not worker.is_alive()


def test_sender_negotiates_mono_when_microphone_is_single_channel(rig):
    start_source(rig)
    rig.share._on_format(1)
    assert rig.share.channels == 1
    assert rig.share.chunk_bytes == CHUNK_FRAMES * 2
    sender = rig.share.senders[B]
    channel = FakeChannel(frame(dict(type='accept', accepted=True)))
    worker = threading.Thread(target=sender._work, args=(channel,), daemon=True)
    worker.start()
    assert wait_for(lambda: sender.state == 'streaming')
    assert json_header(channel.sock.sent[0])['channels'] == 1
    assert json_header(channel.sock.sent[0])['chunk'] == CHUNK_FRAMES * 2
    sender.stop()
    worker.join(timeout=2)


def json_header(raw):
    import json
    return json.loads(raw.decode('utf-8').split('\n', 1)[0][4:])


def test_receive_stream_routes_to_virtual_mic_and_accepts(rig):
    rig.window.settings.set(audio_sharing=True)
    rig.window.settings.set(mic_sharing=True)
    rig.share.set_local_role('sink')
    pcm = b'\x00' * CHUNK_BYTES
    channel = FakeChannel(pcm)
    worker = threading.Thread(
        target=rig.share.receive_stream,
        args=(channel, dict(type='microphone', version=1, rate=SAMPLE_RATE,
                            channels=CHANNELS, bits=16, chunk=CHUNK_BYTES)),
        daemon=True)
    worker.start()
    assert wait_for(lambda: channel.kind == 'microphone')
    assert decode(channel.sock.sent[0][4:])['accepted'] is True
    assert wait_for(lambda: any(p.chunks for p in rig.playbacks))
    playback = rig.playbacks[0]
    assert pcm in playback.chunks
    assert playback.device == 'CABLE Input' and playback.virtual_active
    assert '虚拟声卡' in rig.share.status()
    rig.share.stop()
    channel.stopped.set()
    worker.join(timeout=2)


def test_receive_stream_refuses_when_not_sink(rig):
    rig.window.settings.set(audio_sharing=True)
    rig.window.settings.set(mic_sharing=True)
    rig.share.set_local_role('source')
    channel = FakeChannel()
    rig.share.receive_stream(channel, dict(type='microphone', version=1, rate=SAMPLE_RATE,
                                           channels=CHANNELS, bits=16, chunk=CHUNK_BYTES))
    assert decode(channel.sock.sent[0][4:])['accepted'] is False
    assert '麦克风端' in decode(channel.sock.sent[0][4:])['reason']


def test_sharing_service_dispatches_microphone_channel(rig):
    from mouseshare.sharing import SharingService
    service = SharingService(rig.window.network, rig.window.settings,
                             lambda kind: True, lambda event: None)
    seen = []
    service.mic_incoming = lambda channel, header: seen.append((channel, header))
    header = dict(type='microphone', version=1, rate=SAMPLE_RATE,
                  channels=CHANNELS, bits=16, chunk=CHUNK_BYTES)
    channel = FakeChannel(frame(header))
    channel.control_session = rig.peer
    service.receive(channel)
    assert seen and seen[0][1]['type'] == 'microphone'


def test_choose_mic_output_prefers_virtual_cable_and_can_force_speaker(monkeypatch):
    monkeypatch.setattr(mic_playback, '_speaker_names',
                        lambda: ['Speakers (Realtek)', 'CABLE Input (VB-Audio)'])
    assert mic_playback.choose_mic_output('') == ('CABLE Input (VB-Audio)', True)
    assert mic_playback.choose_mic_output('__speaker__') == ('', False)
    assert mic_playback.choose_mic_output('realtek') == ('Speakers (Realtek)', False)
    assert mic_playback.choose_mic_output('nonexistent') == ('CABLE Input (VB-Audio)', True)


def test_mic_playback_falls_back_to_default_speaker(monkeypatch):
    class FakeSpeaker:
        def __init__(self, name):
            self.name = name

    class FakeSC:
        def get_speaker(self, name):
            if name == 'CABLE Input':
                raise RuntimeError('device busy')
            return None

        def default_speaker(self):
            return FakeSpeaker('Speakers')

    playback = mic_playback.MicPlayback(SAMPLE_RATE, CHANNELS, device='CABLE Input')
    speaker = playback._open_speaker(FakeSC())
    assert speaker.name == 'Speakers'
    assert not playback.virtual_active
    assert '回退' in playback.fallback_reason

    playback2 = mic_playback.MicPlayback(SAMPLE_RATE, CHANNELS, device='CABLE Input')
    class WorkingSC(FakeSC):
        def get_speaker(self, name):
            return FakeSpeaker(name)
    assert playback2._open_speaker(WorkingSC()).name == 'CABLE Input'
    assert playback2.virtual_active


def test_diagnostics_report_includes_microphone(monkeypatch):
    from mouseshare import audio_diag
    monkeypatch.setattr(audio_diag, 'probe_capture', lambda duration=2.0: dict(
        supported=True, reason='', allowed=True, helper='x', method='test', chunks=5, peak=900, errors=[]))
    monkeypatch.setattr(audio_diag, 'probe_playback', lambda duration=0.6: dict(
        supported=True, reason='', error='', chunks=8))
    monkeypatch.setattr(audio_diag, 'probe_microphone', lambda duration=1.0: dict(
        supported=True, reason='', method='test', virtual_devices=['CABLE Input'],
        chunks=4, peak=500, errors=[]))
    result = audio_diag.diagnose()
    assert '麦克风方式' in result['report'] and 'CABLE Input' in result['report']


def test_info_plist_declares_microphone_usage():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / 'scripts' / 'build.py').read_text(encoding='utf-8')
    assert 'NSMicrophoneUsageDescription' in source


def test_audio_panel_shows_virtual_cable_guide_and_one_click_install(rig, monkeypatch):
    import mouseshare.audio_ui as audio_ui
    hint = rig.panel.mic_driver_hint.text()
    assert 'VB-CABLE' in hint and 'BlackHole 2ch' in hint
    assert 'CABLE Output' in hint
    package = SimpleNamespace(name='VB-CABLE', meeting_device='CABLE Output (VB-Audio Virtual Cable)')
    devices, calls = [], []

    def fake_install(progress=None, **kwargs):
        calls.append(kwargs)
        devices.append('CABLE Input (VB-Audio Virtual Cable)')
        if progress:
            progress(50, 100)
        return package

    monkeypatch.setattr(audio_ui, 'package_for', lambda platform=None: package)
    monkeypatch.setattr(audio_ui, 'install_virtual_mic', fake_install)
    monkeypatch.setattr(audio_ui, 'virtual_mic_devices', lambda: list(devices))
    shown = []
    monkeypatch.setattr(audio_ui.QMessageBox, 'information',
                        staticmethod(lambda *args, **kwargs: shown.append(args)))
    rig.panel.mic_driver_button.setEnabled(True)
    rig.panel.mic_driver_button.click()
    assert not rig.panel.mic_driver_button.isEnabled()
    rig.panel.install_mic_driver()  # re-entry while busy is ignored
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not shown:
        rig.app.processEvents()
        time.sleep(0.01)
    assert len(calls) == 1 and shown
    assert '安装完成' in shown[0][1]
    assert 'CABLE Output (VB-Audio Virtual Cable)' in shown[0][2]
    assert rig.panel.mic_driver_button.isEnabled()
    assert '已检测到虚拟声卡' in rig.panel.mic_driver_status.text()
    assert rig.panel.mic_device.findData('CABLE Input (VB-Audio Virtual Cable)') >= 0


def test_audio_panel_install_failure_shows_reason_and_manual_fallback(rig, monkeypatch):
    import mouseshare.audio_ui as audio_ui
    package = SimpleNamespace(name='VB-CABLE', meeting_device='CABLE Output')
    monkeypatch.setattr(audio_ui, 'package_for', lambda platform=None: package)
    monkeypatch.setattr(audio_ui, 'fallback_text', lambda platform=None: '手动兜底地址')
    warnings = []
    monkeypatch.setattr(audio_ui.QMessageBox, 'warning',
                        staticmethod(lambda *args, **kwargs: warnings.append(args)))

    def failing(progress=None, **kwargs):
        raise audio_ui.DriverInstallError('下载 VB-CABLE 失败：offline')

    monkeypatch.setattr(audio_ui, 'install_virtual_mic', failing)
    rig.panel.install_mic_driver()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not warnings:
        rig.app.processEvents()
        time.sleep(0.01)
    assert warnings
    assert 'offline' in warnings[0][2] and '手动兜底地址' in warnings[0][2]
    assert '安装未完成' in warnings[0][1]
    assert rig.panel.mic_driver_button.isEnabled()


def test_audio_panel_driver_progress_text_formats_percent_and_kilobytes(rig):
    rig.panel._driver_running = True
    rig.panel._driver_package = 'VB-CABLE'
    rig.panel._driver_progress(50, 100)
    assert '50%' in rig.panel.mic_driver_status.text()
    rig.panel._driver_progress(2048, 0)
    assert '2 KB' in rig.panel.mic_driver_status.text()
    rig.panel._driver_running = False
