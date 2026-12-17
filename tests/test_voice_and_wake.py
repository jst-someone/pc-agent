"""Phase 2 Voice pipeline, Wake word, VAD, Network Guard, False-Accept, TTS, Hotkey, and Arbitration tests."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest

import pairing
from assistant.audit import AuditLogger
from assistant.config import AssistantConfig, AssistantSettings, GeminiSettings
from assistant.hub import AssistantHub
from assistant.nodes import FakeNode
from assistant.protocol import KIND_AUDIO_IN, encode_binary_frame, make_envelope
from assistant.providers.base import TranscriptionResult
from assistant.providers.fake import FakeProvider
from assistant.voice import (
    CHUNK_BYTES,
    FakeAudioSource,
    FakeHotkeyListener,
    FakeTTS,
    FakeWakeEngine,
    RingAudioBuffer,
    UtteranceAccumulator,
    VadDetector,
    VoicePipeline,
    make_pcm16_silence,
    make_pcm16_speech_like,
    parse_hotkey,
    sanitize_for_speech,
)
from tests.test_hub_and_scenarios import _FakeEnv


class _CountingProvider(FakeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.transcribe_count = 0

    async def transcribe(self, *, audio_pcm16: bytes, sample_rate: int = 16000, language_hint: str = "auto", model: str = "") -> TranscriptionResult:
        self.transcribe_count += 1
        return await super().transcribe(audio_pcm16=audio_pcm16, sample_rate=sample_rate, language_hint=language_hint, model=model)


class VoicePipelineAndWakeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._old_cfg = pairing.CONFIG_PATH
        pairing.CONFIG_PATH = self._root / ".remote_pc_agent.json"
        self.pm = pairing.PairingManager()
        pin = self.pm.current_pin
        tok, err = self.pm.try_pin(pin, device_name="Pixel", preset="standard")
        assert err is None
        self.phone_id = self.pm.verify_token_device(tok)
        assert self.phone_id is not None
        self.pm.set_device_permissions(self.phone_id, {"ai_control": True})

        self.env = _FakeEnv(self._root)
        self.provider = _CountingProvider()
        self.clock_now = 1_766_000_100.0
        self.cfg = AssistantConfig(
            assistant=AssistantSettings(enabled=True, default_mode="background", speak_replies="voice_only"),
            gemini=GeminiSettings(planner_model="gemini-fake-flash", stt_model="gemini-fake-flash"),
            devices={"laptop": "pc-local", "phone": self.phone_id},
        )
        self.audit = AuditLogger(self._root / "audit.jsonl", activity_recorder=self.env.activity)
        self.hub = AssistantHub(
            self.cfg,
            provider=self.provider,
            audit=self.audit,
            pairing=self.pm,
            tool_env=self.env,
            phone_link=self.env.phone_link_hub,
            clock=lambda: self.clock_now,
        )
        self.hub.register_node(FakeNode("pc-local", platform="windows"), aliases=("pc", "laptop"))
        self.hub.register_node(FakeNode(self.phone_id, platform="android"), aliases=("phone",))
        self.hub.set_master_switch(True, None)

    def tearDown(self) -> None:
        pairing.CONFIG_PATH = self._old_cfg
        self._tmp.cleanup()

    async def test_network_guard_zero_outbound_calls_before_wake(self) -> None:
        audio = FakeAudioSource()
        wake = FakeWakeEngine(sensitivity=0.5, cooldown_s=2.0)
        tts = FakeTTS()
        pipe = VoicePipeline(
            audio_source=audio,
            wake_engine=wake,
            provider=self.provider,
            tts=tts,
            chime_enabled=False,
        )
        await pipe.start()
        try:
            speech_chunk = make_pcm16_speech_like(80, amplitude=2500)
            silence_chunk = make_pcm16_silence(80)
            # Feed 60 seconds (750 chunks) of audio with NO wake phrase
            for i in range(750):
                wake.queue_score(0.12)  # below sensitivity
                audio.emit_chunk(speech_chunk if i % 2 == 0 else silence_chunk)
            await asyncio.sleep(0.05)
            self.assertEqual(self.provider.transcribe_count, 0)
            self.assertEqual(self.provider.calls, [])
            self.assertFalse(await pipe.process_pending_once())
        finally:
            await pipe.stop()

    def test_false_accept_under_1_per_hour_and_detection_over_90_percent(self) -> None:
        fake_now = [0.0]
        wake = FakeWakeEngine(sensitivity=0.5, cooldown_s=2.0, clock=lambda: fake_now[0])
        hits: list[float] = []
        wake.start(hits.append)

        # Simulate 2 hours (7200s / 0.08s = 90,000 chunks) of benign TV/speech noise -> 0 false accepts
        noise = make_pcm16_speech_like(80, amplitude=1800)
        for _ in range(90_000):
            fake_now[0] += 0.08
            if wake.process_chunk(noise) is not None:
                pass
        false_accepts_per_hr = len(hits) / 2.0
        self.assertLess(false_accepts_per_hr, 1.0)

        # Now inject 20 genuine wake phrases separated by > 2s cooldown -> 100% (>= 90%) detection
        hits.clear()
        wake_pcm = b"__WAKE__" + make_pcm16_silence(75)[: CHUNK_BYTES - 8]
        for _ in range(20):
            fake_now[0] += 2.5
            wake.process_chunk(wake_pcm)
        self.assertEqual(len(hits), 20)

    async def test_1s_preroll_800ms_vad_scenario_1_open_chrome_and_barge_in(self) -> None:
        await self.hub.start()
        pc_inbox: list[dict] = []

        async def _send_pc(env: dict) -> None:
            pc_inbox.append(env)

        pc_sess, _ = await self.hub.create_session(
            client="pc_ui", device_id="pc-local", platform="windows", mode="background", send_fn=_send_pc
        )

        audio = FakeAudioSource()
        wake = FakeWakeEngine(sensitivity=0.5, cooldown_s=0.0)
        tts = FakeTTS()

        async def _on_transcript(text: str, origin: str, lang: str) -> None:
            out = await self.hub.start_task_and_wait(pc_sess, text=text, origin=origin, target="pc-local", mode="background", lang=lang)
            pipe.handle_say(out["data"]["summary"], speak=(origin in ("voice", "wake")), lang=lang)

        async def _on_stop() -> None:
            await self.hub.stop_all(reason="voice_stop_phrase")

        pipe = VoicePipeline(
            audio_source=audio,
            wake_engine=wake,
            provider=self.provider,
            tts=tts,
            vad=VadDetector(rms_threshold=300.0, use_webrtcvad=False),
            chime_enabled=False,
            on_transcript=_on_transcript,
            on_local_stop=_on_stop,
        )
        await pipe.start()
        try:
            # Ring pre-roll captures 1s before wake fires (so one-breath phrase isn't clipped)
            preroll_marker = b"\x11\x22" * (CHUNK_BYTES // 2)
            for _ in range(12):  # ~960ms pre-roll
                wake.queue_score(0.1)
                audio.emit_chunk(preroll_marker)

            # Trigger wake
            wake.queue_score(0.95)
            audio.emit_chunk(make_pcm16_speech_like(80, amplitude=3000))

            # Post-wake spoken words + 800ms trailing silence triggers VAD end
            audio.emit_chunk(make_pcm16_speech_like(160, amplitude=3000))
            for _ in range(11):  # 880ms silence > 800ms threshold
                audio.emit_chunk(make_pcm16_silence(80))

            self.provider.queue_transcription(TranscriptionResult(text="Hey Agent, open Chrome", language="en"))
            processed = await pipe.process_pending_once()
            self.assertTrue(processed)
            self.assertEqual(self.provider.transcribe_count, 1)
            # Instant grammar handles `open Chrome` -> zero Gemini plan_step calls
            self.assertEqual([c for c in self.provider.calls if c.kind == "plan_step"], [])
            self.assertEqual(self.env.pc_monitor.launched[-1][0], "Chrome")

            # Verify TTS spoke concise reply and barge-in hotkey stops it immediately
            self.assertTrue(len(tts.spoken) >= 1)
            self.assertTrue(tts.is_speaking)
            hk = FakeHotkeyListener("ctrl+alt+space")
            hk.start(pipe.trigger_push_to_talk)
            hk.trigger()
            self.assertFalse(tts.is_speaking)
            self.assertGreaterEqual(tts.stop_calls, 1)
            pipe.flush_capture()
        finally:
            await pipe.stop()
            await self.hub.stop()

    async def test_scenario_2_voice_and_scenario_14_local_stop(self) -> None:
        await self.hub.start()
        pc_sess, _ = await self.hub.create_session(client="pc_ui", device_id="pc-local", platform="windows", mode="background")

        audio = FakeAudioSource()
        wake = FakeWakeEngine(sensitivity=0.5, cooldown_s=0.0)
        tts = FakeTTS()
        stopped_flags: list[bool] = []

        async def _on_transcript(text: str, origin: str, lang: str) -> None:
            out = await self.hub.start_task_and_wait(pc_sess, text=text, origin=origin, target="pc-local", mode="background", lang=lang)
            pipe.handle_say(out["data"]["summary"], speak=True, lang=lang)

        async def _on_stop() -> None:
            stopped_flags.append(True)
            await self.hub.stop_all(reason="voice_stop_phrase")

        pipe = VoicePipeline(
            audio_source=audio,
            wake_engine=wake,
            provider=self.provider,
            tts=tts,
            vad=VadDetector(rms_threshold=300.0, use_webrtcvad=False),
            chime_enabled=False,
            on_transcript=_on_transcript,
            on_local_stop=_on_stop,
        )
        await pipe.start()
        try:
            # Scenario 2 by voice PTT -> Gemini STT -> get_stats + done -> spoken via TTS
            pipe.trigger_push_to_talk()
            audio.emit_chunk(make_pcm16_speech_like(160, amplitude=3000))
            for _ in range(11):
                audio.emit_chunk(make_pcm16_silence(80))
            self.provider.queue_transcription(TranscriptionResult(text="What is using my RAM?", language="en"))
            self.provider.queue_tool_call("get_stats", {}, call_id="v1")
            self.provider.queue_done("RAM is 68.5 percent used on your PC.")
            self.assertTrue(await pipe.process_pending_once())
            self.assertTrue(any("68.5 percent" in msg for msg, _ in tts.spoken))

            # Scenario 14: Hindi "ruko" stops playback & active tasks locally without calling plan_step!
            prev_plan_calls = len([c for c in self.provider.calls if c.kind == "plan_step"])
            pipe.trigger_push_to_talk()
            audio.emit_chunk(make_pcm16_speech_like(80, amplitude=3000))
            for _ in range(11):
                audio.emit_chunk(make_pcm16_silence(80))
            self.provider.queue_transcription(TranscriptionResult(text="ruko", language="hi"))
            self.assertTrue(await pipe.process_pending_once())
            self.assertEqual(stopped_flags, [True])
            self.assertFalse(tts.is_speaking)
            self.assertEqual(len([c for c in self.provider.calls if c.kind == "plan_step"]), prev_plan_calls)
        finally:
            await pipe.stop()
            await self.hub.stop()

    async def test_scenario_15_cross_device_wake_dedupe_and_audio_upload(self) -> None:
        await self.hub.start()
        pc_inbox: list[dict] = []
        phone_inbox: list[dict] = []

        async def _send_pc(e: dict) -> None:
            pc_inbox.append(e)

        async def _send_ph(e: dict) -> None:
            phone_inbox.append(e)

        pc_sess, _ = await self.hub.create_session(client="pc_ui", device_id="pc-local", platform="windows", mode="background", send_fn=_send_pc)
        ph_sess, _ = await self.hub.create_session(client="phone_app", device_id=self.phone_id, platform="android", mode="background", is_remote=True, send_fn=_send_ph)

        # Case 1: Phone has higher score within 700 ms -> PC gets ai.wake.ignore
        await self.hub.handle_envelope(
            make_envelope("ai.wake", "w1", {"score": 0.65, "ts": self.clock_now, "phrase": "hey agent"}, session=pc_sess.session_id, ts=self.clock_now),
            session=pc_sess,
            is_remote=False,
        )
        await self.hub.handle_envelope(
            make_envelope("ai.wake", "w2", {"score": 0.91, "ts": self.clock_now + 0.25, "phrase": "hey agent"}, session=ph_sess.session_id, ts=self.clock_now + 0.25),
            session=ph_sess,
            is_remote=True,
            device_id=self.phone_id,
        )
        self.assertTrue(any(m["type"] == "ai.wake.ignore" for m in pc_inbox))
        self.assertFalse(self.hub.is_wake_active(pc_sess.session_id))
        self.assertTrue(self.hub.is_wake_active(ph_sess.session_id))

        # Losing PC session sends audio_end -> rejected with ai.wake.ignore and zero transcribe calls
        frame_pc = encode_binary_frame(KIND_AUDIO_IN, self.clock_now, 1, make_pcm16_speech_like(160))
        self.hub.append_audio_frame(pc_sess.session_id, frame_pc)
        await self.hub.handle_envelope(
            make_envelope("ai.audio.end", "ae1", {"sample_rate": 16000}, session=pc_sess.session_id, ts=self.clock_now + 0.4),
            session=pc_sess,
            is_remote=False,
        )
        self.assertEqual(self.provider.transcribe_count, 0)

        # Winning Phone session uploads KIND_AUDIO_IN frame + ai.audio.end -> transcribes & executes Scenario 6
        frame_ph = encode_binary_frame(KIND_AUDIO_IN, self.clock_now, 2, make_pcm16_speech_like(240))
        self.hub.append_audio_frame(ph_sess.session_id, frame_ph)
        self.provider.queue_transcription(TranscriptionResult(text="What is my laptop battery?", language="en"))
        self.provider.queue_tool_call("battery", {}, call_id="b1")
        self.provider.queue_done("Laptop battery is 82%.")
        init_res = await self.hub.handle_envelope(
            make_envelope("ai.audio.end", "ae2", {"sample_rate": 16000, "duration_ms": 240}, session=ph_sess.session_id, ts=self.clock_now + 0.5),
            session=ph_sess,
            is_remote=True,
            device_id=self.phone_id,
        )
        assert init_res is not None
        out = await self.hub.wait_for_task(init_res["data"]["task_id"])
        assert out is not None and out.state == "done"
        self.assertEqual(self.provider.transcribe_count, 1)

        # Case 2: Exact tie within 700 ms -> PC wins, Phone gets ai.wake.ignore
        self.clock_now += 2.0
        phone_inbox.clear()
        await self.hub.handle_envelope(
            make_envelope("ai.wake", "w3", {"score": 0.85, "ts": self.clock_now, "phrase": "hey agent"}, session=ph_sess.session_id, ts=self.clock_now),
            session=ph_sess,
            is_remote=True,
            device_id=self.phone_id,
        )
        await self.hub.handle_envelope(
            make_envelope("ai.wake", "w4", {"score": 0.85, "ts": self.clock_now + 0.1, "phrase": "hey agent"}, session=pc_sess.session_id, ts=self.clock_now + 0.1),
            session=pc_sess,
            is_remote=False,
        )
        self.assertTrue(any(m["type"] == "ai.wake.ignore" and "PC" in m["data"]["reason"] for m in phone_inbox))
        await self.hub.stop()

    def test_speech_sanitization_and_hotkey_parser(self) -> None:
        cleaned = sanitize_for_speech(r"Clicked #14 at (640, 320) using ctrl+alt+k on C:\Users\amanr\Downloads\report.pdf OTP 123456")
        self.assertNotIn("#14", cleaned)
        self.assertNotIn("640, 320", cleaned)
        self.assertNotIn("C:\\Users", cleaned)
        self.assertIn("report.pdf", cleaned)
        self.assertNotIn("123456", cleaned)

        mods, vk = parse_hotkey("ctrl+alt+space")
        self.assertEqual(vk, 0x20)
        self.assertTrue(mods & 0x0002)
        self.assertTrue(mods & 0x0001)
        with self.assertRaises(ValueError):
            parse_hotkey("ctrl+unknownkey")

        ring = RingAudioBuffer(max_seconds=1.0, sample_rate=16000)
        for _ in range(20):
            ring.append(b"\x01\x00" * 1280)
        self.assertEqual(len(ring), 32000)  # exactly 1.0s @ 16kHz PCM16

        acc = UtteranceAccumulator(vad=VadDetector(rms_threshold=500, use_webrtcvad=False), max_silence_ms=800, max_duration_ms=15000)
        self.assertFalse(acc.feed(make_pcm16_speech_like(160, amplitude=3000)))
        done = False
        for _ in range(12):
            done = acc.feed(make_pcm16_silence(80))
        self.assertTrue(done)

    async def test_risky_voice_command_cancel_window_aborts_before_execution(self) -> None:
        hub = AssistantHub(
            config=AssistantConfig(),
            nodes=self.hub.nodes,
            provider=self.provider,
            tool_env=self.env,
            risky_voice_delay_s=0.15,
        )
        hub.set_master_switch(True, 15)
        await hub.start()
        inbox: list[dict] = []
        cancel_windows: list[dict] = []
        hub.add_state_listener(lambda k, p: cancel_windows.append(p) if k == "voice_cancel_window" else None)

        async def _send(e: dict) -> None:
            inbox.append(e)

        sess, _ = await hub.create_session(client="pc_ui", device_id="pc-local", platform="windows", mode="background", send_fn=_send)
        self.provider.queue_tool_call("power", {"action": "lock"}, call_id="rl1")
        try:
            init = await hub._handle_task_start(
                sess,
                {"text": "Lock my PC", "origin": "voice", "target": "pc-local", "mode": "background", "lang": "en"},
            )
            tid = init["data"]["task_id"]
            await asyncio.sleep(0.05)
            self.assertTrue(cancel_windows, "Expected voice cancel window before risky execution")
            self.assertFalse(any(m.get("type") == "ai.confirm.request" for m in inbox))

            # User says stop during the window -> cancelled before confirm/lock executes
            await hub.stop_all(reason="voice_stop_cancel")
            await asyncio.sleep(0.05)
            self.assertFalse(any(m.get("type") == "ai.confirm.request" for m in inbox))
            self.assertEqual(self.env.power_actions, [])
            self.assertIsNotNone(tid)
        finally:
            await hub.stop()

    async def test_kokoro_tts_selection_and_remote_voice_out_stream(self) -> None:
        from assistant.config import AssistantSettings
        from assistant.protocol import KIND_VOICE_OUT, decode_binary_frame
        from assistant.voice.tts import KokoroTTS, create_default_tts, discover_kokoro_python, pick_kokoro_voice_and_lang

        self.assertEqual(pick_kokoro_voice_and_lang("Battery is 80%", lang="en"), ("a", "af_heart"))
        self.assertEqual(pick_kokoro_voice_and_lang("नमस्ते", lang="auto"), ("h", "hf_alpha"))
        self.assertEqual(pick_kokoro_voice_and_lang("Alarm set", lang="hi-IN", hindi_voice="hm_omega"), ("h", "hm_omega"))

        s_sapi = AssistantSettings(tts_engine="sapi")
        self.assertNotIsInstance(create_default_tts(s_sapi), KokoroTTS)

        found_py = discover_kokoro_python()
        if found_py:
            self.assertIsInstance(create_default_tts(AssistantSettings(tts_engine="kokoro")), KokoroTTS)

        # Verify KIND_VOICE_OUT streaming on remote session suppresses duplicate local Android TTS
        json_out: list[dict] = []
        bin_out: list[bytes] = []

        async def _send_j(d: dict) -> None:
            json_out.append(d)

        async def _send_b(raw: bytes) -> None:
            bin_out.append(raw)

        hub = AssistantHub(
            config=AssistantConfig(),
            nodes=self.hub.nodes,
            provider=self.provider,
            pairing=self.pm,
            tool_env=self.env,
            voice_out_synthesizer=lambda txt, lng: b"\x11\x22\x33\x44" * 20,
        )
        hub.set_master_switch(True, 15)
        await hub.start()
        sess, _ = await hub.create_session(
            client="phone_app",
            device_id=self.phone_id,
            platform="android",
            mode="dry-run",
            is_remote=True,
            send_fn=_send_j,
        )
        sess.send_binary_fn = _send_b
        r = await hub.start_task_and_wait(sess, text="What is my laptop battery?", origin="voice", target="pc-local")
        self.assertEqual(r["data"]["state"], "done")
        self.assertEqual(len(bin_out), 1)
        bf = decode_binary_frame(bin_out[0])
        self.assertEqual(bf.kind, KIND_VOICE_OUT)
        self.assertEqual(bf.payload, b"\x11\x22\x33\x44" * 20)
        say_msgs = [m for m in json_out if m.get("type") == "ai.say"]
        self.assertTrue(say_msgs)
        self.assertFalse(say_msgs[-1]["data"]["speak"])
        await hub.stop()


if __name__ == "__main__":
    unittest.main()
