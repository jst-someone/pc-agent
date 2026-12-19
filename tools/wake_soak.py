"""30-minute real-microphone (or injectable AudioSource) wake-word soak test runner (Stage A #5 + Step 0).

Usage:
  python tools/wake_soak.py --minutes 30 --engine sapi --phrase "hey onyx" --voiceprint none
"""
from __future__ import annotations

import argparse
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import sys
import time
from typing import Any, Callable
import wave

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.config import DEFAULT_WAKE_PHRASE
from assistant.voice.audio import AudioSource, SAMPLE_RATE, SoundDeviceSource
from assistant.voice.voiceprint import VoicePrintStore
from assistant.voice.wake import FakeWakeEngine, OpenWakeWordEngine, WakeEngine, WindowsSpeechWakeEngine

DEBUG_TRIGGER_RETENTION_DAYS = 7
DEBUG_RING_SECONDS = 3.0
DEBUG_RING_MAX_BYTES = int(SAMPLE_RATE * 2 * DEBUG_RING_SECONDS)
UTTERANCE_COLLAPSE_WINDOW_S = 2.0


def collapse_utterance_timestamps(timestamps: list[float], window_s: float = UTTERANCE_COLLAPSE_WINDOW_S) -> list[float]:
    out: list[float] = []
    for ts in sorted(float(t) for t in timestamps):
        if not out or (ts - out[-1]) > window_s:
            out.append(ts)
    return out


def cleanup_expired_debug_triggers(trigger_dir: Path, *, max_age_days: float = DEBUG_TRIGGER_RETENTION_DAYS, now_epoch: float | None = None) -> int:
    """Deletes debug trigger WAV files older than `max_age_days` inside `trigger_dir`."""
    if not trigger_dir.is_dir():
        return 0
    cutoff = (time.time() if now_epoch is None else float(now_epoch)) - float(max_age_days) * 86400.0
    removed = 0
    for fp in trigger_dir.glob("DEBUG_ONLY_trigger_*.wav"):
        try:
            if fp.stat().st_mtime < cutoff:
                fp.unlink()
                removed += 1
        except Exception:
            pass
    return removed


def _write_pcm16_wav(path: Path, pcm16: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)


@dataclass
class SoakReport:
    engine: str
    wake_phrase: str
    duration_s: float
    chunks_processed: int
    bytes_processed: int
    triggers: int
    triggers_per_hour: float
    rss_start_mb: float | None
    rss_end_mb: float | None
    rss_delta_mb: float | None
    errors: list[str]
    utterance_triggers: int = 0
    utterance_triggers_per_hour: float = 0.0
    engine_config: dict[str, Any] = field(default_factory=dict)
    trigger_events: list[dict[str, Any]] = field(default_factory=list)
    by_path: dict[str, int] = field(default_factory=dict)
    by_mark: dict[str, int] = field(default_factory=dict)
    candidates_dropped: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "wake_phrase": self.wake_phrase,
            "duration_s": round(self.duration_s, 2),
            "chunks_processed": self.chunks_processed,
            "bytes_processed": self.bytes_processed,
            "triggers": self.triggers,
            "triggers_per_hour": round(self.triggers_per_hour, 3),
            "utterance_triggers": self.utterance_triggers,
            "utterance_triggers_per_hour": round(self.utterance_triggers_per_hour, 3),
            "engine_config": self.engine_config,
            "by_path": self.by_path,
            "by_mark": self.by_mark,
            "candidates_dropped": self.candidates_dropped,
            "trigger_events": self.trigger_events,
            "rss_start_mb": self.rss_start_mb,
            "rss_end_mb": self.rss_end_mb,
            "rss_delta_mb": self.rss_delta_mb,
            "errors": list(self.errors),
        }

    def format_markdown(self) -> str:
        rss_line = (
            f"{self.rss_start_mb:.1f} MB -> {self.rss_end_mb:.1f} MB (delta {self.rss_delta_mb:+.1f} MB)"
            if self.rss_start_mb is not None and self.rss_end_mb is not None and self.rss_delta_mb is not None
            else "unavailable"
        )
        cfg = self.engine_config or {}
        cfg_line = (
            f"voiceprint={'ON' if cfg.get('voiceprint_enabled') else 'OFF'} "
            f"(samples={cfg.get('voiceprint_samples', 0)}, thresh={cfg.get('voiceprint_threshold')}), "
            f"cooldown={cfg.get('cooldown_s', '?')}s, "
            f"_eval_marks={cfg.get('eval_marks', '?')}, "
            f"sensitivity={cfg.get('sensitivity', '?')}, "
            f"variants={cfg.get('phrase_variants', [])}"
        )
        lines = [
            f"### Wake Soak Report — `{self.engine}` ({self.wake_phrase!r})",
            f"- **Engine config:** {cfg_line}",
            f"- **Duration:** `{self.duration_s:.1f}s` (`{self.chunks_processed}` chunks, `{self.bytes_processed}` bytes)",
            f"- **Raw triggers:** `{self.triggers}` (`{self.triggers_per_hour:.2f}` / hour)",
            f"- **Utterance-level FAs (2s collapse):** `{self.utterance_triggers}` (`{self.utterance_triggers_per_hour:.2f}` / hour)",
            f"- **Trigger breakdown:** path={self.by_path}, mark={self.by_mark}, dropped_candidates={self.candidates_dropped}",
            f"- **RSS memory:** {rss_line}",
            f"- **Errors:** `{len(self.errors)}`",
        ]
        return "\n".join(lines) + "\n"


def _current_rss_mb() -> float | None:
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            h = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024 * 1024), 2)
        except Exception:
            pass
    try:
        import psutil  # type: ignore

        return round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 2)
    except Exception:
        return None


def run_wake_soak(
    *,
    duration_s: float = 1800.0,
    audio_source: AudioSource | None = None,
    wake_engine: WakeEngine | None = None,
    engine_name: str = "sapi",
    wake_phrase: str = DEFAULT_WAKE_PHRASE,
    sensitivity: float = 0.5,
    cooldown_s: float = 2.0,
    voiceprint_mode: str = "none",
    input_device: str | None = None,
    save_triggers_dir: Path | None = None,
    clock: Callable[[], float] | None = None,
    pump_chunks: Callable[[AudioSource, Callable[[], float], float], None] | None = None,
) -> SoakReport:
    """Runs continuous local audio -> wake engine processing for `duration_s` and returns memory/trigger stats."""
    clk = clock or time.monotonic
    src = audio_source or SoundDeviceSource(input_device=input_device)

    ring_lock = None
    import threading

    ring_lock = threading.Lock()
    audio_ring: deque[bytes] = deque()
    ring_bytes = [0]

    trigger_events: list[dict[str, Any]] = []
    triggers = [0]
    errors: list[str] = []

    if save_triggers_dir is not None:
        save_triggers_dir.mkdir(parents=True, exist_ok=True)
        cleanup_expired_debug_triggers(save_triggers_dir)
        readme_dbg = save_triggers_dir / "README_DEBUG_AUDIO.txt"
        if not readme_dbg.exists():
            readme_dbg.write_text(
                "OPT-IN LOCAL DEBUG AUDIO ONLY (--save-triggers).\n"
                "3-second WAV clips saved here for wake trigger diagnosis.\n"
                "Files matching DEBUG_ONLY_trigger_*.wav are automatically deleted after 7 days.\n",
                encoding="utf-8",
            )

    t0_ref = [float(clk())]

    def _on_trigger_detail(ev: dict[str, Any]) -> None:
        elapsed_s = float(ev.get("ts", clk())) - t0_ref[0]
        rec_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        idx = len(trigger_events) + 1
        wav_name = ""
        if save_triggers_dir is not None:
            with ring_lock:
                pcm3s = b"".join(audio_ring)[-DEBUG_RING_MAX_BYTES:]
            ts_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            wav_name = f"DEBUG_ONLY_trigger_{idx:04d}_{ts_tag}.wav"
            _write_pcm16_wav(save_triggers_dir / wav_name, pcm3s, SAMPLE_RATE)

        rec = {
            "index": idx,
            "time": rec_ts,
            "elapsed_s": round(elapsed_s, 2),
            "path": ev.get("path", engine_name),
            "score": round(float(ev.get("score", 0.0)), 4),
            "text": str(ev.get("text", "")),
            "grammar": str(ev.get("grammar", "")),
            "mark": str(ev.get("mark", "unknown")),
            "wav": wav_name,
        }
        trigger_events.append(rec)
        if save_triggers_dir is not None:
            line = (
                f"{rec['time']} elapsed={rec['elapsed_s']:.2f}s path={rec['path']} "
                f"score={rec['score']:.3f} text={rec['text']!r} mark={rec['mark']} wav={wav_name}"
            )
            print(f"[SOAK TRIGGER] {line}", flush=True)
            with (save_triggers_dir / "triggers.log").open("a", encoding="utf-8") as lf:
                lf.write(line + "\n")

    if wake_engine is not None:
        eng = wake_engine
    elif engine_name == "sapi":
        vp_store = (
            VoicePrintStore(threshold=max(0.64, 0.80 - float(sensitivity) * 0.14))
            if voiceprint_mode == "profile"
            else None
        )
        eng = WindowsSpeechWakeEngine(
            wake_phrase=wake_phrase,
            sensitivity=sensitivity,
            cooldown_s=cooldown_s,
            clock=clk,
            voiceprint_store=vp_store,
            on_trigger_detail=_on_trigger_detail,
        )
    elif engine_name == "openwakeword":
        eng = OpenWakeWordEngine(wake_phrase=wake_phrase, sensitivity=sensitivity, cooldown_s=cooldown_s, clock=clk)
    elif engine_name == "fake":
        eng = FakeWakeEngine(sensitivity=sensitivity, cooldown_s=cooldown_s, clock=clk)
    else:
        raise ValueError(f"Unknown soak engine: {engine_name!r}")

    q: queue.Queue[bytes] = queue.Queue(maxsize=0 if pump_chunks is not None else 256)

    def _on_chunk(chunk: bytes) -> None:
        if save_triggers_dir is not None:
            with ring_lock:
                audio_ring.append(chunk)
                ring_bytes[0] += len(chunk)
                while ring_bytes[0] > DEBUG_RING_MAX_BYTES and audio_ring:
                    old = audio_ring.popleft()
                    ring_bytes[0] -= len(old)
        try:
            q.put_nowait(chunk)
        except queue.Full:
            errors.append("audio_queue_overflow")

    def _on_wake(score: float) -> None:
        triggers[0] += 1
        # If non-WindowsSpeechWakeEngine (e.g. FakeWakeEngine), still synthesize detail record cleanly
        if len(trigger_events) < triggers[0]:
            _on_trigger_detail({"ts": float(clk()), "path": engine_name, "score": score, "text": "", "mark": "unknown"})

    rss_start = _current_rss_mb()
    t0 = float(clk())
    t0_ref[0] = t0
    deadline = t0 + max(0.05, float(duration_s))
    chunks = 0
    total_bytes = 0

    eng.start(_on_wake)
    src.start(_on_chunk)
    try:
        if pump_chunks is not None:
            pump_chunks(src, clk, deadline)
        while float(clk()) < deadline or not q.empty():
            try:
                timeout_s = 0.05 if pump_chunks is None else 0.0
                chunk = q.get(timeout=timeout_s) if timeout_s > 0 else q.get_nowait()
                chunks += 1
                total_bytes += len(chunk)
                eng.process_chunk(chunk)
            except queue.Empty:
                if pump_chunks is not None and float(clk()) >= deadline:
                    break
            except Exception as exc:
                errors.append(str(exc))
    except KeyboardInterrupt:
        pass
    finally:
        try:
            src.stop()
        except Exception:
            pass
        drain_fn = getattr(eng, "drain", None)
        if callable(drain_fn):
            try:
                drain_fn(10.0)
            except Exception as exc:
                errors.append(str(exc))
        cfg_fn = getattr(eng, "config_summary", None)
        eng_cfg = cfg_fn() if callable(cfg_fn) else {
            "engine": engine_name,
            "wake_phrase": wake_phrase,
            "sensitivity": sensitivity,
            "cooldown_s": cooldown_s,
            "voiceprint_enabled": False,
        }
        dropped = int(getattr(eng, "candidates_dropped", 0))
        try:
            eng.stop()
        except Exception:
            pass
        if save_triggers_dir is not None:
            cleanup_expired_debug_triggers(save_triggers_dir)

    elapsed = max(0.001, float(clk()) - t0)
    rss_end = _current_rss_mb()
    rss_delta = round(rss_end - rss_start, 2) if (rss_start is not None and rss_end is not None) else None
    t_hr = triggers[0] / (elapsed / 3600.0)
    utt_ts = collapse_utterance_timestamps([float(e["elapsed_s"]) for e in trigger_events], UTTERANCE_COLLAPSE_WINDOW_S)
    utt_count = len(utt_ts) if trigger_events else triggers[0]
    utt_hr = utt_count / (elapsed / 3600.0)
    by_path = dict(Counter(str(e.get("path", engine_name)) for e in trigger_events))
    by_mark = dict(Counter(str(e.get("mark", "unknown")) for e in trigger_events))

    return SoakReport(
        engine=engine_name,
        wake_phrase=wake_phrase,
        duration_s=elapsed,
        chunks_processed=chunks,
        bytes_processed=total_bytes,
        triggers=triggers[0],
        triggers_per_hour=t_hr,
        utterance_triggers=utt_count,
        utterance_triggers_per_hour=utt_hr,
        engine_config=eng_cfg,
        trigger_events=trigger_events,
        by_path=by_path,
        by_mark=by_mark,
        candidates_dropped=dropped,
        rss_start_mb=rss_start,
        rss_end_mb=rss_end,
        rss_delta_mb=rss_delta,
        errors=errors,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Real-microphone wake soak test.")
    parser.add_argument("--minutes", type=float, default=30.0)
    parser.add_argument("--duration-s", type=float, default=None, help="Optional override duration in seconds.")
    parser.add_argument("--engine", default="sapi", choices=("sapi", "openwakeword", "fake"))
    parser.add_argument("--phrase", default=DEFAULT_WAKE_PHRASE)
    parser.add_argument("--sensitivity", type=float, default=0.5)
    parser.add_argument("--cooldown", type=float, default=2.0)
    parser.add_argument("--voiceprint", default="none", choices=("none", "profile"), help="Explicitly disable or enable VoicePrintStore")
    parser.add_argument("--input-device", default="")
    parser.add_argument("--save-triggers", default="", help="Optional opt-in directory for 3s trigger debug WAVs (auto-deleted after 7 days)")
    parser.add_argument("--out-json", default="")
    args = parser.parse_args(argv)

    dur_s = max(1.0, float(args.duration_s)) if args.duration_s is not None else max(1.0, float(args.minutes) * 60.0)
    save_dir = Path(args.save_triggers) if str(args.save_triggers or "").strip() else None
    rep = run_wake_soak(
        duration_s=dur_s,
        engine_name=args.engine,
        wake_phrase=args.phrase,
        sensitivity=args.sensitivity,
        cooldown_s=args.cooldown,
        voiceprint_mode=args.voiceprint,
        input_device=args.input_device or None,
        save_triggers_dir=save_dir,
    )
    print(rep.format_markdown())
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep.to_dict(), indent=2), encoding="utf-8")
    return 0 if not rep.errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
