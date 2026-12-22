"""Local TTS (Kokoro-82M resident worker + Windows SAPI fallback) with speech sanitization."""
from __future__ import annotations

from abc import ABC, abstractmethod
import base64
import json
import logging
import ntpath
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import uuid
from typing import Any

from assistant.audit import redact_otp
from assistant.config import AssistantSettings, redact_secret

log = logging.getLogger("assistant.voice.tts")

KOKORO_SAMPLE_RATE = 24000
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

_ELEM_ID_RE = re.compile(r"#\d+\b")
_COORD_PAIR_RE = re.compile(r"\(\s*\d{1,5}\s*,\s*\d{1,5}\s*\)|\bx\s*=\s*\d+\s*,?\s*y\s*=\s*\d+\b", re.IGNORECASE)
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s,;\"']+")
_UNIX_PATH_RE = re.compile(r"(?<!https:)(?<!http:)(?:/[A-Za-z0-9_.-]+){2,}")
_KEY_CHORD_RE = re.compile(r"\b(?:ctrl|alt|shift|win)(?:\+[a-z0-9_]+){1,3}\b", re.IGNORECASE)


def sanitize_for_speech(text: str, max_chars: int = 240) -> str:
    """Keeps spoken replies short and strips element IDs, coordinates, key chords, paths, OTPs, and API keys."""
    s = redact_secret(str(text or ""))
    s = redact_otp(s)
    s = _ELEM_ID_RE.sub("", s)
    s = _COORD_PAIR_RE.sub("", s)
    s = _WIN_PATH_RE.sub(lambda m: ntpath.basename(m.group(0).rstrip("\\")) or "folder", s)
    s = _UNIX_PATH_RE.sub(lambda m: os.path.basename(m.group(0).rstrip("/")) or "path", s)
    s = _KEY_CHORD_RE.sub("shortcut", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_chars:
        cut = s[: max_chars - 3].rsplit(" ", 1)[0]
        s = (cut or s[: max_chars - 3]) + "..."
    return s


class SpeechSynthesizer(ABC):
    """Spoken reply synthesizer supporting immediate cancellation for barge-in."""

    @abstractmethod
    def speak(self, text: str, *, lang: str = "auto") -> None:
        """Speaks text asynchronously cleanly."""

    @abstractmethod
    def stop(self) -> None:
        """Immediately stops any active speech."""

    @property
    @abstractmethod
    def is_speaking(self) -> bool:
        """Whether speech output is currently playing."""


class LocalWindowsTTS(SpeechSynthesizer):
    """Cancellable Windows SAPI TTS (uses pyttsx3 if installed, else System.Speech PowerShell)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._engine = None
        self._speaking = False

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._speaking

    def speak(self, text: str, *, lang: str = "auto") -> None:
        clean = sanitize_for_speech(text)
        if not clean:
            return
        self.stop()
        if sys.platform != "win32":
            return

        def _worker() -> None:
            try:
                import pyttsx3  # type: ignore

                with self._lock:
                    self._speaking = True
                    eng = pyttsx3.init()
                    self._engine = eng
                eng.say(clean)
                eng.runAndWait()
                return
            except ImportError:
                pass
            except Exception as exc:
                log.debug("pyttsx3 speak error: %s", exc)
            finally:
                with self._lock:
                    self._engine = None
                    self._speaking = False

            # Fallback: Windows built-in System.Speech.Synthesis via encoded PowerShell command
            # (passed as UTF-16LE Base64 text so arbitrary user/model words can never inject PS code).
            ps_script = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$t = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:RPCA_TTS_B64)); "
                "$s.Speak($t)"
            )
            encoded_ps = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
            env = dict(os.environ)
            env["RPCA_TTS_B64"] = base64.b64encode(clean.encode("utf-8")).decode("ascii")
            proc = None
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                proc = subprocess.Popen(
                    ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded_ps],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    creationflags=flags,
                )
                with self._lock:
                    self._proc = proc
                    self._speaking = True
                proc.wait(timeout=30.0)
            except Exception as exc:
                log.debug("System.Speech TTS error: %s", exc)
                if proc is not None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            finally:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                    self._speaking = False

        threading.Thread(target=_worker, daemon=True, name="assistant-tts").start()

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            eng = self._engine
            self._proc = None
            self._speaking = False
        if eng is not None:
            try:
                eng.stop()
            except Exception:
                pass
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass


class FakeTTS(SpeechSynthesizer):
    """Deterministic in-memory TTS for unit testing spoken replies and barge-in."""

    def __init__(self) -> None:
        self.spoken: list[tuple[str, str]] = []
        self.stop_calls: int = 0
        self._speaking: bool = False

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def speak(self, text: str, *, lang: str = "auto") -> None:
        clean = sanitize_for_speech(text)
        if not clean:
            return
        self._speaking = True
        self.spoken.append((clean, lang))

    def finish_playback(self) -> None:
        self._speaking = False

    def stop(self) -> None:
        self.stop_calls += 1
        self._speaking = False


def discover_kokoro_python(explicit_path: str = "") -> str | None:
    """Finds a Python executable with `kokoro` installed (explicit -> Documents/personal/something/voice/.venv -> current)."""
    candidates: list[Path] = []
    if explicit_path and str(explicit_path).strip():
        candidates.append(Path(str(explicit_path).strip()))
    here = Path(__file__).resolve()
    # Sibling personal/something/voice/.venv and user profile Documents/personal/something/voice/.venv
    for base in (here.parents[4] if len(here.parents) > 4 else here.parent, Path.home() / "Documents" / "personal"):
        candidates.append(base / "something" / "voice" / ".venv" / "Scripts" / "python.exe")
        candidates.append(base / "something" / "voice" / ".venv" / "bin" / "python")
    for p in candidates:
        try:
            if p.is_file():
                return str(p)
        except OSError:
            continue
    try:
        import kokoro  # type: ignore # noqa: F401
        return sys.executable
    except Exception:
        return None


def pick_kokoro_voice_and_lang(
    text: str,
    *,
    lang: str = "auto",
    voice: str = "af_heart",
    hindi_voice: str = "hf_alpha",
) -> tuple[str, str]:
    """Selects Kokoro lang_code + voice ('a'/'af_heart' for English, 'h'/'hf_alpha' for Hindi)."""
    l_low = (lang or "auto").strip().lower()
    if l_low.startswith("hi") or _DEVANAGARI_RE.search(text or ""):
        return "h", (hindi_voice or "hf_alpha")
    v = (voice or "af_heart").strip()
    if v.startswith(("bf_", "bm_")):
        return "b", v
    if v.startswith(("hf_", "hm_")):
        return "h", v
    return "a", v


class KokoroTTS(SpeechSynthesizer):
    """Neural local Kokoro-82M TTS via resident subprocess worker (with SAPI fallback)."""

    def __init__(
        self,
        *,
        python_exe: str | None = None,
        voice: str = "af_heart",
        hindi_voice: str = "hf_alpha",
        speed: float = 1.0,
        fallback: SpeechSynthesizer | None = None,
    ) -> None:
        self.python_exe = python_exe if python_exe is not None else discover_kokoro_python()
        self.voice = voice or "af_heart"
        self.hindi_voice = hindi_voice or "hf_alpha"
        self.speed = max(0.5, min(2.0, float(speed)))
        self._fallback = fallback or LocalWindowsTTS()

        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._reader_thread: threading.Thread | None = None
        self._speaking = False
        self._ready = False
        self._pending_fallback: tuple[str, str] | None = None
        self._waiters: dict[str, tuple[threading.Event, dict[str, Any]]] = {}

    @property
    def is_available(self) -> bool:
        return bool(self.python_exe and Path(self.python_exe).is_file())

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            if self._speaking:
                return True
        return self._fallback.is_speaking

    def _worker_script_path(self) -> str:
        local = Path(__file__).resolve().with_name("kokoro_worker.py")
        if local.is_file():
            return str(local)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bundled = Path(meipass) / "assistant" / "voice" / "kokoro_worker.py"
            if bundled.is_file():
                return str(bundled)
        return str(local)

    def _ensure_worker(self) -> bool:
        if not self.is_available:
            return False
        worker_script = self._worker_script_path()
        if not Path(worker_script).is_file():
            log.warning("Kokoro worker script missing at %s; using Windows SAPI fallback", worker_script)
            return False
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                env = dict(os.environ)
                env["PYTHONUNBUFFERED"] = "1"
                env.setdefault("HF_HUB_DISABLE_XET", "1")
                proc = subprocess.Popen(
                    [str(self.python_exe), "-u", worker_script],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    bufsize=1,
                    env=env,
                    creationflags=flags,
                )
            except Exception as exc:
                log.warning("Failed to start Kokoro TTS worker (%s); using Windows SAPI fallback", exc)
                return False
            self._proc = proc
            self._ready = False
            t = threading.Thread(target=self._read_loop, args=(proc,), daemon=True, name="kokoro-tts-rx")
            self._reader_thread = t
            t.start()
            return True

    def _read_loop(self, proc: subprocess.Popen[str]) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        while True:
            raw = stdout.readline()
            if not raw:
                break
            line = raw.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            etype = ev.get("event")
            req_id = str(ev.get("id") or "")
            with self._lock:
                if etype == "ready":
                    self._ready = True
                if etype in ("done", "stopped"):
                    self._speaking = False
                    self._pending_fallback = None
                elif etype == "error":
                    self._speaking = False
                    fb_err = self._pending_fallback
                    self._pending_fallback = None
                else:
                    fb_err = None
                waiter = self._waiters.get(req_id) if req_id else None
            if etype == "error" and fb_err is not None:
                log.warning("Kokoro worker error before ready (%s); falling back to Windows SAPI", ev.get("error", ""))
                self._fallback.speak(fb_err[0], lang=fb_err[1])
            if waiter is not None:
                evt, box = waiter
                box.update(ev)
                evt.set()
        with self._lock:
            fb_eof = self._pending_fallback if (self._proc is proc and not self._ready) else None
            if self._proc is proc:
                self._proc = None
                self._speaking = False
                self._ready = False
                self._pending_fallback = None
            for evt, box in self._waiters.values():
                box.setdefault("event", "eof")
                evt.set()
        if fb_eof is not None:
            log.warning("Kokoro worker exited before ready; falling back to Windows SAPI")
            self._fallback.speak(fb_eof[0], lang=fb_eof[1])

    def _send_cmd(self, payload: dict[str, Any]) -> bool:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return False
            try:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                return True
            except Exception:
                return False

    def warmup(self, *, lang_code: str = "a") -> None:
        """Starts the resident Kokoro worker and pre-loads Kokoro-82M weights in background."""
        def _bg() -> None:
            if self._ensure_worker():
                self._send_cmd({"cmd": "warmup", "id": "warm", "lang_code": lang_code})

        threading.Thread(target=_bg, daemon=True, name="kokoro-warmup").start()

    def speak(self, text: str, *, lang: str = "auto") -> None:
        clean = sanitize_for_speech(text)
        if not clean:
            return
        self.stop()
        if not self._ensure_worker():
            self._fallback.speak(clean, lang=lang)
            return
        lang_code, voice = pick_kokoro_voice_and_lang(
            clean,
            lang=lang,
            voice=self.voice,
            hindi_voice=self.hindi_voice,
        )
        req_id = f"spk-{uuid.uuid4().hex[:8]}"
        with self._lock:
            self._speaking = True
            self._pending_fallback = (clean, lang)
        ok = self._send_cmd({
            "cmd": "speak",
            "id": req_id,
            "text": clean,
            "voice": voice,
            "lang_code": lang_code,
            "speed": self.speed,
        })
        if not ok:
            with self._lock:
                self._speaking = False
                self._pending_fallback = None
            self._fallback.speak(clean, lang=lang)

    def synthesize_pcm16(self, text: str, *, lang: str = "auto", timeout_s: float = 45.0) -> tuple[int, bytes] | None:
        """Synthesizes 24 kHz 16-bit mono PCM bytes for streaming over WebSocket (KIND_VOICE_OUT)."""
        clean = sanitize_for_speech(text)
        if not clean or not self._ensure_worker():
            return None
        lang_code, voice = pick_kokoro_voice_and_lang(
            clean,
            lang=lang,
            voice=self.voice,
            hindi_voice=self.hindi_voice,
        )
        req_id = f"pcm-{uuid.uuid4().hex[:8]}"
        evt = threading.Event()
        box: dict[str, Any] = {}
        with self._lock:
            self._waiters[req_id] = (evt, box)
        try:
            if not self._send_cmd({
                "cmd": "synthesize_pcm",
                "id": req_id,
                "text": clean,
                "voice": voice,
                "lang_code": lang_code,
                "speed": self.speed,
            }):
                return None
            if not evt.wait(timeout=max(1.0, float(timeout_s))):
                return None
            if box.get("event") != "pcm" or not box.get("pcm_b64"):
                return None
            return int(box.get("sample_rate") or KOKORO_SAMPLE_RATE), base64.b64decode(box["pcm_b64"])
        finally:
            with self._lock:
                self._waiters.pop(req_id, None)

    def stop(self) -> None:
        with self._lock:
            self._speaking = False
            self._pending_fallback = None
        self._send_cmd({"cmd": "stop", "id": "stop"})
        self._fallback.stop()

    def close(self) -> None:
        self.stop()
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                    proc.stdin.flush()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass


def create_default_tts(settings: AssistantSettings | None = None) -> SpeechSynthesizer:
    """Returns KokoroTTS backed by `something/voice` when enabled & available, else LocalWindowsTTS."""
    engine = (settings.tts_engine if settings else "kokoro").strip().lower()
    if engine == "sapi":
        return LocalWindowsTTS()
    py = discover_kokoro_python(settings.tts_python if settings else "")
    if py:
        return KokoroTTS(
            python_exe=py,
            voice=(settings.tts_voice if settings else "af_heart"),
            hindi_voice=(settings.tts_hindi_voice if settings else "hf_alpha"),
            speed=(settings.tts_speed if settings else 1.0),
        )
    return LocalWindowsTTS()
