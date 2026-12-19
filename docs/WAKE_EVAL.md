# Wake Word Evaluation Report (`docs/WAKE_EVAL.md`)

**Targets (Stage B acceptance):**
- **Detection rate:** `≥ 90%` at `1–2 m`
- **False-accept rate:** `< 1` false accept per hour in ordinary negative audio

---

## Stage A Baseline Status — `[OWNER_PENDING]`

> **Notice:** Real owner recordings under `wake_eval/positives/` and `wake_eval/negatives/` have not been captured yet. No synthetic results may be treated as acceptance evidence.

### Per-Condition Evaluation Matrix (To Be Populated in Milestone 3.4 [OWNER])

| Platform & Engine | Condition | Mic | Phone State | Positives (Det/Tot) | Det % | Neg Seconds | False Accepts | FA/hour | Pass? |
|---|---|---|---|---:|---:|---:|---:|---:|---|
| PC · `WindowsSpeechWakeEngine` (`sapi`) | Quiet `0.5m` | Built-in | N/A | _pending_ | - | - | - | - | - |
| PC · `WindowsSpeechWakeEngine` (`sapi`) | Quiet `1m` | Built-in | N/A | _pending_ | - | - | - | - | - |
| PC · `WindowsSpeechWakeEngine` (`sapi`) | Quiet `2m` | Built-in | N/A | _pending_ | - | - | - | - | - |
| PC · `WindowsSpeechWakeEngine` (`sapi`) | Quiet `3m` | Built-in | N/A | _pending_ | - | - | - | - | - |
| PC · `WindowsSpeechWakeEngine` (`sapi`) | TV/music/speech | USB/BT Headset | N/A | _pending_ | - | - | - | - | - |
| PC · `WindowsSpeechWakeEngine` (`sapi`) | Fan/street noise | External Mic | N/A | _pending_ | - | - | - | - | - |
| Android · `LocalAcousticWakeEngine` | Quiet `1m` | Built-in | Screen ON | _pending_ | - | - | - | - | - |
| Android · `LocalAcousticWakeEngine` | TV/music/speech + near-misses | Built-in | Screen ON | _pending_ | - | - | - | - | - |
| Android · `LocalAcousticWakeEngine` | Fan/street noise | Wired/BT Headset | Screen OFF/Locked | _pending_ | - | - | - | - | - |
| Android · `LocalAcousticWakeEngine` | Doze / battery-saver | Built-in | Battery / Charging | _pending_ | - | - | - | - | - |
| Android · `LocalAcousticWakeEngine` | Concurrent app using audio | Built-in | Screen ON | _pending_ | - | - | - | - | - |
