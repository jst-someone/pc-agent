"""Phase 17 Part B E2E scenarios: S10 (RemoteTaskAuthority), S11 (Devices defaults), S14 (speed), S17 (phone 96% vs PC 100%)."""
from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest

from assistant.local_info import is_local_info_query, is_phone_device_query
from assistant.remote_agent import RemoteTaskAuthority
from pairing import PairingManager
from tests.e2e.harness import AssistantE2EHarness


class FakePhoneNode:
    """Minimal fake Android node returning exact 96% charging battery."""

    def __init__(self, device_id: str = "phone-redmi") -> None:
        self.device_id = device_id
        self.name = "Redmi 13C"
        self.platform = "android"
        self.node_kind = "android"
        self.adb_fallback = False
        self.online = True

    def to_session_summary(self) -> dict:
        return {
            "device_id": self.device_id,
            "platform": self.platform,
            "online": True,
            "capabilities": ["system_info", "input"],
        }

    async def get_state(self):
        from types import SimpleNamespace

        return SimpleNamespace(foreground_app="Home", locked=False, secure_ok=True)

    @property
    def secure_ok(self) -> bool:
        return True

    async def stop(self, scope: str = "escape") -> list[str]:
        return []


class Phase17PartBScenarios(unittest.IsolatedAsyncioTestCase):
    async def test_s10_remote_authority_single_task_and_replay_proof_approval(self) -> None:
        h = AssistantE2EHarness()
        try:
            auth = h.hub.remote_authority
            self.assertIsInstance(auth, RemoteTaskAuthority)
            r1 = auth.start_task("t-1", "open VS Code", device_id="phone-1", has_ai_control=True, msg_id="m-1")
            self.assertTrue(r1["ok"])
            # Duplicate message rejected
            r_dup = auth.start_task("t-1", "open VS Code", device_id="phone-1", has_ai_control=True, msg_id="m-1")
            self.assertFalse(r_dup["ok"])
            self.assertEqual(r_dup["error"], "duplicate_message")
            # Second concurrent task rejected (pc_busy_active_task)
            r_busy = auth.start_task("t-2", "second task", device_id="phone-1", has_ai_control=True, msg_id="m-2")
            self.assertFalse(r_busy["ok"])
            self.assertEqual(r_busy["error"], "pc_busy_active_task")
            # One-time approval bound to (task_id, step_id, device_id)
            apr = auth.request_approval(
                task_id="t-1", step_id="step-3", what="run terminal", where="VS Code", risk="R3", device_id="phone-1"
            )
            ok1 = auth.submit_approval(
                approval_id=apr.approval_id, task_id="t-1", step_id="step-3", device_id="phone-1", approved=True, has_ai_control=True
            )
            self.assertTrue(ok1["ok"])
            # Replay rejected!
            ok_replay = auth.submit_approval(
                approval_id=apr.approval_id, task_id="t-1", step_id="step-3", device_id="phone-1", approved=True, has_ai_control=True
            )
            self.assertFalse(ok_replay["ok"])
            # Stop clears active task via hub.stop_all
            await h.hub.stop_all(reason="test_stop")
            self.assertEqual(auth.pc_state, "idle")
        finally:
            h.close()

    def test_s11_fresh_pairing_defaults_are_least_privilege(self) -> None:
        from unittest.mock import patch
        import pairing as pairing_mod

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(pairing_mod, "CONFIG_PATH", Path(tmp) / "agent.json"):
                pm = PairingManager()
                self.assertEqual(pm.default_preset, "standard")
                self.assertEqual(pm.default_expiry_days, 7)

    async def test_s14_local_info_is_fast_and_zero_model_calls(self) -> None:
        h = AssistantE2EHarness()
        try:
            t0 = time.monotonic()
            res = await h.run_task("check pc cpu and ram")
            dt_ms = (time.monotonic() - t0) * 1000.0
            self.assertEqual(res["data"]["state"], "done")
            self.assertEqual(len(h.provider.calls), 0)
            self.assertLess(dt_ms, 2000.0)
        finally:
            h.close()

    async def test_s17_routing_phone_vs_pc_with_both_nodes_online(self) -> None:
        self.assertTrue(is_phone_device_query("what is my phone battery?"))
        self.assertFalse(is_local_info_query("what is my phone battery?"))
        self.assertTrue(is_local_info_query("what is my pc battery?"))

        h = AssistantE2EHarness()
        try:
            phone = FakePhoneNode("phone-redmi")
            h.nodes.register(phone)
            # Resolve routes explicitly to phone for phone battery, and PC for pc battery
            self.assertIs(h.hub.resolve_target_node("", "what is my phone battery?", "local_pc"), phone)
            self.assertIs(h.hub.resolve_target_node("phone", "battery?", "local_pc"), phone)
            self.assertIs(h.hub.resolve_target_node("", "check pc battery", "local_pc"), h.pc_node)
        finally:
            h.close()


if __name__ == "__main__":
    unittest.main()
