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
from typing import Callable

import numpy as np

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
        sensitivity: float = 0.5,
        cooldown_s: float = 2.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.wake_phrase = wake_phrase or DEFAULT_WAKE_PHRASE
        self.model_paths = list(model_paths or [])
        self.sensitivity = max(0.05, min(0.99, float(sensitivity)))
        self.cooldown_s = max(0.2, float(cooldown_s))
        self._clock = clock or time.monotonic
        self._last_trigger_ts: float = -1e9
        self._on_wake: Callable[[float], None] | None = None
        self._model = None
        self._started = False

    def _resolve_wakeword_models(self) -> list[str]:
        from pathlib import Path
        import openwakeword  # type: ignore

        if self.model_paths:
            return list(self.model_paths)

        # Custom .onnx override placed by user takes priority (e.g. ~/.remote_pc_wake_models/hey_agent.onnx)
        slug = self.wake_phrase.strip().lower().replace(" ", "_")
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
            from openwakeword.model import Model  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "On-device wake detection requires `openwakeword` + `onnxruntime`. "
                "Install optional extras via `pip install -r requirements-assistant.txt`."
            ) from exc

        models = self._resolve_wakeword_models()
        self._model = Model(wakeword_models=models, inference_framework="onnx")
        self._started = True

    def stop(self) -> None:
        self._started = False
        self._on_wake = None
        self._model = None

    def process_chunk(self, pcm16: bytes) -> float | None:
        if not self._started or self._model is None or not pcm16:
            return None
        samples = np.frombuffer(pcm16[: (len(pcm16) // 2) * 2], dtype=np.int16)
        if samples.size == 0:
            return None
        preds = self._model.predict(samples)
        if not isinstance(preds, dict) or not preds:
            return None
        top_score = max(float(v) for v in preds.values())
        if top_score >= self.sensitivity:
            now = float(self._clock())
            if (now - self._last_trigger_ts) >= self.cooldown_s:
                self._last_trigger_ts = now
                if self._on_wake is not None:
                    self._on_wake(top_score)
                return top_score
        return None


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
using System.Threading;

public static class WakeRunner {
    private static bool MatchesPhrase(string text, string[] phrases) {
        if (string.IsNullOrWhiteSpace(text)) return false;
        string t = text.Trim().ToLowerInvariant();
        foreach (string p in phrases) {
            if (string.IsNullOrEmpty(p)) continue;
            if (t == p || t.StartsWith(p + " ") || t.StartsWith(p + ",") || t.Contains(" " + p)) {
                return true;
            }
        }
        return false;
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

    public static void Run(string[] phrases, double minConf) {
        SpeechRecognitionEngine rec = null;
        foreach (string loc in new[] { "en-US", "en-GB", "en-IN" }) {
            try { rec = new SpeechRecognitionEngine(new CultureInfo(loc)); break; } catch { rec = null; }
        }
        if (rec == null) {
            var all = SpeechRecognitionEngine.InstalledRecognizers();
            if (all.Count == 0) throw new InvalidOperationException("No Windows Speech Recognizer installed.");
            rec = new SpeechRecognitionEngine(all[0]);
        }

        // Focused wake + phonetic grammar ONLY (no DictationGrammar interfering with short words).
        var choices = new Choices(phrases);
        var g1 = new Grammar(new GrammarBuilder(choices)) { Name = "wake" };
        var gb2 = new GrammarBuilder(choices);
        gb2.AppendWildcard();
        var g2 = new Grammar(gb2) { Name = "wake_cmd" };
        rec.LoadGrammar(g1);
        rec.LoadGrammar(g2);
        try { rec.UpdateRecognizerSetting("CFGConfidenceRejectionThreshold", 35); } catch { }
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
                Console.Out.WriteLine("MISS");
                Console.Out.Flush();
                continue;
            }
            byte[] buf = new byte[len + tailPad.Length];
            int got = ReadExact(stdin, buf, len);
            if (got < len) break;

            string reply = "MISS";
            try {
                using (var ms = new MemoryStream(buf, 0, len + tailPad.Length, false)) {
                    rec.SetInputToAudioStream(ms, fmt);
                    var r = rec.Recognize();
                    if (r != null && r.Confidence >= minConf && MatchesPhrase(r.Text ?? "", phrases)) {
                        reply = string.Format(
                            CultureInfo.InvariantCulture,
                            "WAKE {0:F3} {1} {2}",
                            r.Confidence,
                            r.Grammar != null ? r.Grammar.Name : "wake",
                            r.Text ?? ""
                        );
                    }
                }
            } catch { }
            Console.Out.WriteLine(reply);
            Console.Out.Flush();
        }
        rec.Dispose();
    }
}
"@

[WakeRunner]::Run(@(__PHRASES__), __MIN_CONF__)
"""


def _phonetic_variants_for_sapi(phrases: list[str]) -> list[str]:
    out = list(phrases)
    joined = " ".join(phrases)
    if "onyx" in joined:
        for v in ("hey onix", "onix", "hey onex", "onex", "oh nix", "on x", "hi onyx", "ok onyx", "a onyx"):
            if v not in out:
                out.append(v)
    return out


class WindowsSpeechWakeEngine(WakeEngine):
    """iPhone-style two-pass offline wake engine on Windows:
    Stage 1: Local adaptive noise-floor VAD + rolling ring buffer (0 network, low CPU).
    Stage 2: User Log-Mel DTW VoicePrint (if trained) + fast phonetic SAPI recognizer.
    """

    def __init__(
        self,
        *,
        wake_phrase: str = "hey onyx",
        sensitivity: float = 0.5,
        cooldown_s: float = 2.0,
        clock: Callable[[], float] | None = None,
        voiceprint_store: object | None = None,
        eval_mode: bool = False,
        phrases_override: list[str] | None = None,
        eval_marks: tuple[int, ...] = (5, 9, 13, 17),
        on_trigger_detail: Callable[[dict], None] | None = None,
    ) -> None:
        self.wake_phrase = wake_phrase
        self.phrases = (
            [str(p) for p in phrases_override if str(p).strip()]
            if phrases_override is not None
            else _phonetic_variants_for_sapi(expand_wake_phrases(wake_phrase))
        )
        self.sensitivity = max(0.05, min(0.99, float(sensitivity)))
        self.cooldown_s = max(0.0, float(cooldown_s))
        self._clock = clock or time.monotonic
        self._last_trigger_ts: float = -1e9
        self._on_wake: Callable[[float], None] | None = None
        self._on_trigger_detail = on_trigger_detail
        self._proc: subprocess.Popen[bytes] | None = None
        self.eval_mode = bool(eval_mode)
        self._cand_q: queue.Queue[tuple[bytes, dict] | None] = queue.Queue(maxsize=0 if self.eval_mode else 12)
        self._worker_t: threading.Thread | None = None
        self._ready_ev = threading.Event()
        self._lock = threading.Lock()
        self._pending_score: float | None = None
        self._started = False

        # Stage-1 adaptive speech onset segmenter state
        self._ring: deque[bytes] = deque(maxlen=22)  # ~1.76s rolling history
        self._noise_floor: float = 120.0
        self._in_speech: bool = False
        self._speech_buf: bytearray = bytearray()
        self._speech_chunks: int = 0
        self._quiet_chunks: int = 0
        self._eval_marks: tuple[int, ...] = tuple(eval_marks)

        # Measurement / diagnostic counters (Step 0)
        self.candidates_submitted: int = 0
        self.candidates_dropped: int = 0
        self.prefix_candidates_submitted: int = 0
        self.final_candidates_submitted: int = 0
        self._trigger_events: list[dict] = []

        # Voiceprint is ONLY enabled when explicitly passed by the caller.
        self._vp_store = voiceprint_store

    def config_summary(self) -> dict[str, object]:
        vp_count = int(getattr(self._vp_store, "count", lambda: 0)()) if self._vp_store is not None else 0
        vp_thresh = float(getattr(self._vp_store, "threshold", 0.0)) if self._vp_store is not None else None
        min_conf = max(0.36, min(0.70, 0.56 - (self.sensitivity * 0.24)))
        return {
            "engine": "sapi",
            "wake_phrase": self.wake_phrase,
            "sensitivity": round(self.sensitivity, 3),
            "sapi_min_conf": round(min_conf, 3),
            "cooldown_s": round(self.cooldown_s, 3),
            "eval_marks": list(self._eval_marks),
            "phrase_variants": list(self.phrases),
            "voiceprint_enabled": bool(self._vp_store is not None and vp_count > 0),
            "voiceprint_samples": vp_count,
            "voiceprint_threshold": round(vp_thresh, 3) if vp_thresh is not None else None,
            "eval_mode": self.eval_mode,
            "queue_maxsize": self._cand_q.maxsize,
        }

    def stats_summary(self) -> dict[str, int]:
        return {
            "candidates_submitted": self.candidates_submitted,
            "candidates_dropped": self.candidates_dropped,
            "prefix_candidates_submitted": self.prefix_candidates_submitted,
            "final_candidates_submitted": self.final_candidates_submitted,
        }

    def drain_trigger_events(self) -> list[dict]:
        with self._lock:
            out = list(self._trigger_events)
            self._trigger_events.clear()
            self._pending_score = None
            return out

    def reload_voiceprint(self) -> int:
        if self._vp_store is not None and hasattr(self._vp_store, "load"):
            return int(self._vp_store.load())
        return 0

    def start(self, on_wake: Callable[[float], None]) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsSpeechWakeEngine requires Windows.")
        self._on_wake = on_wake
        self._ready_ev.clear()
        with self._lock:
            self._pending_score = None
            self._trigger_events.clear()
        self.candidates_submitted = 0
        self.candidates_dropped = 0
        self.prefix_candidates_submitted = 0
        self.final_candidates_submitted = 0
        self._ring.clear()
        self._in_speech = False
        self._speech_buf.clear()
        self._speech_chunks = 0
        self._quiet_chunks = 0

        ps_phrases = ", ".join('"' + p.replace('"', "") + '"' for p in self.phrases)
        # Allow wildcard wake phrases ("Hey Onyx ...") down to ~0.42 while rejecting normal chat
        min_conf = max(0.36, min(0.70, 0.56 - (self.sensitivity * 0.24)))
        script = (
            _SAPI_WAKE_PS_TEMPLATE.replace("__PHRASES__", ps_phrases).replace("__MIN_CONF__", f"{min_conf:.2f}")
        )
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
        self._started = True
        self._worker_t = threading.Thread(target=self._eval_loop, daemon=True, name="sapi-wake-eval")
        self._worker_t.start()
        self._ready_ev.wait(timeout=10.0)
        if self._proc.poll() is not None:
            err = b""
            try:
                if self._proc.stderr is not None:
                    err = self._proc.stderr.read()
            except Exception:
                pass
            self.stop()
            raise RuntimeError(f"Windows Speech wake engine exited early: {err.decode('utf-8', errors='replace').strip()}")

    def _emit_wake(
        self,
        score: float,
        *,
        path: str = "sapi",
        text: str = "",
        grammar: str = "",
        mark: str = "unknown",
    ) -> None:
        now = float(self._clock())
        event: dict | None = None
        with self._lock:
            if (now - self._last_trigger_ts) < self.cooldown_s:
                return
            self._last_trigger_ts = now
            self._pending_score = score
            self._in_speech = False
            self._speech_buf.clear()
            self._speech_chunks = 0
            self._quiet_chunks = 0
            event = {
                "ts": now,
                "path": path,
                "score": float(score),
                "text": text,
                "grammar": grammar,
                "mark": mark,
                "is_final": mark == "final",
            }
            self._trigger_events.append(event)
        if self._on_trigger_detail is not None:
            try:
                self._on_trigger_detail(dict(event))
            except Exception:
                pass
        if self._on_wake is not None:
            try:
                self._on_wake(score)
            except Exception:
                pass

    def _eval_loop(self) -> None:
        import struct

        proc = self._proc
        if proc is None or proc.stdout is None or proc.stdin is None:
            return
        try:
            ready_line = proc.stdout.readline().decode("utf-8", errors="replace").strip()
            if ready_line == "READY":
                self._ready_ev.set()
        except Exception:
            return

        while self._started and proc.poll() is None:
            try:
                item = self._cand_q.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                if item is None:
                    break
                cand, meta = item
                mark = str(meta.get("mark", "unknown"))

                # Fast path 1: personal iPhone-style Log-Mel DTW voiceprint if trained
                if self._vp_store is not None and getattr(self._vp_store, "count", lambda: 0)() > 0:
                    try:
                        sim = float(self._vp_store.match(cand))
                        thresh = float(getattr(self._vp_store, "threshold", 0.72))
                        if sim >= thresh:
                            self._emit_wake(
                                min(0.99, sim + 0.08),
                                path="voiceprint",
                                text="(voiceprint_dtw)",
                                grammar="voiceprint",
                                mark=mark,
                            )
                            continue
                    except Exception:
                        pass

                # Path 2: fast phonetic SAPI window check
                try:
                    proc.stdin.write(struct.pack("<I", len(cand)) + cand)
                    proc.stdin.flush()
                    raw = proc.stdout.readline()
                except Exception:
                    break
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if line.startswith("WAKE "):
                    parts = line.split(" ", 3)
                    try:
                        score = float(parts[1])
                    except Exception:
                        score = 0.75
                    grammar_name = parts[2] if len(parts) > 2 else "wake"
                    rec_text = parts[3] if len(parts) > 3 else ""
                    self._emit_wake(
                        max(score, 0.70),
                        path="sapi",
                        text=rec_text,
                        grammar=grammar_name,
                        mark=mark,
                    )
            finally:
                try:
                    self._cand_q.task_done()
                except ValueError:
                    pass

    def drain(self, timeout_s: float = 10.0) -> None:
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        while getattr(self._cand_q, "unfinished_tasks", 0) > 0:
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"WindowsSpeechWakeEngine.drain() timed out after {timeout_s:.2f}s "
                    f"with {self._cand_q.unfinished_tasks} candidate(s) unfinished"
                )
            if self._proc is None or self._proc.poll() is not None:
                raise RuntimeError(
                    f"WindowsSpeechWakeEngine worker exited with {self._cand_q.unfinished_tasks} candidate(s) unfinished"
                )
            time.sleep(0.01)

    def _submit_candidate(self, cand: bytes, *, mark: str = "unknown") -> None:
        if len(cand) < 4800:
            return
        try:
            if not self.eval_mode and self._cand_q.full():
                try:
                    self._cand_q.get_nowait()
                    self.candidates_dropped += 1
                    try:
                        self._cand_q.task_done()
                    except ValueError:
                        pass
                except queue.Empty:
                    pass
            self._cand_q.put_nowait((cand, {"mark": mark}))
            self.candidates_submitted += 1
            if mark == "final":
                self.final_candidates_submitted += 1
            else:
                self.prefix_candidates_submitted += 1
        except Exception:
            pass

    def process_chunk(self, pcm16: bytes) -> float | None:
        if not self._started or not pcm16:
            return None

        # Stage 1: adaptive RMS noise floor & speech onset segmentation
        samples = np.frombuffer(pcm16[: len(pcm16) - (len(pcm16) % 2)], dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0

        pre_roll = b"".join(list(self._ring)[-3:])  # up to 240ms before onset
        self._ring.append(pcm16)

        trig_thresh = max(125.0, self._noise_floor * 2.15)
        if not self._in_speech:
            if rms < max(340.0, self._noise_floor * 1.65):
                self._noise_floor = max(55.0, min(600.0, self._noise_floor * 0.94 + rms * 0.06))
            if rms >= trig_thresh:
                self._in_speech = True
                self._speech_buf = bytearray(pre_roll + pcm16)
                self._speech_chunks = 1
                self._quiet_chunks = 0
        else:
            self._speech_buf.extend(pcm16)
            if rms >= max(130.0, self._noise_floor * 1.7):
                self._speech_chunks += 1
                self._quiet_chunks = 0
                if self._speech_chunks in self._eval_marks:
                    # Submit sliding prefix so long continuous commands ("Hey Onyx open...") trigger early!
                    self._submit_candidate(bytes(self._speech_buf[:36000]), mark=f"prefix:{self._speech_chunks}")
            else:
                self._quiet_chunks += 1
                if self._quiet_chunks >= 2:
                    if self._speech_chunks >= 3:
                        self._submit_candidate(bytes(self._speech_buf[:44000]), mark="final")
                    self._in_speech = False
                    self._speech_buf.clear()
                    self._speech_chunks = 0
                    self._quiet_chunks = 0
            if len(self._speech_buf) > 56000:
                # Reset stale runaway segment (>1.75s)
                self._in_speech = False
                self._speech_buf.clear()
                self._speech_chunks = 0
                self._quiet_chunks = 0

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
