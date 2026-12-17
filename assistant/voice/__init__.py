"""Voice pipeline package (audio capture, openWakeWord/fake wake, VAD, STT, TTS, hotkey)."""
from __future__ import annotations

from assistant.voice.audio import (
    CHUNK_BYTES,
    CHUNK_SAMPLES,
    FakeAudioSource,
    RingAudioBuffer,
    SAMPLE_RATE,
    SoundDeviceSource,
    make_pcm16_silence,
    make_pcm16_speech_like,
)
from assistant.voice.hotkey import FakeHotkeyListener, GlobalHotkeyListener, parse_hotkey
from assistant.voice.pipeline import VoicePipeline
from assistant.voice.tts import FakeTTS, LocalWindowsTTS, SpeechSynthesizer, sanitize_for_speech
from assistant.voice.vad import UtteranceAccumulator, VadDetector
from assistant.voice.wake import FakeWakeEngine, OpenWakeWordEngine, WakeEngine, play_wake_chime

__all__ = [
    "CHUNK_BYTES",
    "CHUNK_SAMPLES",
    "SAMPLE_RATE",
    "FakeAudioSource",
    "FakeHotkeyListener",
    "FakeTTS",
    "FakeWakeEngine",
    "GlobalHotkeyListener",
    "LocalWindowsTTS",
    "OpenWakeWordEngine",
    "RingAudioBuffer",
    "SoundDeviceSource",
    "SpeechSynthesizer",
    "UtteranceAccumulator",
    "VadDetector",
    "VoicePipeline",
    "WakeEngine",
    "parse_hotkey",
    "play_wake_chime",
    "sanitize_for_speech",
]
