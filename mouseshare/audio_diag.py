"""Self-contained audio diagnostics for speaker and microphone sharing.

Used by the CLI (--audio-probe) and the shared-audio page's diagnostic button.
It checks both halves of the pipeline on this computer: can system sound be
captured, and can PCM be played through the default speaker. No network
connection is needed, so a failure here points at the local machine.
"""
import json
import math
import platform
import sys
import time
from array import array

from .audio_capture import (CHANNELS, CHUNK_BYTES, SAMPLE_RATE, capture_method,
                            capture_supported, create_capture, helper_path,
                            playback_supported, screen_capture_allowed)
from .audio_playback import SpeakerPlayback
from .i18n import tr


def tone_chunk(index, rate=SAMPLE_RATE, channels=CHANNELS, frames=CHUNK_BYTES // 4):
    """A quiet 440 Hz tone; loud enough to hear, safe at any volume."""
    values = array('h')
    for frame in range(frames):
        t = (index * frames + frame) / rate
        sample = int(1200 * math.sin(2 * math.pi * 440 * t))
        for _ in range(channels):
            values.append(sample)
    return values.tobytes()


def probe_playback(duration=0.6):
    ok, reason = playback_supported()
    report = dict(supported=ok, reason=reason, error='', chunks=0)
    if not ok:
        return report
    playback = SpeakerPlayback(SAMPLE_RATE, CHANNELS)
    try:
        playback.start()
        count = max(3, int(duration * SAMPLE_RATE / (CHUNK_BYTES // 4)))
        for index in range(count):
            playback.feed(tone_chunk(index))
            time.sleep(0.02)
        time.sleep(0.15)
        report['chunks'] = count
        report['error'] = playback.error or ''
    except Exception as exc:  # noqa: BLE001 - diagnostics must never crash the app
        report['error'] = str(exc)
    finally:
        playback.stop()
    return report


def probe_capture(duration=2.0):
    ok, reason = capture_supported()
    report = dict(supported=ok, reason=reason, allowed=screen_capture_allowed(),
                  helper=helper_path(), method=capture_method(),
                  chunks=0, peak=0, errors=[])
    if not ok:
        report['errors'].append(reason)
        return report
    if sys.platform == 'darwin' and not report['allowed']:
        # Diagnosis only: obtaining permission belongs to the unified
        # "系统权限" guide shown after installation, not to this probe.
        report['errors'].append(tr('缺少「屏幕录制」权限；请在顶栏「系统权限」中开启并重启 MouseShare'))
        return report
    capture = None

    def on_chunk(pcm):
        report['chunks'] += 1
        if report['chunks'] % 10 == 1:
            samples = array('h')
            samples.frombytes(pcm)
            if samples:
                report['peak'] = max(report['peak'], max(samples), -min(samples))

    try:
        capture = create_capture(on_chunk, lambda message: report['errors'].append(message))
        capture.start()
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline and not report['errors']:
            time.sleep(0.05)
    except Exception as exc:  # noqa: BLE001
        report['errors'].append(str(exc))
    finally:
        if capture is not None:
            capture.stop()
    return report


def probe_microphone(duration=1.0):
    """Physical microphone capture and virtual-cable availability."""
    from .mic_capture import (create_mic_capture, mic_capture_method,
                              mic_capture_supported)
    from .mic_playback import virtual_mic_devices
    ok, reason = mic_capture_supported()
    report = dict(supported=ok, reason=reason, method=mic_capture_method(),
                  virtual_devices=virtual_mic_devices(), chunks=0, peak=0, errors=[])
    if not ok:
        report['errors'].append(reason)
        return report
    capture = None

    def on_chunk(pcm):
        report['chunks'] += 1
        if report['chunks'] % 10 == 1:
            samples = array('h')
            samples.frombytes(pcm)
            if samples:
                report['peak'] = max(report['peak'], max(samples), -min(samples))

    try:
        capture = create_mic_capture(on_chunk, lambda message: report['errors'].append(message))
        capture.start()
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline and not report['errors']:
            time.sleep(0.05)
    except Exception as exc:  # noqa: BLE001
        report['errors'].append(str(exc))
    finally:
        if capture is not None:
            capture.stop()
    return report


def diagnose(duration=2.0):
    from . import __version__
    result = dict(version=__version__, platform=sys.platform,
                  release=platform.platform(), machine=platform.machine(),
                  capture=probe_capture(duration), playback=probe_playback(),
                  microphone=probe_microphone(min(1.0, duration)))
    try:
        import soundcard  # noqa: F401
        import numpy
        result['soundcard'] = soundcard.__file__
        result['numpy'] = numpy.__version__
    except Exception as exc:  # noqa: BLE001
        result['libraries_error'] = str(exc)
    result['report'] = format_report(result)
    return result


def format_report(result):
    capture, playback = result.get('capture', {}), result.get('playback', {})
    mic = result.get('microphone', {})
    lines = [f"MouseShare {result.get('version', '')} · {result.get('platform', '')} "
             f"{result.get('machine', '')} · {result.get('release', '')}",
             f"soundcard: {result.get('soundcard', result.get('libraries_error', 'missing'))}",
             f"numpy: {result.get('numpy', 'missing')}",
             f"采集方式: {capture.get('method', '')}",
             f"采集支持: {capture.get('supported')} {capture.get('reason', '')} "
             f"屏幕录制权限: {capture.get('allowed')} helper: {capture.get('helper')}",
             f"采集结果: {capture.get('chunks')} 块, 峰值 {capture.get('peak')}, "
             f"错误 {capture.get('errors') or '无'}",
             f"播放支持: {playback.get('supported')} {playback.get('reason', '')}, "
             f"播放 {playback.get('chunks')} 块, 错误 {playback.get('error') or '无'}",
             f"麦克风方式: {mic.get('method', '')}",
             f"麦克风支持: {mic.get('supported')} {mic.get('reason', '')}, "
             f"虚拟声卡: {mic.get('virtual_devices') or '未检测到'}",
             f"麦克风结果: {mic.get('chunks')} 块, 峰值 {mic.get('peak')}, "
             f"错误 {mic.get('errors') or '无'}"]
    if not capture.get('supported') or capture.get('errors') or not capture.get('chunks'):
        lines.append(tr('结论：本机无法采集系统声音，请先解决上面的错误（权限或音频组件）。'))
    elif not playback.get('supported') or playback.get('error'):
        lines.append(tr('结论：本机无法播放共享声音，请先解决播放器错误。'))
    else:
        lines.append(tr('结论：本机采集与播放组件正常；若仍无声，请检查两端的「共享音频」开关、角色与状态栏提示。'))
    if mic.get('supported') and (mic.get('errors') or not mic.get('chunks')):
        lines.append(tr('麦克风提示：本机麦克风采集未成功，请检查系统「麦克风」权限与默认输入设备。'))
    return '\n'.join(lines)


def write_report(path, result):
    from pathlib import Path
    Path(path).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
