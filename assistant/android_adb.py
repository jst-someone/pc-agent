"""ADB fallback phone node wrapping adb_bridge.py (Section 11.5).

Provides screenshot + pixel tap/swipe/keyevent/ASCII input with no element table,
marked `adb_fallback = True` and treated as dry-run until explicitly opted in.
"""
from __future__ import annotations

import asyncio
from collections import deque
import io
import time
from typing import Any

from assistant.commands import CommandParseError, parse_command_lines
from assistant.nodes import ActionResult, BaseNode, NodeScreen, NodeState, ObserveResult

_ANDROID_KEYCODES = {
    "back": 4,
    "home": 3,
    "recents": 187,
    "enter": 66,
    "return": 66,
    "volumeup": 24,
    "volumedown": 25,
    "backspace": 67,
    "delete": 67,
    "escape": 111,
    "esc": 111,
    "tab": 61,
    "space": 62,
}


class FakeAdbBridge:
    """In-memory ADB bridge test double simulating screencap and shell input."""

    def __init__(self, *, width: int = 1080, height: int = 2400) -> None:
        self.width = int(width)
        self.height = int(height)
        self.locked = False
        self.commands: list[tuple[str, tuple[Any, ...]]] = []
        self._jpeg_cache: bytes | None = None

    def available(self) -> bool:
        return True

    def get_screen_size(self) -> tuple[int, int]:
        return self.width, self.height

    def capture_jpeg(self, scale: float = 0.55, quality: int = 60) -> tuple[bytes, int, int] | None:
        if self._jpeg_cache is None:
            from PIL import Image

            im = Image.new("RGB", (max(1, int(self.width * scale)), max(1, int(self.height * scale))), (30, 41, 59))
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality)
            self._jpeg_cache = buf.getvalue()
        return self._jpeg_cache, self.width, self.height

    def tap(self, x: int, y: int) -> None:
        self.commands.append(("tap", (int(x), int(y))))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 240) -> None:
        self.commands.append(("swipe", (int(x1), int(y1), int(x2), int(y2), int(duration_ms))))

    def keyevent(self, code: int) -> None:
        self.commands.append(("keyevent", (int(code),)))

    def input_text(self, text: str) -> None:
        self.commands.append(("input_text", (text,)))

    def close(self) -> None:
        self.commands.append(("close", ()))


class AdbPhoneNode(BaseNode):
    """Fallback Android node backed by `adb_bridge.AdbMobileBridge` (or FakeAdbBridge)."""

    def __init__(
        self,
        device_id: str = "adb-phone",
        *,
        bridge: Any = None,
        opted_in: bool = False,
        max_long_edge: int = 1280,
        jpeg_quality: int = 60,
    ) -> None:
        self.device_id = device_id
        self.platform = "android"
        self.capabilities = ("screenshot",)
        self.adb_fallback = True
        self.opted_in = bool(opted_in)
        self.max_long_edge = int(max_long_edge)
        self.jpeg_quality = int(jpeg_quality)
        self.secure_ok = True
        self.online = True

        self._bridge = bridge
        self._seq = 0
        self._frame_ring: deque[dict[str, Any]] = deque(maxlen=8)
        self.screen = NodeScreen(width=1080, height=2400, scale=1.0)

    def _get_bridge(self) -> Any:
        if self._bridge is None:
            from adb_bridge import AdbMobileBridge

            self._bridge = AdbMobileBridge()
        return self._bridge

    async def get_state(self) -> NodeState:
        b = self._get_bridge()
        locked = bool(getattr(b, "locked", False))
        return NodeState(foreground_app="adb-fallback", held=[], locked=locked)

    async def observe(
        self,
        *,
        want: str = "both",
        scope: str = "full",
        app: str | None = None,
    ) -> ObserveResult:
        state = await self.get_state()
        b = self._get_bridge()
        if state.locked or want == "elements":
            return ObserveResult(seq=self._seq, frame_jpeg=None, elements=[], state=state, secure_ok=not state.locked, scope=scope)

        def _cap():
            w, h = b.get_screen_size()
            long_edge = max(w, h, 1)
            scale = min(1.0, self.max_long_edge / float(long_edge))
            res = b.capture_jpeg(scale=scale, quality=self.jpeg_quality)
            return res, w, h

        res, orig_w, orig_h = await asyncio.to_thread(_cap)
        if res is None:
            return ObserveResult(seq=self._seq, frame_jpeg=None, elements=[], state=state, secure_ok=False, scope=scope)

        jpeg, w_phys, h_phys = res
        from PIL import Image

        im = Image.open(io.BytesIO(jpeg))
        fw, fh = im.size
        self._seq += 1
        self.screen = NodeScreen(width=fw, height=fh, scale=w_phys / float(max(1, fw)))
        self._frame_ring.append({
            "seq": self._seq,
            "ts": time.time(),
            "w": fw,
            "h": fh,
            "phys_w": w_phys,
            "phys_h": h_phys,
        })
        return ObserveResult(seq=self._seq, frame_jpeg=jpeg, elements=[], state=state, secure_ok=True, scope=scope)

    def _to_phys_xy(self, x: int, y: int, expect_seq: int | None) -> tuple[int, int]:
        frame = None
        if expect_seq is not None:
            for item in reversed(self._frame_ring):
                if item["seq"] == expect_seq:
                    frame = item
                    break
        if frame is None and self._frame_ring:
            frame = self._frame_ring[-1]
        if frame is None:
            return int(x), int(y)
        sx = frame["phys_w"] / float(max(1, frame["w"]))
        sy = frame["phys_h"] / float(max(1, frame["h"]))
        return int(round(x * sx)), int(round(y * sy))

    async def act(
        self,
        *,
        cmd_id: str,
        line: str,
        mode: str = "dry-run",
        element: dict | None = None,
        expect_frame_seq: int | None = None,
    ) -> ActionResult:
        state = await self.get_state()
        if state.locked:
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="secure_desktop", detail="Phone is locked.")

        try:
            cmds = parse_command_lines([line], platform="android", mode=mode, max_commands=1)
        except CommandParseError as exc:
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="bad_command", detail=str(exc))
        cmd = cmds[0]

        if cmd.element is not None:
            return ActionResult(
                cmd_id=cmd_id,
                ok=False,
                observed_via="noop",
                error="bad_command",
                detail="ADB fallback node has no element table; use frame pixel coordinates.",
            )

        if mode == "guide":
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="denied", detail="Guide mode never acts.")

        if mode == "dry-run" or not self.opted_in:
            return ActionResult(
                cmd_id=cmd_id,
                ok=True,
                observed_via="dry-run",
                detail=f"ADB dry-run (enable ADB GUI opt-in to run): {cmd.raw}",
            )

        b = self._get_bridge()
        if cmd.verb == "tap":
            px, py = self._to_phys_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
            await asyncio.to_thread(b.tap, px, py)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"ADB tap ({px}, {py})")

        if cmd.verb == "long":
            px, py = self._to_phys_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
            await asyncio.to_thread(b.swipe, px, py, px, py, 650)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"ADB long-press ({px}, {py})")

        if cmd.verb == "swipe":
            px1, py1 = self._to_phys_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
            px2, py2 = self._to_phys_xy(cmd.coords[2], cmd.coords[3], expect_frame_seq)
            dur = cmd.coords[4] if len(cmd.coords) >= 5 else 240
            await asyncio.to_thread(b.swipe, px1, py1, px2, py2, dur)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"ADB swipe ({px1},{py1})->({px2},{py2})")

        if cmd.verb == "press":
            code = _ANDROID_KEYCODES.get(cmd.key_chord[0])
            if code is None:
                return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="bad_command", detail=f"Unsupported ADB key {cmd.key_chord[0]}")
            await asyncio.to_thread(b.keyevent, code)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"ADB keyevent {code}")

        if cmd.verb == "type":
            if not cmd.text.isascii():
                return ActionResult(
                    cmd_id=cmd_id,
                    ok=False,
                    observed_via="noop",
                    error="bad_command",
                    detail="ADB fallback supports ASCII text only; enable Accessibility Service for Unicode.",
                )
            await asyncio.to_thread(b.input_text, cmd.text)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"ADB input text ({len(cmd.text)} chars)")

        return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="bad_command", detail=f"ADB unsupported verb {cmd.verb}")

    async def stop(self, *, scope: str = "escape") -> list[str]:
        b = self._get_bridge()
        if hasattr(b, "close"):
            await asyncio.to_thread(b.close)
        return []
