# Wake-word diagnosis and fix (Phase 3, PC / SAPI engine)

Status: **code complete, Stage 1 verified offline on the owner's clips; the recogniser stage is NOT yet verified**
(it needs Windows + the System.Speech recogniser). Final acceptance is the Windows runs listed at the end.

## 1. Evidence that started this

| Run (owner, Windows, before the fix) | Result | Target |
|---|---|---|
| `wake_soak.py --engine sapi --minutes 30`, nobody said the phrase | **27 triggers = 54 false accepts/hour** | < 1/hour |
| `wake_eval.py --engine sapi` | detection 93.1% (Headset 87.9%), 171 raw triggers on 365 s of negatives | detection ≥ 90% in every condition, FA < 1/h |

The soak is real-time and nobody said "onyx", so all 27 triggers were false accepts. The eval numbers were not
trustworthy yet (see section 3).

## 2. Root causes found in the code

1. **The recogniser had nothing to reject with.** The SAPI grammar contained only the wake phrases and loose variants
   (comment: "no DictationGrammar"), so any short speech was force-fitted onto the nearest phrase; the only gate was a
   confidence floor of about 0.44.
2. **Loose phrase list.** Bare `onyx`, `on x`, `a onyx`, `oh nix`, `hi onyx`, `ok onyx`, `onix`, `onex` … match everyday speech.
3. **Several recognition attempts per utterance.** Sliding prefixes at 5/9/13/17 speech chunks plus the final segment:
   every long sentence was cut into up to 5 partial candidates and each was a fresh chance to false-accept. On the owner's
   negative clips the original segmenter sends ~1,240 candidates to the recogniser for 209 clips.
4. **Voiceprint used as a bypass, and loaded implicitly.** If a voiceprint file existed on the machine
   (`~/.remote_pc_wake_print.json`) a DTW similarity ≥ ~0.73 woke immediately and skipped SAPI; the harness and soak
   loaded it silently, so results depended on a hidden per-machine file.
5. **No diagnostics.** Triggers carried no path/score/text, so the 27 soak triggers could not be explained.
6. **Segmenter noise floor could get stuck.** Steady noise above RMS ~340 never raised the floor (it only adapts below
   that), so in a noisy room the engine could loop on "runaway" resets and effectively never listen.

## 3. Evaluation harness problems (fixed in `tools/wake_eval.py`)

* Clips were fed on a simulated clock far faster than real time; the cooldown and trigger attribution did not match the
  async recogniser. Now the engine is settled after every chunk that submitted work; a drain timeout raises.
* The engine silently dropped queued candidates (queue of 12). Evaluation mode never drops; drops are reported.
* Resampling used `np.interp` with **no anti-alias filter**; the 48 kHz stereo positives were aliased while the 16 kHz
  negatives were not. Now anti-aliased (`scipy.signal.resample_poly` or a windowed-sinc fallback).
* Positives (all 72) and 37 negatives are 48 kHz stereo, 100 negatives are 16 kHz mono: a capture-chain confound. The harness
  now warns, and `tools/normalize_wake_eval.py` converts a dataset to one format with a manifest.
* Padding between clips was digital silence, which collapses an adaptive noise floor to its minimum (no real microphone
  does that). Padding is now noise matched to each clip's own background.
* False accepts were counted per trigger; now also per negative clip (utterance level), with a seeded dev/test split,
  per-condition detection targets, a sensitivity sweep, engine-config header and engine statistics.
* The harness used cooldown 1.0 s; it now uses the production value (2.0 s).

## 4. What changed in the engine (`assistant/voice/`)

New presets in `wake_tuning.py` (`legacy` = old behaviour exactly, `strict` = new default, `commands` = strict + one attempt for
long utterances so "Hey Onyx open Chrome" in one breath can still wake). Select with `wake_profile` in the assistant config.

| Area | legacy | strict (default) |
|---|---|---|
| Candidates per utterance | up to 5 (prefix marks 5/9/13/17 + final) | **1 (final only)** |
| Acoustic gate (`wake_gate.py`) | none | duration 0.2–1.55 s, voicing ≥ 0.3, level floor, ≤ 5 bursts |
| Recogniser grammar | wake + wildcard grammar | wake grammar **+ competing DictationGrammar**; accepted only if the wake rule wins, or dictation literally heard the phrase |
| Phrases | hey onyx, onyx, onix, on x, a onyx, oh nix, hi onyx, ok onyx … | `hey onyx`, `hey onix`, `hey onex` |
| Min confidence at sensitivity 0.5 | 0.44 | 0.57 (starting point; tune with the sweep) |
| SAPI rejection threshold | 35 | 50 |
| Voiceprint | bypass (wakes without SAPI), loaded implicitly | **off**; optional AND-veto (needs ≥ 3 samples) via `wake_voiceprint_mode = "veto"` |
| Steady-noise handling | floor can get stuck | a runaway segment with steady level raises the floor |
| Trigger diagnostics | none | path, confidence, grammar, recognised text, gate features; counters for gated/rejected/vetoed/dropped |

Side effects to know about:
* Saying just **"Onyx"** (without "hey") no longer wakes in `strict`. Set `allow_bare_name` in a custom tuning to restore it.
* One-breath "Hey Onyx open Chrome" no longer wakes in `strict` (the engine only listens for a short, complete utterance); use the
  `commands` profile if you need that, and measure its false accepts.
* The **voiceprint enrolment** screen has no effect in `strict` unless `wake_voiceprint_mode = "veto"` is set.

## 5. Stage-1 numbers measured offline on the owner's 209 clips

Command: `python tools/wake_eval.py --engine gate --profile <legacy|strict> --split <all|dev|test>`.
`gate` = the real segmenter + gate with a recogniser that accepts everything it is given, so it shows **how much reaches the
recogniser** and the worst-case ceiling. It says nothing about what SAPI does with those candidates.

| Profile | Split | Positives with a complete candidate | Negative clips that reach the recogniser | Candidates sent to the recogniser |
|---|---|---|---|---|
| legacy | all | 72/72 (100%) | 134/137 (98%) | 1,239 |
| legacy | dev / test | 50/50 / 21/22 | 94/96 / 41/41 | 870 / 383 |
| strict | all | 69/72 (96%) | 86/137 (63%) | **175** (−86%) |
| strict | dev / test | 48/50 (96%) / 21/22 (95%) | 57/96 (59%) / 28/41 (68%) | 115 / 61 |

Reading it honestly:
* Final-only candidates are the big structural win (−86% attempts). The acoustic gate removes only a small extra share of
  negatives while keeping 96–100% of positives; most negative clips here are short complete utterances and are rejected only
  by the recogniser. The recogniser-side changes are therefore essential, and they are the part not yet measured.
* Gate thresholds were chosen on the dev split and checked on the held-out test split. A ZCR/crest gate was tried and
  rejected: its separation came from the 48 kHz-vs-16 kHz recording difference, not from the speech.
* The negatives are dense speech: "FA per hour" in the eval means per hour of that audio, not per hour of ordinary use.

## 6. What still must be run on Windows (not possible where this was written)

Run each from `pc-agent\` in PowerShell, in this order, and keep the output.

1. Reproduce the old behaviour (sanity check, should show high FA):  
   `python tools\wake_eval.py --engine sapi --profile legacy --split test --out-md docs\WAKE_EVAL_legacy.md`
2. New default on the held-out split, no voiceprint:  
   `python tools\wake_eval.py --engine sapi --profile strict --split test --out-md docs\WAKE_EVAL_strict.md`
3. Sensitivity sweep on dev, then pick the operating point:  
   `python tools\wake_eval.py --engine sapi --profile strict --split dev --sweep 0.3,0.4,0.5,0.6,0.7 --out-md docs\WAKE_SWEEP.md`
4. Voiceprint as veto (optional):  
   `python tools\wake_eval.py --engine sapi --profile strict --voiceprint enroll-dev --split test`
5. Normalised dataset (removes the 48k/16k confound): `python tools\normalize_wake_eval.py --out wake_eval_16k` then repeat 2 with `--dir wake_eval_16k`.
6. Real-time soak with **nobody saying the phrase** (TV/music on is fine), keeping the evidence of every trigger:  
   `python tools\wake_soak.py --engine sapi --profile strict --minutes 30 --triggers-log soak_triggers.jsonl --save-triggers wake_debug_audio`  
   `--save-triggers` is OFF unless you pass it; it saves the last 4 s before each trigger locally and deletes the files after 7 days.
7. Acceptance soak (no debug flags needed): ≥ 3 hours in total across rooms/times; 0 false accepts supports "< 1/hour", 1–2 does not.

### Decision rules
* If strict meets detection ≥ 90% in every condition and FA < 1/h on the test split **and** the 3-hour soak: keep `strict` as default.
* If detection drops too far: lower `confidence_base` (or raise sensitivity) using the sweep table; if the dictation grammar steals
  true wakes, set `competing_grammar=False` in a custom tuning and rely on the gate + higher confidence; re-measure.
* If no setting meets both targets: stop, keep wake opt-in/beta with push-to-talk as the default entry, and choose an open-source
  second-pass verifier (Phase 3 Stage B). Do not ship it as the default.
