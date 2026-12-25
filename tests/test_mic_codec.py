"""Opus microphone codec: headers, framing, round-trip, corruption recovery."""
import pytest

from mouseshare import mic_codec


def test_opus_header_validation_and_framing():
    header = mic_codec.opus_header(2)
    assert mic_codec.valid_mic_header(header)
    assert mic_codec.valid_mic_header(mic_codec.pcm_header(2, 3840))
    assert mic_codec.valid_mic_header(mic_codec.pcm_header(1, 1920))
    bad_headers = [
        dict(header, rate=44100),
        dict(header, codec='pcm'),
        dict(header, channels=3),
        dict(header, frame=480),
        dict(header, chunk=2048),
        dict(header, version=3),
    ]
    for bad in bad_headers:
        assert not mic_codec.valid_mic_header(bad)
    framed = mic_codec.pack_frame(b'\x01\x02\x03')
    assert framed == b'\x00\x03\x01\x02\x03'


def test_encoder_rejects_unsupported_channels():
    if not mic_codec.opus_available():
        pytest.skip('libopus not available on this platform')
    with pytest.raises(ValueError):
        mic_codec.OpusEncoder(3)
    with pytest.raises(ValueError):
        mic_codec.OpusDecoder(0)


@pytest.mark.skipif(not mic_codec.opus_available(), reason='libopus not available')
def test_opus_roundtrip_stereo_and_mono_20ms_frames():
    import numpy as np
    enc = mic_codec.OpusEncoder(2)
    dec = mic_codec.OpusDecoder(2)
    tone = (np.sin(np.arange(960) * 0.1) * 8000).astype('<i2')
    stereo = np.stack([tone, tone], axis=1).tobytes()
    packets = enc.encode(stereo)
    assert len(packets) == 1 and 1 <= len(packets[0]) <= mic_codec.MAX_PACKET_BYTES
    decoded = dec.decode(packets[0])
    assert len(decoded) == len(stereo)
    samples = np.frombuffer(decoded, dtype='<i2')
    assert int(np.abs(samples).max()) > 1000

    enc1 = mic_codec.OpusEncoder(1)
    dec1 = mic_codec.OpusDecoder(1)
    mono = enc1.encode(tone.tobytes())
    assert len(mono) == 1 and len(mono[0]) <= mic_codec.MAX_PACKET_BYTES
    assert len(dec1.decode(mono[0])) == 1920


@pytest.mark.skipif(not mic_codec.opus_available(), reason='libopus not available')
def test_encoder_buffers_split_chunks_and_emits_one_packet_per_frame():
    import numpy as np
    enc = mic_codec.OpusEncoder(2)
    tone = (np.sin(np.arange(960) * 0.1) * 6000).astype('<i2')
    stereo = np.stack([tone, tone], axis=1).tobytes()
    assert enc.encode(stereo[:1000]) == []
    packets = enc.encode(stereo[1000:])
    assert len(packets) == 1
    two_frames = enc.encode(stereo + stereo)
    assert len(two_frames) == 2


@pytest.mark.skipif(not mic_codec.opus_available(), reason='libopus not available')
def test_decoder_drops_corrupt_packet_and_recovers():
    import numpy as np
    enc = mic_codec.OpusEncoder(1)
    dec = mic_codec.OpusDecoder(1)
    tone = (np.sin(np.arange(960) * 0.1) * 6000).astype('<i2')
    good = enc.encode(tone.tobytes())[0]
    dec.decode(good)
    assert dec.decode(b'\xff' * 20) == b''
    assert len(dec.decode(good)) == 1920


def test_opus_available_is_false_on_linux(monkeypatch):
    import mouseshare.mic_codec as module
    monkeypatch.setattr(module.sys, 'platform', 'linux')
    module.reset_cache()
    try:
        assert module.opus_available() is False
    finally:
        module.reset_cache()
