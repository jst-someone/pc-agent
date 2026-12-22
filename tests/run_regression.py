"""Regression suite runner covering Phase 1 (frozen) and cumulative completed milestones."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

REGRESSION_MODULES = [
    # Phase 1 frozen tests (PIN privacy, shared OTP corpus, layout/DPI regressions)
    "tests.test_tray",
    "tests.test_pairing_and_permissions",
    "tests.test_group_a_ui",
    "tests.test_gate_and_instant",
    "tests.test_group_b_overlay_and_switch",
    # Phase 2A master-switch defaults & OFF guards
    "tests.test_phase2_master_switch",
    # Phase 2B AI Control & Drive mode mismatch surfacing
    "tests.test_phase2_permission_mismatch",
    # Phase 3.1 Wake phrase unification, no silent fallback & WAV eval harness
    "tests.test_phase3_wake_harness",
    # Phase 3.2 PC wake doctor, onboarding wizard, wake->capture latency & soak
    "tests.test_phase3_pc_onboarding",
    # Phase 3 Step 0 trustworthy measurement, normalization, splits & retention
    "tests.test_phase3_wake_step0",
    # Autostart deduplication & single-instance mutex
    "tests.test_autostart_and_single_instance",
    # Phase 4.1 DPI scaling, WM_DPICHANGED, responsive wrap & auto-sized dialogs
    "tests.test_phase4_scaling_and_dialogs",
    # Phase 4.2 UI-thread safety, ui_call marshaller, watchdog & off-thread work
    "tests.test_phase4_ui_threading",
    # Phase 4.3 WCAG AA contrast, focus/keyboard UX & modular AssistantPage
    "tests.test_phase4_accessibility_and_assistant_ui",
    # Phase 4.4 UI snapshot bounds matrix & scripted voice-task stall gate
    "tests.test_phase4_snapshots_and_acceptance",
    # Phase 6 continuous session, follow-up window, ai.task.steer & barge-in
    "tests.test_phase6_session_and_steering",
    # Phase 7 explicit task lifecycle state machine, checkpoints & recovery
    "tests.test_phase7_task_manager",
    # Phase 8 visual agent engine (observation, coords, OCR, verifier, locator, scenarios)
    "tests.test_phase8_visual_engine",
    # Phase 9 application integration adapters (L1 -> L2 -> L3)
    "tests.test_phase9_adapters",
    # Phase 10 assistant cursor, annotations, and Android overlay
    "tests.test_phase10_cursor_annotations",
    # Phase 11 instant-grammar speedup, benchmark, configurable limits & live flag
    "tests.test_phase11_speed_and_limits",
    # Phase 12 remote agent authority, one-time approvals, resync & preview policy
    "tests.test_phase12_remote_agent",
    # Phase 13 safety parity (confirmations, Stop < 500ms, TakeoverFilter, retention)
    "tests.test_phase13_safety_parity",
    # Phase 14 feature matrix generation & in-app self-test
    "tests.test_phase14_matrix_and_selftest",
    # Phase 16 platform abstraction (Windows / macOS / Linux-X11)
    "tests.test_phase16_platform",
    # Live QA 2026-12-22 P0/P1 regressions
    "tests.test_qa_live_fixes",
    # Phase 17 Part A E2E scenarios through real Hub + Brain + ToolRegistry + Gate + Overlay
    "tests.e2e.test_part_a_scenarios",
    # Phase 17 Part B E2E scenarios (RemoteTaskAuthority, Devices defaults, speed, phone-vs-PC routing)
    "tests.e2e.test_part_b_scenarios",
]


def main() -> int:
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite()
    for mod_name in REGRESSION_MODULES:
        suite.addTests(loader.loadTestsFromName(mod_name))
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
