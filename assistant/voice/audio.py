"""PCM16 audio capture abstractions and 1-second pre-roll ring buffer."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
import threading
from typing import Callable

SAMPLE_RATE = 16000
CHANNELS = 1
BYTES_PER_SAMPLE = 2
CHUNK_SAMPLES = 1280  # 80 ms @ 16 kHz (matches openWakeWord native frame size)
CHUNK_BYTES = CHUNK_SAMPLES * CHANNELS * BYTES_PER_SAMPLE  # 2560 bytes
PREROLL_SECONDS = 1.0
MAX_UTTERANCE_SECONDS = 15.0
SILENCE_STOP_MS = 800


class RingAudioBuffer:
    """Thread-safe fixed-duration PCM16 ring buffer holding pre-roll audio."""

    def __init__(
        self,
        *,
        max_seconds: float = PREROLL_SECONDS,
        sample_rate: int = SAMPLE_RATE,
    ) -> None:
        self.max_bytes = max(CHUNK_BYTES, int(max_seconds * sample_rate * BYTES_PER_SAMPLE))
        self._chunks: deque[bytes] = deque()
        self._size_bytes = 0
        self._lock = threading.Lock()

    def append(self, pcm16: bytes) -> None:
        if not pcm16:
            return
        with self._lock:
            self._chunks.append(pcm16)
            self._size_bytes += len(pcm16)
            while self._size_bytes > self.max_bytes and self._chunks:
                excess = self._size_bytes - self.max_bytes
                head = self._chunks[0]
                if len(head) <= excess:
                    self._chunks.popleft()
                    self._size_bytes -= len(head)
                else:
                    trim = excess if excess % BYTES_PER_SAMPLE == 0 else excess + 1
                    trim = min(len(head), trim)
                    self._chunks[0] = head[trim:]
                    self._size_bytes -= trim

    def snapshot(self) -> bytes:
        with self._lock:
            return b"".join(self._chunks)

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._size_bytes = 0

    def __len__(self) -> int:
        with self._lock:
            return self._size_bytes


class AudioSource(ABC):
    """Abstract microphone chunk producer delivering 16 kHz mono PCM16 frames."""

    @abstractmethod
    def start(self, on_chunk: Callable[[bytes], None]) -> None:
        """Starts delivering local audio chunks."""

    @abstractmethod
    def stop(self) -> None:
        """Stops microphone capture cleanly."""


def compute_pcm16_level(pcm16: bytes) -> float:
    """Returns normalized 0.0..1.0 RMS microphone level for PCM16 audio."""
    if not pcm16 or len(pcm16) < 2:
        return 0.0
    import numpy as np

    samples = np.frombuffer(pcm16[: (len(pcm16) // 2) * 2], dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(samples * samples)))
    # Map conversational RMS (~300..9000) smoothly into 0.0..1.0
    return max(0.0, min(1.0, rms / 9000.0))


def list_input_devices() -> list[dict]:
    """Lists available microphone input devices via sounddevice (returns [] if unavailable)."""
    try:
        import sounddevice as sd  # type: ignore

        default_in = None
        try:
            d = sd.default.device
            if isinstance(d, (list, tuple)) and len(d) >= 1:
                default_in = int(d[0])
        except Exception:
            default_in = None
        devices = sd.query_devices()
        out: list[dict] = []
        for idx, info in enumerate(devices):
            if int(info.get("max_input_channels", 0) or 0) <= 0:
                continue
            out.append({
                "index": idx,
                "name": str(info.get("name") or f"Mic {idx}"),
                "samplerate": int(round(float(info.get("default_samplerate") or SAMPLE_RATE))),
                "default": idx == default_in,
            })
        return out
    except Exception:
        return []


def _resolve_sd_input_index(sd_mod, input_device: str | int | None) -> int | None:
    if input_device is None or input_device == "":
        return None
    if isinstance(input_device, int):
        return input_device
    raw = str(input_device).strip()
    if raw.isdigit():
        return int(raw)
    low = raw.lower()
    try:
        for idx, info in enumerate(sd_mod.query_devices()):
            if int(info.get("max_input_channels", 0) or 0) > 0 and low in str(info.get("name") or "").lower():
                return idx
    except Exception:
        pass
    return None


class SoundDeviceSource(AudioSource):
    """Optional real microphone capture backed by `sounddevice` (in requirements-assistant.txt)."""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        chunk_samples: int = CHUNK_SAMPLES,
        input_device: str | int | None = None,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.chunk_samples = int(chunk_samples)
        self.input_device = input_device
        self._stream = None

    def start(self, on_chunk: Callable[[bytes], None]) -> None:
        try:
            import sounddevice as sd  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Microphone capture requires `sounddevice`. Run `pip install -r requirements-assistant.txt`."
            ) from exc

        import numpy as np

        dev_idx = _resolve_sd_input_index(sd, self.input_device)
        try:
            dev = sd.query_devices(device=dev_idx, kind="input") if dev_idx is not None else sd.query_devices(kind="input")
            native_rate = int(round(float((dev or {}).get("default_samplerate") or self.sample_rate)))
        except Exception:
            native_rate = self.sample_rate

        def _make_cb(in_rate: int):
            if in_rate == self.sample_rate:
                def _cb(indata, _frames, _time_info, _status) -> None:
                    on_chunk(bytes(indata))
                return _cb

            def _cb_resample(indata, _frames, _time_info, _status) -> None:
                arr = np.frombuffer(bytes(indata), dtype=np.int16).astype(np.float32)
                if arr.size < 4:
                    return
                out_len = max(1, int(round(arr.size * self.sample_rate / float(in_rate))))
                xp = np.linspace(0.0, 1.0, arr.size)
                x = np.linspace(0.0, 1.0, out_len)
                res = np.clip(np.interp(x, xp, arr), -32768.0, 32767.0).astype(np.int16)
                on_chunk(res.tobytes())

            return _cb_resample

        try:
            stream_kw = {
                "samplerate": self.sample_rate,
                "channels": CHANNELS,
                "dtype": "int16",
                "blocksize": self.chunk_samples,
                "callback": _make_cb(self.sample_rate),
            }
            if dev_idx is not None:
                stream_kw["device"] = dev_idx
            self._stream = sd.RawInputStream(**stream_kw)
            self._stream.start()
        except Exception:
            native_block = max(256, int(round(self.chunk_samples * (native_rate / float(self.sample_rate)))))
            fallback_kw = {
                "samplerate": native_rate,
                "channels": CHANNELS,
                "dtype": "int16",
                "blocksize": native_block,
                "callback": _make_cb(native_rate),
            }
            if dev_idx is not None:
                fallback_kw["device"] = dev_idx
            self._stream = sd.RawInputStream(**fallback_kw)
            self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


class FakeAudioSource(AudioSource):
    """Deterministic in-memory audio chunk source for tests (never touches real mic hardware)."""

    def __init__(self) -> None:
        self._on_chunk: Callable[[bytes], None] | None = None
        self.running = False

    def start(self, on_chunk: Callable[[bytes], None]) -> None:
        self._on_chunk = on_chunk
        self.running = True

    def stop(self) -> None:
        self.running = False
        self._on_chunk = None

    def emit_chunk(self, pcm16: bytes) -> None:
        if self.running and self._on_chunk is not None:
            self._on_chunk(pcm16)

    def emit_chunks(self, chunks: list[bytes] | tuple[bytes, ...]) -> None:
        for ch in chunks:
            self.emit_chunk(ch)


def make_pcm16_silence(duration_ms: int, *, sample_rate: int = SAMPLE_RATE) -> bytes:
    samples = int(sample_rate * duration_ms / 1000)
    return b"\x00\x00" * max(0, samples)


def make_pcm16_speech_like(duration_ms: int, *, amplitude: int = 4000, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Synthesizes deterministic non-zero speech-band square/triangle PCM16 for offline VAD tests."""
    import array
    import math

    n = int(sample_rate * duration_ms / 1000)
    buf = array.array("h")
    amp = max(1, min(32767, int(amplitude)))
    for i in range(n):
        val = int(amp * math.sin(2.0 * math.pi * 280.0 * (i / sample_rate)))
        buf.append(val)
    return buf.tobytes()
