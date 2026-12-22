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
from ctypes import wintypes
from enum import Enum
import logging
import sys
from typing import Callable

from ui.theme import px, sync_tk_scaling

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


def get_monitor_work_area(widget) -> tuple[int, int, int, int]:
    """Returns `(left, top, right, bottom)` work area (excluding taskbar) for widget's active monitor."""
    if sys.platform == "win32" and widget is not None:
        try:
            class _MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            hwnd = 0
            try:
                if hasattr(widget, "winfo_id"):
                    top = widget.winfo_toplevel() if hasattr(widget, "winfo_toplevel") else widget
                    hwnd = int(ctypes.windll.user32.GetParent(top.winfo_id()) or top.winfo_id())
            except Exception:
                hwnd = 0
            hmon = ctypes.windll.user32.MonitorFromWindow(hwnd, 2) if hwnd else 0  # MONITOR_DEFAULTTONEAREST
            if hmon:
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    r = mi.rcWork
                    if (r.right - r.left) >= 320 and (r.bottom - r.top) >= 240:
                        return int(r.left), int(r.top), int(r.right), int(r.bottom)
        except Exception:
            pass
    try:
        sw = max(480, int(widget.winfo_screenwidth()))
        sh = max(380, int(widget.winfo_screenheight()))
    except Exception:
        sw, sh = 1280, 800
    return 0, 0, sw, sh


def auto_size_dialog(
    dlg,
    parent=None,
    *,
    min_w: int = 340,
    min_h: int = 160,
    max_frac: float = 0.90,
    resizable: bool = True,
    bind_esc: bool = True,
    on_cancel: Callable[[], None] | None = None,
) -> tuple[int, int, int, int]:
    """Sizes a Toplevel from its content, clamps to the monitor's work area, centers on parent, and binds Esc."""
    if bind_esc:
        def _esc(_e=None):
            if on_cancel is not None:
                on_cancel()
            else:
                try:
                    dlg.destroy()
                except Exception:
                    pass

        try:
            dlg.bind("<Escape>", _esc, add="+")
        except Exception:
            pass

    ref = parent if parent is not None else dlg
    try:
        dlg.update_idletasks()
    except Exception:
        pass

    wl, wt, wr, wb = get_monitor_work_area(ref)
    work_w = max(320, wr - wl)
    work_h = max(240, wb - wt)
    s_min_w = min(px(min_w, dlg), max(240, work_w - 24))
    s_min_h = min(px(min_h, dlg), max(140, work_h - 32))
    max_w = max(s_min_w, int(work_w * max(0.3, min(0.98, float(max_frac)))))
    max_h = max(s_min_h, int(work_h * max(0.3, min(0.98, float(max_frac)))))

    try:
        dlg.minsize(s_min_w, s_min_h)
        dlg.resizable(bool(resizable), bool(resizable))
    except Exception:
        pass

    try:
        req_w = int(dlg.winfo_reqwidth())
        req_h = int(dlg.winfo_reqheight())
    except Exception:
        req_w, req_h = s_min_w, s_min_h

    w = max(s_min_w, min(req_w, max_w))
    h = max(s_min_h, min(req_h, max_h))

    nx = wl + max(0, (work_w - w) // 2)
    ny = wt + max(0, (work_h - h) // 2)
    if parent is not None:
        try:
            pw = int(parent.winfo_width())
            ph = int(parent.winfo_height())
            if pw > 1 and ph > 1:
                cx = int(parent.winfo_rootx()) + (pw - w) // 2
                cy = int(parent.winfo_rooty()) + (ph - h) // 2
                nx = max(wl + 8, min(cx, wr - w - 8))
                ny = max(wt + 8, min(cy, wb - h - 8))
        except Exception:
            pass

    try:
        dlg.geometry(f"{w}x{h}+{nx}+{ny}")
    except Exception:
        pass
    return w, h, nx, ny


_WM_DPICHANGED = 0x02E0
_GWLP_WNDPROC = -4


def install_dpi_change_handler(
    root,
    on_dpi_changed: Callable[[float, tuple[int, int, int, int] | None], None],
) -> bool:
    """Hooks Windows WM_DPICHANGED (0x02E0) on a Tk toplevel so monitor DPI moves rescale cleanly."""
    if sys.platform != "win32" or root is None:
        return False
    try:
        root.update_idletasks()
        hwnd = int(ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id())
        if not hwnd:
            return False

        user32 = ctypes.windll.user32
        is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
        if is_64:
            LRESULT = ctypes.c_int64
            WPARAM = ctypes.c_uint64
            LPARAM = ctypes.c_int64
            get_wndproc = user32.GetWindowLongPtrW
            set_wndproc = user32.SetWindowLongPtrW
        else:
            LRESULT = ctypes.c_long
            WPARAM = ctypes.c_uint32
            LPARAM = ctypes.c_long
            get_wndproc = user32.GetWindowLongW
            set_wndproc = user32.SetWindowLongW

        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)
        call_wndproc = user32.CallWindowProcW
        call_wndproc.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        call_wndproc.restype = LRESULT
        get_wndproc.argtypes = [wintypes.HWND, ctypes.c_int]
        get_wndproc.restype = ctypes.c_void_p
        set_wndproc.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        set_wndproc.restype = ctypes.c_void_p

        old_proc = get_wndproc(hwnd, _GWLP_WNDPROC)
        if not old_proc:
            return False

        def _wnd_proc(h, msg, wp, lp):
            if msg == _WM_DPICHANGED:
                new_dpi = int(wp & 0xFFFF)
                suggested = None
                if lp:
                    try:
                        r = ctypes.cast(ctypes.c_void_p(lp), ctypes.POINTER(wintypes.RECT)).contents
                        suggested = (int(r.left), int(r.top), int(r.right), int(r.bottom))
                    except Exception:
                        suggested = None
                try:
                    scale = sync_tk_scaling(root, dpi=new_dpi)
                    root.after(0, lambda s=scale, b=suggested: on_dpi_changed(s, b))
                except Exception:
                    pass
                return 0
            return call_wndproc(old_proc, h, msg, wp, lp)

        cb = WNDPROC(_wnd_proc)
        set_wndproc(hwnd, _GWLP_WNDPROC, ctypes.cast(cb, ctypes.c_void_p))
        root._dpi_wndproc_ref = (cb, old_proc, hwnd)

        def _unhook(ev=None):
            if ev is not None and getattr(ev, "widget", None) is not root:
                return
            ref = getattr(root, "_dpi_wndproc_ref", None)
            if ref:
                try:
                    set_wndproc(ref[2], _GWLP_WNDPROC, ref[1])
                except Exception:
                    pass
                root._dpi_wndproc_ref = None

        root.bind("<Destroy>", _unhook, add="+")
        return True
    except Exception:
        return False


def clamp_bounds_to_screen(
    root,
    w: int,
    h: int,
    x: int | None = None,
    y: int | None = None,
    min_w: int = 480,
    min_h: int = 380,
) -> tuple[int, int, int, int]:
    """Clamp saved geometry safely within active display work area."""
    wl, wt, wr, wb = get_monitor_work_area(root)
    sw = max(480, wr - wl)
    sh = max(380, wb - wt)

    w = max(min_w, min(int(w or 1140), max(min_w, sw - 24)))
    h = max(min_h, min(int(h or 740), max(min_h, sh - 24)))

    if x is None or y is None:
        nx = wl + max(0, (sw - w) // 2)
        ny = wt + max(0, (sh - h) // 2)
    else:
        nx = max(wl - 16, min(int(x), max(wl, wr - 120)))
        ny = max(wt, min(int(y), max(wt, wb - 90)))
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
        min_w: int = 480,
        min_h: int = 380,
    ):
        self.root = root
        self.remember_geometry = bool(remember_geometry)
        self.close_to_tray = bool(close_to_tray)
        self.minimize_to_tray = bool(minimize_to_tray)
        self._on_save_bounds = on_save_bounds
        self._on_state_changed = on_state_changed
        self._on_close_exit = on_close_exit
        self._min_w = int(min_w)
        self._min_h = int(min_h)

        bounds = dict(initial_bounds or {})
        sw, sh = self._screen_size()
        def_w = min(px(1140, root), max(self._min_w, int(sw * 0.80)))
        def_h = min(px(740, root), max(self._min_h, int(sh * 0.82)))
        w, h, x, y = clamp_bounds_to_screen(
            root,
            bounds.get("w") or def_w,
            bounds.get("h") or def_h,
            bounds.get("x"),
            bounds.get("y"),
            min_w=self._min_w,
            min_h=self._min_h,
        )
        self._normal_bounds = {"w": w, "h": h, "x": x, "y": y}
        self._was_maximized = bool(bounds.get("maximized", False))
        self.state = WindowState.MAXIMIZED if self._was_maximized else WindowState.VISIBLE
        self._suppress_map_events = False
        self._save_after_id = None

        self.root.resizable(True, True)
        self.root.minsize(self._min_w, self._min_h)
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

    def update_minsize(self, min_w: int, min_h: int) -> None:
        self._min_w = int(min_w)
        self._min_h = int(min_h)
        try:
            self.root.minsize(self._min_w, self._min_h)
        except Exception:
            pass

    def _screen_size(self) -> tuple[int, int]:
        wl, wt, wr, wb = get_monitor_work_area(self.root)
        return max(480, wr - wl), max(380, wb - wt)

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
                        min_w=self._min_w,
                        min_h=self._min_h,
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
