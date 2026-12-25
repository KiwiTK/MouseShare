"""Win -> Mac file paste: land in a real folder, never in the Dock overlay."""
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

Quartz = pytest.importorskip("Quartz")

from mouseshare import paste_target as pt  # noqa: E402

from Quartz import (kCGWindowBounds, kCGWindowLayer,  # noqa: E402
                    kCGWindowOwnerName, kCGWindowOwnerPID)

POINT = SimpleNamespace(x=400.0, y=400.0)
FINDER_PID, APP_PID, DOCK_PID = 379, 11062, 73606


def window(owner, pid, layer, x=0, y=0, w=1920, h=1080):
    return {kCGWindowBounds: {'X': x, 'Y': y, 'Width': w, 'Height': h},
            kCGWindowLayer: layer, kCGWindowOwnerName: owner,
            kCGWindowOwnerPID: pid}


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr('mouseshare.paste_target.sys',
                        SimpleNamespace(platform='darwin'))
    return monkeypatch


def test_dock_fullscreen_overlay_is_not_the_cursor_window(mac):
    mac.setattr('mouseshare.paste_target._mac_cursor_windows', lambda: (POINT, [
        window('程序坞', DOCK_PID, 20),
        window('微信', APP_PID, 0, 48, 183, 914, 664),
        window('访达', FINDER_PID, -2147483603),
    ]))
    pid, info = pt._mac_window_under_cursor()
    assert pid == APP_PID
    assert info.get(kCGWindowOwnerName) == '微信'
    assert pt.window_at_cursor() == APP_PID


def test_desktop_pid_is_used_when_no_application_window_covers_the_pointer(mac):
    mac.setattr('mouseshare.paste_target._mac_cursor_windows', lambda: (POINT, [
        window('程序坞', DOCK_PID, 20),
        window('访达', FINDER_PID, -2147483603),
        window('程序坞', DOCK_PID, -2147483624),
    ]))
    pid, info = pt._mac_window_under_cursor()
    assert (pid, info) == (FINDER_PID, None)


def test_destination_is_desktop_when_another_app_is_frontmost(mac, tmp_path):
    mac.setattr('mouseshare.paste_target._mac_window_under_cursor',
                lambda: (APP_PID, window('微信', APP_PID, 0, 48, 183, 914, 664)))
    mac.setattr('mouseshare.paste_target._mac_desktop_folder', lambda: tmp_path)
    assert pt.destination_at_cursor() == tmp_path


def test_finder_window_uses_its_current_folder(mac, tmp_path):
    folder = tmp_path / 'Downloads'
    folder.mkdir()
    mac.setattr('mouseshare.paste_target._mac_window_under_cursor',
                lambda: (FINDER_PID, window('访达', FINDER_PID, 0, 100, 100, 800, 600)))
    mac.setattr('mouseshare.paste_target._mac_finder_folder', lambda: folder)
    mac.setattr('mouseshare.paste_target._mac_desktop_folder', lambda: tmp_path)
    assert pt.destination_at_cursor() == folder


def test_paste_files_at_cursor_lands_on_mac_desktop(mac, tmp_path):
    """The full Win -> Mac path: transferred files must actually appear."""
    mac.setattr('mouseshare.paste_target._mac_window_under_cursor',
                lambda: (APP_PID, window('微信', APP_PID, 0, 48, 183, 914, 664)))
    mac.setattr('mouseshare.paste_target._mac_desktop_folder', lambda: tmp_path)
    source = tmp_path / 'origin'
    source.mkdir()
    (source / 'report.txt').write_text('hello', encoding='utf-8')
    result = pt.paste_files_at_cursor([str(source / 'report.txt')])
    assert result is not None
    destination, copied = result
    assert destination == tmp_path
    assert (tmp_path / 'report.txt').read_text(encoding='utf-8') == 'hello'
    assert copied == [str(tmp_path / 'report.txt')]
