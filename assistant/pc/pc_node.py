"""Windows PC Node implementing observe/act/get_state/stop across dry-run, background, drive, and guide modes."""
from __future__ import annotations

import asyncio
from typing import Any, Callable

from assistant.commands import CommandParseError, parse_command_lines
from assistant.nodes import ActionResult, BaseNode, NodeElement, NodeScreen, NodeState, ObserveResult
from assistant.pc.frames import (
    FrameGrabber,
    MssFrameGrabber,
    ProcessBinding,
    ScreenObserver,
    query_window_process_info,
)
from assistant.pc.kill_switch import AGENT_INJECTED_TAG
from assistant.pc.overlay import AssistantOverlayBase, FakeOverlay
from assistant.pc.uia import UIABackend, UIAElementRecord, WindowsUIABackend


def _default_uac_check() -> tuple[bool, str]:
    try:
        from win_helpers import get_uac_or_elevated_status

        return get_uac_or_elevated_status()
    except Exception:
        return False, ""


def _map_key_for_input(key: str) -> str:
    k = key.strip().lower()
    aliases = {"escape": "esc", "return": "enter", "control": "ctrl", "win": "winleft"}
    return aliases.get(k, k)


class WindowsPCNode(BaseNode):
    """Unified PC GUI/Tool node connecting frames, UIA #N elements, SendInput, and overlay."""

    def __init__(
        self,
        device_id: str = "pc-local",
        *,
        observer: ScreenObserver | None = None,
        grabber: FrameGrabber | None = None,
        uia: UIABackend | None = None,
        overlay: AssistantOverlayBase | None = None,
        input_ctrl: Any = None,
        uac_checker: Callable[[], tuple[bool, str]] | None = None,
        type_char_delay_s: float = 0.015,
    ) -> None:
        self.device_id = device_id
        self.platform = "windows"
        self.capabilities = ("wake", "tts", "ax", "screenshot", "overlay")
        self.screen = NodeScreen(width=1920, height=1080, scale=1.0)
        self.secure_ok = True
        self.online = True

        self._uac_checker = uac_checker or _default_uac_check
        if observer is not None:
            self.observer = observer
        else:
            self.observer = ScreenObserver(grabber or MssFrameGrabber(uac_checker=self._uac_checker))
        self.uia: UIABackend = uia or WindowsUIABackend()
        self.overlay: AssistantOverlayBase = overlay or FakeOverlay()
        self._input_ctrl = input_ctrl
        self._type_char_delay_s = max(0.0, float(type_char_delay_s))

        self._binding: ProcessBinding | None = None
        self._last_obs_seq = 0
        self._last_elements: dict[int, UIAElementRecord] = {}
        self._held_keys: set[str] = set()
        self._held_buttons: set[str] = set()

    def bind_window(self, binding: ProcessBinding | None) -> None:
        """Binds Private mode + background mode explicitly to a target window process instance."""
        self._binding = binding

    def bind_hwnd(self, hwnd: int) -> ProcessBinding | None:
        info = query_window_process_info(hwnd)
        self._binding = info
        return info

    def read_focused_text(self) -> str:
        fn = getattr(self.uia, "read_focused_text", None)
        return str(fn() or "") if callable(fn) else ""

    def _get_input_ctrl(self) -> Any:
        if self._input_ctrl is None:
            from input_control import InputController

            self._input_ctrl = InputController()
        return self._input_ctrl

    async def get_state(self) -> NodeState:
        blocked, reason = await asyncio.to_thread(self._uac_checker)
        locked = bool(blocked and reason in ("secure_desktop", "locked", "elevated_window"))
        self.secure_ok = not blocked
        fg_app, _hwnd = await asyncio.to_thread(self.uia.get_foreground_info)
        if self._binding is not None and fg_app == "":
            fg_app = self._binding.app_name
        return NodeState(
            foreground_app=fg_app,
            held=sorted(self._held_keys | self._held_buttons),
            locked=locked,
        )

    async def observe(
        self,
        *,
        want: str = "both",
        scope: str = "full",
        app: str | None = None,
    ) -> ObserveResult:
        state = await self.get_state()
        if not self.secure_ok or state.locked:
            return ObserveResult(
                seq=self._last_obs_seq,
                frame_jpeg=None,
                elements=[],
                state=state,
                secure_ok=False,
                scope=scope,
            )

        target_hwnd = self._binding.hwnd if self._binding else 0
        elem_records: list[UIAElementRecord] = []
        if want in ("elements", "both"):
            elem_records = await asyncio.to_thread(
                self.uia.enumerate_elements,
                hwnd=target_hwnd,
                scope=scope,
                max_items=80,
            )
            self._last_elements = {e.n: e for e in elem_records}
            if want == "elements":
                self._last_obs_seq += 1

        secure_rects = [e.rect for e in elem_records if e.secure]
        if hasattr(self.overlay, "set_excluded_rects"):
            self.overlay.set_excluded_rects(secure_rects)
        frame_jpeg: bytes | None = None
        if want in ("frame", "both"):
            frame, _changed, err = await asyncio.to_thread(
                self.observer.capture,
                scope=scope,
                binding=self._binding if scope == "private" else None,
                secure_rects=secure_rects,
                force=True,
            )
            if err in ("secure_desktop", "private_no_binding", "private_binding_lost"):
                self.secure_ok = False if err == "secure_desktop" else True
                return ObserveResult(
                    seq=self._last_obs_seq,
                    frame_jpeg=None,
                    elements=[],
                    state=state,
                    secure_ok=False if err == "secure_desktop" else (err != "private_binding_lost"),
                    scope=scope,
                )
            if frame is not None:
                frame_jpeg = frame.jpeg_bytes
                self._last_obs_seq = frame.seq
                self.screen = NodeScreen(width=frame.width, height=frame.height, scale=frame.scale_x)

        node_elems: list[NodeElement] = [e.to_node_element() for e in elem_records]
        return ObserveResult(
            seq=self._last_obs_seq,
            frame_jpeg=frame_jpeg,
            elements=node_elems,
            state=state,
            secure_ok=True,
            scope=scope,
        )

    def _frame_to_screen_xy(self, x: int, y: int, expect_frame_seq: int | None) -> tuple[int, int]:
        frame = (
            self.observer.ring.get(expect_frame_seq)
            if expect_frame_seq is not None
            else self.observer.ring.latest()
        )
        if frame is None:
            return int(x), int(y)
        sx = int(round(frame.origin_x + x * frame.scale_x))
        sy = int(round(frame.origin_y + y * frame.scale_y))
        return sx, sy

    async def _type_text_slowly(self, ctrl: Any, text: str) -> None:
        """Types via SendInput char-by-char with 15 ms pause and AGENT_INJECTED_TAG (Section 10.3)."""
        for ch in text:
            try:
                await asyncio.to_thread(ctrl.type_text, ch, AGENT_INJECTED_TAG)
            except TypeError:
                await asyncio.to_thread(ctrl.type_text, ch)
            if self._type_char_delay_s > 0:
                await asyncio.sleep(self._type_char_delay_s)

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
        if not self.secure_ok or state.locked:
            return ActionResult(
                cmd_id=cmd_id,
                ok=False,
                observed_via="noop",
                error="secure_desktop",
                detail="Blocked by UAC prompt, elevated window, or lock screen.",
            )

        try:
            cmds = parse_command_lines([line], platform="windows", mode=mode, max_commands=1)
        except CommandParseError as exc:
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="bad_command", detail=str(exc))
        cmd = cmds[0]

        # Guide mode: draws overlay annotations cleanly and NEVER acts
        if mode == "guide":
            return await self._handle_guide(cmd_id, cmd, expect_frame_seq)

        # Lookup #N element if referenced
        snap: UIAElementRecord | None = None
        if cmd.element is not None:
            snap = self._last_elements.get(cmd.element)
            if snap is None and isinstance(element, dict) and element.get("n") == cmd.element:
                raw_rect = element.get("rect", {})
                if isinstance(raw_rect, dict):
                    rx = int(raw_rect.get("x", 0))
                    ry = int(raw_rect.get("y", 0))
                    rect = (rx, ry, rx + int(raw_rect.get("w", 0)), ry + int(raw_rect.get("h", 0)))
                else:
                    tup = tuple(int(v) for v in raw_rect)
                    rect = tup if len(tup) == 4 else (0, 0, 0, 0)  # type: ignore[assignment]
                snap = UIAElementRecord(
                    n=int(element["n"]),
                    role=str(element.get("role", "Element")),
                    name=str(element.get("name", "")),
                    rect=rect,  # type: ignore[arg-type]
                    enabled=bool(element.get("enabled", True)),
                    secure=bool(element.get("secure", False)),
                )
            if snap is None:
                return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="stale_target", detail=f"Element #{cmd.element} not found")
            if expect_frame_seq is not None and self._last_obs_seq and expect_frame_seq != self._last_obs_seq:
                pass  # Verification below checks live element properties strictly
            ok, err = await asyncio.to_thread(self.uia.verify_element, snap)
            if not ok:
                return ActionResult(
                    cmd_id=cmd_id,
                    ok=False,
                    observed_via="noop",
                    error=err,
                    detail=f"Element #{snap.n} check failed ({err})",
                )

        # Dry-run: validate everything, highlight on overlay (never over password fields), post ZERO OS input
        if mode == "dry-run":
            if hasattr(self.overlay, "set_excluded_rects"):
                self.overlay.set_excluded_rects([e.rect for e in self._last_elements.values() if e.secure])
            if snap is not None and snap.secure:
                return ActionResult(
                    cmd_id=cmd_id,
                    ok=True,
                    observed_via="dry-run",
                    detail="Dry-run: skipped overlay over password/secure field",
                )
            if snap is not None and any(snap.rect):
                l, t, r, b = snap.rect
                self.overlay.highlight(l, t, max(8, r - l), max(8, b - t), label=f"Would {cmd.verb} #{snap.n}")
            elif cmd.coords:
                sx, sy = self._frame_to_screen_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
                self.overlay.point(sx, sy, label=f"Would {cmd.verb}")
            return ActionResult(
                cmd_id=cmd_id,
                ok=True,
                observed_via="dry-run",
                detail=f"Dry-run: would execute '{cmd.raw}'",
            )

        # Background mode: ONLY UIA patterns on bound elements; pointer/keyboard untouched!
        if mode == "background":
            if snap is None:
                return ActionResult(
                    cmd_id=cmd_id,
                    ok=False,
                    observed_via="noop",
                    error="bad_command",
                    detail="Background mode refuses coordinate/global input; target a #N element or use drive mode.",
                )
            action = {
                "click": "invoke",
                "type": "set_value",
                "scroll": "scroll",
            }.get(cmd.verb)
            if action is None:
                return ActionResult(
                    cmd_id=cmd_id,
                    ok=False,
                    observed_via="noop",
                    error="bad_command",
                    detail=f"Background mode does not support '{cmd.verb}'",
                )
            val = cmd.text if cmd.verb == "type" else (str(cmd.coords[-1]) if cmd.verb == "scroll" and cmd.coords else "")
            ok, via, err, detail = await asyncio.to_thread(self.uia.act_on_element, snap, action, val)
            return ActionResult(cmd_id=cmd_id, ok=ok, observed_via=via, error=err or None, detail=detail)

        # Drive mode: real SendInput through InputController with AGENT_INJECTED_TAG
        if mode == "drive":
            return await self._handle_drive(cmd_id, cmd, snap, expect_frame_seq)

        return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="bad_command", detail=f"Unknown mode {mode}")

    async def _handle_guide(self, cmd_id: str, cmd: Any, expect_frame_seq: int | None) -> ActionResult:
        if hasattr(self.overlay, "set_excluded_rects"):
            self.overlay.set_excluded_rects([e.rect for e in self._last_elements.values() if e.secure])
        if cmd.verb == "clear":
            self.overlay.clear()
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="overlay", detail="Cleared overlay")
        if cmd.verb == "point":
            if cmd.element is not None:
                snap = self._last_elements.get(cmd.element)
                if snap is None:
                    return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="stale_target", detail=f"Element #{cmd.element} missing")
                if snap.secure:
                    return ActionResult(cmd_id=cmd_id, ok=True, observed_via="overlay", detail="Skipped overlay over password field")
                cx = (snap.rect[0] + snap.rect[2]) // 2
                cy = (snap.rect[1] + snap.rect[3]) // 2
                self.overlay.point(cx, cy, label=cmd.text or snap.name)
            else:
                sx, sy = self._frame_to_screen_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
                self.overlay.point(sx, sy, label=cmd.text)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="overlay", detail="Drew pointer annotation")
        if cmd.verb == "circle":
            sx, sy = self._frame_to_screen_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
            self.overlay.circle(sx, sy, int(cmd.coords[2]), label=cmd.text)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="overlay", detail="Drew circle annotation")
        if cmd.verb == "arrow":
            x1, y1 = self._frame_to_screen_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
            x2, y2 = self._frame_to_screen_xy(cmd.coords[2], cmd.coords[3], expect_frame_seq)
            self.overlay.arrow(x1, y1, x2, y2, label=cmd.text)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="overlay", detail="Drew arrow annotation")
        if cmd.verb == "highlight":
            x, y = self._frame_to_screen_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
            frame = self.observer.ring.latest()
            w = int(round(cmd.coords[2] * (frame.scale_x if frame else 1.0)))
            h = int(round(cmd.coords[3] * (frame.scale_y if frame else 1.0)))
            self.overlay.highlight(x, y, w, h, label=cmd.text)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="overlay", detail="Drew highlight box")
        return ActionResult(
            cmd_id=cmd_id,
            ok=False,
            observed_via="noop",
            error="denied",
            detail="Guide mode never acts on the desktop.",
        )

    async def _handle_drive(
        self,
        cmd_id: str,
        cmd: Any,
        snap: UIAElementRecord | None,
        expect_frame_seq: int | None,
    ) -> ActionResult:
        ctrl = self._get_input_ctrl()

        if cmd.verb == "type":
            if snap is not None:
                await asyncio.to_thread(self.uia.act_on_element, snap, "focus", "")
            await self._type_text_slowly(ctrl, cmd.text)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Typed {len(cmd.text)} chars")

        async def _call_tagged(fn: Any, *a: Any) -> None:
            try:
                await asyncio.to_thread(fn, *a, AGENT_INJECTED_TAG)
            except TypeError:
                await asyncio.to_thread(fn, *a)

        if cmd.verb == "press":
            keys = [_map_key_for_input(k) for k in cmd.key_chord]
            if len(keys) == 1:
                await _call_tagged(ctrl.press_key, keys[0])
            else:
                await _call_tagged(ctrl.hotkey, keys)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Pressed {'+'.join(keys)}")

        if cmd.verb == "hold":
            k = _map_key_for_input(cmd.key_chord[0])
            await _call_tagged(ctrl.key_down, k)
            self._held_keys.add(k)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Held {k}")

        if cmd.verb == "release":
            k = _map_key_for_input(cmd.key_chord[0])
            await _call_tagged(ctrl.key_up, k)
            self._held_keys.discard(k)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Released {k}")

        if cmd.verb == "mousedown":
            await _call_tagged(ctrl.mouse_down, cmd.button)
            self._held_buttons.add(cmd.button)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Mouse down ({cmd.button})")

        if cmd.verb == "mouseup":
            await _call_tagged(ctrl.mouse_up, cmd.button)
            self._held_buttons.discard(cmd.button)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Mouse up ({cmd.button})")

        if cmd.verb in ("click", "double", "triple", "move"):
            if snap is not None:
                sx = (snap.rect[0] + snap.rect[2]) // 2
                sy = (snap.rect[1] + snap.rect[3]) // 2
            else:
                sx, sy = self._frame_to_screen_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
            try:
                await asyncio.to_thread(ctrl.move_abs_px, sx, sy, AGENT_INJECTED_TAG)
            except AttributeError:
                await asyncio.to_thread(ctrl.move, sx, sy, 1, 1, 0, 0)
            if cmd.verb == "move":
                return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Moved to ({sx}, {sy})")
            if cmd.verb == "double":
                try:
                    await asyncio.to_thread(ctrl.double_click, "left", AGENT_INJECTED_TAG)
                except TypeError:
                    await asyncio.to_thread(ctrl.double_click)
                return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Double clicked ({sx}, {sy})")
            if cmd.verb == "triple":
                if hasattr(ctrl, "triple_click"):
                    try:
                        await asyncio.to_thread(ctrl.triple_click, "left", AGENT_INJECTED_TAG)
                    except TypeError:
                        await asyncio.to_thread(ctrl.triple_click)
                else:
                    for _ in range(3):
                        await _call_tagged(ctrl.click, "left")
                return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Triple clicked ({sx}, {sy})")
            await _call_tagged(ctrl.click, cmd.button)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Clicked {cmd.button} ({sx}, {sy})")

        if cmd.verb == "drag":
            x1, y1 = self._frame_to_screen_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
            x2, y2 = self._frame_to_screen_xy(cmd.coords[2], cmd.coords[3], expect_frame_seq)
            ctrl_move = getattr(ctrl, "move_abs_px", None)
            btn = cmd.button if cmd.button in ("left", "right") else "left"
            if ctrl_move:
                await asyncio.to_thread(ctrl_move, x1, y1, AGENT_INJECTED_TAG)
            await _call_tagged(ctrl.mouse_down, btn)
            self._held_buttons.add(btn)
            if ctrl_move:
                # Smooth multi-step interpolated drag so Windows sliders, scrollbars & selections track cleanly
                drag_steps = 8
                for i in range(1, drag_steps + 1):
                    ix = int(round(x1 + (x2 - x1) * (i / drag_steps)))
                    iy = int(round(y1 + (y2 - y1) * (i / drag_steps)))
                    await asyncio.to_thread(ctrl_move, ix, iy, AGENT_INJECTED_TAG)
                    await asyncio.sleep(0.015)
            await _call_tagged(ctrl.mouse_up, btn)
            self._held_buttons.discard(btn)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail=f"Dragged {btn} ({x1},{y1})->({x2},{y2})")

        if cmd.verb == "scroll":
            if snap is not None:
                dx, dy = cmd.coords[0], cmd.coords[1]
            else:
                sx, sy = self._frame_to_screen_xy(cmd.coords[0], cmd.coords[1], expect_frame_seq)
                if hasattr(ctrl, "move_abs_px"):
                    await asyncio.to_thread(ctrl.move_abs_px, sx, sy, AGENT_INJECTED_TAG)
                dx, dy = cmd.coords[2], cmd.coords[3]
            if dy:
                await _call_tagged(ctrl.scroll, dy)
            if dx:
                await _call_tagged(ctrl.hscroll, dx)
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="input-events", detail="Scrolled")

        return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="bad_command", detail=f"Unhandled drive verb {cmd.verb}")

    async def stop(self, *, scope: str = "escape") -> list[str]:
        released: list[str] = []
        self.overlay.clear()
        ctrl = self._input_ctrl
        for b in list(self._held_buttons):
            if ctrl is not None:
                try:
                    await asyncio.to_thread(ctrl.mouse_up, b)
                except Exception:
                    pass
            self._held_buttons.discard(b)
            released.append(f"mouse:{b}")
        for k in list(self._held_keys):
            if ctrl is not None:
                try:
                    await asyncio.to_thread(ctrl.key_up, k)
                except Exception:
                    pass
            self._held_keys.discard(k)
            released.append(f"key:{k}")
        return released
