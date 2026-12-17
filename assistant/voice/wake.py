"""On-device wake word engine (openWakeWord via ONNX runtime + deterministic FakeWakeEngine)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
import logging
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
