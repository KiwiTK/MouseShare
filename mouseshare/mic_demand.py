"""Detect whether a local app is actually using a virtual microphone.

Mirrors Oink's demand model: the microphone source only opens and captures
its physical microphone while the receiving computer has a real consumer
(WeChat / Tencent Meeting / Zoom / a recorder) recording from the virtual
cable. Without a consumer the source releases the microphone entirely, so the
mic indicator disappears and the device is not held open just because a pair
is connected.

`consumer_active(device_name)` returns:
  True  - a local app is recording from the virtual microphone
  False - definitely nobody is using it
  None  - cannot tell on this OS/version (callers keep the old behaviour and
          allow capture; never block sharing on a failed probe)

Probes are best-effort and read-only: they never open audio streams and never
change the user's default devices.
"""
import re
import sys

_FLOW_RENDER = 0
_FLOW_CAPTURE = 1


def windows_capture_endpoint_name(speaker_name):
    """Derive the recording-endpoint name from the render endpoint we play into."""
    name = (speaker_name or '').strip()
    if not name or 'cable input' not in name.lower():
        return ''
    return re.sub(r'cable\s+input', 'CABLE Output', name, flags=re.IGNORECASE)


def consumer_active(device_name):
    """Best-effort tri-state consumer probe for `device_name`."""
    if not device_name:
        return None
    try:
        if sys.platform == 'darwin':
            return _macos_consumer(device_name)
        if sys.platform == 'win32':
            return _windows_consumer(device_name)
    except Exception:
        return None
    return None


# ---- macOS: CoreAudio HAL ---------------------------------------------------

class _CoreAudioAddress:
    """ctypes mirror of AudioObjectPropertyAddress."""

    def __new__(cls):
        import ctypes
        class Address(ctypes.Structure):
            _fields_ = [('selector', ctypes.c_uint32), ('scope', ctypes.c_uint32),
                        ('element', ctypes.c_uint32)]
        return Address


_ca_lib = None


def _fourcc(text):
    return int.from_bytes(text.encode('ascii'), 'big')


def _core_audio():
    """Load CoreAudio + CoreFoundation with argument types (cached)."""
    global _ca_lib
    if _ca_lib is not None:
        return _ca_lib
    import ctypes
    ca = ctypes.CDLL('/System/Library/Frameworks/CoreAudio.framework/CoreAudio')
    cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    address = _CoreAudioAddress()
    ca.AudioObjectGetPropertyDataSize.argtypes = [
        ctypes.c_uint32, ctypes.POINTER(address), ctypes.c_uint32, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32)]
    ca.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
    ca.AudioObjectGetPropertyData.argtypes = [
        ctypes.c_uint32, ctypes.POINTER(address), ctypes.c_uint32, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    ca.AudioObjectGetPropertyData.restype = ctypes.c_int32
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p,
                                      ctypes.c_long, ctypes.c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_uint8
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    _ca_lib = (ca, cf, address)
    return _ca_lib


def _ca_address(selector):
    ca, _cf, address = _core_audio()
    return address(_fourcc(selector), _fourcc('glob'), 0)


def _ca_read_bytes(obj, selector):
    import ctypes
    ca, _cf, address = _core_audio()
    prop = _ca_address(selector)
    size = ctypes.c_uint32(0)
    status = ca.AudioObjectGetPropertyDataSize(obj, ctypes.byref(prop), 0, None,
                                               ctypes.byref(size))
    if status != 0:
        return None
    if not size.value:
        return b''
    buffer = ctypes.create_string_buffer(size.value)
    used = ctypes.c_uint32(size.value)
    status = ca.AudioObjectGetPropertyData(obj, ctypes.byref(prop), 0, None,
                                           ctypes.byref(used), buffer)
    if status != 0:
        return None
    return buffer.raw[:used.value]


def _ca_read_u32s(obj, selector):
    import struct
    raw = _ca_read_bytes(obj, selector)
    if raw is None:
        return None
    count = len(raw) // 4
    return list(struct.unpack(f'<{count}I', raw[:count * 4]))


def _ca_read_string(obj, selector):
    import ctypes
    ca, cf, _address = _core_audio()
    raw = _ca_read_bytes(obj, selector)
    if raw is None or len(raw) < 8:
        return ''
    ref = ctypes.c_void_p.from_buffer_copy(raw[:8]).value
    if not ref:
        return ''
    try:
        out = ctypes.create_string_buffer(512)
        ok = cf.CFStringGetCString(ctypes.c_void_p(ref), out, len(out), 0x08000100)
        return out.value.decode('utf-8', 'replace') if ok else ''
    finally:
        cf.CFRelease(ctypes.c_void_p(ref))


def _macos_consumer(device_name):
    """macOS: per-process CoreAudio input activity (14.4+) or running state."""
    system_object = 1
    devices = _ca_read_u32s(system_object, 'dev#')
    if devices is None:
        return None
    wanted = device_name.strip().lower()
    target = None
    for device in devices:
        name = _ca_read_string(device, 'lnam').strip().lower()
        if name and (name == wanted or name in wanted or wanted in name):
            target = device
            break
    if target is None:
        return None
    # macOS 14.4+ exposes per-process objects with an input-running flag,
    # which distinguishes a real recorder from our own playback into the
    # same combined virtual device (BlackHole is input + output on one id).
    processes = _ca_read_u32s(system_object, 'prs#')
    if processes is not None:
        import os
        own_pid = os.getpid()
        for process in processes:
            pids = _ca_read_u32s(process, 'ppid')
            if not pids or pids[0] == own_pid:
                continue
            used = _ca_read_u32s(process, 'pdv#')
            if not used or target not in used:
                continue
            running = _ca_read_u32s(process, 'isri')
            if running and running[0] == 1:
                return True
        return False
    # Older macOS: DeviceIsRunningSomewhere is reliable for "idle", but our own
    # playback keeps it true on a combined device, so true means unknown.
    running = _ca_read_u32s(target, 'gone')
    if running is not None and running[0] == 0:
        return False
    return None


# ---- Windows: WASAPI capture-session enumeration ---------------------------

def _guid(text):
    import ctypes
    import uuid
    class GUID(ctypes.Structure):
        _fields_ = [('Data1', ctypes.c_uint32), ('Data2', ctypes.c_uint16),
                    ('Data3', ctypes.c_uint16), ('Data4', ctypes.c_ubyte * 8)]
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


_CLSID_MMDEVICE_ENUMERATOR = 'BCDE0395-E52F-467C-8E3D-C4579291692E'
_IID_IMMDEVICE_ENUMERATOR = 'A95664D2-9614-4F35-A746-DE8DB63617E6'
_IID_IAUDIOSESSION_MANAGER2 = '77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F'
_CLSCTX_ALL = 23
_AUDIO_SESSION_STATE_ACTIVE = 1


def _com_call(pointer, index, argtypes, *args):
    """Invoke vtable slot `index` of a raw COM interface pointer."""
    import ctypes
    prototype = getattr(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE)
    vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    function = prototype(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtable[index])
    return function(pointer, *args)


def _com_release(pointer):
    if pointer and getattr(pointer, 'value', None):
        try:
            _com_call(pointer, 2, [])
        except Exception:
            pass


def _windows_active_capture_session(endpoint_id):
    """Any active IAudioSession on this capture endpoint means a recorder runs."""
    import ctypes
    ole32 = ctypes.windll.ole32
    # Cooperative init may have already run on the GUI thread; RPC_E_CHANGED_MODE
    # (-2147417850) still allows COM for this thread, so only fatal failures bail.
    hr_init = ole32.CoInitializeEx(None, 0x0)
    if hr_init not in (0, 1, -2147417850):
        return None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)]
    ole32.CoCreateInstance.restype = ctypes.c_long
    clsid = _guid(_CLSID_MMDEVICE_ENUMERATOR)
    iid = _guid(_IID_IMMDEVICE_ENUMERATOR)
    enumerator = ctypes.c_void_p()
    hr = ctypes.windll.ole32.CoCreateInstance(
        ctypes.cast(ctypes.byref(clsid), ctypes.POINTER(ctypes.c_void_p)), None, _CLSCTX_ALL,
        ctypes.cast(ctypes.byref(iid), ctypes.POINTER(ctypes.c_void_p)), ctypes.byref(enumerator))
    if hr != 0 or not enumerator.value:
        return None
    device = ctypes.c_void_p()
    manager = ctypes.c_void_p()
    sessions = ctypes.c_void_p()
    try:
        hr = _com_call(enumerator, 5, [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)],
                       endpoint_id, ctypes.byref(device))
        if hr != 0 or not device.value:
            return None
        manager_iid = _guid(_IID_IAUDIOSESSION_MANAGER2)
        hr = _com_call(device, 3, [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32,
                                    ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                       ctypes.cast(ctypes.byref(manager_iid), ctypes.POINTER(ctypes.c_void_p)),
                       _CLSCTX_ALL, None, ctypes.byref(manager))
        if hr != 0 or not manager.value:
            return None
        hr = _com_call(manager, 5, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(sessions))
        if hr != 0 or not sessions.value:
            return None
        count = ctypes.c_int(0)
        hr = _com_call(sessions, 3, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(count))
        if hr != 0 or count.value < 0 or count.value > 256:
            return None
        for index in range(count.value):
            control = ctypes.c_void_p()
            hr = _com_call(sessions, 4, [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)],
                           index, ctypes.byref(control))
            if hr != 0 or not control.value:
                continue
            try:
                state = ctypes.c_int(0)
                hr = _com_call(control, 3, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(state))
                if hr == 0 and state.value == _AUDIO_SESSION_STATE_ACTIVE:
                    return True
            finally:
                _com_release(control)
        return False
    finally:
        for pointer in (sessions, manager, device, enumerator):
            _com_release(pointer)


def _windows_capture_endpoint_id(device_name):
    """Resolve the capture endpoint id matching a render endpoint name."""
    capture_name = windows_capture_endpoint_name(device_name)
    if not capture_name:
        return ''
    wanted = capture_name.lower()
    try:
        import soundcard as sc
        microphones = sc.all_microphones()
    except Exception:
        return ''
    for microphone in microphones:
        name = str(getattr(microphone, 'name', '') or '')
        if wanted in name.lower() or name.lower() in wanted:
            return str(getattr(microphone, 'id', '') or '')
    return ''


def _windows_consumer(device_name):
    from .audio_capture import prepare_audio_thread
    prepare_audio_thread()
    endpoint = _windows_capture_endpoint_id(device_name)
    if not endpoint:
        return None
    return _windows_active_capture_session(endpoint)
