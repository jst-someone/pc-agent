"""Voice Activity Detection (webrtcvad when installed, else numpy adaptive RMS fallback)."""
from __future__ import annotations

import numpy as np

from assistant.voice.audio import BYTES_PER_SAMPLE, CHUNK_SAMPLES, SAMPLE_RATE, SILENCE_STOP_MS


class VadDetector:
    """Classifies 16 kHz mono PCM16 audio chunks as speech vs silence."""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        aggressiveness: int = 2,
        rms_threshold: float = 380.0,
        use_webrtcvad: bool = True,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.rms_threshold = float(rms_threshold)
        self._vad = None
        if use_webrtcvad:
            try:
                import webrtcvad  # type: ignore

                self._vad = webrtcvad.Vad(max(0, min(3, int(aggressiveness))))
            except ImportError:
                self._vad = None

    def is_speech(self, pcm16: bytes) -> bool:
        if not pcm16 or len(pcm16) < 64:
            return False
        if self._vad is not None:
            # webrtcvad supports 10/20/30 ms frames -> 20 ms = 640 bytes @ 16kHz
            frame_bytes = int(self.sample_rate * 0.02) * BYTES_PER_SAMPLE
            if len(pcm16) >= frame_bytes:
                speech_frames = 0
                total = 0
                for off in range(0, len(pcm16) - frame_bytes + 1, frame_bytes):
                    total += 1
                    try:
                        if self._vad.is_speech(pcm16[off : off + frame_bytes], self.sample_rate):
                            speech_frames += 1
                    except Exception:
                        break
                if total > 0:
                    return speech_frames > 0

        samples = np.frombuffer(pcm16[: (len(pcm16) // 2) * 2], dtype=np.int16).astype(np.float32)
        if samples.size == 0:
            return False
        rms = float(np.sqrt(np.mean(samples * samples)))
        return rms >= self.rms_threshold


class UtteranceAccumulator:
    """Buffers 1s pre-roll + post-trigger speech until 800ms silence or 15s max."""

    def __init__(
        self,
        *,
        vad: VadDetector | None = None,
        preroll_pcm: bytes = b"",
        max_silence_ms: int = SILENCE_STOP_MS,
        initial_wait_ms: int = 2000,
        max_duration_ms: int = 15000,
        sample_rate: int = SAMPLE_RATE,
    ) -> None:
        self.vad = vad or VadDetector(sample_rate=sample_rate)
        self.max_silence_ms = int(max_silence_ms)
        self.initial_wait_ms = int(initial_wait_ms)
        self.max_duration_ms = int(max_duration_ms)
        self.sample_rate = int(sample_rate)

        self._preroll = bytes(preroll_pcm)
        self._post: list[bytes] = []
        self._post_ms: float = 0.0
        self._silence_ms: float = 0.0
        self._saw_post_speech = False
        self.finished = False

    def feed(self, pcm16: bytes) -> bool:
        """Appends one captured chunk; returns True once end-of-utterance is reached."""
        if self.finished or not pcm16:
            return self.finished

        self._post.append(pcm16)
        chunk_ms = (len(pcm16) / (BYTES_PER_SAMPLE * self.sample_rate)) * 1000.0
        self._post_ms += chunk_ms

        if self.vad.is_speech(pcm16):
            self._saw_post_speech = True
            self._silence_ms = 0.0
        else:
            self._silence_ms += chunk_ms

        if self._post_ms >= self.max_duration_ms:
            self.finished = True
        elif self._saw_post_speech and self._silence_ms >= self.max_silence_ms:
            self.finished = True
        elif not self._saw_post_speech and self._silence_ms >= self.initial_wait_ms:
            self.finished = True
        return self.finished

    def audio_bytes(self) -> bytes:
        return self._preroll + b"".join(self._post)
