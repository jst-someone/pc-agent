"""Device node abstractions, registry, and scripted FakeNode for tests."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class NodeScreen:
    width: int = 1920
    height: int = 1080
    scale: float = 1.0


@dataclass(frozen=True)
class NodeElement:
    n: int
    role: str
    name: str
    rect: dict[str, int]
    enabled: bool = True
    secure: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "role": self.role,
            "name": self.name,
            "rect": dict(self.rect),
            "enabled": self.enabled,
            "secure": self.secure,
        }


@dataclass
class NodeState:
    foreground_app: str = ""
    held: list[str] = field(default_factory=list)
    locked: bool = False


@dataclass
class ObserveResult:
    seq: int
    frame_jpeg: bytes | None = None
    elements: list[NodeElement] = field(default_factory=list)
    state: NodeState = field(default_factory=NodeState)
    secure_ok: bool = True
    scope: str = "full"


@dataclass
class ActionResult:
    cmd_id: str
    ok: bool
    observed_via: str = "noop"
    error: str | None = None
    detail: str = ""


class BaseNode(ABC):
    """Abstract controllable device node (`windows` or `android`)."""

    device_id: str
    platform: str
    capabilities: tuple[str, ...]
    screen: NodeScreen
    secure_ok: bool = True
    online: bool = True
    adb_fallback: bool = False

    @property
    def node_kind(self) -> str:
        return "pc" if self.platform == "windows" else "android"

    @abstractmethod
    async def observe(self, *, want: str = "both", scope: str = "full", app: str | None = None) -> ObserveResult:
        """Captures current screen frame and/or numbered elements."""

    @abstractmethod
    async def act(
        self,
        *,
        cmd_id: str,
        line: str,
        mode: str = "dry-run",
        element: dict[str, Any] | None = None,
        expect_frame_seq: int | None = None,
    ) -> ActionResult:
        """Executes one validated command line according to the active mode."""

    @abstractmethod
    async def get_state(self) -> NodeState:
        """Returns foreground app, held inputs, and lock status."""

    @abstractmethod
    async def stop(self, *, scope: str = "escape") -> list[str]:
        """Cancels running work and releases any held keys/buttons."""

    def to_hello_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "platform": self.platform,
            "capabilities": list(self.capabilities),
            "screen": {
                "w": self.screen.width,
                "h": self.screen.height,
                "scale": self.screen.scale,
            },
            "secure_ok": self.secure_ok,
        }

    def to_session_summary(self) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "device_id": self.device_id,
            "platform": self.platform,
            "online": self.online,
            "capabilities": list(self.capabilities),
        }
        if self.adb_fallback:
            summary["adb_fallback"] = True
        return summary
        if self.adb_fallback:
            summary["adb_fallback"] = True
        return summary


class FakeNode(BaseNode):
    """In-memory device node for deterministic tests without real capture or input."""

    def __init__(
        self,
        device_id: str = "pc-local",
        *,
        platform: str = "windows",
        capabilities: tuple[str, ...] | None = None,
        screen: NodeScreen | None = None,
        adb_fallback: bool = False,
    ) -> None:
        self.device_id = device_id
        self.platform = platform
        self.capabilities = capabilities or (
            ("ax", "screenshot", "input", "overlay")
            if platform == "windows"
            else ("ax", "screenshot", "gestures")
        )
        self.screen = screen or (
            NodeScreen(1920, 1080, 1.0) if platform == "windows" else NodeScreen(1080, 2400, 2.75)
        )
        self.secure_ok = True
        self.online = True
        self.adb_fallback = adb_fallback

        self.frame_seq = 1
        self.fake_frame = b"\xff\xd8\xff\xe0FAKEJPEG\xff\xd9"
        self.elements: list[NodeElement] = []
        self.foreground_app = ""
        self.locked = False
        self.held: list[str] = []
        self.next_error: str | None = None
        self.observed_log: list[dict[str, Any]] = []
        self.actions_log: list[dict[str, Any]] = []

    async def observe(self, *, want: str = "both", scope: str = "full", app: str | None = None) -> ObserveResult:
        self.observed_log.append({"want": want, "scope": scope, "app": app})
        if self.locked:
            return ObserveResult(
                seq=self.frame_seq,
                frame_jpeg=None,
                elements=[],
                state=NodeState(foreground_app=self.foreground_app, held=list(self.held), locked=True),
                secure_ok=False,
                scope=scope,
            )
        frame = self.fake_frame if want in ("frame", "both") else None
        elems = list(self.elements) if want in ("elements", "both") else []
        return ObserveResult(
            seq=self.frame_seq,
            frame_jpeg=frame,
            elements=elems,
            state=NodeState(foreground_app=self.foreground_app, held=list(self.held), locked=self.locked),
            secure_ok=self.secure_ok,
            scope=scope,
        )

    async def act(
        self,
        *,
        cmd_id: str,
        line: str,
        mode: str = "dry-run",
        element: dict[str, Any] | None = None,
        expect_frame_seq: int | None = None,
    ) -> ActionResult:
        self.actions_log.append(
            {
                "cmd_id": cmd_id,
                "line": line,
                "mode": mode,
                "element": dict(element) if element is not None else None,
                "expect_frame_seq": expect_frame_seq,
            }
        )
        if self.locked:
            err = "secure_desktop" if self.platform == "windows" else "paused"
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error=err, detail="Device locked")
        if self.next_error is not None:
            err = self.next_error
            self.next_error = None
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error=err, detail=f"Simulated {err}")
        if expect_frame_seq is not None and expect_frame_seq != self.frame_seq:
            return ActionResult(
                cmd_id=cmd_id,
                ok=False,
                observed_via="noop",
                error="stale_target",
                detail="Frame sequence mismatch",
            )
        if mode == "guide":
            return ActionResult(cmd_id=cmd_id, ok=False, observed_via="noop", error="denied", detail="Guide mode never acts")
        if mode == "dry-run":
            return ActionResult(cmd_id=cmd_id, ok=True, observed_via="dry-run", detail=f"Would run: {line}")
        if mode == "background" and "#" not in line:
            return ActionResult(
                cmd_id=cmd_id,
                ok=False,
                observed_via="noop",
                error="bad_command",
                detail="Background mode refuses coordinate input",
            )
        if element is not None and element.get("secure"):
            return ActionResult(
                cmd_id=cmd_id,
                ok=False,
                observed_via="noop",
                error="secure_field",
                detail="Refused password/secure element",
            )
        via = "ax-press" if mode == "background" else "input-events"
        return ActionResult(cmd_id=cmd_id, ok=True, observed_via=via, detail=f"Executed: {line}")

    async def get_state(self) -> NodeState:
        return NodeState(foreground_app=self.foreground_app, held=list(self.held), locked=self.locked)

    async def stop(self, *, scope: str = "escape") -> list[str]:
        released = list(self.held)
        self.held.clear()
        return released


class NodeRegistry:
    """Tracks online PC and Android nodes and resolves device aliases."""

    def __init__(self, aliases: dict[str, str] | None = None) -> None:
        self._nodes: dict[str, BaseNode] = {}
        self._aliases: dict[str, str] = {
            str(k).strip().lower(): str(v).strip()
            for k, v in (aliases or {}).items()
            if str(k).strip() and str(v).strip()
        }

    def register(self, node: BaseNode) -> None:
        self._nodes[node.device_id] = node

    def unregister(self, device_id: str) -> BaseNode | None:
        return self._nodes.pop(device_id, None)

    def set_alias(self, alias: str, device_id: str) -> None:
        clean = alias.strip().lower()
        if clean and device_id.strip():
            self._aliases[clean] = device_id.strip()

    def set_aliases(self, aliases: dict[str, str]) -> None:
        for k, v in aliases.items():
            self.set_alias(k, v)

    def get(self, device_id: str) -> BaseNode | None:
        return self._nodes.get(device_id)

    def list_nodes(self) -> list[BaseNode]:
        return list(self._nodes.values())

    def resolve(self, target: str | None = None, *, default_device_id: str | None = None) -> BaseNode | None:
        key = (target or "").strip()
        if not key:
            if default_device_id and default_device_id in self._nodes:
                return self._nodes[default_device_id]
            return next(iter(self._nodes.values()), None)

        if key in self._nodes:
            return self._nodes[key]

        low = key.lower()
        alias_id = self._aliases.get(low)
        if alias_id and alias_id in self._nodes:
            return self._nodes[alias_id]

        if low in ("pc", "laptop", "desktop", "computer", "windows"):
            for n in self._nodes.values():
                if n.platform == "windows":
                    return n
        if low in ("phone", "mobile", "android"):
            for n in self._nodes.values():
                if n.platform == "android" and not n.adb_fallback:
                    return n
            for n in self._nodes.values():
                if n.platform == "android":
                    return n
        return None
