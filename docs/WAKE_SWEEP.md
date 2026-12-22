### Sensitivity sweep

| Sensitivity | Detection | Worst-condition detection | Neg clips triggered | FA clips/hour | Raw triggers | Meets targets |
|---:|---:|---:|---:|---:|---:|:--:|
| 0.30 | 86.0% | 81.5% | 16/96 | 225.33 | 16 | FAIL |
| 0.40 | 86.0% | 81.5% | 16/96 | 225.33 | 16 | FAIL |
| 0.50 | 86.0% | 81.5% | 16/96 | 225.33 | 16 | FAIL |
| 0.60 | 86.0% | 81.5% | 16/96 | 225.33 | 16 | FAIL |
| 0.70 | 86.0% | 81.5% | 16/96 | 225.33 | 16 | FAIL |

### Wake Eval — `sapi` (phrase: `hey onyx`, sensitivity=0.30, split=`dev`)
- **Evidence classification:** REAL RECORDINGS
- **Positives:** `43/50` detected (`7` missed, **86.0%**, target ≥ 90.0% overall AND in each condition)
- **Negatives (utterance level):** `16/96` negative clips triggered -> **225.33 FA/hour of negative audio** (target < 1.0/h)
- **Negatives (raw triggers):** `16` triggers across `255.6s` (`0.0710h`) -> 225.33/hour
- **NOTE:** negative audio here is dense speech; FA/hour is *per hour of that audio*, not per hour of ordinary use. Use `wake_soak.py` (real time, nobody saying the phrase) for the headline number.
- **Overall targets met:** `FAIL` (conditions below detection target: Normal)
- **Unattributed triggers (arrived outside any clip):** `0`
- **Engine config:** `{"adapt_noise_on_runaway": true, "allow_bare_name": false, "competing_grammar": true, "cooldown_s": 2.0, "end_quiet_chunks": 2, "eval_mode": true, "gate_duration_s": [0.2, 1.55], "gate_enabled": true, "loose_variants": false, "min_confidence": 0.63, "overflow_attempt": false, "phrases": ["hey onyx", "hey onix", "hey onex"], "prefix_marks": [], "profile": "strict", "reject_threshold": 50, "sensitivity": 0.3, "voiceprint_enrolled": 0, "voiceprint_mode": "off", "wildcard_grammar": false}`
- **Engine stats:** `{"accepted": {"sapi": 59}, "candidates_processed": 115, "candidates_submitted": 115, "gated": {"sparse": 5, "too_short": 3}, "queue_dropped": 0, "rejected": {"cooldown": 6, "dictation_won": 23, "none": 27}, "segmenter": {"finals": 123, "noise_adaptations": 109, "overflow_attempts": 0, "prefixes": 0, "runaway_resets": 146, "too_short_dropped": 51}, "vetoed": 0}`
- **Dataset formats (original files):** negative 16k mono: 96, positive 16k mono: 50

| Condition | Positives (Det/Tot) | Det % | Neg Seconds | Neg clips triggered | FA clips/hour | Raw triggers |
|---|---:|---:|---:|---:|---:|---:|
| `Headset` | 21/23 | 91.3% | 0.0s | 0/0 | - | 0 |
| `Negative` | 0/0 | - | 42.6s | 14/26 | 1183.10 | 14 |
| `Normal` | 22/27 | 81.5% | 0.0s | 0/0 | - | 0 |
| `negative_samples` | 0/0 | - | 213.0s | 2/70 | 33.80 | 2 |

### Wake Eval — `sapi` (phrase: `hey onyx`, sensitivity=0.40, split=`dev`)
- **Evidence classification:** REAL RECORDINGS
- **Positives:** `43/50` detected (`7` missed, **86.0%**, target ≥ 90.0% overall AND in each condition)
- **Negatives (utterance level):** `16/96` negative clips triggered -> **225.33 FA/hour of negative audio** (target < 1.0/h)
- **Negatives (raw triggers):** `16` triggers across `255.6s` (`0.0710h`) -> 225.33/hour
- **NOTE:** negative audio here is dense speech; FA/hour is *per hour of that audio*, not per hour of ordinary use. Use `wake_soak.py` (real time, nobody saying the phrase) for the headline number.
- **Overall targets met:** `FAIL` (conditions below detection target: Normal)
- **Unattributed triggers (arrived outside any clip):** `0`
- **Engine config:** `{"adapt_noise_on_runaway": true, "allow_bare_name": false, "competing_grammar": true, "cooldown_s": 2.0, "end_quiet_chunks": 2, "eval_mode": true, "gate_duration_s": [0.2, 1.55], "gate_enabled": true, "loose_variants": false, "min_confidence": 0.6, "overflow_attempt": false, "phrases": ["hey onyx", "hey onix", "hey onex"], "prefix_marks": [], "profile": "strict", "reject_threshold": 50, "sensitivity": 0.4, "voiceprint_enrolled": 0, "voiceprint_mode": "off", "wildcard_grammar": false}`
- **Engine stats:** `{"accepted": {"sapi": 59}, "candidates_processed": 115, "candidates_submitted": 115, "gated": {"sparse": 5, "too_short": 3}, "queue_dropped": 0, "rejected": {"cooldown": 6, "dictation_won": 23, "none": 27}, "segmenter": {"finals": 123, "noise_adaptations": 109, "overflow_attempts": 0, "prefixes": 0, "runaway_resets": 146, "too_short_dropped": 51}, "vetoed": 0}`
- **Dataset formats (original files):** negative 16k mono: 96, positive 16k mono: 50

| Condition | Positives (Det/Tot) | Det % | Neg Seconds | Neg clips triggered | FA clips/hour | Raw triggers |
|---|---:|---:|---:|---:|---:|---:|
| `Headset` | 21/23 | 91.3% | 0.0s | 0/0 | - | 0 |
| `Negative` | 0/0 | - | 42.6s | 14/26 | 1183.10 | 14 |
| `Normal` | 22/27 | 81.5% | 0.0s | 0/0 | - | 0 |
| `negative_samples` | 0/0 | - | 213.0s | 2/70 | 33.80 | 2 |

### Wake Eval — `sapi` (phrase: `hey onyx`, sensitivity=0.50, split=`dev`)
- **Evidence classification:** REAL RECORDINGS
- **Positives:** `43/50` detected (`7` missed, **86.0%**, target ≥ 90.0% overall AND in each condition)
- **Negatives (utterance level):** `16/96` negative clips triggered -> **225.33 FA/hour of negative audio** (target < 1.0/h)
- **Negatives (raw triggers):** `16` triggers across `255.6s` (`0.0710h`) -> 225.33/hour
- **NOTE:** negative audio here is dense speech; FA/hour is *per hour of that audio*, not per hour of ordinary use. Use `wake_soak.py` (real time, nobody saying the phrase) for the headline number.
- **Overall targets met:** `FAIL` (conditions below detection target: Normal)
- **Unattributed triggers (arrived outside any clip):** `0`
- **Engine config:** `{"adapt_noise_on_runaway": true, "allow_bare_name": false, "competing_grammar": true, "cooldown_s": 2.0, "end_quiet_chunks": 2, "eval_mode": true, "gate_duration_s": [0.2, 1.55], "gate_enabled": true, "loose_variants": false, "min_confidence": 0.57, "overflow_attempt": false, "phrases": ["hey onyx", "hey onix", "hey onex"], "prefix_marks": [], "profile": "strict", "reject_threshold": 50, "sensitivity": 0.5, "voiceprint_enrolled": 0, "voiceprint_mode": "off", "wildcard_grammar": false}`
- **Engine stats:** `{"accepted": {"sapi": 59}, "candidates_processed": 115, "candidates_submitted": 115, "gated": {"sparse": 5, "too_short": 3}, "queue_dropped": 0, "rejected": {"cooldown": 6, "dictation_won": 23, "none": 27}, "segmenter": {"finals": 123, "noise_adaptations": 109, "overflow_attempts": 0, "prefixes": 0, "runaway_resets": 146, "too_short_dropped": 51}, "vetoed": 0}`
- **Dataset formats (original files):** negative 16k mono: 96, positive 16k mono: 50

| Condition | Positives (Det/Tot) | Det % | Neg Seconds | Neg clips triggered | FA clips/hour | Raw triggers |
|---|---:|---:|---:|---:|---:|---:|
| `Headset` | 21/23 | 91.3% | 0.0s | 0/0 | - | 0 |
| `Negative` | 0/0 | - | 42.6s | 14/26 | 1183.10 | 14 |
| `Normal` | 22/27 | 81.5% | 0.0s | 0/0 | - | 0 |
| `negative_samples` | 0/0 | - | 213.0s | 2/70 | 33.80 | 2 |

### Wake Eval — `sapi` (phrase: `hey onyx`, sensitivity=0.60, split=`dev`)
- **Evidence classification:** REAL RECORDINGS
- **Positives:** `43/50` detected (`7` missed, **86.0%**, target ≥ 90.0% overall AND in each condition)
- **Negatives (utterance level):** `16/96` negative clips triggered -> **225.33 FA/hour of negative audio** (target < 1.0/h)
- **Negatives (raw triggers):** `16` triggers across `255.6s` (`0.0710h`) -> 225.33/hour
- **NOTE:** negative audio here is dense speech; FA/hour is *per hour of that audio*, not per hour of ordinary use. Use `wake_soak.py` (real time, nobody saying the phrase) for the headline number.
- **Overall targets met:** `FAIL` (conditions below detection target: Normal)
- **Unattributed triggers (arrived outside any clip):** `0`
- **Engine config:** `{"adapt_noise_on_runaway": true, "allow_bare_name": false, "competing_grammar": true, "cooldown_s": 2.0, "end_quiet_chunks": 2, "eval_mode": true, "gate_duration_s": [0.2, 1.55], "gate_enabled": true, "loose_variants": false, "min_confidence": 0.54, "overflow_attempt": false, "phrases": ["hey onyx", "hey onix", "hey onex"], "prefix_marks": [], "profile": "strict", "reject_threshold": 50, "sensitivity": 0.6, "voiceprint_enrolled": 0, "voiceprint_mode": "off", "wildcard_grammar": false}`
- **Engine stats:** `{"accepted": {"sapi": 59}, "candidates_processed": 115, "candidates_submitted": 115, "gated": {"sparse": 5, "too_short": 3}, "queue_dropped": 0, "rejected": {"cooldown": 6, "dictation_won": 23, "none": 27}, "segmenter": {"finals": 123, "noise_adaptations": 109, "overflow_attempts": 0, "prefixes": 0, "runaway_resets": 146, "too_short_dropped": 51}, "vetoed": 0}`
- **Dataset formats (original files):** negative 16k mono: 96, positive 16k mono: 50

| Condition | Positives (Det/Tot) | Det % | Neg Seconds | Neg clips triggered | FA clips/hour | Raw triggers |
|---|---:|---:|---:|---:|---:|---:|
| `Headset` | 21/23 | 91.3% | 0.0s | 0/0 | - | 0 |
| `Negative` | 0/0 | - | 42.6s | 14/26 | 1183.10 | 14 |
| `Normal` | 22/27 | 81.5% | 0.0s | 0/0 | - | 0 |
| `negative_samples` | 0/0 | - | 213.0s | 2/70 | 33.80 | 2 |

### Wake Eval — `sapi` (phrase: `hey onyx`, sensitivity=0.70, split=`dev`)
- **Evidence classification:** REAL RECORDINGS
- **Positives:** `43/50` detected (`7` missed, **86.0%**, target ≥ 90.0% overall AND in each condition)
- **Negatives (utterance level):** `16/96` negative clips triggered -> **225.33 FA/hour of negative audio** (target < 1.0/h)
- **Negatives (raw triggers):** `16` triggers across `255.6s` (`0.0710h`) -> 225.33/hour
- **NOTE:** negative audio here is dense speech; FA/hour is *per hour of that audio*, not per hour of ordinary use. Use `wake_soak.py` (real time, nobody saying the phrase) for the headline number.
- **Overall targets met:** `FAIL` (conditions below detection target: Normal)
- **Unattributed triggers (arrived outside any clip):** `0`
- **Engine config:** `{"adapt_noise_on_runaway": true, "allow_bare_name": false, "competing_grammar": true, "cooldown_s": 2.0, "end_quiet_chunks": 2, "eval_mode": true, "gate_duration_s": [0.2, 1.55], "gate_enabled": true, "loose_variants": false, "min_confidence": 0.51, "overflow_attempt": false, "phrases": ["hey onyx", "hey onix", "hey onex"], "prefix_marks": [], "profile": "strict", "reject_threshold": 50, "sensitivity": 0.7, "voiceprint_enrolled": 0, "voiceprint_mode": "off", "wildcard_grammar": false}`
- **Engine stats:** `{"accepted": {"sapi": 59}, "candidates_processed": 115, "candidates_submitted": 115, "gated": {"sparse": 5, "too_short": 3}, "queue_dropped": 0, "rejected": {"cooldown": 6, "dictation_won": 23, "none": 27}, "segmenter": {"finals": 123, "noise_adaptations": 109, "overflow_attempts": 0, "prefixes": 0, "runaway_resets": 146, "too_short_dropped": 51}, "vetoed": 0}`
- **Dataset formats (original files):** negative 16k mono: 96, positive 16k mono: 50

| Condition | Positives (Det/Tot) | Det % | Neg Seconds | Neg clips triggered | FA clips/hour | Raw triggers |
|---|---:|---:|---:|---:|---:|---:|
| `Headset` | 21/23 | 91.3% | 0.0s | 0/0 | - | 0 |
| `Negative` | 0/0 | - | 42.6s | 14/26 | 1183.10 | 14 |
| `Normal` | 22/27 | 81.5% | 0.0s | 0/0 | - | 0 |
| `negative_samples` | 0/0 | - | 213.0s | 2/70 | 33.80 | 2 |
