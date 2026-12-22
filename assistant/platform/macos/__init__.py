"""Phase 16.2: macOS platform adapter bundle (Tier 2 stretch — probes optional deps safely)."""
from __future__ import annotations

import importlib.util
import shutil

from assistant.platform.base import (
    AccessibilityTree,
    Autostart,
    CapabilityStatus,
    InputInjector,
    Notifications,
    Overlay,
    PlatformBundle,
    ScreenCapture,
    SecureDesktopDetector,
    STTFallback,
    TTS,
    WakeBackend,
)

MACOS_REQUIRED_PERMISSIONS = ("Microphone", "Accessibility", "Screen Recording")
LAUNCH_AGENT_PLIST = "~/Library/LaunchAgents/com.pchelper.agent.plist"


def _has(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


class _MacWake(WakeBackend):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "stage_b_pending", "not assumed working until harness passes on macOS")


class _MacCapture(ScreenCapture):
    def status(self) -> CapabilityStatus:
        ok = _has("mss")
        return CapabilityStatus(self.name, ok, "mss", "requires Screen Recording permission")


class _MacInput(InputInjector):
    def status(self) -> CapabilityStatus:
        ok = _has("pynput") or _has("Quartz")
        return CapabilityStatus(self.name, ok, "pynput/Quartz", "requires Accessibility permission")


class _MacA11y(AccessibilityTree):
    def status(self) -> CapabilityStatus:
        ok = _has("ApplicationServices") or _has("objc")
        return CapabilityStatus(self.name, ok, "AX/pyobjc", "stretch dependency")


class _MacOverlay(Overlay):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "Cocoa overlay not yet implemented")


class _MacTTS(TTS):
    def status(self) -> CapabilityStatus:
        ok = shutil.which("say") is not None
        return CapabilityStatus(self.name, ok, "say", "built-in macOS speech synthesizer")


class _MacSTT(STTFallback):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "use cloud STT or install offline model")


class _MacNotify(Notifications):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, shutil.which("osascript") is not None, "osascript", "display notification")


class _MacAutostart(Autostart):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, True, "LaunchAgent", LAUNCH_AGENT_PLIST)


class _MacSecureDesktop(SecureDesktopDetector):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "screen-lock hook not yet implemented")


def build_macos_bundle() -> PlatformBundle:
    return PlatformBundle(
        platform_name="macos",
        wake=_MacWake(),
        screen_capture=_MacCapture(),
        input_injector=_MacInput(),
        accessibility=_MacA11y(),
        overlay=_MacOverlay(),
        tts=_MacTTS(),
        stt_fallback=_MacSTT(),
        notifications=_MacNotify(),
        autostart=_MacAutostart(),
        secure_desktop=_MacSecureDesktop(),
        notes=(
            f"Permission onboarding required: {', '.join(MACOS_REQUIRED_PERMISSIONS)}",
            f"Autostart path: {LAUNCH_AGENT_PLIST}",
        ),
    )
