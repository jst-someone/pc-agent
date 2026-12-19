"""30-minute real-microphone (or injectable AudioSource) wake-word soak test runner (Stage A #5).

Usage:
  python tools/wake_soak.py --minutes 30 --engine sapi --phrase "hey onyx"
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import sys
import time
from typing import Any, Callable

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.config import DEFAULT_WAKE_PHRASE
from assistant.voice.audio import AudioSource, SoundDeviceSource
from assistant.voice.wake import FakeWakeEngine, OpenWakeWordEngine, WakeEngine, WindowsSpeechWakeEngine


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "wake_phrase": self.wake_phrase,
            "duration_s": round(self.duration_s, 2),
            "chunks_processed": self.chunks_processed,
            "bytes_processed": self.bytes_processed,
            "triggers": self.triggers,
            "triggers_per_hour": round(self.triggers_per_hour, 3),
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
        return (
            f"### Wake Soak Report — `{self.engine}` ({self.wake_phrase!r})\n"
            f"- **Duration:** `{self.duration_s:.1f}s` (`{self.chunks_processed}` chunks, `{self.bytes_processed}` bytes)\n"
            f"- **Triggers:** `{self.triggers}` (`{self.triggers_per_hour:.2f}` / hour)\n"
            f"- **RSS memory:** {rss_line}\n"
            f"- **Errors:** `{len(self.errors)}`\n"
        )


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
    input_device: str | None = None,
    clock: Callable[[], float] | None = None,
    pump_chunks: Callable[[AudioSource, Callable[[], float], float], None] | None = None,
) -> SoakReport:
    """Runs continuous local audio -> wake engine processing for `duration_s` and returns memory/trigger stats."""
    clk = clock or time.monotonic
    src = audio_source or SoundDeviceSource(input_device=input_device)
    if wake_engine is not None:
        eng = wake_engine
    elif engine_name == "sapi":
        eng = WindowsSpeechWakeEngine(wake_phrase=wake_phrase, sensitivity=sensitivity, clock=clk)
    elif engine_name == "openwakeword":
        eng = OpenWakeWordEngine(wake_phrase=wake_phrase, sensitivity=sensitivity, clock=clk)
    elif engine_name == "fake":
        eng = FakeWakeEngine(sensitivity=sensitivity, clock=clk)
    else:
        raise ValueError(f"Unknown soak engine: {engine_name!r}")

    q: queue.Queue[bytes] = queue.Queue(maxsize=0 if pump_chunks is not None else 256)
    triggers = [0]
    errors: list[str] = []

    def _on_chunk(chunk: bytes) -> None:
        try:
            q.put_nowait(chunk)
        except queue.Full:
            errors.append("audio_queue_overflow")

    def _on_wake(_score: float) -> None:
        triggers[0] += 1

    rss_start = _current_rss_mb()
    t0 = float(clk())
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
        try:
            eng.stop()
        except Exception:
            pass

    elapsed = max(0.001, float(clk()) - t0)
    rss_end = _current_rss_mb()
    rss_delta = round(rss_end - rss_start, 2) if (rss_start is not None and rss_end is not None) else None
    t_hr = triggers[0] / (elapsed / 3600.0)
    return SoakReport(
        engine=engine_name,
        wake_phrase=wake_phrase,
        duration_s=elapsed,
        chunks_processed=chunks,
        bytes_processed=total_bytes,
        triggers=triggers[0],
        triggers_per_hour=t_hr,
        rss_start_mb=rss_start,
        rss_end_mb=rss_end,
        rss_delta_mb=rss_delta,
        errors=errors,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="30-minute real-microphone wake soak test.")
    parser.add_argument("--minutes", type=float, default=30.0)
    parser.add_argument("--duration-s", type=float, default=None, help="Optional override duration in seconds.")
    parser.add_argument("--engine", default="sapi", choices=("sapi", "openwakeword", "fake"))
    parser.add_argument("--phrase", default=DEFAULT_WAKE_PHRASE)
    parser.add_argument("--sensitivity", type=float, default=0.5)
    parser.add_argument("--input-device", default="")
    parser.add_argument("--out-json", default="")
    args = parser.parse_args(argv)

    dur_s = max(1.0, float(args.duration_s)) if args.duration_s is not None else max(1.0, float(args.minutes) * 60.0)
    rep = run_wake_soak(
        duration_s=dur_s,
        engine_name=args.engine,
        wake_phrase=args.phrase,
        sensitivity=args.sensitivity,
        input_device=args.input_device or None,
    )
    print(rep.format_markdown())
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep.to_dict(), indent=2), encoding="utf-8")
    return 0 if not rep.errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
