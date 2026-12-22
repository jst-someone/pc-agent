# Release Notes — PC Helper & Android Controller `v2.0.0`

**Date:** 2026-12-22
**Scope:** Phases 0–15 complete (Tier 1: Windows 11 PC + Android). Tier 2 (macOS/Linux, Phase 16) is excluded from this release.

## Shipped Artifacts & SHA-256 Hashes

| Artifact | Version | Size (bytes) | SHA-256 |
|---|---|---:|---|
| `RemotePCAgent.exe` | `2.0.0` | `72,819,162` | `B8DF96FC0D2839C7967479508F0B48F7A39594B9378FB0EA438024D45BE70083` |
| `PC_Helper_Setup.exe` | `2.0.0` | `104,304,975` | `6AE066D00275116FA509C257318442F639ACCDBACDB1B7C7EFA18B7B663E95F6` |
| `app-release-unsigned.apk` (`arm64-v8a`) | `2.0.0` (`versionCode 2`) | `27,946,565` | `BB876866C6B6FBE7FF100B36E20B42155C4E83DD64D91A6B5D63E1504BC77FE0` |

### Hygiene Checks
- Lean PC build excludes `scipy`, `sklearn`, `matplotlib`, `pandas`, `torch`, `pytest`, and `tkinter.test`.
- Bundles `assistant/voice/models/hey_onyx.onnx` (v3) and `protocol/assistant-protocol.v1.json`.
- Binary scan: `AIzaSy` API key pattern absent (`False`).

## Automated Test Results
- **PC cumulative regression suite (`tests/run_regression.py`):** **`124/124` passed** (`185.532s`) — covers frozen Phase 1 security/OTP/layout tests plus Phases 2, 3, 4, 6, 7, 8, 9, 10, 11, 12, 13, and 14.
- **Android build & verification (`clean testDebugUnitTest lintDebug assembleRelease`):**
  - `:app:testDebugUnitTest` — **PASSED**
  - `:app:lintVitalRelease` — **PASSED**
  - `:app:assembleRelease` — **PASSED**
  - `:app:lintDebug` — **180 `MissingTranslation` errors only** (intentional partial Hindi `values-hi` coverage). `NewApi: 0`, `HardcodedText: 0`, `ContentDescription: 0`, `TouchTargetSizeCheck: 0`, `SpeakableTextPresentCheck: 0`.

## Highlights (Phases 0–14)
- **Safety & privacy defaults:** Master switch OFF by default, wake opt-in OFF by default, pairing PIN masked with 2-minute reveal window & `FLAG_SECURE`, shared OTP masking corpus, zero raw audio/frame retention, and `TakeoverFilter` verified in `doctor.py`.
- **Visual agent engine (Phase 8):** Unified redacted `Observation`, multi-monitor/DPI `CoordinateMapper`, zero-disk-write `WindowsMediaOcrEngine` (`en-GB`, `en-US` verified on host), `ActionVerifier` ladder, and `ElementLocator` recovery.
- **App adapters (Phase 9):** `L1 → L2 → L3` adapters for Notepad, File Explorer (`delete` is `R3`), Windows Settings (`ms-settings:`), VS Code (`run_terminal` is `R3`), Chrome/Edge (DevTools off by default, passwords/cookies/autofill hard-denied), and Android counterpart.
- **Cursor & annotations (Phase 10):** `WindowsOverlay` agent cursor glyph with `cursor_speed`, tagged `TakeoverFilter`-safe movement, `underline`/`text_bubble`/`badge`/`path`, `annotate(...)`, and Android optional highlight overlay.
- **Speed & limits (Phase 11):** Expanded EN/HI/Hinglish Tier-1 instant grammar (`10/10` benchmark hits, `0` tokens, `0` frames), configurable task limits with hard ceilings, and `gemini.use_live = False` default.
- **Remote agent (Phase 12):** PC-authoritative state, single active task guard, one-time step-bound approval tokens, replay/stale/timeout protection, reconnect resync, offline fallback banner, and redacted preview default OFF.
- **Feature matrix & self-test (Phase 14):** Auto-generated `docs/FEATURE_MATRIX.md` and 8-check in-app self-test on both PC and Android.

## Known Limitations & `[OWNER]` Sign-Off Items
- **Wake word soak:** Custom `hey_onyx` v3 ONNX model passed 10-minute live TV/speech soak (`0` triggers) and held-out test split; a full `>= 3-hour` soak is still needed to statistically prove `< 1 FA/hour`.
- **openWakeWord front-end license:** Upstream melspectrogram/embedding models carry CC BY-NC-SA 4.0 (fine for personal use; must resolve before commercial distribution).
- **Release APK signing:** `app-release-unsigned.apk` requires signing with the owner's release keystore before distribution/Play installation.
- **Hindi OCR pack:** `hi-IN` is not installed in Windows `Windows.Media.Ocr` on the build host (only `en-GB`, `en-US` are installed).
- **Clean Windows 11 VM & physical device smoke runs:** End-to-end paired smoke script (clean VM install/uninstall, Redmi 13C font scale 2.0, LAN/relay VS Code task, Volume-Down ×3 Stop latency, live multi-monitor 150% DPI overlay) remain `[OWNER]` checks.
- **Git commit/tag:** PC repo working tree has uncommitted Phase 3 v3 + Phases 4–15 changes; Android repo is not a git repository. Commit and tag `v2.0.0` after owner review.
