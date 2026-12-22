"""Change-gated screenshot capture, 8-frame ring buffer, password masking, and Private mode app binding."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
import io
import time
from typing import Any, Callable


@dataclass(frozen=True)
class ProcessBinding:
    """Pins Private-mode capture & actions to one specific application process instance."""

    pid: int
    app_name: str
    hwnd: int = 0
    started_at: float = 0.0


@dataclass(frozen=True)
class CapturedFrame:
    """Single downscaled, change-gated screenshot frame stored in the observer ring buffer."""

    seq: int
    ts: float
    jpeg_bytes: bytes
    width: int
    height: int
    scale_x: float
    scale_y: float
    origin_x: int
    origin_y: int
    changed_rect: tuple[int, int, int, int] | None
    scope: str
    app_name: str


class FrameRingBuffer:
    """Fixed-capacity ring buffer keeping the most recent 8 captured GUI frames."""

    def __init__(self, maxlen: int = 8) -> None:
        self.maxlen = max(1, int(maxlen))
        self._frames: deque[CapturedFrame] = deque(maxlen=self.maxlen)

    def append(self, frame: CapturedFrame) -> None:
        self._frames.append(frame)

    def latest(self) -> CapturedFrame | None:
        return self._frames[-1] if self._frames else None

    def get(self, seq: int) -> CapturedFrame | None:
        for f in reversed(self._frames):
            if f.seq == seq:
                return f
        return None

    def all(self) -> list[CapturedFrame]:
        return list(self._frames)

    def clear(self) -> None:
        self._frames.clear()

    def __len__(self) -> int:
        return len(self._frames)


@dataclass
class GrabbedScreen:
    """Raw RGB/RGBA image buffer returned by a FrameGrabber before JPEG encoding & change gating."""

    width: int
    height: int
    origin_x: int
    origin_y: int
    rgb_bytes: bytes  # RGB 3 bytes per pixel
    app_name: str = ""
    pid: int = 0
    hwnd: int = 0
    proc_started_at: float = 0.0
    window_rect: tuple[int, int, int, int] | None = None
    secure_desktop: bool = False


class FrameGrabber(ABC):
    """Abstract screen/window grabber so automated tests never touch the real desktop."""

    @abstractmethod
    def grab(self, *, binding: ProcessBinding | None = None) -> GrabbedScreen | None:
        """Captures full screen or bound window region; returns None if unavailable."""


class FakeFrameGrabber(FrameGrabber):
    """Deterministic in-memory grabber for unit/E2E tests."""

    def __init__(self, *, width: int = 1280, height: int = 720) -> None:
        self.width = int(width)
        self.height = int(height)
        self.app_name = "FixtureApp"
        self.pid = 4242
        self.hwnd = 9001
        self.proc_started_at = 1000.0
        self.window_rect: tuple[int, int, int, int] | None = (0, 0, self.width, self.height)
        self.secure_desktop = False
        self.missing_window = False
        self.grab_count = 0
        self._fill: tuple[int, int, int] = (24, 32, 48)
        self._rects: list[tuple[tuple[int, int, int, int], tuple[int, int, int]]] = []

    def set_frame_color(self, r: int, g: int, b: int) -> None:
        self._fill = (r & 0xFF, g & 0xFF, b & 0xFF)
        self._rects.clear()

    def draw_patch(self, rect: tuple[int, int, int, int], color: tuple[int, int, int]) -> None:
        self._rects.append((rect, color))

    def grab(self, *, binding: ProcessBinding | None = None) -> GrabbedScreen | None:
        self.grab_count += 1
        if self.secure_desktop:
            return GrabbedScreen(
                width=self.width,
                height=self.height,
                origin_x=0,
                origin_y=0,
                rgb_bytes=b"",
                secure_desktop=True,
            )
        if self.missing_window:
            return None
        if binding is not None and (
            binding.pid != self.pid
            or (binding.started_at > 0 and abs(binding.started_at - self.proc_started_at) > 0.01)
            or (binding.hwnd and self.hwnd != binding.hwnd)
        ):
            return None

        from PIL import Image, ImageDraw

        im = Image.new("RGB", (self.width, self.height), self._fill)
        if self._rects:
            d = ImageDraw.Draw(im)
            for rect, col in self._rects:
                d.rectangle(rect, fill=col)
        ox, oy = 0, 0
        if binding is not None and self.window_rect is not None:
            l, t, r, b = self.window_rect
            l = max(0, l)
            t = max(0, t)
            r = min(self.width, r)
            b = min(self.height, b)
            if r > l and b > t:
                im = im.crop((l, t, r, b))
                ox, oy = l, t
        return GrabbedScreen(
            width=im.width,
            height=im.height,
            origin_x=ox,
            origin_y=oy,
            rgb_bytes=im.tobytes(),
            app_name=self.app_name,
            pid=self.pid,
            hwnd=self.hwnd,
            proc_started_at=self.proc_started_at,
            window_rect=self.window_rect,
        )


def query_window_process_info(hwnd: int) -> ProcessBinding | None:
    """Queries PID, exe name, and process start time for a Win32 HWND (fails closed)."""
    import sys

    if sys.platform != "win32" or not hwnd:
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.IsWindow(wintypes.HWND(hwnd)):
        return None
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return None

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not hproc:
        return None
    try:
        ft_create = wintypes.FILETIME()
        ft_exit = wintypes.FILETIME()
        ft_kern = wintypes.FILETIME()
        ft_user = wintypes.FILETIME()
        started = 0.0
        if kernel32.GetProcessTimes(hproc, ctypes.byref(ft_create), ctypes.byref(ft_exit), ctypes.byref(ft_kern), ctypes.byref(ft_user)):
            ticks = (ft_create.dwHighDateTime << 32) | ft_create.dwLowDateTime
            started = ticks / 10_000_000.0
        buf = ctypes.create_unicode_buffer(512)
        sz = wintypes.DWORD(512)
        app_name = ""
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
            app_name = buf.value.rsplit("\\", 1)[-1]
        return ProcessBinding(pid=int(pid.value), app_name=app_name, hwnd=int(hwnd), started_at=started)
    finally:
        kernel32.CloseHandle(hproc)


class MssFrameGrabber(FrameGrabber):
    """Real multi-monitor DPI-aware Windows screen/window grabber via mss (lazy imported)."""

    def __init__(self, *, uac_checker: Callable[[], tuple[bool, str]] | None = None) -> None:
        self._uac_checker = uac_checker

    def grab(self, *, binding: ProcessBinding | None = None) -> GrabbedScreen | None:
        import sys

        if self._uac_checker is not None:
            blocked, _reason = self._uac_checker()
            if blocked:
                return GrabbedScreen(width=0, height=0, origin_x=0, origin_y=0, rgb_bytes=b"", secure_desktop=True)

        if binding is not None:
            if sys.platform != "win32" or not binding.hwnd:
                return None
            live = query_window_process_info(binding.hwnd)
            if live is None or live.pid != binding.pid:
                return None
            if binding.started_at > 0 and live.started_at > 0 and abs(live.started_at - binding.started_at) > 0.05:
                return None
            import ctypes
            from ctypes import wintypes

            rc = wintypes.RECT()
            if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(binding.hwnd), ctypes.byref(rc)):
                return None
            w = rc.right - rc.left
            h = rc.bottom - rc.top
            if w <= 2 or h <= 2:
                return None
            region = {"left": int(rc.left), "top": int(rc.top), "width": int(w), "height": int(h)}
            app_name = binding.app_name or live.app_name
            pid = live.pid
            hwnd = binding.hwnd
            started = live.started_at
        else:
            region = None
            app_name = ""
            pid = 0
            hwnd = 0
            started = 0.0

        try:
            import mss  # type: ignore
            from PIL import Image

            with mss.mss() as sct:
                mon = region if region is not None else sct.monitors[1]
                shot = sct.grab(mon)
                im = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                return GrabbedScreen(
                    width=im.width,
                    height=im.height,
                    origin_x=int(mon["left"]),
                    origin_y=int(mon["top"]),
                    rgb_bytes=im.tobytes(),
                    app_name=app_name,
                    pid=pid,
                    hwnd=hwnd,
                    proc_started_at=started,
                )
        except Exception:
            return None


def _compute_changed_rect(
    prev_thumb: bytes | None,
    curr_thumb: bytes,
    tw: int,
    th: int,
    out_w: int,
    out_h: int,
) -> tuple[bool, tuple[int, int, int, int] | None]:
    """Detects visual change across a coarse thumbnail grid and returns bounding changed_rect."""
    if prev_thumb is None or len(prev_thumb) != len(curr_thumb):
        return True, (0, 0, out_w, out_h)
    try:
        import numpy as np  # type: ignore

        a = np.frombuffer(prev_thumb, dtype=np.uint8).reshape((th, tw))
        b = np.frombuffer(curr_thumb, dtype=np.uint8).reshape((th, tw))
        diff = np.abs(a.astype(np.int16) - b.astype(np.int16)) > 6
        if not bool(np.any(diff)):
            return False, None
        ys, xs = np.where(diff)
        sx = out_w / max(1, tw)
        sy = out_h / max(1, th)
        left = max(0, int(xs.min() * sx))
        top = max(0, int(ys.min() * sy))
        right = min(out_w, int((xs.max() + 1) * sx))
        bottom = min(out_h, int((ys.max() + 1) * sy))
        return True, (left, top, right, bottom)
    except Exception:
        if prev_thumb == curr_thumb:
            return False, None
        return True, (0, 0, out_w, out_h)


class ScreenObserver:
    """Manages change-gated capture (max 1280px, JPEG Q60), password redaction, Private mode, and ring buffer."""

    def __init__(
        self,
        grabber: FrameGrabber,
        *,
        max_long_edge: int = 1280,
        jpeg_quality: int = 60,
        ring_size: int = 8,
        min_interval_s: float = 0.0,
        excluded_apps: tuple[str, ...] | list[str] = (),
        hud_rects: tuple[tuple[int, int, int, int], ...] = (),
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.grabber = grabber
        self.max_long_edge = max(320, int(max_long_edge))
        self.jpeg_quality = max(25, min(95, int(jpeg_quality)))
        self.ring = FrameRingBuffer(maxlen=ring_size)
        self.min_interval_s = max(0.0, float(min_interval_s))
        self.excluded_apps = tuple(str(a).strip().lower() for a in (excluded_apps or ()) if str(a).strip())
        self.hud_rects = list(hud_rects or ())
        self._clock = clock or time.time
        self._seq = 0
        self._last_thumb: bytes | None = None
        self._last_capture_ts = 0.0

    def capture(
        self,
        *,
        scope: str = "full",
        binding: ProcessBinding | None = None,
        secure_rects: list[tuple[int, int, int, int]] = (),  # screen-absolute rects to black out
        force: bool = True,
    ) -> tuple[CapturedFrame | None, bool, str]:
        """Captures and downscales a frame.

        Returns `(frame, changed, error_code)`:
        - Fail-closed in `"private"` scope when `binding` is missing or invalid (`"private_no_binding"`).
        - Fails cleanly if UAC / lock screen active (`"secure_desktop"`).
        - Returns `(latest_frame, False, "")` if unchanged and `force=False`.
        """
        if scope == "private" and binding is None:
            return None, False, "private_no_binding"

        now = float(self._clock())
        if not force and self.min_interval_s > 0 and (now - self._last_capture_ts) < self.min_interval_s:
            latest = self.ring.latest()
            if latest is not None:
                return latest, False, ""

        grabbed = self.grabber.grab(binding=binding if scope == "private" else None)
        if grabbed is None:
            return None, False, "private_binding_lost" if scope == "private" else "capture_unavailable"
        if grabbed.secure_desktop:
            return None, False, "secure_desktop"
        app_low = (grabbed.app_name or (binding.app_name if binding else "")).strip().lower()
        if app_low and self.excluded_apps and any(ex in app_low for ex in self.excluded_apps):
            return None, False, "excluded_app"
        if grabbed.width <= 0 or grabbed.height <= 0 or not grabbed.rgb_bytes:
            return None, False, "capture_empty"

        from PIL import Image, ImageDraw

        im = Image.frombytes("RGB", (grabbed.width, grabbed.height), grabbed.rgb_bytes)
        all_mask_rects = list(secure_rects or ()) + list(getattr(self, 'hud_rects', ()) or ())
        if all_mask_rects:
            draw = ImageDraw.Draw(im)
            for l, t, r, b in all_mask_rects:
                rl = max(0, l - grabbed.origin_x)
                rt = max(0, t - grabbed.origin_y)
                rr = min(im.width, r - grabbed.origin_x)
                rb = min(im.height, b - grabbed.origin_y)
                if rr > rl and rb > rt:
                    draw.rectangle((rl, rt, rr, rb), fill=(0, 0, 0))

        src_w, src_h = im.width, im.height
        long_edge = max(src_w, src_h)
        if long_edge > self.max_long_edge:
            ratio = self.max_long_edge / float(long_edge)
            dst_w = max(1, int(round(src_w * ratio)))
            dst_h = max(1, int(round(src_h * ratio)))
            im = im.resize((dst_w, dst_h), Image.Resampling.BILINEAR)
        else:
            dst_w, dst_h = src_w, src_h

        tw, th = 96, 60
        thumb = im.convert("L").resize((tw, th), Image.Resampling.BILINEAR).tobytes()
        changed, changed_rect = _compute_changed_rect(self._last_thumb, thumb, tw, th, dst_w, dst_h)
        self._last_capture_ts = now

        if not changed and not force and self.ring.latest() is not None:
            return self.ring.latest(), False, ""

        self._last_thumb = thumb
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=self.jpeg_quality, optimize=False)
        jpeg = buf.getvalue()

        self._seq += 1
        frame = CapturedFrame(
            seq=self._seq,
            ts=now,
            jpeg_bytes=jpeg,
            width=dst_w,
            height=dst_h,
            scale_x=src_w / float(max(1, dst_w)),
            scale_y=src_h / float(max(1, dst_h)),
            origin_x=grabbed.origin_x,
            origin_y=grabbed.origin_y,
            changed_rect=changed_rect,
            scope=scope,
            app_name=grabbed.app_name or (binding.app_name if binding else ""),
        )
        self.ring.append(frame)
        return frame, changed, ""


class ContinuousFrameStreamer:
    """Freefall + DeskDive continuous background frame delta stream (drops static frames via 96x60 gate)."""

    def __init__(self, observer: ScreenObserver, *, fps: float = 2.0, scope: str = "full") -> None:
        self.observer = observer
        self.interval_s = 1.0 / max(0.25, min(10.0, float(fps)))
        self.scope = scope
        self._running = False
        self._task: Any = None
        self.frames_emitted: int = 0
        self.frames_dropped: int = 0

    def start(self, loop: Any, on_frame: Callable[[CapturedFrame], Any] | None = None, binding: ProcessBinding | None = None) -> None:
        if self._running:
            return
        import asyncio

        self._running = True

        async def _pump() -> None:
            while self._running:
                try:
                    frame, changed, err = self.observer.capture(scope=self.scope, binding=binding, force=False)
                    if not err and frame is not None and changed:
                        self.frames_emitted += 1
                        if on_frame is not None:
                            res = on_frame(frame)
                            if asyncio.iscoroutine(res):
                                await res
                    else:
                        self.frames_dropped += 1
                except Exception:
                    pass
                await asyncio.sleep(self.interval_s)

        self._task = loop.create_task(_pump())

    def stop(self) -> None:
        self._running = False
        if self._task is not None:
            try:
                self._task.cancel()
            except Exception:
                pass
            self._task = None
