"""Normalizes wake_eval WAV clips to 16 kHz mono 16-bit PCM using anti-aliased polyphase resampling
and assigns a deterministic stratified dev (~70%) / test (~30%) split stored in manifest.json.

Dev-only dependency: scipy (uses `scipy.signal.resample_poly`).
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import random
import sys
from typing import Any
import wave

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.voice.audio import SAMPLE_RATE

DEFAULT_SPLIT_SEED = 20261219


def _infer_condition(label_folder: Path, fp: Path) -> str:
    rel_parts = fp.relative_to(label_folder).parts
    if len(rel_parts) > 1:
        return rel_parts[0]
    stem = fp.stem.lower()
    for tag in ("quiet", "tv", "music", "fan", "street", "0.5m", "1m", "2m", "3m", "screen_off"):
        if tag in stem:
            return tag
    return "unspecified"


def read_wav_header_info(path: Path) -> dict[str, Any]:
    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        nf = wf.getnframes()
    return {
        "channels": ch,
        "sample_width_bytes": sw,
        "sample_rate": sr,
        "frames": nf,
        "duration_s": round(nf / float(sr), 4) if sr > 0 else 0.0,
    }


def inspect_dataset_formats(paths: list[Path]) -> dict[str, Any]:
    """Returns distinct formats present and whether mixed or non-16kHz-mono formats exist."""
    fmt_counts: dict[tuple[int, int, int], int] = defaultdict(int)
    for p in paths:
        if not p.is_file():
            continue
        info = read_wav_header_info(p)
        fmt_counts[(info["channels"], info["sample_width_bytes"] * 8, info["sample_rate"])] += 1
    non_canonical = {
        f"{ch}ch/{bits}bit/{sr}Hz": cnt
        for (ch, bits, sr), cnt in fmt_counts.items()
        if (ch, bits, sr) != (1, 16, SAMPLE_RATE)
    }
    all_formats = {f"{ch}ch/{bits}bit/{sr}Hz": cnt for (ch, bits, sr), cnt in sorted(fmt_counts.items())}
    mixed = len(fmt_counts) > 1
    return {
        "formats": all_formats,
        "mixed_formats": mixed,
        "has_non_canonical": bool(non_canonical),
        "non_canonical_formats": non_canonical,
    }


def resample_pcm16_to_16k_mono(raw_pcm: bytes, channels: int, sample_width: int, sample_rate: int) -> bytes:
    """Converts PCM bytes to 16 kHz mono PCM16 using scipy.signal.resample_poly (anti-aliasing)."""
    if sample_width != 2:
        raise ValueError(f"Unsupported sample width {sample_width * 8}-bit (expected 16-bit PCM)")
    arr = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float64)
    if channels > 1:
        usable = (arr.size // channels) * channels
        arr = arr[:usable].reshape(-1, channels).mean(axis=1)
    if sample_rate != SAMPLE_RATE and arr.size > 1:
        from scipy.signal import resample_poly  # dev-only anti-aliasing resampler

        g = math.gcd(SAMPLE_RATE, int(sample_rate))
        up = SAMPLE_RATE // g
        down = int(sample_rate) // g
        arr = resample_poly(arr, up=up, down=down)
    pcm16 = np.clip(np.rint(arr), -32768, 32767).astype(np.int16)
    return pcm16.tobytes()


def normalize_wav_file(path: Path) -> dict[str, Any]:
    """Normalizes a WAV file in-place to 16 kHz mono PCM16, returning its original format metadata."""
    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())

    orig_info = {
        "original_channels": ch,
        "original_sample_width_bytes": sw,
        "original_sample_rate": sr,
    }
    if ch == 1 and sw == 2 and sr == SAMPLE_RATE:
        return {**orig_info, "converted": False}

    norm_pcm = resample_pcm16_to_16k_mono(raw, ch, sw, sr)
    tmp = path.with_suffix(".norm.tmp.wav")
    with wave.open(str(tmp), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(norm_pcm)
    tmp.replace(path)
    return {**orig_info, "converted": True}


def normalize_dataset(
    eval_dir: Path,
    *,
    seed: int = DEFAULT_SPLIT_SEED,
    dev_ratio: float = 0.70,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Normalizes all clips under eval_dir/positives & eval_dir/negatives and writes manifest.json."""
    manifest_path = eval_dir / "manifest.json"
    existing_by_path: dict[str, dict[str, Any]] = {}
    stored_seed = seed
    if manifest_path.is_file():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                if isinstance(old.get("split_seed"), int):
                    stored_seed = int(old["split_seed"])
                for item in old.get("clips") or []:
                    if isinstance(item, dict) and item.get("path"):
                        norm_rel = Path(str(item["path"])).as_posix()
                        existing_by_path[norm_rel] = dict(item)
        except Exception:
            pass

    discovered: list[dict[str, Any]] = []
    converted_count = 0
    for label, folder in (("positive", eval_dir / "positives"), ("negative", eval_dir / "negatives")):
        if not folder.is_dir():
            continue
        for fp in sorted(folder.rglob("*.wav")):
            rel = fp.relative_to(eval_dir).as_posix()
            cond = _infer_condition(folder, fp)
            prev = existing_by_path.get(rel, {})
            if dry_run:
                hdr = read_wav_header_info(fp)
                orig_ch = prev.get("original_channels", hdr["channels"])
                orig_sw = prev.get("original_sample_width_bytes", hdr["sample_width_bytes"])
                orig_sr = prev.get("original_sample_rate", hdr["sample_rate"])
                norm_flag = (hdr["channels"], hdr["sample_width_bytes"], hdr["sample_rate"]) == (1, 2, SAMPLE_RATE)
            else:
                res = normalize_wav_file(fp)
                if res["converted"]:
                    converted_count += 1
                orig_ch = prev.get("original_channels", res["original_channels"])
                orig_sw = prev.get("original_sample_width_bytes", res["original_sample_width_bytes"])
                orig_sr = prev.get("original_sample_rate", res["original_sample_rate"])
                norm_flag = True

            mic_guess = prev.get("mic") or ("headset" if cond.lower() == "headset" else "builtin" if cond.lower() in ("normal", "negative", "negative_samples") else "unknown")
            entry: dict[str, Any] = {
                "path": rel,
                "label": prev.get("label") or label,
                "condition": prev.get("condition") or cond,
                "mic": mic_guess,
                "source": prev.get("source") or "real",
                "original_channels": int(orig_ch),
                "original_sample_width_bytes": int(orig_sw),
                "original_sample_rate": int(orig_sr),
                "sample_rate": SAMPLE_RATE if norm_flag else int(orig_sr),
                "channels": 1 if norm_flag else int(orig_ch),
                "normalized": bool(norm_flag),
            }
            if prev.get("split") in ("dev", "test"):
                entry["split"] = prev["split"]
            discovered.append(entry)

    # Stratified deterministic ~70/30 split for any clips lacking an assigned split
    rng = random.Random(stored_seed)
    by_stratum: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in discovered:
        by_stratum[(item["label"], item["condition"])].append(item)

    dev_count = 0
    test_count = 0
    for (_, _), group in sorted(by_stratum.items()):
        unassigned = [g for g in group if "split" not in g]
        if unassigned:
            indices = list(range(len(unassigned)))
            rng.shuffle(indices)
            n_dev = max(1, int(round(len(unassigned) * dev_ratio))) if len(unassigned) > 1 else 1
            n_dev = min(n_dev, len(unassigned) - (1 if len(unassigned) >= 2 else 0))
            dev_idx_set = set(indices[:n_dev])
            for idx, item in enumerate(unassigned):
                item["split"] = "dev" if idx in dev_idx_set else "test"
        for item in group:
            if item["split"] == "dev":
                dev_count += 1
            else:
                test_count += 1

    manifest = {
        "split_seed": stored_seed,
        "dev_ratio": dev_ratio,
        "target_format": {"channels": 1, "sample_width_bytes": 2, "sample_rate": SAMPLE_RATE},
        "clips": discovered,
    }
    if not dry_run:
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    return {
        "total_clips": len(discovered),
        "converted_clips": converted_count,
        "dev_clips": dev_count,
        "test_clips": test_count,
        "split_seed": stored_seed,
        "manifest_path": str(manifest_path),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Normalize wake_eval WAV clips to 16 kHz mono PCM16 and lock dev/test split.")
    parser.add_argument("--dir", default=str(ROOT_DIR / "wake_eval"))
    parser.add_argument("--seed", type=int, default=DEFAULT_SPLIT_SEED)
    parser.add_argument("--dev-ratio", type=float, default=0.70)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    summary = normalize_dataset(Path(args.dir), seed=args.seed, dev_ratio=args.dev_ratio, dry_run=args.dry_run)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
