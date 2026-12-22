"""Engine-independent wake-word WAV evaluation harness (Stage A #2).

Feeds positive and negative WAV clips (plus inter-clip silence padding on a deterministic clock)
through any WakeEngine without microphone or network access, producing overall and per-condition
detection rates and false accepts per hour.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
import inspect
import json
import math
from pathlib import Path
import random
import struct
import sys
import tempfile
from typing import Any, Callable
import wave

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.config import DEFAULT_WAKE_PHRASE
from assistant.voice.audio import CHUNK_BYTES, CHUNK_SAMPLES, SAMPLE_RATE
from assistant.voice.wake import (
    FakeWakeEngine,
    OpenWakeWordEngine,
    RecognitionOutcome,
    WakeEngine,
    WindowsSpeechWakeEngine,
)
from assistant.voice.wake_tuning import WakeTuning

TARGET_DETECTION_RATE = 0.90
TARGET_FALSE_ACCEPTS_PER_HOUR = 1.0
MIN_POSITIVES_PER_CONDITION_FOR_TARGET = 5
DEFAULT_SPLIT_SEED = 1337
DEFAULT_DEV_FRACTION = 0.7


@dataclass(frozen=True)
class WakeEvalClip:
    path: Path
    label: str  # "positive" | "negative"
    condition: str = "unspecified"
    mic: str = "unknown"
    source: str = "real"  # "real" | "synthetic_dev"


@dataclass
class ClipResult:
    clip: WakeEvalClip
    duration_s: float
    triggers: int
    first_trigger_s: float | None = None
    candidates: int = 0  # candidates the engine submitted to its recogniser for this clip
    trigger_times: list[float] = field(default_factory=list)


@dataclass
class WakeEvalReport:
    engine_name: str
    wake_phrase: str
    sensitivity: float
    positives_total: int
    positives_detected: int
    positives_missed: int
    detection_rate: float
    negatives_total: int
    negative_seconds: float
    false_accepts: int
    false_accepts_per_hour: float
    all_real_evidence: bool
    per_condition: dict[str, dict[str, Any]] = field(default_factory=dict)
    clip_results: list[ClipResult] = field(default_factory=list)
    # --- added for the reproducible harness ---
    false_accept_clips: int = 0  # negative clips with >= 1 trigger (utterance-level false accepts)
    false_accept_clips_per_hour: float = 0.0
    engine_config: dict[str, Any] = field(default_factory=dict)
    engine_stats: dict[str, Any] = field(default_factory=dict)
    dataset_formats: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    unattributed_triggers: int = 0
    split: str = "all"
    raw_false_accepts: int = 0
    clips_with_fa: int = 0
    format_warning: str = ""

    @property
    def conditions_below_target(self) -> list[str]:
        out: list[str] = []
        for cond, st in sorted(self.per_condition.items()):
            tot = int(st.get("positives_total", 0))
            if tot >= MIN_POSITIVES_PER_CONDITION_FOR_TARGET:
                if (st["positives_detected"] / tot) < TARGET_DETECTION_RATE:
                    out.append(cond)
        return out

    @property
    def meets_targets(self) -> bool:
        return (
            self.positives_total > 0
            and self.negative_seconds > 0
            and self.detection_rate >= TARGET_DETECTION_RATE
            and not self.conditions_below_target
            and self.false_accept_clips_per_hour < TARGET_FALSE_ACCEPTS_PER_HOUR
            and not self.unattributed_triggers
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine_name,
            "wake_phrase": self.wake_phrase,
            "sensitivity": self.sensitivity,
            "positives_total": self.positives_total,
            "positives_detected": self.positives_detected,
            "positives_missed": self.positives_missed,
            "detection_rate": round(self.detection_rate, 4),
            "negatives_total": self.negatives_total,
            "negative_seconds": round(self.negative_seconds, 2),
            "false_accepts": self.false_accepts,
            "raw_false_accepts": self.raw_false_accepts,
            "clips_with_fa": self.clips_with_fa,
            "format_warning": self.format_warning,
            "false_accepts_per_hour": round(self.false_accepts_per_hour, 3),
            "meets_targets": self.meets_targets,
            "all_real_evidence": self.all_real_evidence,
            "per_condition": self.per_condition,
            "false_accept_clips": self.false_accept_clips,
            "false_accept_clips_per_hour": round(self.false_accept_clips_per_hour, 3),
            "conditions_below_target": self.conditions_below_target,
            "engine_config": self.engine_config,
            "engine_stats": self.engine_stats,
            "dataset_formats": self.dataset_formats,
            "warnings": list(self.warnings),
            "unattributed_triggers": self.unattributed_triggers,
            "split": self.split,
        }

    def format_markdown(self) -> str:
        ev_tag = "REAL RECORDINGS" if self.all_real_evidence else "SYNTHETIC / MIXED DEV DATA (NOT FINAL ACCEPTANCE EVIDENCE)"
        neg_hrs = self.negative_seconds / 3600.0
        lines = [
            f"### Wake Eval — `{self.engine_name}` (phrase: `{self.wake_phrase}`, sensitivity={self.sensitivity:.2f}, split=`{self.split}`)",
            f"- **Evidence classification:** {ev_tag}",
            f"- **Positives:** `{self.positives_detected}/{self.positives_total}` detected (`{self.positives_missed}` missed, **{self.detection_rate * 100:.1f}%**, target ≥ 90.0% overall AND in each condition)",
            f"- **Negatives (utterance level):** `{self.false_accept_clips}/{self.negatives_total}` negative clips triggered -> **{self.false_accept_clips_per_hour:.2f} FA/hour of negative audio** (target < 1.0/h)",
            f"- **Negatives (utterance-level, 2s collapse):** `{self.false_accepts}` collapsed false accepts in `{self.clips_with_fa}` clip(s)",
            f"- **Negatives (raw triggers):** `{self.raw_false_accepts or self.false_accepts}` triggers across `{self.negative_seconds:.1f}s` (`{neg_hrs:.4f}h`) -> {self.false_accepts_per_hour:.2f}/hour",
            f"- **NOTE:** negative audio here is dense speech; FA/hour is *per hour of that audio*, not per hour of ordinary use. Use `wake_soak.py` (real time, nobody saying the phrase) for the headline number.",
            f"- **Overall targets met:** `{'PASS' if self.meets_targets else 'FAIL'}`"
            + (f" (conditions below detection target: {', '.join(self.conditions_below_target)})" if self.conditions_below_target else ""),
            f"- **Unattributed triggers (arrived outside any clip):** `{self.unattributed_triggers}`",
        ]
        if self.format_warning:
            lines.append(f"- **FORMAT WARNING:** {self.format_warning}")
        for w in self.warnings:
            lines.append(f"- **WARNING:** {w}")
        if True:
            lines.append(f"- **Engine config:** `{json.dumps(self.engine_config, sort_keys=True)}`")
        if self.engine_stats:
            lines.append(f"- **Engine stats:** `{json.dumps(self.engine_stats, sort_keys=True)}`")
        if self.dataset_formats:
            fm = ", ".join(f"{k}: {v}" for k, v in sorted(self.dataset_formats.items()))
            lines.append(f"- **Dataset formats (original files):** {fm}")
        lines += [
            "",
            "| Condition | Positives (Det/Tot) | Det % | Neg Seconds | Neg clips triggered | FA clips/hour | Raw triggers |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for cond, st in sorted(self.per_condition.items()):
            pos_det = st["positives_detected"]
            pos_tot = st["positives_total"]
            det_pct = f"{(pos_det / pos_tot * 100):.1f}%" if pos_tot else "-"
            fa_h = f"{st.get('false_accept_clips_per_hour', 0.0):.2f}" if st["negative_seconds"] > 0 else "-"
            lines.append(
                f"| `{cond}` | {pos_det}/{pos_tot} | {det_pct} | {st['negative_seconds']:.1f}s | "
                f"{st.get('false_accept_clips', 0)}/{st.get('negatives_total', 0)} | {fa_h} | {st['false_accepts']} |"
            )
        return "\n".join(lines) + "\n"


def _lowpass_fir(cutoff: float, taps: int = 129) -> np.ndarray:
    """Hamming-windowed sinc low-pass; `cutoff` is a fraction of the input sample rate (0..0.5)."""
    n = np.arange(taps) - (taps - 1) / 2.0
    h = np.sinc(2.0 * cutoff * n) * np.hamming(taps)
    return (h / np.sum(h)).astype(np.float32)


def resample_to_16k(arr: np.ndarray, sr: int) -> np.ndarray:
    """Anti-aliased resample of mono float/int samples to 16 kHz (int16 out).

    Uses scipy.signal.resample_poly when available (dev machines), otherwise a windowed-sinc low-pass
    followed by interpolation.  The previous harness interpolated linearly with NO low-pass filter,
    which aliases 44.1/48 kHz recordings and made them unrepresentative of live 16 kHz capture.
    """
    x = arr.astype(np.float32)
    if sr == SAMPLE_RATE or x.size <= 1:
        return np.clip(np.round(x), -32768, 32767).astype(np.int16)
    try:
        from math import gcd

        from scipy.signal import resample_poly  # type: ignore

        g = gcd(int(sr), SAMPLE_RATE)
        y = resample_poly(x, SAMPLE_RATE // g, int(sr) // g).astype(np.float32)
    except Exception:
        if sr > SAMPLE_RATE:
            x = np.convolve(x, _lowpass_fir(0.45 * SAMPLE_RATE / float(sr)), mode="same")
        target_len = max(1, int(round(x.size * SAMPLE_RATE / float(sr))))
        x_old = np.linspace(0.0, 1.0, x.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
        y = np.interp(x_new, x_old, x).astype(np.float32)
    return np.clip(np.round(y), -32768, 32767).astype(np.int16)


def wav_format(path: Path) -> tuple[int, int, int]:
    """(sample_rate, channels, sample_width_bytes) of a WAV file."""
    with wave.open(str(path), "rb") as wf:
        return wf.getframerate(), wf.getnchannels(), wf.getsampwidth()


def load_wav_pcm16_16k(path: Path) -> tuple[bytes, float]:
    """Reads a WAV file as mono 16 kHz PCM16 bytes (anti-aliased) and returns (pcm16, duration_s)."""
    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if sw != 2:
        raise ValueError(f"Unsupported sample width {sw * 8}-bit in {path} (expected 16-bit PCM)")
    arr = np.frombuffer(raw, dtype=np.int16)
    if ch > 1:
        arr = arr[: arr.size - (arr.size % ch)].reshape(-1, ch).mean(axis=1)
    arr = resample_to_16k(arr, sr)
    pcm = arr.tobytes()
    dur_s = (len(pcm) // 2) / float(SAMPLE_RATE)
    return pcm, dur_s


def split_clips(
    clips: list[WakeEvalClip],
    *,
    seed: int = DEFAULT_SPLIT_SEED,
    dev_fraction: float = DEFAULT_DEV_FRACTION,
) -> tuple[list[WakeEvalClip], list[WakeEvalClip]]:
    """Deterministic stratified (label, condition) split into (dev, held-out test).

    Tune on dev only; report acceptance numbers on test only.
    """
    strata: dict[tuple[str, str], list[WakeEvalClip]] = {}
    for c in sorted(clips, key=lambda c: (c.label, c.condition, str(c.path))):
        strata.setdefault((c.label, c.condition), []).append(c)
    rng = random.Random(int(seed))
    dev: list[WakeEvalClip] = []
    test: list[WakeEvalClip] = []
    for key in sorted(strata):
        items = strata[key][:]
        rng.shuffle(items)
        n_dev = len(items) if len(items) == 1 else max(1, min(len(items) - 1, int(round(len(items) * dev_fraction))))
        dev += items[:n_dev]
        test += items[n_dev:]
    order = {id(c): i for i, c in enumerate(clips)}
    dev.sort(key=lambda c: order[id(c)])
    test.sort(key=lambda c: order[id(c)])
    return dev, test


def dataset_format_summary(clips: list[WakeEvalClip]) -> tuple[dict[str, int], list[str]]:
    """Counts original file formats and warns when positives/negatives come from different capture chains."""
    counts: Counter[str] = Counter()
    by_label: dict[str, set[str]] = {}
    for c in clips:
        try:
            sr, ch, _sw = wav_format(c.path)
        except Exception:
            continue
        key = f"{sr // 1000 if sr % 1000 == 0 else sr}{'k' if sr % 1000 == 0 else 'Hz'} {'mono' if ch == 1 else f'{ch}ch'}"
        counts[f"{c.label} {key}"] += 1
        by_label.setdefault(c.label, set()).add(key)
    warnings: list[str] = []
    all_fmts = set().union(*by_label.values()) if by_label else set()
    if len(all_fmts) > 1 or (all_fmts and all_fmts != {"16k mono"}):
        detail = "; ".join(f"{lab}: {sorted(v)}" for lab, v in sorted(by_label.items()))
        warnings.append(
            "Mixed recording formats in the dataset — Mixed/non-16kHz-mono WAV formats detected (" + detail + "). Positives and negatives captured through "
            "different chains make the comparison unrepresentative of live 16 kHz mono capture; "
            "run tools/normalize_wake_eval.py or re-record with tools/record_wake_eval.py."
        )
    return dict(counts), warnings


def collapse_utterance_triggers(times: list[float], window_s: float = 2.0) -> list[float]:
    """Collapse triggers within `window_s` of the last kept trigger (utterance-level counting)."""
    out: list[float] = []
    for ts in sorted(float(x) for x in times):
        if not out or ts - out[-1] >= float(window_s):
            out.append(ts)
    return out


def discover_wake_clips_with_meta(eval_dir: Path, split: str | None = None) -> tuple[list[WakeEvalClip], dict[str, Any]]:
    """discover_wake_clips + manifest metadata; optionally filter to the manifest dev/test split."""
    eval_dir = Path(eval_dir)
    meta: dict[str, Any] = {}
    mp = eval_dir / "manifest.json"
    if mp.is_file():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    clips = discover_wake_clips(eval_dir)
    if split in ("dev", "test"):
        split_by_path = {
            str(item.get("path")): str(item.get("split"))
            for item in (meta.get("clips") or []) if isinstance(item, dict) and item.get("split")
        }
        if split_by_path:
            def _rel(c: WakeEvalClip) -> str:
                try:
                    return c.path.relative_to(eval_dir).as_posix()
                except ValueError:
                    return c.path.as_posix()
            clips = [c for c in clips if split_by_path.get(_rel(c)) == split]
        else:
            dev, test = split_clips(clips, seed=int(meta.get("split_seed", DEFAULT_SPLIT_SEED)))
            clips = dev if split == "dev" else test
    return clips, meta


def discover_wake_clips(eval_dir: Path) -> list[WakeEvalClip]:
    """Loads clips from manifest.json when present or from positives/ and negatives/ subdirs."""
    manifest_path = eval_dir / "manifest.json"
    if manifest_path.is_file():
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        out: list[WakeEvalClip] = []
        for item in raw.get("clips") or []:
            rel = Path(str(item["path"]))
            p = rel if rel.is_absolute() else (eval_dir / rel)
            if p.is_file():
                out.append(
                    WakeEvalClip(
                        path=p,
                        label=str(item.get("label") or ("positive" if "positive" in str(rel) else "negative")),
                        condition=str(item.get("condition") or "unspecified"),
                        mic=str(item.get("mic") or "unknown"),
                        source=str(item.get("source") or "real"),
                    )
                )
        if out:
            return out

    clips: list[WakeEvalClip] = []
    for label, folder in (("positive", eval_dir / "positives"), ("negative", eval_dir / "negatives")):
        if not folder.is_dir():
            continue
        for fp in sorted(folder.rglob("*.wav")):
            rel_parts = fp.relative_to(folder).parts
            cond = rel_parts[0] if len(rel_parts) > 1 else "unspecified"
            if cond == "unspecified":
                stem = fp.stem.lower()
                for tag in ("quiet", "tv", "music", "fan", "street", "0.5m", "1m", "2m", "3m", "screen_off"):
                    if tag in stem:
                        cond = tag
                        break
            clips.append(WakeEvalClip(path=fp, label=label, condition=cond, mic="unknown", source="real"))
    return clips


def estimate_noise_rms(pcm16: bytes) -> float:
    """Background level of a clip: 10th percentile of 20 ms frame RMS (floor of 4; 20 if the clip has no quiet part)."""
    a = np.frombuffer(pcm16[: len(pcm16) - (len(pcm16) % 2)], dtype=np.int16).astype(np.float32)
    n = a.size // 320
    if n < 3:
        return 4.0
    fr = a[: n * 320].reshape(n, 320)
    rms = np.sqrt(np.mean(fr * fr, axis=1))
    p10, p95 = (float(v) for v in np.percentile(rms, [10, 95]))
    if p10 > 0.5 * max(p95, 1.0):
        return 20.0  # no distinguishable background in this clip (e.g. synthetic): use a quiet room, not the speech level
    return float(max(4.0, p10))


def make_pad_chunk(noise_rms: float, rng: np.random.Generator) -> bytes:
    """One 80 ms chunk of Gaussian noise at `noise_rms` (what a live microphone hears between utterances)."""
    x = rng.normal(0.0, noise_rms, CHUNK_BYTES // 2)
    return np.clip(np.round(x), -32768, 32767).astype(np.int16).tobytes()


def _drain_engine(engine: Any, timeout_s: float = 10.0) -> None:
    """Waits for an async engine to finish every submitted candidate; raises if it cannot."""
    fn = getattr(engine, "drain", None)
    if not callable(fn):
        return
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}  # type: ignore[assignment]
    if "raise_on_timeout" in params:
        fn(timeout_s, raise_on_timeout=True)
    else:
        fn(timeout_s)


def evaluate_wake_clips(
    clips: list[WakeEvalClip],
    engine_factory: Callable[[Callable[[], float]], WakeEngine],
    *,
    engine_name: str,
    wake_phrase: str = DEFAULT_WAKE_PHRASE,
    sensitivity: float = 0.5,
    inter_clip_silence_s: float = 2.5,
    split: str = "all",
    extra_warnings: list[str] | None = None,
    pad_mode: str = "noise",
) -> WakeEvalReport:
    """Runs all WAV clips sequentially on a deterministic clock through the supplied WakeEngine.

    Between clips the engine hears `pad_mode="noise"` (Gaussian noise matched to each clip's own background
    level, seeded and deterministic) or `"silence"` (digital zeros). Digital silence collapses an adaptive
    noise floor to its minimum, which no live microphone ever produces, so noise is the default.

    Async engines are *settled after every chunk that submitted work* (not only at clip end), so the
    simulated clock never runs ahead of the recogniser: cooldowns behave as in real time and every
    trigger is attributed to the clip that caused it.  A drain timeout raises instead of being ignored.
    """
    sim_now = [0.0]
    engine = engine_factory(lambda: sim_now[0])
    triggers_cur: list[float] = []
    in_window = [False]
    callback_seen = [False]
    unattributed = [0]

    def _on_wake(score: float) -> None:
        _ = score
        callback_seen[0] = True
        if in_window[0]:
            triggers_cur.append(sim_now[0])
        else:
            unattributed[0] += 1

    engine.start(_on_wake)
    results: list[ClipResult] = []
    pad_chunks = max(1, int(round(inter_clip_silence_s / 0.08)))
    pad_rng = np.random.default_rng(20261220)
    pending_fn = getattr(engine, "pending", None)
    stats_fn = getattr(engine, "stats", None)

    def _submitted() -> int:
        if callable(stats_fn):
            try:
                return int(stats_fn().get("candidates_submitted", 0))
            except Exception:
                return 0
        return 0

    def _feed(chunk: bytes) -> None:
        ret = engine.process_chunk(chunk)
        # Engines either invoke _on_wake or return a score directly; never count both.
        if ret is not None and not callback_seen[0] and not triggers_cur:
            triggers_cur.append(sim_now[0])
        if callable(pending_fn) and pending_fn() > 0:
            _drain_engine(engine)
        sim_now[0] += 0.08

    engine_config: dict[str, Any] = {}
    engine_stats: dict[str, Any] = {}
    try:
        for clip in clips:
            pcm, dur_s = load_wav_pcm16_16k(clip.path)
            triggers_cur.clear()
            clip_start = sim_now[0]
            cand_before = _submitted()
            in_window[0] = True

            for offset in range(0, len(pcm), CHUNK_BYTES):
                chunk = pcm[offset : offset + CHUNK_BYTES]
                if len(chunk) < CHUNK_BYTES:
                    chunk = chunk + b"\x00" * (CHUNK_BYTES - len(chunk))
                _feed(chunk)

            # Trailing background so speech-end segments submit & cooldown resets cleanly
            noise_rms = estimate_noise_rms(pcm) if pad_mode == "noise" else 0.0
            for _ in range(pad_chunks):
                _feed(make_pad_chunk(noise_rms, pad_rng) if pad_mode == "noise" else b"\x00" * CHUNK_BYTES)

            _drain_engine(engine)
            in_window[0] = False

            first_rel = (triggers_cur[0] - clip_start) if triggers_cur else None
            results.append(
                ClipResult(
                    clip=clip,
                    duration_s=dur_s,
                    triggers=len(triggers_cur),
                    first_trigger_s=first_rel,
                    candidates=_submitted() - cand_before,
                    trigger_times=[ts - clip_start for ts in triggers_cur],
                )
            )
            triggers_cur.clear()
        describe_fn = getattr(engine, "describe", None) or getattr(engine, "config_summary", None)
        if callable(describe_fn):
            try:
                engine_config = dict(describe_fn())
            except Exception:
                engine_config = {}
        if not engine_config:
            engine_config = {"engine": engine_name, "wake_phrase": wake_phrase, "sensitivity": sensitivity}
        if callable(stats_fn):
            try:
                engine_stats = dict(stats_fn())
            except Exception:
                engine_stats = {}
    finally:
        engine.stop()

    pos_res = [r for r in results if r.clip.label == "positive"]
    neg_res = [r for r in results if r.clip.label == "negative"]
    pos_tot = len(pos_res)
    pos_det = sum(1 for r in pos_res if r.triggers > 0)
    pos_miss = pos_tot - pos_det
    det_rate = (pos_det / pos_tot) if pos_tot else 0.0
    neg_secs = sum(r.duration_s for r in neg_res)
    fa_raw = sum(r.triggers for r in neg_res)
    fa_count = sum(len(collapse_utterance_triggers(r.trigger_times, 2.0)) if r.trigger_times else min(r.triggers, 1) for r in neg_res)
    fa_clips = sum(1 for r in neg_res if r.triggers > 0)
    fa_per_hr = (fa_raw / (neg_secs / 3600.0)) if neg_secs > 0 else 0.0
    fa_clips_per_hr = (fa_clips / (neg_secs / 3600.0)) if neg_secs > 0 else 0.0
    all_real = bool(results) and all(r.clip.source == "real" for r in results)

    per_cond: dict[str, dict[str, Any]] = {}
    for r in results:
        st = per_cond.setdefault(
            r.clip.condition,
            {
                "positives_total": 0,
                "positives_detected": 0,
                "negatives_total": 0,
                "negative_seconds": 0.0,
                "false_accepts": 0,
                "false_accept_clips": 0,
            },
        )
        if r.clip.label == "positive":
            st["positives_total"] += 1
            if r.triggers > 0:
                st["positives_detected"] += 1
        else:
            st["negatives_total"] += 1
            st["negative_seconds"] += r.duration_s
            st["false_accepts"] += r.triggers
            if r.triggers > 0:
                st["false_accept_clips"] += 1
    for st in per_cond.values():
        ns = st["negative_seconds"]
        st["false_accepts_per_hour"] = round((st["false_accepts"] / (ns / 3600.0)) if ns > 0 else 0.0, 3)
        st["false_accept_clips_per_hour"] = round((st["false_accept_clips"] / (ns / 3600.0)) if ns > 0 else 0.0, 3)

    fmt_counts, fmt_warnings = dataset_format_summary([r.clip for r in results])
    warnings = list(extra_warnings or []) + fmt_warnings
    if unattributed[0]:
        warnings.append(f"{unattributed[0]} trigger(s) arrived outside any clip window (engine not settled).")
    dropped = int(engine_stats.get("queue_dropped", 0)) if engine_stats else 0
    if dropped:
        warnings.append(f"engine dropped {dropped} candidate(s) from its queue; results are not trustworthy.")

    return WakeEvalReport(
        engine_name=engine_name,
        wake_phrase=wake_phrase,
        sensitivity=sensitivity,
        positives_total=pos_tot,
        positives_detected=pos_det,
        positives_missed=pos_miss,
        detection_rate=det_rate,
        negatives_total=len(neg_res),
        negative_seconds=neg_secs,
        false_accepts=fa_count,
        false_accepts_per_hour=fa_per_hr,
        all_real_evidence=all_real,
        per_condition=per_cond,
        clip_results=results,
        false_accept_clips=fa_clips,
        raw_false_accepts=fa_raw,
        clips_with_fa=fa_clips,
        format_warning=next((w for w in fmt_warnings if "Mixed/non-16kHz-mono" in w), ""),
        false_accept_clips_per_hour=fa_clips_per_hr,
        engine_config=engine_config,
        engine_stats=engine_stats,
        dataset_formats=fmt_counts,
        warnings=warnings,
        unattributed_triggers=unattributed[0],
        split=split,
    )


def build_engine_factory(
    engine_kind: str,
    *,
    wake_phrase: str,
    sensitivity: float,
    tuning: WakeTuning | None = None,
    voiceprint_store: object | None = None,
) -> Callable[[Callable[[], float]], WakeEngine]:
    """Engine factories used by the harness.

    sapi: the real Windows engine (Windows only), evaluation mode (no queue drops), explicit tuning,
          and NO implicit per-machine voiceprint: pass `voiceprint_store` to use one.
    gate: the real Stage-1 segmenter+gate with a recogniser that accepts everything it is given. Runs on
          any OS; shows what reaches the recogniser and the worst-case false-accept ceiling.
    """
    kind = engine_kind.strip().lower()
    t = tuning or WakeTuning.strict()
    if kind == "sapi":
        return lambda clk: WindowsSpeechWakeEngine(
            wake_phrase=wake_phrase,
            sensitivity=sensitivity,
            clock=clk,
            voiceprint_store=voiceprint_store,
            tuning=t,
            eval_mode=True,
        )
    if kind == "gate":
        accept_all = lambda _pcm: RecognitionOutcome(True, 0.95, "wake", wake_phrase, "ok")  # noqa: E731
        return lambda clk: WindowsSpeechWakeEngine(
            wake_phrase=wake_phrase,
            sensitivity=sensitivity,
            clock=clk,
            voiceprint_store=voiceprint_store,
            tuning=t.with_overrides(voiceprint_mode="off") if voiceprint_store is None else t,
            recognizer=accept_all,
            eval_mode=True,
        )
    if kind == "openwakeword":
        return lambda clk: OpenWakeWordEngine(wake_phrase=wake_phrase, sensitivity=sensitivity, cooldown_s=1.0, clock=clk)
    if kind == "fake":
        return lambda clk: FakeWakeEngine(sensitivity=sensitivity, cooldown_s=1.0, clock=clk)
    raise ValueError(f"Unknown wake eval engine: {engine_kind!r}")


def _write_wav(path: Path, pcm: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)


def generate_synthetic_dev_fixtures(target_dir: Path) -> list[WakeEvalClip]:
    """Writes small synthetic dev-only WAV fixtures (marked synthetic_dev — NOT acceptance evidence)."""
    n_samples = int(SAMPLE_RATE * 0.96)  # 12 chunks of 80ms
    pos_buf = bytearray(n_samples * 2)
    neg_buf = bytearray(n_samples * 2)
    for i in range(n_samples):
        t = i / float(SAMPLE_RATE)
        # Positive synthetic burst with two-syllable envelope ("Hey Onyx" cadence)
        env = 1.0 if (0.08 <= t <= 0.28 or 0.34 <= t <= 0.72) else 0.05
        val = int(4500 * env * math.sin(2.0 * math.pi * 220.0 * t))
        struct.pack_into("<h", pos_buf, i * 2, val)
        # Negative speech/noise continuous tone
        nval = int(1800 * math.sin(2.0 * math.pi * 310.0 * t))
        struct.pack_into("<h", neg_buf, i * 2, nval)

    # Embed FakeWakeEngine wake magic in synthetic positive for pipeline smoke tests
    pos_with_magic = bytes(pos_buf[:CHUNK_BYTES]) + b"__WAKE__" + bytes(pos_buf[CHUNK_BYTES + 8 :])
    pos_path = target_dir / "positives" / "synth_dev_pos_1.wav"
    neg_path = target_dir / "negatives" / "synth_dev_neg_1.wav"
    _write_wav(pos_path, pos_with_magic)
    _write_wav(neg_path, bytes(neg_buf))

    manifest = {
        "warning": "SYNTHETIC DEV FIXTURES ONLY — NOT ACCEPTANCE EVIDENCE",
        "clips": [
            {"path": "positives/synth_dev_pos_1.wav", "label": "positive", "condition": "synthetic_dev_quiet", "mic": "synthetic", "source": "synthetic_dev"},
            {"path": "negatives/synth_dev_neg_1.wav", "label": "negative", "condition": "synthetic_dev_noise", "mic": "synthetic", "source": "synthetic_dev"},
        ],
    }
    (target_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return discover_wake_clips(target_dir)


def build_dev_voiceprint(dev_positives: list[WakeEvalClip], *, samples: int = 5) -> tuple[Any, list[WakeEvalClip]]:
    """Enrols an in-memory voiceprint from the first `samples` DEV positives (never a hidden profile file).

    Returns (store, enrolled_clips); enrolled clips must be excluded from scoring to avoid leakage.
    """
    from assistant.voice.voiceprint import VoicePrintStore

    tmp = Path(tempfile.mkdtemp(prefix="wake_eval_vp_")) / "vp.json"
    store = VoicePrintStore(tmp, threshold=0.72)
    used: list[WakeEvalClip] = []
    for c in dev_positives:
        if len(used) >= samples:
            break
        pcm, _ = load_wav_pcm16_16k(c.path)
        if store.add_sample_pcm16(pcm):
            used.append(c)
    return store, used


def format_sweep_markdown(rows: list[tuple[float, WakeEvalReport]]) -> str:
    lines = [
        "### Sensitivity sweep",
        "",
        "| Sensitivity | Detection | Worst-condition detection | Neg clips triggered | FA clips/hour | Raw triggers | Meets targets |",
        "|---:|---:|---:|---:|---:|---:|:--:|",
    ]
    for sens, rep in rows:
        worst = 1.0
        any_cond = False
        for st in rep.per_condition.values():
            if st["positives_total"] >= MIN_POSITIVES_PER_CONDITION_FOR_TARGET:
                any_cond = True
                worst = min(worst, st["positives_detected"] / st["positives_total"])
        w = f"{worst * 100:.1f}%" if any_cond else "-"
        lines.append(
            f"| {sens:.2f} | {rep.detection_rate * 100:.1f}% | {w} | {rep.false_accept_clips}/{rep.negatives_total} | "
            f"{rep.false_accept_clips_per_hour:.2f} | {rep.raw_false_accepts or rep.false_accepts} | {'PASS' if rep.meets_targets else 'FAIL'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")  # Windows cp1252 cannot print ≥/—
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Evaluate wake-word detection across WAV clips.")
    parser.add_argument("--dir", default=str(ROOT_DIR / "wake_eval"), help="Directory containing positives/ and negatives/")
    parser.add_argument("--engine", default="sapi", choices=("sapi", "gate", "openwakeword", "fake"))
    parser.add_argument("--phrase", default=DEFAULT_WAKE_PHRASE)
    parser.add_argument("--sensitivity", type=float, default=0.5)
    parser.add_argument("--profile", default="strict", choices=("legacy", "strict", "commands"), help="Wake tuning preset (sapi/gate engines).")
    parser.add_argument(
        "--voiceprint",
        default="none",
        choices=("none", "profile", "enroll-dev"),
        help="none: no voiceprint (default, reproducible); profile: the machine's enrolled voiceprint; enroll-dev: build one from 5 dev positives.",
    )
    parser.add_argument("--voiceprint-mode", default="", choices=("", "off", "veto", "bypass"), help="Override the preset's voiceprint mode.")
    parser.add_argument("--split", default="all", choices=("all", "dev", "test"), help="Stratified, seeded dev/test split. Tune on dev, report on test.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SPLIT_SEED)
    parser.add_argument("--sweep", default="", help="Comma-separated sensitivities, e.g. 0.2,0.4,0.6,0.8")
    parser.add_argument("--out-md", default="")
    parser.add_argument("--out-json", default="")
    parser.add_argument("--generate-dev-fixtures", action="store_true")
    args = parser.parse_args(argv)

    eval_dir = Path(args.dir)
    if args.generate_dev_fixtures:
        generate_synthetic_dev_fixtures(eval_dir)

    clips = discover_wake_clips(eval_dir)
    if not clips:
        print(f"No WAV clips found under {eval_dir} (see wake_eval/README.md for recording instructions).")
        return 2

    dev, test = split_clips(clips, seed=args.seed)
    subset = {"all": clips, "dev": dev, "test": test}[args.split]

    tuning = WakeTuning.by_name(args.profile)
    store: Any = None
    extra_warnings: list[str] = []
    enrolled: list[WakeEvalClip] = []
    mode_override = args.voiceprint_mode
    if args.voiceprint == "profile":
        from assistant.voice.voiceprint import VoicePrintStore

        store = VoicePrintStore(threshold=max(0.64, 0.80 - args.sensitivity * 0.14))
        extra_warnings.append(
            f"Using the machine's enrolled voiceprint ({store.count()} sample(s)); results are NOT reproducible on another machine."
        )
        if not mode_override and tuning.voiceprint_mode == "off":
            mode_override = "veto"
    elif args.voiceprint == "enroll-dev":
        store, enrolled = build_dev_voiceprint([c for c in dev if c.label == "positive"])
        extra_warnings.append(f"Voiceprint enrolled in memory from {len(enrolled)} dev positive(s); those clips are excluded from scoring.")
        if not mode_override and tuning.voiceprint_mode == "off":
            mode_override = "veto"
    if mode_override:
        tuning = tuning.with_overrides(voiceprint_mode=mode_override)
    elif store is None and tuning.voiceprint_mode != "off" and args.engine in ("sapi", "gate"):
        # Never load a hidden per-machine voiceprint in an evaluation unless explicitly requested.
        tuning = tuning.with_overrides(voiceprint_mode="off")
        extra_warnings.append("Preset requested a voiceprint but --voiceprint none was given: voiceprint disabled for this run.")
    if enrolled:
        enrolled_paths = {str(c.path) for c in enrolled}
        subset = [c for c in subset if str(c.path) not in enrolled_paths]

    def _run(sens: float) -> WakeEvalReport:
        factory = build_engine_factory(args.engine, wake_phrase=args.phrase, sensitivity=sens, tuning=tuning, voiceprint_store=store)
        return evaluate_wake_clips(
            subset,
            factory,
            engine_name=args.engine,
            wake_phrase=args.phrase,
            sensitivity=sens,
            split=args.split,
            extra_warnings=extra_warnings,
        )

    if args.sweep.strip():
        sens_list = [max(0.05, min(0.99, float(x))) for x in args.sweep.split(",") if x.strip()]
        rows = [(sv, _run(sv)) for sv in sens_list]
        md = format_sweep_markdown(rows)
        for sv, rep in rows:
            md += "\n" + rep.format_markdown()
        rep = rows[-1][1]
        print(md)
        if args.out_md:
            Path(args.out_md).write_text(md, encoding="utf-8")
        if args.out_json:
            Path(args.out_json).write_text(json.dumps({f"{sv:.2f}": r.to_dict() for sv, r in rows}, indent=2), encoding="utf-8")
        return 0

    rep = _run(args.sensitivity)
    md = rep.format_markdown()
    print(md)
    if args.out_md:
        Path(args.out_md).write_text(md, encoding="utf-8")
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep.to_dict(), indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
