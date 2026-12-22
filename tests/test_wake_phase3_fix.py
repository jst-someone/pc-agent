"""Phase 3 wake-word fix tests (run on any OS: the Windows recogniser is replaced by an injected fake).

Covers: segmenter behaviour/equivalence, steady-noise adaptation, acoustic gate, tuning presets and
phrase lists, recogniser line parsing, the engine with an async fake recogniser (drain, no-drop eval mode,
voiceprint veto/bypass, no hidden voiceprint, cooldown), harness validity (order invariance, attribution,
split, anti-aliased resampling, format warning), soak trigger capture and dataset normalisation.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import random
import sys
import tempfile
import time
import unittest
from unittest import mock
import wave

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from assistant.config import AssistantConfig, config_from_dict, load_config, save_config
from assistant.voice.audio import CHUNK_BYTES, FakeAudioSource, make_pcm16_silence, make_pcm16_speech_like
from assistant.voice.wake import (
    RecognitionOutcome,
    WakeEngine,
    WindowsSpeechWakeEngine,
    _phonetic_variants_for_sapi,
    build_sapi_script,
    expand_wake_phrases,
    parse_recognizer_line,
)
from assistant.voice.wake_gate import (
    GateConfig,
    SegmenterConfig,
    UtteranceSegmenter,
    evaluate_gate,
    iter_chunks,
    segment_features,
)
from assistant.voice.wake_tuning import WakeTuning
from tools import normalize_wake_eval, wake_eval, wake_soak


def _noise(rms: float, n_chunks: int, seed: int = 1) -> bytes:
    rng = np.random.default_rng(seed)
    x = rng.normal(0.0, rms, n_chunks * CHUNK_BYTES // 2)
    return np.clip(np.round(x), -32768, 32767).astype(np.int16).tobytes()


def _speech(ms: int = 700, amp: int = 3000) -> bytes:
    return make_pcm16_speech_like(ms, amplitude=amp)


def _write_wav(path: Path, pcm: bytes, rate: int = 16000, channels: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)


def _feed_engine(eng: WindowsSpeechWakeEngine, pcm: bytes, tail_chunks: int = 8) -> None:
    for chunk in iter_chunks(pcm):
        eng.process_chunk(chunk)
        if eng.pending():
            eng.drain(5.0, raise_on_timeout=True)
    for _ in range(tail_chunks):
        eng.process_chunk(make_pcm16_silence(80))
        if eng.pending():
            eng.drain(5.0, raise_on_timeout=True)
    eng.drain(5.0, raise_on_timeout=True)


class SegmenterAndGateTests(unittest.TestCase):
    def test_final_only_strict_vs_legacy_prefix_candidates(self) -> None:
        pcm = _speech(1400) + make_pcm16_silence(400)
        legacy = UtteranceSegmenter(WakeTuning.legacy().segmenter_config())
        strict = UtteranceSegmenter(WakeTuning.strict().segmenter_config())
        leg, st = [], []
        for ch in iter_chunks(pcm):
            leg += legacy.feed(ch)
            st += strict.feed(ch)
        self.assertGreaterEqual(len([c for c in leg if c.kind == "prefix"]), 3)
        self.assertEqual([c.kind for c in st], ["final"])  # exactly one attempt per utterance

    def test_runaway_long_speech_never_produces_a_final(self) -> None:
        seg = UtteranceSegmenter(SegmenterConfig(prefix_marks=()))
        out = []
        for ch in iter_chunks(_speech(4000)):
            out += seg.feed(ch)
        self.assertEqual(out, [])
        self.assertGreaterEqual(seg.stats.runaway_resets, 1)

    def test_overflow_attempt_emits_single_candidate_only_when_enabled(self) -> None:
        cfg = WakeTuning.commands().segmenter_config()
        seg = UtteranceSegmenter(cfg)
        out = []
        for ch in iter_chunks(_speech(2400)):
            out += seg.feed(ch)
        self.assertEqual([c.kind for c in out], ["overflow"])

    def test_steady_noise_raises_floor_instead_of_looping(self) -> None:
        noise = _noise(450.0, 100)
        no_adapt = UtteranceSegmenter(SegmenterConfig(prefix_marks=(), adapt_noise_on_runaway=False))
        adapt = UtteranceSegmenter(SegmenterConfig(prefix_marks=(), adapt_noise_on_runaway=True))
        for ch in iter_chunks(noise):
            no_adapt.feed(ch)
            adapt.feed(ch)
        self.assertGreaterEqual(no_adapt.stats.runaway_resets, 3)  # endless loop without adaptation
        self.assertLessEqual(adapt.stats.runaway_resets, 2)
        self.assertGreater(adapt.noise_floor, 250.0)
        # ...and real speech on top of that noise is still detected afterwards
        out = []
        for ch in iter_chunks(_speech(700, amp=9000) + make_pcm16_silence(400)):
            out += adapt.feed(ch)
        self.assertTrue(any(c.kind == "final" for c in out))

    def test_ordinary_long_speech_does_not_desensitise_the_floor(self) -> None:
        seg = UtteranceSegmenter(SegmenterConfig(prefix_marks=(), adapt_noise_on_runaway=True))
        # speech-like level variation (loud/quiet alternation) is NOT steady noise
        pcm = b"".join(_speech(160, 3000) + _speech(160, 400) for _ in range(12))
        for ch in iter_chunks(pcm):
            seg.feed(ch)
        self.assertEqual(seg.stats.noise_adaptations, 0)

    def test_gate_rules(self) -> None:
        g = WakeTuning.strict().gate
        ok, why = evaluate_gate(segment_features(_speech(700)), g)
        self.assertTrue(ok, why)
        self.assertEqual(evaluate_gate(segment_features(_speech(100) + make_pcm16_silence(400)), g)[1], "too_short")
        self.assertEqual(evaluate_gate(segment_features(_speech(1900)), g)[1], "too_long")
        self.assertEqual(evaluate_gate(segment_features(_speech(700, amp=120)), g)[1], "too_quiet")
        self.assertTrue(evaluate_gate(segment_features(_speech(100)), GateConfig.disabled())[0])
        # overflow candidates skip the max-duration rule
        self.assertTrue(evaluate_gate(segment_features(_speech(1900)), g, "overflow")[0])


class TuningAndPhraseTests(unittest.TestCase):
    def test_phrase_lists(self) -> None:
        base = expand_wake_phrases("hey onyx")
        self.assertEqual(
            _phonetic_variants_for_sapi(base, WakeTuning.legacy()),
            ["hey onyx", "onyx", "hey onix", "onix", "hey onex", "onex", "oh nix", "on x", "hi onyx", "ok onyx", "a onyx"],
        )
        self.assertEqual(_phonetic_variants_for_sapi(base, WakeTuning.strict()), ["hey onyx", "hey onix", "hey onex"])
        self.assertIn("onyx", _phonetic_variants_for_sapi(base, WakeTuning.strict().with_overrides(allow_bare_name=True)))
        self.assertEqual(_phonetic_variants_for_sapi(expand_wake_phrases("hey nova"), WakeTuning.strict()), ["hey nova"])
        self.assertEqual(_phonetic_variants_for_sapi(expand_wake_phrases("computer"), WakeTuning.strict()), ["computer"])

    def test_presets_and_settings(self) -> None:
        self.assertEqual(WakeTuning.by_name("legacy").voiceprint_mode, "bypass")
        self.assertEqual(WakeTuning.by_name("strict").voiceprint_mode, "off")
        self.assertEqual(WakeTuning.from_settings("strict", "veto").voiceprint_mode, "veto")
        self.assertEqual(WakeTuning.from_settings("bogus-not-used".replace("bogus-not-used", "strict"), "nonsense").voiceprint_mode, "off")
        with self.assertRaises(ValueError):
            WakeTuning.by_name("nope")
        self.assertAlmostEqual(WakeTuning.legacy().min_confidence(0.5), 0.44, places=2)  # same as the old formula
        self.assertGreater(WakeTuning.strict().min_confidence(0.5), WakeTuning.legacy().min_confidence(0.5))

    def test_sapi_script_is_complete_and_powershell_safe(self) -> None:
        strict = build_sapi_script(["hey onyx", "hey onix"], WakeTuning.strict(), 0.5)
        legacy = build_sapi_script(["hey onyx"], WakeTuning.legacy(), 0.5)
        for script in (strict, legacy):
            self.assertNotIn("__PHRASES__", script)
            self.assertNotRegex(script, r"__[A-Z_]+__")
            body = script.split("-Language CSharp @\"\n", 1)[1].split("\n\"@", 1)[0]
            self.assertNotIn("$", body)  # PowerShell expands $ inside a double-quoted here-string
            self.assertNotIn("`", body)
        self.assertTrue(strict.strip().endswith("0.57, 0.45, 50, $true, $false)"))
        self.assertTrue(legacy.strip().endswith("0.44, 0.00, 35, $false, $true)"))
        self.assertIn("DictationGrammar", strict)

    def test_parse_recognizer_lines(self) -> None:
        w = parse_recognizer_line("WAKE 0.812 wake hey onyx")
        self.assertTrue(w.accepted)
        self.assertAlmostEqual(w.confidence, 0.812)
        self.assertEqual((w.grammar, w.text), ("wake", "hey onyx"))
        m = parse_recognizer_line("MISS dictation_won 0.730 dict what time is it")
        self.assertFalse(m.accepted)
        self.assertEqual((m.reason, m.grammar, m.text), ("dictation_won", "dict", "what time is it"))
        self.assertFalse(parse_recognizer_line("garbage").accepted)
        self.assertFalse(parse_recognizer_line("").accepted)

    def test_config_round_trip_and_validation(self) -> None:
        cfg = AssistantConfig()
        self.assertEqual(cfg.assistant.wake_profile, "strict")
        self.assertEqual(cfg.assistant.wake_voiceprint_mode, "")
        cfg.assistant.wake_profile = "legacy"
        cfg.assistant.wake_voiceprint_mode = "veto"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "c.toml"
            save_config(cfg, p)
            back = load_config(p)
        self.assertEqual((back.assistant.wake_profile, back.assistant.wake_voiceprint_mode), ("legacy", "veto"))
        bad = config_from_dict({"assistant": {"wake_profile": "turbo", "wake_voiceprint_mode": "sometimes"}})
        self.assertEqual((bad.assistant.wake_profile, bad.assistant.wake_voiceprint_mode), ("strict", ""))


class _FakeStore:
    def __init__(self, count: int, sim: float, threshold: float = 0.72) -> None:
        self._count, self._sim, self.threshold = count, sim, threshold
        self.match_calls = 0

    def count(self) -> int:
        return self._count

    def match(self, _pcm: bytes) -> float:
        self.match_calls += 1
        return self._sim

    def load(self) -> int:
        return self._count


class EngineWithInjectedRecognizerTests(unittest.TestCase):
    def _engine(self, recognizer, *, tuning=None, store=None, eval_mode=True, clock=None) -> tuple[WindowsSpeechWakeEngine, list[float]]:
        hits: list[float] = []
        eng = WindowsSpeechWakeEngine(
            tuning=tuning or WakeTuning.strict(),
            recognizer=recognizer,
            voiceprint_store=store,
            eval_mode=eval_mode,
            clock=clock,
        )
        eng.start(hits.append)
        self.addCleanup(eng.stop)
        return eng, hits

    def test_accept_reject_and_stats(self) -> None:
        eng, hits = self._engine(lambda _p: RecognitionOutcome(True, 0.9, "wake", "hey onyx", "ok"))
        _feed_engine(eng, _speech(700))
        self.assertEqual(len(hits), 1)
        self.assertEqual(eng.stats()["accepted"], {"sapi": 1})
        self.assertEqual(eng.last_info["text"], "hey onyx")

        eng2, hits2 = self._engine(lambda _p: RecognitionOutcome(False, 0.8, "dict", "what time is it", "dictation_won"))
        _feed_engine(eng2, _speech(700))
        self.assertEqual(hits2, [])
        self.assertEqual(eng2.stats()["rejected"], {"dictation_won": 1})

    def test_gate_blocks_before_recognizer_is_called(self) -> None:
        calls: list[int] = []
        picky = WakeTuning.strict().with_overrides(gate=GateConfig(min_peak_rms=5000.0))
        eng, hits = self._engine(
            lambda p: calls.append(len(p)) or RecognitionOutcome(True, 0.9, "wake", "hey onyx", "ok"), tuning=picky
        )
        _feed_engine(eng, _speech(120, amp=9000))  # 0.12 s blip: dropped by the segmenter itself
        _feed_engine(eng, _speech(700, amp=3000))  # audible but below this gate's level floor: stopped by the gate
        self.assertEqual((hits, calls), ([], []))
        self.assertEqual(eng.stats()["gated"], {"too_quiet": 1})
        self.assertEqual(eng.stats()["segmenter"]["too_short_dropped"], 1)

    def test_drain_raises_when_recognizer_is_too_slow(self) -> None:
        eng, _ = self._engine(lambda _p: (time.sleep(0.6), RecognitionOutcome(False, 0, "", "", "x"))[1])
        for ch in iter_chunks(_speech(700) + make_pcm16_silence(400)):
            eng.process_chunk(ch)
        with self.assertRaises(TimeoutError):
            eng.drain(0.1, raise_on_timeout=True)
        self.assertTrue(eng.drain(5.0))

    def test_eval_mode_never_drops_but_runtime_mode_does_and_counts(self) -> None:
        def slow(_p: bytes) -> RecognitionOutcome:
            time.sleep(0.02)
            return RecognitionOutcome(False, 0, "", "", "no")

        from assistant.voice.wake import _Job

        for eval_mode, expect_drop in ((True, False), (False, True)):
            eng, _ = self._engine(slow, eval_mode=eval_mode)
            for _ in range(40):
                eng._submit(_Job(pcm=b"\x01\x00" * 4000, kind="final"))
            eng.drain(10.0)
            dropped = eng.stats()["queue_dropped"]
            self.assertEqual(dropped > 0, expect_drop, (eval_mode, dropped))

    def test_cooldown_blocks_second_trigger(self) -> None:
        t = [0.0]
        eng, hits = self._engine(lambda _p: RecognitionOutcome(True, 0.9, "wake", "hey onyx", "ok"), clock=lambda: t[0])
        _feed_engine(eng, _speech(700))
        t[0] += 0.5
        _feed_engine(eng, _speech(700))
        self.assertEqual(len(hits), 1)
        t[0] += 5.0
        _feed_engine(eng, _speech(700))
        self.assertEqual(len(hits), 2)

    def test_voiceprint_veto_requires_samples_and_rejects_dissimilar(self) -> None:
        accept = lambda _p: RecognitionOutcome(True, 0.9, "wake", "hey onyx", "ok")  # noqa: E731
        tun = WakeTuning.strict().with_overrides(voiceprint_mode="veto")
        store = _FakeStore(count=5, sim=0.20)
        eng, hits = self._engine(accept, tuning=tun, store=store)
        _feed_engine(eng, _speech(700))
        self.assertEqual(hits, [])
        self.assertEqual(eng.stats()["vetoed"], 1)

        store_ok = _FakeStore(count=5, sim=0.9)
        eng2, hits2 = self._engine(accept, tuning=tun, store=store_ok)
        _feed_engine(eng2, _speech(700))
        self.assertEqual(len(hits2), 1)

        too_few = _FakeStore(count=1, sim=0.0)  # veto only applies with >= 3 enrolled samples
        eng3, hits3 = self._engine(accept, tuning=tun, store=too_few)
        _feed_engine(eng3, _speech(700))
        self.assertEqual(len(hits3), 1)
        self.assertEqual(too_few.match_calls, 0)

    def test_legacy_bypass_wakes_without_asking_the_recognizer(self) -> None:
        called: list[int] = []
        store = _FakeStore(count=2, sim=0.95)
        eng, hits = self._engine(
            lambda p: called.append(1) or RecognitionOutcome(False, 0, "", "", "x"),
            tuning=WakeTuning.legacy(),
            store=store,
        )
        _feed_engine(eng, _speech(700))
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(called, [])
        self.assertEqual(eng.stats()["accepted"].get("voiceprint", 0), 1)

    def test_no_hidden_voiceprint_is_loaded_unless_requested(self) -> None:
        with mock.patch("assistant.voice.voiceprint.VoicePrintStore") as store_cls:
            WindowsSpeechWakeEngine(tuning=WakeTuning.strict(), recognizer=lambda _p: None)
            store_cls.assert_not_called()  # strict never loads the machine's profile implicitly
            WindowsSpeechWakeEngine(tuning=WakeTuning.strict().with_overrides(voiceprint_mode="veto"), recognizer=lambda _p: None)
            self.assertEqual(store_cls.call_count, 1)  # only when the mode needs it
            WindowsSpeechWakeEngine(tuning=WakeTuning.legacy(), recognizer=lambda _p: None)
            self.assertEqual(store_cls.call_count, 2)  # legacy (bypass) keeps the old behaviour

    def test_prefix_attempts_multiply_recognizer_calls_only_in_legacy(self) -> None:
        counts = {}
        for name in ("legacy", "strict"):
            n: list[int] = []
            tun = WakeTuning.by_name(name)
            store = _FakeStore(0, 0.0) if name == "legacy" else None
            eng, _ = self._engine(lambda p: n.append(1) or RecognitionOutcome(False, 0, "", "", "no"), tuning=tun, store=store)
            _feed_engine(eng, _speech(1500))
            counts[name] = len(n)
        self.assertGreaterEqual(counts["legacy"], 3)
        self.assertEqual(counts["strict"], 1)


class HarnessValidityTests(unittest.TestCase):
    def _dataset(self, root: Path) -> list[wake_eval.WakeEvalClip]:
        for i in range(6):
            _write_wav(root / "positives" / "quiet" / f"p{i}.wav", _speech(650 + 20 * i, amp=4000))
            _write_wav(root / "negatives" / "talk" / f"n{i}.wav", _speech(700 + 30 * i, amp=1500))
        _write_wav(root / "negatives" / "silence" / "z.wav", make_pcm16_silence(1500))
        return wake_eval.discover_wake_clips(root)

    @staticmethod
    def _recognizer(delay: float = 0.0):
        rng = random.Random(7)

        def rec(pcm: bytes) -> RecognitionOutcome:
            if delay:
                time.sleep(rng.random() * delay)
            peak = int(np.max(np.abs(np.frombuffer(pcm, dtype=np.int16))))
            if peak >= 2500:
                return RecognitionOutcome(True, 0.9, "wake", "hey onyx", "ok")
            return RecognitionOutcome(False, 0.5, "dict", "chat", "dictation_won")

        return rec

    def _factory(self, delay: float):
        rec = self._recognizer(delay)
        return lambda clk: WindowsSpeechWakeEngine(
            tuning=WakeTuning.strict(), recognizer=rec, eval_mode=True, clock=clk
        )

    def test_results_do_not_depend_on_clip_order_or_recognizer_latency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clips = self._dataset(Path(tmp))
            runs = {}
            for name, order, delay in (("fwd", clips, 0.0), ("rev", list(reversed(clips)), 0.0), ("slow", clips, 0.03)):
                rep = wake_eval.evaluate_wake_clips(order, self._factory(delay), engine_name="fake-sapi")
                runs[name] = {r.clip.path.name: r.triggers for r in rep.clip_results}
                self.assertEqual(rep.unattributed_triggers, 0)
                self.assertEqual(rep.positives_detected, rep.positives_total)
                self.assertEqual(rep.false_accept_clips, 0)
                self.assertEqual(rep.engine_stats["queue_dropped"], 0)
            self.assertEqual(runs["fwd"], runs["rev"])
            self.assertEqual(runs["fwd"], runs["slow"])
            self.assertEqual(runs["fwd"]["z.wav"], 0)  # digital silence never triggers

    def test_false_accepts_are_counted_per_clip_and_per_trigger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clips = self._dataset(Path(tmp))
            always = lambda _p: RecognitionOutcome(True, 0.9, "wake", "hey onyx", "ok")  # noqa: E731
            rep = wake_eval.evaluate_wake_clips(
                clips,
                lambda clk: WindowsSpeechWakeEngine(tuning=WakeTuning.strict(), recognizer=always, eval_mode=True, clock=clk),
                engine_name="accept-all",
            )
            self.assertEqual(rep.false_accept_clips, 6)  # six talking clips; the silence clip stays clean
            self.assertFalse(rep.meets_targets)

    def test_split_is_deterministic_stratified_and_disjoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clips = self._dataset(Path(tmp))
            d1, t1 = wake_eval.split_clips(clips, seed=5)
            d2, t2 = wake_eval.split_clips(clips, seed=5)
            self.assertEqual([c.path for c in d1], [c.path for c in d2])
            self.assertEqual([c.path for c in t1], [c.path for c in t2])
            self.assertFalse({c.path for c in d1} & {c.path for c in t1})
            self.assertEqual(len(d1) + len(t1), len(clips))
            for label in ("positive", "negative"):
                self.assertTrue(any(c.label == label for c in t1))
                self.assertTrue(any(c.label == label for c in d1))

    def test_resampling_removes_content_above_new_nyquist(self) -> None:
        sr = 48000
        t = np.arange(sr // 2) / sr
        tone = (10000 * np.sin(2 * np.pi * 12000 * t)).astype(np.int16)  # above 8 kHz: must not alias into the band
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "hi.wav"
            _write_wav(p, tone.tobytes(), rate=sr)
            pcm, dur = wake_eval.load_wav_pcm16_16k(p)
        out = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
        core = out[400:-400]
        self.assertAlmostEqual(dur, 0.5, places=2)
        self.assertLess(float(np.sqrt(np.mean(core**2))), 0.1 * float(np.sqrt(np.mean(tone.astype(np.float64) ** 2))))

    def test_mixed_formats_produce_a_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_wav(root / "positives" / "a" / "p.wav", np.zeros(48000, dtype=np.int16).tobytes(), rate=48000, channels=1)
            _write_wav(root / "negatives" / "b" / "n.wav", make_pcm16_silence(500))
            counts, warnings = wake_eval.dataset_format_summary(wake_eval.discover_wake_clips(root))
        self.assertEqual(len(counts), 2)
        self.assertTrue(any("Mixed recording formats" in w for w in warnings))

    def test_cli_gate_engine_sweep_and_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._dataset(root)
            out = root / "r.json"
            rc = wake_eval.main(["--dir", str(root), "--engine", "gate", "--profile", "strict", "--split", "test", "--out-json", str(out)])
            self.assertEqual(rc, 0)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["split"], "test")
            self.assertEqual(data["engine_config"]["profile"], "strict")
            self.assertEqual(data["engine_config"]["voiceprint_mode"], "off")
            rc = wake_eval.main(["--dir", str(root), "--engine", "gate", "--sweep", "0.3,0.7", "--out-json", str(out)])
            self.assertEqual(rc, 0)
            self.assertEqual(set(json.loads(out.read_text(encoding="utf-8"))), {"0.30", "0.70"})

    def test_normalize_dataset_writes_16k_mono_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            _write_wav(src / "positives" / "q" / "a.wav", np.tile(np.array([1000, -1000], dtype=np.int16), 24000).tobytes(), rate=48000, channels=2)
            _write_wav(src / "negatives" / "q" / "b.wav", _speech(500))
            manifest = normalize_wake_eval.normalize_dataset(src, dst)
            self.assertEqual(len(manifest["clips"]), 2)
            for item in manifest["clips"]:
                with wave.open(str(dst / item["path"]), "rb") as wf:
                    self.assertEqual((wf.getframerate(), wf.getnchannels(), wf.getsampwidth()), (16000, 1, 2))
            orig = {Path(i["path"]).name: i["original_format"] for i in manifest["clips"]}
            self.assertEqual(orig["a.wav"]["sample_rate"], 48000)
            self.assertEqual(orig["a.wav"]["channels"], 2)
            self.assertTrue((dst / "manifest.json").is_file())
            self.assertEqual(normalize_wake_eval.main(["--dir", str(src), "--out", str(src)]), 2)


class _TriggeringEngine(WakeEngine):
    """Fires one trigger (with debug info) on its 10th chunk."""

    def __init__(self) -> None:
        self.n = 0
        self.sink = None
        self.cb = None

    def start(self, on_wake) -> None:
        self.cb = on_wake

    def set_debug_sink(self, sink) -> None:
        self.sink = sink

    def process_chunk(self, pcm16: bytes):
        self.n += 1
        if self.n == 10 and self.cb is not None:
            if self.sink is not None:
                self.sink({"path": "sapi", "confidence": 0.8, "grammar": "wake", "text": "hey onyx", "kind": "final"}, pcm16)
            self.cb(0.8)
        return None

    def stop(self) -> None:
        self.cb = None


class SoakTriggerCaptureTests(unittest.TestCase):
    def _run(self, **kw):
        sim = [0.0]
        src = FakeAudioSource()

        def pump(audio_src, _clk, deadline):
            chunk = make_pcm16_silence(80)
            while sim[0] < deadline:
                audio_src.emit_chunk(chunk)
                sim[0] += 0.08

        return wake_soak.run_wake_soak(
            duration_s=20.0,
            audio_source=src,
            wake_engine=_TriggeringEngine(),
            engine_name="fake",
            clock=lambda: sim[0],
            pump_chunks=pump,
            **kw,
        )

    def test_default_saves_no_audio_and_logs_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stderr"):
            os.chdir(tmp)
            rep = self._run()
            self.assertEqual(rep.triggers, 1)
            self.assertEqual(rep.saved_audio, [])
            self.assertEqual(list(Path(tmp).glob("*.wav")), [])
            os.chdir(ROOT_DIR)  # leave tmp before cleanup: Windows cannot delete the cwd

    def test_opt_in_saves_local_debug_audio_log_and_purges_old_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stderr"):
            folder, log = Path(tmp) / "dbg", Path(tmp) / "t.jsonl"
            folder.mkdir()
            old = folder / "DEBUG_trigger_000_old.wav"
            _write_wav(old, make_pcm16_silence(100))
            past = time.time() - 9 * 86400
            os.utime(old, (past, past))
            keep = folder / "my_notes.wav"  # never touched: only DEBUG_trigger_* files are purged
            _write_wav(keep, make_pcm16_silence(100))
            os.utime(keep, (past, past))

            rep = self._run(save_triggers_dir=folder, triggers_log=log)
            self.assertEqual(rep.triggers, 1)
            self.assertEqual(len(rep.saved_audio), 1)
            self.assertTrue(rep.saved_audio[0].startswith("DEBUG_ONLY_trigger_"))
            with wave.open(str(folder / rep.saved_audio[0]), "rb") as wf:
                self.assertEqual((wf.getframerate(), wf.getnchannels()), (16000, 1))
                self.assertLessEqual(wf.getnframes() / 16000, 4.01)
            self.assertFalse(old.exists())
            self.assertTrue(keep.exists())
            line = json.loads(log.read_text(encoding="utf-8").strip())
            self.assertEqual((line["path"], line["text"]), ("sapi", "hey onyx"))
            self.assertIn("Debug audio", rep.format_markdown())
            self.assertIn("auto-deleted after 7 days", rep.format_markdown())


if __name__ == "__main__":
    unittest.main()
