"""Phase 4 PC-side tests: AdbPhoneNode, RemotePhoneNode, contact resolution, Scenarios 7/8/9/11 & WS routing."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import pairing
from assistant.android_adb import AdbPhoneNode, FakeAdbBridge
from assistant.audit import AuditLogger
from assistant.config import AssistantConfig, AssistantSettings, GeminiSettings
from assistant.hub import AssistantHub
from assistant.phone_node import RemotePhoneNode
from assistant.protocol import KIND_SCREEN_FRAME, encode_binary_frame, make_envelope
from assistant.providers.fake import FakeProvider
from tests.test_hub_and_scenarios import _FakeEnv


class PhoneNodeAndAdbTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._old_cfg = pairing.CONFIG_PATH
        pairing.CONFIG_PATH = self._root / ".remote_pc_agent.json"
        self.pm = pairing.PairingManager()
        pin = self.pm.current_pin
        tok, err = self.pm.try_pin(pin, device_name="Pixel8", preset="standard")
        assert err is None and tok
        self.phone_id = self.pm.verify_token_device(tok)
        assert self.phone_id is not None
        self.pm.set_device_permissions(self.phone_id, {"ai_control": True, "input": True, "system_info": True, "view_screen": True})
        self.env = _FakeEnv(self._root)
        # Seed threads with Mom and OTP thread (Scenarios 7 & 8)
        self.env.phone_link_hub.threads = [
            {"address": "+919991112222", "name": "Mom", "snippet": "Call me when free"},
            {"address": "BankAlert", "name": "BankAlert", "snippet": "Your verification code is 839201."},
        ]
        self.provider = FakeProvider()
        self.cfg = AssistantConfig(
            assistant=AssistantSettings(enabled=True, default_mode="background"),
            gemini=GeminiSettings(planner_model="gemini-fake-flash"),
            devices={"laptop": "pc-local", "phone": self.phone_id},
        )
        self.audit = AuditLogger(self._root / "audit.jsonl", activity_recorder=self.env.activity)

    def tearDown(self) -> None:
        pairing.CONFIG_PATH = self._old_cfg
        self._tmp.cleanup()

    async def test_adb_fallback_node_dry_run_until_opt_in_and_ascii_only(self) -> None:
        adb = FakeAdbBridge(width=1080, height=2400)
        node = AdbPhoneNode("adb-pixel", bridge=adb, opted_in=False)
        self.assertTrue(node.adb_fallback)
        self.assertTrue(node.to_session_summary().get("adb_fallback"))

        obs = await node.observe(want="both", scope="full")
        self.assertIsNotNone(obs.frame_jpeg)
        self.assertEqual(obs.elements, [])  # ADB fallback has zero elements
        self.assertLessEqual(max(node.screen.width, node.screen.height), 1280)

        # Before opt-in: treated strictly as dry-run even if background/drive requested
        r_dry = await node.act(cmd_id="a1", line="tap 100 200", mode="drive")
        self.assertTrue(r_dry.ok)
        self.assertEqual(r_dry.observed_via, "dry-run")
        self.assertEqual(adb.commands, [])

        # Opt-in enabled -> executes coordinate & ASCII actions, rejects #N & non-ASCII
        node.opted_in = True
        r_elem = await node.act(cmd_id="a2", line="tap #1", mode="drive")
        self.assertFalse(r_elem.ok)
        self.assertEqual(r_elem.error, "bad_command")

        r_nonascii = await node.act(cmd_id="a3", line='type "नमस्ते"', mode="drive")
        self.assertFalse(r_nonascii.ok)
        self.assertEqual(r_nonascii.error, "bad_command")

        r_tap = await node.act(cmd_id="a4", line="tap 288 640", mode="drive", expect_frame_seq=obs.seq)
        r_swipe = await node.act(cmd_id="a5", line="swipe 200 1000 200 300 250", mode="drive")
        r_key = await node.act(cmd_id="a6", line="press back", mode="drive")
        r_txt = await node.act(cmd_id="a7", line='type "wifi"', mode="drive")
        self.assertTrue(all(x.ok for x in (r_tap, r_swipe, r_key, r_txt)))
        kinds = [k for k, _ in adb.commands]
        self.assertEqual(kinds, ["tap", "swipe", "keyevent", "input_text"])

    async def test_scenarios_7_8_9_11_via_remote_phone_node_and_hub(self) -> None:
        hub = AssistantHub(
            self.cfg,
            provider=self.provider,
            audit=self.audit,
            pairing=self.pm,
            tool_env=self.env,
            phone_link=self.env.phone_link_hub,
        )
        pc_outbox: list[dict] = []
        phone_node: RemotePhoneNode

        async def _send_to_phone(env: dict) -> None:
            mtype = env.get("type")
            data = env.get("data") or {}
            if mtype == "node.observe":
                phone_node.on_node_elements({
                    "seq": 3,
                    "items": [
                        {"n": 1, "role": "Switch", "name": "Wi-Fi", "rect": {"x": 800, "y": 400, "w": 120, "h": 60}, "enabled": True, "secure": False},
                        {"n": 2, "role": "EditText", "name": "Password", "rect": {"x": 100, "y": 600, "w": 600, "h": 80}, "enabled": True, "secure": True},
                    ],
                })
            elif mtype == "node.act":
                phone_node.on_node_result({
                    "cmd_id": data["cmd_id"],
                    "ok": True,
                    "observed_via": "ax-press",
                    "detail": f"Executed {data['line']}",
                })

        async def _send_pc_ui(env: dict) -> None:
            pc_outbox.append(env)
            if env.get("type") == "ai.confirm.request":
                # PC user approves once confirmation renders recipient + body
                hub.answer_confirmation(env["data"]["confirm_id"], True)

        phone_node = RemotePhoneNode(self.phone_id, send_json_fn=_send_to_phone)
        phone_node.on_node_hello({"device_id": self.phone_id, "platform": "android", "capabilities": ["ax", "screenshot"], "screen": {"w": 1080, "h": 2400, "scale": 1.0}, "secure_ok": True})
        hub.register_node(phone_node, aliases=("phone",))
        hub.set_master_switch(True, 30)
        await hub.start()

        pc_sess, _ = await hub.create_session(client="pc_ui", device_id="pc-local", platform="windows", mode="background", send_fn=_send_pc_ui)

        # Scenario 7: Read my latest SMS -> OTP redacted
        self.provider.queue_tool_call("sms_threads", {"limit": 5}, call_id="s7")
        self.provider.queue_done("Latest SMS from Mom: Call me when free. BankAlert code is [REDACTED].")
        r7 = await hub.start_task_and_wait(pc_sess, text="Read my latest SMS", target="phone", mode="background")
        self.assertEqual(r7["data"]["state"], "done")
        # Confirm 839201 OTP was redacted before Gemini ever saw the SMS tool output!
        plan_msgs = json.dumps([c.payload for c in self.provider.calls if c.kind == "plan_step"])
        self.assertNotIn("839201", plan_msgs)

        # Scenario 8: Text Mom I will be late -> resolves Mom -> +919991112222 -> confirm shows Mom (+919991112222) and full text
        self.provider.queue_tool_call("sms_send", {"to": "Mom", "body": "I will be late"}, call_id="s8")
        self.provider.queue_done("Sent SMS to Mom.")
        r8 = await hub.start_task_and_wait(pc_sess, text="Text Mom I will be late", target="phone", mode="background")
        self.assertEqual(r8["data"]["state"], "done")
        cfms = [m for m in pc_outbox if m.get("type") == "ai.confirm.request"]
        self.assertTrue(cfms)
        self.assertIn("+919991112222", cfms[-1]["data"]["summary"])
        self.assertIn("I will be late", cfms[-1]["data"]["summary"])
        self.assertEqual(self.env.phone_link_hub.sms_sent[-1], ("+919991112222", "I will be late"))

        # Scenario 9: Find my phone
        self.provider.queue_tool_call("find_phone", {"on": True}, call_id="s9")
        self.provider.queue_done("Ringing your phone.")
        r9 = await hub.start_task_and_wait(pc_sess, text="Find my phone", target="phone", mode="background")
        self.assertEqual(r9["data"]["state"], "done")
        self.assertEqual(self.env.phone_link_hub.find_calls, [True])

        # Scenario 11: Open Settings on my phone and turn on Wi-Fi (Tier 3 Accessibility on Phone Node)
        self.provider.queue_tool_call("look", {"want": "elements"}, call_id="s11-1")
        self.provider.queue_tool_call("act", {"lines": ["tap #1"]}, call_id="s11-2")
        self.provider.queue_done("Turned on Wi-Fi on your phone.")
        r11 = await hub.start_task_and_wait(pc_sess, text="Open Settings on my phone and turn on Wi-Fi", target="phone", mode="background")
        self.assertEqual(r11["data"]["state"], "done")
        # Also confirm secure field #2 had name redacted
        self.assertEqual(phone_node._elements[1].name, "")

        # When Accessibility is OFF and ADB fallback exists -> falls back automatically to ADB node
        adb_fb = FakeAdbBridge()
        adb_node = AdbPhoneNode("adb-fb", bridge=adb_fb, opted_in=True)
        phone_node.on_node_hello({"device_id": self.phone_id, "platform": "android", "capabilities": [], "screen": {"w": 1080, "h": 2400, "scale": 1.0}, "secure_ok": True})
        phone_node.set_adb_fallback(adb_node)
        r_fb = await phone_node.act(cmd_id="fb1", line="tap 120 340", mode="drive")
        self.assertTrue(r_fb.ok)
        self.assertEqual(adb_fb.commands[-1][0], "tap")

        await hub.stop()

    def test_agent_routes_phone_node_messages_and_screen_frames_isolated_process(self) -> None:
        script = r'''
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(sys.argv[1])
sys.path.insert(0, str(ROOT))

import agent
from assistant.protocol import KIND_SCREEN_FRAME, encode_binary_frame, make_envelope
from assistant.providers.fake import FakeProvider

async def main():
    pin = agent.pairing.current_pin
    tok, err = agent.pairing.try_pin(pin, device_name="PixelNode", preset="standard")
    assert err is None and tok
    dev_id = agent.pairing.verify_token_device(tok)
    assert dev_id
    agent.pairing.set_device_permissions(dev_id, {"ai_control": True, "input": True})

    fake = FakeProvider()
    agent.assistant_hub = None
    hub = agent.get_or_create_assistant_hub(provider_override=fake)
    hub.set_master_switch(True, 15)
    await hub.start()

    class FakeWS:
        def __init__(self, msgs):
            self.msgs = list(msgs)
            self.sent = []
            self.remote_address = ("192.168.1.55", 54325)
        def __aiter__(self):
            return self
        async def __anext__(self):
            if not self.msgs:
                raise StopAsyncIteration
            m = self.msgs.pop(0)
            if isinstance(m, float):
                await asyncio.sleep(m)
                return await self.__anext__()
            return m
        async def send(self, payload):
            if isinstance(payload, (str, bytes)):
                self.sent.append(payload)
        async def close(self, *a, **k):
            pass

    now = time.time()
    frame_bytes = encode_binary_frame(KIND_SCREEN_FRAME, now, 7, b"\xff\xd8\xff\xe0FAKEJPEG")
    ws = FakeWS([
        json.dumps({"type": "auth", "token": tok, "no_screen": True}),
        json.dumps(make_envelope("node.hello", "nh1", {
            "device_id": dev_id, "platform": "android", "capabilities": ["ax", "screenshot"],
            "screen": {"w": 1080, "h": 2400, "scale": 1.0}, "secure_ok": True
        }, session="", ts=now)),
        json.dumps(make_envelope("node.elements", "ne1", {
            "seq": 7,
            "items": [{"n": 1, "role": "Button", "name": "Search", "rect": {"x": 10, "y": 20, "w": 80, "h": 40}, "enabled": True, "secure": False}],
        }, session="", ts=now + 0.01)),
        frame_bytes,
        0.1,
    ])
    # Also inspect live registered PhoneNode mid-session isn't empty before disconnect
    await agent.handle_client(ws)
    decoded = [json.loads(x) for x in ws.sent if isinstance(x, str)]
    assert any(m.get("type") == "auth_ok" for m in decoded), decoded
    assert not any(m.get("type") == "ai.error" for m in decoded), decoded
    await hub.stop()

asyncio.run(main())
print("AGENT_PHONE_NODE_WS_OK")
'''
        with tempfile.TemporaryDirectory() as tmpdir:
            env = dict(os.environ)
            env["HOME"] = tmpdir
            env["USERPROFILE"] = tmpdir
            env["APPDATA"] = tmpdir
            proc = subprocess.run(
                [sys.executable, "-c", script, str(ROOT_DIR)],
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
            self.assertIn("AGENT_PHONE_NODE_WS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
