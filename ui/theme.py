"""
Windows 11 Fluent Design foundation: palettes (Dark & Light), customizable accents,
8px spacing scale, typography hierarchy, and theme state management.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


SPACE_XS = 4
SPACE_SM = 8
SPACE_MD = 16
SPACE_LG = 24
SPACE_XL = 32
RADIUS = 14

ACCENT_PRESETS: dict[str, tuple[str, str, str]] = {
    # key -> (accent_fg, primary_btn, primary_hover)
    "blue": ("#60A5FA", "#2563EB", "#1D4ED8"),
    "indigo": ("#818CF8", "#4F46E5", "#4338CA"),
    "cyan": ("#22D3EE", "#0891B2", "#0E7490"),
    "emerald": ("#34D399", "#059669", "#047857"),
    "violet": ("#A78BFA", "#7C3AED", "#6D28D9"),
}


@dataclass(frozen=True)
class ThemePalette:
    name: str
    is_dark: bool
    BG: str
    SURFACE: str
    SURFACE_ALT: str
    CARD: str
    CARD_HOVER: str
    BORDER: str
    BORDER_STRONG: str
    FG: str
    MUTED: str
    SUBTLE: str
    ACCENT: str
    PRIMARY: str
    PRIMARY_HOVER: str
    PRIMARY_FG: str
    GOOD: str
    GOOD_HOVER: str
    GOOD_BG: str
    WARN: str
    WARN_BG: str
    BAD: str
    BAD_HOVER: str
    BAD_BG: str
    BAD_FG: str
    BUBBLE_IN: str
    BUBBLE_OUT: str


def build_palette(theme: str = "dark", accent: str = "blue") -> ThemePalette:
    acc, pri, pri_h = ACCENT_PRESETS.get(str(accent or "blue").lower(), ACCENT_PRESETS["blue"])
    if str(theme or "dark").lower() == "light":
        return ThemePalette(
            name="light",
            is_dark=False,
            BG="#F3F5F9",
            SURFACE="#FFFFFF",
            SURFACE_ALT="#EEF2F7",
            CARD="#FFFFFF",
            CARD_HOVER="#F1F5F9",
            BORDER="#E2E8F0",
            BORDER_STRONG="#CBD5E1",
            FG="#0F172A",
            MUTED="#475569",
            SUBTLE="#64748B",
            ACCENT=pri,
            PRIMARY=pri,
            PRIMARY_HOVER=pri_h,
            PRIMARY_FG="#FFFFFF",
            GOOD="#16A34A",
            GOOD_HOVER="#15803D",
            GOOD_BG="#DCFCE7",
            WARN="#D97706",
            WARN_BG="#FEF3C7",
            BAD="#DC2626",
            BAD_HOVER="#B91C1C",
            BAD_BG="#FEE2E2",
            BAD_FG="#B91C1C",
            BUBBLE_IN="#E2E8F0",
            BUBBLE_OUT=pri,
        )
    return ThemePalette(
        name="dark",
        is_dark=True,
        BG="#0B1120",
        SURFACE="#111827",
        SURFACE_ALT="#0F172A",
        CARD="#1E293B",
        CARD_HOVER="#263348",
        BORDER="#334155",
        BORDER_STRONG="#475569",
        FG="#F8FAFC",
        MUTED="#94A3B8",
        SUBTLE="#64748B",
        ACCENT=acc,
        PRIMARY=pri,
        PRIMARY_HOVER=pri_h,
        PRIMARY_FG="#FFFFFF",
        GOOD="#22C55E",
        GOOD_HOVER="#16A34A",
        GOOD_BG="#14532D",
        WARN="#F59E0B",
        WARN_BG="#451A03",
        BAD="#EF4444",
        BAD_HOVER="#DC2626",
        BAD_BG="#450A0A",
        BAD_FG="#FCA5A5",
        BUBBLE_IN="#1E293B",
        BUBBLE_OUT=pri,
    )


class ThemeManager:
    """Central runtime theme/typography/density provider with change subscribers."""

    def __init__(self, theme: str = "dark", accent: str = "blue", density: str = "comfortable"):
        self.theme_name = "light" if str(theme).lower() == "light" else "dark"
        self.accent_name = accent if accent in ACCENT_PRESETS else "blue"
        self.density = "compact" if str(density).lower() == "compact" else "comfortable"
        self.palette = build_palette(self.theme_name, self.accent_name)
        self._font_family: str | None = None
        self._listeners: list[Callable[[ThemePalette], None]] = []

    def resolve_font_family(self, root=None) -> str:
        if self._font_family is not None:
            return self._font_family
        if root is not None:
            try:
                from tkinter import font as tkfont

                avail = set(tkfont.families(root))
                for candidate in ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI", "Arial"):
                    if candidate in avail:
                        self._font_family = candidate
                        return candidate
            except Exception:
                pass
        self._font_family = "Segoe UI"
        return self._font_family

    def font(self, size: int = 10, bold: bool = False, mono: bool = False, root=None) -> tuple[str, int, str]:
        fam = "Consolas" if mono else self.resolve_font_family(root)
        weight = "bold" if bold else "normal"
        return (fam, int(size), weight)

    def pad(self, base: int) -> int:
        if self.density == "compact":
            return max(2, int(round(base * 0.72)))
        return int(base)

    def subscribe(self, cb: Callable[[ThemePalette], None]):
        if cb not in self._listeners:
            self._listeners.append(cb)

    def unsubscribe(self, cb: Callable[[ThemePalette], None]):
        if cb in self._listeners:
            self._listeners.remove(cb)

    def set_theme(self, theme: str | None = None, accent: str | None = None, density: str | None = None):
        if theme is not None:
            self.theme_name = "light" if str(theme).lower() == "light" else "dark"
        if accent is not None and accent in ACCENT_PRESETS:
            self.accent_name = accent
        if density is not None:
            self.density = "compact" if str(density).lower() == "compact" else "comfortable"
        self.palette = build_palette(self.theme_name, self.accent_name)
        for cb in list(self._listeners):
            try:
                cb(self.palette)
            except Exception:
                pass


theme_mgr = ThemeManager()
