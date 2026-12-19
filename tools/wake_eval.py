"""Engine-independent wake-word WAV evaluation harness (Stage A #2 + Step 0 instrumentation).

Feeds positive and negative WAV clips (plus inter-clip silence padding on a deterministic clock)
through any WakeEngine without microphone or network access, producing overall and per-condition
detection rates, raw triggers, utterance-level false accepts (2 s collapse), clips-with-FA,
candidate queue stats, mixed-format warnings, and full engine config headers.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import struct
import sys
from typing import Any, Callable
import wave

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.config import DEFAULT_WAKE_PHRASE
from assistant.voice.audio import CHUNK_BYTES, CHUNK_SAMPLES, SAMPLE_RATE
from assistant.voice.voiceprint import VoicePrintStore
from assistant.voice.wake import FakeWakeEngine, OpenWakeWordEngine, WakeEngine, WindowsSpeechWakeEngine
from tools.normalize_wake_eval import inspect_dataset_formats, resample_pcm16_to_16k_mono

TARGET_DETECTION_RATE = 0.90
TARGET_FALSE_ACCEPTS_PER_HOUR = 1.0
UTTERANCE_COLLAPSE_WINDOW_S = 2.0


def collapse_utterance_triggers(timestamps: list[float], window_s: float = UTTERANCE_COLLAPSE_WINDOW_S) -> list[float]:
    """Collapses raw triggers occurring within `window_s` seconds into a single utterance-level event."""
    out: list[float] = []
    for ts in sorted(float(t) for t in timestamps):
        if not out or (ts - out[-1]) > window_s:
            out.append(ts)
    return out


@dataclass(frozen=True)
class WakeEvalClip:
    path: Path
    label: str  # "positive" | "negative"
    condition: str = "unspecified"
    mic: str = "unknown"
    source: str = "real"  # "real" | "synthetic_dev"
    split: str = "unsplit"  # "dev" | "test" | "unsplit"


@dataclass
class ClipResult:
    clip: WakeEvalClip
    duration_s: float
    triggers: int
    first_trigger_s: float | None = None
    utterance_triggers: int = 0
    candidates_submitted: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)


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
    split_name: str = "all"
    split_seed: int | None = None
    raw_false_accepts: int = 0
    raw_false_accepts_per_hour: float = 0.0
    clips_with_fa: int = 0
    candidates_submitted: int = 0
    candidates_dropped: int = 0
    candidates_per_clip: float = 0.0
    engine_config: dict[str, Any] = field(default_factory=dict)
    format_warning: str = ""
    trigger_breakdown: dict[str, Any] = field(default_factory=dict)
    per_condition: dict[str, dict[str, Any]] = field(default_factory=dict)
    clip_results: list[ClipResult] = field(default_factory=list)

    @property
    def meets_targets(self) -> bool:
        return (
            self.positives_total > 0
            and self.negative_seconds > 0
            and self.detection_rate >= TARGET_DETECTION_RATE
            and self.false_accepts_per_hour < TARGET_FALSE_ACCEPTS_PER_HOUR
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine_name,
            "wake_phrase": self.wake_phrase,
            "sensitivity": self.sensitivity,
            "split": self.split_name,
            "split_seed": self.split_seed,
            "engine_config": self.engine_config,
            "format_warning": self.format_warning,
            "positives_total": self.positives_total,
            "positives_detected": self.positives_detected,
            "positives_missed": self.positives_missed,
            "detection_rate": round(self.detection_rate, 4),
            "negatives_total": self.negatives_total,
            "negative_seconds": round(self.negative_seconds, 2),
            "raw_false_accepts": self.raw_false_accepts,
            "raw_false_accepts_per_hour": round(self.raw_false_accepts_per_hour, 3),
            "false_accepts": self.false_accepts,
            "false_accepts_per_hour": round(self.false_accepts_per_hour, 3),
            "clips_with_fa": self.clips_with_fa,
            "candidates_submitted": self.candidates_submitted,
            "candidates_dropped": self.candidates_dropped,
            "candidates_per_clip": round(self.candidates_per_clip, 3),
            "trigger_breakdown": self.trigger_breakdown,
            "meets_targets": self.meets_targets,
            "all_real_evidence": self.all_real_evidence,
            "per_condition": self.per_condition,
        }

    def format_markdown(self) -> str:
        ev_tag = "REAL RECORDINGS" if self.all_real_evidence else "SYNTHETIC / MIXED DEV DATA (NOT FINAL ACCEPTANCE EVIDENCE)"
        neg_hrs = self.negative_seconds / 3600.0
        cfg = self.engine_config or {}
        cfg_line = (
            f"voiceprint={'ON' if cfg.get('voiceprint_enabled') else 'OFF'} "
            f"(samples={cfg.get('voiceprint_samples', 0)}, thresh={cfg.get('voiceprint_threshold')}), "
            f"cooldown={cfg.get('cooldown_s', '?')}s, "
            f"_eval_marks={cfg.get('eval_marks', '?')}, "
            f"sensitivity={cfg.get('sensitivity', self.sensitivity)}, "
            f"sapi_min_conf={cfg.get('sapi_min_conf', '?')}, "
            f"eval_mode={cfg.get('eval_mode', False)}, "
            f"variants={cfg.get('phrase_variants', [])}"
        )
        lines = [
            f"### Wake Eval — `{self.engine_name}` (split: `{self.split_name}`, seed={self.split_seed}, phrase: `{self.wake_phrase}`, sensitivity={self.sensitivity:.2f})",
            f"- **Engine config:** {cfg_line}",
        ]
        if self.format_warning:
            lines.append(f"- **FORMAT WARNING:** {self.format_warning}")
        lines.extend([
            f"- **Evidence classification:** {ev_tag}",
            f"- **Positives:** `{self.positives_detected}/{self.positives_total}` detected (`{self.positives_missed}` missed, **{self.detection_rate * 100:.1f}%**, target ≥ 90.0%)",
            f"- **Negatives (utterance-level, 2s collapse):** `{self.false_accepts}` false accepts across `{self.negative_seconds:.1f}s` (`{neg_hrs:.4f}h`) -> **{self.false_accepts_per_hour:.2f} FA/hour** (target < 1.0/h)",
            f"- **Negatives (raw / clip-level):** `{self.raw_false_accepts}` raw triggers (`{self.raw_false_accepts_per_hour:.2f}/h`), `{self.clips_with_fa}/{self.negatives_total}` clips with >= 1 FA",
            f"- **Candidate queue:** `{self.candidates_submitted}` submitted (`{self.candidates_per_clip:.2f}` / clip), **`{self.candidates_dropped}` dropped**",
            f"- **Overall targets met:** `{'PASS' if self.meets_targets else 'FAIL'}`",
            "",
            "| Condition | Positives (Det/Tot) | Det % | Neg Seconds | Utterance FA | Raw Trig | Clips w/ FA | Utt FA/hour |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for cond, st in sorted(self.per_condition.items()):
            pos_det = st["positives_detected"]
            pos_tot = st["positives_total"]
            det_pct = f"{(pos_det / pos_tot * 100):.1f}%" if pos_tot else "-"
            fa_h = f"{st['false_accepts_per_hour']:.2f}" if st["negative_seconds"] > 0 else "-"
            lines.append(
                f"| `{cond}` | {pos_det}/{pos_tot} | {det_pct} | {st['negative_seconds']:.1f}s | "
                f"{st['false_accepts']} | {st.get('raw_false_accepts', st['false_accepts'])} | "
                f"{st.get('clips_with_fa', 0)}/{st['negatives_total']} | {fa_h} |"
            )
        return "\n".join(lines) + "\n"


def load_wav_pcm16_16k(path: Path) -> tuple[bytes, float]:
    """Reads a WAV file cleanly as mono 16 kHz PCM16 bytes and returns (pcm16, duration_s)."""
    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if sw != 2:
        raise ValueError(f"Unsupported sample width {sw * 8}-bit in {path} (expected 16-bit PCM)")
    if ch == 1 and sr == SAMPLE_RATE:
        pcm = raw
    else:
        try:
            pcm = resample_pcm16_to_16k_mono(raw, ch, sw, sr)
        except ImportError:
            arr = np.frombuffer(raw, dtype=np.int16)
            if ch > 1:
                arr = arr.reshape(-1, ch).mean(axis=1).astype(np.int16)
            if sr != SAMPLE_RATE and arr.size > 1:
                target_len = max(1, int(round(arr.size * SAMPLE_RATE / float(sr))))
                x_old = np.linspace(0.0, 1.0, arr.size, endpoint=False)
                x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
                arr = np.interp(x_new, x_old, arr.astype(np.float32)).round().clip(-32768, 32767).astype(np.int16)
            pcm = arr.tobytes()
    dur_s = (len(pcm) // 2) / float(SAMPLE_RATE)
    return pcm, dur_s


def discover_wake_clips_with_meta(eval_dir: Path, *, split: str = "all") -> tuple[list[WakeEvalClip], dict[str, Any]]:
    """Loads clips from manifest.json when present or from positives/ and negatives/ subdirs."""
    manifest_path = eval_dir / "manifest.json"
    meta: dict[str, Any] = {"split_seed": None, "has_splits": False}
    clips: list[WakeEvalClip] = []
    if manifest_path.is_file():
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        meta["split_seed"] = raw.get("split_seed")
        for item in raw.get("clips") or []:
            rel = Path(str(item["path"]))
            p = rel if rel.is_absolute() else (eval_dir / rel)
            if p.is_file():
                clip_split = str(item.get("split") or "unsplit")
                if clip_split in ("dev", "test"):
                    meta["has_splits"] = True
                clips.append(
                    WakeEvalClip(
                        path=p,
                        label=str(item.get("label") or ("positive" if "positive" in str(rel) else "negative")),
                        condition=str(item.get("condition") or "unspecified"),
                        mic=str(item.get("mic") or "unknown"),
                        source=str(item.get("source") or "real"),
                        split=clip_split,
                    )
                )
    if not clips:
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

    if split in ("dev", "test") and meta["has_splits"]:
        clips = [c for c in clips if c.split == split]
    return clips, meta


def discover_wake_clips(eval_dir: Path, *, split: str = "all") -> list[WakeEvalClip]:
    clips, _ = discover_wake_clips_with_meta(eval_dir, split=split)
    return clips


def _summarize_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_path = Counter(str(e.get("path", "unknown")) for e in events)
    by_mark = Counter(str(e.get("mark", "unknown")) for e in events)
    by_text = Counter((str(e.get("text", "")).strip() or "(empty)") for e in events)
    return {
        "total": len(events),
        "by_path": dict(by_path.most_common()),
        "by_mark": dict(by_mark.most_common()),
        "by_text": dict(by_text.most_common(25)),
    }


def evaluate_wake_clips(
    clips: list[WakeEvalClip],
    engine_factory: Callable[[Callable[[], float]], WakeEngine],
    *,
    engine_name: str,
    wake_phrase: str = DEFAULT_WAKE_PHRASE,
    sensitivity: float = 0.5,
    inter_clip_silence_s: float = 2.5,
    split_name: str = "all",
    split_seed: int | None = None,
) -> WakeEvalReport:
    """Runs all WAV clips sequentially on a deterministic clock through the supplied WakeEngine."""
    fmt_info = inspect_dataset_formats([c.path for c in clips])
    format_warning = ""
    if fmt_info["mixed_formats"] or fmt_info["has_non_canonical"]:
        format_warning = (
            f"Mixed/non-16kHz-mono WAV formats detected: {fmt_info['formats']}. "
            "Run `python tools/normalize_wake_eval.py` before benchmarking."
        )

    sim_now = [0.0]
    engine = engine_factory(lambda: sim_now[0])
    triggers_cur: list[float] = []

    def _on_wake(score: float) -> None:
        _ = score
        triggers_cur.append(sim_now[0])

    engine.start(_on_wake)
    results: list[ClipResult] = []
    silence_chunk = b"\x00" * CHUNK_BYTES
    pad_chunks = max(1, int(round(inter_clip_silence_s / 0.08)))
    all_pos_events: list[dict[str, Any]] = []
    all_neg_events: list[dict[str, Any]] = []

    try:
        for clip in clips:
            pcm, dur_s = load_wav_pcm16_16k(clip.path)
            triggers_cur.clear()
            drain_events_fn = getattr(engine, "drain_trigger_events", None)
            if callable(drain_events_fn):
                drain_events_fn()
            cands_before = int(getattr(engine, "candidates_submitted", 0))
            clip_start = sim_now[0]

            for offset in range(0, len(pcm), CHUNK_BYTES):
                chunk = pcm[offset : offset + CHUNK_BYTES]
                if len(chunk) < CHUNK_BYTES:
                    chunk = chunk + b"\x00" * (CHUNK_BYTES - len(chunk))
                ret = engine.process_chunk(chunk)
                if ret is not None and not triggers_cur:
                    triggers_cur.append(sim_now[0])
                sim_now[0] += 0.08

            # Feed trailing silence so speech-end segments submit & cooldown resets cleanly
            for _ in range(pad_chunks):
                ret = engine.process_chunk(silence_chunk)
                if ret is not None and not triggers_cur:
                    triggers_cur.append(sim_now[0])
                sim_now[0] += 0.08

            drain_fn = getattr(engine, "drain", None)
            if callable(drain_fn):
                drain_fn(15.0)

            events: list[dict[str, Any]] = []
            if callable(drain_events_fn):
                events = drain_events_fn()
            if not events and triggers_cur:
                events = [
                    {"ts": t, "path": engine_name, "score": 1.0, "text": "", "grammar": "", "mark": "unknown"}
                    for t in triggers_cur
                ]

            raw_ts = [float(e["ts"]) for e in events]
            utt_ts = collapse_utterance_triggers(raw_ts, UTTERANCE_COLLAPSE_WINDOW_S)
            first_rel = (raw_ts[0] - clip_start) if raw_ts else None
            cands_after = int(getattr(engine, "candidates_submitted", 0))
            clip_cands = max(0, cands_after - cands_before)

            if clip.label == "positive":
                all_pos_events.extend(events)
            else:
                all_neg_events.extend(events)

            results.append(
                ClipResult(
                    clip=clip,
                    duration_s=dur_s,
                    triggers=len(raw_ts),
                    first_trigger_s=first_rel,
                    utterance_triggers=len(utt_ts),
                    candidates_submitted=clip_cands,
                    events=events,
                )
            )
            triggers_cur.clear()
    finally:
        stats_fn = getattr(engine, "stats_summary", None)
        stats = stats_fn() if callable(stats_fn) else {
            "candidates_submitted": sum(r.candidates_submitted for r in results),
            "candidates_dropped": 0,
        }
        cfg_fn = getattr(engine, "config_summary", None)
        engine_cfg = cfg_fn() if callable(cfg_fn) else {
            "engine": engine_name,
            "wake_phrase": wake_phrase,
            "sensitivity": sensitivity,
            "voiceprint_enabled": False,
        }
        engine.stop()

    pos_res = [r for r in results if r.clip.label == "positive"]
    neg_res = [r for r in results if r.clip.label == "negative"]
    pos_tot = len(pos_res)
    pos_det = sum(1 for r in pos_res if r.triggers > 0)
    pos_miss = pos_tot - pos_det
    det_rate = (pos_det / pos_tot) if pos_tot else 0.0
    neg_secs = sum(r.duration_s for r in neg_res)

    raw_fa_count = sum(r.triggers for r in neg_res)
    raw_fa_per_hr = (raw_fa_count / (neg_secs / 3600.0)) if neg_secs > 0 else 0.0
    utt_fa_count = sum(r.utterance_triggers for r in neg_res)
    utt_fa_per_hr = (utt_fa_count / (neg_secs / 3600.0)) if neg_secs > 0 else 0.0
    clips_with_fa = sum(1 for r in neg_res if r.triggers > 0)

    total_cands = int(stats.get("candidates_submitted", sum(r.candidates_submitted for r in results)))
    dropped_cands = int(stats.get("candidates_dropped", 0))
    cands_per_clip = (total_cands / float(len(results))) if results else 0.0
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
                "raw_false_accepts": 0,
                "clips_with_fa": 0,
                "candidates_submitted": 0,
            },
        )
        st["candidates_submitted"] += r.candidates_submitted
        if r.clip.label == "positive":
            st["positives_total"] += 1
            if r.triggers > 0:
                st["positives_detected"] += 1
        else:
            st["negatives_total"] += 1
            st["negative_seconds"] += r.duration_s
            st["false_accepts"] += r.utterance_triggers
            st["raw_false_accepts"] += r.triggers
            if r.triggers > 0:
                st["clips_with_fa"] += 1
    for st in per_cond.values():
        ns = st["negative_seconds"]
        st["false_accepts_per_hour"] = round((st["false_accepts"] / (ns / 3600.0)) if ns > 0 else 0.0, 3)
        st["raw_false_accepts_per_hour"] = round((st["raw_false_accepts"] / (ns / 3600.0)) if ns > 0 else 0.0, 3)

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
        false_accepts=utt_fa_count,
        false_accepts_per_hour=utt_fa_per_hr,
        all_real_evidence=all_real,
        split_name=split_name,
        split_seed=split_seed,
        raw_false_accepts=raw_fa_count,
        raw_false_accepts_per_hour=raw_fa_per_hr,
        clips_with_fa=clips_with_fa,
        candidates_submitted=total_cands,
        candidates_dropped=dropped_cands,
        candidates_per_clip=cands_per_clip,
        engine_config=engine_cfg,
        format_warning=format_warning,
        trigger_breakdown={
            "positives": _summarize_events(all_pos_events),
            "negatives": _summarize_events(all_neg_events),
        },
        per_condition=per_cond,
        clip_results=results,
    )


def build_voiceprint_for_mode(mode: str, *, sensitivity: float) -> VoicePrintStore | None:
    if mode == "none":
        return None
    if mode == "profile":
        return VoicePrintStore(threshold=max(0.64, 0.80 - float(sensitivity) * 0.14))
    raise ValueError(f"Unknown voiceprint mode: {mode!r}")


def build_engine_factory(
    engine_kind: str,
    *,
    wake_phrase: str,
    sensitivity: float,
    voiceprint_mode: str = "none",
    cooldown_s: float = 1.0,
    eval_mode: bool = True,
    phrases_override: list[str] | None = None,
    eval_marks: tuple[int, ...] = (5, 9, 13, 17),
) -> Callable[[Callable[[], float]], WakeEngine]:
    kind = engine_kind.strip().lower()
    if kind == "sapi":
        def _make_sapi(clk: Callable[[], float]) -> WindowsSpeechWakeEngine:
            vp = build_voiceprint_for_mode(voiceprint_mode, sensitivity=sensitivity)
            return WindowsSpeechWakeEngine(
                wake_phrase=wake_phrase,
                sensitivity=sensitivity,
                cooldown_s=cooldown_s,
                clock=clk,
                voiceprint_store=vp,
                eval_mode=eval_mode,
                phrases_override=phrases_override,
                eval_marks=eval_marks,
            )

        return _make_sapi
    if kind == "openwakeword":
        return lambda clk: OpenWakeWordEngine(wake_phrase=wake_phrase, sensitivity=sensitivity, cooldown_s=cooldown_s, clock=clk)
    if kind == "fake":
        return lambda clk: FakeWakeEngine(sensitivity=sensitivity, cooldown_s=cooldown_s, clock=clk)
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
        env = 1.0 if (0.08 <= t <= 0.28 or 0.34 <= t <= 0.72) else 0.05
        val = int(4500 * env * math.sin(2.0 * math.pi * 220.0 * t))
        struct.pack_into("<h", pos_buf, i * 2, val)
        nval = int(1800 * math.sin(2.0 * math.pi * 310.0 * t))
        struct.pack_into("<h", neg_buf, i * 2, nval)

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate wake-word detection across WAV clips.")
    parser.add_argument("--dir", default=str(ROOT_DIR / "wake_eval"), help="Directory containing positives/ and negatives/")
    parser.add_argument("--engine", default="sapi", choices=("sapi", "openwakeword", "fake"))
    parser.add_argument("--phrase", default=DEFAULT_WAKE_PHRASE)
    parser.add_argument("--sensitivity", type=float, default=0.5)
    parser.add_argument("--voiceprint", default="none", choices=("none", "profile"), help="Explicitly disable or enable VoicePrintStore")
    parser.add_argument("--split", default="dev", choices=("dev", "test", "all"), help="Evaluate dev, held-out test, or all clips")
    parser.add_argument("--cooldown", type=float, default=1.0)
    parser.add_argument("--out-md", default="")
    parser.add_argument("--out-json", default="")
    parser.add_argument("--generate-dev-fixtures", action="store_true")
    args = parser.parse_args(argv)

    eval_dir = Path(args.dir)
    if args.generate_dev_fixtures:
        generate_synthetic_dev_fixtures(eval_dir)

    clips, meta = discover_wake_clips_with_meta(eval_dir, split=args.split)
    if not clips:
        print(f"No WAV clips found under {eval_dir} (split={args.split}; see wake_eval/README.md for recording instructions).")
        return 2

    factory = build_engine_factory(
        args.engine,
        wake_phrase=args.phrase,
        sensitivity=args.sensitivity,
        voiceprint_mode=args.voiceprint,
        cooldown_s=args.cooldown,
        eval_mode=True,
    )
    rep = evaluate_wake_clips(
        clips,
        factory,
        engine_name=args.engine,
        wake_phrase=args.phrase,
        sensitivity=args.sensitivity,
        split_name=args.split if meta.get("has_splits") else "unsplit",
        split_seed=meta.get("split_seed"),
    )
    md = rep.format_markdown()
    print(md)
    if args.out_md:
        Path(args.out_md).write_text(md, encoding="utf-8")
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep.to_dict(), indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
