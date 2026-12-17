# AI Voice & Screen Assistant — Packaging & Hardware Checklist

## 1. Packaging & Dependency Boundaries

- **Base Remote PC Agent (`requirements.txt` / `build_exe.ps1`)**:
  - Core remote-control features (LAN/Relay WebSocket, E2E encryption, file transfer, screen control, Phone Link) run with zero assistant extras installed.
  - All `assistant/*` modules stay strictly free of `tkinter` and Windows-only top-level imports (`test_assistant_package_is_tkinter_free`).
- **Optional Assistant Extras (`requirements-assistant.txt`)**:
  - PC Voice (Phase 2): `sounddevice>=0.4.6`, `openwakeword>=0.6.0` (+ ~3 MB ONNX wake weights downloaded/cached outside git), `webrtcvad-wheels>=2.0.10`, `pyttsx3>=2.90`, `keyring>=25.0.0`.
  - PC GUI Control (Phase 3): `uiautomation>=2.0.20`, `comtypes>=1.4.0`.
  - When bundling a full executable with assistant features enabled, include `assistant` submodules (`--collect-submodules assistant`) and `protocol/assistant-protocol.v1.json` (`--add-data "protocol/assistant-protocol.v1.json;protocol"`).
- **Android APK (`android-controller-app-fixed/android-app`)**:
  - Standard debug/release Gradle build (`./gradlew testDebugUnitTest assembleDebug`).
  - Wake-word listening (`AssistantService`) uses `FOREGROUND_SERVICE_MICROPHONE`, starts **only** on explicit user toggle, pauses automatically during telephony calls (`READ_PHONE_STATE`), and respects Android Accessibility & Notification Listener explicit consent dialogs (`AssistantOnboarding`).

---

## 2. Section 15 Hardware Verification Checklist (Manual Sign-off)

Target devices: **HP EliteBook 840 G4 (Windows)** + **User Android Phone**.

- [ ] **Lock screen (`Win+L`)**: `PCNode.get_state()` reports `locked=True`, refuses GUI actions cleanly, reveals no frame content.
- [ ] **UAC prompt / elevated window**: Agent detects `secure_desktop` / elevated foreground window and pauses or asks user cleanly rather than looping silently.
- [ ] **DPI scaling & two monitors**: Element rects & coordinates align across primary/secondary displays and 125%/150% Windows scaling.
- [ ] **Relay over mobile data (`RelayE2E`)**: Voice wake/text task from phone on cellular -> Relay (`wss://`) -> PC Hub -> result & audio reply with E2E AES-256-GCM encryption.
- [ ] **Phone locked**: `PhoneNodeBridge` reports `locked=true`, refuses `node.act` (`secure_desktop`).
- [ ] **Phone in a call**: `AssistantService` automatically transitions wake pipeline to `PAUSED_CALL` during active phone call and resumes cleanly after hangup.
- [ ] **Battery saver**: Confirm Android wake listening pauses/stops via notification Stop button or Wake toggle with zero stray wakelocks.
- [ ] **Hindi & Hinglish speech**: Scenario 19 (*"mere phone mein 5 minute ka timer lagao"*) & Scenario 14 (*"ruko"* / *"bas"*) execute via local grammar cleanly.
