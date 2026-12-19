# AI Voice & Screen Assistant — Architecture & Design Decisions

Date: 2026-12-17  
Status: Phases 0–5 complete + Groups A/B post-review hardening & trimmed packaging verified.

---

## D01 — Workspace & Repository Layout
- **Finding**: `pc-agent-windows-fixed/pc-agent` is the git repository (`origin = jst-someone/pc-agent`), while `android-controller-app-fixed/android-app` is a sibling directory outside git. `pc-agent` also contains 12 pre-existing uncommitted local modifications on top of `5702bd3`.
- **Decision**: Place `docs/`, `protocol/`, and `assistant/` inside `pc-agent-windows-fixed/pc-agent/`. Preserve all pre-existing uncommitted WIP files untouched; stage and commit only Phase 0 changes cleanly. Android unit tests in later phases will reference `../../pc-agent-windows-fixed/pc-agent/protocol/assistant-protocol.v1.json` (or copy it via Gradle test task) so both sides validate against the exact same file.

## D02 — Legacy WebSocket Parity vs. Assistant Tool Metadata
- **Finding**: `agent.py`'s `handle_command()` applies permission checks that differ slightly from the Assistant Tool Registry table in spec section 7 (e.g. legacy `set_volume`/`toggle_mute`/`media_key` check `input`, `get_volume` has no check, `list_apps` checks `system_info`, and `exec_command` checks `system_info` before `terminal`), while `get_file` and raw upload binary chunks run in `handle_client()` before `handle_command()`. Also, volume/clipboard helpers reside in `win_helpers.py` rather than `pc_audio.py`.
- **Decision**: Separate the two contracts cleanly inside `assistant/tools.py`:
  1. **Legacy command dispatcher (`LegacyCommandRegistry`)**: Executes all existing `handle_command()` message types (plus `link_*` prefix routing and `_WinlogonBridge` forwarding) with **100% identical** permission checks, side effects, and JSON response shapes. Verified by parity tests.
  2. **Assistant Tool Registry (`ToolRegistry`)**: Exposes the spec section 7 tools (`get_stats`, `list_processes`, `disk_info`, `battery`, `list_apps`, `launch_app`, `open_url`, `list_dir`, `file_meta`, `search_files`, `file_read_text`, `file_move`, `file_copy`, `file_rename`, `mkdir`, `file_delete`, `send_file_to_device`, `clipboard_get`, `clipboard_set`, `volume_get`, `volume_set`, `mute`, `media_key`, `screenshot`, `power`, `schedule_power`, `kill_process`, `run_terminal`, `sms_threads`, `sms_thread`, `sms_send`, `call_dial`, `call_action`, `photos_recent`, `photo_send`, `find_phone`, `set_dnd`, `phone_launch_app`, `phone_open_url`, `phone_set_volume`, `phone_notifications_read`, `set_alarm_or_timer`, `create_calendar_event`, `ui_act`) with their declared permissions (`audio` for volume, `input` for `list_apps`, etc.), risk tiers (`R0`–`R3`), node types (`pc` / `android`), JSON argument schemas, and 3500-character untrusted-output wrapping.

## D03 — `ai_control` Permission Timing
- **Finding**: Spec section 9.2 specifies adding `ai_control` (default `False`) to `DEFAULT_PERMISSIONS` in `pairing.py`, while section 14 schedules "master switch and `ai_control` permission" for **Phase 1**. Existing UI (`ui/components.py` `DeviceCard`) and `tests/test_pairing_and_permissions.py` expect the current 8 keys in Phase 0.
- **Decision**: Leave `pairing.DEFAULT_PERMISSIONS` unchanged in Phase 0 so existing tests and UI remain untouched; add `ai_control: False` in Phase 1 along with the master switch and UI toggle.

## D04 — Protocol `ai.v1` Schema Strictness & Binary Header Coexistence
- **Finding**: Spec section 8 requires JSON Schema 2020-12 with `"additionalProperties": false` ("Reject unknown fields") and examples for every message type. `ai.audio.end` and `ai.settings.get` need clean definitions without inventing undocumented message types, and binary frames on the existing WebSocket currently carry raw JPEG (`0xFF 0xD8`), `RPCF`, or `RPCA`.
- **Decision**:
  1. Model `protocol/assistant-protocol.v1.json` as a strict Draft 2020-12 schema with top-level `oneOf` variants per `type`, `"additionalProperties": false` on both envelope and `data`, and `"examples"` covering all 22 message types (`ai.session.create`, `ai.task.start`, `ai.audio.end`, `ai.confirm.reply`, `ai.stop`, `ai.mode.set`, `ai.wake`, `ai.settings.get`, `ai.session.created`, `ai.task.updated`, `ai.say`, `ai.confirm.request`, `ai.wake.ignore`, `ai.error`, `node.hello`, `node.observe`, `node.elements`, `node.act`, `node.result`, `node.state`, `node.nack`, `node.frame.meta`).
  2. In `ai.settings.get`, `key` is restricted to a whitelist enum and `value` is optional so both client queries (`{key}`) and hub responses (`{key, value}`) validate without unknown fields.
  3. Binary frames for `ai.v1` use the exact 13-byte big-endian header `>BdI` (`kind` in `{1, 2, 3}`, `ts` float64, `seq` uint32); byte 0 (`0x01`, `0x02`, `0x03`) never collides with JPEG (`0xFF`), `RPCF` (`0x52`), or `RPCA` (`0x52`).

## D05 — Android UI Toolkit & Accessibility Service Reuse
- **Finding**: The Android app is View/XML-based (`AppCompatActivity` + `BottomNavigationView` with 4 tabs), not Jetpack Compose, and already includes `RemoteAccessibilityService` and `RemoteNotificationService`.
- **Decision**:
  - In Phase 1/4, add the Assistant UI using XML layouts + `AppCompatActivity` views (adding a 5th `BottomNavigationView` tab `nav_assistant` or replacing/linking seamlessly with existing Monitor tools).
  - In Phase 4, extend `RemoteAccessibilityService` (adding `flagReportViewIds` and runtime-guarded API 30+ `canTakeScreenshot="true"` / `MediaProjection` fallback on API 24–29) instead of registering a second AccessibilityService.
  - Reuse `RemoteNotificationService` for `phone_notifications_read`.

## D06 — No Tkinter / Windows-Only Top-Level Imports in `assistant/`
- **Finding**: Spec sections 3 and 17 require the Hub and Brain to run headless or move off-PC later.
- **Decision**: All modules under `assistant/` (except future `ui/pages/assistant.py` and optional Windows-specific PC node helpers imported lazily inside functions/submodules) remain pure Python/asyncio without top-level `tkinter` or Windows-only imports.

## D07 — Phase 2 Wake Word Engine, License, and Optional Dependencies
- **Finding**: Verified `onnxruntime 1.32.0` (`CPUExecutionProvider`) is preinstalled on PC, while `sounddevice`, `openwakeword`, `webrtcvad`, and `pyttsx3` are absent from base `requirements.txt`. Checked `openWakeWord` licensing: framework source code is Apache License 2.0, and upstream pre-trained wake models are CC BY-NC-SA 4.0 (acceptable for personal non-commercial use per spec section 5.1; custom models can be trained cleanly for commercial distribution). `openwakeword.model.Model(..., inference_framework="onnx")` operates on 80 ms PCM16 16 kHz frames (1280 samples) offline without network access.
- **Decision**: Place optional audio/UIA dependencies (`sounddevice`, `openwakeword`, `webrtcvad-wheels`, `pyttsx3`, `keyring`, `uiautomation`, `comtypes`) in `requirements-assistant.txt`. Implement `assistant/voice/` (`audio.py`, `vad.py`, `wake.py`, `tts.py`, `hotkey.py`, `pipeline.py`) with clean fallbacks (adaptive RMS+ZCR VAD over numpy, Windows SAPI via `pyttsx3` or `System.Speech`, Win32 `RegisterHotKey`) and full Fakes (`FakeAudioSource`, `FakeWakeEngine`, `FakeTTS`, `FakeHotkeyListener`) so typed input always works cleanly when optional packages are absent. On Android, load custom/user-provided `.tflite` wake models via reflection or TFLite runner when present while keeping mic capture, 1 s pre-roll, VAD, push-to-talk, local mini-grammar, and `TextToSpeech` active on-device with zero network audio before wake.

## D08 — Windows UI Automation (`uiautomation 2.0.29` & `comtypes 1.5.0`) + Tk Child HWND Invocation (Phase 3)
- **Verified**: `uiautomation 2.0.29` and `comtypes 1.5.0` installed on Python 3.14.5 (`win32`).
- **Finding**: Native Win32 `EDIT` / `BUTTON` / `STATIC` controls (including when hosted inside a Tkinter window) expose full `ValuePattern.SetValue`, `InvokePattern`, and Control View text names via Windows UIA. Calling `IUIAutomationInvokePattern::Invoke()` across COM against a `Button` child parented by Tk's `TkChild` frame can return `COMError -2147220991` (`CONNECT_E_CANNOTCONNECT`), whereas standard Win32 `PostMessageW(hwnd, BM_CLICK, 0, 0)` triggers the button cleanly without moving the real cursor or changing the foreground window.
- **Decision**: `WindowsUIABackend` attempts standard UIA patterns first (`Invoke`, `Toggle`, `ExpandCollapse`, `SelectionItem`, `Value.SetValue`, `SetFocus`), and falls back to background `BM_CLICK` (`PostMessageW`) strictly when a native `Button` `NativeWindowHandle` raises `COMError` on `Invoke()` — never touching `SetCursorPos`, `SendInput`, or foreground focus in `background` mode.


---

## D09 — Phase 2/5 Voice & TTS (`WindowsSpeechWakeEngine` + External Kokoro-82M)
- **Finding**: Bundling `openwakeword` ONNX models (`--collect-all openwakeword`) forced `scipy` (109.7 MB), `sklearn` (42.5 MB), and `onnxruntime` (52.5 MB) into `RemotePCAgent.exe` (175–183 MB) and had no built-in `"hey onyx"` / `"onyx"` model. Meanwhile Kokoro-82M runs cleanly in a dedicated virtual environment via configured `tts_python` subprocess, and Windows built-in `System.Speech.Recognition` recognizes custom phrases offline with 0 MB bundle overhead.
- **Decision**: Implement `WindowsSpeechWakeEngine` (`assistant/voice/wake.py`) using a compiled persistent C# `System.Speech.Recognition` worker fed via stdin audio pipe (`hey onyx` / `onyx`, `wake_engine = "sapi"` default), alongside `Ctrl+Space` floating `QuickCommandBar` (`ui/quick_command_bar.py`). Route TTS through external Kokoro-82M (`tts_python`) with automatic Windows SAPI fallback when Kokoro runtime is unavailable.

## D10 — Real Click-Through Win32 Overlay (`WindowsOverlay`) Without Tkinter
- **Finding**: Keeping `assistant/` strictly Tkinter-free (`D06`) originally left `assistant/pc/overlay.py` with only `FakeOverlay`.
- **Decision**: Implement `WindowsOverlay` in `assistant/pc/overlay.py` using pure `ctypes` Win32 GDI/User32 layered topmost click-through windows (`WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` with `LWA_COLORKEY` and `WM_NCHITTEST -> HTTRANSPARENT`), supporting `point`, `circle`, `arrow`, and `highlight` + pill labels, password-field bounding-box exclusion (`set_excluded_rects`), and immediate clear on stop / task end (`FakeOverlay` retained for unit tests). Keep `ui/assistant_overlay.py` as a compatibility alias.

## D11 — Master Switch Default & Explicit Persistence
- **Decision**: Fresh start keeps the Master Switch `OFF` (`AssistantSettings.enabled = False`). Timed sessions (`15m` / `1h`) show a live remaining countdown (`Xm YYs left`) and do not persist `enabled = True` across restarts; only explicit `"Until turned off"` selection persists `enabled = True` (and turning OFF clears it).

## D12 — Packaging & Bundle Trimming
- **Decision**: Exclude `openwakeword`, `onnxruntime`, `scipy`, `sklearn`, `matplotlib`, `pandas`, `torch`, `pytest`, and `tkinter.test` from `build_exe.ps1` since built-in SAPI wake and external `tts_python` Kokoro worker require zero heavy ML packages in the standalone binary. Reduces `RemotePCAgent.exe` from 183 MB to 43.77 MB and `PC_Helper_Setup.exe` from 214 MB to 74.04 MB while keeping full functionality.

## D13 — Phase 0 v3 Baseline, Rule Zero Audit, and Shared Protocol Fixtures (2026-12-19)
- **Verification**: Audited every Section 0.3 and 0.4 claim against the actual working files in `docs/VERIFIED_FACTS.md`. Key discrepancies found vs. earlier zip notes:
  - `assistant/pc/overlay.py` **does** contain `WindowsOverlay` (Win32 GDI) alongside `FakeOverlay`, though interactive multi-monitor/DPI rendering on a real display remains unverified.
  - `MainActivity.kt` **does** register `ViewCompat.setOnApplyWindowInsetsListener` for IME visibility toggling, though full system-bar edge-to-edge inset padding is absent.
  - PC SMS thread list snippets (`phone_link_ui.py:682`) already call `mask_otp_codes`, while conversation message bodies (`phone_link_ui.py:824`) and Android `PhoneLinkHandler.kt` SMS paths (`smsThreads`/`smsThread`/`registerSms`) do not.
- **Shared Fixtures**: Extracted all 23 valid `ai.v1` message types into `protocol/fixtures/valid/<type>.json` plus 4 negative cases in `protocol/fixtures/invalid/*.json`. Both Python (`tests/test_assistant_protocol.py`) and Android (`AssistantProtocolTest.kt`) now validate the exact same fixture files against `protocol/assistant-protocol.v1.json`.
- **Android Build Environment**: Documented in `android-app/docs/BASELINE.md` that Gradle `8.5` requires `JAVA_HOME` set to Android Studio's JBR (`21.0.10`, failing under system JDK `26.0.1`) and `ANDROID_HOME` pointing to `%LOCALAPPDATA%\Android\Sdk`.

## D14 — Phase 1 Security, Privacy (OTP), and Layout Hardening (2026-12-19)
- **1A Pairing PIN Exposure**: Removed PIN from `tray.py::_pin_line` (static `"Show pairing PIN…"`), removed PIN desktop notifications from `agent.py::_show_pin_from_tray` (opens the 2-minute reveal window in local UI instead), removed PIN from startup/post-pairing console output, gated `get_pairing_info()["pin"]` on `pairing_seconds_left() > 0`, and added automatic PIN rotation on window expiry in `pairing.py`. On Android, added `PinRevealState` (masked by default, 2-minute reveal window, auto-hide on `onPause`/expiry with `MobileHostRuntime.rotatePin()`), `FLAG_SECURE` on `SharePhoneActivity` and `AddDeviceActivity`, `numberPassword` input masking on `step3PinInput`, and removed PIN from `MainActivity` Share button text.
- **1B Unified OTP Masking (`docs/OTP_MASKING.md`)**: Extracted shared `assistant/otp.py` (Tkinter-free) used by `phone_link.py`, `assistant/audit.py`, `phone_link_ui.py`, `agent.py`, `tray.py`, `pc_monitor.py`, `ui/pages/activity.py`, `assistant/tools.py`, `assistant/hub.py`, and `assistant/voice/pipeline.py`. Previews mask verification codes even without context words (`G-123456`, `123 456`, bare 4–8 digits) while protecting currency/bank amounts, dates, phones, order/account IDs, and telemetry units (`0/16` FN, `0/9` FP across `protocol/fixtures/otp_cases.json`). On Android, `RemoteNotificationService.maskOtpCodes` implements the identical spec and `PhoneLinkHandler` masks outbound SMS threads/messages/incoming texts before leaving the phone unless explicitly revealed.
- **1C Layout & DPI Scaling**: Replaced PC fixed `224px`/`66px` sidebar and fixed `74px` message row heights with measured-font + DPI-scaled metrics (`ui/theme.py::ThemeManager.dpi_scale`, `ui/app_shell.py::compute_sidebar_metrics` + `ellipsize_px` + tooltips, `phone_link_ui.py` line-metrics row layout) and made dialogs resizable with dynamic `wraplength`. On Android, added `res/values-night/colors.xml` + Light `res/values/colors.xml`, replaced all 38 hardcoded hex colors and 246 layout text/hint literals with `@color/`/`@string/`, extracted `include_settings_phone_link.xml`, fixed `tab_settings.xml` / `tab_home.xml` / `activity_main.xml` switch-row spacing and button wrapping (`wrap_content` + `minHeight="48dp"`), and added `systemBars() | displayCutout()` inset handling in `MainActivity.kt`.
