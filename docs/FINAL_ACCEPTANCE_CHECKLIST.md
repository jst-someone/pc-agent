# Final Acceptance Checklist — Manual Real-Device Verification (`v2.0.0`)

**Rebuilt Artifacts (Phase 15):**
- `pc-agent/PC_Helper_Setup.exe` (`SHA256: 6AE066D00275116FA509C257318442F639ACCDBACDB1B7C7EFA18B7B663E95F6`)
- `pc-agent/RemotePCAgent.exe` (`SHA256: B8DF96FC0D2839C7967479508F0B48F7A39594B9378FB0EA438024D45BE70083`)
- `android-app/app/build/outputs/apk/release/app-release-unsigned.apk` (`versionCode 2`, `versionName "2.0.0"`, `SHA256: BB876866C6B6FBE7FF100B36E20B42155C4E83DD64D91A6B5D63E1504BC77FE0`) — **sign with release keystore before installing**.

> Automated unit, snapshot, protocol, safety, and regression tests passed (`124/124` PC cumulative suite + Phase 16 `4/4`; Android `testDebugUnitTest` PASSED). All 13 items below require manual real-device execution (`[OWNER]`).

| # | Acceptance Check | Automated Pre-Check | Manual Status (`[OWNER]`) | Notes |
|---:|---|---|---|---|
| 1 | **Fresh PC install:** assistant OFF; pairing PIN/QR hidden until "Reveal"; PIN absent from tray menu, notifications, and console. | Phase 1A & 2A (`test_pairing_and_permissions`, `test_tray`, `test_phase2_master_switch`) | `[ ] PASS / [ ] FAIL` | Run `PC_Helper_Setup.exe` on clean Windows 11 VM |
| 2 | **Fresh phone install:** assistant/wake OFF; share-phone PIN masked; OTP SMS masked in notification, message list, and on PC. | Phase 1A/1B/2A (`RemoteNotificationOtpTest`, shared OTP corpus) | `[ ] PASS / [ ] FAIL` | Check `FLAG_SECURE` on recents/screenshots |
| 3 | **AI Control mismatch:** enable assistant with phone's AI Control OFF → both devices show actionable message; grant → works. | Phase 2B (`test_phase2_permission_mismatch`) | `[ ] PASS / [ ] FAIL` | Test revoking mid-task too |
| 4 | **Wake phrase:** PC and phone (screen off) per measured results; unavailable engine says so and PTT works. | Phase 3 (`test_phase3_wake_harness`, `WakeTriggerPolicyTest`) | `[ ] PASS / [ ] FAIL` | Complete `>= 3h` soak to prove `< 1 FA/h` |
| 5 | **Steering:** "Open Notepad and type hello", then "no, type goodbye"; typed correction from phone. | Phase 6 (`test_phase6_session_and_steering`, `Phase6SessionAndSteeringTest`) | `[ ] PASS / [ ] FAIL` | Verify final text is `goodbye` |
| 6 | **Highlight/annotation:** correct control at PC `150%` DPI; phone highlights before tapping. | Phase 10 (`test_phase10_cursor_annotations`, `Phase10AndroidOverlayTest`) | `[ ] PASS / [ ] FAIL` | Inspect GDI cursor glyph + shapes visually |
| 7 | **Consequential confirmation:** permanent delete, send SMS request confirmation; "no" cancels. | Phase 13 (`test_phase13_safety_parity`, `test_gate_and_instant`) | `[ ] PASS / [ ] FAIL` | Confirm zero side effects on "no" |
| 8 | **Stop paths:** PC Esc×2, Stop control, mouse movement; phone Stop button and Volume-Down ×3. | Phase 13 (`test_13_2_stop_paths_under_500ms_and_clear_overlay`) | `[ ] PASS / [ ] FAIL` | Confirm `< 500 ms` and overlays vanish |
| 9 | **UI matrix:** PC `100/150/200%` on 2 monitors, dark/light, sidebar not truncated; phone font scale `2.0`, dark mode, landscape, `360 dp` & tablet, TalkBack, Messages row not overlapping. | Phase 4 (`tools/ui_snapshots.py`, 176/176 clean) & Phase 5 (`lintDebug` a11y = 0 errors) | `[ ] PASS / [ ] FAIL` | Attach before/after screenshots if any issue |
| 10 | **Power/offline:** PC asleep → phone Wake-on-LAN; PC offline → phone standalone commands. | Phase 12 (`RemoteAgentController`, `Phase12RemoteAgentTest`) | `[ ] PASS / [ ] FAIL` | Verify offline banner appears |
| 11 | **Task recovery:** multi-step task, force failure mid-way (close target app or kill app) → honest report, offers resume, re-observes first, never repeats delete/send. | Phase 7 (`test_phase7_task_manager`, `Phase7TaskLifecycleTest`) | `[ ] PASS / [ ] FAIL` | Verify interrupted banner on restart |
| 12 | **Visual verification:** "Open VS Code and create a Python file" → each stage verified in log; slow start & unexpected dialog handled cleanly. | Phase 8 (`test_phase8_visual_engine`, `Phase8VisualObservationTest`) | `[ ] PASS / [ ] FAIL` | Check `Windows.Media.Ocr` log output |
| 13 | **Remote VS Code flow:** from phone, "open my project in VS Code and run the application" while away; watch progress, steer, approve terminal step, pause, resume, stop; drop & restore connection mid-task. | Phase 12 (`test_phase12_remote_agent`, `Phase12RemoteAgentTest`) | `[ ] PASS / [ ] FAIL` | Test over both LAN and relay |

## Sign-Off
- **Owner:** Aman
- **Date:** `____-__-__`
- **Release Decision:** `[ ] Approve v2.0.0 tag` / `[ ] File defect & rebuild`
