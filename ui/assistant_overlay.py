"""Backward-compatible alias exporting WindowsOverlay as WindowsClickThroughOverlay."""
from __future__ import annotations

from assistant.pc.overlay import WindowsOverlay as WindowsClickThroughOverlay

__all__ = ["WindowsClickThroughOverlay"]
