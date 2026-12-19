import asyncio
import ctypes
import io
import logging
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

import mss
from PIL import Image, ImageDraw

try:
    import numpy as _np
    from turbojpeg import TJPF_BGRX, TJPF_RGB, TurboJPEG

    _TURBO_INSTANCE = TurboJPEG()
except Exception:
    _np = None
    _TURBO_INSTANCE = None

log = logging.getLogger("capture")

KEEPALIVE_SECONDS = 2.0  # resend an unchanged screen at least this often
_LOCKED_SENTINEL_CRC = -999


def _build_locked_frame(width: int = 960, height: int = 540) -> bytes:
    """Generates a clean placeholder JPEG shown while Windows is on the Winlogon/UAC desktop."""
    w = max(480, min(1280, int(width)))
    h = max(320, min(720, int(height)))
    im = Image.new("RGB", (w, h), (15, 23, 42))
    draw = ImageDraw.Draw(im)
    draw.text((w // 2, h // 2 - 22), "PC Locked / Secure Desktop Active", fill=(248, 250, 252), anchor="mm")
    draw.text(
        (w // 2, h // 2 + 16),
        "Windows isolates the Lock Screen from user-session apps. Unlock PC to auto-resume video.",
        fill=(148, 163, 184),
        anchor="mm",
    )
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=70, subsampling=2)
    return buf.getvalue()

if sys.platform == "win32":
    from ctypes import wintypes

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class ScreenCapture:
    """
    Grabs the selected monitor and yields JPEG frames. Unchanged screens are not
    re-sent. All grabbing happens on ONE worker thread with its own mss handle
    (mss's Windows handles are thread-local and break across threads).
    """

    def __init__(self):
        self.monitor_index = 0
        self._monitors = []
        self._base_monitor = {"left": 0, "top": 0, "width": 1, "height": 1}
        self._monitor = {"left": 0, "top": 0, "width": 1, "height": 1}
        self._crop = None  # optional (nx, ny, nw, nh) in 0..1 of base monitor
        self.left = 0
        self.top = 0
        self.width = 1
        self.height = 1
        self.fps = 24
        self.jpeg_quality = 62
        self.scale = 0.85
        self._config_version = 0
        self._local = threading.local()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="capture")
        self.refresh_monitors()

    def _apply_active_rect(self):
        base = self._base_monitor
        bw, bh = max(1, base["width"]), max(1, base["height"])
        if self._crop is None:
            rect = dict(base)
        else:
            nx, ny, nw, nh = self._crop
            cw = max(min(120, bw), int(round(bw * nw)))
            ch = max(min(120, bh), int(round(bh * nh)))
            cl = base["left"] + int(round(bw * nx))
            ct = base["top"] + int(round(bh * ny))
            cl = min(base["left"] + bw - cw, max(base["left"], cl))
            ct = min(base["top"] + bh - ch, max(base["top"], ct))
            rect = {"left": cl, "top": ct, "width": cw, "height": ch}
        if rect != self._monitor:
            self._monitor = rect
            self.left = rect["left"]
            self.top = rect["top"]
            self.width = rect["width"]
            self.height = rect["height"]
            self._config_version += 1

    @property
    def is_cropped(self) -> bool:
        return self._crop is not None

    def refresh_monitors(self):
        mss_cls = getattr(mss, "MSS", mss.mss)
        with mss_cls() as sct:
            # monitors[0] = all combined; monitors[1:] = individual displays
            self._monitors = [dict(m) for m in sct.monitors[1:]] or [dict(sct.monitors[0])]
        if self.monitor_index >= len(self._monitors):
            self.monitor_index = 0
        m = dict(self._monitors[self.monitor_index])
        if m != self._base_monitor:
            self._base_monitor = m
            self._crop = None
        self._apply_active_rect()

    @property
    def monitor_count(self) -> int:
        return len(self._monitors)

    def set_monitor(self, index) -> bool:
        self.refresh_monitors()
        try:
            idx = int(index)
        except (TypeError, ValueError):
            return False
        if idx < 0 or idx >= len(self._monitors):
            return False
        if idx != self.monitor_index or self._crop is not None:
            self.monitor_index = idx
            self._base_monitor = dict(self._monitors[idx])
            self._crop = None
            self._apply_active_rect()
        return True

    def set_crop(self, x=0.0, y=0.0, w=1.0, h=1.0) -> bool:
        """Sets a normalized crop region on the active monitor (or resets if full)."""
        try:
            nx = min(1.0, max(0.0, float(x)))
            ny = min(1.0, max(0.0, float(y)))
            nw = min(1.0 - nx, max(0.05, float(w)))
            nh = min(1.0 - ny, max(0.05, float(h)))
        except (TypeError, ValueError):
            return False
        if nw >= 0.98 and nh >= 0.98 and nx <= 0.02 and ny <= 0.02:
            self._crop = None
        else:
            self._crop = (nx, ny, nw, nh)
        self._apply_active_rect()
        return True

    def set_quality(self, fps=None, jpeg_quality=None, scale=None):
        changed = False
        try:
            if fps is not None:
                new_fps = max(1, min(60, int(fps)))
                if new_fps != self.fps:
                    self.fps = new_fps
                    changed = True
            if jpeg_quality is not None:
                new_q = max(20, min(95, int(jpeg_quality)))
                if new_q != self.jpeg_quality:
                    self.jpeg_quality = new_q
                    changed = True
            if scale is not None:
                new_scale = max(0.35, min(1.0, float(scale)))
                if abs(new_scale - self.scale) > 0.01:
                    self.scale = new_scale
                    changed = True
        except (TypeError, ValueError):
            pass
        if changed:
            self._config_version += 1

    def get_cursor_normalized(self):
        """Returns (nx, ny) in 0..1 on the active monitor, or None if unavailable."""
        if sys.platform != "win32" or self.width <= 1 or self.height <= 1:
            return None
        pt = _POINT()
        if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return None
        nx = (pt.x - self.left) / max(1, self.width - 1)
        ny = (pt.y - self.top) / max(1, self.height - 1)
        return (min(1.0, max(0.0, nx)), min(1.0, max(0.0, ny)))

    async def frame_stream(self):
        loop = asyncio.get_running_loop()
        last_crc = None
        last_sent = 0.0
        last_version = -1
        while True:
            start = time.monotonic()
            version = self._config_version
            force = (version != last_version) or ((start - last_sent) >= KEEPALIVE_SECONDS)
            monitor = dict(self._monitor)
            quality = self.jpeg_quality
            scale = self.scale
            frame, last_crc = await loop.run_in_executor(
                self._pool, self._grab, monitor, quality, scale, last_crc, force
            )
            if frame is not None:
                last_sent = time.monotonic()
                last_version = version
                yield frame
            elapsed = time.monotonic() - start
            await asyncio.sleep(max(0.004, (1 / self.fps) - elapsed))

    def _grab(self, monitor, quality, scale, last_crc, force):
        sct = getattr(self._local, "sct", None)
        if sct is None:
            sct = self._local.sct = mss.mss()
        try:
            img = sct.grab(monitor)
        except Exception:
            # Windows blocks BitBlt when locked (Winlogon) or showing a UAC secure desktop.
            # Return a clean placeholder instead of crashing the stream so video auto-resumes on unlock.
            self._local.sct = None
            if last_crc == _LOCKED_SENTINEL_CRC and not force:
                return None, _LOCKED_SENTINEL_CRC
            cached = getattr(self, "_locked_jpeg", None)
            if cached is None:
                cached = self._locked_jpeg = _build_locked_frame()
            return cached, _LOCKED_SENTINEL_CRC
        crc = zlib.crc32(img.raw)
        if crc == last_crc and not force:
            return None, crc

        if _TURBO_INSTANCE is not None and _np is not None and scale >= 0.99:
            arr = _np.frombuffer(img.bgra, dtype=_np.uint8).reshape(img.height, img.width, 4)
            return _TURBO_INSTANCE.encode(arr, quality=quality, pixel_format=TJPF_BGRX), crc

        pil_img = Image.frombytes("RGB", img.size, img.bgra, "raw", "BGRX")
        if scale < 0.99:
            new_w = max(1, int(pil_img.width * scale))
            new_h = max(1, int(pil_img.height * scale))
            pil_img = pil_img.resize((new_w, new_h), Image.Resampling.BILINEAR)
        if _TURBO_INSTANCE is not None and _np is not None:
            return _TURBO_INSTANCE.encode(_np.asarray(pil_img), quality=quality, pixel_format=TJPF_RGB), crc

        buf = io.BytesIO()
        pil_img.save(buf, format="JPEG", quality=quality, optimize=False, subsampling=2)
        return buf.getvalue(), crc
