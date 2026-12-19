"""Phase 2A regression tests: Master switch OFF by default, crash/upgrade/pairing safety, and zero background audio/AI calls."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.audit import AuditLogger
from assistant.config import AssistantConfig, config_from_dict, load_config
from assistant.hub import AssistantHub
from assistant.nodes import FakeNode
from assistant.protocol import KIND_AUDIO_IN, encode_binary_frame, make_envelope
from assistant.providers.fake import FakeProvider
from assistant.voice import FakeAudioSource, FakeTTS, FakeWakeEngine, VoicePipeline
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


class _SpyAudioSource(FakeAudioSource):
    def __init__(self) -> None:
        super().__init__()
        self.start_calls = 0
        self.stop_calls = 0

    def start(self, on_chunk) -> None:
        self.start_calls += 1
        super().start(on_chunk)

    def stop(self) -> None:
        self.stop_calls += 1
        super().stop()


class _SpyWakeEngine(FakeWakeEngine):
    def __init__(self) -> None:
        super().__init__()
        self.start_calls = 0
        self.stop_calls = 0

    def start(self, on_wake) -> None:
        self.start_calls += 1
        super().start(on_wake)

    def stop(self) -> None:
        self.stop_calls += 1
        super().stop()


class MasterSwitchOffDefaultsTests(unittest.TestCase):
    def test_fresh_profile_and_default_config_object_are_off(self) -> None:
        default_cfg = AssistantConfig()
        self.assertFalse(default_cfg.assistant.enabled)
        self.assertFalse(default_cfg.assistant.wake_enabled)

        with tempfile.TemporaryDirectory() as tmp:
            missing_path = Path(tmp) / "fresh_profile.toml"
            loaded = load_config(missing_path)
            self.assertFalse(loaded.assistant.enabled)
            self.assertFalse(loaded.assistant.wake_enabled)
            hub = AssistantHub(config=loaded, provider=FakeProvider(), config_path=missing_path)
            self.assertFalse(hub.is_master_enabled())
            self.assertFalse(hub.master_switch_state()["enabled"])

    def test_upgrade_from_old_config_and_string_false_stay_off(self) -> None:
        # Old config missing [assistant] / missing enabled & wake_enabled keys
        upgraded = config_from_dict({
            "assistant": {"language": "hi", "legacy_flag": True},
            "privacy": {"scope": "private"},
        })
        self.assertFalse(upgraded.assistant.enabled)
        self.assertFalse(upgraded.assistant.wake_enabled)
        self.assertEqual(upgraded.assistant.language, "hi")

        # String "false" / "0" must never evaluate True via Python bool("false")
        parsed = config_from_dict({
            "assistant": {"enabled": "false", "wake_enabled": "0", "allow_terminal_tool": "off"},
        })
        self.assertFalse(parsed.assistant.enabled)
        self.assertFalse(parsed.assistant.wake_enabled)
        self.assertFalse(parsed.assistant.allow_terminal_tool)

    def test_timed_session_crash_restart_never_persists_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "assistant.toml"
            cfg = AssistantConfig()
            hub1 = AssistantHub(config=cfg, provider=FakeProvider(), config_path=cfg_path)
            st = hub1.set_master_switch(True, 60, persist=True)
            self.assertTrue(st["enabled"])
            self.assertIsNotNone(st["remaining_s"])

            # Simulate crash/restart without turning OFF explicitly
            reloaded = load_config(cfg_path)
            self.assertFalse(reloaded.assistant.enabled)
            hub2 = AssistantHub(config=reloaded, provider=FakeProvider(), config_path=cfg_path)
            self.assertFalse(hub2.is_master_enabled())

    def test_wake_permissions_and_pairing_new_phone_keep_assistant_off(self) -> None:
        import agent

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            old_cfg_path = pairing_mod.CONFIG_PATH
            pairing_mod.CONFIG_PATH = tmp_path / "pairing_config.json"
            try:
                pm = pairing_mod.PairingManager()
                pm.issue_device_token(device_name="Pixel 9", device_uid="uid-pixel9")
                devs = pm.list_devices()
                self.assertEqual(len(devs), 1)
                self.assertFalse(pm.get_device_permissions(devs[0]["id"]).get("ai_control", True))

                # Even if wake_enabled=True (wake/mic granted), master switch remains OFF and wake does not auto-start
                cfg = AssistantConfig()
                cfg.assistant.wake_enabled = True
                hub = AssistantHub(config=cfg, provider=FakeProvider(), pairing=pm)
                self.assertFalse(hub.is_master_enabled())
                self.assertFalse(agent.should_auto_start_wake(hub))
            finally:
                pairing_mod.CONFIG_PATH = old_cfg_path

    def test_while_off_zero_mic_wake_provider_calls_and_visible_off_ui(self) -> None:
        import agent

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                cfg = AssistantConfig()
                cfg.assistant.wake_enabled = True  # Even with wake pref true, OFF prevents mic/wake startup
                provider = FakeProvider()
                audit = AuditLogger(tmp_path / "audit.jsonl")
                hub = AssistantHub(config=cfg, provider=provider, audit=audit, config_path=tmp_path / "a.toml")
                hub.register_node(FakeNode("pc-local", platform="windows"), aliases=("pc", "laptop"))

                spy_audio = _SpyAudioSource()
                spy_wake = _SpyWakeEngine()
                pipe = VoicePipeline(
                    audio_source=spy_audio,
                    wake_engine=spy_wake,
                    provider=provider,
                    tts=FakeTTS(),
                    chime_enabled=False,
                )

                # Simulated app startup while master switch is OFF
                if agent.should_auto_start_wake(hub):
                    await pipe.start()

                self.assertEqual(spy_audio.start_calls, 0)
                self.assertEqual(spy_wake.start_calls, 0)

                # Incoming wake + audio + text task while OFF must be rejected with ZERO provider calls
                sent: list[dict] = []

                async def _send(env: dict) -> None:
                    sent.append(env)

                sess, _ = await hub.create_session(
                    client="pc_ui",
                    device_id="local_pc",
                    platform="windows",
                    is_remote=False,
                    send_fn=_send,
                )
                wake_env = make_envelope("ai.wake", "w-off", {"score": 0.95, "ts": 100.0, "phrase": "hey onyx"}, session=sess.session_id, ts=100.0)
                wake_res = await hub.handle_envelope(wake_env, session=sess, is_remote=False, send_fn=_send)
                self.assertEqual(wake_res["type"], "ai.wake.ignore")

                hub.append_audio_frame(
                    sess.session_id,
                    encode_binary_frame(KIND_AUDIO_IN, 100.1, 1, b"\x01\x00" * 320),
                )
                audio_env = make_envelope("ai.audio.end", "a-off", {"sample_rate": 16000, "duration_ms": 20}, session=sess.session_id, ts=100.2)
                audio_res = await hub.handle_envelope(audio_env, session=sess, is_remote=False, send_fn=_send)
                self.assertEqual(audio_res["type"], "ai.error")
                self.assertEqual(audio_res["data"]["code"], "assistant_disabled")

                task_env = make_envelope(
                    "ai.task.start",
                    "t-off",
                    {"text": "open notepad", "origin": "text", "target": "pc", "mode": "dry-run", "lang": "en"},
                    session=sess.session_id,
                    ts=100.3,
                )
                task_res = await hub.handle_envelope(task_env, session=sess, is_remote=False, send_fn=_send)
                self.assertEqual(task_res["type"], "ai.error")
                self.assertEqual(task_res["data"]["code"], "assistant_disabled")

                self.assertEqual(provider.calls, [])

                # Tray visibly shows OFF in both menu line and tooltip
                tr = tray_mod.TrayIcon(
                    on_quit=lambda: None,
                    get_ai_state=hub.master_switch_state,
                    get_voice_state=pipe.state_snapshot,
                )
                self.assertEqual(tr._ai_line(), "AI Control: OFF")
                self.assertIn("AI Control: OFF", tr.icon.title)
                self.assertEqual(tr._voice_line(), "Voice Wake: Off")

                # Turning ON explicitly logs timer + scope and stops voice cleanly if turned OFF later
                st = hub.set_master_switch(True, 15, persist=True)
                self.assertTrue(st["enabled"])
                tr.update_menu()
                self.assertIn("AI Control: ON (15m left)", tr._ai_line())
                self.assertIn("AI Control: ON (15m left)", tr.icon.title)

                entries = audit.read_recent(10)
                ms_entries = [e for e in entries if e.get("event") == "master_switch"]
                self.assertTrue(ms_entries)
                self.assertIn("15m", ms_entries[0]["summary"])
                self.assertIn("scope=private", ms_entries[0]["summary"])

                # Starting voice while ON then turning master switch OFF stops mic/wake immediately
                await pipe.start()
                self.assertTrue(pipe.listening)
                self.assertTrue(agent.maybe_stop_voice_on_master_off(pipe))
                await asyncio.sleep(0.02)
                self.assertFalse(pipe.listening)
                self.assertGreaterEqual(spy_audio.stop_calls, 1)
                self.assertGreaterEqual(spy_wake.stop_calls, 1)

        asyncio.run(_run())

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter unavailable")
    def test_quick_command_bar_and_assistant_page_show_off_when_disabled(self) -> None:
        from ui.pages.assistant import AssistantPage
        from ui.quick_command_bar import QuickCommandBar

        class _Ctrl:
            def get_assistant_snapshot(self):
                return {"master_switch": {"enabled": False, "remaining_s": None}, "voice": {"state": "idle"}, "targets": ["pc"]}

            def get_voice_state(self):
                return {"listening": False, "muted": False, "state": "idle", "detail": ""}

            def get_paired_devices(self):
                return []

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
            self.assertEqual(page.switch_pill.cget("text"), "OFF")

            qbar = QuickCommandBar(root, ctrl)
            qbar.open_bar(trigger_voice=False)
            self.assertEqual(qbar.switch_badge.cget("text"), "Switch: OFF")
            self.assertIn("OFF", qbar.status_lbl.cget("text"))
            qbar.destroy()
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
