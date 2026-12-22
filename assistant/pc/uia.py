"""Windows UI Automation (UIA) Control View element table, validation, and background pattern executor."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
import sys
from typing import Any

from assistant.nodes import NodeElement


@dataclass(frozen=True)
class UIAElementRecord:
    """Captured UIA element with Win32 handle & patterns for re-validation before acting."""

    n: int
    role: str
    name: str
    rect: tuple[int, int, int, int]
    enabled: bool = True
    secure: bool = False
    hwnd: int = 0
    patterns: tuple[str, ...] = ()
    automation_id: str = ""

    def to_node_element(self) -> NodeElement:
        l, t, r, b = self.rect
        return NodeElement(
            n=self.n,
            role=self.role,
            name="" if self.secure else self.name,
            rect={"x": l, "y": t, "w": max(0, r - l), "h": max(0, b - t)},
            enabled=self.enabled,
            secure=self.secure,
        )

    def matches(self, other: "UIAElementRecord", *, tol_px: int = 6) -> bool:
        if self.role != other.role or self.secure != other.secure:
            return False
        if not self.secure and self.name != other.name:
            return False
        if self.hwnd and other.hwnd and self.hwnd != other.hwnd:
            return False
        return all(abs(a - b) <= tol_px for a, b in zip(self.rect, other.rect))


class UIABackend(ABC):
    """Abstract UI Automation backend for test isolation and Windows execution."""

    @abstractmethod
    def get_foreground_info(self) -> tuple[str, int]:
        """Returns `(app_name, hwnd)` of current OS foreground window."""

    @abstractmethod
    def enumerate_elements(
        self,
        *,
        hwnd: int = 0,
        scope: str = "full",
        max_items: int = 80,
    ) -> list[UIAElementRecord]:
        """Builds numbered Control View element table (#1..#N)."""

    @abstractmethod
    def verify_element(self, snap: UIAElementRecord) -> tuple[bool, str]:
        """Re-validates element state right before acting. Returns `(ok, error_code)`."""

    def read_focused_text(self) -> str:
        """Reads current text in the focused non-password input control."""
        return ""

    @abstractmethod
    def act_on_element(
        self,
        snap: UIAElementRecord,
        action: str,
        value: str = "",
    ) -> tuple[bool, str, str, str]:
        """Executes UIA background pattern (`invoke`|`set_value`|`focus`|`scroll`).

        Returns `(ok, observed_via, error_code, detail)`.
        """


class FakeUIABackend(UIABackend):
    """Deterministic UIA backend for unit tests (supports stale mutation & password fields)."""

    def __init__(self) -> None:
        self.foreground_app = "OtherApp"
        self.foreground_hwnd = 777
        self.elements: list[UIAElementRecord] = [
            UIAElementRecord(1, "Edit", "Search box", (100, 120, 320, 148), enabled=True, secure=False, hwnd=1001, patterns=("Value",)),
            UIAElementRecord(2, "Button", "Search", (330, 120, 410, 148), enabled=True, secure=False, hwnd=1002, patterns=("Invoke",)),
            UIAElementRecord(3, "Text", "Ready", (100, 165, 380, 190), enabled=True, secure=False, hwnd=1003, patterns=()),
            UIAElementRecord(4, "Edit", "Password", (100, 210, 320, 238), enabled=True, secure=True, hwnd=1004, patterns=("Value",)),
        ]
        self.actions: list[tuple[str, int, str]] = []
        self.values: dict[int, str] = {}
        self.focused_n: int | None = 1
        self.stale_ids: set[int] = set()

    def read_focused_text(self) -> str:
        if self.focused_n is None:
            return ""
        el = next((e for e in self.elements if e.n == self.focused_n), None)
        return "" if (el is None or el.secure) else str(self.values.get(self.focused_n, ""))

    def get_foreground_info(self) -> tuple[str, int]:
        return self.foreground_app, self.foreground_hwnd

    def enumerate_elements(self, *, hwnd: int = 0, scope: str = "full", max_items: int = 80) -> list[UIAElementRecord]:
        return list(self.elements)[:max_items]

    def mutate_element(self, n: int, **updates: Any) -> None:
        self.elements = [
            replace(el, **updates) if el.n == n else el
            for el in self.elements
        ]

    def remove_element(self, n: int) -> None:
        self.elements = [el for el in self.elements if el.n != n]

    def verify_element(self, snap: UIAElementRecord) -> tuple[bool, str]:
        if snap.n in self.stale_ids:
            return False, "stale_target"
        cur = next((e for e in self.elements if e.n == snap.n), None)
        if cur is None or not snap.matches(cur):
            return False, "stale_target"
        if cur.secure:
            return False, "secure_field"
        if not cur.enabled:
            return False, "element_disabled"
        return True, ""

    def act_on_element(self, snap: UIAElementRecord, action: str, value: str = "") -> tuple[bool, str, str, str]:
        ok, err = self.verify_element(snap)
        if not ok:
            return False, "noop", err, f"Element #{snap.n} blocked ({err})"
        self.actions.append((action, snap.n, value))
        if action == "set_value":
            self.focused_n = snap.n
            self.values[snap.n] = value
            # Mirror typical search box update if Button #2 follows
            return True, "ax-value", "", f"Set value on #{snap.n}"
        if action == "invoke":
            if snap.name == "Search":
                q = self.values.get(1, "")
                self.mutate_element(3, name=f"Result: {q}")
            return True, "ax-press", "", f"Invoked #{snap.n} ({snap.name})"
        if action == "focus":
            self.focused_n = snap.n
            return True, "ax-focus", "", f"Focused #{snap.n}"
        if action == "scroll":
            return True, "ax-press", "", f"Scrolled #{snap.n}"
        return False, "noop", "bad_command", f"Unsupported action {action}"


class WindowsUIABackend(UIABackend):
    """Real Windows UI Automation backend (lazy-imports `uiautomation` on worker calls)."""

    def read_focused_text(self) -> str:
        if sys.platform != "win32":
            return ""
        try:
            import uiautomation as auto  # type: ignore
            ctrl = auto.GetFocusedControl()
            if ctrl is None or getattr(ctrl, "IsPassword", False):
                return ""
            vp = ctrl.GetValuePattern()
            if vp is not None and getattr(vp, "Value", None) is not None:
                return str(vp.Value)
        except Exception:
            pass
        return ""

    def get_foreground_info(self) -> tuple[str, int]:
        if sys.platform != "win32":
            return "", 0
        import ctypes
        from ctypes import wintypes

        hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        if not hwnd:
            return "", 0
        buf = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetWindowTextW(wintypes.HWND(hwnd), buf, 256)
        return buf.value or "", hwnd

    def enumerate_elements(
        self,
        *,
        hwnd: int = 0,
        scope: str = "full",
        max_items: int = 80,
    ) -> list[UIAElementRecord]:
        if sys.platform != "win32":
            return []
        try:
            import uiautomation as auto  # type: ignore
        except ImportError:
            return []

        from assistant.pc.frames import query_window_process_info

        with auto.UIAutomationInitializerInThread(debug=False):
            target_ctrl = None
            if hwnd:
                target_ctrl = auto.ControlFromHandle(int(hwnd))
            if target_ctrl is None and scope == "full":
                fg_hwnd = self.get_foreground_info()[1]
                if fg_hwnd:
                    target_ctrl = auto.ControlFromHandle(fg_hwnd)
            if target_ctrl is None:
                return []

            results: list[UIAElementRecord] = []
            seen_keys: set[tuple[Any, ...]] = set()

            def _walk(ctrl: Any, depth: int) -> None:
                if len(results) >= max_items or depth > 6:
                    return
                try:
                    children = ctrl.GetChildren() or []
                except Exception:
                    return
                for child in children:
                    if len(results) >= max_items:
                        break
                    try:
                        role_raw = str(getattr(child, "ControlTypeName", "") or "")
                        role = role_raw.replace("Control", "") or "Element"
                        cls_name = str(getattr(child, "ClassName", "") or "")
                        # Skip non-interactive Tk/title chrome noise when child widgets exist
                        if role == "TitleBar" or cls_name == "MenuBar":
                            continue
                        is_pwd = False
                        try:
                            is_pwd = bool(child.IsPassword)
                        except Exception:
                            is_pwd = False
                        name = "" if is_pwd else str(getattr(child, "Name", "") or "").strip()
                        r = child.BoundingRectangle
                        rect = (int(r.left), int(r.top), int(r.right), int(r.bottom)) if r else (0, 0, 0, 0)
                        w = rect[2] - rect[0]
                        h = rect[3] - rect[1]
                        enabled = True
                        try:
                            enabled = bool(child.IsEnabled)
                        except Exception:
                            enabled = True
                        c_hwnd = int(getattr(child, "NativeWindowHandle", 0) or 0)
                        auto_id = str(getattr(child, "AutomationId", "") or "")

                        pats: list[str] = []
                        for pname, short in (
                            ("InvokePattern", "Invoke"),
                            ("ValuePattern", "Value"),
                            ("TogglePattern", "Toggle"),
                            ("ExpandCollapsePattern", "ExpandCollapse"),
                            ("SelectionItemPattern", "SelectionItem"),
                        ):
                            try:
                                if child.GetPattern(getattr(auto.PatternId, pname)):
                                    pats.append(short)
                            except Exception:
                                pass

                        interactive = bool(pats or name or role in ("Edit", "Button", "Text", "CheckBox", "RadioButton", "ComboBox", "MenuItem", "TabItem"))
                        if interactive and w > 0 and h > 0:
                            sig = (role, name, rect, c_hwnd)
                            if sig not in seen_keys:
                                seen_keys.add(sig)
                                results.append(
                                    UIAElementRecord(
                                        n=len(results) + 1,
                                        role=role,
                                        name=name,
                                        rect=rect,
                                        enabled=enabled,
                                        secure=is_pwd,
                                        hwnd=c_hwnd,
                                        patterns=tuple(pats),
                                        automation_id=auto_id,
                                    )
                                )
                    except Exception:
                        pass
                    _walk(child, depth + 1)

            _walk(target_ctrl, 0)
            return results

    def _resolve_live_control(self, snap: UIAElementRecord, auto: Any) -> Any | None:
        if snap.hwnd:
            ctrl = auto.ControlFromHandle(int(snap.hwnd))
            if ctrl is not None:
                return ctrl
        return None

    def verify_element(self, snap: UIAElementRecord) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "no_target"
        if snap.secure:
            return False, "secure_field"
        try:
            import uiautomation as auto  # type: ignore
        except ImportError:
            return False, "no_target"

        with auto.UIAutomationInitializerInThread(debug=False):
            ctrl = self._resolve_live_control(snap, auto)
            if ctrl is None:
                return False, "stale_target"
            try:
                if bool(ctrl.IsPassword):
                    return False, "secure_field"
                if not bool(ctrl.IsEnabled):
                    return False, "element_disabled"
                role = str(getattr(ctrl, "ControlTypeName", "") or "").replace("Control", "") or "Element"
                name = str(getattr(ctrl, "Name", "") or "").strip()
                r = ctrl.BoundingRectangle
                rect = (int(r.left), int(r.top), int(r.right), int(r.bottom)) if r else (0, 0, 0, 0)
                live = UIAElementRecord(
                    n=snap.n,
                    role=role,
                    name=name,
                    rect=rect,
                    enabled=True,
                    secure=False,
                    hwnd=snap.hwnd,
                )
                if not snap.matches(live, tol_px=10):
                    return False, "stale_target"
                return True, ""
            except Exception:
                return False, "stale_target"

    def act_on_element(
        self,
        snap: UIAElementRecord,
        action: str,
        value: str = "",
    ) -> tuple[bool, str, str, str]:
        if sys.platform != "win32":
            return False, "noop", "no_target", "Windows only"
        ok, err = self.verify_element(snap)
        if not ok:
            return False, "noop", err, f"Element #{snap.n} rejected ({err})"
        try:
            import ctypes
            import uiautomation as auto  # type: ignore
        except ImportError:
            return False, "noop", "no_target", "uiautomation package not installed"

        with auto.UIAutomationInitializerInThread(debug=False):
            ctrl = self._resolve_live_control(snap, auto)
            if ctrl is None:
                return False, "noop", "stale_target", f"Element #{snap.n} disappeared"

            if action == "set_value":
                # Try background Win32 WM_SETTEXT first when HWND exists so ValuePattern doesn't steal foreground focus
                if snap.hwnd and snap.role == "Edit":
                    from ctypes import wintypes

                    u32 = ctypes.WinDLL("user32")
                    u32.SendMessageTimeoutW.argtypes = [
                        wintypes.HWND,
                        wintypes.UINT,
                        wintypes.WPARAM,
                        wintypes.LPCWSTR,
                        wintypes.UINT,
                        wintypes.UINT,
                        ctypes.POINTER(ctypes.c_size_t),
                    ]
                    u32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
                    u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
                    u32.GetWindowTextW.restype = ctypes.c_int
                    WM_SETTEXT = 0x000C
                    WM_GETTEXT = 0x000D
                    res_val = ctypes.c_size_t(0)
                    sent_ok = u32.SendMessageTimeoutW(
                        wintypes.HWND(snap.hwnd),
                        WM_SETTEXT,
                        0,
                        str(value),
                        0x0002,
                        500,
                        ctypes.byref(res_val),
                    )
                    if sent_ok and res_val.value:
                        try:
                            vp = ctrl.GetValuePattern()
                            if vp is not None and vp.Value == str(value):
                                return True, "ax-value", "", f"Entered text into #{snap.n}"
                        except Exception:
                            pass
                        # Fallback cross-process verification via WM_GETTEXT
                        u32.SendMessageTimeoutW.argtypes = [
                            wintypes.HWND,
                            wintypes.UINT,
                            wintypes.WPARAM,
                            wintypes.LPWSTR,
                            wintypes.UINT,
                            wintypes.UINT,
                            ctypes.POINTER(ctypes.c_size_t),
                        ]
                        buf = ctypes.create_unicode_buffer(max(64, len(str(value)) + 16))
                        got_len = ctypes.c_size_t(0)
                        if u32.SendMessageTimeoutW(wintypes.HWND(snap.hwnd), WM_GETTEXT, len(buf), buf, 0x0002, 500, ctypes.byref(got_len)):
                            if buf.value == str(value):
                                return True, "ax-value", "", f"Entered text into #{snap.n}"
                try:
                    vp = ctrl.GetValuePattern()
                    if vp is not None:
                        vp.SetValue(str(value))
                        return True, "ax-value", "", f"Entered text into #{snap.n}"
                except Exception as exc:
                    return False, "noop", "bad_command", f"ValuePattern failed on #{snap.n}: {exc}"
                return False, "noop", "bad_command", f"Element #{snap.n} has no ValuePattern"

            if action == "focus":
                try:
                    ctrl.SetFocus()
                    return True, "ax-focus", "", f"Focused #{snap.n}"
                except Exception as exc:
                    return False, "noop", "bad_command", f"SetFocus failed on #{snap.n}: {exc}"

            if action == "invoke":
                # Prefer silent background BM_CLICK on Win32 Button HWNDs so UIA COM proxy doesn't call SetForegroundWindow
                if snap.hwnd and snap.role == "Button":
                    from ctypes import wintypes

                    u32 = ctypes.WinDLL("user32")
                    u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                    u32.PostMessageW.restype = wintypes.BOOL
                    BM_CLICK = 0x00F5
                    if u32.PostMessageW(wintypes.HWND(snap.hwnd), BM_CLICK, 0, 0):
                        return True, "ax-press", "", f"Invoked #{snap.n} ({snap.name})"
                for pat_name, method_name in (
                    ("Toggle", "Toggle"),
                    ("SelectionItem", "Select"),
                    ("ExpandCollapse", "Expand"),
                    ("Invoke", "Invoke"),
                ):
                    try:
                        pid = getattr(auto.PatternId, f"{pat_name}Pattern", None)
                        pat = ctrl.GetPattern(pid) if pid is not None else None
                        if pat is not None:
                            getattr(pat, method_name)()
                            return True, "ax-press", "", f"Invoked #{snap.n} ({snap.name})"
                    except Exception:
                        continue
                return False, "noop", "bad_command", f"No invoke pattern available on #{snap.n}"

            if action == "scroll":
                try:
                    sp = ctrl.GetPattern(auto.PatternId.ScrollPattern)
                    if sp is not None:
                        dy = 1 if "-" in str(value) else -1
                        sp.Scroll(0, dy)
                        return True, "ax-press", "", f"Scrolled #{snap.n}"
                except Exception as exc:
                    return False, "noop", "bad_command", f"ScrollPattern failed: {exc}"
                return False, "noop", "bad_command", f"Element #{snap.n} does not support scroll"

            return False, "noop", "bad_command", f"Unsupported UIA action {action}"
