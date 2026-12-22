"""Regression tests for live QA 2026-12-22 P0/P1 fixes."""
from __future__ import annotations

import asyncio
import unittest

from assistant.local_info import collect_local_info_summary, is_local_info_query
from assistant.providers.base import AssistantProvider, DecisionResult, ModelInfo, PlannerTurn, TranscriptionResult
from assistant.voice.audio import FakeAudioSource
from assistant.voice.pipeline import VoicePipeline
from assistant.voice.tts import FakeTTS
from assistant.voice.wake import FakeWakeEngine


class _BoomProvider(AssistantProvider):
    async def transcribe(self, *, audio_pcm16: bytes, sample_rate: int = 16000, language_hint: str = "auto", model: str = "") -> TranscriptionResult:
        return TranscriptionResult(text="open notepad", language="en")

    async def plan_step(self, *, system_prompt, messages, tools, frames=None, model=""):
        return PlannerTurn(done="Done.")

    async def decide(self, *, prompt: str, context=None, model: str = "") -> DecisionResult:
        return DecisionResult(is_for_me=True, risk=1)

    async def list_models(self) -> list[ModelInfo]:
        return []


class TestQaLiveFixes(unittest.TestCase):
    def test_local_info_instant_queries(self) -> None:
        self.assertTrue(is_local_info_query("check CPU and RAM"))
        self.assertTrue(is_local_info_query("battery status"))
        self.assertFalse(is_local_info_query("open Notepad and type hello"))
        summary = collect_local_info_summary("check CPU and RAM and battery")
        self.assertIn("RAM:", summary)
        self.assertIn("GB", summary)
        self.assertIn("Battery:", summary)
        self.assertIn("%", summary)

    def test_voice_pipeline_never_stuck_thinking_on_error_or_mute(self) -> None:
        async def _run() -> None:
            async def _failing_transcript(text: str, origin: str, lang: str) -> None:
                raise RuntimeError("boom")

            pipe = VoicePipeline(
                audio_source=FakeAudioSource(),
                wake_engine=FakeWakeEngine(),
                provider=_BoomProvider(),
                tts=FakeTTS(),
                on_transcript=_failing_transcript,
            )
            pipe.listening = True
            pipe.muted = False
            pipe._worker_task = asyncio.create_task(pipe._process_loop())
            pipe._queue.put_nowait((b"\x00" * 3200, "voice", 1.0))
            await asyncio.sleep(0.08)
            self.assertNotEqual(pipe.state, "thinking")
            self.assertEqual(pipe.state, "listening")
            await pipe.stop()

            # Also when muted mid-task -> resets to "muted" instead of stuck "thinking"
            async def _mute_mid_task(text: str, origin: str, lang: str) -> None:
                pipe2.muted = True

            pipe2 = VoicePipeline(
                audio_source=FakeAudioSource(),
                wake_engine=FakeWakeEngine(),
                provider=_BoomProvider(),
                tts=FakeTTS(),
                on_transcript=_mute_mid_task,
            )
            pipe2.listening = True
            pipe2.muted = False
            await pipe2._handle_captured_clip(b"\x00" * 3200, "voice", 1.0)
            self.assertEqual(pipe2.state, "muted")

        asyncio.run(_run())

    def test_devices_default_expiry_and_pairing_copy_disabled(self) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        devices_src = (root / "ui" / "pages" / "devices.py").read_text(encoding="utf-8")
        self.assertIn('self.exp_var = tk.StringVar(value="7 days")', devices_src)
        pairing_src = (root / "ui" / "pages" / "pairing.py").read_text(encoding="utf-8")
        self.assertIn('self._copy_pin_btn.configure(state="disabled")', pairing_src)
        self.assertIn('self._copy_link_btn.configure(state="disabled")', pairing_src)

    def test_dry_run_wording_has_no_raw_dict(self) -> None:
        from pathlib import Path

        brain_src = (Path(__file__).resolve().parent.parent / "assistant" / "brain.py").read_text(encoding="utf-8")
        self.assertIn("Dry-run: would {friendly} (no action performed).", brain_src)
        self.assertNotIn("would run {name} with {args}", brain_src)

    def test_voice_pipeline_stop_from_worker_and_concurrent_no_recursion(self) -> None:
        async def _run() -> None:
            seen: list[str] = []

            async def _on_transcript(text: str, origin: str, lang: str) -> None:
                seen.append(text)

            pipe = VoicePipeline(
                audio_source=FakeAudioSource(),
                wake_engine=FakeWakeEngine(),
                provider=_BoomProvider(),
                tts=FakeTTS(),
                chime_enabled=False,
                on_transcript=_on_transcript,
            )
            # 1) Single-shot PTT completes and calls self.stop() from inside _worker_task
            await pipe.start_push_to_talk()
            worker = pipe._worker_task
            self.assertIsNotNone(worker)
            pipe._enqueue_clip(b"\x00" * 3200, "voice", 1.0)
            await asyncio.wait_for(worker, timeout=2.0)  # type: ignore[arg-type]
            self.assertEqual(seen, ["open notepad"])
            self.assertIsNone(pipe._worker_task)
            self.assertFalse(pipe.listening)
            self.assertEqual(pipe.state, "idle")

            # Subsequent external stop() (like toggling Wake off in agent.py) must be a safe no-op
            await pipe.stop()
            self.assertEqual(pipe.state, "idle")

            # 2) Starting wake listening again creates a clean worker, and concurrent stops never recurse
            await pipe.start()
            self.assertTrue(pipe.listening)
            self.assertIsNotNone(pipe._worker_task)
            await asyncio.gather(pipe.stop(), pipe.stop(), pipe.stop())
            self.assertIsNone(pipe._worker_task)
            self.assertFalse(pipe.listening)
            self.assertEqual(pipe.state, "idle")

            # 3) Stopping mid-PTT worker from outside while worker itself is about to stop
            async def _slow_transcript(text: str, origin: str, lang: str) -> None:
                await asyncio.sleep(0.05)

            pipe.on_transcript = _slow_transcript
            await pipe.start_push_to_talk()
            pipe._enqueue_clip(b"\x00" * 3200, "voice", 1.0)
            await asyncio.sleep(0.01)
            await asyncio.gather(pipe.stop(), pipe.stop())
            self.assertIsNone(pipe._worker_task)
            self.assertEqual(pipe.state, "idle")

        asyncio.run(_run())

    def test_reply_modality_voice_text_and_kokoro_missing_fallback(self) -> None:
        from unittest.mock import patch
        from assistant.instant import detect_reply_modality, should_speak_reply
        from assistant.voice.tts import KokoroTTS

        # Detection: English + Hindi/Hinglish + no false positives
        self.assertIsNone(detect_reply_modality("open notepad and type hello"))
        self.assertIsNone(detect_reply_modality("search for voice recorder"))
        self.assertEqual(detect_reply_modality("check battery, reply in text"), "text")
        self.assertEqual(detect_reply_modality("check battery in text please"), "text")
        self.assertEqual(detect_reply_modality("tell me the time, don't speak"), "text")
        self.assertEqual(detect_reply_modality("battery batao, likh kar"), "text")
        self.assertEqual(detect_reply_modality("check CPU, answer in voice"), "voice")
        self.assertEqual(detect_reply_modality("what is the time in voice"), "voice")
        self.assertEqual(detect_reply_modality("read it aloud"), "voice")
        self.assertEqual(detect_reply_modality("battery batao bolkar"), "voice")

        # Resolution policy under default speak_replies='voice_only'
        self.assertTrue(should_speak_reply("what is my battery", "voice", "voice_only"))
        self.assertTrue(should_speak_reply("what is my battery", "wake", "voice_only"))
        self.assertTrue(should_speak_reply("what is my battery", "follow_up", "voice_only"))
        self.assertFalse(should_speak_reply("what is my battery, reply in text", "voice", "voice_only"))
        self.assertFalse(should_speak_reply("what is my battery", "typed", "voice_only"))
        self.assertTrue(should_speak_reply("what is my battery, answer in voice", "typed", "voice_only"))
        # Global 'off' always mutes
        self.assertFalse(should_speak_reply("what is my battery, answer in voice", "voice", "off"))
        # Under 'always', explicit 'in text' still suppresses speech
        self.assertFalse(should_speak_reply("what is my battery, reply in text", "typed", "always"))

        # Pipeline respects resolved speak=False even if speak_replies='always'
        tts_rec = FakeTTS()
        pipe = VoicePipeline(
            audio_source=FakeAudioSource(),
            wake_engine=FakeWakeEngine(),
            provider=_BoomProvider(),
            tts=tts_rec,
            speak_replies="always",
        )
        pipe.handle_say("Text only reply", speak=False, lang="en")
        self.assertEqual(tts_rec.spoken, [])
        pipe.handle_say("Spoken reply", speak=True, lang="en")
        self.assertEqual(len(tts_rec.spoken), 1)

        # KokoroTTS falls back immediately to SAPI fallback when kokoro_worker.py is missing
        fb = FakeTTS()
        k = KokoroTTS(python_exe=__file__, fallback=fb)
        with patch.object(k, "_worker_script_path", return_value="C:/nonexistent/kokoro_worker.py"):
            k.speak("Hello from fallback", lang="en")
        self.assertEqual(len(fb.spoken), 1)
        self.assertIn("Hello from fallback", fb.spoken[0][0])

        # build_exe.ps1 must bundle kokoro_worker.py
        from pathlib import Path
        build_ps1 = (Path(__file__).resolve().parent.parent / "build_exe.ps1").read_text(encoding="utf-8")
        self.assertIn("kokoro_worker.py", build_ps1)


if __name__ == "__main__":
    unittest.main()
