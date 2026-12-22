# Gemini Live (`bidiGenerateContent`) Spike Findings — Phase 11.3

**Date:** 2026-12-21
**Status:** Stopped at decision gate (`gemini.use_live = False` default retained; no unverified live provider enabled)

## Question
Can Gemini Live (`bidiGenerateContent`, configured via `gemini.live_model`) accept low-FPS screenshots + audio and emit structured tool calls reliably while preserving safety gates, OTP redaction, password-field exclusion, and budget limits?

## Findings
1. **Current repo state:** `GeminiSettings.live_model` is already a config field (`""` by default) and `GeminiSettings.use_live` now defaults to `False`. No live WebSocket streaming session was executed against the external Gemini API in this environment.
2. **Safety & privacy considerations:**
   - Streaming continuous frames and audio increases exposure risk compared to discrete redacted `Observation` snapshots (Phase 8).
   - Every tool call returned by a streaming model would still need to pass through `SafetyGate` (R0–R3), `master_switch` OFF guards, OTP masking, and Phase 8 post-action verification.
3. **Budget & reliability:**
   - Discrete `plan_step()` calls paired with expanded Tier-1 instant grammar (`instant.py`, `LocalMiniGrammar.kt`) and UIA-first observation already eliminate LLM calls, frames, and tokens on high-frequency commands.
   - Bidirectional streaming requires separate reconnection, barge-in cancellation, and fallback-to-discrete-REST logic before it can replace or sit beside the verified `brain.py` loop.

## Decision
- **Do not enable `GeminiLiveProvider` yet.** Keep `gemini.use_live = False` by default.
- Re-evaluate in an owner-supervised session with a live API key and explicit network budget cap.
