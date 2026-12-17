"""Global Esc-twice kill switch and human takeover detection with SendInput tag filtering."""
from __future__ import annotations

import logging
import sys
import threading
import time
from typing import Callable

log = logging.getLogger("assistant.pc.kill_switch")

AGENT_INJECTED_TAG = 0x52504341  # 'RPCA' written into SendInput dwExtraInfo so hooks ignore agent events
VK_ESCAPE = 0x1B


class EscapeSequenceDetector:
    """Detects Esc pressed twice within `window_s` (1.0 s per Section 9.5 & Phase 3)."""

    def __init__(self, window_s: float = 1.0) -> None:
        self.window_s = float(window_s)
        self._last_esc_ts: float | None = None

    def on_escape_key(self, ts: float | None = None) -> bool:
        now = time.monotonic() if ts is None else float(ts)
        prev = self._last_esc_ts
        if prev is not None and (now - prev) <= self.window_s:
            self._last_esc_ts = None
            return True
        self._last_esc_ts = now
        return False

    def reset(self) -> None:
        self._last_esc_ts = None


class TakeoverFilter:
    """Separates real human keyboard/mouse input from agent-injected SendInput events."""

    def __init__(self, *, move_threshold_px: int = 16, extra_tag: int = AGENT_INJECTED_TAG) -> None:
        self.move_threshold_px = int(move_threshold_px)
        self.extra_tag = int(extra_tag)
        self.active = False
        self._anchor_pos: tuple[int, int] | None = None

    def set_task_active(self, active: bool) -> None:
        self.active = bool(active)
        if not self.active:
            self._anchor_pos = None

    def is_human_key(self, *, vk: int, injected: bool, extra_info: int) -> bool:
        if extra_info == self.extra_tag:
            return False
        if not self.active:
            return False
        if vk == VK_ESCAPE:
            return False
        return True

    def is_human_mouse(self, *, msg: int, x: int, y: int, injected: bool, extra_info: int) -> bool:
        if extra_info == self.extra_tag:
            return False
        if not self.active:
            return False
        WM_MOUSEMOVE = 0x0200
        if msg == WM_MOUSEMOVE:
            if self._anchor_pos is None:
                self._anchor_pos = (int(x), int(y))
                return False
            dx = abs(int(x) - self._anchor_pos[0])
            dy = abs(int(y) - self._anchor_pos[1])
            if max(dx, dy) < self.move_threshold_px:
                return False
            self._anchor_pos = (int(x), int(y))
            return True
        return True


class FakeKillSwitchMonitor:
    """Deterministic test double simulating Esc-twice and human takeover without OS hooks."""

    def __init__(self, window_s: float = 1.0) -> None:
        self.detector = EscapeSequenceDetector(window_s=window_s)
        self.takeover = TakeoverFilter()
        self.on_escape_twice: Callable[[], None] | None = None
        self.on_user_takeover: Callable[[], None] | None = None
        self.started = False

    def start(self, *, on_escape_twice: Callable[[], None], on_user_takeover: Callable[[], None] | None = None) -> bool:
        self.on_escape_twice = on_escape_twice
        self.on_user_takeover = on_user_takeover
        self.started = True
        return True

    def set_task_active(self, active: bool) -> None:
        self.takeover.set_task_active(active)

    def inject_escape(self, ts: float | None = None) -> bool:
        if self.detector.on_escape_key(ts):
            if self.on_escape_twice is not None:
                self.on_escape_twice()
            return True
        return False

    def inject_key(self, vk: int, *, injected: bool = False, extra_info: int = 0) -> bool:
        if self.takeover.is_human_key(vk=vk, injected=injected, extra_info=extra_info):
            if self.on_user_takeover is not None:
                self.on_user_takeover()
            return True
        return False

    def inject_mouse(self, msg: int, x: int, y: int, *, injected: bool = False, extra_info: int = 0) -> bool:
        if self.takeover.is_human_mouse(msg=msg, x=x, y=y, injected=injected, extra_info=extra_info):
            if self.on_user_takeover is not None:
                self.on_user_takeover()
            return True
        return False

    def stop(self) -> None:
        self.started = False
        self.takeover.set_task_active(False)


class Win32KillSwitchMonitor:
    """Dedicated-thread WH_KEYBOARD_LL + WH_MOUSE_LL monitor (never swallows keys)."""

    def __init__(self, *, window_s: float = 1.0) -> None:
        self.detector = EscapeSequenceDetector(window_s=window_s)
        self.takeover = TakeoverFilter()
        self._on_escape_twice: Callable[[], None] | None = None
        self._on_user_takeover: Callable[[], None] | None = None
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._stop_evt = threading.Event()

    def set_task_active(self, active: bool) -> None:
        self.takeover.set_task_active(active)

    def start(
        self,
        *,
        on_escape_twice: Callable[[], None],
        on_user_takeover: Callable[[], None] | None = None,
    ) -> bool:
        if sys.platform != "win32":
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._on_escape_twice = on_escape_twice
        self._on_user_takeover = on_user_takeover
        self._stop_evt.clear()
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), name="assistant-kill-hook", daemon=True)
        self._thread.start()
        ready.wait(timeout=1.5)
        return self._thread_id != 0

    def stop(self) -> None:
        self._stop_evt.set()
        self.takeover.set_task_active(False)
        if sys.platform == "win32" and self._thread_id:
            try:
                import ctypes

                ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        self._thread_id = 0

    def _run(self, ready: threading.Event) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        WH_KEYBOARD_LL = 13
        WH_MOUSE_LL = 14
        WM_KEYDOWN = 0x0100
        WM_SYSKEYDOWN = 0x0104
        LLKHF_INJECTED = 0x10
        LLMHF_INJECTED = 0x01

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("pt", wintypes.POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]

        kb_hook = None
        ms_hook = None

        def _kb_proc(code: int, wparam: int, lparam: int) -> int:
            if code >= 0 and lparam and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(info.vkCode)
                extra = int(info.dwExtraInfo)
                injected = bool(info.flags & LLKHF_INJECTED)
                if vk == VK_ESCAPE and extra != AGENT_INJECTED_TAG:
                    if self.detector.on_escape_key() and self._on_escape_twice is not None:
                        try:
                            self._on_escape_twice()
                        except Exception:
                            log.exception("Esc-twice callback failed")
                elif self.takeover.is_human_key(vk=vk, injected=injected, extra_info=extra):
                    self.takeover.set_task_active(False)
                    if self._on_user_takeover is not None:
                        try:
                            self._on_user_takeover()
                        except Exception:
                            log.exception("Takeover callback failed")
            return user32.CallNextHookEx(kb_hook, code, wparam, lparam)

        def _ms_proc(code: int, wparam: int, lparam: int) -> int:
            if code >= 0 and lparam and self.takeover.active:
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                extra = int(info.dwExtraInfo)
                injected = bool(info.flags & LLMHF_INJECTED)
                if self.takeover.is_human_mouse(msg=int(wparam), x=int(info.pt.x), y=int(info.pt.y), injected=injected, extra_info=extra):
                    self.takeover.set_task_active(False)
                    if self._on_user_takeover is not None:
                        try:
                            self._on_user_takeover()
                        except Exception:
                            log.exception("Mouse takeover callback failed")
            return user32.CallNextHookEx(ms_hook, code, wparam, lparam)

        kb_cb = HOOKPROC(_kb_proc)
        ms_cb = HOOKPROC(_ms_proc)
        kb_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_cb, 0, 0)
        ms_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, ms_cb, 0, 0)
        ready.set()

        msg = wintypes.MSG()
        while not self._stop_evt.is_set() and user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if kb_hook:
            user32.UnhookWindowsHookEx(kb_hook)
        if ms_hook:
            user32.UnhookWindowsHookEx(ms_hook)
