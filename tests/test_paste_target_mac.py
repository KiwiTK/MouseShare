"""Win -> Mac file paste: land in a real folder, never in the Dock overlay."""
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

Quartz = pytest.importorskip("Quartz")

from mouseshare import paste_target as pt  # noqa: E402

from Quartz import (kCGWindowBounds, kCGWindowLayer,  # noqa: E402
                    kCGWindowNumber, kCGWindowOwnerName, kCGWindowOwnerPID)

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


def test_own_drag_ghost_is_not_the_drop_target(mac):
    """The receiver's stay-on-top ghost sits in front of the Finder folder."""
    mac.setattr('mouseshare.paste_target._mac_cursor_windows', lambda: (POINT, [
        window('MouseShare', os.getpid(), 0, 410, 410, 240, 58),
        window('访达', FINDER_PID, 0, 100, 100, 800, 600),
        window('访达', FINDER_PID, -2147483603),
    ]))
    pid, info = pt._mac_window_under_cursor()
    assert pid == FINDER_PID
    assert info.get(kCGWindowBounds)['Width'] == 800


def test_finder_desktop_is_never_activated(mac):
    mac.setattr('mouseshare.paste_target._mac_window_under_cursor', lambda: (FINDER_PID, None))
    assert pt.activate_window_at_cursor() is False


def _fake_accessibility(monkeypatch, specs):
    """Minimal ApplicationServices stand-in: AX windows with doc/id/geometry."""
    elements = [object() for _ in specs]
    by_element = dict(zip(elements, specs))
    raises = []

    def copy(element, attribute, out=None):
        if isinstance(element, tuple):  # the application element
            return (0, elements) if attribute == 'AXWindows' else (-25212, None)
        spec = by_element.get(element) or {}
        if attribute == 'AXDocument' and spec.get('document'):
            return 0, spec['document']
        if attribute == 'AXWindowNumber' and spec.get('number') is not None:
            return 0, spec['number']
        if attribute == 'AXPosition' and spec.get('geometry'):
            return 0, ('point', *spec['geometry'][:2])
        if attribute == 'AXSize' and spec.get('geometry'):
            return 0, ('size', *spec['geometry'][2:])
        return -25212, None

    def value_get(value, kind, out=None):
        if value[0] == 'point':
            return True, SimpleNamespace(x=value[1], y=value[2])
        if value[0] == 'size':
            return True, SimpleNamespace(width=value[1], height=value[2])
        return False, None

    def perform(element, action):
        raises.append((element, action))
        return 0

    monkeypatch.setitem(sys.modules, 'ApplicationServices', SimpleNamespace(
        AXUIElementCreateApplication=lambda pid: ('app', pid),
        AXUIElementCopyAttributeValue=copy, AXValueGetValue=value_get,
        AXUIElementPerformAction=perform,
        kAXWindowsAttribute='AXWindows', kAXDocumentAttribute='AXDocument',
        kAXValueCGPointType=1, kAXValueCGSizeType=2))
    return elements, raises


def test_ax_folder_uses_the_window_under_the_pointer(mac, monkeypatch, tmp_path):
    folder = tmp_path / 'Projects'
    folder.mkdir()
    _fake_accessibility(monkeypatch, [
        dict(document=f'file://{tmp_path}', number=17, geometry=(0, 0, 1920, 1080)),
        dict(document=f'file://{folder}', number=42, geometry=(100, 100, 800, 600)),
    ])
    assert pt._mac_ax_folder(FINDER_PID, 42) == folder
    info = window('访达', FINDER_PID, 0, 100, 100, 800, 600)
    info[kCGWindowNumber] = 42
    assert pt._mac_finder_folder(info, FINDER_PID) == folder


def test_finder_window_drop_lands_in_that_folder_even_with_a_background_window(mac, monkeypatch, tmp_path):
    folder = tmp_path / 'Projects'
    folder.mkdir()
    _fake_accessibility(monkeypatch, [
        dict(document=f'file://{tmp_path}', number=17, geometry=(0, 0, 1920, 1080)),
        dict(document=f'file://{folder}', number=42, geometry=(100, 100, 800, 600)),
    ])
    info = window('访达', FINDER_PID, 0, 100, 100, 800, 600)
    info[kCGWindowNumber] = 42
    mac.setattr('mouseshare.paste_target._mac_window_under_cursor', lambda: (FINDER_PID, info))
    mac.setattr('mouseshare.paste_target._mac_desktop_folder', lambda: tmp_path)
    assert pt.destination_at_cursor() == folder


def test_finder_folder_window_is_never_turned_into_a_desktop_drop(mac, monkeypatch, tmp_path):
    """Finder hides AXDocument; a folder window must defer to Finder's paste."""
    elements, raises = _fake_accessibility(monkeypatch, [
        dict(number=17, geometry=(0, 0, 1920, 1080)),
        dict(number=42, geometry=(100, 100, 800, 600)),
    ])
    info = window('访达', FINDER_PID, 0, 100, 100, 800, 600)
    info[kCGWindowNumber] = 42
    monkeypatch.setattr('AppKit.NSRunningApplication', SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: SimpleNamespace(
            isActive=lambda: False, activateWithOptions_=lambda options: True)))
    mac.setattr('mouseshare.paste_target._mac_window_under_cursor', lambda: (FINDER_PID, info))
    mac.setattr('mouseshare.paste_target._mac_desktop_folder', lambda: tmp_path)
    assert pt._mac_finder_window(FINDER_PID, info) is elements[1]
    assert pt.destination_at_cursor() is None
    assert pt.activate_window_at_cursor() is True
    assert raises == [(elements[1], 'AXRaise')]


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
    mac.setattr('mouseshare.paste_target._mac_finder_folder', lambda info=None, pid=None: folder)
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


def test_release_snapshot_captures_the_finder_window_not_the_desktop(mac, monkeypatch, tmp_path):
    folder = tmp_path / 'Projects'
    folder.mkdir()
    _fake_accessibility(monkeypatch, [
        dict(document=f'file://{tmp_path}', number=17, geometry=(0, 0, 1920, 1080)),
        dict(document=f'file://{folder}', number=42, geometry=(100, 100, 800, 600)),
    ])
    info = window('访达', FINDER_PID, 0, 100, 100, 800, 600)
    info[kCGWindowNumber] = 42
    mac.setattr('mouseshare.paste_target._mac_window_under_cursor', lambda: (FINDER_PID, info))
    mac.setattr('mouseshare.paste_target._mac_desktop_folder', lambda: tmp_path)
    snap = pt.capture_drop_target()
    assert snap['kind'] == 'finder_window'
    assert snap['folder'] == str(folder)
    assert snap['window_number'] == 42
    assert snap['bounds'] == (100, 100, 800, 600)
    assert snap['pid'] == FINDER_PID


def test_release_snapshot_without_ax_document_still_keeps_the_finder_window(mac, monkeypatch, tmp_path):
    """Recent Finder hides AXDocument: keep the exact window for a native paste."""
    _fake_accessibility(monkeypatch, [
        dict(number=17, geometry=(0, 0, 1920, 1080)),
        dict(number=42, geometry=(100, 100, 800, 600)),
    ])
    info = window('访达', FINDER_PID, 0, 100, 100, 800, 600)
    info[kCGWindowNumber] = 42
    mac.setattr('mouseshare.paste_target._mac_window_under_cursor', lambda: (FINDER_PID, info))
    mac.setattr('mouseshare.paste_target._mac_desktop_folder', lambda: tmp_path)
    snap = pt.capture_drop_target()
    assert snap['kind'] == 'finder_window' and snap['folder'] is None
    assert snap['window_number'] == 42


def test_release_snapshot_on_the_desktop(mac, tmp_path):
    mac.setattr('mouseshare.paste_target._mac_window_under_cursor',
                lambda: (APP_PID, window('微信', APP_PID, 0, 48, 183, 914, 664)))
    mac.setattr('mouseshare.paste_target._mac_desktop_folder', lambda: tmp_path)
    assert pt.capture_drop_target() == dict(platform='darwin', kind='desktop', folder=str(tmp_path))


def test_deliver_to_captured_folder_and_re_raise_the_window(mac, monkeypatch, tmp_path):
    folder = tmp_path / 'Projects'
    folder.mkdir()
    source = tmp_path / 'report.txt'
    source.write_text('hello', encoding='utf-8')
    placed = pt.deliver_to_folder([str(source)], folder)
    assert placed is not None and (folder / 'report.txt').read_text(encoding='utf-8') == 'hello'
    _fake_accessibility(monkeypatch, [
        dict(number=17, geometry=(0, 0, 1920, 1080)),
        dict(number=42, geometry=(100, 100, 800, 600)),
    ])
    monkeypatch.setattr('AppKit.NSRunningApplication', SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: SimpleNamespace(
            activateWithOptions_=lambda options: True)))
    snap = dict(platform='darwin', kind='finder_window', folder=None,
                window_number=42, pid=FINDER_PID, bounds=(100, 100, 800, 600))
    assert pt.raise_finder_window(snap) is True
