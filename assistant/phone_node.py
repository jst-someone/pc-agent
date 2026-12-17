"""Live Android Phone Node proxy over the existing WebSocket + optional ADB fallback."""
from __future__ import annotations

import asyncio
from collections import deque
import time
from typing import Any, Awaitable, Callable
import uuid

from assistant.nodes import ActionResult, BaseNode, NodeElement, NodeScreen, NodeState, ObserveResult
from assistant.protocol import make_envelope


class RemotePhoneNode(BaseNode):
    """Proxies `node.*` observe/act/state/stop and phone tool RPCs to connected Android app."""

    def __init__(
        self,
        device_id: str,
        *,
        send_json_fn: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        adb_fallback_node: BaseNode | None = None,
        rpc_timeout_s: float = 8.0,
    ) -> None:
        self.device_id = device_id
        self.platform = "android"
        self.capabilities: tuple[str, ...] = ()
        self.screen = NodeScreen(width=1080, height=2400, scale=1.0)
        self.secure_ok = True
        self.online = True
        self.adb_fallback = False

        self._send_json_fn = send_json_fn
        self._adb_fallback_node = adb_fallback_node
        self._rpc_timeout_s = float(rpc_timeout_s)

        self._seq = 0
        self._state = NodeState(foreground_app="", held=[], locked=False)
        self._elements: list[NodeElement] = []
        self._frame_ring: deque[dict[str, Any]] = deque(maxlen=8)
        self._pending_frame_meta: dict[str, Any] | None = None
        self._latest_frame_jpeg: bytes | None = None
        self._observe_waiters: list[asyncio.Future[dict[str, Any]]] = []
        self._want_frame_on_observe: bool = False
        self._pending_acts: dict[str, asyncio.Future[ActionResult]] = {}
        self._pending_tools: dict[str, asyncio.Future[dict[str, Any]]] = {}

    def set_sender(self, fn: Callable[[dict[str, Any]], Awaitable[None]] | None) -> None:
        self._send_json_fn = fn

    def set_adb_fallback(self, node: BaseNode | None) -> None:
        self._adb_fallback_node = node

    @property
    def has_accessibility(self) -> bool:
        return "ax" in self.capabilities

    async def _send_env(self, msg_type: str, data: dict[str, Any]) -> bool:
        if self._send_json_fn is None:
            return False
        env = make_envelope(
            msg_type,
            f"{msg_type.replace('.', '-')}-{uuid.uuid4().hex[:8]}",
            data,
            session="",
            ts=time.time(),
        )
        await self._send_json_fn(env)
        return True

    # ---- Incoming phone -> hub notifications ----

    def on_node_hello(self, data: dict[str, Any]) -> None:
        caps = tuple(str(c) for c in (data.get("capabilities") or ()))
        self.capabilities = caps
        scr = data.get("screen") or {}
        if isinstance(scr, dict):
            self.screen = NodeScreen(
                width=max(1, int(scr.get("w") or self.screen.width)),
                height=max(1, int(scr.get("h") or self.screen.height)),
                scale=float(scr.get("scale") or self.screen.scale or 1.0),
            )
        self.secure_ok = bool(data.get("secure_ok", True))

    def on_node_state(self, data: dict[str, Any]) -> None:
        self._state = NodeState(
            foreground_app=str(data.get("foreground_app") or ""),
            held=[str(h) for h in (data.get("held") or ())],
            locked=bool(data.get("locked", False)),
        )

    def on_node_frame_meta(self, data: dict[str, Any]) -> None:
        self._pending_frame_meta = dict(data)
        # If frame wasn't captured because screen is secure/black, resolve observe immediately
        if not bool(data.get("captured", True)):
            self.secure_ok = False
            self._latest_frame_jpeg = None
            self._resolve_observe({"meta": data, "frame_jpeg": None})

    def on_screen_frame(self, ts: float, seq: int, jpeg_bytes: bytes) -> None:
        meta = self._pending_frame_meta or {}
        self._pending_frame_meta = None
        if jpeg_bytes:
            self._latest_frame_jpeg = jpeg_bytes
            self._seq = max(self._seq, int(seq or meta.get("seq") or (self._seq + 1)))
            self._frame_ring.append({
                "seq": self._seq,
                "ts": ts,
                "jpeg": jpeg_bytes,
                "w": int(meta.get("width") or self.screen.width),
                "h": int(meta.get("height") or self.screen.height),
            })
        self._resolve_observe({"meta": meta, "frame_jpeg": jpeg_bytes or None})

    def on_node_elements(self, data: dict[str, Any]) -> None:
        self._seq = max(self._seq, int(data.get("seq") or (self._seq + 1)))
        elems: list[NodeElement] = []
        for item in data.get("items") or ():
            if not isinstance(item, dict):
                continue
            raw_rect = item.get("rect") or {}
            if isinstance(raw_rect, dict):
                rect = {
                    "x": int(raw_rect.get("x", raw_rect.get("left", 0))),
                    "y": int(raw_rect.get("y", raw_rect.get("top", 0))),
                    "w": int(raw_rect.get("w", max(0, int(raw_rect.get("right", 0)) - int(raw_rect.get("left", 0))))),
                    "h": int(raw_rect.get("h", max(0, int(raw_rect.get("bottom", 0)) - int(raw_rect.get("top", 0))))),
                }
            else:
                rect = {"x": 0, "y": 0, "w": 0, "h": 0}
            secure = bool(item.get("secure", False))
            elems.append(
                NodeElement(
                    n=int(item["n"]),
                    role=str(item.get("role") or "View"),
                    name="" if secure else str(item.get("name") or ""),
                    rect=rect,
                    enabled=bool(item.get("enabled", True)),
                    secure=secure,
                )
            )
        self._elements = elems
        if not self._want_frame_on_observe:
            self._resolve_observe({"elements_seq": self._seq})

    def _resolve_observe(self, payload: dict[str, Any]) -> None:
        for fut in list(self._observe_waiters):
            if not fut.done():
                fut.set_result(payload)

    def on_node_result(self, data: dict[str, Any]) -> None:
        cid = str(data.get("cmd_id") or "")
        fut = self._pending_acts.pop(cid, None)
        if fut is not None and not fut.done():
            fut.set_result(
                ActionResult(
                    cmd_id=cid,
                    ok=bool(data.get("ok", False)),
                    observed_via=str(data.get("observed_via") or "noop"),
                    error=data.get("error"),
                    detail=str(data.get("detail") or ""),
                )
            )

    def on_node_nack(self, data: dict[str, Any]) -> None:
        reason = str(data.get("scope") or "escape")
        for cid, fut in list(self._pending_acts.items()):
            self._pending_acts.pop(cid, None)
            if not fut.done():
                fut.set_result(ActionResult(cmd_id=cid, ok=False, observed_via="noop", error="paused", detail=f"Stopped ({reason})"))

    def on_tool_result(self, data: dict[str, Any]) -> None:
        req_id = str(data.get("req_id") or "")
        fut = self._pending_tools.pop(req_id, None)
        if fut is not None and not fut.done():
            fut.set_result(dict(data))

    # ---- BaseNode contract ----

    async def get_state(self) -> NodeState:
        return self._state

    async def observe(
        self,
        *,
        want: str = "both",
        scope: str = "full",
        app: str | None = None,
    ) -> ObserveResult:
        if not self.has_accessibility and self._adb_fallback_node is not None and want in ("frame", "both"):
            return await self._adb_fallback_node.observe(want=want, scope=scope, app=app)

        if self._send_json_fn is None:
            return ObserveResult(seq=self._seq, frame_jpeg=None, elements=list(self._elements), state=self._state, secure_ok=self.secure_ok, scope=scope)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._observe_waiters.append(fut)
        self._want_frame_on_observe = want in ("frame", "both") and ("screenshot" in self.capabilities)
        try:
            payload: dict[str, Any] = {"want": want, "scope": scope, "region": None}
            if app:
                payload["app"] = app
            await self._send_env("node.observe", payload)
            res = await asyncio.wait_for(fut, timeout=self._rpc_timeout_s)
            frame_jpeg = res.get("frame_jpeg") if isinstance(res, dict) else None
            if want in ("frame", "both") and frame_jpeg is None:
                frame_jpeg = self._latest_frame_jpeg
            return ObserveResult(
                seq=self._seq,
                frame_jpeg=frame_jpeg if want in ("frame", "both") else None,
                elements=list(self._elements) if want in ("elements", "both") else [],
                state=self._state,
                secure_ok=self.secure_ok,
                scope=scope,
            )
        except (asyncio.TimeoutError, Exception):
            return ObserveResult(
                seq=self._seq,
                frame_jpeg=self._latest_frame_jpeg if want in ("frame", "both") else None,
                elements=list(self._elements) if want in ("elements", "both") else [],
                state=self._state,
                secure_ok=self.secure_ok,
                scope=scope,
            )
        finally:
            if fut in self._observe_waiters:
                self._observe_waiters.remove(fut)
            self._want_frame_on_observe = False

    async def act(
        self,
        *,
        cmd_id: str,
        line: str,
        mode: str = "dry-run",
        element: dict[str, Any] | None = None,
        expect_frame_seq: int | None = None,
    ) -> ActionResult:
        if not self.has_accessibility and self._adb_fallback_node is not None:
            return await self._adb_fallback_node.act(
                cmd_id=cmd_id,
                line=line,
                mode=mode,
                element=element,
                expect_frame_seq=expect_frame_seq,
            )

        if self._state.locked:
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="secure_desktop", detail="Phone screen is locked.")

        if self._send_json_fn is None:
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="no_target", detail="Phone socket not connected.")

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[ActionResult] = loop.create_future()
        self._pending_acts[cmd_id] = fut
        try:
            elem_payload = None
            if element is not None:
                raw_rect = element.get("rect") if isinstance(element.get("rect"), dict) else {}
                elem_payload = {
                    "n": int(element.get("n", 0)),
                    "role": str(element.get("role") or "View"),
                    "name": "" if bool(element.get("secure", False)) else str(element.get("name") or ""),
                    "rect": {
                        "x": int(raw_rect.get("x", 0)),
                        "y": int(raw_rect.get("y", 0)),
                        "w": max(0, int(raw_rect.get("w", 0))),
                        "h": max(0, int(raw_rect.get("h", 0))),
                    },
                    "enabled": bool(element.get("enabled", True)),
                    "secure": bool(element.get("secure", False)),
                }
            data: dict[str, Any] = {
                "cmd_id": cmd_id,
                "line": line,
                "mode": mode,
                "element": elem_payload,
                "expect_frame_seq": int(expect_frame_seq) if expect_frame_seq is not None else None,
            }
            await self._send_env("node.act", data)
            return await asyncio.wait_for(fut, timeout=self._rpc_timeout_s)
        except asyncio.TimeoutError:
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="paused", detail="Phone action timed out.")
        finally:
            self._pending_acts.pop(cmd_id, None)

    async def stop(self, *, scope: str = "escape") -> list[str]:
        self.on_node_nack({"scope": scope})
        if self._send_json_fn is not None:
            try:
                await self._send_env("ai.stop", {"scope": "all", "reason": f"node_stop:{scope}"})
            except Exception:
                pass
        if self._adb_fallback_node is not None:
            try:
                await self._adb_fallback_node.stop(scope=scope)
            except Exception:
                pass
        return []

    # ---- Phone Tier 2 tool RPC dispatcher ----

    async def dispatch_tool(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self._send_json_fn is None:
            return {"ok": False, "error": "phone_disconnected", "message": "Phone is not connected."}
        req_id = f"pt-{uuid.uuid4().hex[:8]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_tools[req_id] = fut
        try:
            await self._send_json_fn({
                "type": "ai_android_tool",
                "req_id": req_id,
                "tool": tool_name,
                "args": dict(args),
            })
            return await asyncio.wait_for(fut, timeout=self._rpc_timeout_s)
        except asyncio.TimeoutError:
            return {"ok": False, "error": "phone_timeout", "message": f"Phone did not respond to {tool_name}."}
        finally:
            self._pending_tools.pop(req_id, None)
