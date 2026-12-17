"""Click-through topmost Windows desktop overlay for Guide and dry-run modes."""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Any

from assistant.pc.overlay import AssistantOverlayBase, OverlayShape


class WindowsClickThroughOverlay(AssistantOverlayBase):
    """Layered WS_EX_TRANSPARENT topmost desktop overlay on Windows."""

    def __init__(self, *, ttl_s: float = 8.0) -> None:
        self.ttl_s = max(1.0, float(ttl_s))
        self._lock = threading.Lock()
        self._shapes: list[OverlayShape] = []
        self._updated_at = 0.0
        self._started = False
        self._stopped = False

    def _ensure_started(self) -> None:
        if self._started or self._stopped or sys.platform != "win32":
            return
        self._started = True
        threading.Thread(target=self._ui_loop, name="assistant-overlay", daemon=True).start()

    def _push(self, shape: OverlayShape) -> None:
        self._ensure_started()
        with self._lock:
            self._shapes = (self._shapes + [shape])[-12:]
            self._updated_at = time.monotonic()

    def point(self, x: int, y: int, label: str = "") -> None:
        self._push(OverlayShape("point", (int(x), int(y)), str(label)[:48], "#38BDF8"))

    def circle(self, x: int, y: int, radius: int, label: str = "") -> None:
        self._push(OverlayShape("circle", (int(x), int(y), max(6, int(radius))), str(label)[:48], "#22C55E"))

    def arrow(self, x1: int, y1: int, x2: int, y2: int, label: str = "") -> None:
        self._push(OverlayShape("arrow", (int(x1), int(y1), int(x2), int(y2)), str(label)[:48], "#F59E0B"))

    def highlight(self, x: int, y: int, w: int, h: int, label: str = "") -> None:
        self._push(OverlayShape("highlight", (int(x), int(y), max(6, int(w)), max(6, int(h))), str(label)[:48], "#38BDF8"))

    def clear(self) -> None:
        with self._lock:
            self._shapes.clear()
            self._updated_at = 0.0

    def stop(self) -> None:
        self._stopped = True
        self.clear()

    def _ui_loop(self) -> None:
        try:
            import tkinter as tk

            user32 = ctypes.windll.user32
            sw = max(640, int(user32.GetSystemMetrics(78) or user32.GetSystemMetrics(0) or 1920))
            sh = max(480, int(user32.GetSystemMetrics(79) or user32.GetSystemMetrics(1) or 1080))
            ox = int(user32.GetSystemMetrics(76) or 0)
            oy = int(user32.GetSystemMetrics(77) or 0)

            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            bg_key = "#010203"
            root.configure(bg=bg_key)
            try:
                root.attributes("-transparentcolor", bg_key)
            except Exception:
                pass
            root.geometry(f"{sw}x{sh}+{ox}+{oy}")
            canvas = tk.Canvas(root, width=sw, height=sh, bg=bg_key, highlightthickness=0)
            canvas.pack()
            root.withdraw()

            try:
                hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
                ex = user32.GetWindowLongW(hwnd, -20)
                user32.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20 | 0x80)
            except Exception:
                pass

            last_drawn: Any = None
            visible = False

            def _tick() -> None:
                nonlocal last_drawn, visible
                if self._stopped:
                    root.destroy()
                    return
                with self._lock:
                    shapes = list(self._shapes)
                    age = time.monotonic() - self._updated_at if self._updated_at else self.ttl_s + 1.0
                if shapes and age < self.ttl_s:
                    if not visible:
                        root.deiconify()
                        visible = True
                    sig = tuple(shapes)
                    if sig != last_drawn:
                        last_drawn = sig
                        canvas.delete("all")
                        for s in shapes:
                            _draw_shape(canvas, s, ox, oy)
                elif visible:
                    canvas.delete("all")
                    last_drawn = None
                    root.withdraw()
                    visible = False
                root.after(40, _tick)

            root.after(40, _tick)
            root.mainloop()
        except Exception:
            pass


def _draw_shape(canvas: Any, s: OverlayShape, ox: int, oy: int) -> None:
    if s.kind == "point" and len(s.coords) >= 2:
        x, y = s.coords[0] - ox, s.coords[1] - oy
        canvas.create_oval(x - 10, y - 10, x + 10, y + 10, outline=s.color, width=3)
        canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=s.color, outline="")
        if s.label:
            canvas.create_text(x + 14, y - 10, text=s.label, fill=s.color, anchor="w", font=("Segoe UI", 10, "bold"))
    elif s.kind == "circle" and len(s.coords) >= 3:
        x, y, r = s.coords[0] - ox, s.coords[1] - oy, s.coords[2]
        canvas.create_oval(x - r, y - r, x + r, y + r, outline=s.color, width=3)
        if s.label:
            canvas.create_text(x, y - r - 12, text=s.label, fill=s.color, font=("Segoe UI", 10, "bold"))
    elif s.kind == "arrow" and len(s.coords) >= 4:
        x1, y1, x2, y2 = s.coords[0] - ox, s.coords[1] - oy, s.coords[2] - ox, s.coords[3] - oy
        canvas.create_line(x1, y1, x2, y2, fill=s.color, width=4, arrow="last")
        if s.label:
            canvas.create_text(x2 + 8, y2, text=s.label, fill=s.color, anchor="w", font=("Segoe UI", 10, "bold"))
    elif s.kind == "highlight" and len(s.coords) >= 4:
        x, y, w, h = s.coords[0] - ox, s.coords[1] - oy, s.coords[2], s.coords[3]
        canvas.create_rectangle(x, y, x + w, y + h, outline=s.color, width=3)
        if s.label:
            canvas.create_text(x, y - 12, text=s.label, fill=s.color, anchor="w", font=("Segoe UI", 10, "bold"))
