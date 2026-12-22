"""Phase 16.3: Linux (X11 first; Wayland limitations documented) platform adapter bundle."""
from __future__ import annotations

import importlib.util
import os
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

SYSTEMD_USER_UNIT = "~/.config/systemd/user/pc-helper-agent.service"


def _has(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


def is_wayland_session() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"


class _LinuxWake(WakeBackend):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "stage_b_pending", "not assumed working until harness passes on Linux")


class _LinuxCapture(ScreenCapture):
    def __init__(self, *, wayland: bool = False) -> None:
        self._wayland = wayland

    def status(self) -> CapabilityStatus:
        if self._wayland:
            return CapabilityStatus(self.name, False, "portal", "Wayland capture requires xdg-desktop-portal (limited)")
        return CapabilityStatus(self.name, _has("mss"), "mss", "X11 capture")


class _LinuxInput(InputInjector):
    def __init__(self, *, wayland: bool = False) -> None:
        self._wayland = wayland

    def status(self) -> CapabilityStatus:
        if self._wayland:
            return CapabilityStatus(self.name, False, "unavailable", "Wayland restricts synthetic X11 input")
        ok = bool(shutil.which("xdotool")) or _has("pynput")
        return CapabilityStatus(self.name, ok, "xdotool/pynput", "X11 input injection")


class _LinuxA11y(AccessibilityTree):
    def status(self) -> CapabilityStatus:
        ok = _has("pyatspi") or _has("gi")
        return CapabilityStatus(self.name, ok, "AT-SPI", "stretch dependency")


class _LinuxOverlay(Overlay):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "X11 overlay not yet implemented")


class _LinuxTTS(TTS):
    def status(self) -> CapabilityStatus:
        if shutil.which("piper"):
            return CapabilityStatus(self.name, True, "piper", "offline neural TTS")
        if shutil.which("espeak-ng"):
            return CapabilityStatus(self.name, True, "espeak-ng", "offline speech synthesizer")
        return CapabilityStatus(self.name, False, "unavailable", "install espeak-ng or piper")


class _LinuxSTT(STTFallback):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "use cloud STT or install offline model")


class _LinuxNotify(Notifications):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, shutil.which("notify-send") is not None, "notify-send", "desktop notifications")


class _LinuxAutostart(Autostart):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, True, "systemd --user", SYSTEMD_USER_UNIT)


class _LinuxSecureDesktop(SecureDesktopDetector):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, False, "unavailable", "lock-screen detector not yet implemented")


def build_linux_bundle() -> PlatformBundle:
    wayland = is_wayland_session()
    notes = [f"Autostart unit: {SYSTEMD_USER_UNIT}"]
    if wayland:
        notes.append("Wayland session detected: X11 input/capture limited; prefer X11 session.")
    return PlatformBundle(
        platform_name="linux-wayland" if wayland else "linux-x11",
        wake=_LinuxWake(),
        screen_capture=_LinuxCapture(wayland=wayland),
        input_injector=_LinuxInput(wayland=wayland),
        accessibility=_LinuxA11y(),
        overlay=_LinuxOverlay(),
        tts=_LinuxTTS(),
        stt_fallback=_LinuxSTT(),
        notifications=_LinuxNotify(),
        autostart=_LinuxAutostart(),
        secure_desktop=_LinuxSecureDesktop(),
        notes=tuple(notes),
    )
