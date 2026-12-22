"""Phase 11 tests: expanded instant grammar, benchmark table, configurable limits, and use_live default."""
from __future__ import annotations

import unittest

from assistant.brain import (
    MAX_TASK_DURATION_S_CEILING,
    MAX_TASK_STEPS_CEILING,
    resolve_task_limits,
)
from assistant.config import AssistantSettings, GeminiSettings
from assistant.instant import match_instant
from tools.phase11_bench import run_benchmark


class TestPhase11SpeedAndLimits(unittest.TestCase):
    def test_expanded_instant_grammar_en_hi_hinglish(self) -> None:
        cases = {
            "redo": "ctrl+y",
            "copy karo": "ctrl+c",
            "paste karo": "ctrl+v",
            "cut that": "ctrl+x",
            "select all": "ctrl+a",
            "save file": "ctrl+s",
            "find karo": "ctrl+f",
            "close tab": "ctrl+w",
            "switch window": "alt+tab",
            "full screen karo": "f11",
        }
        for phrase, expected_key in cases.items():
            hit = match_instant(phrase, platform="pc")
            self.assertIsNotNone(hit, f"Expected instant match for '{phrase}'")
            self.assertIn(expected_key, hit.lines[0])

    def test_benchmark_10_tasks_all_t1_zero_tokens(self) -> None:
        rows, summary = run_benchmark()
        self.assertEqual(len(rows), 10)
        self.assertEqual(summary["t1_hits"], 10)
        self.assertEqual(summary["total_frames"], 0)
        self.assertEqual(summary["total_tokens"], 0)
        self.assertLess(summary["avg_ttfa_ms"], summary["baseline_avg_ttfa_ms"])

    def test_configurable_limits_clamped_within_ceilings(self) -> None:
        self.assertEqual(AssistantSettings().max_task_steps, 25)
        self.assertEqual(AssistantSettings().max_task_duration_s, 300.0)
        self.assertEqual(resolve_task_limits(10, 60.0), (10, 60.0))
        self.assertEqual(resolve_task_limits(999, 9999.0), (MAX_TASK_STEPS_CEILING, MAX_TASK_DURATION_S_CEILING))
        self.assertEqual(resolve_task_limits(0, 1.0), (1, 10.0))

    def test_use_live_defaults_false(self) -> None:
        self.assertFalse(GeminiSettings().use_live)


if __name__ == "__main__":
    unittest.main()
