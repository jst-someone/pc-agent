"""Voice pipeline interfaces (wake word, VAD, STT, TTS) implemented in Phase 2."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable


class WakeEngine(ABC):
    """On-device wake-word detector abstraction (implemented in Phase 2)."""

    @abstractmethod
    def start(self, on_wake: Callable[[float], None]) -> None:
        """Starts listening locally without sending audio over the network."""

    @abstractmethod
    def stop(self) -> None:
        """Stops microphone capture and wake detection."""
