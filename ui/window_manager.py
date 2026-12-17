"""
Native Windows desktop window lifecycle & state manager.

Strictly separates:
- Minimize (-) -> native Windows taskbar iconified state (unless user explicitly opts into minimize_to_tray)
- Maximize / Restore -> preserves exact window bounds & zoomed state
- Close (X) -> hides to system tray cleanly (withdraw) without touching background sessions
- Restore from Tray / Re-launch -> raises existing instance cleanly to remembered size, monitor position & page
"""
from __future__ import annotations

import ctypes
from enum import Enum
import logging
import sys
from typing import Callable

log = logging.getLogger("window_manager")


class WindowState(str, Enum):
    VISIBLE = "visible"
    MINIMIZED = "minimized"
    HIDDEN_TO_TRAY = "hidden_to_tray"
    MAXIMIZED = "maximized"


def apply_dwm_chrome(root, dark: bool = True):
    """Apply native Windows 11 dark/light titlebar & rounded corners without replacing OS chrome."""
    if sys.platform != "win32":
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        dwmapi = ctypes.windll.dwmapi
        val = ctypes.c_int(1 if dark else 0)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win11 / Win10 20H1+), fallback 19
        for attr in (20, 19):
            res = dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val))
            if res == 0:
                break
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33 -> DWMWCP_ROUND = 2
        corner = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
    except Exception:
        pass


def clamp_bounds_to_screen(
    root,
    w: int,
    h: int,
    x: int | None = None,
    y: int | None = None,
    min_w: int = 480,
    min_h: int = 380,
) -> tuple[int, int, int, int]:
    """Clamp saved geometry safely within active display bounds."""
    try:
        sw = max(480, int(root.winfo_screenwidth()))
        sh = max(380, int(root.winfo_screenheight()))
    except Exception:
        sw, sh = 1280, 800

    w = max(min_w, min(int(w or 1140), max(min_w, sw - 24)))
    h = max(min_h, min(int(h or 740), max(min_h, sh - 48)))

    if x is None or y is None:
        nx = max(0, (sw - w) // 2)
        ny = max(0, (sh - h) // 2)
    else:
        nx = max(-16, min(int(x), max(0, sw - 120)))
        ny = max(0, min(int(y), max(0, sh - 90)))
    return w, h, nx, ny


class WindowManager:
    """Manages native Tkinter/Windows window states, geometry persistence, and tray transitions."""

    def __init__(
        self,
        root,
        *,
        remember_geometry: bool = True,
        close_to_tray: bool = True,
        minimize_to_tray: bool = False,
        initial_bounds: dict | None = None,
        on_save_bounds: Callable[[dict], None] | None = None,
        on_state_changed: Callable[[WindowState], None] | None = None,
        on_close_exit: Callable[[], None] | None = None,
    ):
        self.root = root
        self.remember_geometry = bool(remember_geometry)
        self.close_to_tray = bool(close_to_tray)
        self.minimize_to_tray = bool(minimize_to_tray)
        self._on_save_bounds = on_save_bounds
        self._on_state_changed = on_state_changed
        self._on_close_exit = on_close_exit

        bounds = dict(initial_bounds or {})
        sw, sh = self._screen_size()
        def_w = min(1140, max(760, int(sw * 0.80)))
        def_h = min(740, max(540, int(sh * 0.82)))
        w, h, x, y = clamp_bounds_to_screen(
            root,
            bounds.get("w") or def_w,
            bounds.get("h") or def_h,
            bounds.get("x"),
            bounds.get("y"),
        )
        self._normal_bounds = {"w": w, "h": h, "x": x, "y": y}
        self._was_maximized = bool(bounds.get("maximized", False))
        self.state = WindowState.MAXIMIZED if self._was_maximized else WindowState.VISIBLE
        self._suppress_map_events = False
        self._save_after_id = None

        self.root.resizable(True, True)
        self.root.minsize(480, 380)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        if self._was_maximized:
            try:
                self.root.state("zoomed")
            except Exception:
                pass

        self.root.protocol("WM_DELETE_WINDOW", self.handle_close_request)
        self.root.bind("<Configure>", self._on_configure, add="+")
        self.root.bind("<Unmap>", self._on_unmap, add="+")
        self.root.bind("<Map>", self._on_map, add="+")

    def _screen_size(self) -> tuple[int, int]:
        try:
            return int(self.root.winfo_screenwidth()), int(self.root.winfo_screenheight())
        except Exception:
            return 1280, 800

    def is_ui_active(self) -> bool:
        """True only while user can see the window (pauses unnecessary UI repaints while minimized/in tray)."""
        return self.state in (WindowState.VISIBLE, WindowState.MAXIMIZED)

    def update_preferences(
        self,
        *,
        remember_geometry: bool | None = None,
        close_to_tray: bool | None = None,
        minimize_to_tray: bool | None = None,
    ):
        if remember_geometry is not None:
            self.remember_geometry = bool(remember_geometry)
        if close_to_tray is not None:
            self.close_to_tray = bool(close_to_tray)
        if minimize_to_tray is not None:
            self.minimize_to_tray = bool(minimize_to_tray)

    def current_bounds_payload(self) -> dict:
        return {
            "w": int(self._normal_bounds["w"]),
            "h": int(self._normal_bounds["h"]),
            "x": int(self._normal_bounds["x"]),
            "y": int(self._normal_bounds["y"]),
            "maximized": bool(self._was_maximized),
        }

    def _emit_state(self, new_state: WindowState):
        if self.state != new_state:
            self.state = new_state
            if self._on_state_changed is not None:
                try:
                    self._on_state_changed(new_state)
                except Exception:
                    pass

    def _schedule_save_bounds(self):
        if not self.remember_geometry or self._on_save_bounds is None:
            return
        if self._save_after_id is not None:
            try:
                self.root.after_cancel(self._save_after_id)
            except Exception:
                pass
        self._save_after_id = self.root.after(450, self._flush_bounds)

    def _flush_bounds(self):
        self._save_after_id = None
        if self._on_save_bounds is not None and self.remember_geometry:
            try:
                self._on_save_bounds(self.current_bounds_payload())
            except Exception:
                pass

    def handle_close_request(self):
        """Close button (X) hides cleanly to tray when enabled; never confused with Minimize."""
        self._flush_bounds()
        if self.close_to_tray:
            self.hide_to_tray()
        elif self._on_close_exit is not None:
            self._on_close_exit()
        else:
            self.hide_to_tray()

    def hide_to_tray(self):
        if self.state == WindowState.HIDDEN_TO_TRAY:
            return
        self._suppress_map_events = True
        try:
            self.root.withdraw()
            self._emit_state(WindowState.HIDDEN_TO_TRAY)
        finally:
            self._suppress_map_events = False

    def minimize(self):
        """Minimize natively to taskbar, or to tray if user opted into minimize_to_tray."""
        if self.minimize_to_tray:
            self.hide_to_tray()
            return
        try:
            self.root.iconify()
            self._emit_state(WindowState.MINIMIZED)
        except Exception:
            pass

    def restore(self, bring_to_front: bool = True):
        """Restore seamlessly from tray or taskbar preserving size, position & maximized state."""
        self._suppress_map_events = True
        try:
            was_tray = self.state == WindowState.HIDDEN_TO_TRAY
            try:
                wm_st = self.root.wm_state()
            except Exception:
                wm_st = "normal"

            if was_tray or wm_st in ("withdrawn", "iconic"):
                self.root.deiconify()
                if self._was_maximized:
                    try:
                        self.root.state("zoomed")
                    except Exception:
                        pass
                else:
                    w, h, x, y = clamp_bounds_to_screen(
                        self.root,
                        self._normal_bounds["w"],
                        self._normal_bounds["h"],
                        self._normal_bounds["x"],
                        self._normal_bounds["y"],
                    )
                    self.root.state("normal")
                    self.root.geometry(f"{w}x{h}+{x}+{y}")
            if bring_to_front:
                self.root.lift()
                try:
                    self.root.attributes("-topmost", True)
                    self.root.after(80, lambda: self.root.attributes("-topmost", False))
                except Exception:
                    pass
                if sys.platform == "win32":
                    try:
                        ctypes.windll.user32.SetForegroundWindow(int(self.root.winfo_id()))
                    except Exception:
                        pass
                try:
                    self.root.focus_set()
                except Exception:
                    pass
            self._emit_state(WindowState.MAXIMIZED if self._was_maximized else WindowState.VISIBLE)
        finally:
            self._suppress_map_events = False

    def _on_configure(self, event):
        if event.widget is not self.root or self._suppress_map_events:
            return
        try:
            wm_st = self.root.wm_state()
        except Exception:
            return
        if wm_st == "iconic":
            self._emit_state(WindowState.MINIMIZED)
            return
        if wm_st == "withdrawn":
            return
        is_max = wm_st == "zoomed"
        self._was_maximized = is_max
        self._emit_state(WindowState.MAXIMIZED if is_max else WindowState.VISIBLE)
        if not is_max and event.width >= 300 and event.height >= 240:
            self._normal_bounds = {
                "w": int(event.width),
                "h": int(event.height),
                "x": int(self.root.winfo_x()),
                "y": int(self.root.winfo_y()),
            }
        self._schedule_save_bounds()

    def _on_unmap(self, event):
        if event.widget is not self.root or self._suppress_map_events:
            return
        try:
            wm_st = self.root.wm_state()
        except Exception:
            return
        if wm_st == "iconic":
            if self.minimize_to_tray:
                self.root.after(10, self.hide_to_tray)
            else:
                self._emit_state(WindowState.MINIMIZED)
        elif wm_st == "withdrawn":
            self._emit_state(WindowState.HIDDEN_TO_TRAY)

    def _on_map(self, event):
        if event.widget is not self.root or self._suppress_map_events:
            return
        try:
            wm_st = self.root.wm_state()
        except Exception:
            return
        if wm_st == "zoomed":
            self._was_maximized = True
            self._emit_state(WindowState.MAXIMIZED)
        elif wm_st == "normal":
            self._was_maximized = False
            self._emit_state(WindowState.VISIBLE)

    def cleanup(self):
        if self._save_after_id is not None:
            try:
                self.root.after_cancel(self._save_after_id)
            except Exception:
                pass
            self._save_after_id = None
        self._flush_bounds()
