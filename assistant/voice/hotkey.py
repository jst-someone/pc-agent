"""Global push-to-talk hotkey listener (Win32 RegisterHotKey + test FakeHotkeyListener)."""
from __future__ import annotations

import logging
import sys
import threading
from typing import Callable

log = logging.getLogger("assistant.voice.hotkey")

_MOD_MAP = {
    "alt": 0x0001,
    "ctrl": 0x0002,
    "control": 0x0002,
    "shift": 0x0004,
    "win": 0x0008,
    "super": 0x0008,
}

_VK_MAP = {
    "space": 0x20,
    "spacebar": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"},
}


def parse_hotkey(spec: str) -> tuple[int, int]:
    """Parses a chord like 'ctrl+alt+space' into Win32 (mod_flags, vk_code)."""
    parts = [p.strip().lower() for p in (spec or "").split("+") if p.strip()]
    if not parts:
        raise ValueError("Empty hotkey specification")
    mods = 0x4000  # MOD_NOREPEAT
    vk: int | None = None
    for part in parts:
        if part in _MOD_MAP:
            mods |= _MOD_MAP[part]
        elif part in _VK_MAP:
            vk = _VK_MAP[part]
        else:
            raise ValueError(f"Unknown hotkey token {part!r} in {spec!r}")
    if vk is None:
        raise ValueError(f"Hotkey {spec!r} must include a non-modifier key")
    return mods, vk


class GlobalHotkeyListener:
    """Registers a Win32 global hotkey on a dedicated message-pump thread (non-blocking)."""

    def __init__(self, hotkey: str = "ctrl+alt+space") -> None:
        self.hotkey = hotkey
        self._thread: threading.Thread | None = None
        self._tid: int | None = None
        self._stop_evt = threading.Event()
        self.registered = False

    def start(self, on_press: Callable[[], None]) -> bool:
        if sys.platform != "win32":
            return False
        try:
            mods, vk = parse_hotkey(self.hotkey)
        except ValueError as exc:
            log.warning("Invalid hotkey %r: %s", self.hotkey, exc)
            return False

        self.stop()
        self._stop_evt.clear()
        ready = threading.Event()
        ok_box = [False]

        def _pump() -> None:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._tid = kernel32.GetCurrentThreadId()
            hotkey_id = 1
            if not user32.RegisterHotKey(None, hotkey_id, mods, vk):
                ok_box[0] = False
                ready.set()
                return
            ok_box[0] = True
            self.registered = True
            ready.set()
            msg = wintypes.MSG()
            WM_HOTKEY = 0x0312
            try:
                while not self._stop_evt.is_set():
                    res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if res <= 0:
                        break
                    if msg.message == WM_HOTKEY and msg.wParam == hotkey_id:
                        try:
                            on_press()
                        except Exception:
                            log.exception("Hotkey callback failed")
            finally:
                try:
                    user32.UnregisterHotKey(None, hotkey_id)
                except Exception:
                    pass
                self.registered = False
                self._tid = None

        self._thread = threading.Thread(target=_pump, daemon=True, name="assistant-hotkey")
        self._thread.start()
        ready.wait(timeout=1.5)
        return ok_box[0]

    def stop(self) -> None:
        self._stop_evt.set()
        tid = self._tid
        if tid is not None and sys.platform == "win32":
            try:
                import ctypes

                WM_QUIT = 0x0012
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None


class FakeHotkeyListener:
    """In-memory push-to-talk trigger for tests."""

    def __init__(self, hotkey: str = "ctrl+alt+space") -> None:
        self.hotkey = hotkey
        self._cb: Callable[[], None] | None = None
        self.registered = False

    def start(self, on_press: Callable[[], None]) -> bool:
        self._cb = on_press
        self.registered = True
        return True

    def trigger(self) -> None:
        if self.registered and self._cb is not None:
            self._cb()

    def stop(self) -> None:
        self.registered = False
        self._cb = None
