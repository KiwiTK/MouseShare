"""Elect one long-lived instance per user.

Login can start two copies milliseconds apart: one from the launch agent and one
from macOS reopening the application.  Probing the local socket cannot tell them
apart because neither is listening yet, so ownership is decided by an atomic lock
file that records the process id, and the loser then waits for the winner's socket
instead of starting a second copy.
"""
import os
import sys
import time

from PySide6.QtNetwork import QLocalSocket

from .config import data_dir

# How long to wait for an instance that is already starting up.
START_TIMEOUT = 10.0
# How long a cold start may spend looking for a socket that should not exist.
PROBE_TIMEOUT = 0.4

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _proc_path(pid):
    """Return the executable path of a live pid, or '' when unavailable.

    A lock file records only a pid, but pids get recycled: after our previous
    instance exits, the OS can hand that same number to an unrelated process
    (seen in the wild: a stale MouseShare lock pointing at ctkahp.b).  kill(pid,0)
    then says 'alive' and startup deadlocks waiting for a socket that never
    comes.  Checking the process image path tells a real owner from a recycled
    pid.  Returns '' when no authoritative source exists.
    """
    if sys.platform == "darwin":
        import ctypes
        import ctypes.util
        libc_path = ctypes.util.find_library("c")
        if not libc_path:
            return ""
        libc = ctypes.CDLL(libc_path)
        # Set the signature explicitly.  Without argtypes ctypes passes pid as
        # a 32-bit int and silently truncates larger values.
        libc.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.proc_pidpath.restype = ctypes.c_int
        buf = ctypes.create_string_buffer(1024)
        length = libc.proc_pidpath(pid, buf, ctypes.c_uint32(len(buf)))
        return buf.value.decode("utf-8", "replace") if length > 0 else ""
    if sys.platform.startswith("linux"):
        try:
            return os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return ""
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(4096)
            size = ctypes.c_uint(len(buf))
            ok = k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
            return buf.value if ok else ""
        finally:
            k32.CloseHandle(handle)
    return ""


def _pid_exists(pid):
    """Authoritative answer to 'is there really a process with this pid?'

    Used to confirm an EPERM from kill(pid, 0), which on macOS can also mean
    the pid is already gone.  Return None where no authoritative source exists
    so the caller can fall back to the conservative old behaviour.
    """
    path = _proc_path(pid)
    if path:
        return True
    # On macOS/Linux an empty path from the authoritative API means the pid is
    # genuinely gone (proc_pidpath returns 0; /proc/<pid> is absent).  Guard
    # against a broken API environment: if even our own pid is invisible, the
    # lookup cannot be trusted — fall back to the conservative "assume alive".
    if sys.platform == "darwin":
        if _proc_path(os.getpid()):
            return False
        return None
    if sys.platform.startswith("linux"):
        return os.path.isdir(f"/proc/{pid}")
    if sys.platform == "win32":
        # OpenProcess failing with ACCESS_DENIED (5) means a privileged live
        # process — treat as alive, matching the historical behaviour.
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if h:
            k32.CloseHandle(h)
            return True
        return ctypes.get_last_error() == 5
    return None


def alive(pid):
    """True while that process is still running.

    os.kill(pid, 0) is the usual probe, but it is POSIX only: on Windows signal 0
    is CTRL_C_EVENT, so the call would interrupt every process sharing the
    console rather than test the pid.
    """
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # ACCESS_DENIED means the recorded owner runs more privileged than
            # us (started elevated once, or the pre-logon SYSTEM copy): treat
            # it as alive — declaring it dead and claiming the lock over it is
            # how double instances are born.
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # EPERM is ambiguous: a more privileged live owner, or a dead pid on
        # macOS.  Confirm with an authoritative lookup when one is available;
        # only fall back to "assume alive" on platforms without such a source.
        confirmed = _pid_exists(pid)
        return True if confirmed is None else confirmed
    except OSError:
        return False
    return True


def lock_file(name):
    return data_dir() / f"instance-{name}.lock"


def _self_identity():
    """The image path written into a fresh lock, used to detect pid reuse."""
    return _proc_path(os.getpid()) or sys.executable


def _parse_lock(path):
    """Read a lock as (pid, image_path). Empty path means legacy pid-only."""
    try:
        raw = path.read_text().strip()
    except OSError:
        return None, ""
    pid_text, sep, image = raw.partition("|")
    try:
        pid = int(pid_text)
    except ValueError:
        return None, ""
    return pid, image.strip() if sep else ""


def owner(path):
    """Return the recorded process id, or None when that process is gone.

    A live pid alone is not proof: pids are recycled, so a stale lock can point
    at an unrelated process that happens to reuse the number.  When the lock
    records an image path, require it to still match the process behind the pid.
    """
    pid, image = _parse_lock(path)
    if pid is None or pid <= 0 or pid == os.getpid():
        return None
    if not alive(pid):
        return None
    if image:
        current = _proc_path(pid)
        # Only reject when we could authoritatively read a different image.
        # An unreadable path (rights) is inconclusive, not a reason to steal a
        # lock that might belong to a privileged live owner.
        if current and os.path.normcase(current) != os.path.normcase(image):
            return None
    return pid


def claim(path):
    """Take ownership atomically. False means another copy got there first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except (FileExistsError, OSError):
        return False
    with os.fdopen(handle, "w") as stream:
        stream.write(f"{os.getpid()}|{_self_identity()}")
    return True


def release(path):
    """Drop ownership, but never a lock that now belongs to another copy."""
    pid, _ = _parse_lock(path)
    if pid == os.getpid():
        discard(path)


def discard(path):
    try:
        path.unlink()
    except OSError:
        pass


def forward(name, payload, timeout):
    """Hand a request to the running instance, retrying while it comes up."""
    deadline = time.monotonic() + timeout
    while True:
        client = QLocalSocket()
        client.connectToServer(name)
        if client.waitForConnected(300):
            client.write(payload)
            client.waitForBytesWritten(300)
            client.disconnectFromServer()
            return True
        client.abort()
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
