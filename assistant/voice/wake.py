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
        wake_phrase: str = "hey_jarvis",
        model_paths: list[str] | None = None,
        sensitivity: float = 0.5,
        cooldown_s: float = 2.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.wake_phrase = wake_phrase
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
        elif "hey_jarvis" in available:
            log.info("No built-in openWakeWord model named %r; using 'hey_jarvis' ONNX wake model.", self.wake_phrase)
            target = "hey_jarvis"
        else:
            target = next(iter(available.keys()), "hey_jarvis")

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
    raw = str(wake_phrase or "hey onyx").strip()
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
    return out or ["hey onyx", "onyx"]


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

public sealed class PcmPipeStream : Stream {
    private readonly Stream _inner;
    private long _pos = 0;

    public PcmPipeStream(Stream input) { _inner = input; }
    public override bool CanRead { get { return true; } }
    public override bool CanSeek { get { return false; } }
    public override bool CanWrite { get { return false; } }
    public override long Length { get { return 0x7FFFFFFF0000L; } }
    public override long Position { get { return _pos; } set { } }
    public override void Flush() { }
    public override long Seek(long offset, SeekOrigin origin) { return _pos; }
    public override void SetLength(long value) { }
    public override void Write(byte[] buffer, int offset, int count) { }

    public override int Read(byte[] buffer, int offset, int count) {
        int total = 0;
        while (total < count) {
            int n = _inner.Read(buffer, offset + total, count - total);
            if (n <= 0) break;
            total += n;
        }
        _pos += total;
        return total;
    }
}

public static class WakeRunner {
    private static DateTime _lastEmit = DateTime.MinValue;
    private static readonly object _emitLock = new object();

    private static bool ContainsPhrase(string text, string[] phrases) {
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

    private static bool StartsWithPhrase(string text, string[] phrases) {
        if (string.IsNullOrWhiteSpace(text)) return false;
        string t = text.Trim().ToLowerInvariant();
        foreach (string p in phrases) {
            if (string.IsNullOrEmpty(p)) continue;
            if (t == p || t.StartsWith(p + " ") || t.StartsWith(p + ",")) {
                return true;
            }
        }
        return false;
    }

    private static void EmitWake(double score, string gram, string text) {
        lock (_emitLock) {
            DateTime now = DateTime.UtcNow;
            if ((now - _lastEmit).TotalMilliseconds < 1100.0) return;
            _lastEmit = now;
        }
        Console.Out.WriteLine(string.Format(CultureInfo.InvariantCulture, "WAKE {0:F3} {1} {2}", score, gram, text));
        Console.Out.Flush();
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

        var choices = new Choices(phrases);
        var g1 = new Grammar(new GrammarBuilder(choices)) { Name = "wake" };
        var gb2 = new GrammarBuilder(choices);
        gb2.AppendWildcard();
        var g2 = new Grammar(gb2) { Name = "wake_cmd" };
        var dict = new DictationGrammar() { Name = "dict" };
        rec.LoadGrammar(g1);
        rec.LoadGrammar(g2);
        rec.LoadGrammar(dict);

        rec.SpeechHypothesized += (s, e) => {
            var r = e.Result;
            if (r == null || r.Grammar == null) return;
            string gn = r.Grammar.Name;
            string txt = r.Text ?? "";
            if ((gn == "wake" || gn == "wake_cmd") && r.Confidence >= Math.Max(0.75, minConf) && ContainsPhrase(txt, phrases)) {
                EmitWake(r.Confidence, gn, txt);
            }
        };

        rec.SpeechRecognized += (s, e) => {
            var r = e.Result;
            if (r == null || r.Grammar == null) return;
            string gn = r.Grammar.Name;
            string txt = r.Text ?? "";
            if ((gn == "wake" || gn == "wake_cmd") && r.Confidence >= minConf && StartsWithPhrase(txt, phrases)) {
                EmitWake(r.Confidence, gn, txt);
                return;
            }
            if (r.Confidence >= 0.42 && StartsWithPhrase(txt, phrases)) {
                EmitWake(Math.Max(r.Confidence, 0.80), "dict_prefix", txt);
            }
        };

        var done = new ManualResetEventSlim(false);
        rec.RecognizeCompleted += (s, e) => { done.Set(); };
        var fmt = new SpeechAudioFormatInfo(16000, AudioBitsPerSample.Sixteen, AudioChannel.Mono);
        using (var pipe = new PcmPipeStream(Console.OpenStandardInput())) {
            rec.SetInputToAudioStream(pipe, fmt);
            rec.RecognizeAsync(RecognizeMode.Multiple);
            Console.Out.WriteLine("READY");
            Console.Out.Flush();
            done.Wait();
        }
        rec.Dispose();
    }
}
"@

[WakeRunner]::Run(@(__PHRASES__), __MIN_CONF__)
"""


class WindowsSpeechWakeEngine(WakeEngine):
    """Offline Windows System.Speech keyword spotter supporting custom phrases like 'hey onyx' / 'onyx'."""

    def __init__(
        self,
        *,
        wake_phrase: str = "hey onyx",
        sensitivity: float = 0.5,
        cooldown_s: float = 2.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.wake_phrase = wake_phrase
        self.phrases = expand_wake_phrases(wake_phrase)
        self.sensitivity = max(0.05, min(0.99, float(sensitivity)))
        self.cooldown_s = max(0.2, float(cooldown_s))
        self._clock = clock or time.monotonic
        self._last_trigger_ts: float = -1e9
        self._on_wake: Callable[[float], None] | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._audio_q: queue.Queue[bytes | None] = queue.Queue(maxsize=48)
        self._writer_t: threading.Thread | None = None
        self._reader_t: threading.Thread | None = None
        self._ready_ev = threading.Event()
        self._lock = threading.Lock()
        self._pending_score: float | None = None
        self._started = False

    def start(self, on_wake: Callable[[float], None]) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsSpeechWakeEngine requires Windows.")
        self._on_wake = on_wake
        self._ready_ev.clear()
        with self._lock:
            self._pending_score = None

        ps_phrases = ", ".join('"' + p.replace('"', "") + '"' for p in self.phrases)
        # Map sensitivity (0.5 default) to strict speech confidence threshold (~0.68 at 0.5, ~0.55 at 0.8)
        min_conf = max(0.45, min(0.88, 0.90 - (self.sensitivity * 0.44)))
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
        self._writer_t = threading.Thread(target=self._writer_loop, daemon=True, name="sapi-wake-writer")
        self._reader_t = threading.Thread(target=self._reader_loop, daemon=True, name="sapi-wake-reader")
        self._writer_t.start()
        self._reader_t.start()
        self._ready_ev.wait(timeout=8.0)
        if self._proc.poll() is not None:
            err = b""
            try:
                if self._proc.stderr is not None:
                    err = self._proc.stderr.read()
            except Exception:
                pass
            self.stop()
            raise RuntimeError(f"Windows Speech wake engine exited early: {err.decode('utf-8', errors='replace').strip()}")

    def _writer_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        while self._started and proc.poll() is None:
            try:
                chunk = self._audio_q.get(timeout=0.25)
            except queue.Empty:
                continue
            if chunk is None:
                break
            try:
                proc.stdin.write(chunk)
                proc.stdin.flush()
            except Exception:
                break

    def _reader_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        while self._started and proc.poll() is None:
            try:
                raw = proc.stdout.readline()
            except Exception:
                break
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if line == "READY":
                self._ready_ev.set()
                continue
            if line.startswith("WAKE "):
                parts = line.split(" ", 3)
                try:
                    score = float(parts[1])
                except Exception:
                    score = 0.85
                now = float(self._clock())
                with self._lock:
                    if (now - self._last_trigger_ts) >= self.cooldown_s:
                        self._last_trigger_ts = now
                        self._pending_score = score
                    else:
                        continue
                if self._on_wake is not None:
                    try:
                        self._on_wake(score)
                    except Exception:
                        pass

    def process_chunk(self, pcm16: bytes) -> float | None:
        if not self._started or not pcm16:
            return None
        try:
            if self._audio_q.full():
                try:
                    self._audio_q.get_nowait()
                except queue.Empty:
                    pass
            self._audio_q.put_nowait(pcm16)
        except Exception:
            pass
        with self._lock:
            sc = self._pending_score
            self._pending_score = None
            return sc

    def stop(self) -> None:
        self._started = False
        try:
            self._audio_q.put_nowait(None)
        except Exception:
            pass
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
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


def play_wake_chime() -> None:
    """Plays a soft non-blocking wake chime on Windows; no-op on headless/other platforms."""
    if sys.platform != "win32":
        return

    def _beep() -> None:
        try:
            import winsound

            winsound.Beep(880, 65)
        except Exception:
            pass

    threading.Thread(target=_beep, daemon=True, name="wake-chime").start()
