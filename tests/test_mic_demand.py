"""Demand probe for virtual microphones: mapping and tri-state decisions."""
import os

import mouseshare.mic_demand as mic_demand


def test_windows_capture_endpoint_name_maps_cable_render_to_capture():
    assert (mic_demand.windows_capture_endpoint_name('CABLE Input (VB-Audio Virtual Cable)')
            == 'CABLE Output (VB-Audio Virtual Cable)')
    assert mic_demand.windows_capture_endpoint_name('CABLE Input') == 'CABLE Output'
    assert mic_demand.windows_capture_endpoint_name('Speakers (Realtek)') == ''
    assert mic_demand.windows_capture_endpoint_name('') == ''
    assert mic_demand.windows_capture_endpoint_name(None) == ''


def test_consumer_active_returns_none_for_unknown_or_empty_device(monkeypatch):
    assert mic_demand.consumer_active('') is None
    monkeypatch.setattr(mic_demand.sys, 'platform', 'linux')
    assert mic_demand.consumer_active('CABLE Input') is None


def _fake_macos(monkeypatch, *, devices=(10,), names=None, processes=None, table=None):
    names = names or {10: 'BlackHole 2ch'}
    table = dict(table or {})
    monkeypatch.setattr(mic_demand, '_ca_read_string',
                        lambda obj, selector: names.get(obj, ''))
    monkeypatch.setattr(mic_demand, '_ca_read_u32s',
                        lambda obj, selector: table.get((obj, selector)))


def test_macos_process_input_running_marks_consumer(monkeypatch):
    own = os.getpid()
    _fake_macos(monkeypatch, processes=(100, 101), table={
        (1, 'dev#'): [10],
        (1, 'prs#'): [100, 101],
        (100, 'ppid'): [own],
        (100, 'isri'): [1],
        (101, 'ppid'): [4242],
        (101, 'pdv#'): [10],
        (101, 'isri'): [1],
    })
    assert mic_demand._macos_consumer('BlackHole 2ch') is True


def test_macos_own_process_and_other_devices_do_not_count(monkeypatch):
    own = os.getpid()
    _fake_macos(monkeypatch, processes=(100, 101), table={
        (1, 'dev#'): [10],
        (1, 'prs#'): [100, 101],
        (100, 'ppid'): [own],
        (100, 'pdv#'): [10],
        (100, 'isri'): [1],
        (101, 'ppid'): [555],
        (101, 'pdv#'): [99],
        (101, 'isri'): [1],
    })
    assert mic_demand._macos_consumer('BlackHole 2ch') is False


def test_macos_active_process_on_other_device_is_not_consumer(monkeypatch):
    _fake_macos(monkeypatch, table={
        (1, 'dev#'): [10],
        (1, 'prs#'): [200],
        (200, 'ppid'): [777],
        (200, 'pdv#'): [10],
        (200, 'isri'): [0],
    })
    assert mic_demand._macos_consumer('BlackHole 2ch') is False


def test_macos_falls_back_to_running_state_on_old_systems(monkeypatch):
    _fake_macos(monkeypatch, table={
        (1, 'dev#'): [10],
        (1, 'prs#'): None,
        (10, 'gone'): [0],
    })
    assert mic_demand._macos_consumer('BlackHole 2ch') is False
    _fake_macos(monkeypatch, table={
        (1, 'dev#'): [10],
        (1, 'prs#'): None,
        (10, 'gone'): [1],
    })
    assert mic_demand._macos_consumer('BlackHole 2ch') is None


def test_macos_missing_device_is_unknown(monkeypatch):
    _fake_macos(monkeypatch, names={10: 'Built-in Output'}, table={(1, 'dev#'): [10]})
    assert mic_demand._macos_consumer('BlackHole 2ch') is None
    _fake_macos(monkeypatch, table={(1, 'dev#'): None})
    assert mic_demand._macos_consumer('BlackHole 2ch') is None


def test_macos_name_matching_tolerates_driver_suffix(monkeypatch):
    _fake_macos(monkeypatch, names={10: 'BlackHole 2ch (Virtual)'}, table={
        (1, 'dev#'): [10],
        (1, 'prs#'): [200],
        (200, 'ppid'): [777],
        (200, 'pdv#'): [10],
        (200, 'isri'): [1],
    })
    assert mic_demand._macos_consumer('BlackHole 2ch') is True


def test_windows_consumer_resolves_endpoint_and_reports_session_state(monkeypatch):
    monkeypatch.setattr('mouseshare.audio_capture.prepare_audio_thread', lambda: None)
    monkeypatch.setattr(mic_demand, '_windows_capture_endpoint_id', lambda name: 'ep-1')
    monkeypatch.setattr(mic_demand, '_windows_active_capture_session', lambda ep: ep == 'ep-1')
    assert mic_demand._windows_consumer('CABLE Input (VB-Audio Virtual Cable)') is True
    monkeypatch.setattr(mic_demand, '_windows_capture_endpoint_id', lambda name: '')
    assert mic_demand._windows_consumer('CABLE Input') is None
    monkeypatch.setattr(mic_demand, '_windows_capture_endpoint_id', lambda name: 'ep-2')
    monkeypatch.setattr(mic_demand, '_windows_active_capture_session', lambda ep: None)
    assert mic_demand._windows_consumer('CABLE Input') is None


def test_consumer_active_propagates_probe_result(monkeypatch):
    monkeypatch.setattr(mic_demand.sys, 'platform', 'win32')
    monkeypatch.setattr(mic_demand, '_windows_consumer', lambda device: False)
    assert mic_demand.consumer_active('CABLE Input') is False
    monkeypatch.setattr(mic_demand, '_windows_consumer', lambda device: (_ for _ in ()).throw(RuntimeError('boom')))
    assert mic_demand.consumer_active('CABLE Input') is None
