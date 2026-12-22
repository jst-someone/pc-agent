"""Milestone 3.2 tests: doctor wake diagnostics, PC hands-free onboarding, wake->capture latency, and 30m soak."""
from __future__ import annotations

import asyncio
from pathlib import Path
import struct
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.config import AssistantConfig, config_from_dict
from assistant.doctor import check_wake_diagnostics
from assistant.metrics import LatencyRecorder, LatencySample
from assistant.providers.fake import FakeProvider
from assistant.voice import FakeAudioSource, FakeTTS, FakeWakeEngine, VoicePipeline
from assistant.voice.audio import CHUNK_BYTES, compute_pcm16_level
from tools import wake_soak

try:
    import tkinter as tk

    _probe = tk.Tk()
    _probe.withdraw()
    _probe.destroy()
    _TK_AVAILABLE = True
except Exception:
    tk = None
    _TK_AVAILABLE = False


class PCOnboardingDoctorAndSoakTests(unittest.TestCase):
    def test_pcm16_level_meter_and_config_input_device_roundtrip(self) -> None:
        self.assertEqual(compute_pcm16_level(b"\x00\x00" * 320), 0.0)
        loud = struct.pack("<h", 4500) * 320
        lvl = compute_pcm16_level(loud)
        self.assertGreater(lvl, 0.4)
        self.assertLessEqual(lvl, 1.0)

        cfg = AssistantConfig()
        cfg.assistant.input_device = "USB Condenser Mic"
        cfg.assistant.wake_phrase = "hey nova"
        parsed = config_from_dict(tomllib.loads(cfg.to_toml()))
        self.assertEqual(parsed.assistant.input_device, "USB Condenser Mic")
        self.assertEqual(parsed.assistant.wake_phrase, "hey nova")

    def test_doctor_wake_diagnostics_checks_all_four_conditions(self) -> None:
        cfg = AssistantConfig()
        cfg.assistant.wake_engine = "sapi"
        cfg.assistant.input_device = "Blue Yeti"

        # Passing probes
        checks_ok = check_wake_diagnostics(
            cfg,
            recognizer_probe=lambda: (True, "Windows Speech recognizers installed (en-US)"),
            input_devices_probe=lambda: [{"index": 1, "name": "Blue Yeti USB", "default": True}],
            mic_privacy_probe=lambda: (True, "Allowed"),
        )
        by_name = {c.name: c for c in checks_ok}
        self.assertTrue(by_name["wake_recognizer"].ok)
        self.assertTrue(by_name["wake_input_device"].ok)
        self.assertTrue(by_name["wake_mic_privacy"].ok)
        self.assertTrue(by_name["wake_model_file"].ok)

        # Failing recognizer, missing configured mic, denied privacy, missing openWakeWord model
        cfg_fail = AssistantConfig()
        cfg_fail.assistant.wake_engine = "openwakeword"
        cfg_fail.assistant.wake_phrase = "hey nova"
        cfg_fail.assistant.input_device = "Missing Mic"
        checks_bad = check_wake_diagnostics(
            cfg_fail,
            input_devices_probe=lambda: [{"index": 0, "name": "Built-in Array", "default": True}],
            mic_privacy_probe=lambda: (False, "Denied in Windows Privacy"),
            model_exists_probe=lambda _p: False,
        )
        bad_map = {c.name: c for c in checks_bad}
        self.assertFalse(bad_map["wake_input_device"].ok)
        self.assertFalse(bad_map["wake_mic_privacy"].ok)
        self.assertFalse(bad_map["wake_model_file"].ok)
        self.assertIn("push-to-talk", bad_map["wake_model_file"].detail.lower())

    def test_wake_to_capture_latency_metric_recorded_in_pipeline_and_recorder(self) -> None:
        async def _run() -> None:
            t_vals = iter([10.000, 10.012, 10.020, 10.030])
            audio = FakeAudioSource()
            wake = FakeWakeEngine(sensitivity=0.5, cooldown_s=0.0)
            pipe = VoicePipeline(
                audio_source=audio,
                wake_engine=wake,
                provider=FakeProvider(),
                tts=FakeTTS(),
                chime_enabled=False,
                clock=lambda: next(t_vals, 10.05),
            )
            await pipe.start()
            try:
                wake.queue_score(0.95)
                audio.emit_chunk(b"\x01\x02" * 1280)
                snap = pipe.state_snapshot()
                self.assertIsNotNone(snap["wake_to_capture_ms"])
                self.assertGreaterEqual(snap["wake_to_capture_ms"], 10.0)
            finally:
                await pipe.stop()

        asyncio.run(_run())

        rec = LatencyRecorder()
        rec.record(LatencySample(task_id="t1", tier="tier1", task_start_ts=1.0, done_ts=1.1, wake_to_capture_ms=12.5))
        rec.record(LatencySample(task_id="t2", tier="tier1", task_start_ts=2.0, done_ts=2.1, wake_to_capture_ms=16.5))
        med = rec.median_by_tier()["tier1"]
        self.assertEqual(med["median_wake_to_capture_ms"], 14.5)

    def test_wake_soak_simulated_30_min_run_zero_errors(self) -> None:
        sim_now = [0.0]
        src = FakeAudioSource()
        wake = FakeWakeEngine(sensitivity=0.5, cooldown_s=2.0, clock=lambda: sim_now[0])

        def _pump(audio_src: FakeAudioSource, _clk, deadline: float) -> None:
            quiet_chunk = b"\x00\x00" * (CHUNK_BYTES // 2)
            # Simulate 30 minutes at 1s steps emitting representative chunks cleanly without sleeping
            while sim_now[0] < deadline:
                audio_src.emit_chunk(quiet_chunk)
                sim_now[0] += 1.0

        rep = wake_soak.run_wake_soak(
            duration_s=1800.0,
            audio_source=src,
            wake_engine=wake,
            engine_name="fake",
            wake_phrase="hey onyx",
            clock=lambda: sim_now[0],
            pump_chunks=_pump,
        )
        self.assertGreaterEqual(rep.duration_s, 1800.0)
        self.assertEqual(rep.chunks_processed, 1800)
        self.assertEqual(rep.triggers, 0)
        self.assertEqual(rep.errors, [])
        self.assertIn("30", f"{rep.duration_s / 60:.0f}")
        self.assertIn("Wake Soak Report", rep.format_markdown())

    def test_wake_soak_cli_accepts_duration_s_alias(self) -> None:
        captured: dict = {}

        def _fake_run(**kwargs):
            captured.update(kwargs)
            return wake_soak.SoakReport(
                engine="fake",
                wake_phrase="hey onyx",
                duration_s=45.0,
                chunks_processed=45,
                bytes_processed=115200,
                triggers=0,
                triggers_per_hour=0.0,
                rss_start_mb=50.0,
                rss_end_mb=50.0,
                rss_delta_mb=0.0,
                errors=[],
            )

        with mock.patch("tools.wake_soak.run_wake_soak", side_effect=_fake_run):
            rc = wake_soak.main(["--engine", "fake", "--duration-s", "45"])
        self.assertEqual(rc, 0)
        self.assertEqual(captured["duration_s"], 45.0)

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter unavailable")
    def test_assistant_page_hands_free_onboarding_wizard_and_enable(self) -> None:
        from ui.pages.assistant import AssistantPage

        enabled_calls: list[dict] = []

        class _Ctrl:
            def list_audio_inputs(self):
                return [
                    {"index": 0, "name": "Built-in Mic", "default": True},
                    {"index": 2, "name": "USB Headset", "default": False},
                ]

            def get_wake_settings(self):
                return {"input_device": "", "wake_phrase": "hey onyx", "wake_sensitivity": 0.5, "training_count": 1}

            def get_wake_training_count(self):
                return 1

            def probe_mic_level(self, _s=0.12, _dev=""):
                return 0.65

            def train_wake_sample(self, _s=1.4, _dev=""):
                return {"ok": True, "count": 2, "error": ""}

            def enable_hands_free(self, minutes=60, **kw):
                enabled_calls.append({"minutes": minutes, **kw})
                return {"ok": True}

            def get_assistant_snapshot(self):
                return {"master_switch": {"enabled": False, "remaining_s": None}, "voice": {"state": "idle"}, "targets": ["pc"]}

            def get_voice_state(self):
                return {"listening": False, "muted": False, "state": "idle", "detail": ""}

            def get_assistant_audit(self, limit=40):
                return []

        root = tk.Tk()
        root.withdraw()
        try:
            ctrl = _Ctrl()
            page = AssistantPage(root, ctrl, on_toast=lambda *a: None)
            with mock.patch("ui.pages.assistant.AssistantPage._ensure_pc_disclosure", return_value=True):
                page._open_train_wake()
                dlgs = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
                self.assertEqual(len(dlgs), 1)
                dlg = dlgs[0]
                widgets = dlg._onboarding_widgets
                import time
                deadline = time.monotonic() + 1.5
                while "2: USB Headset" not in list(widgets["mic_combo"].cget("values")) and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.01)
                self.assertIn("2: USB Headset", list(widgets["mic_combo"].cget("values")))
                widgets["mic_combo"].set("2: USB Headset")
                widgets["phrase_entry"].delete(0, "end")
                widgets["phrase_entry"].insert(0, "hey nova")
                widgets["sens_scale"].set(0.75)

                # Invoke the "Turn On Hands-Free" button inside the onboarding bar
                def _widget_text(w) -> str:
                    try:
                        return str(w.cget("text"))
                    except Exception:
                        return ""

                turn_on_btns = [
                    sub for child in dlg.winfo_children()
                    if isinstance(child, tk.Frame)
                    for sub in child.winfo_children()
                    if _widget_text(sub) == "Turn On Hands-Free"
                ]
                self.assertEqual(len(turn_on_btns), 1)
                turn_on_btns[0].invoke()
                deadline = time.monotonic() + 1.5
                while not enabled_calls and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.01)

            self.assertEqual(len(enabled_calls), 1)
            self.assertEqual(enabled_calls[0]["minutes"], 60)
            self.assertEqual(enabled_calls[0]["input_device"], "2")
            self.assertEqual(enabled_calls[0]["wake_phrase"], "hey nova")
            self.assertAlmostEqual(enabled_calls[0]["wake_sensitivity"], 0.75, places=2)
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
