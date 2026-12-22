"""Phase 9.4: VS Code adapter (`code` CLI -> UIA -> vision; terminal/tasks are R3)."""
from __future__ import annotations

import shutil
import subprocess
from typing import Any, Callable

from assistant.pc.adapters.base import AdapterActionSpec, AppAdapter, Layer
from assistant.tools import _schema_obj


class VSCodeAdapter(AppAdapter):
    """VS Code adapter: L1 `code` CLI, L2 UIA menus/palette, L3 vision fallback."""

    adapter_id = "vscode"
    display_name = "Visual Studio Code"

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
        return p == "code.exe" or "visual studio code" in t

    def capabilities(self) -> tuple[AdapterActionSpec, ...]:
        return (
            AdapterActionSpec(
                "open",
                "Open VS Code with optional folder or file path",
                risk="R1",
                layers=("L1", "L2", "L3"),
                parameters=_schema_obj({"target": {"type": "string"}}),
            ),
            AdapterActionSpec(
                "open_file",
                "Open a file inside VS Code",
                risk="R1",
                layers=("L1", "L2", "L3"),
                parameters=_schema_obj({"path": {"type": "string"}}, required=["path"]),
            ),
            AdapterActionSpec(
                "command_palette",
                "Invoke a Command Palette entry",
                risk="R2",
                layers=("L2", "L3"),
                parameters=_schema_obj({"command": {"type": "string"}}, required=["command"]),
            ),
            AdapterActionSpec(
                "run_terminal",
                "Run a terminal command or task in VS Code (R3 always confirm)",
                risk="R3",
                always_confirm=True,
                layers=("L1", "L2", "L3"),
                parameters=_schema_obj({"command": {"type": "string"}}, required=["command"]),
            ),
        )

    def _try_layer(self, layer: Layer, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
        if layer == "L1":
            if self._l1_fn is not None:
                return self._l1_fn(action, params)
            code_bin = shutil.which("code")
            if not code_bin:
                return False, "code CLI not found on PATH", None
            if action == "open":
                target = str(params.get("target") or "")
                cmd = [code_bin, target] if target else [code_bin]
                subprocess.Popen(cmd)
                return True, f"launched {' '.join(cmd)}", {"target": target}
            if action == "open_file":
                path = str(params["path"])
                subprocess.Popen([code_bin, "--reuse-window", path])
                return True, f"opened {path}", {"path": path}
            return False, f"L1 does not handle {action}", None
        if layer == "L2" and self._l2_fn is not None:
            return self._l2_fn(action, params)
        if layer == "L3" and self._l3_fn is not None:
            return self._l3_fn(action, params)
        return False, f"{layer} backend not attached", None
