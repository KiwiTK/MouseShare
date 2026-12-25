"""Capture this computer's system sound for speaker sharing.

Windows uses WASAPI loopback through `soundcard`; macOS runs the small
ScreenCaptureKit helper (`assets/audiocap`) because CoreAudio has no built-in
loopback without a virtual sound card. Both deliver interleaved signed 16-bit
stereo PCM at 48 kHz, which is what the speaker computer plays.
"""
import subprocess
import sys
import threading
from pathlib import Path

from .i18n import tr

SAMPLE_RATE = 48000
CHANNELS = 2
CHUNK_FRAMES = 960  # 20 ms; keeps latency low without flooding the LAN
CHUNK_BYTES = CHUNK_FRAMES * CHANNELS * 2


class AudioCaptureError(Exception):
    pass


def prepare_audio_thread():
    """Initialise COM (multithreaded) for the calling worker thread on Windows.

    `soundcard` calls CoInitializeEx once at import time, on whichever thread
    imported it (usually the GUI thread). COM is per-thread, so the capture and
    playback worker threads must initialise it themselves or WASAPI calls fail
    with CO_E_NOTINITIALIZED. Safe to call repeatedly; S_OK / S_FALSE /
    RPC_E_CHANGED_MODE are all fine.
    """
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
    except Exception:
        pass


def helper_path():
    path = Path(__file__).parent / 'assets' / 'audiocap'
    return str(path) if path.is_file() else None


def capture_supported():
    """(ok, reason) for capturing system sound on this platform."""
    if sys.platform == 'darwin':
        if not helper_path():
            return False, tr('macOS 音频采集组件缺失，请使用安装包或运行 scripts/build.py')
        return True, ''
    if sys.platform == 'win32':
        try:
            import soundcard  # noqa: F401
        except Exception:
            return False, tr('缺少 Windows 音频组件（soundcard）')
        return True, ''
    return False, tr('当前系统暂不支持共享扬声器（仅支持 Windows 与 macOS）')


def playback_supported():
    if sys.platform not in ('darwin', 'win32'):
        return False, tr('共享扬声器目前仅在 Windows 与 macOS 上可用')
    try:
        import soundcard  # noqa: F401
        return True, ''
    except Exception:
        return False, tr('缺少音频播放组件（soundcard）')


def capture_method():
    if sys.platform == 'darwin':
        return tr('macOS 通过 ScreenCaptureKit 采集系统声音（需在「系统权限」中开启「屏幕录制」并重启软件）。')
    if sys.platform == 'win32':
        return tr('Windows 通过 WASAPI 回环采集默认扬声器的声音，不需要虚拟声卡。')
    return tr('共享扬声器目前仅在 Windows 与 macOS 上可用。')


def screen_capture_allowed():
    """macOS: whether Screen Recording permission is granted; True elsewhere."""
    if sys.platform != 'darwin':
        return True
    try:
        from Quartz import CGPreflightScreenCaptureAccess
        return bool(CGPreflightScreenCaptureAccess())
    except Exception:
        return True


def request_screen_capture():
    """Prompt for Screen Recording once, from the unified permission guide."""
    if sys.platform != 'darwin':
        return False
    try:
        from Quartz import CGRequestScreenCaptureAccess
        return bool(CGRequestScreenCaptureAccess())
    except (ImportError, AttributeError, ValueError, OSError):
        return False


def float_to_pcm16(samples):
    import numpy as np
    data = np.asarray(samples, dtype='<f4')
    if data.ndim == 1:
        data = data.reshape(-1, 1)
    data = np.clip(data, -1.0, 1.0)
    return (data * 32767.0).astype('<i2').tobytes()


def _read_exact(stream, size):
    parts = []
    remaining = size
    while remaining > 0:
        data = stream.read(remaining)
        if not data:
            return b''
        parts.append(data)
        remaining -= len(data)
    return b''.join(parts)


class CaptureBase:
    def __init__(self, on_chunk, on_error):
        self.on_chunk, self.on_error = on_chunk, on_error
        self._stop = threading.Event()
        self._thread = None
        self._proc = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True, name='audio-capture')
        self._thread.start()

    def stop(self):
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)

    def alive(self):
        return self._thread is not None and self._thread.is_alive()

    def _run(self):
        raise NotImplementedError


def loopback_microphone(sc, speaker):
    """Pick the WASAPI loopback microphone that belongs to `speaker`."""
    name = str(getattr(speaker, 'name', '') or speaker)
    try:
        microphones = sc.all_microphones(include_loopback=True)
    except Exception:
        microphones = []
    for microphone in microphones:
        if getattr(microphone, 'isloopback', False) and getattr(microphone, 'name', None) == name:
            return microphone
    return sc.get_microphone(name, include_loopback=True)


class WindowsLoopbackCapture(CaptureBase):
    """WASAPI loopback of the default speaker via soundcard."""

    def _run(self):
        try:
            prepare_audio_thread()
            import soundcard as sc
            speaker = sc.default_speaker()
            if speaker is None:
                raise AudioCaptureError(tr('没有找到默认扬声器，无法采集系统声音'))
            microphone = loopback_microphone(sc, speaker)
            if microphone is None:
                raise AudioCaptureError(tr('当前扬声器不支持回环采集，请更新声卡驱动'))
            with microphone.recorder(samplerate=SAMPLE_RATE, channels=CHANNELS) as recorder:
                while not self._stop.is_set():
                    frames = recorder.record(numframes=CHUNK_FRAMES)
                    self.on_chunk(float_to_pcm16(frames))
        except Exception as exc:
            if not self._stop.is_set():
                self.on_error(str(exc))


class MacScreenCapture(CaptureBase):
    """ScreenCaptureKit system-audio capture through the bundled helper."""

    def _error_text(self, code, detail):
        text = (detail or '').strip()
        if code == 2 or 'permission_denied' in text:
            return tr('需要开启系统「屏幕录制」权限才能采集本机声音：请在「系统设置 → 隐私与安全性 → 屏幕录制」勾选 MouseShare，然后重新开启共享音频；若仍提示权限不足，请退出并重新打开 MouseShare')
        if code == 3 or 'no_display' in text:
            return tr('没有找到可用的显示器，无法通过 ScreenCaptureKit 采集系统声音')
        if 'stream_stopped' in text or 'start ' in text or 'shareable_content' in text or 'timeout' in text:
            return tr('系统声音采集失败：{p0}', p0=text[:120])
        return tr('系统声音采集失败：{p0}', p0=(text or tr('未知错误'))[:120])

    def _run(self):
        helper = helper_path()
        if not helper:
            self.on_error(tr('macOS 音频采集组件缺失，请使用安装包或运行 scripts/build.py'))
            return
        try:
            proc = subprocess.Popen([helper], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as exc:
            self.on_error(tr('无法启动系统声音采集：{p0}', p0=str(exc)))
            return
        self._proc = proc
        try:
            while not self._stop.is_set():
                chunk = _read_exact(proc.stdout, CHUNK_BYTES)
                if not chunk:
                    break
                self.on_chunk(chunk)
        except (OSError, ValueError):
            pass
        finally:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
            try:
                detail = (proc.stderr.read() or b'').decode('utf-8', 'replace')
            except OSError:
                detail = ''
            for stream in (proc.stdout, proc.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
        if not self._stop.is_set():
            self.on_error(self._error_text(proc.returncode, detail))


def create_capture(on_chunk, on_error):
    if sys.platform == 'darwin':
        return MacScreenCapture(on_chunk, on_error)
    if sys.platform == 'win32':
        return WindowsLoopbackCapture(on_chunk, on_error)
    raise AudioCaptureError(tr('当前系统暂不支持共享扬声器（仅支持 Windows 与 macOS）'))
