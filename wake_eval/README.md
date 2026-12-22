# Wake Word Evaluation Dataset (`wake_eval/`) — [OWNER] Recording Protocol

> **Rule:** Synthetic audio may only be used for developer smoke testing of the harness (`tools/wake_eval.py` / `WakeEvalHarnessTest.kt`). **Final Stage A/B acceptance evidence requires real recordings captured by the owner.**

## Folder Structure
- `wake_eval/positives/<condition>/*.wav` — mono 16-bit PCM WAV clips (16 kHz preferred) containing the wake phrase.
- `wake_eval/negatives/<condition>/*.wav` — mono 16-bit PCM WAV clips with zero wake phrases (TV, radio, casual speech, fan/street noise, near-miss phrases).
- Optional `wake_eval/manifest.json`:
  ```json
  {
    "clips": [
      {
        "path": "positives/quiet_1m/clip_01.wav",
        "label": "positive",
        "condition": "quiet_1m",
        "mic": "laptop_builtin",
        "source": "real"
      }
    ]
  }
  ```

## Minimum Dataset Checklist (Stage A #3 & #4a)
- **Positives (≥ 30 clips):** across 2–3 distinct speakers/voices and distances `0.5m`, `1m`, `2m`, `3m`.
- **Negatives (≥ 60 clips):** TV/music/conversation, fan/street noise, and near-miss phrases (e.g. `"hey honey"`, `"hey Ronnie"`, `"play on it"`, `"onyx stone"`).
- **Test conditions (record results per condition in `docs/WAKE_EVAL.md`):**
  1. Quiet room (`0.5m`, `1m`, `2m`, `3m`)
  2. Background TV / music / speech
  3. Fan or street noise
  4. ≥ 3 microphones per platform:
     - PC: laptop built-in, USB/Bluetooth headset, one external mic
     - Phone: built-in mic, wired/Bluetooth headset
  5. Phone hardware states: screen OFF & locked; on battery vs charging; after several hours in Doze/battery-saver; another app using audio.

## Recording Clips (Guided Script or Manual WAVs)
Use the interactive recorder (`sounddevice`) to save 16 kHz mono WAVs and update `wake_eval/manifest.json` automatically:
- List microphones: `python tools/record_wake_eval.py --list-mics`
- Record positives (e.g. quiet 1 m, built-in mic):
  `python tools/record_wake_eval.py --label positive --condition quiet_1m --mic builtin --count 10 --seconds 2.2`
- Record negatives (e.g. TV/speech or near-misses):
  `python tools/record_wake_eval.py --label negative --condition tv_speech --mic builtin --count 20 --seconds 3.0`

## Running the Harness & 30-Minute Soak
- **PC Eval:** `python tools/wake_eval.py --engine sapi --dir wake_eval --out-md docs/WAKE_EVAL.md`
- **PC Soak (30 min):** `python tools/wake_soak.py --engine sapi --minutes 30` (or `--duration-s 1800`)
- **Android (JVM test):** `.\gradlew.bat testDebugUnitTest --tests "com.example.remotepc.assistant.WakeEvalHarnessTest"`

## Reproducible evaluation (Phase 3 fix)
- Use ONE capture format. `python tools/normalize_wake_eval.py --out wake_eval_16k` converts every clip to 16 kHz mono (anti-aliased) and records the original format; the harness warns if formats are mixed.
- Tune on `--split dev`, report on `--split test` (stratified, seeded). `--sweep 0.3,0.5,0.7` prints detection vs false accepts per sensitivity.
- No hidden voiceprint is used unless you pass `--voiceprint profile|enroll-dev`.
- `--engine gate` runs the real segmenter + gate with a recogniser that accepts everything: it works on any OS and shows what would reach the Windows recogniser.
- FA/hour here is per hour of *negative audio* (dense speech). The real-time `tools/wake_soak.py` (nobody saying the phrase) is the headline number.
- Add 1–2 hours of **ambient** negatives (typing, TV, music, normal conversation) under `wake_eval/negatives/ambient_*/` for a realistic false-accept rate, and at least one additional speaker for positives.
