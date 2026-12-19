# Owner v3 Review Checklist

Imported from the v3 review context (Sections 0.1, 0.3, 0.4) after verifying every item against the current codebase in `docs/VERIFIED_FACTS.md`.  
One row per defect; updated as subsequent phases resolve items.

Status values: `OPEN` | `NEEDS_REPRO` | `IN_PROGRESS` | `FIXED` | `WONT_FIX`

## PC Agent (`pc-agent-windows-fixed/pc-agent`)

| ID | Area | Defect / Finding | Source Location | Status |
|---|---|---|---|---|
| V3-PC-01 | Wake / Voice | `VoicePipeline.__init__` defaults `wake_phrase="hey agent"` instead of `"hey onyx"` | `assistant/voice/pipeline.py`, `assistant/config.py` | FIXED |
| V3-PC-02 | Wake / Instant | `strip_wake_prefix` defaults `wake_phrase="hey agent"` instead of `"hey onyx"` | `assistant/instant.py` | FIXED |
| V3-PC-03 | Wake | `OpenWakeWordEngine` has no `"hey onyx"` model and silently falls back to `"hey_jarvis"` | `assistant/voice/wake.py` (`WakeModelUnavailableError`) | FIXED |
| V3-PC-04 | Config | `GeminiSettings.live_model` field exists in config schema but is unused | `assistant/config.py:63` | OPEN |
| V3-PC-05 | Overlay | `WindowsOverlay` exists in code (contradicting earlier zip note of `FakeOverlay`-only), but real display rendering on multi-monitor / 125–150% DPI has not been verified interactively | `assistant/pc/overlay.py:158-477` | NEEDS_REPRO |
| V3-PC-06 | Pairing PIN | Tray menu exposes live pairing PIN in menu item label (`Show Pairing PIN (<pin>)`) | `tray.py:171-178` | FIXED |
| V3-PC-07 | Pairing PIN | `_show_pin_from_tray` pops a desktop notification containing live PIN with no reveal gate | `agent.py:2411-2413` | FIXED |
| V3-PC-08 | Pairing PIN | Console prints live pairing PIN at startup and after each device pairs | `agent.py:1387,2461` | FIXED |
| V3-PC-09 | Pairing PIN | `get_pairing_info` returns live PIN unconditionally in its payload | `agent.py:2086-2088` | FIXED |
| V3-PC-10 | OTP Masking | `phone_link.mask_otp_codes` (and `assistant/audit.py::redact_otp`) masks 4–8 digit codes only when a context keyword appears; bare codes are unmasked | `assistant/otp.py`, `phone_link.py`, `assistant/audit.py` | FIXED |
| V3-PC-11 | OTP Masking | PC conversation message view (`refresh_conversation`) and logs display/store unmasked SMS bodies (only toast and thread snippet mask OTPs) | `phone_link_ui.py`, `tray.py`, `pc_monitor.py`, `ui/pages/activity.py`, `assistant/tools.py`, `assistant/hub.py`, `assistant/voice/pipeline.py` | FIXED |
| V3-PC-12 | UI / Sidebar | Fixed 224 px / 66 px (`<880` px) sidebar with fixed-cell icons truncates long labels/subtitles and px values are not DPI-scaled | `ui/app_shell.py`, `ui/theme.py` | FIXED |
| V3-PC-13 | UI / AI Control | `"AI Control is not granted for your phone"` banner only shown on `ui/pages/assistant.py`; missing from Dashboard, Devices, Tray, QuickCommandBar, and Android UI | `ui/pages/assistant.py`, `ui/quick_command_bar.py`, `tray.py`, `agent.py`, `AssistantClient.kt`, `AssistantTabController.kt` | FIXED |
| V3-PC-14 | UI / Sizing | Hardcoded `wraplength` values (280–760 px) do not adapt dynamically to window width / DPI | `ui/pages/assistant.py`, `ui/components.py` | FIXED |
| V3-PC-15 | UI / Dialogs | Fixed-size non-resizable dialogs (`resizable(False, False)`, e.g. `420x230`) and root `minsize(480, 380)` can clip at high DPI/scaling | `ui/pages/assistant.py`, `ui/components.py`, `ui/app_shell.py` | FIXED |
| V3-PC-16 | UI / Lifecycle | 37 `.after()` / `threading.Thread` sites in `ui/`; Tkinter test teardown emits `Variable.__del__` / `invalid command name ... _poll` errors | `ui/app_shell.py` | FIXED |
| V3-PC-17 | Tests / Cleanup | Baseline test run emits `ResourceWarning: subprocess is still running` and `mss.mss` deprecation warning | `capture.py:105` | FIXED |

---

## Android App (`android-controller-app-fixed/android-app`)

| ID | Area | Defect / Finding | Source Location | Status |
|---|---|---|---|---|
| V3-AND-01 | Wake | `LocalAcousticWakeEngine` uses RMS energy gate + DTW / `scoreOnyxPhoneticCadence` cadence heuristic, not keyword recognition (false-accept rate unmeasured) | `assistant/WakeWordEngine.kt:16-120`, `assistant/VoicePrintMatcher.kt:73-137` | NEEDS_REPRO |
| V3-AND-02 | Wake | `"hey onyx"` hardcoded in `AssistantVoiceRuntime`, `PhoneStandaloneAgent`, `VoiceCapturePipeline`, `AssistantClient` (and `"hey agent"` in `AssistantProtocol.makeWake`) | `AssistantService.kt`, `PhoneStandaloneAgent.kt`, `VoiceCapturePipeline.kt`, `AssistantClient.kt`, `AssistantProtocol.kt`, `WakeWordEngine.kt` | FIXED |
| V3-AND-03 | Wake / Boot | `LinkBootReceiver` calls `AssistantService.start()` (`foregroundServiceType="microphone"`) on `BOOT_COMPLETED` when `ai_wake_boot_restart` is enabled, restricted on Android 14+ | `LinkBootReceiver.kt`, `AssistantService.kt` (`WakeOptInPolicy`, `onDeviceBooted`) | FIXED |
| V3-AND-04 | Pairing PIN | `SharePhoneActivity` displays `PhoneHostState.currentPin` in large always-visible `sharePinBig` (and `MainActivity` subtitle displays PIN when running) | `SharePhoneActivity.kt`, `PinRevealState.kt`, `AddDeviceActivity.kt`, `MainActivity.kt:1599` | FIXED |
| V3-AND-05 | OTP Masking | `PhoneLinkHandler` sends unmasked SMS threads, thread messages, and incoming SMS to PC (`smsThreads`, `smsThread`, `registerSms`) | `PhoneLinkHandler.kt`, `RemoteNotificationService.kt`, `AndroidToolHandler.kt` | FIXED |
| V3-AND-06 | UI / Layout | `tab_settings.xml` `"Messages (SMS)"` row (`SwitchCompat`) potential overlap under font scale 1.3/2.0, 360dp width, or long strings (also check PC Messages UI) | `include_settings_phone_link.xml`, `tab_settings.xml`, `tab_home.xml`, `activity_main.xml` | FIXED |
| V3-AND-07 | Docs | Android `README.md` states 4 tabs while `bottom_nav_menu.xml` has 5 items (`nav_assistant` added) | `README.md:21`, `res/menu/bottom_nav_menu.xml` | FIXED |
| V3-AND-08 | UI / Theme | No `values-night` resource qualifier despite `Theme.MaterialComponents.DayNight.NoActionBar` | `res/values/colors.xml`, `res/values-night/colors.xml`, `res/values/themes.xml` | FIXED |
| V3-AND-09 | UI / Theme | 38 hard-coded hex colors in XML layouts | `res/layout/*.xml` | FIXED |
| V3-AND-10 | UI / i18n | 244 hard-coded `android:text` / `android:hint` strings in XML layouts instead of `@string/` | `res/layout/*.xml`, `res/values/strings.xml`, `res/values-hi/strings.xml` | FIXED |
| V3-AND-11 | UI / a11y | Only 2 `contentDescription` attributes across all XML layouts | `res/layout/*.xml` | OPEN |
| V3-AND-12 | UI / Responsive | No landscape (`layout-land`) or tablet (`layout-sw600dp`) layouts | `res/layout-land/activity_main.xml`, `res/values-sw600dp/dimens.xml` | OPEN |
| V3-AND-13 | UI / Insets | `MainActivity` `setOnApplyWindowInsetsListener` only hides/shows `bottomNav` for IME; no full system-bar / edge-to-edge inset padding | `MainActivity.kt:247-259` | FIXED |
| V3-AND-14 | UI / Maintainability | Very long monolithic XML layouts (`tab_home` 536 lines, `tab_monitor` 528, `activity_remote_control` 518, `tab_settings` 508, `tab_assistant` 492) | `include_settings_phone_link.xml`, `res/layout/*.xml` | OPEN |
| V3-AND-15 | Build Tooling | Gradle wrapper fails under system JDK `26.0.1` and without `local.properties` / `ANDROID_HOME`; requires JBR 21 (`C:\Program Files\Android\Android Studio\jbr`) and `ANDROID_HOME` | `gradle.properties`, `README.md` | OPEN |
