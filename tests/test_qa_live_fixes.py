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


if __name__ == "__main__":
    unittest.main()
