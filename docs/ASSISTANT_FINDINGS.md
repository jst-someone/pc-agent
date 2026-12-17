# AI Voice & Screen Assistant — Codebase Findings (Phase 0)

Date: 2026-12-17  
Repositories inspected:
- PC Agent: `pc-agent-windows-fixed/pc-agent` (`origin`: `https://github.com/jst-someone/pc-agent.git`, branch `main` at `5702bd3` + 12 uncommitted local WIP files)
- Android App: `android-controller-app-fixed/android-app` (standalone Gradle project, no `.git` directory)

---

## 1. Environment & Tooling Verified

| Component | Verified Value | Notes |
|---|---|---|
| Python | `3.14.5` | `pytest` is not installed; test suite runs via `python -m unittest discover -s tests -v` (26/26 existing tests pass in ~16.1s). |
| PC core deps | `mss 10.2.0`, `pyautogui 0.9.54`, `websockets 15.0.1`, `pystray`, `Pillow 13.0.0`, `numpy 2.5.4`, `cryptography 50.0.2` | Installed and importable. |
| PC Phase 0/1 helper deps | `jsonschema 4.26.0`, `httpx 0.28.1`, `tomllib` (stdlib), `onnxruntime` | Installed. |
| PC missing optional deps | `send2trash`, `keyring`, `openwakeword`, `sounddevice`, `webrtcvad`, `pyttsx3`, `uiautomation`, `comtypes` | `files.py` already falls back cleanly to Windows `SHFileOperationW` when `send2trash` is absent. Voice/UIA/keyring will be optional in `requirements-assistant.txt` with graceful fallbacks. |
| ADB | `adb.exe` present at `%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe` | Verified present. |
| Java / Android SDK | System `java` is `26.0.1`; Android Studio JBR is `21.0.10`; Android SDK installed under `%LOCALAPPDATA%\Android\Sdk` | `android-app` targets Java 17 (`compileSdk = 34`, `minSdk = 24`, `targetSdk = 34`, AGP `8.2.0`, Kotlin `1.9.22`, Gradle `8.5`). No `local.properties` or `app/src/test` directory exists yet. |

---

## 2. PC Codebase Verification (`pc-agent-windows-fixed/pc-agent`)

### Verified Modules & Entry Points
- **`agent.py` (2282 lines)**:
  - WebSocket server on `0.0.0.0:8765` (optional TLS `wss://` with self-signed cert pinning), UDP discovery on `54545` + online beacon `54546`, plus `relay_loop` E2E AES-256-GCM proxy (`_E2EWebSocket`) and local IPC server (`~/.remote_pc_ipc.json`).
  - `handle_command()` (lines 608–973) is a large `if/elif` chain checking `pairing.get_device_permissions(device_id)` inside individual branches.
  - **Important detail**: `get_file` (lines 1304–1312) and raw binary file upload chunks (`receiver.write`, lines 1152–1171) are handled in `handle_client()` *before* `handle_command()`.
  - **Important detail**: `_WinlogonBridge` forwards `_WINLOGON_FORWARDED` (`mouse_move`, `mouse_rel`, `click`, `double_click`, `drag_start`, `drag_end`, `scroll`, `key_text`, `key_special`, `hotkey`) to `system_broker.py` on `ws://127.0.0.1:8769`, after checking `_INPUT_CMDS` (`input` permission).
  - **Important detail**: `agent.py` creates global singletons (`pairing`, `capture`, `input_ctrl`, `activity`, `pc_monitor`, `laser`) at import time.
- **`pairing.py` (617 lines)**:
  - Stores config in `%USERPROFILE%\.remote_pc_agent.json`.
  - `DEFAULT_PERMISSIONS` has 8 booleans: `view_screen`, `input`, `files`, `clipboard`, `power`, `system_info`, `audio` (all `True`) and `terminal` (`False`).
  - Lockout after `MAX_FAILS = 5` wrong PINs for `LOCKOUT_SECONDS = 300`, rotating PIN; `PAIRING_WINDOW_SECONDS = 120`.
  - Supports `device_uid` deduplication and `ui_prefs` (`DEFAULT_UI_PREFS`).
- **`pc_monitor.py` (943 lines)**:
  - Provides `ActivityRecorder` (`~/.remote_pc_activity.jsonl`, ring buffer `max_mem=250`), `PCMonitor.get_stats()`, `list_processes()`, `kill_process()`, `list_installed_apps()`, `launch_app()`, `list_startup_apps()`, `get_location()`, `set_keep_awake()`, `schedule_power()`, `cancel_scheduled_power()`, `open_url_on_pc()`, `build_shell_argv()`, `run_assistant_query()`.
  - Note method name: `open_url_on_pc()` (spec section 7 mentions `pc_monitor.open_url`).
- **`files.py` (367 lines)**:
  - `list_directory()`, `FileReceiver`, `delete_path()`, `rename_path()`, `mkdir_path()`, `is_path_allowed()`, `resolve_upload_directory()`.
  - Recycle Bin deletion uses `send2trash` if installed, otherwise `_windows_recycle_bin()` via `ctypes` `SHFileOperationW`.
  - Note: `file_move`, `file_copy`, `file_meta`, `search_files`, `file_read_text` do not exist yet in `files.py` and will be added cleanly for the assistant tool registry.
- **`win_helpers.py` (551 lines) & `pc_audio.py` (223 lines)**:
  - Volume control (`get_volume_state()`, `set_volume_percent()`, `set_volume_mute()`) and clipboard (`get_clipboard_text()`, `set_clipboard_text()`, `get_clipboard_seq()`) live in **`win_helpers.py`** (via Windows CoreAudio COM and User32), **not** `pc_audio.py` (`pc_audio.py` only implements `WasapiLoopbackStream` for loopback audio streaming).
  - `get_uac_or_elevated_status()` already detects `"secure_desktop"` (`OpenInputDesktop` fails) and `"elevated_window"`.
  - `LaserOverlay` already exists in `win_helpers.py` using click-through `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW`.
- **`capture.py` (241 lines) & `input_control.py` (189 lines)**:
  - `ScreenCapture` uses `mss` on a dedicated thread pool, supports monitor switching, normalized crop, CRC32 change gating, and locked-screen placeholder frames.
  - `InputController` uses Windows `SendInput` for mouse clicks/scroll and Unicode typing, plus `pyautogui` for key presses/hotkeys.
- **`phone_link.py` (300 lines)**:
  - `PhoneLinkHub` manages `link_*` messages (`link_get_status`, `link_find_phone`, `link_set_dnd`, `link_sms_threads`, `link_sms_thread`, `link_sms_send`, `link_calls_recent`, `link_call_action`, `link_photos_recent`, `link_photo_thumb`, `link_photo_send`) thread-safely without UI or network imports.
- **`adb_bridge.py` (471 lines)**:
  - `AdbMobileBridge` already provides mDNS discovery, wireless connect/pair, `tcpip 5555`, `capture_jpeg`, `tap`, `swipe`, `keyevent`, `input_text`, `get_screen_size`.
- **`ui/` & `tray.py` & `build_exe.ps1`**:
  - Fluent Windows 11 Tkinter shell in `ui/app_shell.py` (`AppShell`), pages under `ui/pages/` (`dashboard`, `pairing`, `devices`, `activity`, `settings`), shared components in `ui/components.py` (including `ConfirmDialog`, `ToastNotification`, `DeviceCard`).
  - `build_exe.ps1` and `build_installer.ps1` use PyInstaller `--onefile` with explicit `--hidden-import` flags.

### Subtle Legacy Permission Discrepancies Found in `agent.py`
To maintain 100% legacy backward compatibility (spec section 10.1):
- Legacy `set_volume`, `toggle_mute`, `media_key` check `perms.get("input", True)` (not `"audio"`, which only gates `audio_start`), and `get_volume` has no permission check.
- Legacy `list_apps` checks `perms.get("system_info", True)`, whereas assistant tool `list_apps` in spec section 7 specifies `input` / `R1`.
- Legacy `exec_command` checks `system_info` first, then `terminal`.
- Legacy `set_stream` clamps `enabled` using `perms.get("view_screen", True)` without sending `permission_denied`.
- Legacy `ping`, `set_quality`, `set_monitor`, `set_crop`, `get_logs`, `get_snippets`, `get_volume`, `laser_off`, `audio_stop`, `mobile_notification`, `get_permissions`, `rotate_token`, `link_*` have no permission gate in legacy `handle_command()`.

---

## 3. Android Codebase Verification (`android-controller-app-fixed/android-app`)

### Checking Spec ASSUMPTIONs
| Spec Item / ASSUMPTION | Verified Reality | Adaptation Needed |
|---|---|---|
| Package name `com.example.remotepc` (ASSUMPTION) | **CONFIRMED**: `namespace = "com.example.remotepc"`, `applicationId = "com.example.remotepc"`. | None. |
| Speaks same JSON session (`pair`, `auth`, `link_*`) (ASSUMPTION) | **CONFIRMED**: `RemoteSessionClient.kt` + `PhoneLinkHandler.kt` + `AddDeviceActivity.kt` use the exact JSON messages (`pair`, `auth`, `ping`, `assistant_query`, `link_*`) plus `RelayCrypto` (`RPCE` AES-256-GCM) and binary `RPCF` / `RPCA` / JPEG frames. | Check 13-byte `ai.v1` binary header routing in `RemoteSessionClient.kt` (`0x01/0x02/0x03` vs JPEG `0xFF 0xD8` and `RPCF`/`RPCA`). |
| `minSdk` (ASSUMPTION) | **`minSdk = 24`** (Android 7.0), `targetSdk = 34`, `compileSdk = 34`. | Guard API 30+ `AccessibilityService.takeScreenshot()` and API 33+ `POST_NOTIFICATIONS` / API 34 `FOREGROUND_SERVICE_MICROPHONE`. |
| UI toolkit (ASSUMPTION) | **XML Views + AppCompat + Material Components (`BottomNavigationView`, `AlertDialog`)**, NOT Jetpack Compose. | Build `AssistantScreen` (or `AssistantTab` / View layout + helper controller) using XML views & `AppCompatActivity` consistent with `MainActivity.kt` (`BottomNavigationView` currently has 4 items, supports 5). |
| Existing accessibility service | **`RemoteAccessibilityService` already exists** (`canPerformGestures="true"`, `canRetrieveWindowContent="true"`, `flagDefault\|flagRetrieveInteractiveWindows`). Does **not** yet have `canTakeScreenshot="true"` or `flagReportViewIds`. Coupled to `MobileHostRuntime`. | Extend `RemoteAccessibilityService` (or share its capabilities) for `PhoneNodeService` so users do not have to enable two separate AccessibilityServices. |
| Existing notification listener | **`RemoteNotificationService` (`NotificationListenerService`) already exists** (`NotificationMirrorBus`). | Reuse/extend `RemoteNotificationService` for `phone_notifications_read` in Phase 4. |
| Existing services & Wake-on-LAN | `PcSessionService` (`connectedDevice` FGS), `PhoneHostService` (`mediaProjection` FGS), `WakeOnLan.kt`, `TokenStore.kt` (AndroidKeyStore AES-256-GCM), `ConnectionManager.kt` (`StateFlow`). | Add `AssistantService` (`foregroundServiceType="microphone"` + `RECORD_AUDIO` + `FOREGROUND_SERVICE_MICROPHONE`) in Phase 2; reuse `ConnectionManager` and `WakeOnLan`. |
| Existing Android `assistant_query` UI | `MainActivity` Monitor tab already has an "Assistant" sub-tab (`assistantBox`, `cmdModeAssistantBtn`) sending `assistant_query` and `exec_stream`. | Keep `assistant_query` compatibility while adding dedicated Assistant UX in Phase 1/2/4. |
| Existing Android tests | No `app/src/test` unit tests exist yet. | Create `app/src/test` JVM unit tests using `org.json` / schema test fixtures in Phase 1/4. |
