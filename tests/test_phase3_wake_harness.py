"""Milestone 3.1 tests: wake phrase unification, no silent hey_jarvis fallback, and WAV evaluation harness."""
from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock
import wave

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.config import AssistantConfig, DEFAULT_WAKE_PHRASE
from assistant.instant import strip_wake_prefix
from assistant.providers.base import TranscriptionResult
from assistant.providers.fake import FakeProvider
from assistant.voice import (
    FakeAudioSource,
    FakeTTS,
    FakeWakeEngine,
    OpenWakeWordEngine,
    VoicePipeline,
)
from assistant.voice.wake import WakeModelUnavailableError, expand_wake_phrases
from tools import wake_eval

try:
    import tkinter as tk

    _probe = tk.Tk()
    _probe.withdraw()
    _probe.destroy()
    _TK_AVAILABLE = True
except Exception:
    tk = None
    _TK_AVAILABLE = False


class WakePhraseAndHarnessTests(unittest.TestCase):
    def test_unified_default_phrase_and_non_default_phrase_end_to_end(self) -> None:
        self.assertEqual(DEFAULT_WAKE_PHRASE, "hey onyx")
        self.assertEqual(AssistantConfig().assistant.wake_phrase, "hey onyx")
        self.assertEqual(strip_wake_prefix("Hey Onyx, open Notepad"), "open Notepad")
        self.assertEqual(OpenWakeWordEngine().wake_phrase, "hey onyx")

        # Non-default configured phrase drives strip_wake_prefix, expand_wake_phrases, chime & VoicePipeline
        self.assertEqual(strip_wake_prefix("Hey Nova, check RAM", "hey nova"), "check RAM")
        self.assertEqual(strip_wake_prefix("Hey Onyx, check RAM", "hey nova"), "Hey Onyx, check RAM")
        self.assertEqual(expand_wake_phrases("hey nova"), ["hey nova", "nova"])

        async def _run() -> None:
            audio = FakeAudioSource()
            wake = FakeWakeEngine(sensitivity=0.5, cooldown_s=0.0)
            provider = FakeProvider()
            arbitrated: list[str] = []
            transcripts: list[tuple[str, str]] = []
            chimes: list[str] = []

            async def _arb(_score: float, _ts: float, phrase: str) -> bool:
                arbitrated.append(phrase)
                return True

            async def _tr(text: str, origin: str, _lang: str) -> None:
                transcripts.append((origin, text))

            pipe = VoicePipeline(
                audio_source=audio,
                wake_engine=wake,
                provider=provider,
                tts=FakeTTS(),
                wake_phrase="hey nova",
                chime_enabled=True,
                on_wake_arbitrate=_arb,
                on_transcript=_tr,
            )
            self.assertEqual(pipe.state_snapshot()["wake_phrase"], "hey nova")

            with mock.patch("assistant.voice.pipeline.play_wake_chime", side_effect=lambda p="": chimes.append(p)):
                await pipe.start()
                try:
                    wake.queue_score(0.95)
                    audio.emit_chunk(b"\x01\x03" * 1280)
                    provider.queue_transcription(TranscriptionResult(text="Hey Nova, open calc", language="en"))
                    pipe.flush_capture()
                    processed = await pipe.process_pending_once()
                    self.assertTrue(processed)
                finally:
                    await pipe.stop()

            self.assertEqual(chimes, ["hey nova"])
            self.assertEqual(arbitrated, ["hey nova"])
            self.assertEqual(transcripts, [("wake", "open calc")])

        asyncio.run(_run())

    def test_openwakeword_never_silently_falls_back_to_hey_jarvis(self) -> None:
        fake_oww = types.ModuleType("openwakeword")
        fake_oww.MODELS = {"hey_jarvis": {"model_path": "nonexistent.onnx"}}
        fake_oww_model = types.ModuleType("openwakeword.model")
        fake_oww_model.Model = lambda **kw: object()

        with mock.patch.dict(sys.modules, {"openwakeword": fake_oww, "openwakeword.model": fake_oww_model}):
            eng = OpenWakeWordEngine(wake_phrase="hey nova")  # no bundled model; hey onyx v3 is bundled
            with self.assertRaises(WakeModelUnavailableError) as ctx:
                eng.start(lambda _s: None)
            self.assertIn("push-to-talk", str(ctx.exception).lower())

        async def _run_unavail() -> None:
            pipe = VoicePipeline(
                audio_source=FakeAudioSource(),
                wake_engine=FakeWakeEngine(),
                provider=FakeProvider(),
                wake_phrase="hey onyx",
                wake_unavailable=True,
            )
            self.assertEqual(pipe.state_snapshot()["state"], "wake_unavailable")
            self.assertTrue(pipe.state_snapshot()["wake_unavailable"])
            with self.assertRaises(WakeModelUnavailableError):
                await pipe.start()

        asyncio.run(_run_unavail())

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter unavailable")
    def test_assistant_page_shows_dynamic_phrase_and_wake_unavailable_status(self) -> None:
        from ui.pages.assistant import AssistantPage

        class _Ctrl:
            def get_assistant_snapshot(self):
                return {
                    "master_switch": {"enabled": False, "remaining_s": None},
                    "voice": {
                        "listening": False,
                        "muted": False,
                        "state": "wake_unavailable",
                        "wake_unavailable": True,
                        "wake_phrase": "hey nova",
                        "detail": "Wake word unavailable — using push-to-talk",
                    },
                    "targets": ["pc"],
                }

            def get_voice_state(self):
                return self.get_assistant_snapshot()["voice"]

            def get_assistant_audit(self, limit=40):
                return []

        root = tk.Tk()
        root.withdraw()
        try:
            page = AssistantPage(root, _Ctrl(), on_toast=lambda *a: None)
            page.refresh()
            self.assertIn("Hey Nova", page._voice_sub_lbl.cget("text"))
            self.assertEqual(page.voice_pill.cget("text"), "Wake Unavailable (PTT)")
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_wake_eval_harness_reports_metrics_and_resamples_stereo_wav(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            clips = wake_eval.generate_synthetic_dev_fixtures(tmp_path)
            self.assertEqual(len(clips), 2)

            # Verify stereo 48kHz WAV converts cleanly to 16kHz mono PCM16
            stereo_48k = tmp_path / "negatives" / "stereo_48k_fan.wav"
            n48 = 48000 // 2  # 0.5s
            buf = bytearray(n48 * 4)
            for i in range(n48):
                v = int(500 * math.sin(2.0 * math.pi * 200.0 * i / 48000.0))
                struct.pack_into("<hh", buf, i * 4, v, v)
            with wave.open(str(stereo_48k), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                wf.writeframes(bytes(buf))
            pcm16, dur_s = wake_eval.load_wav_pcm16_16k(stereo_48k)
            self.assertAlmostEqual(dur_s, 0.5, places=2)
            self.assertEqual(len(pcm16), 16000)  # 0.5s * 16000 samples * 2 bytes

            out_md = tmp_path / "report.md"
            out_json = tmp_path / "report.json"
            rc = wake_eval.main([
                "--dir", str(tmp_path),
                "--engine", "fake",
                "--phrase", "hey nova",
                "--out-md", str(out_md),
                "--out-json", str(out_json),
            ])
            self.assertEqual(rc, 0)
            rep_data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(rep_data["positives_total"], 1)
            self.assertEqual(rep_data["positives_detected"], 1)
            self.assertEqual(rep_data["false_accepts"], 0)
            self.assertFalse(rep_data["all_real_evidence"])
            self.assertIn("synthetic_dev_quiet", rep_data["per_condition"])
            md_text = out_md.read_text(encoding="utf-8")
            self.assertIn("NOT FINAL ACCEPTANCE EVIDENCE", md_text)

    def test_wake_eval_drains_async_engine_before_scoring_clip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pos = tmp_path / "positives" / "quiet_1m" / "sample.wav"
            pos.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(pos), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x01\x00" * 16000)

            clips = wake_eval.discover_wake_clips(tmp_path)

            class _DeferredWakeEngine:
                def __init__(self) -> None:
                    self._cb = None
                    self._pending = False

                def start(self, on_wake) -> None:
                    self._cb = on_wake

                def process_chunk(self, _pcm: bytes):
                    self._pending = True
                    return None

                def drain(self, _timeout_s: float = 5.0) -> None:
                    if self._pending and self._cb is not None:
                        self._pending = False
                        self._cb(0.88)

                def stop(self) -> None:
                    self._cb = None

            rep = wake_eval.evaluate_wake_clips(clips, lambda _clk: _DeferredWakeEngine(), engine_name="deferred")
            self.assertEqual(rep.positives_detected, 1)
            self.assertEqual(rep.positives_missed, 0)

    def test_record_wake_eval_writes_wav_and_manifest(self) -> None:
        import numpy as np
        from tools import record_wake_eval

        fake_sd = types.SimpleNamespace(
            query_devices=lambda: [{"name": "Test Mic", "max_input_channels": 1}],
            rec=lambda frames, **_kw: np.zeros((frames, 1), dtype=np.int16),
            wait=lambda: None,
        )
        with tempfile.TemporaryDirectory() as tmp, (
            mock.patch.dict(sys.modules, {"sounddevice": fake_sd})
        ), mock.patch("builtins.input", return_value=""), mock.patch("time.sleep", return_value=None):
            rc = record_wake_eval.main([
                "--label", "positive",
                "--condition", "quiet_1m",
                "--mic", "builtin",
                "--input-device", "Test Mic",
                "--count", "1",
                "--seconds", "0.6",
                "--dir", tmp,
            ])
            self.assertEqual(rc, 0)
            wav_file = Path(tmp) / "positives" / "quiet_1m" / "clip_001.wav"
            self.assertTrue(wav_file.exists())
            manifest = json.loads((Path(tmp) / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["clips"][0]["condition"], "quiet_1m")


if __name__ == "__main__":
    unittest.main()
