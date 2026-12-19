# PC Agent Architecture (`pc-agent-windows-fixed/pc-agent`)

## 1. Execution Modes
Configured via `assistant/config.py` (`AssistantSettings.default_mode`, default `"dry-run"`) and per-session `ai.mode.set`:
- **`dry-run`** (default): Plans steps and previews targets via `WindowsOverlay` / `FakeOverlay`, without mutating UI or executing state-changing actions.
- **`guide`**: Draws non-blocking click-through Win32 GDI callouts (`point`, `circle`, `arrow`, `highlight` + label pills) via `assistant/pc/overlay.py::WindowsOverlay` so the user performs the step themselves. Excludes `secure=True` password rects.
- **`background`**: Executes structured PC tools (`assistant/tools.py`) and UIA/Win32 actions (`assistant/pc/uia_backend.py`) without stealing user focus where supported.
- **`drive`**: Full foreground mouse/keyboard automation (`SendInput` tagged with `AGENT_INJECTED_TAG = 0x52504341`). Disabled by default; requires explicit per-device opt-in on PC and obeys `SafetyGate` (`assistant/gate.py` R0–R3) + `Win32KillSwitchMonitor` (`Esc×2` and human takeover filtering).

Master Switch (`AssistantSettings.enabled`) defaults to **`False`** on fresh start (`D11`).

## 2. Who Plans
- **Tier 1 (Instant Grammar, zero LLM):** `assistant/instant.py::match_instant()` handles deterministic local commands and `STOP_PHRASES` with zero Gemini calls.
- **Tier 2–4 (Planner):** `assistant/brain.py::AssistantBrain` runs on the PC Hub (`MAX_TASK_STEPS = 25`, `MAX_TASK_DURATION_S = 300.0`), calling `AssistantProvider.plan_step()` once per step (`assistant/providers/gemini.py` or `FakeProvider`) and dispatching tool calls to `ToolRegistry` (`pc` local node or remote `android` node).
- All untrusted text (screen/UIA/SMS/notifications) is wrapped and OTP-redacted (`assistant/audit.py::sanitize_untrusted_text`) before reaching the planner.

## 3. Where Audio Is Captured
- **PC local mic:** `assistant/voice/audio.py` (`SoundDeviceSource` / `RingAudioBuffer` 1.0 s pre-roll @ 16 kHz mono PCM16, 80 ms / 1280-sample chunks) -> `assistant/voice/vad.py` (`VadDetector` / `UtteranceAccumulator`, 800 ms end-of-speech silence) -> `assistant/voice/pipeline.py::VoicePipeline`.
- **Phone mic (when phone streams voice to PC):** Captured on Android (`AndroidMicrophoneCapture`) and streamed after wake/PTT as `ai.v1` binary `KIND_AUDIO_IN` frames to `agent.py` -> `AssistantHub`.
- **Zero raw audio/video retention:** Ring buffers are overwritten in RAM and cleared on stop/mute; `store_debug_frames` defaults to `False`; audit logs strip binary audio/frame keys (`assistant/audit.py::_BINARY_KEYS`).

## 4. Where Wake Runs
- **Default on PC:** `assistant/voice/wake.py::WindowsSpeechWakeEngine` runs 100% locally offline:
  - Stage 1: Adaptive RMS noise-floor onset segmenter in Python.
  - Stage 2: Optional `VoicePrintStore` Log-Mel + DTW fast path, plus persistent PowerShell/C# `System.Speech.Recognition` (`"hey onyx"` / `"onyx"` + phonetic variants).
- **Optional ONNX backend:** `OpenWakeWordEngine` (local ONNX Runtime; falls back to `hey_jarvis` when no `"hey onyx"` model is present).
- **Remote wake arbitration:** Phone `ai.wake` messages arbitrate against PC wake timestamps/scores (`AssistantHub`); loser receives `ai.wake.ignore`.

## 5. What Crosses the Link (PC <-> Android)
Over the existing authenticated WebSocket (`agent.py` on port `8765`, optional TLS `wss://`, or `relay_server.py` E2E AES-256-GCM `RPCE`):
- **Assistant JSON (`ai.v1`, strict schema `protocol/assistant-protocol.v1.json`):** `ai.session.*`, `ai.task.start`, `ai.task.updated`, `ai.say`, `ai.confirm.request` / `ai.confirm.reply`, `ai.stop`, `ai.mode.set`, `ai.master_switch`, `ai.wake` / `ai.wake.ignore`, `ai.audio.end`, `ai.settings.get`, `ai.error`, and `node.*` (`node.hello`, `node.observe`, `node.elements`, `node.act`, `node.result`, `node.state`, `node.nack`, `node.frame.meta`).
- **Assistant Binary Frames (13-byte `>BdI` header):** `kind=1` (`KIND_SCREEN_FRAME` JPEG), `kind=2` (`KIND_AUDIO_IN` PCM16 16 kHz), `kind=3` (`KIND_VOICE_OUT` TTS audio).
- **Legacy & Phone Link JSON:** `pair`/`auth`, remote input/screen stream, `RPCF`/`RPCA` file/audio frames, and `link_*` messages (`phone_link.py`).
