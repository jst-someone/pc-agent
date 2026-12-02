import asyncio
import ctypes
from ctypes import wintypes
import io
import json
import logging
import os
import sys
import time
from pathlib import Path

import mss
from PIL import Image
import websockets

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

PROGRAM_DATA_DIR = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "RemotePC"
KEY_PATH = PROGRAM_DATA_DIR / "broker.key"
LOG_PATH = PROGRAM_DATA_DIR / "winlogon_worker.log"
BROKER_URL = "ws://127.0.0.1:8769"

logging.basicConfig(
    level=logging.INFO,
    filename=str(LOG_PATH),
    format="%(asctime)s %(levelname)s winlogon_worker: %(message)s",
)
log = logging.getLogger("winlogon_worker")

_user32 = ctypes.windll.user32

class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]

class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]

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
_KEYEVENTF_EXTENDEDKEY = 0x0001

_VK_MAP = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
}
_EXTENDED_VKS = {0x25, 0x26, 0x27, 0x28, 0x2E, 0x5B}

_BTN_FLAGS = {
    "left": (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
    "right": (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
    "middle": (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
}


def _send_inputs(items: list[_INPUT]):
    if not items:
        return
    arr = (_INPUT * len(items))(*items)
    _user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT))


def _vk_event(vk: int, key_up: bool = False) -> _INPUT:
    inp = _INPUT()
    inp.type = 1
    flags = _KEYEVENTF_KEYUP if key_up else 0
    if vk in _EXTENDED_VKS:
        flags |= _KEYEVENTF_EXTENDEDKEY
    scan = _user32.MapVirtualKeyW(vk, 0)
    inp.ki = _KEYBDINPUT(vk, scan, flags, 0, 0)
    return inp


def _press_vk(vk: int):
    _send_inputs([_vk_event(vk, False), _vk_event(vk, True)])


def _type_text_winlogon(text: str):
    """Types text using VkKeyScanW hardware VK codes (works in LogonUI XAML PIN fields)."""
    for ch in text:
        if ch == "\n":
            _press_vk(0x0D)
            continue
        if ch == "\t":
            _press_vk(0x09)
            continue
        if ch == "\r":
            continue
        res = _user32.VkKeyScanW(ord(ch))
        if res != -1:
            vk = res & 0xFF
            shift_state = (res >> 8) & 0xFF
            seq = []
            if shift_state & 1:
                seq.append(_vk_event(0x10, False))
            if shift_state & 2:
                seq.append(_vk_event(0x11, False))
            if shift_state & 4:
                seq.append(_vk_event(0x12, False))
            seq.append(_vk_event(vk, False))
            seq.append(_vk_event(vk, True))
            if shift_state & 4:
                seq.append(_vk_event(0x12, True))
            if shift_state & 2:
                seq.append(_vk_event(0x11, True))
            if shift_state & 1:
                seq.append(_vk_event(0x10, True))
            _send_inputs(seq)
        else:
            code = ord(ch)
            ev_down = _INPUT()
            ev_down.type = 1
            ev_down.ki = _KEYBDINPUT(0, code, _KEYEVENTF_UNICODE, 0, 0)
            ev_up = _INPUT()
            ev_up.type = 1
            ev_up.ki = _KEYBDINPUT(0, code, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, 0)
            _send_inputs([ev_down, ev_up])


def _handle_input_command(data: dict, mon: dict):
    t = data.get("type")
    if t == "mouse_move":
        nx = min(1.0, max(0.0, float(data["x"])))
        ny = min(1.0, max(0.0, float(data["y"])))
        x = mon["left"] + int(nx * max(1, mon["width"] - 1))
        y = mon["top"] + int(ny * max(1, mon["height"] - 1))
        _user32.SetCursorPos(x, y)
    elif t == "mouse_rel":
        dx = max(-500, min(500, int(round(float(data.get("dx", 0))))))
        dy = max(-500, min(500, int(round(float(data.get("dy", 0))))))
        if dx or dy:
            inp = _INPUT()
            inp.type = 0
            inp.mi = _MOUSEINPUT(dx, dy, 0, _MOUSEEVENTF_MOVE, 0, 0)
            _send_inputs([inp])
    elif t == "click":
        btn = data.get("button", "left")
        d_flag, u_flag = _BTN_FLAGS.get(btn, _BTN_FLAGS["left"])
        e1, e2 = _INPUT(), _INPUT()
        e1.type, e2.type = 0, 0
        e1.mi = _MOUSEINPUT(0, 0, 0, d_flag, 0, 0)
        e2.mi = _MOUSEINPUT(0, 0, 0, u_flag, 0, 0)
        _send_inputs([e1, e2])
    elif t == "double_click":
        for _ in range(2):
            _handle_input_command({"type": "click", "button": "left"}, mon)
    elif t == "drag_start":
        btn = data.get("button", "left")
        d_flag, _ = _BTN_FLAGS.get(btn, _BTN_FLAGS["left"])
        inp = _INPUT()
        inp.type = 0
        inp.mi = _MOUSEINPUT(0, 0, 0, d_flag, 0, 0)
        _send_inputs([inp])
    elif t == "drag_end":
        btn = data.get("button", "left")
        _, u_flag = _BTN_FLAGS.get(btn, _BTN_FLAGS["left"])
        inp = _INPUT()
        inp.type = 0
        inp.mi = _MOUSEINPUT(0, 0, 0, u_flag, 0, 0)
        _send_inputs([inp])
    elif t == "scroll":
        amt = max(-30, min(30, int(data.get("amount", 0))))
        if amt:
            inp = _INPUT()
            inp.type = 0
            inp.mi = _MOUSEINPUT(0, 0, ctypes.c_uint32(amt * 120).value, _MOUSEEVENTF_WHEEL, 0, 0)
            _send_inputs([inp])
        hamt = max(-30, min(30, int(data.get("h_amount", 0))))
        if hamt:
            inp = _INPUT()
            inp.type = 0
            inp.mi = _MOUSEINPUT(0, 0, ctypes.c_uint32(hamt * 120).value, _MOUSEEVENTF_HWHEEL, 0, 0)
            _send_inputs([inp])
    elif t == "key_text":
        txt = data.get("text")
        if isinstance(txt, str) and txt:
            _type_text_winlogon(txt[:200])
    elif t == "key_special":
        vk = _VK_MAP.get(str(data.get("key", "")).lower())
        if vk:
            _press_vk(vk)
    elif t == "hotkey":
        keys = data.get("keys")
        if isinstance(keys, list):
            vks = [_VK_MAP.get(str(k).lower()) or (_user32.VkKeyScanW(ord(str(k)[0])) & 0xFF if str(k) else 0) for k in keys]
            vks = [v for v in vks if v]
            if vks:
                seq = [_vk_event(v, False) for v in vks] + [_vk_event(v, True) for v in reversed(vks)]
                _send_inputs(seq)


async def main():
    secret = KEY_PATH.read_text(encoding="utf-8").strip() if KEY_PATH.exists() else ""
    if not secret:
        log.error("Missing broker.key")
        return

    with mss.mss() as sct:
        monitors = sct.monitors[1:] or [sct.monitors[0]]
        mon = dict(monitors[0])

    async with websockets.connect(BROKER_URL, max_size=4 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"type": "worker_hello", "secret": secret}))
        stop = asyncio.Event()

        async def pump_frames():
            with mss.mss() as sct:
                while not stop.is_set():
                    t0 = time.monotonic()
                    try:
                        img = sct.grab(mon)
                    except Exception as e:
                        log.info("Winlogon capture ended: %s", e)
                        stop.set()
                        break
                    pil = Image.frombytes("RGB", img.size, img.bgra, "raw", "BGRX")
                    if pil.width > 1280:
                        scale = 1280 / pil.width
                        pil = pil.resize((1280, max(1, int(pil.height * scale))), Image.Resampling.BILINEAR)
                    buf = io.BytesIO()
                    pil.save(buf, format="JPEG", quality=62, subsampling=2)
                    await ws.send(buf.getvalue())
                    elapsed = time.monotonic() - t0
                    await asyncio.sleep(max(0.02, (1 / 20) - elapsed))

        async def recv_cmds():
            try:
                async for raw in ws:
                    if not isinstance(raw, str):
                        continue
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    if msg.get("type") == "stop":
                        stop.set()
                        break
                    _handle_input_command(msg, mon)
            except websockets.ConnectionClosed:
                stop.set()

        await asyncio.gather(pump_frames(), recv_cmds(), return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        log.exception("winlogon_worker crashed")
