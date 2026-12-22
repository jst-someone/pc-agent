### Wake Eval — `sapi` (phrase: `hey onyx`, sensitivity=0.50, split=`test`)
- **Evidence classification:** REAL RECORDINGS
- **Positives:** `19/22` detected (`3` missed, **86.4%**, target ≥ 90.0% overall AND in each condition)
- **Negatives (utterance level):** `7/41` negative clips triggered -> **229.85 FA/hour of negative audio** (target < 1.0/h)
- **Negatives (raw triggers):** `7` triggers across `109.6s` (`0.0305h`) -> 229.85/hour
- **NOTE:** negative audio here is dense speech; FA/hour is *per hour of that audio*, not per hour of ordinary use. Use `wake_soak.py` (real time, nobody saying the phrase) for the headline number.
- **Overall targets met:** `FAIL` (conditions below detection target: Headset)
- **Unattributed triggers (arrived outside any clip):** `0`
- **Engine config:** `{"adapt_noise_on_runaway": true, "allow_bare_name": false, "competing_grammar": true, "cooldown_s": 2.0, "end_quiet_chunks": 2, "eval_mode": true, "gate_duration_s": [0.2, 1.55], "gate_enabled": true, "loose_variants": false, "min_confidence": 0.57, "overflow_attempt": false, "phrases": ["hey onyx", "hey onix", "hey onex"], "prefix_marks": [], "profile": "strict", "reject_threshold": 50, "sensitivity": 0.5, "voiceprint_enrolled": 0, "voiceprint_mode": "off", "wildcard_grammar": false}`
- **Engine stats:** `{"accepted": {"sapi": 28}, "candidates_processed": 61, "candidates_submitted": 61, "gated": {}, "queue_dropped": 0, "rejected": {"below_conf": 1, "cooldown": 8, "dictation_won": 9, "none": 15}, "segmenter": {"finals": 61, "noise_adaptations": 34, "overflow_attempts": 0, "prefixes": 0, "runaway_resets": 56, "too_short_dropped": 15}, "vetoed": 0}`
- **Dataset formats (original files):** negative 16k mono: 41, positive 16k mono: 22

| Condition | Positives (Det/Tot) | Det % | Neg Seconds | Neg clips triggered | FA clips/hour | Raw triggers |
|---|---:|---:|---:|---:|---:|---:|
| `Headset` | 7/10 | 70.0% | 0.0s | 0/0 | - | 0 |
| `Negative` | 0/0 | - | 18.0s | 7/11 | 1401.56 | 7 |
| `Normal` | 12/12 | 100.0% | 0.0s | 0/0 | - | 0 |
| `negative_samples` | 0/0 | - | 91.7s | 0/30 | 0.00 | 0 |
