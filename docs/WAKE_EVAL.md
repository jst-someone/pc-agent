# Wake evaluation — hey onyx

## v3 openWakeWord model (shipped PC engine, 2026-12-20)
Custom model trained with synthetic Piper positives + ACAV100M generic negatives
(100k sampled rows, 20k hardest + 10k random) + owner real clips (held-out split).
File: `assistant/voice/models/hey_onyx.onnx`. Operating point: **threshold 0.6,
k=3 consecutive 1280-sample frames, 2 s refractory**.

Held-out real clips (never trained on): Headset 10/10, Normal 11/12,
Negative speech 0/11, negative_samples 0/30 (th 0.5–0.7, k=2–3).
Live soak on owner PC (TV + Instagram + normal talking, nobody said phrase):
**0 triggers / 10 min** at th0.6 k3. Detection test: **5/5**, scores 0.816–0.999.
Note: 10 clean minutes does not prove <1 FA/hour; a ≥3 h soak is still needed
for that claim. Wake remains opt-in, master switch OFF by default.

## Previous engines (for the record)
- SAPI strict grammar: 86.4% detection, 230 FA/h dense speech, live soak
  336 FA/h. Not viable; kept only as legacy `wake_engine="sapi"`.
- sherpa-onnx KWS: 15.3% detection, 0 FA. Not viable.
- openWakeWord v1: 100% detection, 37/37 real negatives triggered. Rejected.
- openWakeWord v2: held-out 100% @0.9, TV soak 324 FA/h. Rejected.
- Android cadence heuristic: not word recognition; cadence-only acceptance
  disabled by default. Android wake = enrolled voiceprint or push-to-talk
  until ONNX/TFLite model is integrated and tested on a real device.
