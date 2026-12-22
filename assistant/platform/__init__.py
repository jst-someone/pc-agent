"""Phase 16: Platform factory selecting Windows, macOS, or Linux bundle by sys.platform."""
from __future__ import annotations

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
    unavailable_result,
)


def get_platform_bundle(platform_name: str | None = None) -> PlatformBundle:
    plat = (platform_name or sys.platform).lower()
    if plat.startswith("win"):
        from assistant.platform.windows import build_windows_bundle

        return build_windows_bundle()
    if plat.startswith("darwin") or plat.startswith("mac"):
        from assistant.platform.macos import build_macos_bundle

        return build_macos_bundle()
    if plat.startswith("linux"):
        from assistant.platform.linux import build_linux_bundle

        return build_linux_bundle()
    return PlatformBundle(
        platform_name=plat or "unknown",
        wake=WakeBackend(),
        screen_capture=ScreenCapture(),
        input_injector=InputInjector(),
        accessibility=AccessibilityTree(),
        overlay=Overlay(),
        tts=TTS(),
        stt_fallback=STTFallback(),
        notifications=Notifications(),
        autostart=Autostart(),
        secure_desktop=SecureDesktopDetector(),
        notes=("Unsupported platform: all capabilities safely report 'unavailable'.",),
    )


__all__ = [
    "AccessibilityTree",
    "Autostart",
    "CapabilityStatus",
    "InputInjector",
    "Notifications",
    "Overlay",
    "PlatformBundle",
    "ScreenCapture",
    "SecureDesktopDetector",
    "STTFallback",
    "TTS",
    "WakeBackend",
    "get_platform_bundle",
    "unavailable_result",
]
