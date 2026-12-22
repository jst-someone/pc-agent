"""Phase 14 tests: feature matrix generation and PC self-test runner."""
from __future__ import annotations

import unittest

from assistant.self_test import run_pc_self_test
from tools.generate_feature_matrix import generate_markdown


class TestPhase14MatrixAndSelfTest(unittest.TestCase):
    def test_feature_matrix_covers_pc_adapters_and_android(self) -> None:
        md = generate_markdown()
        self.assertIn("adapter.vscode.run_terminal", md)
        self.assertIn("adapter.file_explorer.delete", md)
        self.assertIn("sms_list / sms_send", md)
        self.assertIn("Paired/Unpaired/Offline", md)

    def test_pc_self_test_all_8_checks_pass(self) -> None:
        steps = run_pc_self_test(mic_level_fn=lambda: 0.25)
        self.assertEqual(len(steps), 8)
        for s in steps:
            self.assertTrue(s.ok, f"Self-test step {s.name} failed: {s.detail}")


if __name__ == "__main__":
    unittest.main()
