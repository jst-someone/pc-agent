import asyncio
import csv
import ctypes
import io
import json
import logging
import socket
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import websockets

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

from capture import ScreenCapture
from discovery import DiscoveryResponder
from files import DOWNLOAD_MAGIC, FileReceiver, list_directory
from input_control import InputController
from pairing import PairingManager
from tray import TrayIcon, _local_ips
from win_helpers import (
    get_clipboard_seq,
    get_clipboard_text,
    get_uac_or_elevated_status,
    set_clipboard_text,
)

HOST = "0.0.0.0"
PORT = 8765
DOWNLOADS_DIR = Path.home() / "Downloads" / "RemotePC_Received"
LOG_PATH = Path.home() / ".remote_pc_agent.log"
AUTH_TIMEOUT_SECONDS = 15
MAX_MESSAGE_BYTES = 4 * 1024 * 1024  # incoming; file chunks from the app are 64 KB
MAX_FILE_BYTES = 2 * 1024 ** 3
CURSOR_HZ = 30

log = logging.getLogger("agent")

pairing = PairingManager()
capture = ScreenCapture()
input_ctrl = InputController()
tray = None
connected_clients = {}  # ws -> device_id
_mutex_handle = None
# pyautogui/SendInput calls run on one dedicated thread (keeps order, keeps the stream smooth)
_input_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="input")


def _acquire_single_instance() -> bool:
    global _mutex_handle
    if sys.platform != "win32":
        return True
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\RemotePCAgentMutex")
    if not handle:
        return True
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        ctypes.windll.kernel32.CloseHandle(handle)
        return False
    _mutex_handle = handle
    return True


def _detect_mac_address() -> str:
    if sys.platform == "win32":
        try:
            res = subprocess.run(
                ["getmac", "/v", "/fo", "csv", "/nh"],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0 and res.stdout:
                fallback = None
                for row in csv.reader(io.StringIO(res.stdout)):
                    if len(row) < 4:
                        continue
                    conn, adapter, mac, transport = row[0], row[1], row[2].strip(), row[3].strip()
                    if not mac or mac.upper() == "N/A":
                        continue
                    mac = mac.replace("-", ":").upper()
                    low = f"{conn} {adapter}".lower()
                    if any(skip in low for skip in ("vmware", "virtual", "hyper-v", "loopback", "bluetooth")):
                        continue
                    if "disconnected" not in transport.lower():
                        return mac
                    if fallback is None:
                        fallback = mac
                if fallback:
                    return fallback
        except Exception:
            pass
    node = uuid.getnode()
    return ":".join(f"{(node >> i) & 0xFF:02X}" for i in range(40, -1, -8))


MAC_ADDRESS = _detect_mac_address()


async def run_input(fn, *args):
    await asyncio.get_running_loop().run_in_executor(_input_pool, fn, *args)


def _unit(v):
    f = float(v)
    if f != f:
        raise ValueError("NaN")
    return min(1.0, max(0.0, f))


def _button(v):
    return v if v in ("left", "right", "middle") else "left"


_POWER_COMMANDS = {
    "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0", "1", "0"],
    "restart": ["shutdown", "/r", "/t", "10", "/c", "Remote PC Agent: restart requested"],
    "shutdown": ["shutdown", "/s", "/t", "10", "/c", "Remote PC Agent: shutdown requested"],
}


def _run_power_cmd(action: str):
    """Execute a Windows power management command (sleep, restart, shutdown)."""
    cmd = _POWER_COMMANDS.get(action)
    if cmd and sys.platform == "win32":
        subprocess.Popen(
            cmd,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


def _read_tail_logs(max_lines: int = 100) -> str:
    n = max(10, min(300, int(max_lines)))
    if not LOG_PATH.exists():
        return "(no log entries yet)"
    try:
        lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-n:]) or "(empty log)"
    except OSError as e:
        return f"(failed to read log: {e})"


async def handle_command(ws, receiver, held_buttons, held_keys, data, clip_state=None):
    t = data.get("type")
    if t == "mouse_move":
        await run_input(
            input_ctrl.move,
            _unit(data["x"]),
            _unit(data["y"]),
            capture.width,
            capture.height,
            capture.left,
            capture.top,
        )
    elif t == "mouse_rel":
        dx = max(-500, min(500, int(round(float(data.get("dx", 0))))))
        dy = max(-500, min(500, int(round(float(data.get("dy", 0))))))
        if dx or dy:
            await run_input(input_ctrl.move_rel, dx, dy)
    elif t == "click":
        await run_input(input_ctrl.click, _button(data.get("button")))
    elif t == "double_click":
        await run_input(input_ctrl.double_click)
    elif t == "drag_start":
        b = _button(data.get("button"))
        held_buttons.add(b)
        await run_input(input_ctrl.mouse_down, b)
    elif t == "drag_end":
        b = _button(data.get("button"))
        held_buttons.discard(b)
        await run_input(input_ctrl.mouse_up, b)
    elif t == "scroll":
        amount = max(-30, min(30, int(data.get("amount", 0))))
        if amount:
            await run_input(input_ctrl.scroll, amount)
        h_amount = max(-30, min(30, int(data.get("h_amount", 0))))
        if h_amount:
            await run_input(input_ctrl.hscroll, h_amount)
    elif t == "key_text":
        text = data.get("text")
        if isinstance(text, str) and text:
            await run_input(input_ctrl.type_text, text[:2000])
    elif t == "key_special":
        await run_input(input_ctrl.press_key, data.get("key"))
    elif t == "key_down":
        key = data.get("key")
        await run_input(input_ctrl.key_down, key)
        held_keys.add(key)
    elif t == "key_up":
        key = data.get("key")
        held_keys.discard(key)
        await run_input(input_ctrl.key_up, key)
    elif t == "hotkey":
        await run_input(input_ctrl.hotkey, data.get("keys"))
    elif t == "power":
        action = data.get("action", "")
        if action in _POWER_COMMANDS:
            log.info("Power command: %s", action)
            await run_input(_run_power_cmd, action)
    elif t == "ping":
        # Latency probe — echo back with server timestamp
        await ws.send(json.dumps({"type": "pong", "id": data.get("id")}))
    elif t == "set_quality":
        capture.set_quality(data.get("fps"), data.get("jpeg_quality"), data.get("scale"))
    elif t == "set_monitor":
        if capture.set_monitor(data.get("index")):
            await ws.send(json.dumps({
                "type": "monitor_changed",
                "index": capture.monitor_index,
                "screen_w": capture.width,
                "screen_h": capture.height,
            }))
    elif t == "set_crop":
        if capture.set_crop(data.get("x", 0.0), data.get("y", 0.0), data.get("w", 1.0), data.get("h", 1.0)):
            await ws.send(json.dumps({
                "type": "crop_changed",
                "cropped": capture.is_cropped,
                "screen_w": capture.width,
                "screen_h": capture.height,
            }))
    elif t == "ls":
        res = await asyncio.to_thread(list_directory, data.get("path"))
        await ws.send(json.dumps(res))
    elif t == "file_meta":
        await ws.send(json.dumps(receiver.start(data)))
    elif t == "set_clipboard":
        text = data.get("text")
        if isinstance(text, str) and text:
            clipped = text[:32768]
            ok = await asyncio.to_thread(set_clipboard_text, clipped)
            if clip_state is not None:
                clip_state["last_text"] = clipped
                clip_state["last_seq"] = get_clipboard_seq()
            await ws.send(json.dumps({"type": "clipboard_set", "ok": bool(ok)}))
    elif t == "get_logs":
        text = _read_tail_logs(data.get("lines", 100))
        await ws.send(json.dumps({"type": "logs", "text": text}))


async def _stream_file_download(ws, raw_path: str):
    """Streams a local PC file to the phone in 64 KB DOWNLOAD_MAGIC-prefixed binary frames."""
    try:
        p = Path(str(raw_path)).resolve()
        if not p.is_file():
            await ws.send(json.dumps({"type": "file_get_error", "reason": "Not a regular file"}))
            return
        size = p.stat().st_size
        if size > MAX_FILE_BYTES:
            await ws.send(json.dumps({"type": "file_get_error", "reason": "File exceeds 2 GB limit"}))
            return
        await ws.send(json.dumps({"type": "file_get_start", "name": p.name, "size": size}))
        with open(p, "rb") as f:
            while True:
                chunk = await asyncio.to_thread(f.read, 65536)
                if not chunk:
                    break
                await ws.send(DOWNLOAD_MAGIC + chunk)
                await asyncio.sleep(0)  # yield to keep input/screen responsive
        await ws.send(json.dumps({"type": "file_get_end", "name": p.name}))
    except (asyncio.CancelledError, websockets.ConnectionClosed):
        pass
    except OSError as e:
        try:
            await ws.send(json.dumps({"type": "file_get_error", "reason": str(e)}))
        except Exception:
            pass


async def handle_client(ws):
    authed = False
    stream_task = None
    cursor_task = None
    events_task = None
    download_task = None
    held_buttons = set()
    held_keys = set()
    clip_state = {"last_seq": get_clipboard_seq(), "last_text": None}
    receiver = FileReceiver(DOWNLOADS_DIR, MAX_FILE_BYTES)
    loop = asyncio.get_running_loop()

    def _auth_timeout():
        if not authed:
            asyncio.ensure_future(ws.close(1008, "auth timeout"))

    timeout_handle = loop.call_later(AUTH_TIMEOUT_SECONDS, _auth_timeout)
    try:
        async for message in ws:
            if isinstance(message, (bytes, bytearray)):
                if authed:
                    reply = receiver.write(bytes(message))
                    if reply:
                        await ws.send(json.dumps(reply))
                continue

            try:
                data = json.loads(message)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            msg_type = data.get("type")

            if not authed:
                if msg_type == "pair":
                    token, reason = pairing.try_pin(data.get("pin"), device_name=data.get("device_name"))
                    if token:
                        log.info("New device paired from %s", ws.remote_address)
                        print(f"\nDevice paired. New PIN for the next device: {pairing.current_pin}\n")
                        if tray:
                            tray.update_menu()
                        await ws.send(json.dumps({
                            "type": "pair_ok",
                            "token": token,
                            "pc_name": socket.gethostname(),
                            "pc_id": pairing.pc_id,
                            "relay_url": pairing.relay_url,
                            "mac": MAC_ADDRESS,
                        }))
                    else:
                        log.warning("Failed pairing attempt from %s (%s)", ws.remote_address, reason)
                        await ws.send(json.dumps({"type": "pair_fail", "reason": reason}))
                elif msg_type == "auth":
                    device_id = pairing.verify_token_device(data.get("token"))
                    if device_id is not None:
                        authed = True
                        capture.set_crop(0.0, 0.0, 1.0, 1.0)
                        capture.refresh_monitors()
                        connected_clients[ws] = device_id
                        if tray:
                            tray.set_connected(True)
                        await ws.send(json.dumps({
                            "type": "auth_ok",
                            "screen_w": capture.width,
                            "screen_h": capture.height,
                            "pc_name": socket.gethostname(),
                            "monitors": capture.monitor_count,
                            "monitor_index": capture.monitor_index,
                            "pc_id": pairing.pc_id,
                            "relay_url": pairing.relay_url,
                            "mac": MAC_ADDRESS,
                        }))
                        stream_task = asyncio.create_task(stream_screen(ws))
                        cursor_task = asyncio.create_task(stream_cursor(ws))
                        events_task = asyncio.create_task(stream_session_events(ws, clip_state))
                    else:
                        log.warning("Bad token from %s", ws.remote_address)
                        await ws.send(json.dumps({"type": "auth_fail"}))
                continue

            if msg_type == "get_file":
                if download_task and not download_task.done():
                    download_task.cancel()
                download_task = asyncio.create_task(_stream_file_download(ws, data.get("path", "")))
                continue

            try:
                await handle_command(ws, receiver, held_buttons, held_keys, data, clip_state)
            except websockets.ConnectionClosed:
                raise
            except (KeyError, TypeError, ValueError) as e:
                log.warning("Ignored bad %r command: %r", msg_type, e)
            except Exception:
                log.exception("Command %r failed", msg_type)

    except websockets.ConnectionClosed:
        pass
    finally:
        timeout_handle.cancel()
        if stream_task:
            stream_task.cancel()
        if cursor_task:
            cursor_task.cancel()
        if events_task:
            events_task.cancel()
        if download_task:
            download_task.cancel()
        receiver.abort()
        for b in list(held_buttons):  # don't leave a mouse button stuck down
            try:
                await run_input(input_ctrl.mouse_up, b)
            except Exception:
                pass
        for k in list(held_keys):  # don't leave a modifier key stuck down
            try:
                await run_input(input_ctrl.key_up, k)
            except Exception:
                pass
        connected_clients.pop(ws, None)
        if not connected_clients and tray:
            tray.set_connected(False)


async def stream_screen(ws):
    try:
        async for frame_bytes in capture.frame_stream():
            await ws.send(frame_bytes)
    except (asyncio.CancelledError, websockets.ConnectionClosed):
        pass
    except Exception:
        log.exception("stream failed")


async def stream_cursor(ws):
    last_pos = None
    interval = 1.0 / CURSOR_HZ
    try:
        while True:
            pos = capture.get_cursor_normalized()
            if pos is not None:
                if last_pos is None or abs(pos[0] - last_pos[0]) > 0.0005 or abs(pos[1] - last_pos[1]) > 0.0005:
                    last_pos = pos
                    await ws.send(json.dumps({
                        "type": "cursor",
                        "x": round(pos[0], 4),
                        "y": round(pos[1], 4),
                    }))
            await asyncio.sleep(interval)
    except (asyncio.CancelledError, websockets.ConnectionClosed):
        pass
    except Exception:
        log.exception("cursor stream failed")


async def stream_session_events(ws, clip_state: dict):
    last_uac = None
    tick = 0
    try:
        while True:
            # Clipboard sync check (~0.5s)
            seq = get_clipboard_seq()
            if seq != clip_state["last_seq"]:
                clip_state["last_seq"] = seq
                text = await asyncio.to_thread(get_clipboard_text)
                if text and text != clip_state.get("last_text"):
                    clip_state["last_text"] = text
                    await ws.send(json.dumps({"type": "clipboard", "text": text}))

            # Elevated window / UAC check (~1.0s)
            if tick % 2 == 0:
                uac_state = await asyncio.to_thread(get_uac_or_elevated_status)
                if uac_state != last_uac:
                    last_uac = uac_state
                    await ws.send(json.dumps({
                        "type": "uac_warning",
                        "active": uac_state[0],
                        "reason": uac_state[1],
                    }))
            tick += 1
            await asyncio.sleep(0.5)
    except (asyncio.CancelledError, websockets.ConnectionClosed):
        pass
    except Exception:
        log.exception("session events stream failed")


async def _wait_sleep_or_wakeup(delay_s: float, stop: asyncio.Event, wakeup: asyncio.Event):
    tasks = {
        asyncio.create_task(stop.wait()),
        asyncio.create_task(wakeup.wait()),
        asyncio.create_task(asyncio.sleep(delay_s)),
    }
    _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for p in pending:
        p.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


async def relay_loop(stop: asyncio.Event, wakeup: asyncio.Event):
    backoff = 2.0
    while not stop.is_set():
        wakeup.clear()
        url = pairing.relay_url
        if not url:
            if tray:
                tray.set_relay_status("Disabled")
            await _wait_sleep_or_wakeup(3600.0, stop, wakeup)
            continue

        if tray:
            tray.set_relay_status("Connecting...")
        try:
            async with websockets.connect(
                url,
                max_size=MAX_MESSAGE_BYTES,
                ping_interval=20,
                ping_timeout=20,
            ) as ws:
                await ws.send(json.dumps({
                    "type": "relay_register",
                    "pc_id": pairing.pc_id,
                    "secret": pairing.relay_secret,
                }))
                while not stop.is_set() and not wakeup.is_set():
                    recv_task = asyncio.create_task(ws.recv())
                    stop_task = asyncio.create_task(stop.wait())
                    wake_task = asyncio.create_task(wakeup.wait())
                    done, pending = await asyncio.wait(
                        {recv_task, stop_task, wake_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for p in pending:
                        p.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)

                    if stop.is_set() or wakeup.is_set():
                        break
                    raw = recv_task.result()
                    if not isinstance(raw, str):
                        continue
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    mtype = msg.get("type")
                    if mtype == "relay_registered":
                        backoff = 2.0
                        log.info("Registered on relay %s as %s", url, pairing.pc_id)
                        if tray:
                            tray.set_relay_status("Online")
                    elif mtype == "relay_session_start":
                        if tray:
                            tray.set_relay_status("Session active")
                        await handle_client(ws)
                        break
                    elif mtype == "relay_error":
                        log.warning("Relay rejected registration: %s", msg.get("reason"))
                        if tray:
                            tray.set_relay_status(f"Error ({msg.get('reason')})")
                        break
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.warning("Relay connection error: %s", e)
            if tray:
                tray.set_relay_status("Reconnecting...")

        if not stop.is_set() and not wakeup.is_set():
            await _wait_sleep_or_wakeup(backoff, stop, wakeup)
            backoff = min(15.0, backoff * 1.8)


def _revoke_device(device_id: str):  # runs on the event loop
    if pairing.revoke_device(device_id):
        for c, did in list(connected_clients.items()):
            if did == device_id:
                asyncio.ensure_future(c.close(1008, "revoked"))
        if tray:
            tray.update_menu()
        log.info("Revoked device %s", device_id)


def _revoke_all():  # runs on the event loop
    pairing.revoke_all()
    for c in list(connected_clients):
        asyncio.ensure_future(c.close(1008, "revoked"))
    if tray:
        tray.update_menu()
    log.info("All paired devices revoked")


def _setup_logging():
    handlers = [logging.FileHandler(LOG_PATH, encoding="utf-8")]
    if sys.stdout is not None:  # None under pythonw
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def main():
    global tray
    _setup_logging()
    if not _acquire_single_instance():
        log.info("Remote PC Agent is already running; exiting duplicate instance.")
        return

    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    relay_wakeup = asyncio.Event()

    def _update_relay_url(new_url: str):
        pairing.set_relay_url(new_url)
        loop.call_soon_threadsafe(relay_wakeup.set)

    tray = TrayIcon(
        on_quit=lambda: loop.call_soon_threadsafe(stop.set),
        get_pin=lambda: pairing.current_pin,
        on_revoke=lambda: loop.call_soon_threadsafe(_revoke_all),
        folder=DOWNLOADS_DIR,
        port=PORT,
        get_pc_id=lambda: pairing.pc_id,
        get_relay_url=lambda: pairing.relay_url,
        on_set_relay_url=_update_relay_url,
        get_devices=pairing.list_devices,
        on_revoke_device=lambda did: loop.call_soon_threadsafe(_revoke_device, did),
    )
    DiscoveryResponder(PORT).start()
    tray.start_in_thread()
    relay_task = asyncio.create_task(relay_loop(stop, relay_wakeup))

    ips = ", ".join(_local_ips()) or "unknown"
    print("=" * 56)
    print("Remote PC Agent running (tray icon -> Quit to stop)")
    print(f"PC Name: {socket.gethostname()} | LAN IP: {ips} | Port: {PORT}")
    print(f"PC ID (for Relay): {pairing.pc_id} | MAC: {MAC_ADDRESS}")
    print(f"Internet Relay: {pairing.relay_url or 'Not configured (tray -> Configure Internet Relay)'}")
    print(f"Pairing PIN (enter this once in the Android app): {pairing.current_pin}")
    print("=" * 56)

    async with websockets.serve(handle_client, HOST, PORT, max_size=MAX_MESSAGE_BYTES):
        await stop.wait()
    relay_task.cancel()
    await asyncio.gather(relay_task, return_exceptions=True)
    tray.stop()


if __name__ == "__main__":
    asyncio.run(main())
