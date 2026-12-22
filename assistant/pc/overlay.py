"""Platform-neutral overlay interface, FakeOverlay, and pure Win32 click-through overlay (Tkinter-free)."""
from __future__ import annotations

from abc import ABC, abstractmethod
import ctypes
from dataclasses import dataclass
import math
import sys
import threading
import time
from typing import Iterable


@dataclass(frozen=True)
class OverlayShape:
    kind: str  # "point" | "circle" | "arrow" | "highlight" | "cursor" | "underline" | "text_bubble" | "badge" | "path"
    coords: tuple[int, ...]
    label: str = ""
    color: str = "#38BDF8"


def _normalize_rect(rect: object) -> tuple[int, int, int, int] | None:
    if isinstance(rect, dict):
        l = int(rect.get("x", 0))
        t = int(rect.get("y", 0))
        w = int(rect.get("w", 0))
        h = int(rect.get("h", 0))
        r, b = l + w, t + h
    elif isinstance(rect, (tuple, list)) and len(rect) == 4:
        l, t, r, b = (int(v) for v in rect)
    else:
        return None
    if r <= l or b <= t:
        return None
    return (l, t, r, b)


def _rects_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _shape_bbox(shape: OverlayShape) -> tuple[int, int, int, int] | None:
    c = shape.coords
    if shape.kind == "point" and len(c) >= 2:
        x, y = c[0], c[1]
        return (x - 16, y - 16, x + 16, y + 16)
    if shape.kind == "circle" and len(c) >= 3:
        x, y, r = c[0], c[1], max(4, c[2])
        return (x - r, y - r, x + r, y + r)
    if shape.kind == "arrow" and len(c) >= 4:
        return (min(c[0], c[2]) - 4, min(c[1], c[3]) - 4, max(c[0], c[2]) + 4, max(c[1], c[3]) + 4)
    if shape.kind == "highlight" and len(c) >= 4:
        x, y, w, h = c[0], c[1], max(4, c[2]), max(4, c[3])
        return (x, y, x + w, y + h)
    if shape.kind == "cursor" and len(c) >= 2:
        x, y = c[0], c[1]
        return (x - 4, y - 4, x + 20, y + 24)
    if shape.kind == "underline" and len(c) >= 3:
        x, y, w = c[0], c[1], max(8, c[2])
        return (x, y - 4, x + w, y + 6)
    if shape.kind == "text_bubble" and len(c) >= 2:
        x, y = c[0], c[1]
        est_w = max(80, min(320, len(shape.label) * 9 + 20))
        return (x, y, x + est_w, y + 34)
    if shape.kind == "badge" and len(c) >= 3:
        x, y = c[0], c[1]
        return (x - 16, y - 16, x + 16, y + 16)
    if shape.kind == "path" and len(c) >= 4:
        xs = c[0::2]
        ys = c[1::2]
        return (min(xs) - 4, min(ys) - 4, max(xs) + 4, max(ys) + 4)
    return None


class AssistantOverlayBase(ABC):
    """Abstract non-blocking Guide/dry-run overlay surface with password-field exclusion."""

    def __init__(self) -> None:
        self._excluded_lock = threading.Lock()
        self._excluded_rects: list[tuple[int, int, int, int]] = []

    def set_excluded_rects(self, rects: Iterable[object]) -> None:
        cleaned: list[tuple[int, int, int, int]] = []
        for raw in rects:
            norm = _normalize_rect(raw)
            if norm is not None:
                cleaned.append(norm)
        with self._excluded_lock:
            self._excluded_rects = cleaned

    def _is_shape_excluded(self, shape: OverlayShape) -> bool:
        bbox = _shape_bbox(shape)
        if bbox is None:
            return False
        with self._excluded_lock:
            rects = list(self._excluded_rects)
        return any(_rects_intersect(bbox, ex) for ex in rects)

    def clear_after(self, delay_s: float) -> None:
        """Schedules an automatic clear after delay_s (default clears synchronously if <= 0)."""
        if delay_s <= 0:
            self.clear()

    @abstractmethod
    def point(self, x: int, y: int, label: str = "") -> None:
        """Draws a visible pointer marker with optional short label."""

    @abstractmethod
    def circle(self, x: int, y: int, radius: int, label: str = "") -> None:
        """Draws a circle callout around screen coordinates."""

    @abstractmethod
    def arrow(self, x1: int, y1: int, x2: int, y2: int, label: str = "") -> None:
        """Draws a directional arrow between two screen coordinates."""

    @abstractmethod
    def highlight(self, x: int, y: int, w: int, h: int, label: str = "") -> None:
        """Draws a bounding highlight rectangle."""

    def cursor(self, x: int, y: int, label: str = "") -> None:
        """Draws the assistant cursor glyph at `(x, y)` (default no-op for legacy subclasses)."""

    def underline(self, x: int, y: int, width: int, label: str = "") -> None:
        """Draws an underline callout starting at `(x, y)`."""

    def text_bubble(self, x: int, y: int, text: str, color: str = "#38BDF8") -> None:
        """Draws a floating text bubble callout at `(x, y)`."""

    def badge(self, x: int, y: int, number: int, label: str = "") -> None:
        """Draws a numbered circular step badge at `(x, y)`."""

    def path(self, points: Iterable[tuple[int, int]], label: str = "") -> None:
        """Draws a polyline connecting screen coordinates."""

    def move_cursor_smooth(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        *,
        speed: float = 1.0,
        steps: int = 8,
        sleep_fn=time.sleep,
    ) -> list[tuple[int, int]]:
        """Animates the assistant cursor from `(x1, y1)` to `(x2, y2)` before acting."""
        clamped_speed = max(0.25, min(3.0, float(speed)))
        total_steps = max(1, int(steps))
        step_delay = 0.025 / clamped_speed
        visited: list[tuple[int, int]] = []
        for i in range(1, total_steps + 1):
            t = i / total_steps
            cx = int(round(x1 + (x2 - x1) * t))
            cy = int(round(y1 + (y2 - y1) * t))
            self.cursor(cx, cy)
            visited.append((cx, cy))
            if i < total_steps and step_delay > 0 and sleep_fn is not None:
                sleep_fn(step_delay)
        return visited

    @abstractmethod
    def clear(self) -> None:
        """Removes all active overlay annotations."""

    @abstractmethod
    def stop(self) -> None:
        """Releases overlay window resources cleanly."""


class FakeOverlay(AssistantOverlayBase):
    """In-memory overlay recording shapes drawn by Guide/dry-run modes for automated tests."""

    def __init__(self) -> None:
        super().__init__()
        self.shapes: list[OverlayShape] = []
        self.clear_count = 0

    def _record(self, shape: OverlayShape) -> None:
        if self._is_shape_excluded(shape):
            return
        self.shapes.append(shape)

    def point(self, x: int, y: int, label: str = "") -> None:
        self._record(OverlayShape(kind="point", coords=(int(x), int(y)), label=str(label)))

    def circle(self, x: int, y: int, radius: int, label: str = "") -> None:
        self._record(OverlayShape(kind="circle", coords=(int(x), int(y), max(4, int(radius))), label=str(label)))

    def arrow(self, x1: int, y1: int, x2: int, y2: int, label: str = "") -> None:
        self._record(OverlayShape(kind="arrow", coords=(int(x1), int(y1), int(x2), int(y2)), label=str(label)))

    def highlight(self, x: int, y: int, w: int, h: int, label: str = "") -> None:
        self._record(OverlayShape(kind="highlight", coords=(int(x), int(y), max(4, int(w)), max(4, int(h))), label=str(label)))

    def cursor(self, x: int, y: int, label: str = "") -> None:
        self._record(OverlayShape(kind="cursor", coords=(int(x), int(y)), label=str(label), color="#A855F7"))

    def underline(self, x: int, y: int, width: int, label: str = "") -> None:
        self._record(OverlayShape(kind="underline", coords=(int(x), int(y), max(8, int(width))), label=str(label), color="#38BDF8"))

    def text_bubble(self, x: int, y: int, text: str, color: str = "#38BDF8") -> None:
        self._record(OverlayShape(kind="text_bubble", coords=(int(x), int(y)), label=str(text)[:80], color=color))

    def badge(self, x: int, y: int, number: int, label: str = "") -> None:
        self._record(OverlayShape(kind="badge", coords=(int(x), int(y), int(number)), label=str(label)[:48], color="#F59E0B"))

    def path(self, points: Iterable[tuple[int, int]], label: str = "") -> None:
        flat: list[int] = []
        for px, py in points:
            flat.extend((int(px), int(py)))
        if len(flat) >= 4:
            self._record(OverlayShape(kind="path", coords=tuple(flat), label=str(label)[:48], color="#22C55E"))

    def clear(self) -> None:
        self.shapes.clear()
        self.clear_count += 1

    def stop(self) -> None:
        self.clear()


def _hex_to_colorref(color: str) -> int:
    s = (color or "#38BDF8").strip().lstrip("#")
    if len(s) != 6:
        return 0x00F8BD38
    try:
        r = int(s[0:2], 16)
        g = int(s[2:4], 16)
        b = int(s[4:6], 16)
        return r | (g << 8) | (b << 16)
    except ValueError:
        return 0x00F8BD38


class WindowsOverlay(AssistantOverlayBase):
    """Always-on-top borderless click-through Win32 GDI overlay (WS_EX_LAYERED | WS_EX_TRANSPARENT)."""

    _KEY_BG = 0x00030201  # COLORREF(R=1, G=2, B=3) keyed transparent
    _WM_REFRESH = 0x8001  # WM_APP + 1
    _WM_QUIT_OVERLAY = 0x8002  # WM_APP + 2

    def __init__(self, *, ttl_s: float = 8.0) -> None:
        super().__init__()
        self.ttl_s = max(1.0, float(ttl_s))
        self._lock = threading.Lock()
        self._shapes: list[OverlayShape] = []
        self._updated_at = 0.0
        self._expire_at = 0.0
        self._started = False
        self._stopped = False
        self._hwnd: int = 0
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None

    def _ensure_started(self) -> None:
        if self._started or self._stopped or sys.platform != "win32":
            return
        self._started = True
        self._thread = threading.Thread(target=self._win32_loop, name="assistant-win32-overlay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.0)

    def _notify_window(self, msg: int = _WM_REFRESH) -> None:
        hwnd = self._hwnd
        if hwnd and sys.platform == "win32":
            try:
                ctypes.windll.user32.PostMessageW(ctypes.c_void_p(hwnd), msg, 0, 0)
            except Exception:
                pass

    def _push(self, shape: OverlayShape) -> None:
        if self._is_shape_excluded(shape):
            return
        self._ensure_started()
        now = time.monotonic()
        with self._lock:
            self._shapes = (self._shapes + [shape])[-12:]
            self._updated_at = now
            self._expire_at = now + self.ttl_s
        self._notify_window(self._WM_REFRESH)

    def point(self, x: int, y: int, label: str = "") -> None:
        self._push(OverlayShape("point", (int(x), int(y)), str(label)[:48], "#38BDF8"))

    def circle(self, x: int, y: int, radius: int, label: str = "") -> None:
        self._push(OverlayShape("circle", (int(x), int(y), max(6, int(radius))), str(label)[:48], "#22C55E"))

    def arrow(self, x1: int, y1: int, x2: int, y2: int, label: str = "") -> None:
        self._push(OverlayShape("arrow", (int(x1), int(y1), int(x2), int(y2)), str(label)[:48], "#F59E0B"))

    def highlight(self, x: int, y: int, w: int, h: int, label: str = "") -> None:
        self._push(OverlayShape("highlight", (int(x), int(y), max(6, int(w)), max(6, int(h))), str(label)[:48], "#38BDF8"))

    def cursor(self, x: int, y: int, label: str = "") -> None:
        shape = OverlayShape("cursor", (int(x), int(y)), str(label)[:32], "#A855F7")
        if self._is_shape_excluded(shape):
            return
        self._ensure_started()
        now = time.monotonic()
        with self._lock:
            # Keep at most one live cursor glyph so animations do not flood shapes
            self._shapes = [s for s in self._shapes if s.kind != "cursor"] + [shape]
            self._updated_at = now
            self._expire_at = now + self.ttl_s
        self._notify_window(self._WM_REFRESH)

    def underline(self, x: int, y: int, width: int, label: str = "") -> None:
        self._push(OverlayShape("underline", (int(x), int(y), max(8, int(width))), str(label)[:48], "#38BDF8"))

    def text_bubble(self, x: int, y: int, text: str, color: str = "#38BDF8") -> None:
        self._push(OverlayShape("text_bubble", (int(x), int(y)), str(text)[:80], color))

    def badge(self, x: int, y: int, number: int, label: str = "") -> None:
        self._push(OverlayShape("badge", (int(x), int(y), int(number)), str(label)[:48], "#F59E0B"))

    def path(self, points: Iterable[tuple[int, int]], label: str = "") -> None:
        flat: list[int] = []
        for px, py in points:
            flat.extend((int(px), int(py)))
        if len(flat) >= 4:
            self._push(OverlayShape("path", tuple(flat), str(label)[:48], "#22C55E"))

    def clear_after(self, delay_s: float) -> None:
        if delay_s <= 0:
            self.clear()
            return
        now = time.monotonic()
        with self._lock:
            if not self._shapes:
                return
            self._expire_at = min(self._expire_at or (now + delay_s), now + float(delay_s))
        self._notify_window(self._WM_REFRESH)

    def clear(self) -> None:
        with self._lock:
            self._shapes.clear()
            self._updated_at = 0.0
            self._expire_at = 0.0
        self._notify_window(self._WM_REFRESH)

    def stop(self) -> None:
        self._stopped = True
        self.clear()
        self._notify_window(self._WM_QUIT_OVERLAY)

    def active_shapes(self) -> list[OverlayShape]:
        now = time.monotonic()
        with self._lock:
            if not self._shapes or (self._expire_at and now >= self._expire_at):
                return []
            return list(self._shapes)

    def _win32_loop(self) -> None:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32

        WS_POPUP = 0x80000000
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_LAYERED = 0x00080000
        WS_EX_NOACTIVATE = 0x08000000
        LWA_COLORKEY = 0x00000001
        SW_HIDE = 0
        SW_SHOWNOACTIVATE = 4
        HWND_TOPMOST = ctypes.c_void_p(-1)
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        WM_DESTROY = 0x0002
        WM_PAINT = 0x000F
        WM_TIMER = 0x0113
        WM_NCHITTEST = 0x0084
        HTTRANSPARENT = -1
        NULL_BRUSH = 5
        TRANSPARENT_BK = 1
        OPAQUE_BK = 2
        PS_SOLID = 0

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HICON),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32),
            ]

        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t

        vx = int(user32.GetSystemMetrics(76) or 0)
        vy = int(user32.GetSystemMetrics(77) or 0)
        vw = max(640, int(user32.GetSystemMetrics(78) or user32.GetSystemMetrics(0) or 1920))
        vh = max(480, int(user32.GetSystemMetrics(79) or user32.GetSystemMetrics(1) or 1080))
        hinst = kernel32.GetModuleHandleW(None)
        visible = False

        font = gdi32.CreateFontW(
            -16, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI"
        )
        key_brush = gdi32.CreateSolidBrush(self._KEY_BG)
        pill_brush = gdi32.CreateSolidBrush(0x00241B14)
        hollow_brush = gdi32.GetStockObject(NULL_BRUSH)

        def _draw_label(hdc, x: int, y: int, text: str, fg_color: int) -> None:
            if not text:
                return
            sx = max(8, min(vw - 220, x))
            sy = max(8, min(vh - 30, y))
            old_f = gdi32.SelectObject(hdc, font)
            sz = wintypes.SIZE()
            gdi32.GetTextExtentPoint32W(hdc, text, len(text), ctypes.byref(sz))
            pad_x, pad_y = 8, 4
            rect = wintypes.RECT(sx, sy, sx + sz.cx + pad_x * 2, sy + sz.cy + pad_y * 2)
            pen = gdi32.CreatePen(PS_SOLID, 1, fg_color)
            old_p = gdi32.SelectObject(hdc, pen)
            old_b = gdi32.SelectObject(hdc, pill_brush)
            gdi32.RoundRect(hdc, rect.left, rect.top, rect.right, rect.bottom, 8, 8)
            gdi32.SetBkMode(hdc, TRANSPARENT_BK)
            gdi32.SetTextColor(hdc, 0x00FFFFFF)
            gdi32.TextOutW(hdc, rect.left + pad_x, rect.top + pad_y, text, len(text))
            gdi32.SelectObject(hdc, old_b)
            gdi32.SelectObject(hdc, old_p)
            gdi32.SelectObject(hdc, old_f)
            gdi32.DeleteObject(pen)

        def _paint_shapes(hwnd) -> None:
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            try:
                rc = wintypes.RECT(0, 0, vw, vh)
                user32.FillRect(hdc, ctypes.byref(rc), key_brush)
                shapes = self.active_shapes()
                for s in shapes:
                    fg = _hex_to_colorref(s.color)
                    pen = gdi32.CreatePen(PS_SOLID, 3, fg)
                    old_p = gdi32.SelectObject(hdc, pen)
                    old_b = gdi32.SelectObject(hdc, hollow_brush)
                    c = s.coords
                    if s.kind == "point" and len(c) >= 2:
                        px, py = c[0] - vx, c[1] - vy
                        gdi32.Ellipse(hdc, px - 12, py - 12, px + 12, py + 12)
                        dot_b = gdi32.CreateSolidBrush(fg)
                        gdi32.SelectObject(hdc, dot_b)
                        gdi32.Ellipse(hdc, px - 4, py - 4, px + 4, py + 4)
                        gdi32.SelectObject(hdc, hollow_brush)
                        gdi32.DeleteObject(dot_b)
                        if s.label:
                            _draw_label(hdc, px + 16, py - 12, s.label, fg)
                    elif s.kind == "circle" and len(c) >= 3:
                        px, py, rad = c[0] - vx, c[1] - vy, max(6, c[2])
                        gdi32.Ellipse(hdc, px - rad, py - rad, px + rad, py + rad)
                        if s.label:
                            _draw_label(hdc, px - rad, py - rad - 28, s.label, fg)
                    elif s.kind == "arrow" and len(c) >= 4:
                        x1, y1, x2, y2 = c[0] - vx, c[1] - vy, c[2] - vx, c[3] - vy
                        gdi32.MoveToEx(hdc, x1, y1, None)
                        gdi32.LineTo(hdc, x2, y2)
                        ang = math.atan2(y2 - y1, x2 - x1)
                        head = 12
                        pts = (wintypes.POINT * 3)(
                            wintypes.POINT(x2, y2),
                            wintypes.POINT(int(x2 - head * math.cos(ang - 0.45)), int(y2 - head * math.sin(ang - 0.45))),
                            wintypes.POINT(int(x2 - head * math.cos(ang + 0.45)), int(y2 - head * math.sin(ang + 0.45))),
                        )
                        arr_b = gdi32.CreateSolidBrush(fg)
                        gdi32.SelectObject(hdc, arr_b)
                        gdi32.Polygon(hdc, pts, 3)
                        gdi32.SelectObject(hdc, hollow_brush)
                        gdi32.DeleteObject(arr_b)
                        if s.label:
                            _draw_label(hdc, x2 + 12, y2 - 12, s.label, fg)
                    elif s.kind == "highlight" and len(c) >= 4:
                        rx, ry, rw, rh = c[0] - vx, c[1] - vy, max(6, c[2]), max(6, c[3])
                        gdi32.RoundRect(hdc, rx, ry, rx + rw, ry + rh, 6, 6)
                        if s.label:
                            _draw_label(hdc, rx, max(6, ry - 28), s.label, fg)
                    elif s.kind == "cursor" and len(c) >= 2:
                        px, py = c[0] - vx, c[1] - vy
                        pts = (wintypes.POINT * 4)(
                            wintypes.POINT(px, py),
                            wintypes.POINT(px, py + 22),
                            wintypes.POINT(px + 6, py + 16),
                            wintypes.POINT(px + 16, py + 15),
                        )
                        cur_b = gdi32.CreateSolidBrush(fg)
                        gdi32.SelectObject(hdc, cur_b)
                        gdi32.Polygon(hdc, pts, 4)
                        gdi32.SelectObject(hdc, hollow_brush)
                        gdi32.DeleteObject(cur_b)
                        if s.label:
                            _draw_label(hdc, px + 18, py + 12, s.label, fg)
                    elif s.kind == "underline" and len(c) >= 3:
                        px, py, uw = c[0] - vx, c[1] - vy, max(8, c[2])
                        gdi32.MoveToEx(hdc, px, py, None)
                        gdi32.LineTo(hdc, px + uw, py)
                        if s.label:
                            _draw_label(hdc, px, py + 6, s.label, fg)
                    elif s.kind == "text_bubble" and len(c) >= 2:
                        px, py = c[0] - vx, c[1] - vy
                        _draw_label(hdc, px, py, s.label, fg)
                    elif s.kind == "badge" and len(c) >= 3:
                        px, py, num = c[0] - vx, c[1] - vy, c[2]
                        bdg_b = gdi32.CreateSolidBrush(fg)
                        gdi32.SelectObject(hdc, bdg_b)
                        gdi32.Ellipse(hdc, px - 14, py - 14, px + 14, py + 14)
                        gdi32.SelectObject(hdc, hollow_brush)
                        gdi32.DeleteObject(bdg_b)
                        gdi32.SetBkMode(hdc, TRANSPARENT_BK)
                        gdi32.SetTextColor(hdc, 0x00111111)
                        txt = str(num)
                        gdi32.TextOutW(hdc, px - 4 * len(txt), py - 8, txt, len(txt))
                        if s.label:
                            _draw_label(hdc, px + 18, py - 12, s.label, fg)
                    elif s.kind == "path" and len(c) >= 4:
                        gdi32.MoveToEx(hdc, c[0] - vx, c[1] - vy, None)
                        for idx in range(2, len(c) - 1, 2):
                            gdi32.LineTo(hdc, c[idx] - vx, c[idx + 1] - vy)
                        if s.label:
                            _draw_label(hdc, c[-2] - vx + 10, c[-1] - vy - 12, s.label, fg)
                    gdi32.SelectObject(hdc, old_b)
                    gdi32.SelectObject(hdc, old_p)
                    gdi32.DeleteObject(pen)
                gdi32.SetBkMode(hdc, OPAQUE_BK)
            finally:
                user32.EndPaint(hwnd, ctypes.byref(ps))

        def _sync_visibility(hwnd) -> None:
            nonlocal visible
            has_shapes = bool(self.active_shapes())
            if has_shapes and not self._stopped:
                if not visible:
                    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                    visible = True
                user32.InvalidateRect(hwnd, None, True)
            elif visible:
                with self._lock:
                    self._shapes.clear()
                    self._updated_at = 0.0
                    self._expire_at = 0.0
                user32.ShowWindow(hwnd, SW_HIDE)
                visible = False

        def _wnd_proc(hwnd, msg, wparam, lparam):
            if msg == WM_NCHITTEST:
                return HTTRANSPARENT
            if msg == WM_PAINT:
                _paint_shapes(hwnd)
                return 0
            if msg == self._WM_REFRESH or msg == WM_TIMER:
                _sync_visibility(hwnd)
                return 0
            if msg == self._WM_QUIT_OVERLAY:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        cb = WNDPROC(_wnd_proc)
        cls_name = f"RemotePCAgentOverlay_{id(self)}"
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(cb, ctypes.c_void_p).value
        wc.hInstance = hinst
        wc.hbrBackground = key_brush
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            cls_name,
            "RemotePCAgentOverlay",
            WS_POPUP,
            vx,
            vy,
            vw,
            vh,
            0,
            0,
            hinst,
            0,
        )
        self._hwnd = int(hwnd or 0)
        if hwnd:
            user32.SetLayeredWindowAttributes(hwnd, self._KEY_BG, 255, LWA_COLORKEY)
            user32.SetTimer(hwnd, 1, 150, None)
        self._ready.set()

        if not hwnd:
            return
        _sync_visibility(hwnd)
        msg = wintypes.MSG()
        while not self._stopped and user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        for obj in (font, key_brush, pill_brush):
            if obj:
                gdi32.DeleteObject(obj)
        self._hwnd = 0


def create_default_overlay(*, ttl_s: float = 8.0) -> AssistantOverlayBase:
    """Returns real Windows click-through overlay on win32, FakeOverlay elsewhere."""
    if sys.platform == "win32":
        return WindowsOverlay(ttl_s=ttl_s)
    return FakeOverlay()
