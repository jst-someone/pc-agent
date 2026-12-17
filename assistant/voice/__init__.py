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
from assistant.voice.tts import (
    FakeTTS,
    KokoroTTS,
    LocalWindowsTTS,
    SpeechSynthesizer,
    create_default_tts,
    discover_kokoro_python,
    pick_kokoro_voice_and_lang,
    sanitize_for_speech,
)
from assistant.voice.vad import UtteranceAccumulator, VadDetector
from assistant.voice.wake import (
    FakeWakeEngine,
    OpenWakeWordEngine,
    WakeEngine,
    WindowsSpeechWakeEngine,
    expand_wake_phrases,
    play_wake_chime,
)

__all__ = [
    "CHUNK_BYTES",
    "CHUNK_SAMPLES",
    "SAMPLE_RATE",
    "FakeAudioSource",
    "FakeHotkeyListener",
    "FakeTTS",
    "FakeWakeEngine",
    "GlobalHotkeyListener",
    "KokoroTTS",
    "LocalWindowsTTS",
    "OpenWakeWordEngine",
    "RingAudioBuffer",
    "SoundDeviceSource",
    "SpeechSynthesizer",
    "UtteranceAccumulator",
    "VadDetector",
    "VoicePipeline",
    "WakeEngine",
    "WindowsSpeechWakeEngine",
    "create_default_tts",
    "discover_kokoro_python",
    "expand_wake_phrases",
    "parse_hotkey",
    "pick_kokoro_voice_and_lang",
    "play_wake_chime",
    "sanitize_for_speech",
]
