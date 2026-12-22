"""Phase 12 tests: PC authority, one-time approvals, replay/stale/timeout, concurrent reject, resync."""
from __future__ import annotations

import unittest

from assistant.remote_agent import RemoteTaskAuthority


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class TestPhase12RemoteAgent(unittest.TestCase):
    def test_concurrent_task_rejected_and_ai_control_enforced(self) -> None:
        auth = RemoteTaskAuthority()
        no_perm = auth.start_task("t1", "Open VS Code", device_id="phone-1", has_ai_control=False)
        self.assertFalse(no_perm["ok"])
        self.assertEqual(no_perm["error"], "ai_control_not_granted")

        r1 = auth.start_task("t1", "Open VS Code", device_id="phone-1", has_ai_control=True, msg_id="m1")
        self.assertTrue(r1["ok"])
        # Duplicate message ignored
        dup = auth.start_task("t1", "Open VS Code", device_id="phone-1", has_ai_control=True, msg_id="m1")
        self.assertFalse(dup["ok"])
        self.assertEqual(dup["error"], "duplicate_message")
        # Second concurrent task rejected clearly
        r2 = auth.start_task("t2", "Other task", device_id="phone-1", has_ai_control=True, msg_id="m2")
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"], "pc_busy_active_task")

    def test_approval_one_time_stale_wrong_device_and_timeout(self) -> None:
        clock = _FakeClock()
        auth = RemoteTaskAuthority(clock_fn=clock)
        auth.start_task(
            "t-vs",
            "Open my project in VS Code and run the application",
            device_id="phone-1",
            has_ai_control=True,
            initial_steps=[{"id": "s1", "title": "Open VS Code"}, {"id": "s2", "title": "Run app"}],
        )
        req = auth.request_approval(
            task_id="t-vs",
            step_id="s2",
            what="Run terminal command",
            where="VS Code",
            risk="R3",
            device_id="phone-1",
            timeout_s=30.0,
        )
        # Wrong device rejected
        wd = auth.submit_approval(
            approval_id=req.approval_id, task_id="t-vs", step_id="s2",
            approved=True, device_id="phone-2", has_ai_control=True,
        )
        self.assertEqual(wd["error"], "approval_wrong_device")

        # Stale step rejected
        stale = auth.submit_approval(
            approval_id=req.approval_id, task_id="t-vs", step_id="s1",
            approved=True, device_id="phone-1", has_ai_control=True,
        )
        self.assertEqual(stale["error"], "approval_stale_step")

        # First valid approval succeeds
        ok = auth.submit_approval(
            approval_id=req.approval_id, task_id="t-vs", step_id="s2",
            approved=True, device_id="phone-1", has_ai_control=True,
        )
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["decision"], "approved")

        # Replay rejected
        replay = auth.submit_approval(
            approval_id=req.approval_id, task_id="t-vs", step_id="s2",
            approved=True, device_id="phone-1", has_ai_control=True,
        )
        self.assertEqual(replay["error"], "approval_replayed")

        # Timeout stops task safely
        req2 = auth.request_approval(
            task_id="t-vs", step_id="s3", what="Delete temp", where="Explorer",
            risk="R3", device_id="phone-1", timeout_s=10.0,
        )
        clock.advance(15.0)
        to = auth.submit_approval(
            approval_id=req2.approval_id, task_id="t-vs", step_id="s3",
            approved=True, device_id="phone-1", has_ai_control=True,
        )
        self.assertEqual(to["error"], "approval_timeout")
        self.assertEqual(auth.active_task_id, "")
        self.assertEqual(auth.pc_state, "idle")

    def test_steering_pause_resume_resync_stop_and_preview_default_off(self) -> None:
        auth = RemoteTaskAuthority()
        # Preview is OFF by default
        self.assertFalse(auth.preview_policy.is_allowed("phone-1"))
        self.assertEqual(auth.preview_policy.build_preview_envelope("phone-1", b"thumb")["error"], "preview_disabled")

        auth.preview_policy.set_allowed("phone-1", True)
        prev = auth.preview_policy.build_preview_envelope("phone-1", b"redacted-bytes")
        self.assertTrue(prev["ok"] and prev["flag_secure"] and not prev["persist"])

        auth.start_task("t-1", "Build app", device_id="phone-1", has_ai_control=True)
        self.assertTrue(auth.pause_task(has_ai_control=True)["paused"])
        self.assertFalse(auth.resume_task(has_ai_control=True)["paused"])
        self.assertTrue(auth.steer_task("use debug mode", has_ai_control=True, msg_id="s-1")["ok"])
        self.assertEqual(auth.steer_task("use debug mode", has_ai_control=True, msg_id="s-1")["error"], "duplicate_message")

        resync = auth.build_resync_snapshot()
        self.assertEqual(resync["active_task_id"], "t-1")
        self.assertEqual(resync["status"]["state"], "busy")

        stop_res = auth.stop_task(reason="user_stop", has_ai_control=True)
        self.assertTrue(stop_res["ok"])
        self.assertLess(stop_res["stop_ms"], 500.0)
        self.assertEqual(auth.active_task_id, "")


if __name__ == "__main__":
    unittest.main()
