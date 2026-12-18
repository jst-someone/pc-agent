import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

try:
    import tkinter as tk
    _TK_AVAILABLE = True
except Exception:
    _TK_AVAILABLE = False

from assistant.config import AssistantConfig, load_config
from assistant.hub import AssistantHub
from assistant.protocol import make_envelope
from assistant.pc import (
    FakeFrameGrabber,
    FakeOverlay,
    FakeUIABackend,
    UIAElementRecord,
    WindowsOverlay,
    WindowsPCNode,
    create_default_overlay,
)
from assistant.providers.fake import FakeProvider
from tests.test_win_ui import _FakeController


class GroupBOverlayAndSwitchTests(unittest.TestCase):
    def test_overlay_password_exclusion_and_real_win32_overlay_clear_on_stop(self):
        fake_ov = FakeOverlay()
        fake_ov.set_excluded_rects([(100, 200, 300, 240)])
        # Overlapping password box -> skipped
        fake_ov.point(150, 220, label="Secret")
        fake_ov.highlight(90, 190, 80, 40, label="Pwd")
        fake_ov.circle(200, 220, 20, label="PwdCircle")
        self.assertEqual(len(fake_ov.shapes), 0)

        # Outside password box -> drawn
        fake_ov.point(450, 500, label="Save")
        fake_ov.arrow(400, 500, 445, 500, label="Click")
        self.assertEqual(len(fake_ov.shapes), 2)

        async def _run_node():
            uia = FakeUIABackend()
            ov = FakeOverlay()
            node = WindowsPCNode(
                grabber=FakeFrameGrabber(),
                uia=uia,
                overlay=ov,
                uac_checker=lambda: (False, ""),
            )
            obs = await node.observe(want="both", scope="full")
            # Dry-run & Guide over built-in Password field #4 -> never draw overlay
            res_pwd = await node.act(cmd_id="c1", line="click #4", mode="dry-run")
            self.assertFalse(res_pwd.ok)
            self.assertEqual(len(ov.shapes), 0)
            pw_r = next(e.rect for e in obs.elements if e.n == 4)
            px, py = int(pw_r["x"]) + 5, int(pw_r["y"]) + 5
            res_guide_pwd = await node.act(cmd_id="c1b", line=f'point {px} {py} "Pwd"', mode="guide")
            self.assertTrue(res_guide_pwd.ok)
            self.assertEqual(len(ov.shapes), 0)
            res_guide_el = await node.act(cmd_id="c1c", line='point #4 "PwdEl"', mode="guide")
            self.assertTrue(res_guide_el.ok)
            self.assertEqual(len(ov.shapes), 0)
            # Dry-run on normal button #2 -> highlighted
            res_btn = await node.act(cmd_id="c2", line="click #2", mode="dry-run")
            self.assertTrue(res_btn.ok)
            self.assertEqual(len(ov.shapes), 1)
            # Stop clears overlay
            await node.stop(scope="escape")
            self.assertEqual(len(ov.shapes), 0)
            self.assertGreaterEqual(ov.clear_count, 1)

        asyncio.run(_run_node())

        # Real WindowsOverlay (safe even without entering Win32 message loop unless drawing)
        real_ov = WindowsOverlay(ttl_s=2.0)
        real_ov.set_excluded_rects([(10, 10, 80, 40)])
        real_ov.point(30, 25, label="Password")
        self.assertEqual(real_ov.active_shapes(), [])
        if sys.platform == "win32":
            self.assertIsInstance(create_default_overlay(), WindowsOverlay)
            real_ov.highlight(200, 200, 100, 40, label="Button")
            self.assertEqual(len(real_ov.active_shapes()), 1)
            real_ov.stop()
            self.assertEqual(real_ov.active_shapes(), [])

    def test_master_switch_fresh_default_off_and_persistence_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "assistant.toml"
            cfg = AssistantConfig()
            hub = AssistantHub(config=cfg, provider=FakeProvider(), config_path=cfg_path)
            # Fresh start is OFF
            self.assertFalse(hub.is_master_enabled())
            self.assertEqual(hub.master_switch_state()["enabled"], False)

            # Timed 15-min enable must NOT persist enabled=True across restart
            st15 = hub.set_master_switch(True, 15, persist=True)
            self.assertTrue(st15["enabled"])
            self.assertIsNotNone(st15["remaining_s"])
            reloaded_timed = load_config(cfg_path)
            self.assertFalse(reloaded_timed.assistant.enabled)

            # Explicit "until turned off" (duration_minutes=None) DOES persist enabled=True
            st_untimed = hub.set_master_switch(True, None, persist=True)
            self.assertTrue(st_untimed["enabled"])
            self.assertIsNone(st_untimed["remaining_s"])
            self.assertTrue(load_config(cfg_path).assistant.enabled)

            # Turning off clears persisted flag
            st_off = hub.set_master_switch(False, None, persist=True)
            self.assertFalse(st_off["enabled"])
            self.assertFalse(load_config(cfg_path).assistant.enabled)

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter unavailable")
    def test_assistant_page_master_switch_labels_and_countdown(self):
        from ui.pages.assistant import AssistantPage

        root = tk.Tk()
        root.withdraw()
        ctrl = _FakeController(paired=True, connected=True)
        state = {"master_switch": {"enabled": False, "remaining_s": None}}
        ctrl.get_assistant_snapshot = lambda: dict(state)
        try:
            page = AssistantPage(root, ctrl, on_toast=lambda *a: None)
            page.refresh()
            self.assertEqual(page.switch_pill.cget("text"), "OFF")
            btn_texts = [b.cget("text") for _e, _m, b in page._sw_preset_btns]
            self.assertIn("On · Until turned off", btn_texts)
            self.assertNotIn("On · Manual", btn_texts)

            # Timed state displays remaining countdown
            state["master_switch"] = {"enabled": True, "remaining_s": 875}
            page.refresh()
            self.assertEqual(page.switch_pill.cget("text"), "ON · 14m 35s left")

            # Untimed state displays "ON · Until turned off"
            state["master_switch"] = {"enabled": True, "remaining_s": None}
            page.refresh()
            self.assertEqual(page.switch_pill.cget("text"), "ON · Until turned off")
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_remote_master_switch_rpc_updates_session_state(self):
        class _FakePairing:
            def __init__(self, allow_ai: bool):
                self.allow_ai = allow_ai

            def get_device_permissions(self, _did: str) -> dict[str, bool]:
                return {"ai_control": self.allow_ai}

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                hub = AssistantHub(
                    config=AssistantConfig(),
                    provider=FakeProvider(),
                    pairing=_FakePairing(True),
                    config_path=Path(tmp) / "assistant.toml",
                )
                sent: list[dict] = []

                async def _send(env: dict) -> None:
                    sent.append(env)

                sess, _ = await hub.create_session(
                    client="phone_app",
                    device_id="pixel-1",
                    platform="android",
                    is_remote=True,
                    send_fn=_send,
                )
                env = make_envelope(
                    "ai.master_switch",
                    "ms-1",
                    {"enabled": True, "duration_minutes": 15},
                    session=sess.session_id,
                )
                resp = await hub.handle_envelope(env, session=sess, is_remote=True, send_fn=_send, device_id="pixel-1")
                self.assertIsNotNone(resp)
                self.assertEqual(resp["type"], "ai.session.created")
                self.assertTrue(resp["data"]["master_switch"]["enabled"])
                self.assertTrue(hub.is_master_enabled())

                env_off = make_envelope(
                    "ai.master_switch",
                    "ms-2",
                    {"enabled": False, "duration_minutes": None},
                    session=sess.session_id,
                )
                await hub.handle_envelope(env_off, session=sess, is_remote=True, send_fn=_send, device_id="pixel-1")
                self.assertFalse(hub.is_master_enabled())

                hub_denied = AssistantHub(config=AssistantConfig(), provider=FakeProvider(), pairing=_FakePairing(False))
                sess_d, _ = await hub_denied.create_session(
                    client="phone_app",
                    device_id="pixel-2",
                    platform="android",
                    is_remote=True,
                    send_fn=_send,
                )
                err = await hub_denied.handle_envelope(
                    make_envelope("ai.master_switch", "ms-3", {"enabled": True, "duration_minutes": 60}, session=sess_d.session_id),
                    session=sess_d,
                    is_remote=True,
                    send_fn=_send,
                    device_id="pixel-2",
                )
                self.assertEqual(err["type"], "ai.error")
                self.assertEqual(err["data"]["code"], "assistant_disabled")
                await hub.stop()
                await hub_denied.stop()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
