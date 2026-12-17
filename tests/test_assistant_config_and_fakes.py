import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.config import (  # noqa: E402
    AssistantConfig,
    ConfigError,
    load_api_key,
    load_config,
    redact_secret,
    save_config,
)
from assistant.nodes import FakeNode, NodeElement, NodeRegistry  # noqa: E402
from assistant.providers.base import DecisionResult, ProviderError, TranscriptionResult  # noqa: E402
from assistant.providers.fake import FakeProvider, make_quota_error  # noqa: E402


class AssistantConfigAndFakesTests(unittest.TestCase):
    def test_assistant_package_is_tkinter_free(self):
        # Verify importing assistant core modules never pulls tkinter at module level
        fresh_modules = [
            m for m in sys.modules if m == "tkinter" or m.startswith("tkinter.")
        ]
        # Even if test runner imported tkinter elsewhere, check assistant source files directly
        assistant_dir = ROOT_DIR / "assistant"
        for py_file in assistant_dir.rglob("*.py"):
            txt = py_file.read_text(encoding="utf-8")
            self.assertNotIn("import tkinter", txt, f"{py_file} must not import tkinter")
            self.assertNotIn("from tkinter", txt, f"{py_file} must not import tkinter")
        _ = fresh_modules

    def test_config_defaults_roundtrip_and_rejects_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / ".remote_pc_assistant.toml"
            cfg = load_config(cfg_path)
            self.assertFalse(cfg.assistant.enabled)
            self.assertEqual(cfg.assistant.default_mode, "dry-run")
            self.assertEqual(cfg.gemini.max_frame_px, 1280)
            self.assertEqual(cfg.privacy.scope, "private")

            cfg.assistant.enabled = True
            cfg.assistant.wake_phrase = "hey pc"
            cfg.gemini.planner_model = "gemini-2.5-flash"
            cfg.devices["laptop"] = "pc-01"
            cfg.devices["phone"] = "ph-01"
            save_config(cfg, cfg_path)

            reloaded = load_config(cfg_path, strict=True)
            self.assertTrue(reloaded.assistant.enabled)
            self.assertEqual(reloaded.assistant.wake_phrase, "hey pc")
            self.assertEqual(reloaded.gemini.planner_model, "gemini-2.5-flash")
            self.assertEqual(reloaded.devices, {"laptop": "pc-01", "phone": "ph-01"})

            # Secrets inside TOML must be rejected in strict mode
            cfg_path.write_text('[gemini]\napi_key = "AIzaTestSecret1234567890"\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(cfg_path, strict=True)

    def test_api_key_env_and_redaction(self):
        cfg = AssistantConfig()
        cfg.gemini.key_source = "env:TEST_GEMINI_KEY"
        with patch.dict(os.environ, {"TEST_GEMINI_KEY": "AIzaSyFakeSecretValue123456"}, clear=False):
            key = load_api_key(cfg)
            self.assertEqual(key, "AIzaSyFakeSecretValue123456")
            redacted = redact_secret(f"Error calling Gemini with key={key}", key)
            self.assertNotIn("AIzaSyFakeSecretValue123456", redacted)
            self.assertIn("[REDACTED]", redacted)

    def test_fake_provider_scripting_and_errors(self):
        async def _run():
            fp = FakeProvider()
            fp.queue_tool_call("get_stats", {"include_sensors": False})
            fp.queue_done("RAM is 48% used", say="Your laptop is using 48% RAM.")
            fp.queue_plan(make_quota_error())
            fp.queue_decision(DecisionResult(is_for_me=True, risk=2, step_done=True))
            fp.queue_transcription(TranscriptionResult(text="open chrome", language="en"))

            t1 = await fp.plan_step(system_prompt="sys", messages=[], tools=[{"name": "get_stats"}])
            self.assertEqual(t1.tool_calls[0].name, "get_stats")
            t2 = await fp.plan_step(system_prompt="sys", messages=[], tools=[])
            self.assertEqual(t2.done, "RAM is 48% used")
            with self.assertRaises(ProviderError) as ctx:
                await fp.plan_step(system_prompt="sys", messages=[], tools=[])
            self.assertEqual(ctx.exception.code, "quota_exhausted")

            d = await fp.decide(prompt="risk?")
            self.assertEqual(d.risk, 2)
            tr = await fp.transcribe(audio_pcm16=b"\x00\x01" * 100)
            self.assertEqual(tr.text, "open chrome")
            models = await fp.list_models()
            self.assertTrue(len(models) >= 1)
            self.assertEqual(len(fp.calls), 6)

        asyncio.run(_run())

    def test_fake_node_modes_and_registry(self):
        async def _run():
            pc = FakeNode("pc-1", platform="windows")
            phone = FakeNode("ph-1", platform="android")
            reg = NodeRegistry({"laptop": "pc-1", "phone": "ph-1"})
            reg.register(pc)
            reg.register(phone)

            self.assertIs(reg.resolve("laptop"), pc)
            self.assertIs(reg.resolve("phone"), phone)
            self.assertIs(reg.resolve(None, default_device_id="ph-1"), phone)

            pc.elements = [
                NodeElement(1, "button", "Search", {"x": 10, "y": 20, "w": 80, "h": 30}, enabled=True, secure=False),
                NodeElement(2, "textbox", "Password", {"x": 10, "y": 60, "w": 200, "h": 30}, enabled=True, secure=True),
            ]
            obs = await pc.observe()
            self.assertEqual(len(obs.elements), 2)

            r_dry = await pc.act(cmd_id="c1", line="click #1", mode="dry-run", expect_frame_seq=1)
            self.assertTrue(r_dry.ok)
            self.assertEqual(r_dry.observed_via, "dry-run")

            r_guide = await pc.act(cmd_id="c2", line="click #1", mode="guide")
            self.assertFalse(r_guide.ok)
            self.assertEqual(r_guide.error, "denied")

            r_bg_coord = await pc.act(cmd_id="c3", line="click 100 200", mode="background")
            self.assertFalse(r_bg_coord.ok)
            self.assertEqual(r_bg_coord.error, "bad_command")

            r_sec = await pc.act(cmd_id="c4", line="type #2 \"secret\"", mode="background", element=pc.elements[1].to_dict())
            self.assertFalse(r_sec.ok)
            self.assertEqual(r_sec.error, "secure_field")

            r_stale = await pc.act(cmd_id="c5", line="click #1", mode="background", expect_frame_seq=99)
            self.assertFalse(r_stale.ok)
            self.assertEqual(r_stale.error, "stale_target")

            pc.held.append("ctrl")
            released = await pc.stop(scope="escape")
            self.assertEqual(released, ["ctrl"])
            self.assertEqual(pc.held, [])

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
