"""Play received 16-bit PCM through the default speaker (soundcard).

A tiny bounded queue absorbs network jitter: when it fills up, the oldest
chunk is dropped so latency stays low instead of drifting behind.
"""
import threading
from collections import deque

from .audio_capture import prepare_audio_thread
from .i18n import tr

MAX_BUFFERED_CHUNKS = 10  # about 200 ms of 20 ms chunks
MAX_PLAYER_BLOCKSIZE = 512  # CoreAudio rejects larger blocks on macOS


def player_blocksize(rate):
    """20 ms blocks, clamped to the CoreAudio limit (14..512 frames)."""
    return max(1, min(int(rate) // 50, MAX_PLAYER_BLOCKSIZE))


class SpeakerPlayback:
    def __init__(self, rate, channels, on_error=None):
        self.rate, self.channels = int(rate), int(channels)
        self.on_error = on_error
        self.lock = threading.Lock()
        self.chunks = deque()
        self.stopped = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._run, daemon=True, name='audio-playback')

    def start(self):
        self.thread.start()

    def alive(self):
        return self.thread.is_alive()

    def feed(self, pcm):
        with self.lock:
            if len(self.chunks) >= MAX_BUFFERED_CHUNKS:
                self.chunks.popleft()
            self.chunks.append(pcm)

    def stop(self):
        self.stopped.set()
        with self.lock:
            self.chunks.clear()
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(timeout=1.5)

    def _open_speaker(self, sc):
        return sc.default_speaker()

    def _run(self):
        try:
            prepare_audio_thread()
            import numpy as np
            import soundcard as sc
            speaker = self._open_speaker(sc)
            if speaker is None:
                callback = self.on_error
                self.error = tr('没有找到默认扬声器，无法播放共享声音')
                if callback is not None:
                    callback(self.error)
                return
            frames = player_blocksize(self.rate)
            with speaker.player(samplerate=self.rate, channels=self.channels, blocksize=frames) as player:
                while not self.stopped.is_set():
                    with self.lock:
                        data = self.chunks.popleft() if self.chunks else None
                    if data is None:
                        self.stopped.wait(0.005)
                        continue
                    samples = np.frombuffer(data, dtype='<i2').astype('<f4') / 32768.0
                    if self.channels > 1:
                        usable = len(samples) // self.channels * self.channels
                        if not usable:
                            continue
                        samples = samples[:usable].reshape(-1, self.channels)
                    player.play(samples)
        except Exception as exc:
            if not self.stopped.is_set():
                self.error = str(exc) or tr('音频播放组件出错')
                callback = self.on_error
                if callback is not None:
                    try:
                        callback(self.error)
                    except Exception:
                        pass
