"""Structured per-task latency instrumentation, Freefall Six-Clocks telemetry & runs/*.jsonl replay."""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import statistics
import threading
import time
from typing import Any

TIER_TARGETS_MS: dict[str, int] = {
    "tier1": 300,
    "tier2": 2500,
    "tier2_fallback": 2500,
    "tier3": 3500,
    "tier4": 5000,
}


@dataclass(frozen=True)
class LatencySample:
    task_id: str
    tier: str
    task_start_ts: float
    done_ts: float
    speech_end_ts: float | None = None
    transcript_ready_ts: float | None = None
    first_action_ts: float | None = None
    wake_to_capture_ms: float | None = None
    observation_ms: float | None = None
    transport_ms: float | None = None
    inference_ms: float | None = None
    dispatch_ms: float | None = None
    app_response_ms: float | None = None
    feedback_ms: float | None = None
    provider: str = ""
    mode: str = ""

    @property
    def stt_ms(self) -> float | None:
        if self.speech_end_ts is None or self.transcript_ready_ts is None:
            return None
        return round(max(0.0, (self.transcript_ready_ts - self.speech_end_ts) * 1000.0), 2)

    @property
    def first_action_ms(self) -> float:
        anchor = self.speech_end_ts if self.speech_end_ts is not None else self.task_start_ts
        end = self.first_action_ts if self.first_action_ts is not None else self.done_ts
        return round(max(0.0, (end - anchor) * 1000.0), 2)

    @property
    def total_ms(self) -> float:
        anchor = self.speech_end_ts if self.speech_end_ts is not None else self.task_start_ts
        return round(max(0.0, (self.done_ts - anchor) * 1000.0), 2)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["stt_ms"] = self.stt_ms
        d["first_action_ms"] = self.first_action_ms
        d["total_ms"] = self.total_ms
        return d


class LatencyRecorder:
    def __init__(self, *, max_samples: int = 200, runs_dir: Path | str | None = None) -> None:
        self._lock = threading.Lock()
        self._samples: deque[LatencySample] = deque(maxlen=max(10, int(max_samples)))
        self._runs_dir = Path(runs_dir) if runs_dir else None

    def record(self, sample: LatencySample) -> LatencySample:
        with self._lock:
            self._samples.append(sample)
        if self._runs_dir is not None:
            try:
                self._runs_dir.mkdir(parents=True, exist_ok=True)
                day_file = self._runs_dir / f"freefall-{time.strftime('%Y%m%d')}.jsonl"
                with day_file.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(sample.to_dict(), ensure_ascii=False) + "\n")
            except Exception:
                pass
        return sample

    def samples(self) -> list[LatencySample]:
        with self._lock:
            return list(self._samples)

    def median_by_tier(self) -> dict[str, dict[str, Any]]:
        grouped: dict[str, list[LatencySample]] = {}
        with self._lock:
            for s in self._samples:
                grouped.setdefault(s.tier or "tier2", []).append(s)
        out: dict[str, dict[str, Any]] = {}
        for tier, items in sorted(grouped.items()):
            first_vals = [x.first_action_ms for x in items]
            total_vals = [x.total_ms for x in items]
            stt_vals = [x.stt_ms for x in items if x.stt_ms is not None]
            wake_cap_vals = [x.wake_to_capture_ms for x in items if x.wake_to_capture_ms is not None]
            med_first = round(statistics.median(first_vals), 2)
            target = TIER_TARGETS_MS.get(tier, 5000)
            out[tier] = {
                "count": len(items),
                "median_first_action_ms": med_first,
                "median_total_ms": round(statistics.median(total_vals), 2),
                "median_stt_ms": round(statistics.median(stt_vals), 2) if stt_vals else None,
                "median_wake_to_capture_ms": round(statistics.median(wake_cap_vals), 2) if wake_cap_vals else None,
                "target_ms": target,
                "within_target": med_first <= target,
            }
        return out

    def format_six_clocks_table(self) -> str:
        items = self.samples()
        if not items:
            return "Six Clocks: no runs recorded yet."
        cols = (
            ("Observation", "observation_ms"),
            ("Transport", "transport_ms"),
            ("Inference", "inference_ms"),
            ("Dispatch", "dispatch_ms"),
            ("App Response", "app_response_ms"),
            ("Feedback", "feedback_ms"),
        )
        lines = ["Freefall Six Clocks (median ms):", "Clock          | Median ms | Count", "---------------+-----------+------"]
        for label, attr in cols:
            vals = [float(getattr(s, attr)) for s in items if getattr(s, attr) is not None]
            med = f"{statistics.median(vals):.1f}" if vals else "-"
            lines.append(f"{label:<14} | {med:>9} | {len(vals):>5}")
        return "\n".join(lines)

    def format_summary(self) -> str:
        meds = self.median_by_tier()
        if not meds:
            return "Latency medians: no completed tasks recorded yet."
        return "\n".join(
            f"{tier}: n={info['count']} first_action_med={info['median_first_action_ms']}ms "
            f"(target <={info['target_ms']}ms [{'OK' if info['within_target'] else 'SLOW'}]), total_med={info['median_total_ms']}ms"
            for tier, info in meds.items()
        )
