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
