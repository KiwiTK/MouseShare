"""Capture this computer's physical microphone for microphone sharing.

Windows and macOS both expose the default input device through `soundcard`.
Output is interleaved signed 16-bit PCM at 48 kHz (stereo when the device
allows it, otherwise mono negotiated back through ``on_format``), matching
the speaker-sharing wire format so both kinds of streams share one transport.
"""
import sys

from .audio_capture import (CHANNELS, CHUNK_FRAMES, SAMPLE_RATE,
                            AudioCaptureError, CaptureBase, float_to_pcm16,
                            prepare_audio_thread)
from .i18n import tr

MIC_ROLES = ('off', 'source', 'sink')


def mic_capture_supported():
    """(ok, reason) for capturing this computer's microphone."""
    if sys.platform not in ('darwin', 'win32'):
        return False, tr('共享麦克风目前仅在 Windows 与 macOS 上可用')
    try:
        import soundcard  # noqa: F401
        import numpy  # noqa: F401
    except Exception:
        return False, tr('缺少麦克风采集组件（soundcard / numpy）')
    return True, ''


def mic_capture_method():
    if sys.platform == 'darwin':
        return tr('macOS 通过 CoreAudio 采集默认麦克风（首次使用需开启「麦克风」权限）。')
    if sys.platform == 'win32':
        return tr('Windows 通过 WASAPI 采集默认麦克风，无需虚拟声卡。')
    return tr('共享麦克风目前仅在 Windows 与 macOS 上可用。')


def request_microphone_permission():
    """macOS: trigger the TCC microphone prompt once (Info.plist has the key).

    CoreAudio itself prompts on first microphone access when
    NSMicrophoneUsageDescription is present. AVFoundation is only used when
    available; the app does not depend on that framework.
    """
    if sys.platform != 'darwin':
        return False
    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio
        AVCaptureDevice.requestAccessForMediaType_completionHandler_(
            AVMediaTypeAudio, lambda granted: None)
        return True
    except Exception:
        return False


def microphone_error_text(exc):
    text = str(exc) or tr('麦克风采集已停止')
    lowered = text.lower()
    if any(word in lowered for word in ('permission', 'denied', 'not authorized',
                                        'tcc', 'kaudiouniterr')):
        return (tr('需要开启系统「麦克风」权限：请在「系统设置 → 隐私与安全性 → 麦克风」勾选 MouseShare，然后重新开启共享麦克风。')
                + ' ' + tr('详细原因：{p0}', p0=text[:120]))
    return text


class MicrophoneCapture(CaptureBase):
    """Default physical microphone -> 48 kHz 16-bit PCM chunks."""

    def __init__(self, on_chunk, on_error, on_format=None):
        super().__init__(on_chunk, on_error)
        self.on_format = on_format

    def _run(self):
        try:
            prepare_audio_thread()
            import soundcard as sc
            microphone = sc.default_microphone()
            if microphone is None:
                raise AudioCaptureError(tr('没有找到默认麦克风，无法共享麦克风'))
            last_error = None
            for channels in (CHANNELS, 1):
                try:
                    with microphone.recorder(samplerate=SAMPLE_RATE,
                                             channels=channels) as recorder:
                        if self.on_format:
                            self.on_format(channels)
                        while not self._stop.is_set():
                            frames = recorder.record(numframes=CHUNK_FRAMES)
                            self.on_chunk(float_to_pcm16(frames))
                    return
                except Exception as exc:
                    last_error = exc
                    if self._stop.is_set():
                        return
            raise AudioCaptureError(str(last_error) if last_error else
                                    tr('无法打开默认麦克风'))
        except Exception as exc:
            if not self._stop.is_set():
                self.on_error(microphone_error_text(exc))


def create_mic_capture(on_chunk, on_error, on_format=None):
    ok, reason = mic_capture_supported()
    if not ok:
        raise AudioCaptureError(reason)
    return MicrophoneCapture(on_chunk, on_error, on_format)
