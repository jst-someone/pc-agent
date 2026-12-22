"""Phase 9.5: Chrome/Edge adapter (CLI/UIA/vision; opt-in DevTools off by default)."""
from __future__ import annotations

import shutil
import subprocess
from typing import Any, Callable

from assistant.audit import sanitize_untrusted_text
from assistant.pc.adapters.base import AdapterActionSpec, AppAdapter, Layer
from assistant.tools import _schema_obj

_FORBIDDEN_BROWSER_ACTIONS = frozenset({"read_passwords", "read_cookies", "read_autofill", "export_passwords"})


class BrowserAdapter(AppAdapter):
    """Chrome/Edge adapter with strict privacy guards and untrusted page content wrapping."""

    adapter_id = "browser"
    display_name = "Chrome / Edge"

    def __init__(
        self,
        *,
        browser: str = "msedge",
        devtools_enabled: bool = False,
        l1_fn: Callable[[str, dict[str, Any]], tuple[bool, str, Any]] | None = None,
        l2_fn: Callable[[str, dict[str, Any]], tuple[bool, str, Any]] | None = None,
        l3_fn: Callable[[str, dict[str, Any]], tuple[bool, str, Any]] | None = None,
    ) -> None:
        self.browser = browser
        # DevTools-style remote debugging is strictly opt-in, OFF by default
        self.devtools_enabled = bool(devtools_enabled)
        self._l1_fn = l1_fn
        self._l2_fn = l2_fn
        self._l3_fn = l3_fn

    def matches(self, process_name: str, window_title: str = "") -> bool:
        p = (process_name or "").lower()
        t = (window_title or "").lower()
        return p in ("chrome.exe", "msedge.exe") or "google chrome" in t or "microsoft edge" in t

    def capabilities(self) -> tuple[AdapterActionSpec, ...]:
        return (
            AdapterActionSpec(
                "open",
                "Open browser or URL via CLI",
                risk="R1",
                layers=("L1", "L2", "L3"),
                parameters=_schema_obj({"target": {"type": "string"}}),
            ),
            AdapterActionSpec(
                "navigate",
                "Navigate current or new tab to a URL",
                risk="R1",
                layers=("L1", "L2", "L3"),
                parameters=_schema_obj({"url": {"type": "string"}}, required=["url"]),
            ),
            AdapterActionSpec(
                "read_page",
                "Read visible page text (wrapped as untrusted data)",
                risk="R0",
                layers=("L2", "L3"),
                parameters=_schema_obj({}),
            ),
        )

    def execute(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        enabled_layers: tuple[Layer, ...] | list[Layer] = ("L1", "L2", "L3"),
        master_switch_on: bool = True,
        confirm_granted: bool = False,
    ):
        if action.lower() in _FORBIDDEN_BROWSER_ACTIONS:
            from assistant.pc.adapters.base import AdapterResult

            return AdapterResult(
                ok=False,
                adapter_id=self.adapter_id,
                action=action,
                layer_used=None,
                attempted_layers=(),
                verified=False,
                detail="Browser adapter never reads saved passwords, cookies, or autofill",
                error="forbidden_privacy_action",
            )
        return super().execute(
            action,
            params,
            enabled_layers=enabled_layers,
            master_switch_on=master_switch_on,
            confirm_granted=confirm_granted,
        )

    def _try_layer(self, layer: Layer, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
        if layer == "L1":
            if self._l1_fn is not None:
                return self._l1_fn(action, {**params, "devtools_enabled": self.devtools_enabled})
            exe = shutil.which(self.browser) or shutil.which("msedge") or shutil.which("chrome")
            if not exe:
                return False, "browser executable not found on PATH", None
            url = str(params.get("url") or params.get("target") or "")
            cmd = [exe] + ([url] if url else [])
            # Never append --remote-debugging-port unless explicitly opted in
            if self.devtools_enabled:
                cmd.append("--remote-debugging-port=9222")
            subprocess.Popen(cmd)
            return True, f"launched {self.browser} {url}".strip(), {"url": url, "devtools": self.devtools_enabled}
        if layer == "L2" and self._l2_fn is not None:
            ok, detail, data = self._l2_fn(action, params)
            if ok and action == "read_page" and isinstance(data, str):
                data = sanitize_untrusted_text(data, source="browser_page")
            return ok, detail, data
        if layer == "L3" and self._l3_fn is not None:
            ok, detail, data = self._l3_fn(action, params)
            if ok and action == "read_page" and isinstance(data, str):
                data = sanitize_untrusted_text(data, source="browser_page")
            return ok, detail, data
        return False, f"{layer} backend not attached", None
