"""Opus compression for the shared microphone stream.

The speaker stream stays raw 16-bit PCM, but a microphone is captured for as
long as a call is active, so the microphone stream is compressed with libopus
(PyAV) at 48 kHz in 20 ms frames. Each packet is framed on the wire with a
2-byte big-endian length prefix; packets never exceed 960 bytes (one MTU).

When PyAV / libopus is unavailable the microphone stream transparently falls
back to the original version 1 PCM framing, so audio keeps working instead of
failing outright.
"""
import struct
import sys

SAMPLE_RATE = 48000
FRAME_SAMPLES = 960  # 20 ms at 48 kHz: exactly one capture chunk
OPUS_VERSION = 2
MAX_PACKET_BYTES = 960
CODEC_NAME = 'opus'
BITRATE_STEREO = 64_000
BITRATE_MONO = 32_000

_available = None


def _layout(channels):
    return 'stereo' if channels == 2 else 'mono'


def opus_available():
    """True when PyAV with libopus can encode and decode on this platform."""
    global _available
    if _available is not None:
        return _available
    if sys.platform not in ('darwin', 'win32'):
        _available = False
        return False
    try:
        import av
        av.CodecContext.create('libopus', 'w')
        av.CodecContext.create('libopus', 'r')
        _available = True
    except Exception:
        _available = False
    return _available


def reset_cache():
    """Forget the cached probe (tests only)."""
    global _available
    _available = None


def opus_header(channels):
    """Wire header for an Opus microphone stream (version 2)."""
    return dict(type='microphone', version=OPUS_VERSION, codec=CODEC_NAME,
                rate=SAMPLE_RATE, channels=channels, frame=FRAME_SAMPLES,
                chunk=MAX_PACKET_BYTES)


def pcm_header(channels, chunk_bytes):
    """Wire header for the uncompressed fallback stream (version 1)."""
    return dict(type='microphone', version=1, rate=SAMPLE_RATE, channels=channels,
                bits=16, chunk=chunk_bytes)


def valid_mic_header(header):
    """Validate either a version 1 PCM or a version 2 opus microphone header."""
    if header.get('version') == 1:
        from .audio import valid_pcm_header
        return valid_pcm_header(header)
    chunk = header.get('chunk')
    return (header.get('version') == OPUS_VERSION
            and header.get('codec') == CODEC_NAME
            and header.get('rate') == SAMPLE_RATE
            and header.get('channels') in (1, 2)
            and header.get('frame') == FRAME_SAMPLES
            and type(chunk) is int and 64 <= chunk <= MAX_PACKET_BYTES)


def pack_frame(payload):
    """Length-prefix one Opus packet (2-byte big-endian length)."""
    return struct.pack('>H', len(payload)) + payload


class OpusEncoder:
    """PCM16 chunks -> one Opus packet per 20 ms frame."""

    def __init__(self, channels):
        if channels not in (1, 2):
            raise ValueError('channels must be 1 or 2')
        import av
        import numpy as np
        self._av, self._np = av, np
        self.channels = channels
        self._buffer = bytearray()
        self._frame_bytes = FRAME_SAMPLES * channels * 2
        context = av.CodecContext.create('libopus', 'w')
        context.sample_rate = SAMPLE_RATE
        context.layout = _layout(channels)
        context.format = 's16'
        context.bit_rate = BITRATE_STEREO if channels == 2 else BITRATE_MONO
        context.options = {'application': 'voip'}
        context.open()
        self._context = context

    def encode(self, pcm):
        """Return zero or more Opus packets for the supplied PCM bytes."""
        if not pcm:
            return []
        self._buffer.extend(pcm)
        packets = []
        while len(self._buffer) >= self._frame_bytes:
            chunk = bytes(self._buffer[:self._frame_bytes])
            del self._buffer[:self._frame_bytes]
            samples = self._np.frombuffer(chunk, dtype='<i2').reshape(1, -1).copy()
            frame = self._av.AudioFrame.from_ndarray(
                samples, format='s16', layout=_layout(self.channels))
            frame.sample_rate = SAMPLE_RATE
            for packet in self._context.encode(frame):
                payload = bytes(packet)
                if payload:
                    packets.append(payload[:MAX_PACKET_BYTES])
        return packets


class OpusDecoder:
    """Opus packets -> interleaved PCM16 bytes (20 ms per packet)."""

    def __init__(self, channels):
        if channels not in (1, 2):
            raise ValueError('channels must be 1 or 2')
        import av
        self._av = av
        self.channels = channels
        self._context = None
        self._open()

    def _open(self):
        context = self._av.CodecContext.create('libopus', 'r')
        context.sample_rate = SAMPLE_RATE
        context.layout = _layout(self.channels)
        context.format = 's16'
        context.open()
        self._context = context

    def decode(self, payload):
        """Decode one packet; corrupt packets are dropped without raising."""
        if not payload or self._context is None:
            return b''
        try:
            frames = self._context.decode(self._av.Packet(bytes(payload)))
        except Exception:
            # libopus reports InvalidData for damaged packets; rebuild the
            # decoder so subsequent packets are unaffected.
            try:
                self._open()
            except Exception:
                self._context = None
            return b''
        if not frames:
            return b''
        try:
            return b''.join(frame.to_ndarray().astype('<i2', copy=False).tobytes()
                            for frame in frames)
        except Exception:
            return b''
