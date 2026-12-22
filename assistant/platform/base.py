"""Phase 16.1: Platform abstraction interfaces and safe 'unavailable' fallback."""
from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CapabilityStatus:
    name: str
    available: bool
    backend: str
    detail: str = ""

    def to_row(self) -> tuple[str, str, str, str]:
        return (self.name, "available" if self.available else "unavailable", self.backend, self.detail)


def unavailable_result(capability: str, detail: str = "") -> dict[str, Any]:
    """Structured refusal returned to the planner instead of crashing on unsupported OS features."""
    return {
        "ok": False,
        "error": "capability_unavailable",
        "capability": capability,
        "detail": detail or f"{capability} is unavailable on this platform",
    }


class WakeBackend(ABC):
    name: str = "wake"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no wake backend")

    def start(self) -> dict[str, Any]:
        return unavailable_result(self.name)


class ScreenCapture(ABC):
    name: str = "screen_capture"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no screen capture backend")

    def grab(self) -> dict[str, Any]:
        return unavailable_result(self.name)


class InputInjector(ABC):
    name: str = "input_injector"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no input injector")

    def click(self, x: int, y: int) -> dict[str, Any]:
        return unavailable_result(self.name)


class AccessibilityTree(ABC):
    name: str = "accessibility_tree"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no accessibility backend")

    def enumerate(self) -> dict[str, Any]:
        return unavailable_result(self.name)


class Overlay(ABC):
    name: str = "overlay"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no overlay backend")

    def clear(self) -> None:
        return None


class TTS(ABC):
    name: str = "tts"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no TTS backend")

    def speak(self, text: str) -> dict[str, Any]:
        return unavailable_result(self.name)


class STTFallback(ABC):
    name: str = "stt_fallback"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no local STT fallback")


class Notifications(ABC):
    name: str = "notifications"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no notifications backend")

    def show(self, title: str, body: str) -> dict[str, Any]:
        return unavailable_result(self.name)


class Autostart(ABC):
    name: str = "autostart"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no autostart backend")


class SecureDesktopDetector(ABC):
    name: str = "secure_desktop_detector"

    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "no secure-desktop detector")

    def is_secure(self) -> bool:
        return False


@dataclass(frozen=True)
class PlatformBundle:
    platform_name: str
    wake: WakeBackend
    screen_capture: ScreenCapture
    input_injector: InputInjector
    accessibility: AccessibilityTree
    overlay: Overlay
    tts: TTS
    stt_fallback: STTFallback
    notifications: Notifications
    autostart: Autostart
    secure_desktop: SecureDesktopDetector
    notes: tuple[str, ...] = field(default_factory=tuple)

    def capability_report(self) -> list[CapabilityStatus]:
        return [
            self.wake.status(),
            self.screen_capture.status(),
            self.input_injector.status(),
            self.accessibility.status(),
            self.overlay.status(),
            self.tts.status(),
            self.stt_fallback.status(),
            self.notifications.status(),
            self.autostart.status(),
            self.secure_desktop.status(),
        ]

    def format_capability_table(self) -> str:
        lines = [
            f"### Platform Capabilities ({self.platform_name})",
            "| Capability | Status | Backend | Detail |",
            "|---|---|---|---|",
        ]
        for st in self.capability_report():
            name, avail, backend, detail = st.to_row()
            lines.append(f"| `{name}` | {avail} | `{backend}` | {detail} |")
        return "\n".join(lines)
