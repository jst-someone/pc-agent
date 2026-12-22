"""Phase 8.2: Unified coordinate mapper (multi-monitor, negative coords, DPI, downscaled frames)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class MonitorInfo:
    """Virtual-desktop monitor descriptor in physical screen pixels."""

    id: str
    origin_x: int
    origin_y: int
    width: int
    height: int
    dpi: int = 96

    @property
    def scale(self) -> float:
        return max(0.5, float(self.dpi) / 96.0)

    @property
    def right(self) -> int:
        return self.origin_x + self.width

    @property
    def bottom(self) -> int:
        return self.origin_y + self.height

    def contains(self, x: int, y: int) -> bool:
        return self.origin_x <= x < self.right and self.origin_y <= y < self.bottom

    def clamp(self, x: int, y: int) -> tuple[int, int]:
        cx = max(self.origin_x, min(self.right - 1, int(x)))
        cy = max(self.origin_y, min(self.bottom - 1, int(y)))
        return cx, cy


@dataclass(frozen=True)
class ResolvedPoint:
    """Resolved screen target coordinate and how it was obtained."""

    x: int
    y: int
    source: Literal["uia_center", "ocr_center", "frame_pixel", "screen_pixel"]
    monitor_id: str = "primary"
    in_bounds: bool = True


def uia_rect_center(rect: tuple[int, int, int, int]) -> tuple[int, int]:
    """Returns the integer centre of a `(left, top, right, bottom)` bounding rect."""
    l, t, r, b = rect
    return (int(round((l + r) / 2.0)), int(round((t + b) / 2.0)))


class CoordinateMapper:
    """Maps coordinates between downscaled frames, logical DIPs, window coords, and screen pixels.

    Supports:
    - Multi-monitor virtual desktops including negative X/Y (e.g. monitor to the left of primary)
    - DPI scales: 100% (96), 125% (120), 150% (144), 200% (192), or arbitrary DPI
    - Moved windows via `window_origin` / `window_rect`
    - Downscaled frames (`frame_width`, `frame_height`)
    """

    def __init__(
        self,
        monitor: MonitorInfo,
        *,
        frame_size: tuple[int, int] | None = None,
        window_rect: tuple[int, int, int, int] | None = None,
    ) -> None:
        self.monitor = monitor
        self.frame_size = frame_size
        self.window_rect = window_rect

    @property
    def capture_rect(self) -> tuple[int, int, int, int]:
        """Virtual-screen rectangle represented by the captured frame."""
        if self.window_rect is not None:
            return self.window_rect
        return (
            self.monitor.origin_x,
            self.monitor.origin_y,
            self.monitor.right,
            self.monitor.bottom,
        )

    def logical_to_physical(self, lx: float, ly: float) -> tuple[int, int]:
        """Converts DPI-independent logical coordinates relative to the monitor into screen pixels."""
        scale = self.monitor.scale
        sx = int(round(self.monitor.origin_x + lx * scale))
        sy = int(round(self.monitor.origin_y + ly * scale))
        return sx, sy

    def physical_to_logical(self, sx: int, sy: int) -> tuple[float, float]:
        """Converts physical virtual-screen pixels into monitor-local logical DIPs."""
        scale = self.monitor.scale
        lx = (float(sx) - self.monitor.origin_x) / scale
        ly = (float(sy) - self.monitor.origin_y) / scale
        return (round(lx, 2), round(ly, 2))

    def frame_to_screen(self, fx: float, fy: float, *, clamp: bool = True) -> tuple[int, int]:
        """Maps a pixel inside a captured (possibly downscaled) frame to virtual-screen pixels."""
        l, t, r, b = self.capture_rect
        cap_w = max(1, r - l)
        cap_h = max(1, b - t)
        if self.frame_size is None:
            sx = int(round(l + fx))
            sy = int(round(t + fy))
        else:
            fw = max(1, int(self.frame_size[0]))
            fh = max(1, int(self.frame_size[1]))
            sx = int(round(l + (float(fx) / fw) * cap_w))
            sy = int(round(t + (float(fy) / fh) * cap_h))
        if clamp:
            sx = max(l, min(r - 1, sx))
            sy = max(t, min(b - 1, sy))
        return sx, sy

    def screen_to_frame(self, sx: int, sy: int) -> tuple[int, int]:
        """Maps virtual-screen pixels back into frame pixel coordinates."""
        l, t, r, b = self.capture_rect
        cap_w = max(1, r - l)
        cap_h = max(1, b - t)
        rel_x = float(sx) - l
        rel_y = float(sy) - t
        if self.frame_size is None:
            return int(round(rel_x)), int(round(rel_y))
        fw = max(1, int(self.frame_size[0]))
        fh = max(1, int(self.frame_size[1]))
        fx = int(round((rel_x / cap_w) * fw))
        fy = int(round((rel_y / cap_h) * fh))
        return fx, fy

    def with_window_rect(self, window_rect: tuple[int, int, int, int] | None) -> "CoordinateMapper":
        """Returns a new mapper reflecting a moved or resized window."""
        return CoordinateMapper(
            self.monitor,
            frame_size=self.frame_size,
            window_rect=window_rect,
        )

    def resolve_click_target(
        self,
        *,
        uia_rect: tuple[int, int, int, int] | None = None,
        ocr_rect: tuple[int, int, int, int] | None = None,
        frame_xy: tuple[float, float] | None = None,
        screen_xy: tuple[int, int] | None = None,
    ) -> ResolvedPoint:
        """Resolves click coordinates preferring UIA bounding-rect centre over guessed pixels."""
        if uia_rect is not None:
            cx, cy = uia_rect_center(uia_rect)
            return ResolvedPoint(
                x=cx,
                y=cy,
                source="uia_center",
                monitor_id=self.monitor.id,
                in_bounds=self.monitor.contains(cx, cy),
            )
        if ocr_rect is not None:
            cx, cy = uia_rect_center(ocr_rect)
            return ResolvedPoint(
                x=cx,
                y=cy,
                source="ocr_center",
                monitor_id=self.monitor.id,
                in_bounds=self.monitor.contains(cx, cy),
            )
        if frame_xy is not None:
            sx, sy = self.frame_to_screen(frame_xy[0], frame_xy[1], clamp=True)
            return ResolvedPoint(
                x=sx,
                y=sy,
                source="frame_pixel",
                monitor_id=self.monitor.id,
                in_bounds=self.monitor.contains(sx, sy),
            )
        if screen_xy is not None:
            cx, cy = self.monitor.clamp(screen_xy[0], screen_xy[1])
            return ResolvedPoint(
                x=cx,
                y=cy,
                source="screen_pixel",
                monitor_id=self.monitor.id,
                in_bounds=self.monitor.contains(screen_xy[0], screen_xy[1]),
            )
        raise ValueError("No target coordinates provided to resolve_click_target")
