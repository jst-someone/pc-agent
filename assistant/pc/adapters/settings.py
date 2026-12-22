"""Phase 9.3: Windows Settings adapter (`ms-settings:` URIs -> UIA -> vision)."""
from __future__ import annotations

import os
import sys
from typing import Any, Callable

from assistant.pc.adapters.base import AdapterActionSpec, AppAdapter, Layer
from assistant.tools import _schema_obj

SETTINGS_URIS: dict[str, str] = {
    "home": "ms-settings:",
    "display": "ms-settings:display",
    "sound": "ms-settings:sound",
    "notifications": "ms-settings:notifications",
    "battery": "ms-settings:batterysaver",
    "network": "ms-settings:network",
    "wifi": "ms-settings:network-wifi",
    "bluetooth": "ms-settings:bluetooth",
    "privacy_microphone": "ms-settings:privacy-microphone",
    "apps": "ms-settings:appsfeatures",
    "windows_update": "ms-settings:windowsupdate",
}


class WindowsSettingsAdapter(AppAdapter):
    """Windows Settings adapter preferring `ms-settings:` URIs over UIA/vision."""

    adapter_id = "windows_settings"
    display_name = "Windows Settings"

    def __init__(
        self,
        *,
        l1_fn: Callable[[str, dict[str, Any]], tuple[bool, str, Any]] | None = None,
        l2_fn: Callable[[str, dict[str, Any]], tuple[bool, str, Any]] | None = None,
        l3_fn: Callable[[str, dict[str, Any]], tuple[bool, str, Any]] | None = None,
    ) -> None:
        self._l1_fn = l1_fn
        self._l2_fn = l2_fn
        self._l3_fn = l3_fn

    def matches(self, process_name: str, window_title: str = "") -> bool:
        p = (process_name or "").lower()
        t = (window_title or "").lower()
        return p == "systemsettings.exe" or t == "settings"

    def capabilities(self) -> tuple[AdapterActionSpec, ...]:
        return (
            AdapterActionSpec(
                "open",
                "Open a Windows Settings page via ms-settings: URI",
                risk="R1",
                layers=("L1", "L2", "L3"),
                parameters=_schema_obj({"target": {"type": "string"}}),
            ),
            AdapterActionSpec(
                "toggle_setting",
                "Toggle a control inside Settings via UIA/vision",
                risk="R2",
                layers=("L2", "L3"),
                parameters=_schema_obj({"name": {"type": "string"}, "enabled": {"type": "boolean"}}, required=["name"]),
            ),
        )

    def resolve_uri(self, target: str) -> str:
        key = (target or "home").strip().lower().replace(" ", "_")
        if key.startswith("ms-settings:") and key in SETTINGS_URIS.values():
            return key
        return SETTINGS_URIS.get(key, "ms-settings:")

    def _try_layer(self, layer: Layer, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
        if layer == "L1":
            if action != "open":
                return False, "L1 supports open URI only", None
            uri = self.resolve_uri(str(params.get("target") or "home"))
            if self._l1_fn is not None:
                return self._l1_fn(action, {**params, "uri": uri})
            if sys.platform != "win32":
                return False, "ms-settings: unavailable on non-Windows", None
            os.startfile(uri)  # type: ignore[attr-defined]
            return True, f"opened {uri}", {"uri": uri}
        if layer == "L2" and self._l2_fn is not None:
            return self._l2_fn(action, params)
        if layer == "L3" and self._l3_fn is not None:
            return self._l3_fn(action, params)
        return False, f"{layer} backend not attached", None
