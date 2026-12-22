"""Convert a wake-word evaluation dataset to one capture format (16 kHz mono PCM16) with a manifest.

Why: positives and negatives recorded through different chains (e.g. 48 kHz stereo vs 16 kHz mono)
make an evaluation unrepresentative of live capture, and naive resampling aliases. This tool resamples
every WAV with an anti-aliasing filter and records each clip's ORIGINAL format in manifest.json.

Usage:
  python tools/normalize_wake_eval.py --dir wake_eval --out wake_eval_16k
  python tools/normalize_wake_eval.py --dir wake_eval --out wake_eval_16k --peak-dbfs -3   # optional level match

The source folder is never modified.
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
import sys
import wave

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.wake_eval import discover_wake_clips, load_wav_pcm16_16k, wav_format  # noqa: E402


def inspect_dataset_formats(paths) -> dict:
    """Report whether WAV paths mix formats / contain non-16kHz-mono files."""
    fmts = []
    for p in paths:
        try:
            sr, ch, _sw = wav_format(Path(p))
        except Exception:
            continue
        fmts.append((sr, ch))
    return {
        "mixed_formats": len(set(fmts)) > 1,
        "has_non_canonical": any(f != (16000, 1) for f in fmts),
        "formats": sorted(set(fmts)),
        "total": len(fmts),
    }


def normalize_dataset(src: Path, out: Path | None = None, *, peak_dbfs: float | None = None,
                      seed: int = 20261219, dev_ratio: float = 0.70) -> dict:
    """With `out`: copy-normalise (original behaviour). Without: normalise in place,
    assign a seeded dev/test split in manifest.json, and return clip counts."""
    src = Path(src)
    if out is None:
        clips = discover_wake_clips(src)
        order = sorted(clips, key=lambda c: c.path.relative_to(src).as_posix())
        rng = random.Random(int(seed)); rng.shuffle(order)
        n_dev = int(round(len(order) * float(dev_ratio)))
        split_of = {id(c): ("dev" if i < n_dev else "test") for i, c in enumerate(order)}
        items, converted = [], 0
        for clip in clips:  # read everything before overwriting in place
            sr, ch, sw = wav_format(clip.path)
            pcm, dur = load_wav_pcm16_16k(clip.path)
            if (sr, ch) != (16000, 1):
                converted += 1
            with wave.open(str(clip.path), "wb") as wf:
                wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(16000); wf.writeframes(pcm)
            items.append({
                "path": clip.path.relative_to(src).as_posix(), "label": clip.label,
                "condition": clip.condition, "mic": clip.mic, "source": clip.source,
                "split": split_of[id(clip)],
                "original_channels": ch, "original_sample_rate": sr,
                "original_format": {"sample_rate": sr, "channels": ch, "sample_width_bytes": sw},
                "duration_s": round(dur, 3),
            })
        manifest = {"note": "Normalised in place to 16 kHz mono PCM16", "split_seed": int(seed),
                    "dev_ratio": float(dev_ratio), "clips": items}
        (src / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return {"total_clips": len(clips), "converted_clips": converted,
                "dev_clips": n_dev, "test_clips": len(clips) - n_dev, **manifest}
    out = Path(out)
    clips = discover_wake_clips(src)
    out.mkdir(parents=True, exist_ok=True)
    items: list[dict] = []
    for clip in clips:
        rel = clip.path.relative_to(src)
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        sr, ch, sw = wav_format(clip.path)
        pcm, dur = load_wav_pcm16_16k(clip.path)
        if peak_dbfs is not None:
            a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
            peak = float(np.max(np.abs(a))) if a.size else 0.0
            if peak > 0:
                target = 32767.0 * (10.0 ** (float(peak_dbfs) / 20.0))
                a = np.clip(a * (target / peak), -32768, 32767)
                pcm = a.astype(np.int16).tobytes()
        with wave.open(str(dst), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(pcm)
        items.append(
            {
                "path": rel.as_posix(),
                "label": clip.label,
                "condition": clip.condition,
                "mic": clip.mic,
                "source": clip.source,
                "original_format": {"sample_rate": sr, "channels": ch, "sample_width_bytes": sw},
                "duration_s": round(dur, 3),
                "peak_normalized_dbfs": peak_dbfs,
            }
        )
    manifest = {"note": "Normalised to 16 kHz mono PCM16 by tools/normalize_wake_eval.py", "clips": items}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=str(ROOT_DIR / "wake_eval"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--peak-dbfs", type=float, default=None, help="Optional per-clip peak normalisation (e.g. -3).")
    args = ap.parse_args(argv)
    src, out = Path(args.dir), Path(args.out)
    if src.resolve() == out.resolve():
        print("--out must differ from --dir (the source is never modified).")
        return 2
    manifest = normalize_dataset(src, out, peak_dbfs=args.peak_dbfs)
    n = len(manifest["clips"])
    print(f"Normalised {n} clip(s) to 16 kHz mono in {out}")
    return 0 if n else 2


if __name__ == "__main__":
    raise SystemExit(main())
