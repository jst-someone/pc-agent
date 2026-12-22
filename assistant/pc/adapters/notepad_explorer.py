"""Phase 9.2: Notepad and File Explorer adapters (shell/file APIs -> UIA -> vision)."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Callable

from assistant.pc.adapters.base import AdapterActionSpec, AppAdapter, Layer
from assistant.tools import _schema_obj


class NotepadAdapter(AppAdapter):
    """Notepad adapter: L1 CLI/file API, L2 UIA editor, L3 vision fallback."""

    adapter_id = "notepad"
    display_name = "Notepad"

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
        return p == "notepad.exe" or "notepad" in t

    def capabilities(self) -> tuple[AdapterActionSpec, ...]:
        return (
            AdapterActionSpec(
                "open",
                "Open Notepad optionally with a file path",
                risk="R1",
                layers=("L1", "L2", "L3"),
                parameters=_schema_obj({"target": {"type": "string"}}),
            ),
            AdapterActionSpec(
                "write_text",
                "Write text to a file or active Notepad buffer",
                risk="R1",
                layers=("L1", "L2", "L3"),
                parameters=_schema_obj({"path": {"type": "string"}, "text": {"type": "string"}}, required=["text"]),
            ),
            AdapterActionSpec(
                "read_text",
                "Read text from a file",
                risk="R0",
                layers=("L1", "L2"),
                parameters=_schema_obj({"path": {"type": "string"}}, required=["path"]),
            ),
        )

    def _try_layer(self, layer: Layer, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
        if layer == "L1":
            if self._l1_fn is not None:
                return self._l1_fn(action, params)
            if action == "open":
                if sys.platform != "win32":
                    return False, "notepad.exe unavailable on non-Windows", None
                target = str(params.get("target") or "")
                cmd = ["notepad.exe", target] if target else ["notepad.exe"]
                subprocess.Popen(cmd)
                return True, f"launched {' '.join(cmd)}", {"target": target}
            if action == "write_text" and params.get("path"):
                p = Path(str(params["path"]))
                p.write_text(str(params.get("text", "")), encoding="utf-8")
                return True, f"wrote {p.name}", {"path": str(p)}
            if action == "read_text" and params.get("path"):
                p = Path(str(params["path"]))
                return True, f"read {p.name}", {"path": str(p), "text": p.read_text(encoding="utf-8")}
            return False, "L1 requires path for write/read", None
        if layer == "L2" and self._l2_fn is not None:
            return self._l2_fn(action, params)
        if layer == "L3" and self._l3_fn is not None:
            return self._l3_fn(action, params)
        return False, f"{layer} backend not attached", None

    def verify(self, action: str, params: dict[str, Any], raw_data: Any = None) -> tuple[bool, str]:
        if action == "write_text" and params.get("path") and self._l1_fn is None:
            p = Path(str(params["path"]))
            ok = p.exists()
            return ok, f"file exists={ok}"
        return True, f"notepad.{action} ok"


class FileExplorerAdapter(AppAdapter):
    """File Explorer adapter: L1 shell/file APIs, L2 UIA, L3 vision; delete is R3."""

    adapter_id = "file_explorer"
    display_name = "File Explorer"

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
        return p == "explorer.exe" or "file explorer" in t

    def capabilities(self) -> tuple[AdapterActionSpec, ...]:
        return (
            AdapterActionSpec(
                "open",
                "Open a folder in File Explorer",
                risk="R1",
                layers=("L1", "L2", "L3"),
                parameters=_schema_obj({"target": {"type": "string"}}),
            ),
            AdapterActionSpec(
                "list",
                "List directory entries",
                risk="R0",
                layers=("L1", "L2"),
                parameters=_schema_obj({"path": {"type": "string"}}, required=["path"]),
            ),
            AdapterActionSpec(
                "mkdir",
                "Create a directory",
                risk="R1",
                layers=("L1", "L2"),
                parameters=_schema_obj({"path": {"type": "string"}}, required=["path"]),
            ),
            AdapterActionSpec(
                "rename",
                "Rename a file or directory",
                risk="R2",
                layers=("L1", "L2"),
                parameters=_schema_obj({"src": {"type": "string"}, "dst": {"type": "string"}}, required=["src", "dst"]),
            ),
            AdapterActionSpec(
                "delete",
                "Delete a file or directory (ALWAYS CONFIRM via gate)",
                risk="R3",
                always_confirm=True,
                layers=("L1", "L2"),
                parameters=_schema_obj({"path": {"type": "string"}}, required=["path"]),
            ),
        )

    def _try_layer(self, layer: Layer, action: str, params: dict[str, Any]) -> tuple[bool, str, Any]:
        if layer == "L1":
            if self._l1_fn is not None:
                return self._l1_fn(action, params)
            if action == "open":
                if sys.platform != "win32":
                    return False, "explorer.exe unavailable on non-Windows", None
                raw_target = str(params.get("target") or "").strip()
                known_map = {
                    "downloads": str(Path.home() / "Downloads"),
                    "documents": str(Path.home() / "Documents"),
                    "desktop": str(Path.home() / "Desktop"),
                    "pictures": str(Path.home() / "Pictures"),
                    "music": str(Path.home() / "Music"),
                    "videos": str(Path.home() / "Videos"),
                    "home": str(Path.home()),
                }
                target = known_map.get(raw_target.lower(), raw_target)
                cmd = ["explorer.exe", target] if target else ["explorer.exe"]
                subprocess.Popen(cmd)
                return True, f"opened {target or 'Explorer'}", {"target": target}
            if action == "list":
                p = Path(str(params["path"]))
                return True, f"listed {p}", {"entries": sorted(e.name for e in p.iterdir())}
            if action == "mkdir":
                p = Path(str(params["path"]))
                p.mkdir(parents=True, exist_ok=True)
                return True, f"created {p}", {"path": str(p)}
            if action == "rename":
                src = Path(str(params["src"]))
                dst = Path(str(params["dst"]))
                src.rename(dst)
                return True, f"renamed {src.name} -> {dst.name}", {"dst": str(dst)}
            if action == "delete":
                p = Path(str(params["path"]))
                if p.is_dir():
                    shutil.rmtree(p)
                elif p.exists():
                    p.unlink()
                else:
                    return False, f"path not found: {p}", None
                return True, f"deleted {p}", {"path": str(p)}
            return False, f"unsupported L1 action: {action}", None
        if layer == "L2" and self._l2_fn is not None:
            return self._l2_fn(action, params)
        if layer == "L3" and self._l3_fn is not None:
            return self._l3_fn(action, params)
        return False, f"{layer} backend not attached", None

    def verify(self, action: str, params: dict[str, Any], raw_data: Any = None) -> tuple[bool, str]:
        if self._l1_fn is not None:
            return True, f"explorer.{action} verified"
        if action == "mkdir":
            p = Path(str(params["path"]))
            return p.is_dir(), f"dir exists={p.is_dir()}"
        if action == "delete":
            p = Path(str(params["path"]))
            return not p.exists(), f"deleted={not p.exists()}"
        if action == "rename":
            dst = Path(str(params["dst"]))
            return dst.exists(), f"dst exists={dst.exists()}"
        return True, f"explorer.{action} ok"
