"""Phase 16.1: Windows platform adapters wrapping existing PC modules without changing behavior."""
from __future__ import annotations

import importlib.util
import sys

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


def _has(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


class _WinWake(WakeBackend):
    def status(self) -> CapabilityStatus:
        ok = _has("onnxruntime") and _has("openwakeword")
        return CapabilityStatus(self.name, ok or sys.platform == "win32", "openwakeword+sapi", "hey_onyx v3 ONNX / SAPI")


class _WinCapture(ScreenCapture):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, _has("mss"), "mss", "multi-monitor virtual screen")


class _WinInput(InputInjector):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, sys.platform == "win32", "SendInput", "tagged with AGENT_INJECTED_TAG")


class _WinA11y(AccessibilityTree):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, _has("uiautomation"), "UIA", "assistant.pc.uia")


class _WinOverlay(Overlay):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, sys.platform == "win32", "WindowsOverlay", "Win32 layered GDI click-through")


class _WinTTS(TTS):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, True, "kokoro+sapi", "Kokoro-82M worker with SAPI fallback")


class _WinSTT(STTFallback):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, sys.platform == "win32", "System.Speech", "offline SAPI fallback")


class _WinNotify(Notifications):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, sys.platform == "win32", "win32_toast", "tray notifications")


class _WinAutostart(Autostart):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, sys.platform == "win32", "HKCU_Run", "single Run registry entry")


class _WinSecureDesktop(SecureDesktopDetector):
    def status(self) -> CapabilityStatus:
        return CapabilityStatus(self.name, sys.platform == "win32", "Win32_Desktop", "refuses UAC/lock/LogonUI")


def build_windows_bundle() -> PlatformBundle:
    return PlatformBundle(
        platform_name="windows",
        wake=_WinWake(),
        screen_capture=_WinCapture(),
        input_injector=_WinInput(),
        accessibility=_WinA11y(),
        overlay=_WinOverlay(),
        tts=_WinTTS(),
        stt_fallback=_WinSTT(),
        notifications=_WinNotify(),
        autostart=_WinAutostart(),
        secure_desktop=_WinSecureDesktop(),
    )
