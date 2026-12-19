"""Step 0 tests: trustworthy wake eval/soak measurement, normalization, splits, drain timeout, and debug retention."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import queue
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock
import wave

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.voice import FakeAudioSource, FakeWakeEngine
from assistant.voice.wake import WindowsSpeechWakeEngine
from tools import normalize_wake_eval, wake_eval, wake_soak


def _make_sine_wav(path: Path, *, ch: int, sr: int, dur_s: float = 0.6, freq: float = 300.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(sr * dur_s)
    buf = bytearray(n * ch * 2)
    for i in range(n):
        v = int(3200 * math.sin(2.0 * math.pi * freq * i / float(sr)))
        for c in range(ch):
            struct.pack_into("<h", buf, (i * ch + c) * 2, v)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(ch)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(buf))


class WakeStep0MeasurementTests(unittest.TestCase):
    def test_explicit_voiceprint_none_never_autoloads_profile_and_eval_mode_unbounded(self) -> None:
        eng = WindowsSpeechWakeEngine(wake_phrase="hey onyx", sensitivity=0.5, voiceprint_store=None, eval_mode=True)
        self.assertIsNone(eng._vp_store)
        cfg = eng.config_summary()
        self.assertFalse(cfg["voiceprint_enabled"])
        self.assertEqual(cfg["eval_marks"], [5, 9, 13, 17])
        self.assertEqual(cfg["queue_maxsize"], 0)
        self.assertTrue(cfg["eval_mode"])
        self.assertIn("hey onyx", cfg["phrase_variants"])

        # Put >12 candidates in eval_mode and verify zero drops
        for _ in range(20):
            eng._submit_candidate(b"\x01\x00" * 3000, mark="final")
        self.assertEqual(eng.candidates_submitted, 20)
        self.assertEqual(eng.candidates_dropped, 0)

    def test_drain_raises_on_timeout(self) -> None:
        eng = WindowsSpeechWakeEngine(wake_phrase="hey onyx", eval_mode=True)
        eng._proc = mock.MagicMock()
        eng._proc.poll.return_value = None
        eng._cand_q.put((b"\x01\x00" * 3000, {"mark": "final"}))
        with self.assertRaises(TimeoutError):
            eng.drain(timeout_s=0.06)

    def test_drain_trigger_events_clears_pending_score_no_cross_clip_leak(self) -> None:
        eng = WindowsSpeechWakeEngine(wake_phrase="hey onyx", cooldown_s=0.0)
        eng._started = True
        eng._emit_wake(0.85, path="sapi", text="hey onyx", grammar="wake", mark="final")
        events = eng.drain_trigger_events()
        self.assertEqual(len(events), 1)
        self.assertIsNone(eng.process_chunk(b"\x00\x00" * 1280))

    def test_normalize_wake_eval_resamples_records_origin_and_locks_dev_test_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for i in range(10):
                _make_sine_wav(d / "positives" / "Normal" / f"pos_{i:02d}.wav", ch=2, sr=48000, dur_s=0.5)
            for i in range(10):
                _make_sine_wav(d / "negatives" / "Negative" / f"neg_{i:02d}.wav", ch=1, sr=16000, dur_s=0.5)

            # Before normalization, inspect reports mixed formats
            all_paths = list(d.rglob("*.wav"))
            fmt_before = normalize_wake_eval.inspect_dataset_formats(all_paths)
            self.assertTrue(fmt_before["mixed_formats"])
            self.assertTrue(fmt_before["has_non_canonical"])

            res = normalize_wake_eval.normalize_dataset(d, seed=20261219, dev_ratio=0.70)
            self.assertEqual(res["total_clips"], 20)
            self.assertEqual(res["converted_clips"], 10)
            self.assertEqual(res["dev_clips"], 14)
            self.assertEqual(res["test_clips"], 6)

            fmt_after = normalize_wake_eval.inspect_dataset_formats(all_paths)
            self.assertFalse(fmt_after["mixed_formats"])
            self.assertFalse(fmt_after["has_non_canonical"])

            manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["split_seed"], 20261219)
            pos0 = next(c for c in manifest["clips"] if "pos_00" in c["path"])
            self.assertEqual(pos0["original_channels"], 2)
            self.assertEqual(pos0["original_sample_rate"], 48000)

            dev_clips, _ = wake_eval.discover_wake_clips_with_meta(d, split="dev")
            test_clips, _ = wake_eval.discover_wake_clips_with_meta(d, split="test")
            self.assertEqual(len(dev_clips), 14)
            self.assertEqual(len(test_clips), 6)
            self.assertEqual(len({c.path for c in dev_clips} & {c.path for c in test_clips}), 0)

    def test_utterance_collapse_and_mixed_format_warning_and_clip_fa_counts(self) -> None:
        # Two triggers within 2s collapse to 1 utterance FA; trigger at 3.5s is separate
        collapsed = wake_eval.collapse_utterance_triggers([0.4, 1.5, 3.6], window_s=2.0)
        self.assertEqual(collapsed, [0.4, 3.6])

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            pos = d / "positives" / "Normal" / "p1.wav"
            neg1 = d / "negatives" / "Negative" / "n1.wav"
            neg2 = d / "negatives" / "Negative" / "n2.wav"
            _make_sine_wav(pos, ch=1, sr=16000, dur_s=0.32)
            # Stereo 48kHz negative with two wake magic markers 0.24s apart
            _make_sine_wav(neg1, ch=2, sr=48000, dur_s=0.64)
            _make_sine_wav(neg2, ch=1, sr=16000, dur_s=0.64)
            # Inject __WAKE__ twice into neg2 separated by 3 chunks (0.24s < 2.0s)
            pcm, _ = wake_eval.load_wav_pcm16_16k(neg2)
            from assistant.voice.audio import CHUNK_BYTES
            patched = (
                b"__WAKE__" + pcm[8:CHUNK_BYTES]
                + pcm[CHUNK_BYTES : CHUNK_BYTES * 3]
                + b"__WAKE__" + pcm[CHUNK_BYTES * 3 + 8 :]
            )
            with wave.open(str(neg2), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(patched)

            clips = wake_eval.discover_wake_clips(d)
            rep = wake_eval.evaluate_wake_clips(
                clips,
                lambda clk: FakeWakeEngine(sensitivity=0.5, cooldown_s=0.0, clock=clk),
                engine_name="fake",
                wake_phrase="hey onyx",
            )
            self.assertIn("Mixed/non-16kHz-mono WAV formats detected", rep.format_warning)
            self.assertEqual(rep.raw_false_accepts, 2)
            self.assertEqual(rep.false_accepts, 1)  # collapsed within 2s!
            self.assertEqual(rep.clips_with_fa, 1)
            md = rep.format_markdown()
            self.assertIn("Engine config:", md)
            self.assertIn("FORMAT WARNING:", md)
            self.assertIn("Negatives (utterance-level, 2s collapse):", md)

    def test_soak_default_writes_no_audio_and_save_triggers_saves_3s_wav_and_cleans_7d(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Default: save_triggers_dir=None must write nothing
            sim_now = [0.0]
            src = FakeAudioSource()
            wake = FakeWakeEngine(sensitivity=0.5, cooldown_s=0.0, clock=lambda: sim_now[0])
            from assistant.voice.audio import CHUNK_BYTES

            def _pump(audio_src: FakeAudioSource, _clk, deadline: float) -> None:
                c_trig = b"__WAKE__" + b"\x05\x00" * ((CHUNK_BYTES - 8) // 2)
                audio_src.emit_chunk(c_trig)
                sim_now[0] = deadline + 0.1

            rep_default = wake_soak.run_wake_soak(
                duration_s=1.0,
                audio_source=src,
                wake_engine=wake,
                engine_name="fake",
                clock=lambda: sim_now[0],
                pump_chunks=_pump,
            )
            self.assertEqual(rep_default.triggers, 1)
            self.assertEqual(list(tmp_path.iterdir()), [])

            # Opt-in --save-triggers: deletes >7 day files, writes README + 3s WAV + triggers.log
            trig_dir = tmp_path / "dbg_triggers"
            trig_dir.mkdir(parents=True)
            stale = trig_dir / "DEBUG_ONLY_trigger_0000_stale.wav"
            _make_sine_wav(stale, ch=1, sr=16000, dur_s=0.2)
            old_ts = time.time() - (8 * 86400)
            os.utime(stale, (old_ts, old_ts))

            sim_now2 = [0.0]
            src2 = FakeAudioSource()
            wake2 = FakeWakeEngine(sensitivity=0.5, cooldown_s=0.0, clock=lambda: sim_now2[0])

            def _pump2(audio_src: FakeAudioSource, _clk, deadline: float) -> None:
                quiet = b"\x01\x00" * (CHUNK_BYTES // 2)
                for _ in range(10):
                    audio_src.emit_chunk(quiet)
                audio_src.emit_chunk(b"__WAKE__" + b"\x05\x00" * ((CHUNK_BYTES - 8) // 2))
                sim_now2[0] = deadline + 0.1

            rep_dbg = wake_soak.run_wake_soak(
                duration_s=1.0,
                audio_source=src2,
                wake_engine=wake2,
                engine_name="fake",
                save_triggers_dir=trig_dir,
                clock=lambda: sim_now2[0],
                pump_chunks=_pump2,
            )
            self.assertFalse(stale.exists())
            self.assertTrue((trig_dir / "README_DEBUG_AUDIO.txt").is_file())
            self.assertTrue((trig_dir / "triggers.log").is_file())
            wavs = list(trig_dir.glob("DEBUG_ONLY_trigger_*.wav"))
            self.assertEqual(len(wavs), 1)
            self.assertEqual(rep_dbg.triggers, 1)


if __name__ == "__main__":
    unittest.main()
