import ctypes
import sys

import pyautogui

# FAILSAFE is off because remote moves to a screen corner would otherwise raise.
# The local way to stop everything is the tray icon -> Quit.
pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0

_ALLOWED_KEYS = set(pyautogui.KEYBOARD_KEYS)
_BUTTONS = ("left", "right", "middle")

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
    _KEYEVENTF_KEYUP = 0x0002
    _KEYEVENTF_UNICODE = 0x0004

    _BTN_FLAGS = {
        "left": (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
        "right": (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
        "middle": (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
    }

    def _send_mouse_flag(flags: int, data: int = 0, extra_info: int = 0):
        inp = _INPUT()
        inp.type = 0  # INPUT_MOUSE
        inp.mi = _MOUSEINPUT(0, 0, ctypes.c_uint32(data).value, flags, 0, extra_info)
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    def _mouse_click(button: str = "left", extra_info: int = 0):
        down_flag, up_flag = _BTN_FLAGS.get(button, (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP))
        events = (_INPUT * 2)()
        events[0].type = 0
        events[0].mi = _MOUSEINPUT(0, 0, 0, down_flag, 0, extra_info)
        events[1].type = 0
        events[1].mi = _MOUSEINPUT(0, 0, 0, up_flag, 0, extra_info)
        ctypes.windll.user32.SendInput(2, events, ctypes.sizeof(_INPUT))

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
                inp.type = 1  # INPUT_KEYBOARD
                inp.ki = _KEYBDINPUT(0, unit, flags, 0, extra_info)
                events.append(inp)
        arr = (_INPUT * len(events))(*events)
        ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))

    def _move_abs(x: int, y: int):
        ctypes.windll.user32.SetCursorPos(x, y)

    def _move_rel(dx: int, dy: int):
        inp = _INPUT()
        inp.type = 0  # INPUT_MOUSE
        inp.mi = _MOUSEINPUT(dx, dy, 0, _MOUSEEVENTF_MOVE, 0, 0)
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    def _mouse_down(button: str = "left"):
        _send_mouse_flag(_BTN_FLAGS.get(button, (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP))[0])

    def _mouse_up(button: str = "left"):
        _send_mouse_flag(_BTN_FLAGS.get(button, (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP))[1])

    def _mouse_scroll(amount: int, horiz: bool = False):
        flag = _MOUSEEVENTF_HWHEEL if horiz else _MOUSEEVENTF_WHEEL
        _send_mouse_flag(flag, int(amount) * 120)
else:
    def _send_unicode(ch: str, extra_info: int = 0):
        if ch.isascii() and ch.isprintable():
            pyautogui.write(ch)

    def _move_abs(x: int, y: int):
        pyautogui.moveTo(x, y)

    def _move_rel(dx: int, dy: int):
        pyautogui.moveRel(dx, dy)

    def _mouse_click(button: str = "left", extra_info: int = 0):
        pyautogui.click(button=button)

    def _mouse_down(button: str = "left"):
        pyautogui.mouseDown(button=button)

    def _mouse_up(button: str = "left"):
        pyautogui.mouseUp(button=button)

    def _mouse_scroll(amount: int, horiz: bool = False):
        if horiz:
            pyautogui.hscroll(amount)
        else:
            pyautogui.scroll(amount)


class InputController:
    """Translates (already validated) commands from the phone into real input."""

    def move(self, nx, ny, screen_w, screen_h, offset_x=0, offset_y=0):
        # nx, ny are normalized 0.0-1.0 over the active monitor
        x = offset_x + int(nx * max(1, screen_w - 1))
        y = offset_y + int(ny * max(1, screen_h - 1))
        _move_abs(x, y)

    def move_abs_px(self, x: int, y: int, extra_info: int = 0):
        _move_abs(int(x), int(y))

    def move_rel(self, dx: int, dy: int):
        if dx or dy:
            _move_rel(dx, dy)

    def click(self, button="left", extra_info: int = 0):
        _mouse_click(button, extra_info=extra_info)

    def double_click(self):
        _mouse_click("left")
        _mouse_click("left")

    def mouse_down(self, button="left"):
        _mouse_down(button)

    def mouse_up(self, button="left"):
        _mouse_up(button)

    def scroll(self, amount):
        _mouse_scroll(amount, horiz=False)

    def hscroll(self, amount):
        _mouse_scroll(amount, horiz=True)

    def type_text(self, text, extra_info: int = 0):
        for ch in text:
            if ch == "\n":
                pyautogui.press("enter")
            elif ch == "\t":
                pyautogui.press("tab")
            elif ch == "\r":
                continue
            else:
                _send_unicode(ch, extra_info=extra_info)

    def press_key(self, key):
        if key not in _ALLOWED_KEYS:
            raise ValueError(f"unknown key: {key!r}")
        pyautogui.press(key)

    def key_down(self, key):
        if key not in _ALLOWED_KEYS:
            raise ValueError(f"unknown key: {key!r}")
        pyautogui.keyDown(key)

    def key_up(self, key):
        if key not in _ALLOWED_KEYS:
            raise ValueError(f"unknown key: {key!r}")
        pyautogui.keyUp(key)

    def hotkey(self, keys):
        if not isinstance(keys, list) or not 1 <= len(keys) <= 4 or any(k not in _ALLOWED_KEYS for k in keys):
            raise ValueError(f"bad hotkey: {keys!r}")
        pyautogui.hotkey(*keys)
