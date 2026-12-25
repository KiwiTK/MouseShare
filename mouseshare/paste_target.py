"""Make a synthetic paste land where the pointer actually is.

A receiver-side Ctrl+V is injected into whatever window happens to be in the
foreground. While a pointer is being driven from another computer that window
often is not the one under the cursor (or is MouseShare itself), so the paste
lands nowhere useful. Windows therefore resolves the folder under the pointer
(the desktop, or the folder shown by an Explorer window) and copies the staged
files there directly; activation + a native paste remains the fallback for
other applications. All calls are best-effort and side-effect free on
unsupported platforms or in headless test environments.
"""
import ctypes
import os
import shutil
import sys
from ctypes import wintypes
from pathlib import Path


_MAC_FINDER_OWNERS = {'访达', 'Finder'}
_MAC_OVERLAY_OWNERS = {'程序坞', 'Dock', 'Window Server', 'SystemUIServer'}


def _mac_cursor_windows():
    """(cursor point, front-to-back on-screen window list) via Quartz."""
    try:
        from Quartz import (CGEventCreate, CGEventGetLocation,
                            CGWindowListCopyWindowInfo,
                            kCGWindowListOptionOnScreenOnly)
        event = CGEventCreate(None)
        point = CGEventGetLocation(event) if event else None
        windows = CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, 0) or []
        return point, list(windows)
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None, []


def _mac_window_under_cursor():
    """(pid, info) of the frontmost *real* window; desktop pid when none.

    CGWindowListCopyWindowInfo puts full-screen transparent overlays (Dock,
    wallpaper, Window Server) ahead of application windows. Picking the first
    rectangle containing the pointer returned the Dock's pid, so the mac
    receiver activated the Dock and injected Cmd+V into nowhere.
    """
    try:
        from Quartz import (kCGWindowBounds, kCGWindowLayer,
                           kCGWindowOwnerName, kCGWindowOwnerPID)
        point, windows = _mac_cursor_windows()
        if point is None:
            return None, None
        desktop_pid = None
        for info in windows:
            bounds = info.get(kCGWindowBounds) or {}
            x, y = bounds.get('X', 0), bounds.get('Y', 0)
            w, h = bounds.get('Width', 0), bounds.get('Height', 0)
            if w <= 0 or h <= 0 or not (x <= point.x < x + w and y <= point.y < y + h):
                continue
            pid = int(info.get(kCGWindowOwnerPID) or 0) or None
            owner = str(info.get(kCGWindowOwnerName) or '')
            layer = int(info.get(kCGWindowLayer) or 0)
            # Finder draws the desktop as a full-screen window far below layer 0.
            if layer < -1000 and owner in _MAC_FINDER_OWNERS:
                desktop_pid = pid
                continue
            if layer != 0 or owner in _MAC_OVERLAY_OWNERS:
                continue
            # The receiver's own drag ghost (a stay-on-top Tool window) must
            # never be mistaken for the drop target. Qt puts it in front of the
            # Finder folder window; resigning it here is what makes a Win -> Mac
            # drag land in the folder under the pointer instead of the desktop.
            if pid == os.getpid():
                continue
            return pid, info
        return desktop_pid, None
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None, None


def _mac_desktop_folder():
    try:
        from Foundation import NSDesktopDirectory, NSFileManager, NSUserDomainMask
        urls = NSFileManager.defaultManager().URLsForDirectory_inDomains_(
            NSDesktopDirectory, NSUserDomainMask)
        if urls and urls.count():
            path = Path(str(urls[0].path()))
            return path if path.is_dir() else None
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        pass
    return None


def _mac_url_path(text):
    """Turn Finder's AXDocument/AppleScript URL into an existing folder path."""
    try:
        from Foundation import NSURL
        url = NSURL.URLWithString_(str(text))
        if url is None:
            url = NSURL.fileURLWithPath_(str(text))
        if url is None:
            return None
        path = Path(str(url.path()))
        return path if path.is_dir() else None
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None


def _mac_ax_attributes(pid, attribute='AXWindows'):
    """(error, value) from Accessibility; pyobjc needs the explicit out arg."""
    try:
        from ApplicationServices import (AXUIElementCopyAttributeValue,
                                         AXUIElementCreateApplication)
        return AXUIElementCopyAttributeValue(AXUIElementCreateApplication(pid), attribute, None)
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return -1, None


def _mac_ax_folder(pid, window_number=None):
    """Folder of a Finder window via AXDocument, when the OS exposes it.

    Recent macOS Finder builds leave AXDocument empty even with Accessibility
    granted, so this is only an optimization: :func:`_mac_finder_window` and a
    native paste are the general solution and need no Automation approval.
    """
    try:
        from ApplicationServices import AXUIElementCopyAttributeValue
    except ImportError:
        return None
    error, windows = _mac_ax_attributes(pid)
    if error or not windows:
        return None
    folders = []
    for window in windows:
        failed, document = AXUIElementCopyAttributeValue(window, 'AXDocument', None)
        if failed or not document:
            continue
        folder = _mac_url_path(document)
        if folder is None:
            continue
        if window_number is not None:
            number_error, number = AXUIElementCopyAttributeValue(window, 'AXWindowNumber', None)
            if not number_error and number is not None and int(number) == int(window_number):
                return folder
        folders.append(folder)
    return folders[0] if window_number is None and len(folders) == 1 else None


def _mac_ax_geometry(window):
    """(x, y, w, h) of an AX window, or None."""
    try:
        from ApplicationServices import (AXUIElementCopyAttributeValue, AXValueGetValue,
                                         kAXValueCGPointType, kAXValueCGSizeType)
        pos_error, position = AXUIElementCopyAttributeValue(window, 'AXPosition', None)
        size_error, size = AXUIElementCopyAttributeValue(window, 'AXSize', None)
        if pos_error or size_error:
            return None
        ok_point, point = AXValueGetValue(position, kAXValueCGPointType, None)
        ok_size, extent = AXValueGetValue(size, kAXValueCGSizeType, None)
        if not (ok_point and ok_size):
            return None
        return point.x, point.y, extent.width, extent.height
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None


def _mac_finder_window(pid, info):
    """AX element of the exact Finder window described by Quartz ``info``.

    Quartz window bounds and AXPosition/AXSize are identical global
    coordinates, so matching them finds the window under the pointer even
    when several Finder windows are open and another one is frontmost.
    """
    try:
        from Quartz import kCGWindowBounds
        bounds = info.get(kCGWindowBounds) or {}
        target = (float(bounds.get('X', 0)), float(bounds.get('Y', 0)),
                  float(bounds.get('Width', 0)), float(bounds.get('Height', 0)))
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None
    error, windows = _mac_ax_attributes(pid)
    if error or not windows:
        return None
    for window in windows:
        geometry = _mac_ax_geometry(window)
        if geometry is None:
            continue
        if all(abs(a - b) <= 2 for a, b in zip(geometry, target)):
            return window
    return None


def _mac_finder_folder(info=None, pid=None):
    """Folder shown by the Finder window under the pointer, when exposed via AX.

    AppleScript's "target of front window" used to be the fallback here, but it
    needs a separate Automation grant (a fourth system prompt) and reports the
    desktop when the drag made Finder lose focus. :func:`_mac_finder_window`
    plus a native Finder paste handles every macOS version without it.
    """
    try:
        from Quartz import kCGWindowNumber
        number = info.get(kCGWindowNumber) if info else None
    except ImportError:
        number = None
    return _mac_ax_folder(pid, number) if pid else None


def window_at_cursor():
    """Return a platform token for the top-level window under the pointer."""
    try:
        if sys.platform == 'win32':
            u = ctypes.windll.user32
            u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            u.WindowFromPoint.argtypes = [wintypes.POINT]
            u.WindowFromPoint.restype = wintypes.HWND
            u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            u.GetAncestor.restype = wintypes.HWND
            point = wintypes.POINT()
            if not u.GetCursorPos(ctypes.byref(point)):
                return None
            hwnd = u.WindowFromPoint(point)
            if not hwnd:
                return None
            return int(u.GetAncestor(hwnd, 2) or hwnd)  # GA_ROOT
        if sys.platform == 'darwin':
            pid, _ = _mac_window_under_cursor()
            return pid
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None
    return None


def activate_window_at_cursor():
    """Bring the window under the pointer to the front. True when it changed."""
    try:
        if sys.platform == 'win32':
            token = window_at_cursor()
            if not token:
                return False
            u = ctypes.windll.user32
            u.GetForegroundWindow.restype = wintypes.HWND
            u.SetForegroundWindow.argtypes = [wintypes.HWND]
            u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            u.GetWindowThreadProcessId.restype = wintypes.DWORD
            u.GetCurrentThreadId.restype = wintypes.DWORD
            u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
            u.BringWindowToTop.argtypes = [wintypes.HWND]
            u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            u.IsIconic.argtypes = [wintypes.HWND]
            if int(u.GetForegroundWindow() or 0) == token:
                return False
            hwnd = wintypes.HWND(token)
            if u.IsIconic(hwnd):
                u.ShowWindow(hwnd, 9)  # SW_RESTORE
            target = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(target))
            current = u.GetCurrentThreadId()
            attached = bool(u.AttachThreadInput(current, target.value, True))
            try:
                u.BringWindowToTop(hwnd)
                u.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    u.AttachThreadInput(current, target.value, False)
            return int(u.GetForegroundWindow() or 0) == token
        if sys.platform == 'darwin':
            pid, info = _mac_window_under_cursor()
            # Activating the Finder *desktop* (or our own ghost window) is what
            # makes an open Finder folder window fall behind during a drag.
            # Folder drops are delivered directly, so only a real application
            # window may ever need activation for the native-paste fallback.
            if not pid or info is None or pid == os.getpid():
                return False
            raised = False
            try:
                from Quartz import kCGWindowOwnerName
                if str(info.get(kCGWindowOwnerName) or '') in _MAC_FINDER_OWNERS:
                    window = _mac_finder_window(pid, info)
                    if window is not None:
                        from ApplicationServices import AXUIElementPerformAction
                        # Finder pastes into its key window. Raising the exact
                        # window under the pointer (not just the Finder app) is
                        # what keeps the drop out of the desktop folder.
                        raised = not AXUIElementPerformAction(window, 'AXRaise')
            except (AttributeError, OSError, ValueError, TypeError, ImportError):
                pass
            from AppKit import NSRunningApplication, NSApplicationActivateIgnoringOtherApps
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is None:
                return raised
            activated = bool(app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps))
            return raised or activated
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return False
    return False


# ---- Windows: resolve the folder under the pointer --------------------------
class _GUID(ctypes.Structure):
    _fields_ = [('Data1', ctypes.c_ulong), ('Data2', ctypes.c_ushort),
                ('Data3', ctypes.c_ushort), ('Data4', ctypes.c_ubyte * 8)]


class _VARIANT(ctypes.Structure):
    # 16-byte VARIANT on x64: vt + 3 reserved words + 8-byte union.
    _fields_ = [('vt', ctypes.c_ushort), ('r1', ctypes.c_ushort),
                ('r2', ctypes.c_ushort), ('r3', ctypes.c_ushort),
                ('value', ctypes.c_ulonglong)]


def _vcall(obj, index, argtypes, *args):
    """Invoke a COM vtable slot (the this pointer is explicit in ctypes)."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
    return prototype(vtbl[index])(obj, *args)


def _iid(value):
    guid = _GUID()
    if ctypes.windll.ole32.IIDFromString(value, ctypes.byref(guid)):
        return None
    return guid


def _window_class(hwnd):
    u = ctypes.windll.user32
    u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    buffer = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(wintypes.HWND(hwnd), buffer, 256)
    return buffer.value


def _desktop_folder():
    # CSIDL_DESKTOPDIRECTORY: the per-user desktop, including OneDrive redirects.
    buffer = ctypes.create_unicode_buffer(1024)
    ok = ctypes.windll.shell32.SHGetSpecialFolderPathW(None, buffer, 0x10, False)
    return Path(buffer.value) if ok and buffer.value else None


def _shell_folder_for(hwnd):
    """Folder displayed by an Explorer window, through IShellWindows/IWebBrowser2."""
    ole32 = ctypes.windll.ole32
    shell = ctypes.c_void_p()
    clsid = _iid('{9BA05972-F6A8-11CF-A442-00A0C90A8F39}')
    iid = _iid('{85CB6900-4D95-11CF-960C-0080C7F4EE85}')
    if clsid is None or iid is None:
        return None
    initialized = ole32.CoInitializeEx(None, 0x2) in (0, 1)  # S_OK, S_FALSE
    try:
        ole32.CoCreateInstance.argtypes = [ctypes.POINTER(_GUID), ctypes.c_void_p,
                                           ctypes.c_ulong, ctypes.POINTER(_GUID),
                                           ctypes.POINTER(ctypes.c_void_p)]
        ole32.CoCreateInstance.restype = ctypes.c_long
        if ole32.CoCreateInstance(ctypes.byref(clsid), None, 0x17, ctypes.byref(iid),
                                  ctypes.byref(shell)) or not shell:
            return None
        loc, root = _VARIANT(), _VARIANT()  # VT_EMPTY
        handle = ctypes.c_long(hwnd)
        browser_dispatch = ctypes.c_void_p()
        # IShellWindows::FindWindowSW, vtable slot 15 (7 IDispatch slots + 8).
        hr = _vcall(shell, 15,
                    [ctypes.POINTER(_VARIANT), ctypes.POINTER(_VARIANT), ctypes.c_int,
                     ctypes.POINTER(ctypes.c_long), ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)],
                    ctypes.byref(loc), ctypes.byref(root), 0, ctypes.byref(handle), 1,
                    ctypes.byref(browser_dispatch))
        if hr or not browser_dispatch:
            return None
        web = _iid('{D30C1661-CDAF-11D0-8A3E-00C04FC9E26E}')
        browser = ctypes.c_void_p()
        _vcall(browser_dispatch, 0, [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
               ctypes.byref(web), ctypes.byref(browser))
        _vcall(browser_dispatch, 2, [])
        if not browser:
            return None
        try:
            url = ctypes.c_void_p()
            # IWebBrowser2::get_LocationURL, vtable slot 31.
            if _vcall(browser, 31, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(url)) or not url:
                return None
            text = ctypes.wstring_at(url.value)
        finally:
            _vcall(browser, 2, [])
        buffer = ctypes.create_unicode_buffer(1024)
        length = ctypes.c_ulong(1024)
        hr = ctypes.windll.shlwapi.PathCreateFromUrlW(text, buffer, ctypes.byref(length), 0)
        return Path(buffer.value) if hr == 0 and buffer.value else None
    finally:
        if shell:
            _vcall(shell, 2, [])
        if initialized:
            ole32.CoUninitialize()


def destination_at_cursor():
    """Return the folder under the pointer, or None when it is not a file target."""
    try:
        if sys.platform == 'win32':
            token = window_at_cursor()
            if not token:
                return None
            cls = _window_class(token)
            if cls in ('Progman', 'WorkerW'):
                return _desktop_folder()
            if cls in ('CabinetWClass', 'ExploreWClass'):
                return _shell_folder_for(token)
        elif sys.platform == 'darwin':
            from Quartz import kCGWindowOwnerName
            pid, info = _mac_window_under_cursor()
            if not pid:
                return None
            if info is not None and str(info.get(kCGWindowOwnerName) or '') in _MAC_FINDER_OWNERS:
                folder = _mac_finder_folder(info, pid)
                if folder is not None:
                    return folder
                # A Finder *folder* window, not the desktop. Deliver through
                # Finder's own paste into that window instead of assuming the
                # desktop: returning the desktop here sent every Win -> Mac
                # folder drop to the desktop even when released inside the
                # folder. ``activate_window_at_cursor`` raises this exact
                # window first, so the native paste has the right target.
                if _mac_finder_window(pid, info) is not None:
                    return None
            # Nothing resolvable under the pointer (desktop, Dock, another app):
            # deliver straight into the desktop folder, mirroring the Windows
            # receiver, so files never vanish into paste-staging.
            return _mac_desktop_folder()
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None
    return None


def _unique(directory, name):
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, suffix = Path(name).stem, Path(name).suffix
    for index in range(1, 100000):
        candidate = directory / f'{stem} ({index}){suffix}'
        if not candidate.exists():
            return candidate
    return None


def copy_into(paths, directory):
    """Copy staged paths into `directory`; return the newly created paths."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    copied = []
    for raw in paths:
        source = Path(raw)
        if not source.exists():
            continue
        target = _unique(directory, source.name)
        if target is None:
            continue
        try:
            if source.is_dir():
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)
        except (OSError, shutil.Error):
            continue
        copied.append(str(target))
    return copied


def paste_files_at_cursor(paths):
    """Deliver staged files to the folder under the pointer.

    Returns (folder, copied_paths) on success, None when the pointer is over an
    application that must receive a native Ctrl+V instead.
    """
    destination = destination_at_cursor()
    if destination is None:
        return None
    copied = copy_into(paths, destination)
    return (destination, copied) if copied else None


def finder_paste_pending():
    """A Finder folder window under the pointer wants Finder's own paste."""
    try:
        if sys.platform != 'darwin':
            return False
        from Quartz import kCGWindowOwnerName
        pid, info = _mac_window_under_cursor()
        return bool(pid and info is not None and pid != os.getpid()
                    and str(info.get(kCGWindowOwnerName) or '') in _MAC_FINDER_OWNERS
                    and _mac_finder_window(pid, info) is not None)
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return False


def deliver_to_desktop(paths):
    """Last-resort delivery when a native paste cannot be injected at all."""
    try:
        directory = _mac_desktop_folder() if sys.platform == 'darwin' else _desktop_folder()
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None
    if directory is None:
        return None
    copied = copy_into(paths, directory)
    return (directory, copied) if copied else None


def deliver_to_folder(paths, folder):
    """Copy staged files into a folder captured earlier (no pointer lookup)."""
    if not folder:
        return None
    copied = copy_into(paths, Path(folder))
    return (Path(folder), copied) if copied else None


def capture_drop_target():
    """Snapshot the drop target at the *release* instant.

    Resolving the destination only when the bytes arrive (seconds later) is
    too late: the injected pointer has usually moved on and the engine has
    already left ``receiving``, so a Finder folder window looks like the
    desktop. The snapshot is plain data, safe to keep on a transfer pending.
    """
    try:
        if sys.platform == 'darwin':
            from Quartz import kCGWindowBounds, kCGWindowNumber, kCGWindowOwnerName
            pid, info = _mac_window_under_cursor()
            desktop = _mac_desktop_folder()
            if (info is not None and pid
                    and str(info.get(kCGWindowOwnerName) or '') in _MAC_FINDER_OWNERS
                    and _mac_finder_window(pid, info) is not None):
                bounds = info.get(kCGWindowBounds) or {}
                folder = _mac_finder_folder(info, pid)
                return dict(platform='darwin', kind='finder_window',
                            folder=str(folder) if folder else None,
                            window_number=info.get(kCGWindowNumber), pid=pid,
                            bounds=(bounds.get('X', 0), bounds.get('Y', 0),
                                    bounds.get('Width', 0), bounds.get('Height', 0)))
            return dict(platform='darwin', kind='desktop',
                        folder=str(desktop) if desktop else None)
        if sys.platform == 'win32':
            folder = destination_at_cursor()
            return dict(platform='win32', kind='folder' if folder else 'app',
                        folder=str(folder) if folder else None)
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return None
    return None


def raise_finder_window(drop):
    """Re-raise the exact Finder window captured at release, without the pointer."""
    if sys.platform != 'darwin' or not drop or drop.get('kind') != 'finder_window':
        return False
    try:
        from ApplicationServices import AXUIElementCopyAttributeValue, AXUIElementPerformAction
        from AppKit import (NSApplicationActivateIgnoringOtherApps, NSRunningApplication)
        pid = int(drop.get('pid') or 0)
        if not pid:
            return False
        error, windows = _mac_ax_attributes(pid)
        if error or not windows:
            return False
        number, bounds = drop.get('window_number'), drop.get('bounds')
        matched = None
        for window in windows:
            if number is not None:
                failed, value = AXUIElementCopyAttributeValue(window, 'AXWindowNumber', None)
                if not failed and value is not None and int(value) == int(number):
                    matched = window
                    break
            geometry = _mac_ax_geometry(window)
            if geometry and bounds and all(abs(a - b) <= 2 for a, b in zip(geometry, bounds)):
                matched = window
                break
        if matched is None:
            return False
        AXUIElementPerformAction(matched, 'AXRaise')
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        return True
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return False
