"""30-minute real-microphone (or injectable AudioSource) wake-word soak test runner (Stage A #5).

Usage:
  python tools/wake_soak.py --minutes 30 --engine sapi --phrase "hey onyx"
"""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Any, Callable
import wave

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.config import DEFAULT_WAKE_PHRASE
from assistant.voice.audio import AudioSource, SoundDeviceSource
from assistant.voice.wake import FakeWakeEngine, OpenWakeWordEngine, WakeEngine, WindowsSpeechWakeEngine
from assistant.voice.wake_tuning import WakeTuning

TRIGGER_AUDIO_KEEP_DAYS = 7
TRIGGER_AUDIO_SECONDS = 3.0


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
    profile: str = ""
    engine_config: dict[str, Any] = field(default_factory=dict)
    engine_stats: dict[str, Any] = field(default_factory=dict)
    trigger_events: list[dict[str, Any]] = field(default_factory=list)
    saved_audio: list[str] = field(default_factory=list)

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
            "profile": self.profile,
            "engine_config": self.engine_config,
            "engine_stats": self.engine_stats,
            "trigger_events": self.trigger_events,
            "saved_audio": self.saved_audio,
        }

    def format_markdown(self) -> str:
        rss_line = (
            f"{self.rss_start_mb:.1f} MB -> {self.rss_end_mb:.1f} MB (delta {self.rss_delta_mb:+.1f} MB)"
            if self.rss_start_mb is not None and self.rss_end_mb is not None and self.rss_delta_mb is not None
            else "unavailable"
        )
        out = (
            f"### Wake Soak Report — `{self.engine}` ({self.wake_phrase!r})\n"
            f"- **Duration:** `{self.duration_s:.1f}s` (`{self.chunks_processed}` chunks, `{self.bytes_processed}` bytes)\n"
            f"- **Triggers:** `{self.triggers}` (`{self.triggers_per_hour:.2f}` / hour)\n"
            f"- **RSS memory:** {rss_line}\n"
            f"- **Errors:** `{len(self.errors)}`\n"
        )
        if self.profile:
            out += f"- **Profile:** `{self.profile}`\n"
        if self.engine_config:
            out += f"- **Engine config:** `{json.dumps(self.engine_config, sort_keys=True)}`\n"
        if self.engine_stats:
            out += f"- **Engine stats:** `{json.dumps(self.engine_stats, sort_keys=True)}`\n"
        for ev in self.trigger_events[:30]:
            out += (
                f"  - t+{ev.get('t', 0):.1f}s path={ev.get('path')} conf={ev.get('confidence')} "
                f"grammar={ev.get('grammar')} text={ev.get('text')!r}\n"
            )
        if self.saved_audio:
            out += (
                f"- **Debug audio:** {len(self.saved_audio)} clip(s) saved LOCALLY (auto-deleted after "
                f"{TRIGGER_AUDIO_KEEP_DAYS} days): {', '.join(self.saved_audio[:5])}\n"
            )
        return out


def _purge_old_trigger_audio(folder: Path, keep_days: int = TRIGGER_AUDIO_KEEP_DAYS) -> int:
    """Deletes DEBUG_trigger_*.wav older than `keep_days`; returns how many were removed."""
    removed = 0
    cutoff = time.time() - keep_days * 86400
    try:
        for fp in list(folder.glob("DEBUG_ONLY_trigger_*.wav")) + list(folder.glob("DEBUG_trigger_*.wav")):
            try:
                if fp.stat().st_mtime < cutoff:
                    fp.unlink()
                    removed += 1
            except Exception:
                pass
    except Exception:
        pass
    return removed


def _write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(pcm)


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
    profile: str = "strict",
    voiceprint_mode: str = "",
    tuning: WakeTuning | None = None,
    save_triggers_dir: Path | str | None = None,
    triggers_log: Path | str | None = None,
) -> SoakReport:
    """Runs continuous local audio -> wake engine processing for `duration_s` and returns memory/trigger stats."""
    clk = clock or time.monotonic
    src = audio_source or SoundDeviceSource(input_device=input_device)
    if wake_engine is not None:
        eng = wake_engine
    elif engine_name == "sapi":
        tun = tuning or WakeTuning.from_settings(profile, voiceprint_mode)
        eng = WindowsSpeechWakeEngine(wake_phrase=wake_phrase, sensitivity=sensitivity, clock=clk, tuning=tun)
    elif engine_name == "openwakeword":
        eng = OpenWakeWordEngine(wake_phrase=wake_phrase, sensitivity=sensitivity, clock=clk)
    elif engine_name == "fake":
        eng = FakeWakeEngine(sensitivity=sensitivity, clock=clk)
    else:
        raise ValueError(f"Unknown soak engine: {engine_name!r}")

    q: queue.Queue[bytes] = queue.Queue(maxsize=0 if pump_chunks is not None else 256)
    triggers = [0]
    errors: list[str] = []
    trigger_events: list[dict[str, Any]] = []
    saved_audio: list[str] = []
    audio_lock = threading.Lock()
    recent: deque[bytes] = deque(maxlen=max(1, int(TRIGGER_AUDIO_SECONDS / 0.08)))
    save_dir = Path(save_triggers_dir) if save_triggers_dir else None
    log_path = Path(triggers_log) if triggers_log else None
    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)
        _purge_old_trigger_audio(save_dir)
        (save_dir / "README_DEBUG_AUDIO.txt").write_text(
            "DEBUG ONLY wake-trigger audio. Saved locally, never uploaded, auto-deleted after "
            f"{TRIGGER_AUDIO_KEEP_DAYS} days.\n", encoding="utf-8")
        if log_path is None:
            log_path = save_dir / "triggers.log"
        log_path.touch(exist_ok=True)
        print(
            f"[wake_soak] DEBUG AUDIO ENABLED: the last {TRIGGER_AUDIO_SECONDS:.0f} s before every trigger is saved "
            f"LOCALLY in {save_dir} and deleted after {TRIGGER_AUDIO_KEEP_DAYS} days. It is never uploaded.",
            file=sys.stderr,
        )
    t_start = [float(clk())]

    def _on_trigger_info(info: dict[str, Any], _cand_pcm: bytes) -> None:
        ev = dict(info)
        ev["t"] = round(float(clk()) - t_start[0], 2)
        if not ev.get("features"):
            ev.pop("features", None)
        trigger_events.append(ev)
        if save_dir is not None:
            with audio_lock:
                pcm = b"".join(recent)
            if pcm:
                name = f"DEBUG_ONLY_trigger_{len(trigger_events):03d}_{time.strftime('%Y%m%d_%H%M%S')}.wav"
                try:
                    _write_wav(save_dir / name, pcm)
                    saved_audio.append(name)
                    ev["audio"] = name
                except Exception as exc:  # pragma: no cover - disk errors
                    errors.append(f"save_trigger_audio: {exc}")
        if log_path is not None:
            try:
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(ev, sort_keys=True) + "\n")
            except Exception as exc:  # pragma: no cover
                errors.append(f"triggers_log: {exc}")

    set_sink = getattr(eng, "set_debug_sink", None)
    if callable(set_sink):
        set_sink(_on_trigger_info)

    def _on_chunk(chunk: bytes) -> None:
        try:
            q.put_nowait(chunk)
        except queue.Full:
            errors.append("audio_queue_overflow")

    def _on_wake(_score: float) -> None:
        triggers[0] += 1
        if save_dir is not None and len(saved_audio) < triggers[0]:
            with audio_lock:
                pcm = b"".join(recent)
            if pcm:
                name = f"DEBUG_ONLY_trigger_{triggers[0]:03d}_{time.strftime('%Y%m%d_%H%M%S')}.wav"
                try:
                    _write_wav(save_dir / name, pcm)
                    saved_audio.append(name)
                except Exception as exc:
                    errors.append(f"save_trigger_audio: {exc}")

    rss_start = _current_rss_mb()
    t0 = float(clk())
    t_start[0] = t0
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
                if save_dir is not None:
                    with audio_lock:
                        recent.append(chunk)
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
        engine_config: dict[str, Any] = {}
        engine_stats: dict[str, Any] = {}
        try:
            if callable(getattr(eng, "describe", None)):
                engine_config = dict(eng.describe())  # type: ignore[attr-defined]
            if callable(getattr(eng, "stats", None)):
                engine_stats = dict(eng.stats())  # type: ignore[attr-defined]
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
        profile=(tuning.name if tuning is not None else profile) if engine_name == "sapi" else "",
        engine_config=engine_config,
        engine_stats=engine_stats,
        trigger_events=trigger_events,
        saved_audio=saved_audio,
    )


def main(argv: list[str] | None = None) -> int:
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="30-minute real-microphone wake soak test.")
    parser.add_argument("--minutes", type=float, default=30.0)
    parser.add_argument("--duration-s", type=float, default=None, help="Optional override duration in seconds.")
    parser.add_argument("--engine", default="sapi", choices=("sapi", "openwakeword", "fake"))
    parser.add_argument("--phrase", default=DEFAULT_WAKE_PHRASE)
    parser.add_argument("--sensitivity", type=float, default=0.5)
    parser.add_argument("--input-device", default="")
    parser.add_argument("--out-json", default="")
    parser.add_argument("--profile", default="strict", choices=("legacy", "strict", "commands"), help="Wake tuning preset (sapi engine).")
    parser.add_argument("--voiceprint-mode", default="", choices=("", "off", "veto", "bypass"), help="Override the preset's voiceprint mode (default: preset; strict = off).")
    parser.add_argument(
        "--save-triggers",
        default="",
        help="OFF by default. Folder for DEBUG audio: the last 4 s before every trigger, saved locally only and auto-deleted after 7 days.",
    )
    parser.add_argument("--triggers-log", default="", help="Append one JSON line per trigger (time, path, confidence, recognised text).")
    args = parser.parse_args(argv)

    dur_s = max(1.0, float(args.duration_s)) if args.duration_s is not None else max(1.0, float(args.minutes) * 60.0)
    rep = run_wake_soak(
        duration_s=dur_s,
        engine_name=args.engine,
        wake_phrase=args.phrase,
        sensitivity=args.sensitivity,
        input_device=args.input_device or None,
        profile=args.profile,
        voiceprint_mode=args.voiceprint_mode,
        save_triggers_dir=args.save_triggers or None,
        triggers_log=args.triggers_log or None,
    )
    print(rep.format_markdown())
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep.to_dict(), indent=2), encoding="utf-8")
    return 0 if not rep.errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
