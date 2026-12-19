# Phase 0 Baseline — PC Agent (`pc-agent-windows-fixed/pc-agent`)

Date: 2026-12-19  
Git HEAD: `cc62fef` (`main`)  
Python: `3.14.5` (Windows 11)

## 1. Unit Test Suite Baseline

Command:
```powershell
python -m unittest discover -s tests
```

Result: **PASS — 100 tests (pre-fixture) / 101 tests (with shared protocol fixture test) in ~56.5s (`OK`, exit code 0)**

> Note: On one run (`task-184`), `test_windows_tk_fixture_background_mode_does_not_move_pointer_or_focus` failed transiently when physical mouse cursor movement occurred during the test (`(1262, 909)` -> `(1102, 546)`). Re-running without cursor movement passed (`101/101 OK`).

### Observed Warnings & Teardown Noise (Baseline Failures / Issues to Track)
Even though all 100 assertions passed, the baseline run emitted the following runtime issues:
1. **Tkinter teardown errors** during UI tests:
   - `Exception ignored while calling deallocator <function Variable.__del__>: RuntimeError: main thread is not in main loop`
   - `invalid command name "...<lambda>"` / `invalid command name "..._poll"` while executing `"after" script`
2. **Leaked subprocess warning**:
   - `ResourceWarning: subprocess 12824 is still running` in `subprocess.py:1139`
3. **Library deprecation warning**:
   - `DeprecationWarning: mss.mss is deprecated and will be removed in a future release; use mss.MSS instead` (`capture.py:105`)

## 2. Packaging / Build Baseline
- `PyInstaller 6.22.3` is installed in the Python environment.
- Existing built artifacts present in working directory: `RemotePCAgent.exe` (45,914,114 bytes) and `PC_Helper_Setup.exe` (77,657,863 bytes), built on 2026-12-18 prior to Phase 0.
- Not re-run in Phase 0 baseline to avoid overwriting existing binaries; `build_exe.ps1` and `build_installer.ps1` are present and verified.

## 3. Shared Protocol Fixtures (Added in Phase 0)
- Added `protocol/fixtures/valid/*.json` (all 23 message types from `protocol/assistant-protocol.v1.json`) and `protocol/fixtures/invalid/*.json` (4 negative schema cases).
- Verified via `tests/test_assistant_protocol.py` (`test_shared_protocol_fixtures_valid_and_invalid`).
