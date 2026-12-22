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

ACCENT_PRESETS: dict[str, tuple[str, str, str, str, str]] = {
    # key -> (accent_fg_dark, primary_btn, primary_hover, soft_dark_bg, soft_light_bg)
    # WCAG AA verified: >= 4.5:1 for #FFFFFF on primary_btn, accent_fg_dark on soft_dark_bg,
    # and primary_hover on soft_light_bg / light card.
    "blue": ("#60A5FA", "#2563EB", "#1D4ED8", "#132347", "#E0ECFF"),
    "indigo": ("#818CF8", "#4F46E5", "#4338CA", "#1C1E4B", "#E6E7FF"),
    "cyan": ("#22D3EE", "#0E7490", "#155E75", "#0C2A36", "#DFF7FB"),
    "emerald": ("#34D399", "#047857", "#065F46", "#092920", "#DCFCE7"),
    "violet": ("#A78BFA", "#6D28D9", "#5B21B6", "#231A45", "#EFE9FF"),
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
    ACCENT_SOFT: str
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
    acc, pri, pri_h, soft_d, soft_l = ACCENT_PRESETS.get(str(accent or "blue").lower(), ACCENT_PRESETS["blue"])
    if str(theme or "dark").lower() == "light":
        return ThemePalette(
            name="light",
            is_dark=False,
            BG="#F4F6F9",
            SURFACE="#FFFFFF",
            SURFACE_ALT="#ECEFF4",
            CARD="#FFFFFF",
            CARD_HOVER="#F1F5F9",
            BORDER="#E1E6EE",
            BORDER_STRONG="#C7D0DE",
            FG="#0D1117",
            MUTED="#4E5A6C",
            SUBTLE="#576274",
            ACCENT=pri_h,
            ACCENT_SOFT=soft_l,
            PRIMARY=pri,
            PRIMARY_HOVER=pri_h,
            PRIMARY_FG="#FFFFFF",
            GOOD="#047857",
            GOOD_HOVER="#065F46",
            GOOD_BG="#D1FAE5",
            WARN="#92400E",
            WARN_BG="#FEF3C7",
            BAD="#B91C1C",
            BAD_HOVER="#991B1B",
            BAD_BG="#FEE2E2",
            BAD_FG="#991B1B",
            BUBBLE_IN="#E6EBF2",
            BUBBLE_OUT=pri,
        )
    return ThemePalette(
        name="dark",
        is_dark=True,
        BG="#090B10",
        SURFACE="#0F131A",
        SURFACE_ALT="#0B0E14",
        CARD="#151A24",
        CARD_HOVER="#1C2230",
        BORDER="#232A38",
        BORDER_STRONG="#343E52",
        FG="#F3F5F8",
        MUTED="#9AA5B8",
        SUBTLE="#838FA3",
        ACCENT=acc,
        ACCENT_SOFT=soft_d,
        PRIMARY=pri,
        PRIMARY_HOVER=pri_h,
        PRIMARY_FG="#FFFFFF",
        GOOD="#10B981",
        GOOD_HOVER="#059669",
        GOOD_BG="#06281E",
        WARN="#F59E0B",
        WARN_BG="#2B1B04",
        BAD="#EF4444",
        BAD_HOVER="#DC2626",
        BAD_BG="#2D0C10",
        BAD_FG="#FECACA",
        BUBBLE_IN="#1C2230",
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

    @staticmethod
    def dpi_scale(root=None) -> float:
        """Returns display DPI scale factor relative to 96 DPI (clamped 1.0..2.5)."""
        if root is not None:
            try:
                top = root.winfo_toplevel() if hasattr(root, "winfo_toplevel") else root
                override = getattr(top, "_ui_dpi_scale", None)
                if override is not None:
                    return max(1.0, min(2.5, round(float(override), 2)))
            except Exception:
                pass
        scale = 1.0
        if root is not None:
            try:
                px_per_in = float(root.winfo_fpixels("1i"))
                if px_per_in > 0:
                    scale = px_per_in / 96.0
            except Exception:
                pass
        if scale <= 1.01:
            try:
                import ctypes
                import sys

                if sys.platform == "win32":
                    dpi = 0
                    if root is not None:
                        try:
                            dpi = int(ctypes.windll.user32.GetDpiForWindow(int(root.winfo_id())))
                        except Exception:
                            dpi = 0
                    if dpi <= 0:
                        dpi = int(ctypes.windll.user32.GetDpiForSystem())
                    if dpi > 0:
                        scale = dpi / 96.0
            except Exception:
                pass
        return max(1.0, min(2.5, round(scale, 2)))

    @classmethod
    def scaled_px(cls, base: int | float, root=None, *, scale: float | None = None) -> int:
        s = cls.dpi_scale(root) if scale is None else max(1.0, min(2.5, float(scale)))
        val = float(base)
        if val == 0:
            return 0
        sign = -1 if val < 0 else 1
        return sign * max(1, int(round(abs(val) * s)))

    def px(self, base: int | float, root=None, *, scale: float | None = None) -> int:
        return self.scaled_px(base, root=root, scale=scale)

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


def px(base: int | float, root=None, *, scale: float | None = None) -> int:
    """Canonical DPI-aware pixel helper shared across all PC UI views and dialogs."""
    return ThemeManager.scaled_px(base, root=root, scale=scale)


def sync_tk_scaling(root, *, dpi: int | None = None) -> float:
    """Synchronizes Tk's internal `tk scaling` factor (`dpi / 72.0`) with the active monitor DPI."""
    resolved_dpi = int(dpi) if dpi and int(dpi) > 0 else 0
    if resolved_dpi <= 0 and root is not None:
        try:
            import ctypes
            import sys

            if sys.platform == "win32":
                hwnd = 0
                try:
                    hwnd = int(root.winfo_id())
                except Exception:
                    hwnd = 0
                if hwnd:
                    try:
                        resolved_dpi = int(ctypes.windll.user32.GetDpiForWindow(hwnd))
                    except Exception:
                        resolved_dpi = 0
                if resolved_dpi <= 0:
                    resolved_dpi = int(ctypes.windll.user32.GetDpiForSystem())
        except Exception:
            resolved_dpi = 0
    if resolved_dpi <= 0 and root is not None:
        try:
            px_per_in = float(root.winfo_fpixels("1i"))
            if px_per_in > 0:
                resolved_dpi = int(round(px_per_in))
        except Exception:
            resolved_dpi = 0
    if resolved_dpi <= 0:
        resolved_dpi = 96

    scale = max(1.0, min(2.5, round(resolved_dpi / 96.0, 2)))
    if root is not None:
        try:
            root._ui_dpi_scale = scale
        except Exception:
            pass
        try:
            root.tk.call("tk", "scaling", float(resolved_dpi) / 72.0)
        except Exception:
            pass
    return scale


theme_mgr = ThemeManager()
