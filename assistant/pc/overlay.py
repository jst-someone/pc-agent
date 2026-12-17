"""Platform-neutral overlay interface & FakeOverlay for Guide/dry-run hints (Tkinter-free)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class OverlayShape:
    kind: str  # "point" | "circle" | "arrow" | "highlight"
    coords: tuple[int, ...]
    label: str = ""
    color: str = "#38BDF8"


class AssistantOverlayBase(ABC):
    """Abstract non-blocking Guide-mode overlay surface."""

    @abstractmethod
    def point(self, x: int, y: int, label: str = "") -> None:
        """Draws a visible pointer marker with optional short label."""

    @abstractmethod
    def circle(self, x: int, y: int, radius: int, label: str = "") -> None:
        """Draws a circle callout around screen coordinates."""

    @abstractmethod
    def arrow(self, x1: int, y1: int, x2: int, y2: int, label: str = "") -> None:
        """Draws a directional arrow between two screen coordinates."""

    @abstractmethod
    def highlight(self, x: int, y: int, w: int, h: int, label: str = "") -> None:
        """Draws a bounding highlight rectangle."""

    @abstractmethod
    def clear(self) -> None:
        """Removes all active overlay annotations."""

    @abstractmethod
    def stop(self) -> None:
        """Releases overlay window resources cleanly."""


class FakeOverlay(AssistantOverlayBase):
    """In-memory overlay recording shapes drawn by Guide/dry-run modes for automated tests."""

    def __init__(self) -> None:
        self.shapes: list[OverlayShape] = []
        self.clear_count = 0

    def point(self, x: int, y: int, label: str = "") -> None:
        self.shapes.append(OverlayShape(kind="point", coords=(int(x), int(y)), label=str(label)))

    def circle(self, x: int, y: int, radius: int, label: str = "") -> None:
        self.shapes.append(OverlayShape(kind="circle", coords=(int(x), int(y), max(4, int(radius))), label=str(label)))

    def arrow(self, x1: int, y1: int, x2: int, y2: int, label: str = "") -> None:
        self.shapes.append(OverlayShape(kind="arrow", coords=(int(x1), int(y1), int(x2), int(y2)), label=str(label)))

    def highlight(self, x: int, y: int, w: int, h: int, label: str = "") -> None:
        self.shapes.append(OverlayShape(kind="highlight", coords=(int(x), int(y), max(4, int(w)), max(4, int(h))), label=str(label)))

    def clear(self) -> None:
        self.shapes.clear()
        self.clear_count += 1

    def stop(self) -> None:
        self.clear()
