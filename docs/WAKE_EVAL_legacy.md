### Wake Eval — `sapi` (phrase: `hey onyx`, sensitivity=0.50, split=`test`)
- **Evidence classification:** REAL RECORDINGS
- **Positives:** `22/22` detected (`0` missed, **100.0%**, target ≥ 90.0% overall AND in each condition)
- **Negatives (utterance level):** `29/41` negative clips triggered -> **952.25 FA/hour of negative audio** (target < 1.0/h)
- **Negatives (raw triggers):** `37` triggers across `109.6s` (`0.0305h`) -> 1214.94/hour
- **NOTE:** negative audio here is dense speech; FA/hour is *per hour of that audio*, not per hour of ordinary use. Use `wake_soak.py` (real time, nobody saying the phrase) for the headline number.
- **Overall targets met:** `FAIL`
- **Unattributed triggers (arrived outside any clip):** `0`
- **WARNING:** Preset requested a voiceprint but --voiceprint none was given: voiceprint disabled for this run.
- **Engine config:** `{"adapt_noise_on_runaway": false, "allow_bare_name": true, "competing_grammar": false, "cooldown_s": 2.0, "end_quiet_chunks": 2, "eval_mode": true, "gate_duration_s": [0.35, 1.55], "gate_enabled": false, "loose_variants": true, "min_confidence": 0.44, "overflow_attempt": false, "phrases": ["hey onyx", "onyx", "hey onix", "onix", "hey onex", "onex", "oh nix", "on x", "hi onyx", "ok onyx", "a onyx"], "prefix_marks": [5, 9, 13, 17], "profile": "legacy", "reject_threshold": 35, "sensitivity": 0.5, "voiceprint_enrolled": 0, "voiceprint_mode": "off", "wildcard_grammar": true}`
- **Engine stats:** `{"accepted": {"sapi": 63}, "candidates_processed": 382, "candidates_submitted": 382, "gated": {}, "queue_dropped": 0, "rejected": {"cooldown": 114, "none": 205}, "segmenter": {"finals": 53, "noise_adaptations": 0, "overflow_attempts": 0, "prefixes": 329, "runaway_resets": 52, "too_short_dropped": 11}, "vetoed": 0}`
- **Dataset formats (original files):** negative 16k mono: 41, positive 16k mono: 22

| Condition | Positives (Det/Tot) | Det % | Neg Seconds | Neg clips triggered | FA clips/hour | Raw triggers |
|---|---:|---:|---:|---:|---:|---:|
| `Headset` | 10/10 | 100.0% | 0.0s | 0/0 | - | 0 |
| `Negative` | 0/0 | - | 18.0s | 11/11 | 2202.45 | 11 |
| `Normal` | 12/12 | 100.0% | 0.0s | 0/0 | - | 0 |
| `negative_samples` | 0/0 | - | 91.7s | 18/30 | 707.00 | 26 |
