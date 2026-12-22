"""Phase 11.1 benchmark: 10 scripted PC tasks measuring instant-grammar speedup."""
from __future__ import annotations

from dataclasses import dataclass
import sys
from pathlib import Path
import time

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from assistant.instant import match_instant

SCRIPTED_TASKS: tuple[str, ...] = (
    "copy karo",
    "paste karo",
    "save file",
    "select all",
    "close tab",
    "switch window",
    "redo",
    "find karo",
    "full screen karo",
    "cut that",
)

# Simulated Tier-2 planner baseline cost per task when instant grammar misses
_T2_STEPS = 2
_T2_FRAMES = 1
_T2_TOKENS = 650
_T2_TTFA_MS = 1400.0


@dataclass(frozen=True)
class TaskMetric:
    prompt: str
    tier: str
    ttfa_ms: float
    steps: int
    frames: int
    tokens: int


def run_benchmark() -> tuple[list[TaskMetric], dict[str, float]]:
    results: list[TaskMetric] = []
    for prompt in SCRIPTED_TASKS:
        t0 = time.perf_counter()
        hit = match_instant(prompt, platform="pc")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if hit is not None:
            results.append(TaskMetric(prompt, "T1_instant", round(elapsed_ms, 3), 1, 0, 0))
        else:
            results.append(TaskMetric(prompt, "T2_planner", _T2_TTFA_MS, _T2_STEPS, _T2_FRAMES, _T2_TOKENS))

    t1_hits = sum(1 for r in results if r.tier == "T1_instant")
    summary = {
        "tasks": len(results),
        "t1_hits": t1_hits,
        "avg_ttfa_ms": round(sum(r.ttfa_ms for r in results) / len(results), 3),
        "total_steps": sum(r.steps for r in results),
        "total_frames": sum(r.frames for r in results),
        "total_tokens": sum(r.tokens for r in results),
        "baseline_avg_ttfa_ms": _T2_TTFA_MS,
        "baseline_total_steps": len(results) * _T2_STEPS,
        "baseline_total_frames": len(results) * _T2_FRAMES,
        "baseline_total_tokens": len(results) * _T2_TOKENS,
    }
    return results, summary


def main() -> int:
    rows, summary = run_benchmark()
    print("| Task | Tier | TTFA (ms) | Steps | Frames | Tokens |")
    print("|---|---:|---:|---:|---:|---:|")
    for r in rows:
        print(f"| {r.prompt} | {r.tier} | {r.ttfa_ms:.3f} | {r.steps} | {r.frames} | {r.tokens} |")
    print(f"\nT1 hits: {summary['t1_hits']}/{summary['tasks']} | "
          f"avg TTFA: {summary['avg_ttfa_ms']:.3f} ms (baseline {summary['baseline_avg_ttfa_ms']:.1f} ms) | "
          f"tokens: {summary['total_tokens']} (baseline {summary['baseline_total_tokens']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
