"""Phase 1.4 tests for Assistant UI page, DeviceCard AI Control pill, Tray AI controls, and agent WebSocket ai.* wiring."""
from __future__ import annotations

import json
import os
import subprocess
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

import tray
from ui.components import DeviceCard
from ui.pages.assistant import AssistantPage


class _MockAssistantController:
    def __init__(self) -> None:
        self.enabled = False
        self.duration: int | None = None
        self.submitted: list[tuple[str, str, str, str]] = []
        self.stops = 0
        self.confirm_replies: list[tuple[str, bool]] = []
        self.pending_confirm: dict | None = None
        self.doctor_calls: list[bool] = []
        self.voice_listening = False
        self.voice_muted = False
        self.ptt_calls = 0

    def get_voice_state(self) -> dict:
        state = "muted" if self.voice_muted else ("listening" if self.voice_listening else "idle")
        return {"listening": self.voice_listening, "muted": self.voice_muted, "state": state, "detail": ""}

    def set_voice_listening(self, enabled: bool) -> dict:
        self.voice_listening = bool(enabled)
        return {"ok": True}

    def set_voice_muted(self, muted: bool) -> None:
        self.voice_muted = bool(muted)

    def trigger_push_to_talk(self) -> dict:
        self.ptt_calls += 1
        return {"ok": True}

    def get_assistant_snapshot(self) -> dict:
        return {
            "master_switch": {"enabled": self.enabled, "remaining_s": self.duration * 60 if (self.enabled and self.duration) else None},
            "budget": {"requests": 3, "daily_request_budget": 500, "total_tokens": 420},
            "targets": ["pc", "phone"],
            "latest_task": {
                "task_id": "t-1",
                "state": "done" if self.submitted else "idle",
                "title": self.submitted[-1][0] if self.submitted else "",
                "steps": ["Ran battery tool", "82%"] if self.submitted else [],
                "summary": "Battery is 82%." if self.submitted else "Ready.",
            },
            "latest_say": "Battery is 82%." if self.submitted else "Ready.",
            "pending_confirm": self.pending_confirm,
            "voice": self.get_voice_state(),
        }

    def set_assistant_enabled(self, enabled: bool, duration_minutes: int | None = None) -> None:
        self.enabled = bool(enabled)
        self.duration = duration_minutes

    def run_assistant_task(self, text: str, target: str = "pc", mode: str = "dry-run", scope: str = "private") -> dict:
        self.submitted.append((text, target, mode, scope))
        return {"ok": True}

    def stop_assistant(self) -> None:
        self.stops += 1

    def reply_assistant_confirm(self, confirm_id: str, approve: bool) -> None:
        self.confirm_replies.append((confirm_id, bool(approve)))
        self.pending_confirm = None

    def run_assistant_doctor(self, pick: bool = False) -> str:
        self.doctor_calls.append(pick)
        return "[OK  ] api_key: env\n[OK  ] planner_model: gemini-test"

    def get_assistant_audit(self, limit: int = 40) -> list[dict]:
        return [{"ts": "2026-12-17T12:00:00Z", "event": "task_done", "decision": "allow", "risk": "R0", "summary": "OK"}]


class AssistantUIAndTrayTests(unittest.TestCase):
    def test_tray_ai_control_and_stop(self) -> None:
        ai_state = {"enabled": False, "remaining_s": None}
        voice_state = {"listening": False, "muted": False, "state": "idle"}
        toggled: list[int | None] = []
        stopped: list[bool] = []
        opened: list[str | None] = []
        voice_toggled: list[bool] = []
        ptt_triggered: list[bool] = []

        icon = tray.TrayIcon(
            on_quit=lambda: None,
            on_open_app=lambda v=None: opened.append(v),
            on_toggle_ai=lambda mins=None: (toggled.append(mins), ai_state.__setitem__("enabled", mins != -1)),
            get_ai_state=lambda: dict(ai_state),
            on_stop_ai=lambda: stopped.append(True),
            on_toggle_voice=lambda: (voice_toggled.append(True), voice_state.__setitem__("listening", not voice_state["listening"])),
            get_voice_state=lambda: dict(voice_state),
            on_push_to_talk=lambda: ptt_triggered.append(True),
        )
        self.assertEqual(icon._ai_line(), "AI Control: OFF")
        self.assertEqual(icon._voice_line(), "Voice Wake: Off")
        icon._toggle_ai(15)
        self.assertEqual(toggled, [15])
        ai_state["remaining_s"] = 900
        self.assertIn("AI Control: ON", icon._ai_line())
        icon._toggle_voice()
        self.assertEqual(voice_toggled, [True])
        self.assertIn("Listening", icon._voice_line())
        icon._push_to_talk()
        self.assertEqual(ptt_triggered, [True])
        icon._stop_ai()
        self.assertEqual(stopped, [True])
        icon._open_app("assistant")
        self.assertEqual(opened, ["assistant"])

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter required")
    def test_assistant_page_and_device_card_ai_control(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("No display available")
        try:
            root.withdraw()
            ctrl = _MockAssistantController()
            toasts: list[tuple[str, str]] = []
            frame = tk.Frame(root)
            page = AssistantPage(frame, ctrl, on_toast=lambda msg, tone: toasts.append((msg, tone)))

            # Master switch toggle
            page._set_switch(True, 15)
            self.assertTrue(ctrl.enabled)
            self.assertEqual(ctrl.duration, 15)
            page.refresh()
            self.assertIn("ON", page.switch_pill.cget("text"))

            # Prompt submit & stop
            page.prompt_var.set("What is my laptop battery?")
            page.mode_var.set("background")
            page._submit_prompt()
            self.assertEqual(ctrl.submitted[-1], ("What is my laptop battery?", "pc", "background", "private"))
            page._stop_all()
            self.assertEqual(ctrl.stops, 1)

            # Confirmation dialog approve/deny
            cfm_payload = {
                "confirm_id": "cfm-ui-1",
                "task_id": "t-1",
                "summary": "Lock your PC",
                "risk": "R2",
                "countdown_s": 10,
                "node": "pc",
            }
            ctrl.pending_confirm = cfm_payload
            page.show_confirmation(cfm_payload)
            root.update()
            page._answer_confirm(False)
            self.assertEqual(ctrl.confirm_replies, [("cfm-ui-1", False)])

            # Audit refresh
            page._refresh_audit()
            self.assertIn("task_done", page.diag_box.get("1.0", "end"))

            # Voice Wake / Mute / PTT controls
            page._toggle_voice()
            self.assertTrue(ctrl.voice_listening)
            page.refresh()
            self.assertIn("Listening", page.voice_pill.cget("text"))
            page._toggle_mute()
            self.assertTrue(ctrl.voice_muted)
            page.refresh()
            self.assertIn("Muted", page.voice_pill.cget("text"))
            page._trigger_ptt()
            self.assertEqual(ctrl.ptt_calls, 1)

            # DeviceCard renders AI Control pill and toggles it
            toggled_perms: list[dict] = []
            card = DeviceCard(
                root,
                {"id": "d1", "name": "Pixel", "preset": "Standard", "expires_label": "Never", "permissions": {"input": True}},
                narrow=False,
                on_preset=lambda *_a: None,
                on_perm_toggle=lambda _did, p: toggled_perms.append(p),
                on_revoke=lambda *_a: None,
            )
            btns = [
                w
                for f in card.winfo_children()
                if isinstance(f, tk.Frame)
                for w in f.winfo_children()
                if isinstance(w, (tk.Button, tk.Label))
            ]
            ai_btns = [w for w in btns if "AI Control" in str(w.cget("text"))]
            self.assertEqual(len(ai_btns), 1)
            ai_btns[0].invoke()
            self.assertTrue(toggled_perms[-1]["ai_control"])
        finally:
            root.destroy()

    def test_agent_websocket_routes_ai_messages_isolated_process(self) -> None:
        script = r'''
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(sys.argv[1])
sys.path.insert(0, str(ROOT))

import agent
from assistant.protocol import make_envelope
from assistant.providers.fake import FakeProvider

async def main():
    pin = agent.pairing.current_pin
    tok, err = agent.pairing.try_pin(pin, device_name="PhoneTest", preset="standard")
    assert err is None and tok
    dev_id = agent.pairing.verify_token_device(tok)
    assert dev_id
    agent.pairing.set_device_permissions(dev_id, {"ai_control": True})

    fake = FakeProvider()
    fake.queue_tool_call("power", {"action": "lock"}, call_id="c1")
    agent.assistant_hub = None
    hub = agent.get_or_create_assistant_hub(provider_override=fake)
    hub.set_master_switch(True, 15)
    await hub.start()

    # Fake WebSocket simulating authenticated mobile client
    class FakeWS:
        def __init__(self, msgs):
            self.msgs = list(msgs)
            self.sent = []
            self.remote_address = ("192.168.1.50", 54321)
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
    create_msg = json.dumps(make_envelope("ai.session.create", "i1", {
        "client": "phone_app", "device_id": dev_id, "platform": "android",
        "capabilities": ["ax"], "mode": "background", "scope": "private"
    }, session="", ts=now))
    task_msg = json.dumps(make_envelope("ai.task.start", "i2", {
        "text": "Lock my laptop", "origin": "text", "target": "laptop", "mode": "background", "lang": "en"
    }, session="", ts=now))
    # Give hub time to emit confirm request, then close socket -> pending confirm auto-denies cleanly
    ws = FakeWS([
        json.dumps({"type": "auth", "token": tok, "no_screen": True}),
        create_msg,
        task_msg,
        0.25,
    ])
    await agent.handle_client(ws)
    decoded = [json.loads(x) for x in ws.sent if isinstance(x, str)]
    types = [m.get("type") for m in decoded]
    assert "auth_ok" in types, types
    assert "ai.session.created" in types, types
    assert "ai.confirm.request" in types, types
    assert not any(m.get("type") == "ai.error" for m in decoded), decoded
    await hub.stop()

asyncio.run(main())
print("AGENT_AI_WIRING_OK")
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
            self.assertIn("AGENT_AI_WIRING_OK", proc.stdout)

    def test_agent_binary_audio_in_routes_to_hub_and_preserves_file_upload_isolated_process(self) -> None:
        script = r'''
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(sys.argv[1])
sys.path.insert(0, str(ROOT))

import agent
from assistant.protocol import KIND_AUDIO_IN, encode_binary_frame, make_envelope
from assistant.providers.base import TranscriptionResult
from assistant.providers.fake import FakeProvider

async def main():
    pin = agent.pairing.current_pin
    tok, err = agent.pairing.try_pin(pin, device_name="PhoneVoice", preset="standard")
    assert err is None and tok
    dev_id = agent.pairing.verify_token_device(tok)
    assert dev_id
    agent.pairing.set_device_permissions(dev_id, {"ai_control": True, "files": True})

    fake = FakeProvider()
    fake.queue_transcription(TranscriptionResult(text="Open Chrome", language="en"))
    agent.assistant_hub = None
    hub = agent.get_or_create_assistant_hub(provider_override=fake)
    hub.set_master_switch(True, 15)
    await hub.start()

    class FakeWS:
        def __init__(self, msgs):
            self.msgs = list(msgs)
            self.sent = []
            self.remote_address = ("192.168.1.51", 54322)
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
    pcm_chunk = encode_binary_frame(KIND_AUDIO_IN, now, 1, b"\x05\x00" * 160)
    ws = FakeWS([
        json.dumps({"type": "auth", "token": tok, "no_screen": True}),
        json.dumps(make_envelope("ai.wake", "w1", {"score": 0.9, "ts": now, "phrase": "hey agent"}, session="", ts=now)),
        pcm_chunk,
        json.dumps(make_envelope("ai.audio.end", "ae1", {"sample_rate": 16000, "duration_ms": 20}, session="", ts=now + 0.05)),
        json.dumps({"type": "file_meta", "name": "hello.txt", "size": 5}),
        b"HELLO",
        0.15,
    ])
    await agent.handle_client(ws)
    decoded = [json.loads(x) for x in ws.sent if isinstance(x, str)]
    types = [m.get("type") for m in decoded]
    assert "ai.say" in types and any("Open Chrome" in m.get("data", {}).get("text", "") for m in decoded if m.get("type") == "ai.say"), decoded
    assert "file_done" in types, decoded
    await hub.stop()

asyncio.run(main())
print("AGENT_BINARY_AUDIO_AND_FILE_OK")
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
            self.assertIn("AGENT_BINARY_AUDIO_AND_FILE_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
