"""Structured per-task latency instrumentation & median reporting by tier (Section 15)."""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
import statistics
import threading
from typing import Any

# Section 15 SHOULD targets in milliseconds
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
    """Thread-safe bounded recorder reporting medians per tier against Section 15 targets."""

    def __init__(self, *, max_samples: int = 200) -> None:
        self._lock = threading.Lock()
        self._samples: deque[LatencySample] = deque(maxlen=max(10, int(max_samples)))

    def record(self, sample: LatencySample) -> LatencySample:
        with self._lock:
            self._samples.append(sample)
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

    def format_summary(self) -> str:
        meds = self.median_by_tier()
        if not meds:
            return "Latency medians: no completed tasks recorded yet."
        parts = []
        for tier, info in meds.items():
            ok_tag = "OK" if info["within_target"] else "SLOW"
            parts.append(
                f"{tier}: n={info['count']} first_action_med={info['median_first_action_ms']}ms "
                f"(target <={info['target_ms']}ms [{ok_tag}]), total_med={info['median_total_ms']}ms"
            )
        return "\n".join(parts)
