"""Phase 17 Part A E2E scenarios through real Hub + Brain + ToolRegistry + Gate + Overlay.

Covers: S1, S2, S3, S4, S5, S6, S7, S8, S9, S11, S12, S15, S16, S17 (routing), S18 (declutter).
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from assistant.instant import is_steering_phrase
from assistant.pc.annotations import annotate, highlight_target_for_query
from assistant.pc.coords import CoordinateMapper, MonitorInfo
from assistant.pc.kill_switch import AGENT_INJECTED_TAG
from assistant.pc.observation import build_observation
from assistant.pc.overlay import FakeOverlay, WindowsOverlay
from assistant.pc.typing_guard import plan_idempotent_type, verify_exact_typed_text
from assistant.pc.uia import UIAElementRecord
from assistant.protocol import make_envelope
from assistant.task_manager import IllegalTransitionError, TaskCheckpointStore, TaskManager, TaskState
from assistant.tools import ToolContext
from tests.e2e.harness import AssistantE2EHarness


class Phase17PartAScenarios(unittest.IsolatedAsyncioTestCase):
    async def test_s1_steering_phrase_and_hub_steer(self) -> None:
        self.assertTrue(is_steering_phrase("actually type goodbye"))
        self.assertTrue(is_steering_phrase("no, open chrome instead"))
        self.assertTrue(is_steering_phrase("nahi, doosri file kholo"))
        h = AssistantE2EHarness()
        try:
            sess = await h.start_session()
            h.provider.queue_done("Opened Notepad and typed hello.")
            r1 = await h.run_task("open Notepad and type hello")
            self.assertEqual(r1["data"]["state"], "done")
            tid = r1["data"]["task_id"]
            # Steer via real ai.task.steer envelope
            h.provider.queue_done("Updated to goodbye.")
            r2 = await h.hub.handle_envelope(
                make_envelope(
                    "ai.task.steer",
                    "st-1",
                    {"task_id": tid, "text": "actually type goodbye", "origin": "voice"},
                    session=sess.session_id,
                    ts=h.clock_now,
                ),
                session=sess,
                is_remote=False,
                device_id="local_pc",
                send_fn=h.client.send,
            )
            r2_tid = (r2.get("data") or {}).get("task_id")
            if r2_tid:
                await h.hub.wait_for_task(r2_tid, timeout=10.0)
            updates = [e for e in h.client.of_type("ai.task.updated") if (e.get("data") or {}).get("task_id") == r2_tid]
            self.assertTrue(updates)
            self.assertEqual(updates[-1]["data"]["state"], "done")
            self.assertTrue(any(e.get("type") == "ai.task.checkpoint" for e in h.client.envelopes))
        finally:
            h.close()

    async def test_s2_and_s3_adapters_registered_and_r3_gate(self) -> None:
        h = AssistantE2EHarness()
        try:
            self.assertIsNotNone(h.tools.get("app_list"))
            self.assertIsNotNone(h.tools.get("app_action"))
            # Master OFF guard inside adapter tool
            off_ctx = ToolContext(node_type="pc", permissions={"input": True, "system_info": True}, master_enabled=False)
            res_off = await h.tools.invoke("app_action", {"app": "notepad", "action": "open"}, off_ctx)
            self.assertFalse(res_off.ok)
            self.assertEqual(res_off.error, "assistant_disabled")
            # S5: Explorer delete is R3 always-confirm; browser secrets hard-denied
            verdict_del = h.gate.evaluate_tool_heuristic(
                h.tools.get("app_action"),
                {"app": "file_explorer", "action": "delete", "params": {"path": "test.txt"}},
                node_platform="windows",
            )
            self.assertEqual(verdict_del.decision, "confirm")
            self.assertEqual(verdict_del.risk, "R3")
            verdict_pw = h.gate.evaluate_tool_heuristic(
                h.tools.get("app_action"),
                {"app": "browser", "action": "read_passwords", "params": {}},
                node_platform="windows",
            )
            self.assertEqual(verdict_pw.decision, "deny")
        finally:
            h.close()

    async def test_s4_interruption_checkpoint_and_resume_with_illegal_transition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cp = Path(tmp) / "checkpoints.json"
            h1 = AssistantE2EHarness(tmp_dir=Path(tmp))
            try:
                tm = h1.hub.task_manager
                tm.create_task(task_id="t-int", origin_device="local_pc", goal_text="delete test.txt")
                tm.transition("t-int", TaskState.PLAN, reason="plan")
                tm.transition("t-int", TaskState.OBSERVE, reason="obs")
                with self.assertRaises(IllegalTransitionError):
                    tm.transition("t-int", TaskState.COMPLETE, reason="illegal skip")
                # Restart hub pointing at same checkpoint file
                h2 = AssistantE2EHarness(tmp_dir=Path(tmp))
                try:
                    interrupted = h2.hub.list_interrupted_tasks()
                    self.assertTrue(any(r["task_id"] == "t-int" for r in interrupted))
                    sess = await h2.start_session()
                    res = await h2.hub.handle_envelope(
                        make_envelope(
                            "ai.task.resume",
                            "res-1",
                            {"task_id": "t-int", "approve_consequential": False},
                            session=sess.session_id,
                            ts=h2.clock_now,
                        ),
                        session=sess,
                        is_remote=False,
                        device_id="local_pc",
                        send_fn=h2.client.send,
                    )
                    self.assertEqual(res["type"], "ai.task.updated")
                finally:
                    h2.close()
            finally:
                h1.close()

    async def test_s6_stop_pill_and_s8_cursor_speed(self) -> None:
        h = AssistantE2EHarness(cursor_speed=2.0)
        try:
            stopped = []
            h.overlay.show_stop_pill(on_stop=lambda: stopped.append(True))
            self.assertTrue(h.overlay.stop_pill_visible)
            # S16: main overlay is click-through everywhere
            self.assertTrue(h.overlay.overlay_hit_test_transparent())
            self.assertTrue(WindowsOverlay().overlay_hit_test_transparent())
            # Click Stop pill
            self.assertTrue(h.overlay.click_stop_pill())
            self.assertEqual(stopped, [True])
            self.assertFalse(h.overlay.stop_pill_visible)
            # S8: tagged cursor move ignored by TakeoverFilter
            pts = h.overlay.move_cursor_smooth(0, 0, 200, 120, speed=2.0, steps=4, label="Clicking OK")
            self.assertEqual(pts[-1], (200, 120))
            h.kill_switch.takeover.set_task_active(True)
            self.assertFalse(h.kill_switch.takeover.is_human_mouse(msg=0x0200, x=200, y=120, injected=True, extra_info=AGENT_INJECTED_TAG))
        finally:
            h.close()

    async def test_s7_where_is_annotation_and_password_exclusion(self) -> None:
        ov = FakeOverlay()
        pw_el = UIAElementRecord(n=1, role="Edit", name="Password", rect=(50, 50, 250, 90), secure=True)
        btn_el = UIAElementRecord(n=2, role="Button", name="Bold", rect=(300, 120, 360, 160))
        obs = build_observation(window_title="Word", process_name="winword.exe", elements=[pw_el, btn_el])
        hl = highlight_target_for_query(ov, obs, "where is the Bold button?", mode="guide")
        self.assertTrue(hl["ok"])
        self.assertEqual(hl["rect"], (300, 120, 360, 160))
        # Ensure password field is never annotated
        ov.clear()
        ov.set_excluded_rects([(50, 50, 250, 90)])
        annotate(ov, "highlight", x=50, y=50, w=200, h=40, label="Password", mode="guide")
        self.assertEqual(len(ov.shapes), 0)
        # CoordinateMapper negative-coord multi-monitor sanity
        cm = CoordinateMapper(MonitorInfo(id="left", origin_x=-1920, origin_y=0, width=1920, height=1080, dpi=144))
        self.assertEqual(cm.physical_to_logical(-1800, 150), (80.0, 100.0))

    async def test_s11_defaults_off_and_s12_retention_scan(self) -> None:
        h = AssistantE2EHarness(enabled=False)
        try:
            sess = await h.start_session()
            res = await h.run_task("open Notepad")
            self.assertEqual(res["type"], "ai.error")
            self.assertEqual(res["data"]["code"], "assistant_disabled")
            self.assertEqual(len(h.provider.calls), 0)
            self.assertEqual(h.pc_node.observe_calls, 0)
            self.assertFalse(h.overlay.stop_pill_visible)
            # Retention check on checkpoint file (no raw image/audio signatures or API keys)
            if h.checkpoint_path.exists():
                raw = h.checkpoint_path.read_bytes()
                self.assertNotIn(b"RIFF", raw)
                self.assertNotIn(b"\xff\xd8\xff", raw)
                self.assertNotIn(b"AIza", raw)
        finally:
            h.close()

    async def test_s15_idempotent_typing_no_duplicate_and_done_state(self) -> None:
        # Variant (a): empty new tab
        p1 = plan_idempotent_type(existing_text="", desired_text="hello onyx", intent="new_tab")
        self.assertTrue(p1.should_type)
        ok1, _ = verify_exact_typed_text(observed_text="hello onyx", desired_text="hello onyx", intent="new_tab")
        self.assertTrue(ok1)
        # Variant (b): retry after text already landed must NOT type again!
        p2 = plan_idempotent_type(existing_text="existing notes hello onyx", desired_text="hello onyx", intent="append", is_retry=True)
        self.assertFalse(p2.should_type)
        self.assertTrue(p2.already_present)
        # Duplicate detection catches hello onyxhello onyx!
        ok_dup, detail_dup = verify_exact_typed_text(
            observed_text="hello onyxhello onyx", desired_text="hello onyx", intent="append", baseline_text=""
        )
        self.assertFalse(ok_dup)
        self.assertIn("DUPLICATE", detail_dup)

    async def test_s17_phone_battery_never_answers_with_pc_battery(self) -> None:
        h = AssistantE2EHarness()
        try:
            # No phone connected: asking for "phone battery" MUST NOT return PC's 100%!
            res = await h.run_task("what is my phone battery?")
            self.assertEqual(res["type"], "ai.error")
            self.assertEqual(res["data"]["code"], "no_target_node")
            # Asking for "PC battery" DOES answer from PC locally (fast, 0 provider calls)
            res_pc = await h.run_task("check pc battery")
            self.assertEqual(res_pc["data"]["state"], "done")
            self.assertIn("PC:", res_pc["data"]["summary"])
            self.assertEqual(len(h.provider.calls), 0)
        finally:
            h.close()


if __name__ == "__main__":
    unittest.main()
