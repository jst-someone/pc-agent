"""PC Voice pipeline: local audio + 1s pre-roll + wake detection -> VAD capture -> STT -> Hub task -> TTS."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

from assistant.audit import redact_otp
from assistant.config import DEFAULT_WAKE_PHRASE
from assistant.instant import is_end_session_phrase, is_stop_phrase, strip_wake_prefix
from assistant.providers.base import AssistantProvider, TranscriptionResult
from assistant.session import ConversationSession, DEFAULT_FOLLOW_UP_WINDOW_S
from assistant.voice.audio import AudioSource, RingAudioBuffer, SAMPLE_RATE
from assistant.voice.tts import FakeTTS, SpeechSynthesizer
from assistant.voice.vad import UtteranceAccumulator, VadDetector
from assistant.voice.wake import WakeEngine, WakeModelUnavailableError, play_wake_chime

log = logging.getLogger("assistant.voice.pipeline")


class VoicePipeline:
    """Coordinates wake listening, push-to-talk, barge-in, 800ms-silence VAD capture, Gemini STT, and local TTS.

    Guarantees ZERO audio leaves the device and zero STT/Gemini network calls happen before wake/PTT fires.
    """

    def __init__(
        self,
        *,
        audio_source: AudioSource,
        wake_engine: WakeEngine,
        provider: AssistantProvider,
        tts: SpeechSynthesizer | None = None,
        vad: VadDetector | None = None,
        wake_phrase: str = DEFAULT_WAKE_PHRASE,
        language_hint: str = "auto",
        speak_replies: str = "voice_only",
        chime_enabled: bool = True,
        wake_unavailable: bool = False,
        follow_up_window_s: float = DEFAULT_FOLLOW_UP_WINDOW_S,
        clock: Callable[[], float] | None = None,
        on_wake_arbitrate: Callable[[float, float, str], Awaitable[bool]] | None = None,
        on_transcript: Callable[[str, str, str], Awaitable[None]] | None = None,
        on_local_stop: Callable[[], Awaitable[None]] | None = None,
        on_state_change: Callable[[str, str], None] | None = None,
    ) -> None:
        self.audio = audio_source
        self.wake = wake_engine
        self.provider = provider
        self.tts = tts or FakeTTS()
        self.vad = vad or VadDetector(sample_rate=SAMPLE_RATE)
        self.wake_phrase = (wake_phrase or DEFAULT_WAKE_PHRASE).strip() or DEFAULT_WAKE_PHRASE
        self.language_hint = language_hint
        self.speak_replies = speak_replies
        self.chime_enabled = chime_enabled
        self.wake_unavailable = bool(wake_unavailable)
        self._clock = clock or time.monotonic
        self.on_wake_arbitrate = on_wake_arbitrate
        self.on_transcript = on_transcript
        self.on_local_stop = on_local_stop
        self.on_state_change = on_state_change

        self._ring = RingAudioBuffer(max_seconds=1.0, sample_rate=SAMPLE_RATE)
        self._accumulator: UtteranceAccumulator | None = None
        self._pending_origin: str = "wake"
        self._pending_score: float = 1.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[tuple[bytes, str, float]] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self.listening: bool = False
        self.muted: bool = False
        self.state: str = "wake_unavailable" if self.wake_unavailable else "idle"
        self.detail: str = "Wake word unavailable — using push-to-talk" if self.wake_unavailable else ""
        self._single_ptt_mode: bool = False
        self._last_wake_trigger_ts: float | None = None
        self.last_wake_to_capture_ms: float | None = None
        self._tts_speaking: bool = False
        self.conversation = ConversationSession(
            session_id="voice",
            follow_up_window_s=max(0.0, float(follow_up_window_s)),
            _clock=self._clock,
        )

    def open_follow_up(self) -> bool:
        return self.conversation.open_follow_up(now=float(self._clock()))

    def in_follow_up(self) -> bool:
        return self.conversation.in_follow_up(now=float(self._clock()))

    def close_follow_up(self) -> None:
        self.conversation.close_follow_up()

    def _is_tts_speaking(self) -> bool:
        if self._tts_speaking:
            return True
        val = getattr(self.tts, "is_speaking", False)
        return bool(val() if callable(val) else val)

    def state_snapshot(self) -> dict[str, Any]:
        return {
            "listening": self.listening,
            "muted": self.muted,
            "state": self.state,
            "detail": self.detail,
            "wake_phrase": self.wake_phrase,
            "wake_unavailable": self.wake_unavailable,
            "wake_to_capture_ms": self.last_wake_to_capture_ms,
        }

    def _set_state(self, state: str, detail: str = "") -> None:
        self.state = state
        self.detail = detail
        if self.on_state_change is not None:
            try:
                self.on_state_change(state, detail)
            except Exception:
                pass

    async def start(self) -> None:
        if self.wake_unavailable:
            self._set_state("wake_unavailable", "Wake word unavailable — using push-to-talk")
            raise WakeModelUnavailableError("Wake word unavailable — using push-to-talk")
        if self.listening:
            return
        self._single_ptt_mode = False
        self._loop = asyncio.get_running_loop()
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._process_loop())
        try:
            self.wake.start(lambda _score: None)
            self.audio.start(self._on_audio_chunk)
        except Exception:
            await self.stop()
            raise
        self.listening = True
        self._set_state("listening", "Wake word active")

    async def start_push_to_talk(self) -> None:
        """Starts audio capture for a one-shot push-to-talk turn (stops audio after clip completes)."""
        self.tts.stop()
        if self.listening:
            self.trigger_push_to_talk()
            return
        self._single_ptt_mode = True
        self._loop = asyncio.get_running_loop()
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._process_loop())
        self.listening = True
        try:
            self.audio.start(self._on_audio_chunk)
        except Exception:
            await self.stop()
            raise
        self.trigger_push_to_talk()

    async def stop(self) -> None:
        self.listening = False
        self._single_ptt_mode = False
        try:
            self.audio.stop()
        except Exception:
            pass
        try:
            self.wake.stop()
        except Exception:
            pass
        self._accumulator = None
        self._ring.clear()
        try:
            self.tts.stop()
        except Exception:
            pass
        task = self._worker_task
        self._worker_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._set_state("idle", "Stopped")

    def set_muted(self, muted: bool) -> None:
        self.muted = bool(muted)
        if self.muted:
            self._accumulator = None
            self._ring.clear()
            self._set_state("muted", "Microphone muted")
        elif self.listening:
            self._set_state("listening", "Wake word active")

    def trigger_push_to_talk(self) -> None:
        """Triggered by UI Mic button or global Ctrl+Alt+Space hotkey."""
        # Barge-in: stop speech immediately when user triggers PTT
        self.tts.stop()
        if not self.listening:
            return
        self.muted = False
        if self._accumulator is None:
            preroll = self._ring.snapshot()
            self._accumulator = UtteranceAccumulator(vad=self.vad, preroll_pcm=preroll)
            self._pending_origin = "voice"
            self._pending_score = 1.0
            if self.chime_enabled:
                play_wake_chime()
            self._set_state("capturing", "Listening for command...")

    def _on_audio_chunk(self, pcm16: bytes) -> None:
        """Runs on audio capture thread (or sync test injector); NEVER touches network before wake."""
        if not self.listening or self.muted or not pcm16:
            return

        if self._accumulator is not None:
            done = self._accumulator.feed(pcm16)
            if done:
                clip = self._accumulator.audio_bytes()
                origin = self._pending_origin
                score = self._pending_score
                self._accumulator = None
                self._ring.clear()
                self._enqueue_clip(clip, origin, score)
            return

        # Keep local 1s pre-roll buffer ONLY — never transmitted unless wake/barge-in/follow-up triggers!
        self._ring.append(pcm16)
        t0 = float(self._clock())

        # Barge-in: speaking over active TTS stops TTS immediately and captures speech as input.
        # Guard against acoustic echo in follow-up window right after TTS finishes.
        if self._is_tts_speaking():
            if self.vad.is_speech(pcm16):
                self._tts_echo_guard_until = t0 + 0.6
                self.tts.stop()
                self._tts_speaking = False
                preroll = self._ring.snapshot()
                self._accumulator = UtteranceAccumulator(vad=self.vad, preroll_pcm=preroll)
                self._pending_origin = "follow_up" if self.in_follow_up() else "voice"
                self._pending_score = 1.0
                self._set_state("capturing", "Barge-in — listening...")
            return

        # Follow-up window: keep listening after a reply without requiring the wake phrase.
        # Ignore brief residual speaker echo immediately after TTS stops.
        if self.in_follow_up() and t0 >= getattr(self, "_tts_echo_guard_until", 0.0) and self.vad.is_speech(pcm16):
            preroll = self._ring.snapshot()
            self._accumulator = UtteranceAccumulator(vad=self.vad, preroll_pcm=preroll)
            self._pending_origin = "follow_up"
            self._pending_score = 1.0
            self._set_state("capturing", "Listening for follow-up...")
            return

        score = self.wake.process_chunk(pcm16)
        if score is not None:
            # Barge-in: stop speaking as soon as wake triggers!
            self.tts.stop()
            if self.chime_enabled:
                play_wake_chime(self.wake_phrase)
            preroll = self._ring.snapshot()
            self._accumulator = UtteranceAccumulator(vad=self.vad, preroll_pcm=preroll)
            self._pending_origin = "wake"
            self._pending_score = float(score)
            self._last_wake_trigger_ts = t0
            self.last_wake_to_capture_ms = round(max(0.0, (float(self._clock()) - t0) * 1000.0), 2)
            self._set_state("capturing", "Wake word heard — listening...")

    def _enqueue_clip(self, clip: bytes, origin: str, score: float) -> None:
        loop = self._loop
        if loop is None:
            self._queue.put_nowait((clip, origin, score))
        else:
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                self._queue.put_nowait((clip, origin, score))
            else:
                loop.call_soon_threadsafe(self._queue.put_nowait, (clip, origin, score))

    def flush_capture(self) -> bool:
        """Forces finalization of an active capture buffer (e.g. PTT button release)."""
        if self._accumulator is None:
            return False
        clip = self._accumulator.audio_bytes()
        origin = self._pending_origin
        score = self._pending_score
        self._accumulator = None
        self._ring.clear()
        self._enqueue_clip(clip, origin, score)
        return True

    def cancel_capture(self) -> bool:
        """Aborts an active capture buffer without transcribing/running it."""
        if self._accumulator is None:
            return False
        self._accumulator = None
        self._ring.clear()
        if self._single_ptt_mode:
            self._single_ptt_mode = False
            self.listening = False
            try:
                self.audio.stop()
            except Exception:
                pass
            self._set_state("idle", "Cancelled")
        elif self.listening and not self.muted:
            self._set_state("listening", "Wake word active")
        return True

    async def process_pending_once(self) -> bool:
        """Drains and processes one queued captured clip (deterministic test helper)."""
        if self._queue.empty():
            return False
        clip, origin, score = await self._queue.get()
        await self._handle_captured_clip(clip, origin, score)
        return True

    async def _process_loop(self) -> None:
        current = asyncio.current_task()
        try:
            while self._worker_task is current:
                clip, origin, score = await self._queue.get()
                try:
                    await self._handle_captured_clip(clip, origin, score)
                except Exception:
                    log.exception("Voice clip handling failed")
                finally:
                    # Never leave the voice UI stuck in "thinking" or orphaned "capturing"
                    if self.state == "thinking":
                        if self._single_ptt_mode or not self.listening:
                            self._single_ptt_mode = False
                            self._set_state("idle", "Ready")
                        elif self.muted:
                            self._set_state("muted", "Microphone muted")
                        else:
                            self._set_state("listening", "Wake word active")
        except asyncio.CancelledError:
            pass

    async def _handle_captured_clip(self, clip: bytes, origin: str, score: float) -> None:
        if origin == "wake" and self.on_wake_arbitrate is not None:
            won = await self.on_wake_arbitrate(score, asyncio.get_running_loop().time(), self.wake_phrase)
            if not won:
                self._set_state("listening", "Ignored wake (another device won)")
                return

        self._set_state("thinking", "Transcribing...")
        raw_text = ""
        detected_lang = self.language_hint or "en"
        try:
            res: TranscriptionResult = await self.provider.transcribe(
                audio_pcm16=clip,
                sample_rate=SAMPLE_RATE,
                language_hint=self.language_hint,
            )
            raw_text = (res.text or "").strip()
            detected_lang = res.language or detected_lang
        except Exception as exc:
            log.warning("Cloud STT failed (%s); trying offline SAPI fallback", exc)
            try:
                from assistant.voice.wake import recognize_clip_sapi

                raw_text = await asyncio.to_thread(recognize_clip_sapi, clip)
            except Exception:
                raw_text = ""
            if not raw_text:
                if self.tts is not None:
                    try:
                        self.tts.speak("Could not reach Gemini — check internet and try again.", lang="en")
                    except Exception:
                        pass
                if self._single_ptt_mode:
                    self._single_ptt_mode = False
                    await self.stop()
                elif self.listening and not self.muted:
                    self._set_state("listening", "STT offline — wake word active")
                return

        clean_text = strip_wake_prefix(raw_text, self.wake_phrase) if origin == "wake" else raw_text
        if origin == "wake" and raw_text and not clean_text:
            # Two-turn iPhone Siri flow: user said "Hey Onyx" alone and paused — chime & listen for command!
            if self.listening and not self.muted:
                if self.chime_enabled:
                    play_wake_chime(self.wake_phrase)
                self._accumulator = UtteranceAccumulator(vad=self.vad, preroll_pcm=b"")
                self._pending_origin = "voice"
                self._pending_score = float(score)
                self._set_state("capturing", "Listening for command...")
            return
        if not clean_text:
            if self._single_ptt_mode:
                self._single_ptt_mode = False
                await self.stop()
            elif self.listening and not self.muted:
                self._set_state("listening", "Heard empty utterance")
            return

        if is_stop_phrase(clean_text):
            self.tts.stop()
            self._tts_speaking = False
            self.close_follow_up()
            if self.on_local_stop is not None:
                await self.on_local_stop()
            if self._single_ptt_mode:
                self._single_ptt_mode = False
                await self.stop()
            else:
                self._set_state("listening", "Stopped active task")
            return

        if is_end_session_phrase(clean_text):
            self.tts.stop()
            self._tts_speaking = False
            self.close_follow_up()
            if self._single_ptt_mode:
                self._single_ptt_mode = False
                await self.stop()
            else:
                self._set_state("listening", "Follow-up closed")
            return

        if self.on_transcript is not None:
            await self.on_transcript(clean_text, origin, detected_lang)

        if self._single_ptt_mode:
            self._single_ptt_mode = False
            await self.stop()
        elif self.muted:
            self._set_state("muted", "Microphone muted")
        elif self.listening:
            self._set_state("listening", "Wake word active")
        else:
            self._set_state("idle", "Ready")

    def handle_say(self, text: str, *, speak: bool, lang: str = "auto") -> None:
        """Speaks hub replies according to speak_replies setting and opens follow-up window."""
        mode = (self.speak_replies or "voice_only").lower()
        should_speak = mode == "always" or (mode == "voice_only" and speak)
        if should_speak and text:
            self._tts_speaking = True
            try:
                self.tts.speak(redact_otp(text), lang=lang)
            finally:
                self._tts_speaking = False
            if self.listening and not self.muted and self.open_follow_up():
                self._set_state("listening", "Listening for follow-up...")
