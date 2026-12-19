"""Phase 2B tests: AI Control & Drive mode mismatch surfacing across PC UI, Tray, Hub, Protocol, and mid-task revocation."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import agent
from assistant.audit import AuditLogger
from assistant.config import AssistantConfig
from assistant.hub import AssistantHub
from assistant.nodes import FakeNode
from assistant.protocol import make_envelope
from assistant.providers.fake import FakeProvider
import pairing as pairing_mod
import tray as tray_mod

try:
    import tkinter as tk

    _probe = tk.Tk()
    _probe.withdraw()
    _probe.destroy()
    _TK_AVAILABLE = True
except Exception:
    tk = None
    _TK_AVAILABLE = False


class PermissionMismatchSurfacingTests(unittest.TestCase):
    def test_mismatch_while_connected_and_connects_later_and_drive_refusal(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                old_cfg = pairing_mod.CONFIG_PATH
                pairing_mod.CONFIG_PATH = tmp_path / "pairing_config.json"
                try:
                    pm = pairing_mod.PairingManager()
                    now = [100.0]
                    hub = AssistantHub(
                        config=AssistantConfig(),
                        provider=FakeProvider(),
                        audit=AuditLogger(tmp_path / "audit.jsonl"),
                        pairing=pm,
                        clock=lambda: now[0],
                    )
                    hub.register_node(FakeNode("pc-local", platform="windows"), aliases=("pc", "laptop"))
                    hub.set_master_switch(True, 30)

                    # Before any phone pairs/connects, mismatch is False
                    mm0 = agent.compute_ai_control_mismatch(pm.list_devices(), [], master_enabled=hub.is_master_enabled())
                    self.assertFalse(mm0["mismatch"])

                    # Phone connects later with default ai_control=False, ai_drive=False
                    pm.issue_device_token(device_name="Pixel 8", device_uid="uid-p8")
                    phone_id = pm.list_devices()[0]["id"]
                    hub.register_node(FakeNode(phone_id, platform="android"), aliases=("phone",))

                    mm_later = agent.compute_ai_control_mismatch(pm.list_devices(), [phone_id], master_enabled=hub.is_master_enabled())
                    self.assertTrue(mm_later["mismatch"])
                    self.assertEqual(mm_later["devices"][0]["id"], phone_id)

                    phone_inbox: list[dict] = []
                    ui_events: list[tuple[str, dict]] = []
                    hub.add_state_listener(lambda k, p: ui_events.append((k, dict(p))))

                    async def _send_phone(env: dict) -> None:
                        phone_inbox.append(env)

                    sess, sc_env = await hub.create_session(
                        client="phone_app",
                        device_id=phone_id,
                        platform="android",
                        is_remote=True,
                        send_fn=_send_phone,
                    )
                    self.assertEqual(sc_env["data"]["permissions"], {"ai_control": False, "ai_drive": False})

                    # Refusal emits structured ai.task.error + spoken/written ai.say + ai.error
                    res = await hub.handle_envelope(
                        make_envelope(
                            "ai.task.start",
                            "t-mm-1",
                            {"text": "open chrome", "origin": "voice", "target": "pc", "mode": "background", "lang": "en"},
                            session=sess.session_id,
                            ts=100.0,
                        ),
                        session=sess,
                        is_remote=True,
                        device_id=phone_id,
                        send_fn=_send_phone,
                    )
                    self.assertEqual(res["type"], "ai.error")
                    task_errs = [m for m in phone_inbox if m["type"] == "ai.task.error"]
                    self.assertEqual(len(task_errs), 1)
                    self.assertEqual(task_errs[0]["data"]["code"], "ai_control_not_granted")
                    self.assertEqual(task_errs[0]["data"]["fix"], "grant_ai_control")
                    self.assertEqual(task_errs[0]["data"]["device_id"], phone_id)
                    says = [m for m in phone_inbox if m["type"] == "ai.say"]
                    self.assertTrue(says and says[-1]["data"]["speak"])
                    self.assertIn("Devices & Security", says[-1]["data"]["text"])
                    self.assertTrue(any(k == "task_error" for k, _ in ui_events))
                    self.assertTrue(any(k == "say" for k, _ in ui_events))

                    # Tray shows mismatch in menu line and tooltip
                    tr = tray_mod.TrayIcon(
                        on_quit=lambda: None,
                        get_ai_state=hub.master_switch_state,
                        get_ai_mismatch=lambda: agent.compute_ai_control_mismatch(
                            pm.list_devices(), [phone_id], master_enabled=hub.is_master_enabled()
                        ),
                    )
                    self.assertIn("AI Control OFF for Pixel 8", tr._ai_mismatch_line())
                    self.assertIn("Phone AI Control OFF", tr.icon.title)

                    # Grant ai_control -> mismatch clears; Drive mode still blocked with structured drive_mode_not_granted
                    pm.set_device_permissions(phone_id, {"ai_control": True})
                    await hub.notify_permissions_changed(phone_id)
                    mm_ok = agent.compute_ai_control_mismatch(pm.list_devices(), [phone_id], master_enabled=hub.is_master_enabled())
                    self.assertFalse(mm_ok["mismatch"])
                    tr.update_menu()
                    self.assertEqual(tr._ai_mismatch_line(), "✓ Phone AI Control OK")

                    phone_inbox.clear()
                    mode_res = await hub.handle_envelope(
                        make_envelope("ai.mode.set", "md-1", {"mode": "drive"}, session=sess.session_id, ts=101.0),
                        session=sess,
                        is_remote=True,
                        device_id=phone_id,
                        send_fn=_send_phone,
                    )
                    self.assertEqual(mode_res["data"]["code"], "drive_not_enabled")
                    drive_errs = [m for m in phone_inbox if m["type"] == "ai.task.error"]
                    self.assertEqual(len(drive_errs), 1)
                    self.assertEqual(drive_errs[0]["data"]["code"], "drive_mode_not_granted")
                    self.assertEqual(drive_errs[0]["data"]["fix"], "grant_drive_mode")
                finally:
                    pairing_mod.CONFIG_PATH = old_cfg

        asyncio.run(_run())

    def test_mid_task_revocation_stops_task_and_notifies_both_sides(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                old_cfg = pairing_mod.CONFIG_PATH
                pairing_mod.CONFIG_PATH = tmp_path / "pairing_config.json"
                try:
                    pm = pairing_mod.PairingManager()
                    pm.issue_device_token(device_name="OnePlus", device_uid="uid-op")
                    phone_id = pm.list_devices()[0]["id"]
                    pm.set_device_permissions(phone_id, {"ai_control": True})
                    pm.set_device_drive_allowed(phone_id, True)

                    provider = FakeProvider()
                    # Queue an R3 confirmation-gated action so the task pauses mid-flight while we revoke
                    provider.queue_tool_call("power", {"action": "lock"}, call_id="c-rev-1")
                    provider.queue_done("Locked.")

                    now_rev = [200.0]
                    hub = AssistantHub(
                        config=AssistantConfig(),
                        provider=provider,
                        audit=AuditLogger(tmp_path / "audit.jsonl"),
                        pairing=pm,
                        clock=lambda: now_rev[0],
                    )
                    class _TrackingNode(FakeNode):
                        def __init__(self, *a, **kw):
                            super().__init__(*a, **kw)
                            self.stop_scopes: list[str] = []

                        async def stop(self, *, scope: str = "escape") -> list[str]:
                            self.stop_scopes.append(scope)
                            return await super().stop(scope=scope)

                    pc_node = _TrackingNode("pc-local", platform="windows")
                    hub.register_node(pc_node, aliases=("pc",))
                    hub.set_master_switch(True, 30)

                    phone_inbox: list[dict] = []
                    ui_events: list[tuple[str, dict]] = []
                    hub.add_state_listener(lambda k, p: ui_events.append((k, dict(p))))

                    async def _send_phone(env: dict) -> None:
                        phone_inbox.append(env)

                    sess, _ = await hub.create_session(
                        client="phone_app",
                        device_id=phone_id,
                        platform="android",
                        is_remote=True,
                        send_fn=_send_phone,
                    )
                    init_env = await hub.handle_envelope(
                        make_envelope(
                            "ai.task.start",
                            "t-rev-1",
                            {"text": "Lock my PC", "origin": "text", "target": "pc", "mode": "drive", "lang": "en"},
                            session=sess.session_id,
                            ts=200.0,
                        ),
                        session=sess,
                        is_remote=True,
                        device_id=phone_id,
                        send_fn=_send_phone,
                    )
                    tid = init_env["data"]["task_id"]

                    # Wait until confirmation request is active
                    for _ in range(40):
                        if any(m["type"] == "ai.confirm.request" for m in phone_inbox):
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue(any(m["type"] == "ai.confirm.request" for m in phone_inbox))

                    # Revoke ai_control mid-task!
                    pm.set_device_permissions(phone_id, {"ai_control": False})
                    await hub.notify_permissions_changed(phone_id)
                    await asyncio.sleep(0.05)

                    # Task must stop and both sides notified with structured error + spoken/written summary
                    stopped_updates = [
                        m for m in phone_inbox
                        if m["type"] == "ai.task.updated" and m["data"]["state"] == "stopped"
                    ]
                    self.assertTrue(stopped_updates)
                    self.assertTrue(any(
                        m["type"] == "ai.task.error"
                        and m["data"]["code"] == "ai_control_not_granted"
                        and m["data"].get("task_id") == tid
                        for m in phone_inbox
                    ))
                    self.assertTrue(any(
                        m["type"] == "ai.say" and "revoked" in m["data"]["text"].lower()
                        for m in phone_inbox
                    ))
                    self.assertTrue(any(k == "task_error" for k, _ in ui_events))
                    self.assertTrue(any(k == "permissions_changed" and not p.get("ai_control") for k, p in ui_events))
                    self.assertIn("revoked", pc_node.stop_scopes)
                finally:
                    pairing_mod.CONFIG_PATH = old_cfg

        asyncio.run(_run())

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter unavailable")
    def test_assistant_page_grant_button_and_quick_bar_mismatch_surfacing(self) -> None:
        from ui.pages.assistant import AssistantPage
        from ui.quick_command_bar import QuickCommandBar

        state = {"ai_control": False}
        granted_calls: list[str] = []

        class _Ctrl:
            def get_devices(self):
                return [{"id": "dev-1", "name": "Pixel 8", "permissions": {"ai_control": state["ai_control"]}}]

            def get_connection_details(self):
                return {"connected": True, "name": "Pixel 8"}

            def grant_ai_control(self, device_id=None):
                state["ai_control"] = True
                granted_calls.append(device_id or "auto")
                return True

            def get_assistant_snapshot(self):
                mm = agent.compute_ai_control_mismatch(
                    self.get_devices(), ["dev-1"], master_enabled=True
                )
                return {
                    "master_switch": {"enabled": True, "remaining_s": 1800},
                    "voice": {"state": "idle"},
                    "targets": ["pc", "phone"],
                    "ai_control_mismatch": mm,
                }

            def get_voice_state(self):
                return {"listening": False, "muted": False, "state": "idle", "detail": ""}

            def run_assistant_doctor(self, pick=False):
                return "ok"

            def get_assistant_audit(self, limit=40):
                return []

        root = tk.Tk()
        root.withdraw()
        try:
            ctrl = _Ctrl()
            page = AssistantPage(root, ctrl, on_toast=lambda *a: None)
            page.refresh()
            self.assertTrue(bool(page._perm_warn_banner.winfo_manager()))

            qbar = QuickCommandBar(root, ctrl)
            qbar.open_bar(trigger_voice=False)
            self.assertTrue(bool(qbar.grant_ai_btn.winfo_manager()))
            self.assertIn("AI Control is OFF", qbar.status_lbl.cget("text"))

            # One-click grant button clears mismatch on both AssistantPage and QuickCommandBar
            page._grant_mismatch_ai_control()
            page.refresh()
            qbar.refresh()
            self.assertEqual(granted_calls, ["dev-1"])
            self.assertFalse(bool(page._perm_warn_banner.winfo_manager()))
            self.assertFalse(bool(qbar.grant_ai_btn.winfo_manager()))
            qbar.destroy()
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
