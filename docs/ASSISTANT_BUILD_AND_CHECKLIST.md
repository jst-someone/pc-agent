# AI Voice & Screen Assistant — Packaging & Hardware Checklist

## 1. Packaging & Dependency Boundaries

- **Base Standalone EXE / Installer (`build_exe.ps1`, `build_installer.ps1`)**:
  - Built binaries exclude heavy optional ML packages (`openwakeword`, `onnxruntime`, `scipy`, `sklearn`, `matplotlib`, `pandas`, `torch`), reducing `RemotePCAgent.exe` from 183 MB → **43.77 MB** and `PC_Helper_Setup.exe` from 214 MB → **74.04 MB**.
  - On-device PC wake word (`Hey Onyx` / `Onyx`) runs out-of-the-box via Windows `System.Speech.Recognition` (`WindowsSpeechWakeEngine`), and global hotkey `Ctrl+Space` opens `QuickCommandBar`.
  - Kokoro-82M TTS runs via configured `tts_python` subprocess (optional external venv) with automatic Windows SAPI fallback.
  - All `assistant/*` modules stay strictly free of `tkinter` (`test_assistant_package_is_tkinter_free` passes).
- **Optional Python Extras (`requirements-assistant.txt`)**:
  - PC Voice (Phase 2): `sounddevice>=0.4.6`, `webrtcvad-wheels>=2.0.10`, `pyttsx3>=2.90`, `keyring>=25.0.0`, and optional `openwakeword>=0.6.0` for custom `.onnx` wake models.
  - PC GUI Control (Phase 3): `uiautomation>=2.0.20`, `comtypes>=1.4.0`.
- **Android APK (`android-controller-app-fixed/android-app`)**:
  - Built via `./gradlew testDebugUnitTest assembleDebug --no-daemon` → `app-debug.apk` (**7.84 MB**).
  - Wake-word listening (`AssistantService`) uses `FOREGROUND_SERVICE_MICROPHONE`, starts **only** on explicit user toggle, pauses automatically during telephony calls (`READ_PHONE_STATE`), masks OTPs in mirrored notifications (`RemoteNotificationService.maskOtpCodes`), and respects Accessibility & Notification Listener consent dialogs (`AssistantOnboarding`).

---

## 2. Verification & Hardware Checklist (2026-12-17)

Target devices: **HP Laptop (Windows 11, 150% DPI)** + **Android Phone (no ADB device tethered during automated sign-off)**.

### Automated & PC-Side Verified Checks
- [x] **PC Unit Suite**: `94` tests passing (`python -m unittest discover -s tests`), including `test_group_a_ui.py` (UI/UX, OTP masking, pairing click-to-reveal) and `test_group_b_overlay_and_switch.py` (Win32 overlay, password exclusion, Master Switch default OFF & timer persistence).
- [x] **Android Unit Suite & Build**: `./gradlew testDebugUnitTest assembleDebug --no-daemon` → `BUILD SUCCESSFUL` (includes `RemoteNotificationOtpTest`).
- [x] **UAC prompt / elevated window & Lock screen refusal (automated)**: Verified in `test_four_modes_stale_recheck_secure_field_and_uac_block` (`WindowsPCNode.get_state()` reports `locked=True`, `observe()`/`act()` return `secure_desktop` error and zero frame leakage).
- [x] **Password field overlay exclusion**: Verified in `test_overlay_password_exclusion_and_real_win32_overlay_clear_on_stop` (`FakeOverlay`, `WindowsOverlay`, and `WindowsPCNode` skip shapes intersecting `secure=True` elements and clear overlay on Stop/task end).
- [x] **Live Gemini Smoke Test 16a (`check CPU and RAM usage`)**: Verified with `gemini-3.5-flash-lite` in both `dry-run` (`done`, CPU 9.7% / RAM 49%) and `background` (`done`, CPU 14.7% / RAM 49%).
- [x] **Live Confirmation Gate 16c (`lock my laptop`)**: Verified `ai.confirm.request` (`risk: R2`, `countdown_s: 30`, `Lock your PC`) fires before execution.
- [x] **Hindi & Hinglish Mini-Grammar (automated)**: Verified Scenario 19 (`"mere phone mein 5 minute ka timer lagao"`) and Scenario 14 (`"ruko"` / `"bas"`) in `test_gate_and_instant.py` and Android `LocalMiniGrammarTest`.
- [x] **Secret Audit & Doctor**: `0` API keys in repository files, `~/.remote_pc_assistant.toml`, audit logs, or `app-debug.apk`; `python -m assistant.doctor` reports `[OK  ]` across all checks.

### Interactive Hardware Sign-off (Requires Live Phone + Physical Desk Session)
- [ ] **Physical `Win+L` lock screen & live UAC desktop confirmation**: Press `Win+L` during an active voice/remote session and verify agent pause manually.
- [ ] **Live DPI 125%/150% multi-monitor visual spot-check**: Launch `RemotePCAgent.exe`, run `"guide"` / `"drive"` Notepad smoke test interactively (`open Notepad and type hello`) at 150% scaling.
- [ ] **Physical Android phone over cellular Relay (`RelayE2E`)**: Pair phone via `Reveal (2 Min)` QR, switch phone to mobile data, test phone-to-PC `"lock my laptop"`, lock phone screen refusal, active phone-call wake pause (`PAUSED_CALL`), and battery saver stop.
- [ ] **30-minute room audio wake soak test**: Leave `"Hey Onyx"` / `"Onyx"` wake listening active for 30 minutes of ambient speech/media to log real-world false accepts (`< 1 / hr`).
