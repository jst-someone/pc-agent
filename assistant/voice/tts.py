"""Local OS TTS (Windows SAPI via pyttsx3 or PowerShell System.Speech) with speech sanitization."""
from __future__ import annotations

from abc import ABC, abstractmethod
import base64
import logging
import os
import re
import subprocess
import sys
import threading

from assistant.audit import redact_otp
from assistant.config import redact_secret

log = logging.getLogger("assistant.voice.tts")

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
    s = _WIN_PATH_RE.sub(lambda m: os.path.basename(m.group(0).rstrip("\\")) or "folder", s)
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
