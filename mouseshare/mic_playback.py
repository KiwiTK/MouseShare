"""Feed a received microphone stream into a virtual microphone device.

Windows and macOS do not let a normal app register a system microphone
directly. A free virtual audio cable provides the bridge: we play PCM into
its *output* end (CABLE Input / BlackHole 2ch), and conferencing apps record
from its *input* end (CABLE Output / BlackHole 2ch).

When no virtual cable is installed (or it fails to open), playback falls back
to the default speaker so the link can still be verified by ear; the UI states
this explicitly instead of failing silently.
"""
from .audio_playback import SpeakerPlayback
from .i18n import tr

# Ordered by preference; names are matched case-insensitively as substrings.
VIRTUAL_MIC_HINTS = ('cable input', 'blackhole', 'voicemeeter input',
                     'voicemeeter aux input', 'vb-audio virtual cable')


def _speaker_names():
    try:
        import soundcard as sc
        return [str(getattr(s, 'name', '')) for s in sc.all_speakers()]
    except Exception:
        return []


def virtual_mic_devices():
    """Speaker-side endpoints that loop back as a virtual microphone."""
    names = _speaker_names()
    ranked = []
    for hint in VIRTUAL_MIC_HINTS:
        for name in names:
            if hint in name.lower() and name not in ranked:
                ranked.append(name)
    return ranked


def choose_mic_output(preferred=''):
    """(device_name, is_virtual) for the mic sink; empty name means auto."""
    preferred = (preferred or '').strip()
    if preferred == '__speaker__':
        return '', False
    names = _speaker_names()
    if preferred:
        for name in names:
            if name.lower() == preferred.lower():
                return name, any(h in name.lower() for h in VIRTUAL_MIC_HINTS)
        for name in names:
            if preferred.lower() in name.lower():
                return name, any(h in name.lower() for h in VIRTUAL_MIC_HINTS)
    virtual = virtual_mic_devices()
    return (virtual[0], True) if virtual else ('', False)


class MicPlayback(SpeakerPlayback):
    """Play into a virtual cable if available, otherwise the default speaker."""

    def __init__(self, rate, channels, device=None, on_error=None):
        self.device = device or ''
        self.virtual_active = False
        self.fallback_reason = ''
        super().__init__(rate, channels, on_error)

    def _open_speaker(self, sc):
        if self.device:
            try:
                speaker = sc.get_speaker(self.device)
                if speaker is not None:
                    self.virtual_active = True
                    return speaker
                self.fallback_reason = tr('未找到虚拟声卡「{p0}」，已回退到本机扬声器监听',
                                          p0=self.device)
            except Exception as exc:
                self.fallback_reason = tr('虚拟声卡「{p0}」不可用（{p1}），已回退到本机扬声器监听',
                                          p0=self.device, p1=str(exc)[:80])
        return sc.default_speaker()


def virtual_mic_hint():
    """Short UI description of the free virtual cable options."""
    return tr('让会议软件使用对端麦克风：接收端安装免费的 VB-CABLE（Windows）或 BlackHole 2ch（macOS），然后在会议软件里选择 CABLE Output / BlackHole 2ch 作为麦克风；未安装时会先在本机扬声器播放，便于验证链路。')
