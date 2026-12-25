"""Make a synthetic paste land where the pointer actually is.

A receiver-side Ctrl+V is injected into whatever window happens to be in the
foreground. While a pointer is being driven from another computer that window
often is not the one under the cursor (or is MouseShare itself), so the paste
lands nowhere useful. Activating the window under the cursor first keeps the
native paste path working for Explorer/Finder as well as for apps that accept
file drops (Chrome, editors, ...). All calls are best-effort and side-effect
free on unsupported platforms or in headless test environments.
"""
import ctypes
import sys
from ctypes import wintypes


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
            from Quartz import CGEventGetLocation, CGEventCreate, kCGWindowListOptionOnScreenOnly
            from Quartz import CGWindowListCopyWindowInfo, kCGWindowBounds, kCGWindowOwnerPID
            event = CGEventCreate(None)
            point = CGEventGetLocation(event) if event else None
            if point is None:
                return None
            windows = CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, 0) or []
            for info in windows:  # ordered front to back
                bounds = info.get(kCGWindowBounds) or {}
                x, y = bounds.get('X', 0), bounds.get('Y', 0)
                w, h = bounds.get('Width', 0), bounds.get('Height', 0)
                if x <= point.x < x + w and y <= point.y < y + h:
                    return int(info.get(kCGWindowOwnerPID) or 0) or None
            return None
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
            token = window_at_cursor()
            if not token:
                return False
            from AppKit import NSRunningApplication, NSApplicationActivateIgnoringOtherApps
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(token)
            if app is None or app.isActive():
                return False
            return bool(app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps))
    except (AttributeError, OSError, ValueError, TypeError, ImportError):
        return False
    return False
