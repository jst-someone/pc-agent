import asyncio
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from unittest.mock import patch

from assistant.providers.base import ProviderError, TranscriptionResult
from assistant.providers.fake import FakeProvider
from assistant.voice import (
    CHUNK_BYTES,
    FakeAudioSource,
    FakeTTS,
    FakeWakeEngine,
    VoicePipeline,
    VoicePrintStore,
    WindowsSpeechWakeEngine,
    WakeTuning,
    extract_log_mel_features,
    make_pcm16_silence,
    make_pcm16_speech_like,
)


def _synth_vowel_consonant_pcm(ms: int = 650, amplitude: int = 2400) -> bytes:
    """Deterministic speech-like phrase ending in a high-frequency sibilant tail."""
    import math

    samples = int(16000 * ms / 1000)
    out = bytearray(samples * 2)
    tail_start = int(samples * 0.72)
    for i in range(samples):
        if i < tail_start:
            val = int(amplitude * (0.65 * math.sin(2 * math.pi * 240 * i / 16000) + 0.35 * math.sin(2 * math.pi * 520 * i / 16000)))
        else:
            # /ks/ sibilant alternating polarity
            val = int(amplitude * 0.45 * math.sin(2 * math.pi * 4100 * i / 16000))
        struct.pack_into("<h", out, i * 2, max(-32767, min(32767, val)))
    return bytes(out)


class IphoneWakeTests(unittest.TestCase):
    def test_voiceprint_enroll_and_dtw_match_even_at_lower_volume(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = VoicePrintStore(Path(tmp) / "vp.json", threshold=0.72)
            sample = _synth_vowel_consonant_pcm(650, amplitude=3000)
            self.assertGreater(extract_log_mel_features(sample).shape[0], 10)
            self.assertTrue(store.add_sample_pcm16(sample))
            self.assertEqual(store.count(), 1)

            # Same phrase spoken much quieter should still match strongly
            quieter = _synth_vowel_consonant_pcm(680, amplitude=550)
            sim = store.match(quieter)
            self.assertGreaterEqual(sim, 0.72)

            # Pure 440Hz tone has different spectral distribution than enrolled phrase
            other = make_pcm16_speech_like(650, amplitude=2500)
            other_sim = store.match(other)
            self.assertGreater(sim, other_sim)

    def test_two_turn_siri_followup_opens_capture_when_wake_phrase_spoken_alone(self):
        async def _run():
            audio = FakeAudioSource()
            wake = FakeWakeEngine(sensitivity=0.5, cooldown_s=0.1)
            provider = FakeProvider()
            provider.queue_transcription(TranscriptionResult(text="Hey Onyx", language="en"))
            provider.queue_transcription(TranscriptionResult(text="check RAM", language="en"))
            transcripts: list[str] = []

            async def _on_tr(text: str, _origin: str, _lang: str) -> None:
                transcripts.append(text)

            pipe = VoicePipeline(
                audio_source=audio,
                wake_engine=wake,
                provider=provider,
                tts=FakeTTS(),
                wake_phrase="hey onyx",
                chime_enabled=False,
                on_transcript=_on_tr,
            )
            await pipe.start()
            try:
                wake.queue_score(0.95)
                audio.emit_chunk(make_pcm16_speech_like(80, amplitude=2200))
                # Speak wake phrase ("Hey Onyx") + pause 1s
                for _ in range(4):
                    audio.emit_chunk(make_pcm16_speech_like(80, amplitude=2200))
                for _ in range(12):
                    audio.emit_chunk(make_pcm16_silence(80))
                await asyncio.sleep(0.08)
                # Because "Hey Onyx" alone stripped to "", pipeline re-armed CAPTURING for command!
                self.assertEqual(pipe.state, "capturing")
                self.assertEqual(transcripts, [])

                # Now speak command after chime without saying "Hey Onyx" again
                for _ in range(4):
                    audio.emit_chunk(make_pcm16_speech_like(80, amplitude=2200))
                for _ in range(12):
                    audio.emit_chunk(make_pcm16_silence(80))
                await asyncio.sleep(0.08)
                self.assertEqual(transcripts, ["check RAM"])
            finally:
                await pipe.stop()

        asyncio.run(_run())

    @unittest.skipUnless(sys.platform == "win32", "Windows SAPI test")
    def test_windows_speech_wake_engine_stage1_and_voiceprint_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = VoicePrintStore(Path(tmp) / "vp.json", threshold=0.72)
            sample = _synth_vowel_consonant_pcm(600, amplitude=2200)
            self.assertTrue(store.add_sample_pcm16(sample))

            fake_clock = [0.0]
            eng = WindowsSpeechWakeEngine(
                wake_phrase="hey onyx",
                sensitivity=0.5,
                cooldown_s=1.0,
                clock=lambda: fake_clock[0],
                voiceprint_store=store,
                tuning=WakeTuning.legacy(),  # voiceprint-bypass behaviour is the legacy preset; strict never bypasses SAPI
            )
            hits: list[float] = []
            eng.start(hits.append)
            try:
                # Silence updates noise floor without triggering
                for _ in range(6):
                    fake_clock[0] += 0.08
                    eng.process_chunk(make_pcm16_silence(80))
                self.assertEqual(hits, [])

                # Speaking enrolled phrase at conversational volume triggers Stage 1 -> Stage 2
                padded = _synth_vowel_consonant_pcm(620, amplitude=750) + make_pcm16_silence(320)
                for i in range(0, len(padded), CHUNK_BYTES):
                    fake_clock[0] += 0.08
                    chunk = padded[i : i + CHUNK_BYTES]
                    if len(chunk) == CHUNK_BYTES:
                        eng.process_chunk(chunk)
                deadline = time.monotonic() + 2.0
                while not hits and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertEqual(len(hits), 1)
                self.assertGreaterEqual(hits[0], 0.72)
            finally:
                eng.stop()

    def test_provider_error_exposes_message_and_pipeline_recovers_on_stt_failure(self):
        err = ProviderError("Gemini unreachable")
        self.assertEqual(err.message, "Gemini unreachable")

        class _FailingProvider(FakeProvider):
            async def transcribe(self, **kwargs):
                raise ProviderError("DNS timeout")

        transcripts: list[tuple[str, str, str]] = []
        tts = FakeTTS()
        source = FakeAudioSource()
        wake = FakeWakeEngine()

        async def _run():
            async def _on_transcript(text: str, origin: str, lang: str):
                transcripts.append((text, origin, lang))

            pipeline = VoicePipeline(
                provider=_FailingProvider(),
                audio_source=source,
                wake_engine=wake,
                tts=tts,
                on_transcript=_on_transcript,
                chime_enabled=False,
            )
            pipeline.listening = True
            with patch("assistant.voice.wake.recognize_clip_sapi", return_value="check battery"):
                await pipeline._handle_captured_clip(make_pcm16_speech_like(120), "voice", 0.9)
            self.assertEqual(transcripts, [("check battery", "voice", "auto")])
            self.assertEqual(pipeline.state, "listening")

            with patch("assistant.voice.wake.recognize_clip_sapi", return_value=""):
                await pipeline._handle_captured_clip(make_pcm16_speech_like(120), "voice", 0.9)
            self.assertEqual(pipeline.state, "listening")
            self.assertTrue(any("Gemini" in msg for msg, _lang in tts.spoken))

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
