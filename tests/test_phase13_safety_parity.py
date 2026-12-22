"""Phase 13: Safety parity tests (confirmation, Stop < 500ms, TakeoverFilter, retention, cross-phase guards)."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import time
import unittest

from assistant.audit import AuditLogger
from assistant.doctor import check_takeover_diagnostics
from assistant.pc.adapters import FileExplorerAdapter, VSCodeAdapter
from assistant.pc.kill_switch import AGENT_INJECTED_TAG, FakeKillSwitchMonitor
from assistant.pc.observation import OcrBlock, build_observation
from assistant.pc.overlay import FakeOverlay
from assistant.pc.uia import UIAElementRecord
from assistant.remote_agent import RemoteTaskAuthority
from assistant.task_manager import ErrorClass, StepRecord, TaskCheckpointStore, TaskLifecycleRecord


class TestPhase13SafetyParity(unittest.TestCase):
    def test_13_1_adapters_cannot_bypass_confirmation(self) -> None:
        explorer = FileExplorerAdapter(l1_fn=lambda a, p: (True, "should not run", {}))
        res_del = explorer.execute("delete", {"path": "important.txt"}, confirm_granted=False)
        self.assertFalse(res_del.ok)
        self.assertEqual(res_del.error, "confirmation_required")

        vscode = VSCodeAdapter(l1_fn=lambda a, p: (True, "should not run", {}))
        res_term = vscode.execute("run_terminal", {"command": "rm -rf /"}, confirm_granted=False)
        self.assertFalse(res_term.ok)
        self.assertEqual(res_term.error, "confirmation_required")

    def test_13_2_stop_paths_under_500ms_and_clear_overlay(self) -> None:
        overlay = FakeOverlay()
        overlay.highlight(100, 100, 80, 40, "Target")
        stopped: list[str] = []

        def _on_stop(reason: str) -> None:
            overlay.stop()
            stopped.append(reason)

        ks = FakeKillSwitchMonitor(window_s=1.0)
        ks.start(
            on_escape_twice=lambda: _on_stop("esc_twice"),
            on_user_takeover=lambda: _on_stop("user_takeover"),
        )
        ks.set_task_active(True)

        # Esc x2
        t0 = time.monotonic()
        ks.inject_escape(1.0)
        self.assertTrue(ks.inject_escape(1.2))
        self.assertLess((time.monotonic() - t0) * 1000.0, 500.0)
        self.assertEqual(overlay.shapes, [])
        self.assertEqual(stopped[-1], "esc_twice")

        # Real-mouse takeover (agent-tagged move ignored)
        overlay.highlight(120, 120, 60, 40, "Btn")
        self.assertFalse(ks.inject_mouse(0x0200, 300, 300, injected=True, extra_info=AGENT_INJECTED_TAG))
        self.assertFalse(ks.inject_mouse(0x0200, 100, 100, injected=False, extra_info=0))
        self.assertTrue(ks.inject_mouse(0x0200, 200, 200, injected=False, extra_info=0))
        self.assertEqual(overlay.shapes, [])
        self.assertEqual(stopped[-1], "user_takeover")

        # Remote Stop < 500ms
        auth = RemoteTaskAuthority()
        auth.start_task("t-stop", "Test", device_id="phone-1", has_ai_control=True)
        stop_res = auth.stop_task(reason="user_stop", has_ai_control=True)
        self.assertTrue(stop_res["ok"])
        self.assertLess(stop_res["stop_ms"], 500.0)

    def test_13_3_doctor_reports_takeover_filter_ready(self) -> None:
        checks = check_takeover_diagnostics()
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0].name, "takeover_filter")
        self.assertTrue(checks[0].ok, checks[0].detail)

    def test_13_4_retention_audit_no_raw_media_secrets_or_otps(self) -> None:
        jpeg_sig = b"\xff\xd8\xff\xe0" + b"\x00" * 64
        riff_sig = b"RIFF\x24\x00\x00\x00WAVEfmt "
        obs = build_observation(
            window_title="Bank Login OTP 482910",
            process_name="browser.exe",
            elements=[
                UIAElementRecord(1, "Edit", "Password", (10, 10, 100, 30), secure=True),
                UIAElementRecord(2, "Text", "Code is 771122", (10, 40, 150, 60)),
            ],
            element_values={1: "TopSecretPwd!"},
            ocr_blocks=[OcrBlock("Your OTP is 339944", (10, 70, 200, 90))],
            frame_bytes=jpeg_sig,
        )
        summary_str = json.dumps(obs.summary_dict())
        for forbidden in ("482910", "771122", "339944", "TopSecretPwd!", "\\xff\\xd8", "RIFF"):
            self.assertNotIn(forbidden, summary_str)

        with tempfile.TemporaryDirectory() as tmp:
            audit_path = Path(tmp) / "audit.jsonl"
            logger = AuditLogger(path=audit_path, api_key="AIzaFakeKeyValue1234567890")
            logger.log(
                "tool_call",
                detail={
                    "frame_jpeg": jpeg_sig,
                    "audio_pcm16": riff_sig,
                    "password": "my_password",
                    "note": "OTP 556677 and AIzaFakeKeyValue1234567890",
                },
            )
            text = audit_path.read_text(encoding="utf-8")
            self.assertNotIn("my_password", text)
            self.assertNotIn("556677", text)
            self.assertNotIn("AIzaFakeKeyValue1234567890", text)
            self.assertNotIn("RIFF", text)
            self.assertIn("omitted", text)

            # Checkpoint store omits raw media & OTP
            store = TaskCheckpointStore(Path(tmp) / "tasks.json")
            rec = TaskLifecycleRecord(
                task_id="t-ret",
                origin_device="pc",
                goal_text="Login OTP 445566",
                steps=[StepRecord(0, "Delete file", risk_tier="R3", idempotent=False)],
            )
            store.save_all({"t-ret": rec})
            raw_tasks = (Path(tmp) / "tasks.json").read_text(encoding="utf-8")
            self.assertNotIn("445566", raw_tasks)

    def test_13_5_destructive_never_auto_retries_and_no_approval_replay(self) -> None:
        from assistant.task_manager import TaskManager, TaskState

        mgr = TaskManager()
        rec = mgr.create_task(
            task_id="t-d",
            origin_device="pc",
            goal_text="Delete temp",
            steps=[StepRecord(0, "Delete old archive", risk_tier="R3", idempotent=False)],
        )
        mgr.transition("t-d", TaskState.PLAN)
        mgr.transition("t-d", TaskState.OBSERVE)
        decision = mgr.record_error_and_decide_recovery("t-d", 0, "file locked")
        self.assertNotEqual(decision.action, "retry")
        self.assertEqual(rec.state, TaskState.WAITING_FOR_USER)

        auth = RemoteTaskAuthority()
        auth.start_task("t-a", "Run command", device_id="phone-1", has_ai_control=True)
        apr = auth.request_approval(
            task_id="t-a", step_id="s1", what="Run", where="VS Code", risk="R3", device_id="phone-1"
        )
        self.assertTrue(
            auth.submit_approval(
                approval_id=apr.approval_id, task_id="t-a", step_id="s1",
                approved=True, device_id="phone-1", has_ai_control=True,
            )["ok"]
        )
        replay = auth.submit_approval(
            approval_id=apr.approval_id, task_id="t-a", step_id="s1",
            approved=True, device_id="phone-1", has_ai_control=True,
        )
        self.assertEqual(replay["error"], "approval_replayed")


if __name__ == "__main__":
    unittest.main()
