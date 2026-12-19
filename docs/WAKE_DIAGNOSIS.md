# Wake Word False-Accept & Detection Diagnosis (`Step 1`)

**Dataset & Environment (Normalized, Step 0):**
- Split evaluated: **`dev` only (`146` clips: `50` positives [`27 Normal`, `23 Headset`], `96` negatives [`26 Negative` = `43.9s`, `70 negative_samples` = `213.1s`, total `257.05s`])**, `split_seed=20261219`. Held-out `test` split (`63` clips) untouched.
- Engine under test: `WindowsSpeechWakeEngine` (`sapi`, `sensitivity=0.50`, `sapi_min_conf=0.44`, `cooldown=1.0s` in eval / `2.0s` in soak, `_eval_marks=[5, 9, 13, 17]`, `eval_mode=True`).
- On-disk profile `~/.remote_pc_wake_print.json`: `6` enrolled templates (`threshold=0.73`).

---

## 1. Baseline Eval & 10-Minute Real-Mic Soak (`voiceprint=none` vs `profile`)

### 1.1 Normalized `dev` Split Eval
| Mode | Positives (Det/Tot) | Normal | Headset | Utterance FA | Raw Trig | Clips w/ FA | Utt FA/hour | Trigger Path Breakdown |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `--voiceprint none` | `50/50` (`100.0%`) | `27/27` | `23/23` | `62` | `62` | `62/96` | `868.32/h` | `sapi`: `62` (`50` pos, `62` neg) |
| `--voiceprint profile` | `50/50` (`100.0%`) | `27/27` | `23/23` | `62` | `62` | `62/96` | `868.32/h` | `sapi`: `48` pos / `61` neg; `voiceprint`: `4` pos / `1` neg |

- **Observation on why owner's earlier `Headset` detection was `87.9%` vs `100.0%` here:** Before Step 0, `109` clips were `48 kHz stereo` vs `100` clips `16 kHz mono`, `drain()` did not raise on timeout, and `_cand_q(maxsize=12)` could drop candidates. Once normalized to `16 kHz mono` via `resample_poly` with `eval_mode=True` (`0` dropped candidates), `Headset` baseline recall is `23/23` (`100.0%`).

### 1.2 Live 10-Minute Microphone Soaks (Same Ambient Room, No Wake Phrase Spoken)
| Mode | Duration | Chunks | Raw Triggers | Raw/hour | Utterance FA (2s) | Utt FA/hour | Path Attribution | Mark Breakdown |
|---|---:|---:|---:|---:|---:|---:|---|---|
| `--voiceprint none` | `600.1s` | `7484` | `222` | `1331.83/h` | `220` | `1319.83/h` | `sapi`: `222` | `prefix:9`: 126, `prefix:5`: 49, `prefix:13`: 32, `final`: 13, `prefix:17`: 2 |
| `--voiceprint profile` | `600.1s` | `7485` | `214` | `1283.79/h` | `211` | `1265.80/h` | `sapi`: `213`, `voiceprint`: `1` | `prefix:9`: 116, `prefix:5`: 52, `prefix:13`: 22, `final`: 21, `prefix:17`: 3 |

Top recognised texts in the 10-min `voiceprint=none` soak (`triggers=222`):
`hi onyx` (75), `onyx` (74), `a onyx` (46), `onix` (10), `ok onyx` (9), `hey onyx` (7), `oh nix` (1).

---

## 2. Primary Root Cause Confirmed: No Competing Grammar in SAPI

Even after stripping **all** variants except exact `"hey onyx"` (`only_hey_onyx`: `phrases = ["hey onyx"]`), `dev` split false accepts dropped only from **`62` (`868.32/h`) to `60` (`840.31/h`)**:
- `only_hey_onyx`: Positives `50/50 (100.0%)`, Negatives `60/96` -> **`840.31/h`**, every single negative mapped to `'hey onyx'` (`60/60`)!
- **Why:** `WakeRunner` loads only `wake` (`Choices(phrases)`) and `wake_cmd` (`Choices(phrases) + Wildcard`) with `CFGConfidenceRejectionThreshold=35` and **no competing dictation/garbage grammar**. SAPI is forced to decode every spoken syllable or noise transient as one of the wake phrases, reporting nominal confidences of `0.70–0.99`.

---

## 3. Leave-One-Out Variant Analysis (`dev` split, `--voiceprint none`)

| Configuration | Positives (Det/Tot) | Det % | Utterance FA | Utt FA/hour | Delta FA vs Baseline | Top Negative Matches |
|---|---:|---:|---:|---:|---:|---|
| Baseline (all 11 variants) | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` (51), `onyx` (4), `hey onix` (2), `oh nix` (2), `hey onyx` (2), `hi onyx` (1) |
| `drop_onix` | `50/50` | `100.0%` | `51` | `714.27/h` | **`-11` (`-17.7%`)** | Shifts mostly to `hey onix` / `onyx` |
| `drop_hey onyx` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` (50), `hey onix` (5), `onyx` (4) |
| `drop_onyx` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` |
| `drop_hey onix` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` |
| `drop_hey onex` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` (48), `onyx` (4), `hey onix` (4) |
| `drop_onex` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` |
| `drop_oh nix` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` |
| `drop_on x` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` |
| `drop_hi onyx` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` |
| `drop_ok onyx` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` |
| `drop_a onyx` | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `onix` |
| `only_hey_variants` (`hey onyx/onix/onex`) | `50/50` | `100.0%` | `62` | `868.32/h` | `0` | `hey onix` (50), `hey onyx` (12) |
| **`only_hey_onyx`** | `50/50` | `100.0%` | `60` | `840.31/h` | `-2` | `hey onyx` (60) |

**Interpretation:** Under the closed-set wake grammar, removing individual variants (except bare `onix`) leaves FAs nearly unchanged (`62 -> 60`) because SAPI immediately redirects non-wake audio to whatever remaining variant matches closest. Variant pruning must be paired with a competing grammar (`Step 2c` + `Step 2d`).

---

## 4. Candidate Multiplicity Analysis (`_eval_marks=(5,9,13,17)` vs `final` only)

| Setup | Total Candidates (`146` clips) | Candidates/Clip | Positives (Det/Tot) | Utterance FA | Utt FA/hour | Trigger Mark Split (Pos / Neg) |
|---|---:|---:|---:|---:|---:|---|
| Baseline `_eval_marks=(5,9,13,17)` | `932` | `6.38` | `50/50` (`100.0%`) | `62` | `868.32/h` | Pos: `prefix:5` 42, `prefix:9` 5, `prefix:13` 2, `final` 1; Neg: `prefix:5` 50, `prefix:9` 8, `prefix:13` 4 |
| `final_only_no_prefixes` (`eval_marks=()`) | `127` | `0.87` | `42/50` (`84.0%`) | `38` | `532.20/h` | Pos: `final` 42 (`8` missed!); Neg: `final` 38 |

- Disabling prefix marks slashes candidate volume by **7.3× (`932 -> 127`)** and cuts FAs by **`38.7%` (`62 -> 38`)** immediately, AND reduces soak spam (`94.1%` of soak triggers came from `prefix:*`).
- However, `final_only_no_prefixes` drops positive recall to `84.0%` (`8` misses) when the segmenter still chops/resets segments at `_quiet_chunks >= 2` or `len > 56000` (`1.75s`) or misses quiet onsets — showing why `Step 2b`, `Step 2c`, `Step 2e`, `Step 2f`, and `Step 2h` all need systematic one-at-a-time measurement on `dev`.
