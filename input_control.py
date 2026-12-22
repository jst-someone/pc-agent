import ctypes
import sys
import time

try:
    import pyautogui
    pyautogui.FAILSAFE = False
    pyautogui.PAUSE = 0
    _ALLOWED_KEYS = set(pyautogui.KEYBOARD_KEYS)
except Exception:  # pragma: no cover - headless Linux test fallback
    pyautogui = None  # type: ignore[assignment]
    _ALLOWED_KEYS = set(
        list("abcdefghijklmnopqrstuvwxyz0123456789")
        + [f"f{i}" for i in range(1, 13)]
        + [
            "enter", "return", "tab", "esc", "escape", "space", "backspace", "delete", "del",
            "insert", "home", "end", "pageup", "pagedown", "up", "down", "left", "right",
            "ctrl", "ctrlleft", "ctrlright", "alt", "altleft", "altright", "shift", "shiftleft",
            "shiftright", "win", "winleft", "winright", "capslock", "printscreen",
            "playpause", "nexttrack", "prevtrack", "volumemute", "volumeup", "volumedown",
            "plus", "equal", "minus", "comma", "period", "slash", "backslash",
        ]
    )

_BUTTONS = ("left", "right", "middle")

# Win32 Virtual-Key map so assistant key presses & hotkeys carry dwExtraInfo (AGENT_INJECTED_TAG)
# and never falsely trigger Win32KillSwitchMonitor's human TakeoverFilter.
_WIN_VK: dict[str, int] = {
    **{ch: ord(ch.upper()) for ch in "abcdefghijklmnopqrstuvwxyz0123456789"},
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "shiftleft": 0xA0, "shiftright": 0xA1,
    "ctrl": 0x11, "ctrlleft": 0xA2, "ctrlright": 0xA3,
    "alt": 0x12, "altleft": 0xA4, "altright": 0xA5,
    "capslock": 0x14, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "winleft": 0x5B, "winright": 0x5C,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "nexttrack": 0xB0, "prevtrack": 0xB1, "playpause": 0xB3,
    "equal": 0xBB, "plus": 0xBB, "comma": 0xBC, "minus": 0xBD,
    "period": 0xBE, "slash": 0xBF, "backslash": 0xDC,
}

if sys.platform == "win32":
    from ctypes import wintypes

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]

    class _INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    _MOUSEEVENTF_MOVE = 0x0001
    _MOUSEEVENTF_LEFTDOWN = 0x0002
    _MOUSEEVENTF_LEFTUP = 0x0004
    _MOUSEEVENTF_RIGHTDOWN = 0x0008
    _MOUSEEVENTF_RIGHTUP = 0x0010
    _MOUSEEVENTF_MIDDLEDOWN = 0x0020
    _MOUSEEVENTF_MIDDLEUP = 0x0040
    _MOUSEEVENTF_WHEEL = 0x0800
    _MOUSEEVENTF_HWHEEL = 0x01000
    _MOUSEEVENTF_VIRTUALDESK = 0x4000
    _MOUSEEVENTF_ABSOLUTE = 0x8000
    _KEYEVENTF_EXTENDEDKEY = 0x0001
    _KEYEVENTF_KEYUP = 0x0002
    _KEYEVENTF_UNICODE = 0x0004

    _EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5C})

    _BTN_FLAGS = {
        "left": (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
        "right": (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
        "middle": (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
    }

    def _send_mouse_flag(flags: int, data: int = 0, extra_info: int = 0, dx: int = 0, dy: int = 0):
        inp = _INPUT()
        inp.type = 0
        inp.mi = _MOUSEINPUT(dx, dy, ctypes.c_uint32(data).value, flags, 0, extra_info)
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    def _mouse_click(button: str = "left", extra_info: int = 0):
        down_flag, up_flag = _BTN_FLAGS.get(button, (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP))
        events = (_INPUT * 2)()
        events[0].type = 0
        events[0].mi = _MOUSEINPUT(0, 0, 0, down_flag, 0, extra_info)
        events[1].type = 0
        events[1].mi = _MOUSEINPUT(0, 0, 0, up_flag, 0, extra_info)
        ctypes.windll.user32.SendInput(2, events, ctypes.sizeof(_INPUT))

    def _send_vk(vk: int, key_up: bool = False, extra_info: int = 0):
        flags = (_KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0) | (_KEYEVENTF_KEYUP if key_up else 0)
        inp = _INPUT()
        inp.type = 1
        inp.ki = _KEYBDINPUT(vk, 0, flags, 0, extra_info)
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    def _send_unicode(ch: str, extra_info: int = 0):
        """Types any character (accents, Hindi, emoji...) regardless of keyboard layout."""
        code = ord(ch)
        if code >= 0x10000:
            code -= 0x10000
            units = [0xD800 + (code >> 10), 0xDC00 + (code & 0x3FF)]
        else:
            units = [code]
        events = []
        for unit in units:
            for flags in (_KEYEVENTF_UNICODE, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
                inp = _INPUT()
                inp.type = 1
                inp.ki = _KEYBDINPUT(0, unit, flags, 0, extra_info)
                events.append(inp)
        arr = (_INPUT * len(events))(*events)
        ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))

    def _move_abs(x: int, y: int, extra_info: int = 0):
        if extra_info:
            u32 = ctypes.windll.user32
            vx = int(u32.GetSystemMetrics(76) or 0)
            vy = int(u32.GetSystemMetrics(77) or 0)
            vw = max(1, int(u32.GetSystemMetrics(78) or u32.GetSystemMetrics(0) or 1920))
            vh = max(1, int(u32.GetSystemMetrics(79) or u32.GetSystemMetrics(1) or 1080))
            nx = int(round(((int(x) - vx) * 65535) / max(1, vw - 1)))
            ny = int(round(((int(y) - vy) * 65535) / max(1, vh - 1)))
            _send_mouse_flag(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, 0, extra_info, nx, ny)
        else:
            ctypes.windll.user32.SetCursorPos(int(x), int(y))

    def _move_rel(dx: int, dy: int, extra_info: int = 0):
        _send_mouse_flag(_MOUSEEVENTF_MOVE, 0, extra_info, int(dx), int(dy))

    def _mouse_down(button: str = "left", extra_info: int = 0):
        _send_mouse_flag(_BTN_FLAGS.get(button, (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP))[0], 0, extra_info)

    def _mouse_up(button: str = "left", extra_info: int = 0):
        _send_mouse_flag(_BTN_FLAGS.get(button, (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP))[1], 0, extra_info)

    def _mouse_scroll(amount: int, horiz: bool = False, extra_info: int = 0):
        flag = _MOUSEEVENTF_HWHEEL if horiz else _MOUSEEVENTF_WHEEL
        _send_mouse_flag(flag, int(amount) * 120, extra_info)
else:
    def _send_vk(vk: int, key_up: bool = False, extra_info: int = 0):
        _ = (vk, key_up, extra_info)

    def _send_unicode(ch: str, extra_info: int = 0):
        if pyautogui is not None and ch.isascii() and ch.isprintable():
            pyautogui.write(ch)

    def _move_abs(x: int, y: int, extra_info: int = 0):
        if pyautogui is not None:
            pyautogui.moveTo(x, y)

    def _move_rel(dx: int, dy: int, extra_info: int = 0):
        if pyautogui is not None:
            pyautogui.moveRel(dx, dy)

    def _mouse_click(button: str = "left", extra_info: int = 0):
        if pyautogui is not None:
            pyautogui.click(button=button)

    def _mouse_down(button: str = "left", extra_info: int = 0):
        if pyautogui is not None:
            pyautogui.mouseDown(button=button)

    def _mouse_up(button: str = "left", extra_info: int = 0):
        if pyautogui is not None:
            pyautogui.mouseUp(button=button)

    def _mouse_scroll(amount: int, horiz: bool = False, extra_info: int = 0):
        if pyautogui is not None:
            if horiz:
                pyautogui.hscroll(amount)
            else:
                pyautogui.scroll(amount)


class InputController:
    """Translates (already validated) commands from phone or assistant into real OS input.

    Supports optional `extra_info` (AGENT_INJECTED_TAG) on every mouse and keyboard action
    so Win32 low-level hooks cleanly distinguish assistant actions from physical human input.
    """

    def move(self, nx, ny, screen_w, screen_h, offset_x=0, offset_y=0):
        x = offset_x + int(nx * max(1, screen_w - 1))
        y = offset_y + int(ny * max(1, screen_h - 1))
        _move_abs(x, y)

    def move_abs_px(self, x: int, y: int, extra_info: int = 0):
        _move_abs(int(x), int(y), extra_info=extra_info)

    def move_rel(self, dx: int, dy: int, extra_info: int = 0):
        if dx or dy:
            _move_rel(dx, dy, extra_info=extra_info)

    def click(self, button="left", extra_info: int = 0):
        _mouse_click(button, extra_info=extra_info)

    def double_click(self, button="left", extra_info: int = 0):
        _mouse_click(button, extra_info=extra_info)
        time.sleep(0.035)
        _mouse_click(button, extra_info=extra_info)

    def triple_click(self, button="left", extra_info: int = 0):
        for i in range(3):
            _mouse_click(button, extra_info=extra_info)
            if i < 2:
                time.sleep(0.035)

    def mouse_down(self, button="left", extra_info: int = 0):
        _mouse_down(button, extra_info=extra_info)

    def mouse_up(self, button="left", extra_info: int = 0):
        _mouse_up(button, extra_info=extra_info)

    def scroll(self, amount, extra_info: int = 0):
        _mouse_scroll(amount, horiz=False, extra_info=extra_info)

    def hscroll(self, amount, extra_info: int = 0):
        _mouse_scroll(amount, horiz=True, extra_info=extra_info)

    def type_text(self, text, extra_info: int = 0):
        for ch in text:
            if ch == "\n":
                self.press_key("enter", extra_info=extra_info)
            elif ch == "\t":
                self.press_key("tab", extra_info=extra_info)
            elif ch == "\r":
                continue
            else:
                _send_unicode(ch, extra_info=extra_info)

    def press_key(self, key, extra_info: int = 0):
        if key not in _ALLOWED_KEYS:
            raise ValueError(f"unknown key: {key!r}")
        if sys.platform == "win32" and extra_info and key in _WIN_VK:
            vk = _WIN_VK[key]
            _send_vk(vk, key_up=False, extra_info=extra_info)
            _send_vk(vk, key_up=True, extra_info=extra_info)
            return
        if pyautogui is not None:
            pyautogui.press(key)

    def key_down(self, key, extra_info: int = 0):
        if key not in _ALLOWED_KEYS:
            raise ValueError(f"unknown key: {key!r}")
        if sys.platform == "win32" and extra_info and key in _WIN_VK:
            _send_vk(_WIN_VK[key], key_up=False, extra_info=extra_info)
            return
        if pyautogui is not None:
            pyautogui.keyDown(key)

    def key_up(self, key, extra_info: int = 0):
        if key not in _ALLOWED_KEYS:
            raise ValueError(f"unknown key: {key!r}")
        if sys.platform == "win32" and extra_info and key in _WIN_VK:
            _send_vk(_WIN_VK[key], key_up=True, extra_info=extra_info)
            return
        if pyautogui is not None:
            pyautogui.keyUp(key)

    def hotkey(self, keys, extra_info: int = 0):
        if not isinstance(keys, list) or not 1 <= len(keys) <= 4 or any(k not in _ALLOWED_KEYS for k in keys):
            raise ValueError(f"bad hotkey: {keys!r}")
        if sys.platform == "win32" and extra_info and all(k in _WIN_VK for k in keys):
            for k in keys:
                _send_vk(_WIN_VK[k], key_up=False, extra_info=extra_info)
                time.sleep(0.01)
            for k in reversed(keys):
                _send_vk(_WIN_VK[k], key_up=True, extra_info=extra_info)
                time.sleep(0.01)
            return
        if pyautogui is not None:
            pyautogui.hotkey(*keys)
