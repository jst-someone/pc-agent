"""Phase 6 tests: continuous session, follow-up window, unified entry points, ai.task.steer, barge-in, Hindi/Hinglish."""
from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import struct
import sys
import unittest

PC_AGENT_DIR = Path(__file__).resolve().parent.parent
if str(PC_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(PC_AGENT_DIR))

from assistant.brain import ContextMemory
from assistant.config import AssistantConfig
from assistant.hub import AssistantHub
from assistant.instant import format_user_correction, is_end_session_phrase, is_steering_phrase
from assistant.nodes import FakeNode
from assistant.protocol import make_envelope, validate_envelope
from assistant.providers.base import AssistantProvider, DecisionResult, ModelInfo, PlannerTurn, TranscriptionResult
from assistant.session import ConversationSession, sanitize_spoken_progress
from assistant.voice.audio import FakeAudioSource
from assistant.voice.pipeline import VoicePipeline
from assistant.voice.tts import FakeTTS
from assistant.voice.wake import FakeWakeEngine


def _speech_pcm(chunks: int = 1, amp: int = 4000, samples_per_chunk: int = 1280) -> bytes:
    total = samples_per_chunk * chunks
    samples = [int(amp * math.sin(2.0 * math.pi * 440.0 * i / 16000.0)) for i in range(total)]
    return struct.pack("<" + "h" * total, *samples)


class _SteeringFakeProvider(AssistantProvider):
    """Records every prompt sent by the planner and echoes Notepad typing plans."""

    def __init__(self, transcript_text: str = "actually type goodbye") -> None:
        self.prompts: list[str] = []
        self.transcript_text = transcript_text

    async def transcribe(
        self,
        *,
        audio_pcm16: bytes,
        sample_rate: int = 16000,
        language_hint: str = "auto",
        model: str = "",
    ) -> TranscriptionResult:
        return TranscriptionResult(text=self.transcript_text, language="en")

    async def plan_step(self, *, system_prompt, messages, tools, frames=None, model=""):
        user_txt = "\n".join(str(m.get("text") or "") for m in messages if m.get("role") == "user")
        self.prompts.append(user_txt)
        lower = user_txt.lower()
        if "user correction:" in lower and "goodbye" in lower:
            return PlannerTurn(
                text='TYPE "goodbye"',
                say="Typed goodbye.",
                done="Typed goodbye.",
            )
        if "open notepad" in lower and "hello" in lower:
            return PlannerTurn(
                text='OPEN "notepad"\nTYPE "hello"',
                say="Opened Notepad and typed hello.",
                done="Opened Notepad and typed hello.",
            )
        return PlannerTurn(done="Done.", say="Done.")

    async def decide(self, *, prompt: str, context=None, model: str = "") -> DecisionResult:
        return DecisionResult(is_for_me=True, risk=1)

    async def list_models(self) -> list[ModelInfo]:
        return []


class _FakePairing:
    def __init__(self, ai_control: bool = True) -> None:
        self.ai_control = ai_control

    def get_device_permissions(self, _device_id: str) -> dict[str, bool]:
        return {"ai_control": self.ai_control, "ai_drive": False, "terminal": False}


class _SpeakingFakeTTS(FakeTTS):
    def __init__(self) -> None:
        super().__init__()
        self._speaking = False
        self.stopped_count = 0

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    @is_speaking.setter
    def is_speaking(self, val: bool) -> None:
        self._speaking = bool(val)

    def speak(self, text: str, *, lang: str = "auto") -> None:
        self.spoken.append((text, lang))

    def stop(self) -> None:
        self._speaking = False
        self.stopped_count += 1


class Phase6SessionAndSteeringTests(unittest.IsolatedAsyncioTestCase):
    def test_protocol_steer_fixtures_and_schema(self):
        valid_path = PC_AGENT_DIR / "protocol" / "fixtures" / "valid" / "ai.task.steer.json"
        invalid_path = PC_AGENT_DIR / "protocol" / "fixtures" / "invalid" / "bad_task_steer_missing_task_id.json"
        valid_env = json.loads(valid_path.read_text(encoding="utf-8"))
        invalid_env = json.loads(invalid_path.read_text(encoding="utf-8"))

        validate_envelope(valid_env)
        with self.assertRaises(Exception):
            validate_envelope(invalid_env)

    def test_conversation_session_follow_up_and_progress_sanitization(self):
        now = [100.0]
        sess = ConversationSession("s1", follow_up_window_s=8.0, progress_interval_s=5.0, _clock=lambda: now[0])
        self.assertFalse(sess.in_follow_up())
        self.assertTrue(sess.open_follow_up())
        self.assertTrue(sess.in_follow_up())
        now[0] = 107.5
        self.assertTrue(sess.in_follow_up())
        now[0] = 108.1
        self.assertFalse(sess.in_follow_up())

        # follow_up_window_s=0 disables follow-up entirely
        disabled = ConversationSession("s2", follow_up_window_s=0.0, _clock=lambda: now[0])
        self.assertFalse(disabled.open_follow_up())
        self.assertFalse(disabled.in_follow_up())

        # Progress throttle ~5s and never speaks IDs / secrets / OTPs
        p1 = sess.should_speak_progress(
            "Opening Notepad task-abc12345 12345678-1234-5678-1234-567812345678 token=SECRET999 otp 482910"
        )
        self.assertIsNotNone(p1)
        assert p1 is not None
        self.assertNotIn("task-abc12345", p1)
        self.assertNotIn("SECRET999", p1)
        self.assertNotIn("482910", p1)
        self.assertNotIn("12345678-1234", p1)

        # Within 5s -> suppressed
        now[0] = 111.0
        self.assertIsNone(sess.should_speak_progress("Still working"))
        # After 5s -> allowed
        now[0] = 113.5
        self.assertEqual(sess.should_speak_progress("Typing text"), "Typing text")

    def test_hindi_hinglish_end_and_steering_phrases(self):
        for end_txt in ("that's all", "nothing else", "bas", "bas itna hi", "kuch nahi", "ho gaya", "बस इतना ही", "हो गया"):
            self.assertTrue(is_end_session_phrase(end_txt), f"Expected end phrase: {end_txt}")
        for steer_txt in (
            "actually type goodbye",
            "instead open Calculator",
            "no wait close that",
            "nahi goodbye likho",
            "ruko, iske badle calculator kholo",
            "balki Notepad band karo",
            "नहीं, अलविदा लिखो",
            "इसके बदले कैलकुलेटर खोलो",
        ):
            self.assertTrue(is_steering_phrase(steer_txt), f"Expected steering phrase: {steer_txt}")
        self.assertFalse(is_steering_phrase("bas itna hi"))
        self.assertEqual(format_user_correction("nahi goodbye likho"), "User correction: nahi goodbye likho")

    def test_context_memory_tracks_active_task_id(self):
        mem = ContextMemory()
        mem.set_active_task("task-101")
        self.assertEqual(mem.active_task_id, "task-101")
        mem.add(user_text="open notepad", target_device="pc", summary="opened", task_id="task-101")
        self.assertEqual(mem.recent()[0].task_id, "task-101")
        mem.clear_active_task("other-task")
        self.assertEqual(mem.active_task_id, "task-101")
        mem.clear_active_task("task-101")
        self.assertIsNone(mem.active_task_id)

    async def test_steer_from_voice_typed_and_phone_and_permission_gate(self):
        for origin, is_remote, ai_control, want_allowed in (
            ("voice", False, True, True),
            ("text", False, True, True),
            ("phone", True, True, True),
            ("phone", True, False, False),
        ):
            cfg = AssistantConfig()
            cfg.assistant.enabled = True
            cfg.assistant.default_mode = "background"
            cfg.assistant.follow_up_window_s = 8.0
            prov = _SteeringFakeProvider()
            hub = AssistantHub(config=cfg, provider=prov, pairing=_FakePairing(ai_control=ai_control))
            hub.set_master_switch(True, None, persist=False)
            node = FakeNode(device_id="pc-local", platform="windows")
            hub.register_node(node)

            sent: list[dict] = []

            async def _send(env):
                sent.append(env)

            sess, _ = await hub.create_session(
                client="phone_app" if is_remote else "pc_ui",
                device_id="phone-1" if is_remote else "local_pc",
                platform="android" if is_remote else "windows",
                is_remote=is_remote,
                send_fn=_send,
            )

            # First task: open Notepad and type hello (if allowed)
            if want_allowed:
                start_env = await hub._handle_task_start(
                    sess,
                    {"text": "open Notepad and type hello", "origin": origin, "target": "pc", "mode": "background"},
                    await_completion=True,
                )
                tid = start_env["data"]["task_id"]
                steer_env = make_envelope(
                    "ai.task.steer",
                    "st-1",
                    {"task_id": tid, "text": "actually type goodbye", "origin": origin},
                    session=sess.session_id,
                    ts=1734500100.0,
                )
                res = await hub.handle_envelope(
                    steer_env, session=sess, is_remote=is_remote, device_id=sess.device_id, send_fn=_send
                )
                self.assertIsNotNone(res)
                # Wait briefly for steered task execution
                await asyncio.sleep(0.08)
                self.assertTrue(
                    any("user correction: actually type goodbye" in p.lower() for p in prov.prompts),
                    msg=f"origin={origin} prompts={prov.prompts}",
                )
            else:
                steer_env = make_envelope(
                    "ai.task.steer",
                    "st-deny",
                    {"task_id": "task-missing", "text": "actually type goodbye", "origin": origin},
                    session=sess.session_id,
                    ts=1734500100.0,
                )
                res = await hub.handle_envelope(
                    steer_env, session=sess, is_remote=True, device_id="phone-1", send_fn=_send
                )
                self.assertIsNotNone(res)
                self.assertTrue(
                    any(m.get("type") == "ai.task.error" and m.get("data", {}).get("code") == "ai_control_not_granted" for m in sent),
                    msg=f"Expected Phase 2 ai_control_not_granted refusal, got {sent}",
                )

    async def test_barge_in_stops_tts_and_follow_up_skips_wake(self):
        now = [10.0]
        audio = FakeAudioSource()
        wake = FakeWakeEngine()
        tts = _SpeakingFakeTTS()
        prov = _SteeringFakeProvider(transcript_text="that's all")
        transcripts: list[tuple[str, str, str]] = []

        async def _on_tr(txt, origin, lang):
            transcripts.append((txt, origin, lang))

        pipe = VoicePipeline(
            audio_source=audio,
            wake_engine=wake,
            provider=prov,
            tts=tts,
            follow_up_window_s=8.0,
            clock=lambda: now[0],
            on_transcript=_on_tr,
        )
        pipe.listening = True
        pipe.muted = False

        # Barge-in while TTS is speaking stops TTS and opens capture without wake phrase
        tts.is_speaking = True
        pipe._on_audio_chunk(_speech_pcm())
        self.assertEqual(tts.stopped_count, 1)
        self.assertEqual(pipe.state, "capturing")
        pipe._accumulator = None

        # Follow-up window opens after spoken reply and captures next utterance without wake phrase
        # Advance clock past the 0.6s post-TTS acoustic echo guard.
        pipe.handle_say("Opened Notepad.", speak=True)
        self.assertTrue(pipe.in_follow_up())
        now[0] += 0.7
        pipe._on_audio_chunk(_speech_pcm())
        self.assertEqual(pipe.state, "capturing")
        self.assertEqual(pipe._pending_origin, "follow_up")

        # End-session phrase closes follow-up cleanly
        await pipe._handle_captured_clip(b"\x00" * 3200, "follow_up", 1.0)
        self.assertFalse(pipe.in_follow_up())
        self.assertEqual(transcripts, [])


if __name__ == "__main__":
    unittest.main()
