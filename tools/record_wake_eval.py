"""Interactive 16 kHz mono PCM16 WAV recorder for [OWNER] Stage A wake evaluation (`wake_eval/`)."""

from __future__ import annotations

import argparse
import json
import sys
import time
import wave
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.voice.audio import SAMPLE_RATE, _resolve_sd_input_index, list_input_devices


def _write_pcm16_wav(path: Path, pcm: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)


def _update_manifest(eval_dir: Path, entry: dict) -> None:
    mf = eval_dir / "manifest.json"
    data = {"clips": []}
    if mf.exists():
        try:
            loaded = json.loads(mf.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("clips"), list):
                data = loaded
        except Exception:
            pass
    clips = [c for c in data["clips"] if isinstance(c, dict) and c.get("path") != entry["path"]]
    clips.append(entry)
    data["clips"] = clips
    mf.write_text(json.dumps(data, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record real WAV clips into wake_eval/ for Stage A evaluation.")
    parser.add_argument("--list-mics", action="store_true", help="List available input devices and exit.")
    parser.add_argument("--label", choices=("positive", "negative"), default="positive")
    parser.add_argument("--condition", default="quiet_1m", help="Condition subfolder (e.g. quiet_1m, tv_speech, fan_noise)")
    parser.add_argument("--mic", default="builtin", help="Mic label stored in manifest.json (e.g. builtin, headset, external)")
    parser.add_argument("--input-device", default="", help="Sounddevice input device index or substring")
    parser.add_argument("--count", type=int, default=5, help="Number of clips to record in this batch")
    parser.add_argument("--seconds", type=float, default=2.2, help="Clip length in seconds")
    parser.add_argument("--dir", default=str(ROOT_DIR / "wake_eval"))
    args = parser.parse_args(argv)

    if args.list_mics:
        for d in list_input_devices():
            tag = " [DEFAULT]" if d.get("default") else ""
            print(f"{d['index']}: {d['name']}{tag}")
        return 0

    import numpy as np
    import sounddevice as sd

    eval_dir = Path(args.dir)
    sub = "positives" if args.label == "positive" else "negatives"
    out_dir = eval_dir / sub / args.condition
    out_dir.mkdir(parents=True, exist_ok=True)
    dev_idx = _resolve_sd_input_index(sd, args.input_device)
    frames = max(int(SAMPLE_RATE * 0.5), int(round(SAMPLE_RATE * float(args.seconds))))
    existing = sorted(out_dir.glob("*.wav"))
    start_idx = len(existing) + 1

    print(f"Recording {args.count} {args.label} clip(s) [{args.seconds:.1f}s each] -> {out_dir}")
    for i in range(args.count):
        num = start_idx + i
        fname = f"clip_{num:03d}.wav"
        fpath = out_dir / fname
        input(f"\n[{i + 1}/{args.count}] Press Enter to record {fname} ({args.label}, {args.condition})...")
        for s in (2, 1):
            print(f"  {s}...")
            time.sleep(0.45)
        print("  RECORDING NOW!")
        rec = sd.rec(frames, samplerate=SAMPLE_RATE, channels=1, dtype="int16", device=dev_idx)
        sd.wait()
        pcm = np.asarray(rec, dtype=np.int16).tobytes()
        _write_pcm16_wav(fpath, pcm, SAMPLE_RATE)
        rel = f"{sub}/{args.condition}/{fname}"
        _update_manifest(
            eval_dir,
            {
                "path": rel,
                "label": args.label,
                "condition": args.condition,
                "mic": args.mic,
                "source": "real",
            },
        )
        print(f"  Saved {rel}")
    print("\nDone. Run evaluation with:\n  python tools\\wake_eval.py --engine sapi --dir wake_eval --out-md docs\\WAKE_EVAL.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
