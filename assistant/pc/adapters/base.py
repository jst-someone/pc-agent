"""Phase 9.1: Application adapter interface, L1->L2->L3 dispatcher, discovery, and registry."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import sys
from typing import Any, Callable, Iterable, Literal, Sequence

from assistant.tools import RiskLevel, ToolContext, ToolRegistry, ToolResult, ToolSpec, _schema_obj

log = logging.getLogger("assistant.adapters")

Layer = Literal["L1", "L2", "L3"]
ALL_LAYERS: tuple[Layer, ...] = ("L1", "L2", "L3")


@dataclass(frozen=True)
class AdapterActionSpec:
    """Declares an adapter action, its supported layers, risk tier, and parameter schema."""

    name: str
    description: str
    risk: RiskLevel = "R1"
    always_confirm: bool = False
    layers: tuple[Layer, ...] = ALL_LAYERS
    parameters: dict[str, Any] = field(default_factory=lambda: _schema_obj({}))


@dataclass(frozen=True)
class AdapterResult:
    """Outcome of running an adapter action through L1 -> L2 -> L3 with verification."""

    ok: bool
    adapter_id: str
    action: str
    layer_used: Layer | None
    attempted_layers: tuple[Layer, ...]
    verified: bool
    detail: str
    data: Any = None
    error: str = ""
    untrusted: bool = True

    def to_tool_result(self) -> ToolResult:
        return ToolResult(
            ok=self.ok and self.verified,
            data={
                "adapter": self.adapter_id,
                "action": self.action,
                "layer_used": self.layer_used,
                "attempted_layers": list(self.attempted_layers),
                "verified": self.verified,
                "payload": self.data,
            },
            message=self.detail,
            error=self.error,
            untrusted=self.untrusted,
        )


@dataclass(frozen=True)
class AppDiscoveryEntry:
    """Installed or running application discovered on the host."""

    app_id: str
    display_name: str
    executable: str = ""
    source: Literal["start_menu", "app_paths", "running_window", "builtin"] = "builtin"
    process_name: str = ""


class AppAdapter(ABC):
    """Application adapter executing actions in strict order: L1 -> L2 -> L3."""

    adapter_id: str = "base"
    display_name: str = "Base App"

    @abstractmethod
    def matches(self, process_name: str, window_title: str = "") -> bool:
        """Returns True if this adapter handles the given process or window."""

    @abstractmethod
    def capabilities(self) -> tuple[AdapterActionSpec, ...]:
        """Lists supported actions with risk tiers and layer coverage."""

    def risk_metadata(self, action: str) -> dict[str, Any]:
        """Feeds `assistant/gate.py` with risk tier & confirmation requirement."""
        spec = next((c for c in self.capabilities() if c.name == action), None)
        if spec is None:
            return {"risk": "R2", "always_confirm": True, "adapter": self.adapter_id, "action": action}
        return {
            "risk": spec.risk,
            "always_confirm": spec.always_confirm or spec.risk == "R3",
            "adapter": self.adapter_id,
            "action": spec.name,
            "layers": list(spec.layers),
        }

    def open(self, target: str = "", *, enabled_layers: Sequence[Layer] = ALL_LAYERS) -> AdapterResult:
        """Convenience wrapper to launch/open the app or a target."""
        return self.execute("open", {"target": target}, enabled_layers=enabled_layers)

    @abstractmethod
    def _try_layer(self, layer: Layer, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
        """Attempts a single layer (`L1`, `L2`, or `L3`). Returns `(ok, detail, data)`."""

    def verify(self, action: str, params: dict[str, Any], raw_data: Any = None) -> tuple[bool, str]:
        """Post-action verification hook (Phase 8 verifier integration point)."""
        return True, f"verified {self.adapter_id}.{action}"

    def execute(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        enabled_layers: Sequence[Layer] = ALL_LAYERS,
        master_switch_on: bool = True,
        confirm_granted: bool = False,
    ) -> AdapterResult:
        """Executes an action trying L1 -> L2 -> L3 in strict order with logging and verification."""
        if not master_switch_on:
            return AdapterResult(
                ok=False,
                adapter_id=self.adapter_id,
                action=action,
                layer_used=None,
                attempted_layers=(),
                verified=False,
                detail="Assistant master switch is OFF",
                error="assistant_disabled",
            )

        meta = self.risk_metadata(action)
        if meta["always_confirm"] and not confirm_granted:
            return AdapterResult(
                ok=False,
                adapter_id=self.adapter_id,
                action=action,
                layer_used=None,
                attempted_layers=(),
                verified=False,
                detail=f"Action {self.adapter_id}.{action} ({meta['risk']}) requires confirmation",
                error="confirmation_required",
            )

        spec = next((c for c in self.capabilities() if c.name == action), None)
        allowed_set = set(enabled_layers)
        candidate_layers = [lyr for lyr in ALL_LAYERS if lyr in allowed_set and (spec is None or lyr in spec.layers)]
        if not candidate_layers:
            return AdapterResult(
                ok=False,
                adapter_id=self.adapter_id,
                action=action,
                layer_used=None,
                attempted_layers=(),
                verified=False,
                detail=f"No enabled layer available for {self.adapter_id}.{action}",
                error="no_layer_enabled",
            )

        attempted: list[Layer] = []
        last_err = ""
        payload = dict(params or {})

        for layer in candidate_layers:
            attempted.append(layer)
            log.info("adapter %s.%s trying %s", self.adapter_id, action, layer)
            try:
                ok, detail, data = self._try_layer(layer, action, payload)
            except PermissionError as exc:
                return AdapterResult(
                    ok=False,
                    adapter_id=self.adapter_id,
                    action=action,
                    layer_used=layer,
                    attempted_layers=tuple(attempted),
                    verified=False,
                    detail=str(exc),
                    error="permission_denied",
                )
            except Exception as exc:
                last_err = f"{layer}: {exc}"
                log.warning("adapter %s.%s %s failed: %s", self.adapter_id, action, layer, exc)
                continue

            if ok:
                verified, v_detail = self.verify(action, payload, data)
                log.info(
                    "adapter %s.%s succeeded via %s (verified=%s)",
                    self.adapter_id,
                    action,
                    layer,
                    verified,
                )
                return AdapterResult(
                    ok=True,
                    adapter_id=self.adapter_id,
                    action=action,
                    layer_used=layer,
                    attempted_layers=tuple(attempted),
                    verified=verified,
                    detail=f"{detail} [{layer}; {v_detail}]",
                    data=data,
                    error="" if verified else "verification_failed",
                )
            last_err = f"{layer}: {detail}"

        return AdapterResult(
            ok=False,
            adapter_id=self.adapter_id,
            action=action,
            layer_used=None,
            attempted_layers=tuple(attempted),
            verified=False,
            detail=f"All layers failed for {self.adapter_id}.{action}",
            error=last_err or "all_layers_failed",
        )


class GenericUiaAdapter(AppAdapter):
    """Default L2 UI Automation fallback adapter."""

    adapter_id = "generic_uia"
    display_name = "Generic UI Automation"

    def __init__(self, uia_fn: Callable[[str, dict[str, Any]], tuple[bool, str, Any]] | None = None) -> None:
        self._uia_fn = uia_fn

    def matches(self, process_name: str, window_title: str = "") -> bool:
        return True

    def capabilities(self) -> tuple[AdapterActionSpec, ...]:
        return (
            AdapterActionSpec("click_element", "Click element via UIA", risk="R1", layers=("L2",)),
            AdapterActionSpec("set_text", "Set element text via UIA", risk="R1", layers=("L2",)),
            AdapterActionSpec("inspect", "Enumerate UIA elements", risk="R0", layers=("L2",)),
        )

    def _try_layer(self, layer: Layer, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
        if layer != "L2":
            return False, "layer not supported", None
        if self._uia_fn is not None:
            return self._uia_fn(action, params)
        return False, "no UIA backend attached", None


class GenericVisionAdapter(AppAdapter):
    """Default L3 vision + mouse/keyboard fallback adapter."""

    adapter_id = "generic_vision"
    display_name = "Generic Vision Fallback"

    def __init__(self, vision_fn: Callable[[str, dict[str, Any]], tuple[bool, str, Any]] | None = None) -> None:
        self._vision_fn = vision_fn

    def matches(self, process_name: str, window_title: str = "") -> bool:
        return True

    def capabilities(self) -> tuple[AdapterActionSpec, ...]:
        return (
            AdapterActionSpec("click_visual", "Click target located via vision", risk="R1", layers=("L3",)),
            AdapterActionSpec("type_visual", "Type text after visual focus", risk="R1", layers=("L3",)),
            AdapterActionSpec("open", "Open via visual fallback", risk="R1", layers=("L3",)),
        )

    def _try_layer(self, layer: Layer, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
        if layer != "L3":
            return False, "layer not supported", None
        if self._vision_fn is not None:
            return self._vision_fn(action, params)
        return False, "no vision backend attached", None


class FakeAppAdapter(AppAdapter):
    """Deterministic test adapter recording layer attempts and verify calls."""

    adapter_id = "fake_app"
    display_name = "Fake App"

    def __init__(
        self,
        *,
        failing_layers: Iterable[Layer] = (),
        verify_ok: bool = True,
    ) -> None:
        self.failing_layers = set(failing_layers)
        self.verify_ok = verify_ok
        self.history: list[tuple[Layer, str, dict[str, Any]]] = []

    def matches(self, process_name: str, window_title: str = "") -> bool:
        return "fake" in (process_name or "").lower() or "fake" in (window_title or "").lower()

    def capabilities(self) -> tuple[AdapterActionSpec, ...]:
        return (
            AdapterActionSpec("open", "Open fake app", risk="R1", layers=("L1", "L2", "L3")),
            AdapterActionSpec("delete_item", "Delete item (R3)", risk="R3", always_confirm=True, layers=("L1", "L2")),
        )

    def _try_layer(self, layer: Layer, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
        self.history.append((layer, action, dict(params)))
        if layer in self.failing_layers:
            return False, f"simulated {layer} failure", None
        return True, f"fake {action} via {layer}", {"layer": layer, "action": action}

    def verify(self, action: str, params: dict[str, Any], raw_data: Any = None) -> tuple[bool, str]:
        if self.verify_ok:
            return True, f"fake verified {action}"
        return False, f"fake verification failed for {action}"


def _default_windows_discovery() -> list[AppDiscoveryEntry]:
    """Lazily scans Start-menu shortcuts and App Paths registry keys on Windows."""
    if sys.platform != "win32":
        return []
    entries: list[AppDiscoveryEntry] = []
    seen: set[str] = set()

    # 1. Start-menu shortcuts (.lnk)
    roots = [
        Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    ]
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                name = lnk.stem
                key = name.lower()
                if key in seen:
                    continue
                seen.add(key)
                entries.append(
                    AppDiscoveryEntry(
                        app_id=key.replace(" ", "_"),
                        display_name=name,
                        executable=str(lnk),
                        source="start_menu",
                    )
                )
        except OSError:
            continue

    # 2. Registry App Paths
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths") as key:
                    idx = 0
                    while True:
                        try:
                            sub = winreg.EnumKey(key, idx)
                            idx += 1
                        except OSError:
                            break
                        stem = Path(sub).stem.lower()
                        if stem in seen:
                            continue
                        try:
                            with winreg.OpenKey(key, sub) as subkey:
                                exe_path, _ = winreg.QueryValueEx(subkey, "")
                        except OSError:
                            exe_path = ""
                        seen.add(stem)
                        entries.append(
                            AppDiscoveryEntry(
                                app_id=stem,
                                display_name=Path(sub).stem,
                                executable=str(exe_path),
                                source="app_paths",
                                process_name=sub,
                            )
                        )
            except OSError:
                continue
    except ImportError:
        pass
    return entries


class AppAdapterRegistry:
    """Registry holding app adapters, discovery hooks, and ToolRegistry export."""

    def __init__(
        self,
        *,
        discovery_fn: Callable[[], list[AppDiscoveryEntry]] | None = None,
    ) -> None:
        self._adapters: list[AppAdapter] = []
        self._discovery_fn = discovery_fn or _default_windows_discovery

    def register(self, adapter: AppAdapter) -> None:
        self._adapters = [a for a in self._adapters if a.adapter_id != adapter.adapter_id]
        self._adapters.append(adapter)

    def get(self, adapter_id: str) -> AppAdapter | None:
        return next((a for a in self._adapters if a.adapter_id == adapter_id), None)

    def list_adapters(self) -> list[AppAdapter]:
        return list(self._adapters)

    def select_adapter(self, process_name: str, window_title: str = "") -> AppAdapter | None:
        """Selects the first specific matching adapter, falling back to generic UIA/vision."""
        for adapter in self._adapters:
            if adapter.adapter_id in ("generic_uia", "generic_vision"):
                continue
            if adapter.matches(process_name, window_title):
                return adapter
        return self.get("generic_uia") or self.get("generic_vision")

    def discover_apps(
        self,
        *,
        running_windows: Sequence[tuple[str, str]] = (),
    ) -> list[AppDiscoveryEntry]:
        """Combines installed app discovery with currently running windows."""
        entries = list(self._discovery_fn())
        for proc, title in running_windows:
            entries.append(
                AppDiscoveryEntry(
                    app_id=(Path(proc).stem or title).lower().replace(" ", "_"),
                    display_name=title or proc,
                    executable=proc,
                    source="running_window",
                    process_name=proc,
                )
            )
        return entries

    def register_into_tool_registry(self, tool_registry: ToolRegistry) -> list[str]:
        """Exports every adapter capability into `ToolRegistry` with risk metadata."""
        registered_names: list[str] = []
        for adapter in self._adapters:
            for spec in adapter.capabilities():
                tool_name = f"adapter.{adapter.adapter_id}.{spec.name}"

                async def _exec(
                    ctx: ToolContext,
                    args: dict[str, Any],
                    _adapter: AppAdapter = adapter,
                    _action: str = spec.name,
                    _always_confirm: bool = spec.always_confirm or spec.risk == "R3",
                ) -> ToolResult:
                    if ctx.dry_run:
                        return ToolResult(
                            ok=True,
                            data={"dry_run": True, "adapter": _adapter.adapter_id, "action": _action},
                            message=f"[dry-run] {_adapter.adapter_id}.{_action}",
                        )
                    res = _adapter.execute(
                        _action,
                        args,
                        master_switch_on=True,
                        confirm_granted=not _always_confirm,
                    )
                    return res.to_tool_result()

                tool_registry.register(
                    ToolSpec(
                        name=tool_name,
                        description=f"[{adapter.display_name}] {spec.description}",
                        parameters=spec.parameters,
                        permission="ai_control",
                        risk=spec.risk,
                        nodes=("pc",),
                        executor=_exec,
                        wraps=f"adapter:{adapter.adapter_id}:{spec.name}",
                        risk_decided_by_gate=True,
                    )
                )
                registered_names.append(tool_name)
        return registered_names
