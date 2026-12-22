"""Phase 7 tests: TaskManager state machine, checkpoint persistence, resume, error recovery, and 20-step report."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

PC_AGENT_DIR = Path(__file__).resolve().parent.parent
if str(PC_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(PC_AGENT_DIR))

from assistant.protocol import validate_envelope
from assistant.task_manager import (
    ErrorClass,
    IllegalTransitionError,
    StepRecord,
    TaskCheckpointStore,
    TaskManager,
    TaskState,
    classify_error,
    is_destructive_or_non_idempotent,
)


class Phase7TaskManagerTests(unittest.TestCase):
    def test_legal_and_illegal_transitions(self):
        tm = TaskManager()
        tm.create_task(task_id="t1", origin_device="pc", goal_text="Open Notepad")

        # Cannot act before observing or jump directly to complete from understand
        with self.assertRaises(IllegalTransitionError):
            tm.transition("t1", TaskState.ACT)
        with self.assertRaises(IllegalTransitionError):
            tm.transition("t1", TaskState.COMPLETE)

        tm.transition("t1", TaskState.PLAN)
        tm.transition("t1", TaskState.OBSERVE)
        tm.transition("t1", TaskState.ACT)
        # Cannot complete without passing through VERIFY
        with self.assertRaises(IllegalTransitionError):
            tm.transition("t1", TaskState.COMPLETE)

        tm.transition("t1", TaskState.VERIFY)
        tm.transition("t1", TaskState.COMPLETE)

        # Terminal states reject all further transitions
        with self.assertRaises(IllegalTransitionError):
            tm.transition("t1", TaskState.OBSERVE)

    def test_checkpoint_redaction_restart_interrupted_and_safe_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            ckpt_path = Path(tmp) / "tasks.json"
            store = TaskCheckpointStore(ckpt_path)
            tm = TaskManager(store=store)
            tm.create_task(
                task_id="t-restart",
                origin_device="phone-1",
                goal_text="Login with otp 482910 token=SECRET123",
                steps=[
                    StepRecord(step_index=0, action="Open browser", status="pending", risk_tier="R0", idempotent=True),
                    StepRecord(step_index=1, action="Delete temp file", status="pending", risk_tier="R2", idempotent=False),
                ],
            )
            tm.transition("t-restart", TaskState.PLAN)
            tm.transition("t-restart", TaskState.OBSERVE)
            tm.checkpoint_step("t-restart", 0, status="done", verification_result="Browser opened otp 991122")

            raw_text = ckpt_path.read_text(encoding="utf-8")
            self.assertNotIn("482910", raw_text)
            self.assertNotIn("SECRET123", raw_text)
            self.assertNotIn("991122", raw_text)

            # Simulate app restart: interrupted task appears as PAUSED with interrupted=True
            tm2 = TaskManager(store=TaskCheckpointStore(ckpt_path))
            interrupted = tm2.interrupted_tasks()
            self.assertEqual(len(interrupted), 1)
            self.assertEqual(interrupted[0].task_id, "t-restart")
            self.assertIn("Interrupted", interrupted[0].pause_reason)

            # Next step is destructive/R2 -> resume NEVER auto-resumes it without approval
            res1 = tm2.prepare_resume("t-restart", approve_consequential=False)
            self.assertEqual(res1.state, TaskState.WAITING_FOR_APPROVAL)

            # With explicit approval -> resumes into OBSERVE (re-observe first!)
            res2 = tm2.prepare_resume("t-restart", approve_consequential=True)
            self.assertEqual(res2.state, TaskState.OBSERVE)

    def test_scripted_error_classification_and_recovery_scenarios(self):
        # 1. Element not found -> replan up to 3 times, then fail
        tm = TaskManager()
        tm.create_task(
            task_id="t-el",
            origin_device="pc",
            goal_text="Click Save",
            steps=[StepRecord(step_index=0, action="Click Save", risk_tier="R1", idempotent=True)],
        )
        tm.transition("t-el", TaskState.PLAN)
        tm.transition("t-el", TaskState.OBSERVE)
        for _ in range(3):
            dec = tm.record_error_and_decide_recovery("t-el", 0, "element not found: Save button")
            self.assertEqual(dec.error_class, ErrorClass.ELEMENT_NOT_FOUND)
            self.assertEqual(dec.action, "replan")
            tm.transition("t-el", TaskState.OBSERVE)
        dec_stop = tm.record_error_and_decide_recovery("t-el", 0, "element not found: Save button")
        self.assertEqual(dec_stop.action, "stop")
        self.assertEqual(dec_stop.target_state, TaskState.FAILED)

        # 2. Unexpected dialog -> replan (cap 2), then ask_user
        tm.create_task(task_id="t-dlg", origin_device="pc", goal_text="Open settings")
        tm.transition("t-dlg", TaskState.PLAN)
        tm.transition("t-dlg", TaskState.OBSERVE)
        for _ in range(2):
            dec = tm.record_error_and_decide_recovery("t-dlg", 0, "unexpected dialog popup")
            self.assertEqual(dec.action, "replan")
            tm.transition("t-dlg", TaskState.OBSERVE)
        dec_ask = tm.record_error_and_decide_recovery("t-dlg", 0, "unexpected dialog popup")
        self.assertEqual(dec_ask.action, "ask_user")
        self.assertEqual(dec_ask.target_state, TaskState.WAITING_FOR_USER)

        # 3. Disconnect mid-step -> pause & wait for reconnect
        tm.create_task(task_id="t-dc", origin_device="phone", goal_text="Check phone")
        tm.transition("t-dc", TaskState.PLAN)
        tm.transition("t-dc", TaskState.OBSERVE)
        dec_dc = tm.record_error_and_decide_recovery("t-dc", 0, "connection lost: websocket closed")
        self.assertEqual(dec_dc.action, "pause")
        self.assertEqual(tm.get("t-dc").state, TaskState.PAUSED)

        # 4. User takeover -> pause & offer resume
        tm.create_task(task_id="t-to", origin_device="pc", goal_text="Move cursor")
        tm.transition("t-to", TaskState.PLAN)
        tm.transition("t-to", TaskState.OBSERVE)
        dec_to = tm.record_error_and_decide_recovery("t-to", 0, "user moved mouse takeover")
        self.assertEqual(dec_to.action, "pause")
        self.assertEqual(tm.get("t-to").state, TaskState.PAUSED)

        # 5. Destructive step failing -> NEVER auto-retry
        tm.create_task(
            task_id="t-del",
            origin_device="pc",
            goal_text="Delete old file",
            steps=[StepRecord(step_index=0, action="delete old_report.pdf", risk_tier="R2", idempotent=False)],
        )
        tm.transition("t-del", TaskState.PLAN)
        tm.transition("t-del", TaskState.OBSERVE)
        dec_del = tm.record_error_and_decide_recovery("t-del", 0, "timeout deleting file")
        self.assertEqual(dec_del.error_class, ErrorClass.DESTRUCTIVE_FAILURE)
        self.assertEqual(dec_del.action, "ask_user")
        self.assertEqual(dec_del.target_state, TaskState.WAITING_FOR_USER)

        # 6. Permission denied -> immediate stop
        self.assertEqual(classify_error("ai_control_not_granted"), ErrorClass.PERMISSION_DENIED)
        self.assertTrue(is_destructive_or_non_idempotent("send email"))

    def test_steering_keeps_completed_steps_and_20_step_failure_report(self):
        tm = TaskManager()
        steps = [
            StepRecord(step_index=i, action=f"Read metric {i + 1}", risk_tier="R0", idempotent=True)
            for i in range(20)
        ]
        tm.create_task(task_id="t-20", origin_device="pc", goal_text="Collect 20 metrics", steps=steps)
        tm.transition("t-20", TaskState.PLAN)
        tm.transition("t-20", TaskState.OBSERVE)

        for i in range(11):
            tm.transition("t-20", TaskState.ACT)
            tm.transition("t-20", TaskState.VERIFY)
            tm.checkpoint_step("t-20", i, status="done", verification_result="verified")
            tm.transition("t-20", TaskState.OBSERVE)

        # Inject permission failure at step 12 (index 11)
        dec = tm.record_error_and_decide_recovery("t-20", 11, "permission denied on protected window")
        self.assertEqual(dec.target_state, TaskState.FAILED)
        report = tm.get("t-20").build_report()
        self.assertIn("11 done", report)
        self.assertIn("1 failed", report)
        self.assertIn("8 pending", report)

        # Steering keeps completed steps and marks pending/failed as skipped
        tm.create_task(
            task_id="t-steer",
            origin_device="pc",
            goal_text="Open Notepad and type hello",
            steps=[
                StepRecord(step_index=0, action="Open Notepad", status="done"),
                StepRecord(step_index=1, action="Type hello", status="pending"),
            ],
        )
        tm.transition("t-steer", TaskState.PLAN)
        tm.transition("t-steer", TaskState.OBSERVE)
        tm.steer("t-steer", "actually type goodbye")
        rec = tm.get("t-steer")
        self.assertEqual(rec.state, TaskState.REPLAN)
        self.assertEqual(rec.steps[0].status, "done")
        self.assertEqual(rec.steps[1].status, "skipped")

    def test_phase7_protocol_fixtures_validate(self):
        for name in ("ai.task.checkpoint.json", "ai.task.paused.json", "ai.task.resume.json"):
            env = json.loads((PC_AGENT_DIR / "protocol" / "fixtures" / "valid" / name).read_text(encoding="utf-8"))
            validate_envelope(env)


if __name__ == "__main__":
    unittest.main()
