"""Engine-independent wake-word WAV evaluation harness (Stage A #2).

Feeds positive and negative WAV clips (plus inter-clip silence padding on a deterministic clock)
through any WakeEngine without microphone or network access, producing overall and per-condition
detection rates and false accepts per hour.
"""
from __future__ import annotations

import argparse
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
from assistant.voice.wake import FakeWakeEngine, OpenWakeWordEngine, WakeEngine, WindowsSpeechWakeEngine

TARGET_DETECTION_RATE = 0.90
TARGET_FALSE_ACCEPTS_PER_HOUR = 1.0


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
            "positives_total": self.positives_total,
            "positives_detected": self.positives_detected,
            "positives_missed": self.positives_missed,
            "detection_rate": round(self.detection_rate, 4),
            "negatives_total": self.negatives_total,
            "negative_seconds": round(self.negative_seconds, 2),
            "false_accepts": self.false_accepts,
            "false_accepts_per_hour": round(self.false_accepts_per_hour, 3),
            "meets_targets": self.meets_targets,
            "all_real_evidence": self.all_real_evidence,
            "per_condition": self.per_condition,
        }

    def format_markdown(self) -> str:
        ev_tag = "REAL RECORDINGS" if self.all_real_evidence else "SYNTHETIC / MIXED DEV DATA (NOT FINAL ACCEPTANCE EVIDENCE)"
        neg_hrs = self.negative_seconds / 3600.0
        lines = [
            f"### Wake Eval — `{self.engine_name}` (phrase: `{self.wake_phrase}`, sensitivity={self.sensitivity:.2f})",
            f"- **Evidence classification:** {ev_tag}",
            f"- **Positives:** `{self.positives_detected}/{self.positives_total}` detected (`{self.positives_missed}` missed, **{self.detection_rate * 100:.1f}%**, target ≥ 90.0%)",
            f"- **Negatives:** `{self.false_accepts}` false accepts across `{self.negative_seconds:.1f}s` (`{neg_hrs:.4f}h`) -> **{self.false_accepts_per_hour:.2f} FA/hour** (target < 1.0/h)",
            f"- **Overall targets met:** `{'PASS' if self.meets_targets else 'FAIL'}`",
            "",
            "| Condition | Positives (Det/Tot) | Det % | Neg Seconds | False Accepts | FA/hour |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for cond, st in sorted(self.per_condition.items()):
            pos_det = st["positives_detected"]
            pos_tot = st["positives_total"]
            det_pct = f"{(pos_det / pos_tot * 100):.1f}%" if pos_tot else "-"
            fa_h = f"{st['false_accepts_per_hour']:.2f}" if st["negative_seconds"] > 0 else "-"
            lines.append(
                f"| `{cond}` | {pos_det}/{pos_tot} | {det_pct} | {st['negative_seconds']:.1f}s | {st['false_accepts']} | {fa_h} |"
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


def evaluate_wake_clips(
    clips: list[WakeEvalClip],
    engine_factory: Callable[[Callable[[], float]], WakeEngine],
    *,
    engine_name: str,
    wake_phrase: str = DEFAULT_WAKE_PHRASE,
    sensitivity: float = 0.5,
    inter_clip_silence_s: float = 2.5,
) -> WakeEvalReport:
    """Runs all WAV clips sequentially on a deterministic clock through the supplied WakeEngine."""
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

    try:
        for clip in clips:
            pcm, dur_s = load_wav_pcm16_16k(clip.path)
            triggers_cur.clear()
            clip_start = sim_now[0]

            for offset in range(0, len(pcm), CHUNK_BYTES):
                chunk = pcm[offset : offset + CHUNK_BYTES]
                if len(chunk) < CHUNK_BYTES:
                    chunk = chunk + b"\x00" * (CHUNK_BYTES - len(chunk))
                ret = engine.process_chunk(chunk)
                # Engines either invoke _on_wake or return score directly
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
                drain_fn(5.0)

            first_rel = (triggers_cur[0] - clip_start) if triggers_cur else None
            results.append(
                ClipResult(
                    clip=clip,
                    duration_s=dur_s,
                    triggers=len(triggers_cur),
                    first_trigger_s=first_rel,
                )
            )
            triggers_cur.clear()
    finally:
        engine.stop()

    pos_res = [r for r in results if r.clip.label == "positive"]
    neg_res = [r for r in results if r.clip.label == "negative"]
    pos_tot = len(pos_res)
    pos_det = sum(1 for r in pos_res if r.triggers > 0)
    pos_miss = pos_tot - pos_det
    det_rate = (pos_det / pos_tot) if pos_tot else 0.0
    neg_secs = sum(r.duration_s for r in neg_res)
    fa_count = sum(r.triggers for r in neg_res)
    fa_per_hr = (fa_count / (neg_secs / 3600.0)) if neg_secs > 0 else 0.0
    all_real = bool(results) and all(r.clip.source == "real" for r in results)

    per_cond: dict[str, dict[str, Any]] = {}
    for r in results:
        st = per_cond.setdefault(
            r.clip.condition,
            {"positives_total": 0, "positives_detected": 0, "negatives_total": 0, "negative_seconds": 0.0, "false_accepts": 0},
        )
        if r.clip.label == "positive":
            st["positives_total"] += 1
            if r.triggers > 0:
                st["positives_detected"] += 1
        else:
            st["negatives_total"] += 1
            st["negative_seconds"] += r.duration_s
            st["false_accepts"] += r.triggers
    for st in per_cond.values():
        ns = st["negative_seconds"]
        st["false_accepts_per_hour"] = round((st["false_accepts"] / (ns / 3600.0)) if ns > 0 else 0.0, 3)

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
    )


def build_engine_factory(engine_kind: str, *, wake_phrase: str, sensitivity: float) -> Callable[[Callable[[], float]], WakeEngine]:
    kind = engine_kind.strip().lower()
    if kind == "sapi":
        return lambda clk: WindowsSpeechWakeEngine(wake_phrase=wake_phrase, sensitivity=sensitivity, cooldown_s=1.0, clock=clk)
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate wake-word detection across WAV clips.")
    parser.add_argument("--dir", default=str(ROOT_DIR / "wake_eval"), help="Directory containing positives/ and negatives/")
    parser.add_argument("--engine", default="sapi", choices=("sapi", "openwakeword", "fake"))
    parser.add_argument("--phrase", default=DEFAULT_WAKE_PHRASE)
    parser.add_argument("--sensitivity", type=float, default=0.5)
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

    factory = build_engine_factory(args.engine, wake_phrase=args.phrase, sensitivity=args.sensitivity)
    rep = evaluate_wake_clips(clips, factory, engine_name=args.engine, wake_phrase=args.phrase, sensitivity=args.sensitivity)
    md = rep.format_markdown()
    print(md)
    if args.out_md:
        Path(args.out_md).write_text(md, encoding="utf-8")
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep.to_dict(), indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
