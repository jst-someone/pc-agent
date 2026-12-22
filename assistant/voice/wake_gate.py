"""Wake-word pre-recognition stage: utterance segmenter, segment features and acoustic gate.

Pure numpy (no Windows, no SAPI) so it can be unit-tested and evaluated offline on WAV clips.

The Windows speech recognizer only ever sees a *candidate* segment that this module has already
accepted.  Cheap, deterministic rules here remove most of the traffic that used to be force-fitted
onto the wake grammar (long sentences, keyboard clicks, steady noise, many repeated prefix
attempts per utterance).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Iterable

import numpy as np

SAMPLE_RATE = 16000
FRAME_SAMPLES = 320  # 20 ms feature frames
FRAME_S = FRAME_SAMPLES / float(SAMPLE_RATE)


# --------------------------------------------------------------------------------------
# Segment features + gate
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class SegmentFeatures:
    duration_s: float = 0.0  # first..last active frame
    voiced_ratio: float = 0.0  # active frames / span frames
    peak_rms: float = 0.0
    crest: float = 0.0  # peak |x| / rms over the active span (clicks => very high)
    zcr: float = 0.0  # mean zero-crossing rate over active frames (hiss/noise => high)
    bursts: int = 0  # energy lobes separated by >= 60 ms dips
    longest_gap_s: float = 0.0  # longest internal dip

    def as_dict(self) -> dict[str, float]:
        return {
            "duration_s": round(self.duration_s, 3),
            "voiced_ratio": round(self.voiced_ratio, 3),
            "peak_rms": round(self.peak_rms, 1),
            "crest": round(self.crest, 2),
            "zcr": round(self.zcr, 3),
            "bursts": int(self.bursts),
            "longest_gap_s": round(self.longest_gap_s, 3),
        }


def segment_features(pcm16: bytes) -> SegmentFeatures:
    """Cheap acoustic description of a candidate segment (20 ms frames, relative threshold)."""
    if not pcm16 or len(pcm16) < FRAME_SAMPLES * 2 * 4:
        return SegmentFeatures()
    x = np.frombuffer(pcm16[: len(pcm16) - (len(pcm16) % 2)], dtype=np.int16).astype(np.float32)
    n = x.size // FRAME_SAMPLES
    if n < 4:
        return SegmentFeatures()
    frames = x[: n * FRAME_SAMPLES].reshape(n, FRAME_SAMPLES)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    peak = float(rms.max())
    if peak < 1.0:
        return SegmentFeatures(peak_rms=peak)
    active = rms >= max(60.0, 0.20 * peak)
    idx = np.flatnonzero(active)
    if idx.size == 0:
        return SegmentFeatures(peak_rms=peak)
    first, last = int(idx[0]), int(idx[-1])
    span = last - first + 1
    act = active[first : last + 1]

    # Energy lobes: runs of active frames separated by >= 3 inactive frames (60 ms)
    bursts = 0
    longest_gap = 0
    gap = 0
    in_run = False
    for a in act:
        if a:
            if not in_run:
                bursts += 1
                in_run = True
            gap = 0
        else:
            gap += 1
            longest_gap = max(longest_gap, gap)
            if gap >= 3:
                in_run = False

    seg = frames[first : last + 1]
    sign = np.signbit(seg)
    zc = (sign[:, 1:] != sign[:, :-1]).mean(axis=1)
    zcr = float(zc[act].mean()) if act.any() else 0.0
    span_rms = float(np.sqrt(np.mean(seg * seg))) + 1e-6
    crest = float(np.max(np.abs(seg)) / span_rms)
    return SegmentFeatures(
        duration_s=span * FRAME_S,
        voiced_ratio=float(act.mean()),
        peak_rms=peak,
        crest=crest,
        zcr=zcr,
        bursts=bursts,
        longest_gap_s=longest_gap * FRAME_S,
    )


@dataclass(frozen=True)
class GateConfig:
    """Acoustic acceptance rules for a *pure wake phrase* candidate."""

    enabled: bool = True
    min_duration_s: float = 0.35
    max_duration_s: float = 1.55
    min_voiced_ratio: float = 0.55
    max_crest: float = 9.0
    max_zcr: float = 0.32
    min_peak_rms: float = 220.0
    max_bursts: int = 4

    @staticmethod
    def disabled() -> "GateConfig":
        return GateConfig(enabled=False)


def evaluate_gate(feat: SegmentFeatures, cfg: GateConfig, kind: str = "final") -> tuple[bool, str]:
    """Returns (accepted, reason). Reason is "ok" when accepted.

    `overflow` candidates are the first ~1.4 s of a long utterance, so the maximum-duration, voicing
    and burst rules do not apply to them; level and minimum duration still do.
    """
    if not cfg.enabled:
        return True, "ok"
    if feat.duration_s < cfg.min_duration_s:
        return False, "too_short"
    if kind != "overflow" and feat.duration_s > cfg.max_duration_s:
        return False, "too_long"
    if feat.peak_rms < cfg.min_peak_rms:
        return False, "too_quiet"
    if kind == "overflow":
        return True, "ok"
    if feat.voiced_ratio < cfg.min_voiced_ratio:
        return False, "sparse"
    if feat.crest > cfg.max_crest:
        return False, "click"
    if feat.zcr > cfg.max_zcr:
        return False, "noisy"
    if feat.bursts > cfg.max_bursts:
        return False, "too_many_bursts"
    return True, "ok"


# --------------------------------------------------------------------------------------
# Segmenter
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class SegmenterConfig:
    prefix_marks: tuple[int, ...] = (5, 9, 13, 17)  # () disables sliding-prefix candidates
    prefix_max_bytes: int = 36000
    final_max_bytes: int = 44000
    min_final_speech_chunks: int = 3
    end_quiet_chunks: int = 2  # consecutive quiet 80 ms chunks that end a segment
    runaway_bytes: int = 56000  # > 1.75 s of continuous speech: not a wake phrase
    overflow_attempt: bool = False  # emit ONE 'overflow' candidate (first 1.4 s) when a long utterance runs away
    adapt_noise_on_runaway: bool = False  # steady noise above the floor must raise the floor, not loop forever


@dataclass(frozen=True)
class Candidate:
    kind: str  # "prefix" | "final"
    pcm: bytes
    speech_chunks: int
    overflow: bool = False


@dataclass
class SegmenterStats:
    finals: int = 0
    prefixes: int = 0
    runaway_resets: int = 0
    too_short_dropped: int = 0
    overflow_attempts: int = 0
    noise_adaptations: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "finals": self.finals,
            "prefixes": self.prefixes,
            "runaway_resets": self.runaway_resets,
            "too_short_dropped": self.too_short_dropped,
            "overflow_attempts": self.overflow_attempts,
            "noise_adaptations": self.noise_adaptations,
        }


class UtteranceSegmenter:
    """Adaptive noise-floor speech-onset segmenter (behaviour-compatible with the original engine).

    `feed()` takes 80 ms PCM16 chunks and returns zero or more `Candidate`s.  `request_reset()` is
    thread-safe-by-design (a flag applied on the next `feed`) so a recogniser thread can ask the
    audio thread to drop the current segment without touching its state.
    """

    def __init__(self, cfg: SegmenterConfig | None = None) -> None:
        self.cfg = cfg or SegmenterConfig()
        self.stats = SegmenterStats()
        self._ring: deque[bytes] = deque(maxlen=22)
        self._noise_floor = 120.0
        self._in_speech = False
        self._buf = bytearray()
        self._speech_chunks = 0
        self._quiet_chunks = 0
        self._reset_requested = False
        self._seg_rms: list[float] = []

    @property
    def noise_floor(self) -> float:
        return self._noise_floor

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def request_reset(self) -> None:
        self._reset_requested = True

    def reset(self) -> None:
        self._ring.clear()
        self._clear_segment()
        self._reset_requested = False

    def _clear_segment(self) -> None:
        self._in_speech = False
        self._buf.clear()
        self._speech_chunks = 0
        self._quiet_chunks = 0
        self._seg_rms.clear()

    def feed(self, pcm16: bytes) -> list[Candidate]:
        out: list[Candidate] = []
        if not pcm16:
            return out
        if self._reset_requested:
            self._clear_segment()
            self._reset_requested = False

        samples = np.frombuffer(pcm16[: len(pcm16) - (len(pcm16) % 2)], dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
        pre_roll = b"".join(list(self._ring)[-3:])  # up to 240 ms before onset
        self._ring.append(pcm16)

        trig_thresh = max(125.0, self._noise_floor * 2.15)
        if not self._in_speech:
            if rms < max(340.0, self._noise_floor * 1.65):
                self._noise_floor = max(55.0, min(600.0, self._noise_floor * 0.94 + rms * 0.06))
            if rms >= trig_thresh:
                self._in_speech = True
                self._buf = bytearray(pre_roll + pcm16)
                self._speech_chunks = 1
                self._quiet_chunks = 0
                self._seg_rms = [rms]
            return out

        self._buf.extend(pcm16)
        self._seg_rms.append(rms)
        if rms >= max(130.0, self._noise_floor * 1.7):
            self._speech_chunks += 1
            self._quiet_chunks = 0
            if self._speech_chunks in self.cfg.prefix_marks:
                self.stats.prefixes += 1
                out.append(Candidate("prefix", bytes(self._buf[: self.cfg.prefix_max_bytes]), self._speech_chunks))
        else:
            self._quiet_chunks += 1
            if self._quiet_chunks >= self.cfg.end_quiet_chunks:
                if self._speech_chunks >= self.cfg.min_final_speech_chunks:
                    self.stats.finals += 1
                    out.append(Candidate("final", bytes(self._buf[: self.cfg.final_max_bytes]), self._speech_chunks))
                else:
                    self.stats.too_short_dropped += 1
                self._clear_segment()
        if self._in_speech and len(self._buf) > self.cfg.runaway_bytes:
            # > 1.75 s of continuous speech: a sentence, not a wake phrase.
            self.stats.runaway_resets += 1
            if self.cfg.adapt_noise_on_runaway and len(self._seg_rms) >= 8:
                # Steady noise has almost no level variation; speech does. Only a runaway segment whose
                # level barely varies (p90 <= 1.8 x p10) is treated as background and raises the floor,
                # which stops an endless runaway loop in a noisy room without desensitising the engine
                # after ordinary long speech.
                arr = np.asarray(self._seg_rms, dtype=np.float32)
                p10, p25, p90 = (float(v) for v in np.percentile(arr, [10, 25, 90]))
                if p90 <= 1.8 * max(p10, 1.0):
                    self._noise_floor = max(self._noise_floor, min(600.0, p25 * 0.85))
                    self.stats.noise_adaptations += 1
            if self.cfg.overflow_attempt:
                self.stats.overflow_attempts += 1
                out.append(Candidate("overflow", bytes(self._buf[: self.cfg.final_max_bytes]), self._speech_chunks, overflow=True))
            self._clear_segment()
        return out


def iter_chunks(pcm16: bytes, chunk_bytes: int = 2560) -> Iterable[bytes]:
    """Yield fixed-size 80 ms chunks (zero-padded tail)."""
    for off in range(0, len(pcm16), chunk_bytes):
        ch = pcm16[off : off + chunk_bytes]
        if len(ch) < chunk_bytes:
            ch = ch + b"\x00" * (chunk_bytes - len(ch))
        yield ch
