"""On-device wake word engine (openWakeWord via ONNX runtime + deterministic FakeWakeEngine)."""
from __future__ import annotations

from abc import ABC, abstractmethod
import base64
from collections import deque
import logging
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from assistant.voice.wake_gate import Candidate, SegmenterConfig, UtteranceSegmenter, evaluate_gate, segment_features
from assistant.voice.wake_tuning import WakeTuning

log = logging.getLogger("assistant.voice.wake")
DEFAULT_WAKE_PHRASE = "hey onyx"


class WakeModelUnavailableError(RuntimeError):
    """Raised when the configured wake word phrase/engine has no valid model (never falls back silently)."""


class WakeEngine(ABC):
    """On-device wake-word detector abstraction (never sends audio over network)."""

    @abstractmethod
    def start(self, on_wake: Callable[[float], None]) -> None:
        """Starts local wake detection callback."""

    @abstractmethod
    def stop(self) -> None:
        """Stops local wake detection."""

    def process_chunk(self, pcm16: bytes) -> float | None:
        """Evaluates one PCM16 16 kHz mono frame; returns confidence if triggered else None."""
        return None


class OpenWakeWordEngine(WakeEngine):
    """Local openWakeWord detector using ONNX Runtime (`inference_framework='onnx'`)."""

    def __init__(
        self,
        *,
        wake_phrase: str = DEFAULT_WAKE_PHRASE,
        model_paths: list[str] | None = None,
        sensitivity: float = 0.6,
        cooldown_s: float = 2.0,
        consecutive_frames: int = 3,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.wake_phrase = wake_phrase or DEFAULT_WAKE_PHRASE
        self.model_paths = list(model_paths or [])
        self.sensitivity = max(0.05, min(0.99, float(sensitivity)))  # score threshold
        self.threshold = self.sensitivity
        self.consecutive_frames = max(1, int(consecutive_frames))
        self.cooldown_s = max(0.2, float(cooldown_s))
        self._consec = 0
        self._pending = bytearray()
        self._clock = clock or time.monotonic
        self._last_trigger_ts: float = -1e9
        self._on_wake: Callable[[float], None] | None = None
        self._model = None
        self._started = False

    @staticmethod
    def _ensure_lean_openwakeword_imports() -> None:
        """Prevents openwakeword/__init__.py from pulling unused scipy/sklearn in lean frozen builds."""
        import importlib.util
        import types

        def _has_mod(name: str) -> bool:
            try:
                return importlib.util.find_spec(name) is not None
            except Exception:
                return False

        if _has_mod("scipy") and _has_mod("sklearn"):
            return
        if "openwakeword.custom_verifier_model" not in sys.modules:
            stub = types.ModuleType("openwakeword.custom_verifier_model")
            stub.train_custom_verifier = lambda *a, **k: (_ for _ in ()).throw(
                RuntimeError("train_custom_verifier requires scipy and scikit-learn")
            )
            sys.modules["openwakeword.custom_verifier_model"] = stub

    def _resolve_wakeword_models(self) -> list[str]:
        from pathlib import Path
        self._ensure_lean_openwakeword_imports()
        import openwakeword  # type: ignore

        if self.model_paths:
            return list(self.model_paths)

        slug = self.wake_phrase.strip().lower().replace(" ", "_")
        # Bundled custom model (hey_onyx v3) ships with the app.
        from pathlib import Path as _P
        for _base in (_P(__file__).resolve().parent, _P(getattr(sys, "_MEIPASS", "")) / "assistant" / "voice"):
            bundled = _base / "models" / f"{slug}.onnx"
            if bundled.exists():
                return [str(bundled)]
        # Custom .onnx override placed by user (e.g. ~/.remote_pc_wake_models/hey_onyx.onnx)
        custom_dir = Path.home() / ".remote_pc_wake_models"
        for cand in (custom_dir / f"{slug}.onnx", custom_dir / f"{self.wake_phrase.strip()}.onnx"):
            if cand.exists():
                return [str(cand)]

        if Path(self.wake_phrase).exists():
            return [self.wake_phrase]

        available = getattr(openwakeword, "MODELS", {}) or {}
        if slug in available:
            target = slug
        else:
            raise WakeModelUnavailableError(
                f"Wake word unavailable for {self.wake_phrase!r} (no openWakeWord model {slug!r}; silent fallback disabled) — using push-to-talk."
            )

        try:
            from openwakeword import utils as oww_utils  # type: ignore

            model_info = available.get(target, {})
            mpath = Path(str(model_info.get("model_path", "")))
            if not mpath.exists():
                oww_utils.download_models([target])
        except Exception as exc:
            log.debug("openWakeWord model pre-check/download skipped (%s)", exc)
        return [target]

    def start(self, on_wake: Callable[[float], None]) -> None:
        self._on_wake = on_wake
        try:
            self._ensure_lean_openwakeword_imports()
            from openwakeword.model import Model  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "On-device wake detection requires `openwakeword` + `onnxruntime`. "
                "Install optional extras via `pip install -r requirements-assistant.txt`."
            ) from exc

        models = self._resolve_wakeword_models()
        try:
            self._model = Model(wakeword_models=models, inference_framework="onnx")
        except TypeError:
            self._model = Model(wakeword_model_paths=models)
        log.info(
            "OpenWakeWordEngine started: models=%s threshold=%.2f consecutive=%d cooldown=%.1fs",
            models,
            self.threshold,
            self.consecutive_frames,
            self.cooldown_s,
        )
        self._started = True

    def stop(self) -> None:
        self._started = False
        self._on_wake = None
        self._model = None
        self._consec = 0
        self._pending = bytearray()

    def process_chunk(self, pcm16: bytes) -> float | None:
        """Feed 16 kHz mono PCM16; scores in exact 1280-sample (80 ms) frames.

        Trigger requires `consecutive_frames` frames >= threshold (v3: th0.6 k3),
        then a 2 s refractory. TV/Insta speech gives isolated high frames; the
        real phrase sustains, which is what makes k>1 effective.
        """
        if not self._started or self._model is None or not pcm16:
            return None
        self._pending.extend(pcm16[: (len(pcm16) // 2) * 2])
        frame_bytes = 1280 * 2
        result = None
        while len(self._pending) >= frame_bytes:
            frame = bytes(self._pending[:frame_bytes]); del self._pending[:frame_bytes]
            samples = np.frombuffer(frame, dtype=np.int16)
            preds = self._model.predict(samples)
            if not isinstance(preds, dict) or not preds:
                self._consec = 0; continue
            top = max(float(v) for v in preds.values())
            self._consec = self._consec + 1 if top >= self.threshold else 0
            if self._consec >= self.consecutive_frames:
                now = float(self._clock())
                if (now - self._last_trigger_ts) >= self.cooldown_s:
                    self._last_trigger_ts = now
                    if self._on_wake is not None:
                        self._on_wake(top)
                    result = top
                self._consec = 0
        return result


class FakeWakeEngine(WakeEngine):
    """Offline testable WakeEngine that scores scripted frames or explicit wake markers without network."""

    def __init__(
        self,
        *,
        sensitivity: float = 0.5,
        cooldown_s: float = 2.0,
        wake_magic: bytes = b"__WAKE__",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.sensitivity = max(0.05, min(0.99, float(sensitivity)))
        self.cooldown_s = max(0.0, float(cooldown_s))
        self.wake_magic = wake_magic
        self._clock = clock or time.monotonic
        self._last_trigger_ts: float = -1e9
        self._on_wake: Callable[[float], None] | None = None
        self._scores: deque[float] = deque()
        self.started = False
        self.chunks_seen = 0

    def queue_score(self, score: float) -> None:
        self._scores.append(float(score))

    def start(self, on_wake: Callable[[float], None]) -> None:
        self._on_wake = on_wake
        self.started = True

    def stop(self) -> None:
        self.started = False
        self._on_wake = None

    def process_chunk(self, pcm16: bytes) -> float | None:
        if not self.started or not pcm16:
            return None
        self.chunks_seen += 1
        score = 0.0
        if self._scores:
            score = self._scores.popleft()
        elif self.wake_magic and self.wake_magic in pcm16:
            score = max(0.9, self.sensitivity)
        if score >= self.sensitivity:
            now = float(self._clock())
            if (now - self._last_trigger_ts) >= self.cooldown_s:
                self._last_trigger_ts = now
                if self._on_wake is not None:
                    self._on_wake(score)
                return score
        return None


def expand_wake_phrases(wake_phrase: str) -> list[str]:
    """Builds exact phrase variants (e.g. 'hey onyx' -> ['hey onyx', 'onyx'])."""
    raw = str(wake_phrase or DEFAULT_WAKE_PHRASE).strip()
    parts = [re.sub(r"\s+", " ", p.strip()) for p in re.split(r"[,|;]+", raw) if p.strip()]
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        low = p.lower()
        if low not in seen:
            seen.add(low)
            out.append(low)
        if low.startswith("hey ") and len(low) > 4:
            bare = low[4:].strip()
            if bare and bare not in seen:
                seen.add(bare)
                out.append(bare)
    return out or [DEFAULT_WAKE_PHRASE, "onyx"]


_SAPI_WAKE_PS_TEMPLATE = r"""
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
Add-Type -ReferencedAssemblies "System.Speech" -Language CSharp @"
using System;
using System.Globalization;
using System.IO;
using System.Speech.AudioFormat;
using System.Speech.Recognition;
using System.Text;
using System.Threading;

public static class WakeRunner {
    private static string Norm(string s) {
        if (string.IsNullOrEmpty(s)) return "";
        StringBuilder sb = new StringBuilder();
        bool lastSpace = true;
        foreach (char ch in s.ToLowerInvariant()) {
            if (char.IsLetterOrDigit(ch)) { sb.Append(ch); lastSpace = false; }
            else if (!lastSpace) { sb.Append(' '); lastSpace = true; }
        }
        return sb.ToString().Trim();
    }

    private static bool MatchesPhrase(string text, string[] phrases) {
        string t = Norm(text);
        if (t.Length == 0) return false;
        foreach (string p in phrases) {
            string q = Norm(p);
            if (q.Length == 0) continue;
            if (t == q || t.StartsWith(q + " ")) return true;
        }
        return false;
    }

    private static string Clean(string s) {
        if (s == null) return "-";
        string c = s.Replace("\r", " ").Replace("\n", " ").Trim();
        return c.Length == 0 ? "-" : c;
    }

    private static int ReadExact(Stream s, byte[] buf, int count) {
        int total = 0;
        while (total < count) {
            int n = s.Read(buf, total, count - total);
            if (n <= 0) return total;
            total += n;
        }
        return total;
    }

    private static string Decide(RecognitionResult r, string[] phrases, double minConf, double dictMinConf) {
        string gram = (r.Grammar != null && r.Grammar.Name != null && r.Grammar.Name.Length > 0) ? r.Grammar.Name : "-";
        string text = Clean(r.Text);
        double conf = r.Confidence;
        bool phrase = MatchesPhrase(r.Text, phrases);
        bool ok = false;
        string reason = "ok";
        if (gram == "dict") {
            // The dictation grammar won: ordinary speech. Accept only if it literally heard the phrase.
            if (!phrase) { reason = "dictation_won"; }
            else if (conf < dictMinConf) { reason = "dict_below_conf"; }
            else { ok = true; }
        } else {
            if (!phrase) { reason = "not_phrase"; }
            else if (conf < minConf) { reason = "below_conf"; }
            else { ok = true; }
        }
        if (ok) {
            return string.Format(CultureInfo.InvariantCulture, "WAKE {0:F3} {1} {2}", conf, gram, text);
        }
        return string.Format(CultureInfo.InvariantCulture, "MISS {0} {1:F3} {2} {3}", reason, conf, gram, text);
    }

    public static void Run(string[] phrases, double minConf, double dictMinConf, int rejThreshold, bool compete, bool wildcard) {
        SpeechRecognitionEngine rec = null;
        foreach (string loc in new[] { "en-US", "en-GB", "en-IN" }) {
            try { rec = new SpeechRecognitionEngine(new CultureInfo(loc)); break; } catch { rec = null; }
        }
        if (rec == null) {
            var all = SpeechRecognitionEngine.InstalledRecognizers();
            if (all.Count == 0) throw new InvalidOperationException("No Windows Speech Recognizer installed.");
            rec = new SpeechRecognitionEngine(all[0]);
        }

        // Exact wake grammar. With compete=true a dictation grammar is loaded beside it so that
        // ordinary speech is recognised as itself instead of being force-fitted onto the phrase.
        var choices = new Choices(phrases);
        var g1 = new Grammar(new GrammarBuilder(choices)) { Name = "wake" };
        rec.LoadGrammar(g1);
        if (wildcard) {
            var gb2 = new GrammarBuilder(choices);
            gb2.AppendWildcard();
            var g2 = new Grammar(gb2) { Name = "wake_cmd" };
            rec.LoadGrammar(g2);
        }
        if (compete) {
            var dg = new DictationGrammar();
            dg.Name = "dict";
            rec.LoadGrammar(dg);
        }
        try { rec.UpdateRecognizerSetting("CFGConfidenceRejectionThreshold", rejThreshold); } catch { }
        rec.InitialSilenceTimeout = TimeSpan.Zero;
        rec.BabbleTimeout = TimeSpan.Zero;
        rec.EndSilenceTimeout = TimeSpan.FromMilliseconds(120);
        rec.EndSilenceTimeoutAmbiguous = TimeSpan.FromMilliseconds(160);

        var fmt = new SpeechAudioFormatInfo(16000, AudioBitsPerSample.Sixteen, AudioChannel.Mono);
        var stdin = Console.OpenStandardInput();
        byte[] hdr = new byte[4];
        byte[] tailPad = new byte[9600]; // 300ms silence tail so SAPI finalizes cleanly

        Console.Out.WriteLine("READY");
        Console.Out.Flush();

        while (true) {
            int hn = ReadExact(stdin, hdr, 4);
            if (hn < 4) break;
            int len = BitConverter.ToInt32(hdr, 0);
            if (len <= 0 || len > 512000) {
                if (len < 0) break;
                Console.Out.WriteLine("MISS bad_length 0.000 - -");
                Console.Out.Flush();
                continue;
            }
            byte[] buf = new byte[len + tailPad.Length];
            int got = ReadExact(stdin, buf, len);
            if (got < len) break;

            string reply = "MISS none 0.000 - -";
            try {
                using (var ms = new MemoryStream(buf, 0, len + tailPad.Length, false)) {
                    rec.SetInputToAudioStream(ms, fmt);
                    RecognitionResult r = rec.Recognize();
                    if (r != null) {
                        reply = Decide(r, phrases, minConf, dictMinConf);
                    }
                }
            } catch (Exception ex) {
                reply = "MISS error 0.000 - " + Clean(ex.Message);
            }
            Console.Out.WriteLine(reply);
            Console.Out.Flush();
        }
        rec.Dispose();
    }
}
"@

[WakeRunner]::Run(@(__PHRASES__), __MIN_CONF__, __DICT_MIN_CONF__, __REJ__, __COMPETE__, __WILDCARD__)
"""


def build_sapi_script(phrases: list[str], tuning: WakeTuning, sensitivity: float) -> str:
    """Fills the PowerShell/C# worker template (pure function, unit-testable on any OS)."""
    ps_phrases = ", ".join('"' + p.replace('"', "") + '"' for p in phrases)
    return (
        _SAPI_WAKE_PS_TEMPLATE.replace("__PHRASES__", ps_phrases)
        .replace("__MIN_CONF__", f"{tuning.min_confidence(sensitivity):.2f}")
        .replace("__DICT_MIN_CONF__", f"{tuning.dictation_min_confidence:.2f}")
        .replace("__REJ__", str(int(tuning.reject_threshold)))
        .replace("__COMPETE__", "$true" if tuning.competing_grammar else "$false")
        .replace("__WILDCARD__", "$true" if tuning.wildcard_grammar else "$false")
    )


_LEGACY_LOOSE_ONYX_VARIANTS = ("hey onix", "onix", "hey onex", "onex", "oh nix", "on x", "hi onyx", "ok onyx", "a onyx")
_SPELLING_ONYX_VARIANTS = ("hey onix", "hey onex")  # same sound, different spelling only


def _phonetic_variants_for_sapi(phrases: list[str], tuning: WakeTuning | None = None) -> list[str]:
    """Phrase list handed to the recogniser.

    legacy: exact phrases + bare name + loose phonetic fragments ("on x", "a onyx", "oh nix", ...).
    strict: the full "hey <name>" phrase and pure spelling variants only; fragments such as "on x"
            or a bare "onyx" match everyday speech and are opt-in (`allow_bare_name`, `loose_variants`).
    """
    t = tuning or WakeTuning.legacy()
    base = list(phrases)
    out: list[str] = []
    for p in base:
        words = p.split()
        # A bare name is a one-word entry that is also the tail of a "hey <name>" entry.
        is_bare_of_hey = len(words) == 1 and any(q.startswith("hey ") and q[4:].strip() == p for q in base)
        if is_bare_of_hey and not t.allow_bare_name:
            continue
        if p not in out:
            out.append(p)
    joined = " ".join(base)
    if "onyx" in joined:
        extra = _LEGACY_LOOSE_ONYX_VARIANTS if t.loose_variants else _SPELLING_ONYX_VARIANTS
        for v in extra:
            if v not in out:
                out.append(v)
    return out


@dataclass
class RecognitionOutcome:
    accepted: bool
    confidence: float = 0.0
    grammar: str = ""
    text: str = ""
    reason: str = ""


def parse_recognizer_line(line: str) -> RecognitionOutcome:
    """Parses one reply line from the C# worker ("WAKE conf gram text" / "MISS reason conf gram text")."""
    line = (line or "").strip()
    if line.startswith("WAKE "):
        parts = line.split(" ", 3)
        try:
            conf = float(parts[1])
        except Exception:
            conf = 0.75
        gram = parts[2] if len(parts) > 2 else ""
        text = parts[3] if len(parts) > 3 else ""
        return RecognitionOutcome(True, conf, gram, text, "ok")
    if line.startswith("MISS"):
        parts = line.split(" ", 4)
        reason = parts[1] if len(parts) > 1 else "miss"
        try:
            conf = float(parts[2]) if len(parts) > 2 else 0.0
        except Exception:
            conf = 0.0
        gram = parts[3] if len(parts) > 3 else ""
        text = parts[4] if len(parts) > 4 else ""
        return RecognitionOutcome(False, conf, gram, text, reason)
    return RecognitionOutcome(False, 0.0, "", line, "unparsed")


@dataclass
class _Job:
    pcm: bytes
    kind: str
    features: dict[str, float] = field(default_factory=dict)


class WindowsSpeechWakeEngine(WakeEngine):
    """Two-stage offline wake engine on Windows.

    Stage 1 (Python, `wake_gate`): adaptive noise-floor segmenter -> one candidate per complete
              utterance -> acoustic gate (duration / voicing / level).
    Stage 2: Windows System.Speech recognizer with an exact wake grammar plus (strict profile) a
              competing dictation grammar; optional personal-voiceprint *veto*.

    Behaviour is selected by a `WakeTuning` preset (`strict` by default, `legacy` = old behaviour).
    A `recognizer` callable can be injected (tests, offline evaluation) instead of the PowerShell worker.
    """

    def __init__(
        self,
        *,
        wake_phrase: str = "hey onyx",
        sensitivity: float = 0.5,
        cooldown_s: float | None = None,
        clock: Callable[[], float] | None = None,
        voiceprint_store: object | None = None,
        tuning: WakeTuning | None = None,
        recognizer: Callable[[bytes], RecognitionOutcome | None] | None = None,
        eval_mode: bool = False,
    ) -> None:
        self.tuning = tuning or WakeTuning.strict()
        self.wake_phrase = wake_phrase
        self.phrases = _phonetic_variants_for_sapi(expand_wake_phrases(wake_phrase), self.tuning)
        self.sensitivity = max(0.05, min(0.99, float(sensitivity)))
        self.cooldown_s = max(0.2, float(self.tuning.cooldown_s if cooldown_s is None else cooldown_s))
        self._clock = clock or time.monotonic
        self._last_trigger_ts: float = -1e9
        self._on_wake: Callable[[float], None] | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._recognizer = recognizer
        self._eval_mode = bool(eval_mode)
        self._cand_q: queue.Queue[_Job | None] = queue.Queue(maxsize=0 if self._eval_mode else 12)
        self._worker_t: threading.Thread | None = None
        self._ready_ev = threading.Event()
        self._lock = threading.Lock()
        self._pending_score: float | None = None
        self._started = False
        self._debug_sink: Callable[[dict[str, Any], bytes], None] | None = None
        self.last_info: dict[str, Any] = {}
        self._trigger_events: list[dict[str, Any]] = []

        self._seg = UtteranceSegmenter(self.tuning.segmenter_config())

        self._stats: dict[str, Any] = {
            "candidates_submitted": 0,
            "candidates_processed": 0,
            "queue_dropped": 0,
            "gated": {},
            "rejected": {},
            "vetoed": 0,
            "accepted": {},
        }

        mode = self.tuning.voiceprint_mode
        if voiceprint_store is not None:
            self._vp_store = voiceprint_store
        elif mode != "off":
            try:
                from assistant.voice.voiceprint import VoicePrintStore

                self._vp_store = VoicePrintStore(threshold=max(0.64, 0.80 - self.sensitivity * 0.14))
            except Exception:
                self._vp_store = None
        else:
            self._vp_store = None  # never load a hidden per-machine voiceprint unless asked to

    # ------------------------------------------------------------------ public helpers
    def set_debug_sink(self, sink: Callable[[dict[str, Any], bytes], None] | None) -> None:
        """Receives (info, candidate_pcm) for every accepted trigger (soak/diagnostics)."""
        self._debug_sink = sink

    def stats(self) -> dict[str, Any]:
        with self._lock:
            snap = {
                k: (dict(v) if isinstance(v, dict) else v) for k, v in self._stats.items()
            }
        snap["segmenter"] = self._seg.stats.as_dict()
        return snap

    def describe(self) -> dict[str, Any]:
        d = self.tuning.describe(self.sensitivity)
        d["phrases"] = list(self.phrases)
        d["voiceprint_enrolled"] = int(getattr(self._vp_store, "count", lambda: 0)()) if self._vp_store is not None else 0
        d["eval_mode"] = self._eval_mode
        return d

    @property
    def candidates_submitted(self) -> int:
        return int(self._stats["candidates_submitted"])

    @property
    def candidates_dropped(self) -> int:
        return int(self._stats["queue_dropped"])

    def config_summary(self) -> dict[str, Any]:
        """Step-0 measurement summary (compat API for test_phase3_wake_step0)."""
        return {
            "voiceprint_enabled": self._vp_store is not None,
            "eval_marks": [5, 9, 13, 17],
            "queue_maxsize": int(self._cand_q.maxsize),
            "eval_mode": self._eval_mode,
            "phrase_variants": list(self.phrases),
            "profile": self.tuning.name,
            "cooldown_s": self.cooldown_s,
        }

    def drain_trigger_events(self) -> list[dict[str, Any]]:
        """Returns and clears trigger events; also clears any pending score (no cross-clip leak)."""
        with self._lock:
            events, self._trigger_events = self._trigger_events, []
            self._pending_score = None
        return events

    def reload_voiceprint(self) -> int:
        if self._vp_store is not None and hasattr(self._vp_store, "load"):
            return int(self._vp_store.load())
        return 0

    def _bump(self, group: str, key: str) -> None:
        with self._lock:
            d = self._stats[group]
            d[key] = int(d.get(key, 0)) + 1

    # ------------------------------------------------------------------ lifecycle
    def start(self, on_wake: Callable[[float], None]) -> None:
        if self._recognizer is None and sys.platform != "win32":
            raise RuntimeError("WindowsSpeechWakeEngine requires Windows.")
        self._on_wake = on_wake
        self._ready_ev.clear()
        with self._lock:
            self._pending_score = None
        self._seg.reset()

        if self._recognizer is None:
            self._launch_sapi_process()
        else:
            self._ready_ev.set()
        self._started = True
        self._worker_t = threading.Thread(target=self._eval_loop, daemon=True, name="sapi-wake-eval")
        self._worker_t.start()
        if self._recognizer is None:
            self._ready_ev.wait(timeout=10.0)
            if self._proc is not None and self._proc.poll() is not None:
                err = b""
                try:
                    if self._proc.stderr is not None:
                        err = self._proc.stderr.read()
                except Exception:
                    pass
                self.stop()
                raise RuntimeError(f"Windows Speech wake engine exited early: {err.decode('utf-8', errors='replace').strip()}")

    def _launch_sapi_process(self) -> None:
        script = build_sapi_script(self.phrases, self.tuning, self.sensitivity)
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=flags,
        )

    def _recognize(self, pcm: bytes) -> RecognitionOutcome | None:
        """One recognition round-trip; returns None when the recogniser is gone."""
        if self._recognizer is not None:
            return self._recognizer(pcm)
        import struct

        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            return None
        try:
            proc.stdin.write(struct.pack("<I", len(pcm)) + pcm)
            proc.stdin.flush()
            raw = proc.stdout.readline()
        except Exception:
            return None
        if not raw:
            return None
        return parse_recognizer_line(raw.decode("utf-8", errors="replace"))

    # ------------------------------------------------------------------ worker
    def _eval_loop(self) -> None:
        if self._recognizer is None:
            proc = self._proc
            if proc is None or proc.stdout is None or proc.stdin is None:
                return
            try:
                ready_line = proc.stdout.readline().decode("utf-8", errors="replace").strip()
                if ready_line == "READY":
                    self._ready_ev.set()
            except Exception:
                return

        mode = self.tuning.voiceprint_mode
        while self._started and (self._recognizer is not None or (self._proc is not None and self._proc.poll() is None)):
            try:
                job = self._cand_q.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                if job is None:
                    break
                self._process_job(job, mode)
            finally:
                with self._lock:
                    self._stats["candidates_processed"] += 1
                try:
                    self._cand_q.task_done()
                except ValueError:
                    pass

    def _voiceprint_ready(self) -> bool:
        st = self._vp_store
        if st is None:
            return False
        try:
            return int(st.count()) >= max(1, int(self.tuning.voiceprint_min_samples))
        except Exception:
            return False

    def _process_job(self, job: _Job, mode: str) -> None:
        # Legacy fast path: a personal voiceprint match wakes immediately, SAPI is never consulted.
        if mode == "bypass" and self._vp_store is not None and getattr(self._vp_store, "count", lambda: 0)() > 0:
            try:
                sim = float(self._vp_store.match(job.pcm))
                thresh = float(getattr(self._vp_store, "threshold", 0.72))
                if sim >= thresh:
                    self._emit_wake(
                        min(0.99, sim + 0.08),
                        {"path": "voiceprint", "similarity": round(sim, 3), "kind": job.kind, "features": job.features},
                        job.pcm,
                    )
                    return
            except Exception:
                pass

        outcome = self._recognize(job.pcm)
        if outcome is None:
            self._bump("rejected", "recognizer_unavailable")
            return
        if not outcome.accepted:
            self._bump("rejected", outcome.reason or "miss")
            return

        info: dict[str, Any] = {
            "path": "sapi",
            "confidence": round(outcome.confidence, 3),
            "grammar": outcome.grammar,
            "text": outcome.text,
            "kind": job.kind,
            "features": job.features,
        }
        if mode == "veto" and self._voiceprint_ready():
            try:
                sim = float(self._vp_store.match(job.pcm))  # type: ignore[union-attr]
                thr = max(0.45, float(getattr(self._vp_store, "threshold", 0.72)) - float(self.tuning.voiceprint_veto_margin))
                info["voiceprint_similarity"] = round(sim, 3)
                if sim < thr:
                    with self._lock:
                        self._stats["vetoed"] += 1
                    return
            except Exception:
                pass
        self._emit_wake(max(outcome.confidence, 0.70), info, job.pcm)

    def _emit_wake(self, score: float, info: dict[str, Any] | None = None, pcm: bytes = b"", **kw: Any) -> None:
        if info is None:
            info = {"path": kw.get("path", "sapi"), "text": kw.get("text", ""), "grammar": kw.get("grammar", ""), "mark": kw.get("mark", "final")}
        info = {**info, **{k: v for k, v in kw.items() if k not in info}}
        now = float(self._clock())
        with self._lock:
            if (now - self._last_trigger_ts) < self.cooldown_s:
                self._stats["rejected"]["cooldown"] = int(self._stats["rejected"].get("cooldown", 0)) + 1
                return
            self._last_trigger_ts = now
            self._pending_score = score
            path = str(info.get("path", "?"))
            self._stats["accepted"][path] = int(self._stats["accepted"].get(path, 0)) + 1
            self.last_info = dict(info)
            self._trigger_events.append({"score": score, **dict(info)})
        self._seg.request_reset()  # applied by the audio thread on its next chunk
        sink = self._debug_sink
        if sink is not None:
            try:
                sink(dict(info), pcm)
            except Exception:
                pass
        if self._on_wake is not None:
            try:
                self._on_wake(score)
            except Exception:
                pass

    # ------------------------------------------------------------------ audio thread
    def pending(self) -> int:
        """Candidates submitted but not yet fully processed."""
        return int(getattr(self._cand_q, "unfinished_tasks", 0))

    def drain(self, timeout_s: float = 5.0, raise_on_timeout: bool = True) -> bool:
        """Waits until every submitted candidate has been processed. Returns True when drained."""
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        while self.pending() > 0 and time.monotonic() < deadline:
            if self._recognizer is None and (self._proc is None or self._proc.poll() is not None):
                break
            time.sleep(0.005)
        ok = self.pending() == 0
        if not ok and raise_on_timeout:
            raise TimeoutError(f"wake engine did not drain within {timeout_s}s ({self.pending()} candidates pending)")
        return ok

    def _submit(self, job: _Job) -> None:
        if len(job.pcm) < 4800 and not self._eval_mode:
            return
        with self._lock:
            self._stats["candidates_submitted"] += 1
        try:
            if self._cand_q.full():
                try:
                    self._cand_q.get_nowait()
                    try:
                        self._cand_q.task_done()
                    except ValueError:
                        pass
                    with self._lock:
                        self._stats["queue_dropped"] += 1
                except queue.Empty:
                    pass
            self._cand_q.put_nowait(job)
        except Exception:
            pass

    # Backwards-compatible name used by older tests/tools.
    def _submit_candidate(self, cand: bytes, mark: str = "final") -> None:
        self._submit(_Job(pcm=cand, kind=str(mark)))

    def _handle_candidate(self, c: Candidate) -> None:
        feats: dict[str, float] = {}
        if c.kind != "prefix" and self.tuning.gate.enabled:
            ft = segment_features(c.pcm)
            feats = ft.as_dict()
            ok, reason = evaluate_gate(ft, self.tuning.gate, c.kind)
            if not ok:
                self._bump("gated", reason)
                return
        self._submit(_Job(pcm=c.pcm, kind=c.kind, features=feats))

    def process_chunk(self, pcm16: bytes) -> float | None:
        if not self._started or not pcm16:
            return None
        for c in self._seg.feed(pcm16):
            self._handle_candidate(c)
        with self._lock:
            sc = self._pending_score
            self._pending_score = None
            return sc

    def stop(self) -> None:
        self._started = False
        try:
            self._cand_q.put_nowait(None)
        except Exception:
            pass
        proc = self._proc
        self._proc = None
        if proc is not None:
            for strm in (proc.stdin, proc.stdout, proc.stderr):
                if strm is not None:
                    try:
                        strm.close()
                    except Exception:
                        pass
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._on_wake = None
        with self._lock:
            self._pending_score = None


def recognize_clip_sapi(pcm16: bytes) -> str:
    """Offline Windows System.Speech dictation fallback when cloud Gemini STT is unreachable."""
    if sys.platform != "win32" or len(pcm16) < 4800:
        return ""
    ps = r"""
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
$b64 = [Console]::In.ReadToEnd().Trim()
if (-not $b64) { exit 0 }
$raw = [Convert]::FromBase64String($b64)
$pad = New-Object byte[] ($raw.Length + 12800)
[Array]::Copy($raw, 0, $pad, 0, $raw.Length)
$rec = $null
foreach ($loc in @("en-US", "en-GB", "en-IN")) {
    try { $rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine([System.Globalization.CultureInfo]::new($loc)); break } catch { $rec = $null }
}
if ($rec -eq $null) {
    $all = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()
    if ($all.Count -eq 0) { exit 0 }
    $rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine($all[0])
}
$rec.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
$rec.InitialSilenceTimeout = [TimeSpan]::Zero
$rec.EndSilenceTimeout = [TimeSpan]::FromMilliseconds(250)
$ms = New-Object System.IO.MemoryStream(,$pad)
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$rec.SetInputToAudioStream($ms, $fmt)
$r = $rec.Recognize()
if ($r -ne $null -and $r.Text) { Write-Output $r.Text }
$rec.Dispose()
"""
    try:
        enc_ps = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
        b64_in = base64.b64encode(pcm16).decode("ascii")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc_ps],
            input=b64_in,
            capture_output=True,
            text=True,
            timeout=6.0,
            creationflags=flags,
        )
        return (res.stdout or "").strip() if res.returncode == 0 else ""
    except Exception:
        return ""


def _build_chime_wav(freq_hz: float = 880.0, ms: int = 95, sr: int = 16000) -> bytes:
    import io
    import math
    import struct
    import wave

    n = int(sr * ms / 1000)
    pcm = bytearray(n * 2)
    for i in range(n):
        env = math.sin(math.pi * i / max(1, n - 1))
        val = int(7500 * env * (0.7 * math.sin(2 * math.pi * freq_hz * i / sr) + 0.3 * math.sin(2 * math.pi * (freq_hz * 1.5) * i / sr)))
        struct.pack_into("<h", pcm, i * 2, val)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


_CHIME_WAV_CACHE: bytes | None = None


def play_wake_chime(wake_phrase: str = "") -> None:
    """Plays a soft two-tone Siri-style chime through real speakers/headphones on Windows."""
    if sys.platform != "win32":
        return
    # Slight pitch offset if a custom phrase was configured; stays deterministic
    _ = wake_phrase

    def _beep() -> None:
        global _CHIME_WAV_CACHE
        try:
            import winsound

            if _CHIME_WAV_CACHE is None:
                _CHIME_WAV_CACHE = _build_chime_wav()
            winsound.PlaySound(_CHIME_WAV_CACHE, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        except Exception:
            try:
                import winsound

                winsound.Beep(880, 65)
            except Exception:
                pass

    threading.Thread(target=_beep, daemon=True, name="wake-chime").start()
