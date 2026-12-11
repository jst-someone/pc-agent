import asyncio
import hashlib
import hmac
import io
import json
import logging
import queue
import secrets
import socket
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk
import websockets

from adb_bridge import AdbMobileBridge
from discovery import DISCOVERY_PORT, MAGIC
from files import DOWNLOAD_MAGIC, safe_name
import win_ui as ui

CONFIG_PATH = Path.home() / ".remote_pc_viewer.json"
DOWNLOADS_DIR = Path.home() / "Documents" / "Remote PC"
MAX_MESSAGE_BYTES = 4 * 1024 * 1024

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s viewer: %(message)s")
log = logging.getLogger("viewer")


def scan_lan_devices(timeout: float = 1.6) -> list[dict]:
    """Broadcasts discovery probe on LAN and returns [{name, host, port}]."""
    results: dict[tuple[str, int], dict] = {}
    targets = {"255.255.255.255"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                parts = ip.split(".")
                if len(parts) == 4:
                    targets.add(f"{parts[0]}.{parts[1]}.{parts[2]}.255")
    except OSError:
        pass

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.25)
    try:
        sock.bind(("0.0.0.0", 0))
        for _ in range(2):
            for t in targets:
                try:
                    sock.sendto(MAGIC, (t, DISCOVERY_PORT))
                except OSError:
                    pass
            time.sleep(0.1)

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            text = data.decode("utf-8", errors="ignore").strip()
            parts = text.split("|")
            if len(parts) >= 3 and parts[0] == "REMOTE_PC_AGENT":
                try:
                    port = int(parts[2])
                except ValueError:
                    continue
                host = addr[0]
                results[(host, port)] = {"name": parts[1], "host": host, "port": port}
    finally:
        sock.close()
    return sorted(results.values(), key=lambda d: d["name"].lower())


class ViewerConfig:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = path
        self.devices: list[dict] = []
        self.load()

    def load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("devices"), list):
                self.devices = [d for d in data["devices"] if isinstance(d, dict) and d.get("token")]
        except (OSError, ValueError):
            self.devices = []

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"devices": self.devices}, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def upsert(self, entry: dict):
        key = entry.get("pc_id") or f"{entry.get('host')}:{entry.get('port')}" or entry.get("relay_url")
        if not key:
            return
        entry["key"] = key
        self.devices = [d for d in self.devices if d.get("key") != key]
        self.devices.insert(0, entry)
        self.save()

    def remove(self, key: str):
        self.devices = [d for d in self.devices if d.get("key") != key]
        self.save()


def _build_relay_connect(pc_id: str, client_key: str | None = None, pairing_attempt: bool = False) -> str:
    payload: dict = {"type": "relay_connect", "pc_id": pc_id}
    if client_key:
        ts = int(time.time())
        nonce = secrets.token_hex(8)
        msg = f"{pc_id}:{ts}:{nonce}".encode("utf-8")
        payload["client_ts"] = ts
        payload["client_nonce"] = nonce
        payload["client_proof"] = hmac.new(client_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    elif pairing_attempt:
        payload["pairing_attempt"] = True
    return json.dumps(payload)


class RemoteSessionClient:
    """Async WebSocket controller running on a background thread."""

    def __init__(self, ui_queue: queue.Queue):
        self.ui_queue = ui_queue
        self.loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ws = None
        self._stop_event: asyncio.Event | None = None
        self._outbox: asyncio.Queue | None = None

    def start_connect(self, endpoints: list[dict], token: str | None = None, pin: str | None = None, no_screen: bool = False):
        self.disconnect()
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(endpoints, token, pin, no_screen),
            daemon=True,
        )
        self._thread.start()

    def send_cmd(self, payload: dict):
        loop = self.loop
        outbox = self._outbox
        if loop and outbox and not loop.is_closed():
            loop.call_soon_threadsafe(outbox.put_nowait, json.dumps(payload))

    def send_file_path(self, path: Path):
        loop = self.loop
        if loop and not loop.is_closed():
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._upload_file(path)))

    async def _upload_file(self, path: Path):
        outbox = self._outbox
        if outbox is None or not path.is_file():
            return
        try:
            size = path.stat().st_size
            await outbox.put(json.dumps({"type": "file_meta", "name": path.name, "size": size}))
            self._emit("status", text=f"Sending {path.name}...")
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    await outbox.put(chunk)
                    while outbox.qsize() > 32:
                        await asyncio.sleep(0.02)
        except Exception as e:
            self._emit("status", text=f"Send failed: {e}")

    def disconnect(self):
        loop = self.loop
        stop = self._stop_event
        if loop and stop and not loop.is_closed():
            loop.call_soon_threadsafe(stop.set)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def _emit(self, kind: str, **data):
        self.ui_queue.put({"kind": kind, **data})

    def _run_loop(self, endpoints: list[dict], token: str | None, pin: str | None, no_screen: bool):
        loop = asyncio.new_event_loop()
        self.loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._connect_flow(endpoints, token, pin, no_screen))
        finally:
            self.loop = None
            loop.close()

    async def _connect_flow(self, endpoints: list[dict], token: str | None, pin: str | None, no_screen: bool):
        self._stop_event = asyncio.Event()
        self._outbox = asyncio.Queue()
        last_err = "Could not connect"

        for ep in endpoints:
            if self._stop_event.is_set():
                return
            url = ep["url"]
            is_relay = bool(ep.get("is_relay"))
            pc_id = ep.get("pc_id", "")
            label = ep.get("label", "LAN")
            self._emit("status", text=f"Connecting via {label} ({url})...")
            dl_handle = None
            dl_part = None
            dl_final = None
            try:
                async with websockets.connect(
                    url,
                    max_size=MAX_MESSAGE_BYTES,
                    open_timeout=30 if is_relay else 5,
                    happy_eyeballs_delay=0.25,
                    ping_interval=20,
                    ping_timeout=20,
                ) as ws:
                    self._ws = ws
                    try:
                        raw_sock = ws.transport.get_extra_info("socket")
                        if raw_sock is not None:
                            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                    if is_relay:
                        await ws.send(_build_relay_connect(
                            pc_id=pc_id,
                            client_key=ep.get("relay_client_key"),
                            pairing_attempt=(pin is not None),
                        ))
                    elif pin is not None:
                        await ws.send(json.dumps({
                            "type": "pair",
                            "pin": pin,
                            "device_name": socket.gethostname(),
                        }))
                    else:
                        await ws.send(json.dumps({"type": "auth", "token": token, "no_screen": no_screen}))

                    sender = asyncio.create_task(self._send_pump(ws))
                    pinger = asyncio.create_task(self._ping_pump())
                    try:
                        while not self._stop_event.is_set():
                            recv_task = asyncio.create_task(ws.recv())
                            stop_task = asyncio.create_task(self._stop_event.wait())
                            done, pending = await asyncio.wait(
                                {recv_task, stop_task},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            for p in pending:
                                p.cancel()
                            await asyncio.gather(*pending, return_exceptions=True)
                            if self._stop_event.is_set():
                                break
                            raw = recv_task.result()
                            if isinstance(raw, (bytes, bytearray)):
                                b = bytes(raw)
                                if b.startswith(DOWNLOAD_MAGIC):
                                    if dl_handle is not None:
                                        dl_handle.write(b[len(DOWNLOAD_MAGIC):])
                                    continue
                                self._emit("frame", data=b)
                                continue

                            try:
                                msg = json.loads(raw)
                            except ValueError:
                                continue
                            mtype = msg.get("type")
                            if mtype == "relay_connected":
                                if pin is not None:
                                    await ws.send(json.dumps({
                                        "type": "pair",
                                        "pin": pin,
                                        "device_name": socket.gethostname(),
                                    }))
                                else:
                                    await ws.send(json.dumps({"type": "auth", "token": token, "no_screen": no_screen}))
                            elif mtype == "relay_error":
                                last_err = f"Relay: {msg.get('reason')}"
                                break
                            elif mtype == "pair_ok":
                                self._emit("pair_ok", msg=msg, endpoint=ep)
                                token = msg.get("token")
                                pin = None
                                await ws.send(json.dumps({"type": "auth", "token": token, "no_screen": no_screen}))
                            elif mtype == "pair_fail":
                                self._emit("error", text=f"Pairing failed: {msg.get('reason')}")
                                return
                            elif mtype == "auth_ok":
                                self._emit("auth_ok", msg=msg, label=label)
                            elif mtype == "auth_fail":
                                self._emit("error", text="Saved pairing was rejected — pair again with PIN.")
                                return
                            elif mtype == "pong":
                                self._emit("pong", sent_id=msg.get("id"))
                            elif mtype == "clipboard":
                                self._emit("clipboard", text=msg.get("text", ""))
                            elif mtype == "file_done":
                                self._emit("status", text=f"Saved on device: {msg.get('name')}")
                            elif mtype == "file_error":
                                self._emit("status", text=f"Upload failed: {msg.get('reason')}")
                            elif mtype == "dir_list":
                                self._emit("dir_list", msg=msg)
                            elif mtype == "dir_list_error":
                                self._emit("status", text=f"Browse error: {msg.get('reason')}")
                            elif mtype == "file_op_result":
                                self._emit("status", text=msg.get("message", "File op done"))
                                if msg.get("ok"):
                                    self._emit("refresh_dir")
                            elif mtype == "stats_update":
                                self._emit("stats_update", stats=msg.get("stats", {}))
                            elif mtype == "app_list":
                                self._emit("app_list", apps=msg.get("apps", []))
                            elif mtype == "action_result":
                                self._emit("status", text=msg.get("message", ""))
                            elif mtype == "file_get_start":
                                if dl_handle is not None:
                                    dl_handle.close()
                                DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
                                fname = safe_name(msg.get("name", "download.bin"))
                                cand = DOWNLOADS_DIR / fname
                                if cand.exists():
                                    stem, suf = cand.stem, cand.suffix
                                    for idx in range(1, 1000):
                                        alt = DOWNLOADS_DIR / f"{stem} ({idx}){suf}"
                                        if not alt.exists():
                                            cand = alt
                                            break
                                dl_final = cand
                                dl_part = cand.with_name(cand.name + ".part")
                                dl_handle = open(dl_part, "wb")
                                self._emit("status", text=f"Downloading {cand.name}...")
                            elif mtype == "file_get_end":
                                if dl_handle is not None:
                                    dl_handle.close()
                                    dl_handle = None
                                if dl_part is not None and dl_final is not None and dl_part.exists():
                                    dl_part.replace(dl_final)
                                    self._emit("status", text=f"Saved to {dl_final}")
                                dl_part = dl_final = None
                            elif mtype == "file_get_error":
                                if dl_handle is not None:
                                    dl_handle.close()
                                    dl_handle = None
                                if dl_part is not None and dl_part.exists():
                                    dl_part.unlink(missing_ok=True)
                                dl_part = dl_final = None
                                self._emit("status", text=f"Download failed: {msg.get('reason')}")
                    finally:
                        if dl_handle is not None:
                            dl_handle.close()
                        if dl_part is not None and dl_part.exists():
                            dl_part.unlink(missing_ok=True)
                        sender.cancel()
                        pinger.cancel()
                        await asyncio.gather(sender, pinger, return_exceptions=True)
                        self._ws = None
                    if self._stop_event.is_set():
                        self._emit("disconnected", text="Disconnected")
                        return
            except Exception as e:
                last_err = str(e)
        self._emit("disconnected", text=f"Disconnected ({last_err})")

    async def _send_pump(self, ws):
        try:
            while True:
                item = await self._outbox.get()
                await ws.send(item)
        except (asyncio.CancelledError, websockets.ConnectionClosed):
            pass

    async def _ping_pump(self):
        pid = 0
        try:
            while True:
                await asyncio.sleep(1.0)
                pid += 1
                self._emit("ping_sent", id=pid, ts=time.monotonic())
                await self._outbox.put(json.dumps({"type": "ping", "id": pid}))
        except (asyncio.CancelledError, websockets.ConnectionClosed):
            pass


class MobileViewerApp:
    def __init__(self, root: tk.Tk):
        ui.enable_dpi_awareness()
        self.root = root
        self.root.title("Remote Mobile / Device Controller")
        self.root.geometry("980x780")
        self.root.minsize(480, 380)
        self.root.resizable(True, True)
        self.root.configure(bg=ui.BG)
        ui.apply_window_icon(self.root)

        self.config = ViewerConfig()
        self.ui_queue: queue.Queue = queue.Queue()
        self.client = RemoteSessionClient(self.ui_queue)
        self.connected = False
        self.ping_times: dict[int, float] = {}
        self.latest_photo = None
        self.disp_rect = None  # (left, top, disp_w, disp_h)
        self.frame_size = (1, 1)

        # Mouse drag/click tracking
        self._pressed = False
        self._dragging = False
        self._down_xy = (0, 0)
        self._last_move_sent = 0.0
        self._remote_clipboard = ""
        self._current_dir = ""
        self._adb: AdbMobileBridge | None = None
        self._adb_stop = threading.Event()
        self._adb_thread: threading.Thread | None = None
        self._adb_down_norm: tuple[float, float] | None = None

        self._build_ui()
        self._refresh_saved_dropdown()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(20, self._poll_queue)

    def _build_ui(self):
        ui.style_ttk(self.root)

        top = tk.Frame(self.root, bg=ui.SURFACE, padx=12, pady=10)
        top.pack(fill=tk.X)
        tk.Frame(self.root, bg=ui.BORDER, height=1).pack(fill=tk.X)

        tk.Label(top, text="Saved:", bg=ui.SURFACE, fg=ui.MUTED, font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        self.saved_var = tk.StringVar()
        self.saved_combo = ttk.Combobox(top, textvariable=self.saved_var, state="readonly", width=22)
        self.saved_combo.pack(side=tk.LEFT, padx=(6, 8))
        self.saved_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_select_saved())

        ui.flat_btn(top, "Scan LAN", self._scan_lan, bg=ui.CARD, padx=10, pady=5).pack(side=tk.LEFT, padx=(0, 8))

        self.relay_var = tk.BooleanVar(value=False)
        tk.Checkbutton(top, text="Relay", variable=self.relay_var, bg=ui.SURFACE, fg=ui.FG,
                       selectcolor=ui.CARD, activebackground=ui.SURFACE, activeforeground=ui.FG,
                       font=("Segoe UI", 9), command=self._toggle_relay_fields).pack(side=tk.LEFT)

        self.host_var = tk.StringVar()
        self.host_entry = tk.Entry(top, textvariable=self.host_var, width=21,
                                   bg=ui.CARD, fg=ui.FG, insertbackground=ui.FG, relief=tk.FLAT,
                                   font=("Segoe UI", 9))
        self.host_entry.pack(side=tk.LEFT, padx=(4, 6), ipady=4)

        self.id_label = tk.Label(top, text="ID:", bg=ui.SURFACE, fg=ui.MUTED, font=("Segoe UI", 9))
        self.pc_id_var = tk.StringVar()
        self.pc_id_entry = tk.Entry(top, textvariable=self.pc_id_var, width=13,
                                    bg=ui.CARD, fg=ui.FG, insertbackground=ui.FG, relief=tk.FLAT,
                                    font=("Segoe UI", 9))

        tk.Label(top, text="PIN:", bg=ui.SURFACE, fg=ui.MUTED, font=("Segoe UI", 9)).pack(side=tk.LEFT)
        self.pin_var = tk.StringVar()
        self.pin_entry = tk.Entry(top, textvariable=self.pin_var, width=8,
                                  bg=ui.CARD, fg=ui.FG, insertbackground=ui.FG, relief=tk.FLAT,
                                  font=("Segoe UI", 9))
        self.pin_entry.pack(side=tk.LEFT, padx=(4, 8), ipady=4)

        self.connect_btn = ui.flat_btn(top, "Connect / Pair", self._connect_clicked, bg=ui.PRIMARY, padx=12, pady=5, bold=True)
        self.connect_btn.pack(side=tk.LEFT, padx=(0, 6))

        ui.flat_btn(top, "Forget", self._forget_selected, bg=ui.BAD_BG, fg="#FCA5A5", hover_bg="#7F1D1D", padx=10, pady=5).pack(side=tk.LEFT, padx=(0, 6))
        ui.flat_btn(top, "ADB Mode", self._connect_adb_dialog, bg="#0F766E", fg="#CCFBF1", hover_bg="#115E59", padx=10, pady=5).pack(side=tk.LEFT)

        # Remote screen canvas
        self.canvas = tk.Canvas(self.root, bg=ui.BG, highlightthickness=0, takefocus=1)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._render_current_frame())
        self.canvas.bind("<ButtonPress-1>", self._on_left_down)
        self.canvas.bind("<B1-Motion>", self._on_left_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_left_up)
        self.canvas.bind("<Double-Button-1>", self._on_double_click)
        self.canvas.bind("<Button-3>", self._on_right_click)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Key>", self._on_key)

        # Bottom mobile navigation & quality bar (two neat rows so nothing clips)
        tk.Frame(self.root, bg=ui.BORDER, height=1).pack(fill=tk.X)
        bot_wrap = tk.Frame(self.root, bg=ui.SURFACE, padx=12, pady=8)
        bot_wrap.pack(fill=tk.X)

        bot_nav = tk.Frame(bot_wrap, bg=ui.SURFACE)
        bot_nav.pack(fill=tk.X, pady=(0, 6))

        nav_buttons = [
            ("◀ Back", {"type": "key_special", "key": "back"}),
            ("● Home", {"type": "key_special", "key": "home"}),
            ("▢ Recents", {"type": "key_special", "key": "recents"}),
            ("🔔 Notif", {"type": "key_special", "key": "notifications"}),
            ("🔊 Vol+", {"type": "key_special", "key": "volume_up"}),
            ("🔉 Vol-", {"type": "key_special", "key": "volume_down"}),
            ("🔒 Lock/Wake", {"type": "power", "action": "lock"}),
        ]
        for label, cmd in nav_buttons:
            ui.flat_btn(
                bot_nav, label, lambda c=cmd: self._send_nav(c), bg=ui.CARD, padx=10, pady=5, size=9
            ).pack(side=tk.LEFT, padx=(0, 6))

        self.status_var = tk.StringVar(value="Ready — Scan LAN, ADB Mode, or select a saved device.")
        tk.Label(bot_nav, textvariable=self.status_var, bg=ui.SURFACE, fg=ui.MUTED,
                 font=("Segoe UI", 9), anchor=tk.E).pack(side=tk.RIGHT, fill=tk.X, expand=True)

        bot_tools = tk.Frame(bot_wrap, bg=ui.SURFACE)
        bot_tools.pack(fill=tk.X)

        ui.flat_btn(bot_tools, "Send Text", self._send_text_prompt, bg=ui.PRIMARY, padx=10, pady=5, size=9, bold=True).pack(side=tk.LEFT, padx=(0, 6))
        ui.flat_btn(bot_tools, "Send File", self._send_file, bg=ui.CARD, fg="#34D399", padx=10, pady=5, size=9).pack(side=tk.LEFT, padx=(0, 6))
        ui.flat_btn(bot_tools, "Get File", self._browse_files, bg=ui.CARD, fg="#34D399", padx=10, pady=5, size=9).pack(side=tk.LEFT, padx=(0, 6))
        ui.flat_btn(bot_tools, "Clipboard", self._send_clipboard, bg=ui.CARD, fg="#60A5FA", padx=10, pady=5, size=9).pack(side=tk.LEFT, padx=(0, 6))
        ui.flat_btn(bot_tools, "Stats", lambda: self.client.send_cmd({"type": "get_stats"}), bg=ui.CARD, fg="#FBBF24", padx=10, pady=5, size=9).pack(side=tk.LEFT, padx=(0, 6))
        ui.flat_btn(bot_tools, "Apps", lambda: self.client.send_cmd({"type": "list_apps"}), bg=ui.CARD, fg="#C084FC", padx=10, pady=5, size=9).pack(side=tk.LEFT, padx=(0, 6))

        self.no_screen_var = tk.BooleanVar(value=False)
        tk.Checkbutton(bot_tools, text="No Screen", variable=self.no_screen_var, bg=ui.SURFACE, fg=ui.FG,
                       selectcolor=ui.CARD, activebackground=ui.SURFACE, activeforeground=ui.FG,
                       font=("Segoe UI", 9), command=self._toggle_stream).pack(side=tk.LEFT, padx=(4, 6))

        self.quality_var = tk.StringVar(value="balanced")
        q_menu = ttk.Combobox(bot_tools, textvariable=self.quality_var, values=["fast", "balanced", "sharp"],
                              state="readonly", width=9)
        q_menu.pack(side=tk.LEFT, padx=(4, 8))
        q_menu.bind("<<ComboboxSelected>>", lambda _e: self._apply_quality())

        ui.flat_btn(bot_tools, "ADB Mode", self._connect_adb_dialog, bg="#0F766E", fg="#CCFBF1", hover_bg="#115E59", padx=11, pady=5, size=9).pack(side=tk.RIGHT)
        self._last_pil_image: Image.Image | None = None

    def _toggle_relay_fields(self):
        if self.relay_var.get():
            self.id_label.pack(side=tk.LEFT, before=self.pin_entry)
            self.pc_id_entry.pack(side=tk.LEFT, padx=(4, 8), ipady=3, before=self.pin_entry)
        else:
            self.id_label.pack_forget()
            self.pc_id_entry.pack_forget()

    def _refresh_saved_dropdown(self, select_first: bool = False):
        labels = [
            f"{d.get('name', 'Device')} ({d.get('pc_id') or d.get('host')})"
            for d in self.config.devices
        ]
        self.saved_combo["values"] = labels
        if labels and (select_first or not self.saved_var.get()):
            self.saved_combo.current(0)
            self._on_select_saved()

    def _on_select_saved(self):
        idx = self.saved_combo.current()
        if idx < 0 or idx >= len(self.config.devices):
            return
        d = self.config.devices[idx]
        if d.get("relay_url") and not d.get("host"):
            self.relay_var.set(True)
            self._toggle_relay_fields()
            self.host_var.set(d.get("relay_url", ""))
            self.pc_id_var.set(d.get("pc_id", ""))
        else:
            self.relay_var.set(False)
            self._toggle_relay_fields()
            self.host_var.set(f"{d.get('host')}:{d.get('port', 8765)}")
            self.pc_id_var.set(d.get("pc_id", ""))

    def _scan_lan(self):
        self.status_var.set("Scanning LAN for phones/devices...")

        def worker():
            found = scan_lan_devices()
            self.ui_queue.put({"kind": "lan_scan", "devices": found})

        threading.Thread(target=worker, daemon=True).start()

    def _pick_scanned_device(self, devices: list[dict]):
        if not devices:
            self.status_var.set("No devices found on LAN. Make sure Share This Phone / Agent is running.")
            return
        if len(devices) == 1:
            d = devices[0]
            self.relay_var.set(False)
            self._toggle_relay_fields()
            self.host_var.set(f"{d['host']}:{d['port']}")
            self.status_var.set(f"Found {d['name']} ({d['host']}:{d['port']}). Enter PIN and click Connect / Pair.")
            return

        win = tk.Toplevel(self.root)
        win.title("Select Device")
        win.configure(bg=ui.BG)
        ui.apply_window_icon(win)
        tk.Label(win, text="Discovered LAN Devices", bg=ui.BG, fg=ui.FG, font=("Segoe UI", 11, "bold")).pack(
            anchor="w", padx=14, pady=(12, 6)
        )
        lb = tk.Listbox(win, bg=ui.CARD, fg=ui.FG, selectbackground=ui.PRIMARY, highlightthickness=0,
                        borderwidth=0, font=("Segoe UI", 10), width=42, height=min(8, len(devices)))
        lb.pack(padx=14, pady=(0, 10), fill=tk.BOTH, expand=True)
        for d in devices:
            lb.insert(tk.END, f"{d['name']} — {d['host']}:{d['port']}")

        def choose(_evt=None):
            sel = lb.curselection()
            if not sel:
                return
            d = devices[sel[0]]
            self.relay_var.set(False)
            self._toggle_relay_fields()
            self.host_var.set(f"{d['host']}:{d['port']}")
            self.status_var.set(f"Selected {d['name']}. Enter PIN if pairing for the first time.")
            win.destroy()

        lb.bind("<Double-Button-1>", choose)
        ui.flat_btn(win, "Use Selected", choose, bg=ui.PRIMARY, padx=16, pady=7, bold=True).pack(pady=(0, 12))
        ui.center_window(win, 380, 240)

    def _connect_clicked(self):
        if self._adb is not None:
            self._stop_adb()
            return
        if self.connected:
            self.client.disconnect()
            self.connected = False
            self.connect_btn._base_bg = ui.PRIMARY
            self.connect_btn.configure(text="Connect / Pair", bg=ui.PRIMARY)
            self.status_var.set("Disconnected.")
            return

        raw_host = self.host_var.get().strip()
        pin = self.pin_var.get().strip() or None
        pc_id = self.pc_id_var.get().strip()
        is_relay = self.relay_var.get()

        def _find_saved_match():
            if pc_id:
                for d in self.config.devices:
                    if d.get("pc_id") == pc_id:
                        return d
            host_only = raw_host.split("://")[-1].split(":")[0]
            if not is_relay and host_only:
                for d in self.config.devices:
                    if d.get("host") == host_only:
                        return d
            idx = self.saved_combo.current()
            if 0 <= idx < len(self.config.devices):
                return self.config.devices[idx]
            return None

        saved = _find_saved_match()
        token = None if pin else (saved.get("token") if saved else None)

        endpoints = []
        if is_relay:
            if not raw_host or not pc_id:
                messagebox.showinfo("Missing Info", "Enter Relay URL (wss://...) and Device ID.")
                return
            url = raw_host if raw_host.startswith(("ws://", "wss://")) else f"wss://{raw_host}"
            endpoints.append({
                "url": url,
                "is_relay": True,
                "pc_id": pc_id,
                "relay_client_key": saved.get("relay_client_key") if saved else None,
                "label": "Relay",
            })
        else:
            if not raw_host:
                messagebox.showinfo("Missing Info", "Scan LAN or enter device IP (e.g. 192.168.1.42).")
                return
            if raw_host.startswith(("ws://", "wss://")):
                endpoints.append({"url": raw_host, "is_relay": False, "label": "Direct"})
            else:
                host, _, port_str = raw_host.rpartition(":")
                if not host:
                    host, port = raw_host, 8765
                else:
                    port = int(port_str) if port_str.isdigit() else 8765
                endpoints.append({"url": f"ws://{host}:{port}", "is_relay": False, "label": "LAN",
                                  "host": host, "port": port})
                if saved and saved.get("relay_url") and saved.get("pc_id"):
                    endpoints.append({"url": saved["relay_url"], "is_relay": True,
                                      "pc_id": saved["pc_id"],
                                      "relay_client_key": saved.get("relay_client_key"),
                                      "label": "Relay"})

        if pin is None and not token:
            messagebox.showinfo("PIN Required", "Enter the 6-digit pairing PIN shown on the mobile device.")
            return

        self.connect_btn._base_bg = ui.BAD_HOVER
        self.connect_btn.configure(text="Disconnect", bg=ui.BAD_HOVER)
        self.client.start_connect(endpoints, token=token, pin=pin, no_screen=self.no_screen_var.get())

    def _forget_selected(self):
        idx = self.saved_combo.current()
        if idx < 0 or idx >= len(self.config.devices):
            return
        d = self.config.devices[idx]
        self.config.remove(d.get("key", ""))
        self.saved_var.set("")
        self._refresh_saved_dropdown()
        self.status_var.set("Removed saved device.")

    def _apply_quality(self):
        preset = self.quality_var.get()
        fps, quality, scale = {
            "fast": (40, 48, 0.60),
            "sharp": (20, 82, 0.95),
        }.get(preset, (25, 62, 0.78))
        self.client.send_cmd({"type": "set_quality", "fps": fps, "jpeg_quality": quality, "scale": scale})

    def _toggle_stream(self):
        if self.connected:
            self.client.send_cmd({"type": "set_stream", "enabled": not self.no_screen_var.get()})

    def _send_file(self):
        if not self.connected:
            messagebox.showinfo("Not Connected", "Connect to a device first.")
            return
        chosen = filedialog.askopenfilename(title="Select file to send")
        if chosen:
            self.client.send_file_path(Path(chosen))

    def _browse_files(self):
        if not self.connected:
            messagebox.showinfo("Not Connected", "Connect to a device first.")
            return
        self.status_var.set("Loading remote files...")
        self.client.send_cmd({"type": "ls", "path": ""})

    def _show_file_browser(self, msg: dict):
        cur_path = msg.get("path", "")
        self._current_dir = cur_path
        parent = msg.get("parent")
        entries = msg.get("entries", [])
        win = getattr(self, "_file_browser_win", None)
        if win and win.winfo_exists():
            for child in win.winfo_children():
                child.destroy()
        else:
            win = tk.Toplevel(self.root)
            self._file_browser_win = win
            win.configure(bg=ui.BG)
            ui.apply_window_icon(win)
        win.title(cur_path or "Remote Files")

        tk.Label(win, text=cur_path or "Remote Files", bg=ui.BG, fg=ui.FG, font=("Segoe UI", 11, "bold")).pack(
            anchor="w", padx=14, pady=(12, 6)
        )
        lb = tk.Listbox(win, bg=ui.CARD, fg=ui.FG, selectbackground=ui.PRIMARY, highlightthickness=0,
                        borderwidth=0, font=("Segoe UI", 10), width=62, height=16)
        lb.pack(padx=14, pady=(0, 10), fill=tk.BOTH, expand=True)
        items = []
        if parent:
            lb.insert(tk.END, ".. (Up)")
            items.append(("dir", parent, ".."))
        for e in entries:
            if e.get("is_dir"):
                lb.insert(tk.END, f"[DIR] {e.get('name')}")
                items.append(("dir", e.get("path"), e.get("name", "")))
            else:
                sz = int(e.get("size", 0))
                lb.insert(tk.END, f"{e.get('name')} ({sz} B)")
                items.append(("file", e.get("path"), e.get("name", "")))

        def activate(_evt=None):
            sel = lb.curselection()
            if not sel:
                return
            kind, target, _ = items[sel[0]]
            if kind == "dir":
                self.client.send_cmd({"type": "ls", "path": target})
            else:
                self.client.send_cmd({"type": "get_file", "path": target})

        def new_folder():
            name = simpledialog.askstring("New Folder", "Folder name:", parent=win)
            if name and name.strip():
                self.client.send_cmd({"type": "file_mkdir", "path": cur_path, "name": name.strip()})

        def rename_sel():
            sel = lb.curselection()
            if not sel:
                return
            kind, target, old_name = items[sel[0]]
            if old_name == "..":
                return
            new_name = simpledialog.askstring("Rename", "New name:", initialvalue=old_name, parent=win)
            if new_name and new_name.strip():
                self.client.send_cmd({"type": "file_rename", "path": target, "new_name": new_name.strip()})

        def delete_sel():
            sel = lb.curselection()
            if not sel:
                return
            kind, target, name = items[sel[0]]
            if name == "..":
                return
            if messagebox.askyesno("Confirm Delete", f"Delete '{name}'?", parent=win):
                self.client.send_cmd({"type": "file_delete", "path": target})

        lb.bind("<Double-Button-1>", activate)
        btn_row = tk.Frame(win, bg=ui.BG)
        btn_row.pack(pady=(0, 12), padx=14, fill=tk.X)
        ui.flat_btn(btn_row, "Open / Download", activate, bg=ui.PRIMARY, padx=10, pady=6, bold=True).pack(side=tk.LEFT, padx=(0, 6))
        ui.flat_btn(btn_row, "New Folder", new_folder, bg=ui.CARD, padx=10, pady=6).pack(side=tk.LEFT, padx=(0, 6))
        ui.flat_btn(btn_row, "Rename", rename_sel, bg=ui.CARD, padx=10, pady=6).pack(side=tk.LEFT, padx=(0, 6))
        ui.flat_btn(btn_row, "Delete", delete_sel, bg=ui.BAD_BG, fg="#FCA5A5", hover_bg="#7F1D1D", padx=10, pady=6).pack(side=tk.RIGHT)

    def _send_nav(self, cmd: dict):
        if self._adb is not None:
            key = cmd.get("key") or cmd.get("action")
            code = {
                "back": 4,
                "home": 3,
                "recents": 187,
                "notifications": 83,
                "volume_up": 24,
                "volume_down": 25,
                "lock": 26,
            }.get(key)
            if code is not None:
                self._adb.keyevent(code)
            return
        self.client.send_cmd(cmd)

    def _send_text_prompt(self):
        txt = simpledialog.askstring("Send Text to Mobile", "Text to type on device:", parent=self.root)
        if not txt:
            return
        if self._adb is not None:
            self._adb.input_text(txt)
        else:
            self.client.send_cmd({"type": "key_text", "text": txt})

    def _connect_adb_dialog(self):
        probe = AdbMobileBridge()
        if not probe.available():
            messagebox.showinfo("ADB Not Found", "adb.exe was not found in PATH or Android SDK platform-tools.")
            return
        win = tk.Toplevel(self.root)
        win.title("Continuous Wireless / USB ADB Mode")
        win.configure(bg=ui.BG)
        ui.apply_window_icon(win)

        tk.Label(win, text="Available ADB Devices & mDNS Targets:", bg=ui.BG, fg=ui.FG, font=("Segoe UI", 10, "bold")).pack(
            anchor=tk.W, padx=14, pady=(12, 6)
        )
        lb = tk.Listbox(win, bg=ui.CARD, fg=ui.FG, selectbackground=ui.PRIMARY, highlightthickness=0,
                        borderwidth=0, font=("Segoe UI", 9), width=56, height=6)
        lb.pack(padx=14, pady=(0, 8), fill=tk.BOTH, expand=True)
        targets: list[tuple[str, str]] = []  # ("serial" | "mdns" | "saved", value)

        def reload_list():
            lb.delete(0, tk.END)
            targets.clear()
            live = probe.list_devices()
            live_serials = set()
            for d in live:
                live_serials.add(d["serial"])
                lb.insert(tk.END, f"[{d['transport'].upper()}] {d['name']} ({d['serial']})")
                targets.append(("serial", d["serial"]))
            for m in probe.discover_mdns():
                if m["target"] not in live_serials:
                    lb.insert(tk.END, f"[mDNS] {m['name']} ({m['target']})")
                    targets.append(("mdns", m["target"]))
            saved_hp = str(probe.config.data.get("last_serial") or "").strip()
            if saved_hp and saved_hp not in live_serials and all(v != saved_hp for _, v in targets):
                lb.insert(tk.END, f"[Saved] {saved_hp}")
                targets.append(("saved", saved_hp))

        reload_list()

        # Connect IP:Port row
        wf = tk.Frame(win, bg=ui.BG)
        wf.pack(fill=tk.X, padx=14, pady=4)
        tk.Label(wf, text="IP:Port:", bg=ui.BG, fg=ui.MUTED, width=9, anchor=tk.W, font=("Segoe UI", 9)).pack(side=tk.LEFT)
        w_entry = tk.Entry(wf, bg=ui.CARD, fg=ui.FG, insertbackground=ui.FG, width=24, relief=tk.FLAT)
        w_entry.pack(side=tk.LEFT, padx=4, ipady=3)
        saved_hint = str(probe.config.data.get("last_serial") or "")
        if saved_hint:
            w_entry.insert(0, saved_hint)

        def connect_wireless():
            hp = w_entry.get().strip()
            if not hp:
                return
            ok, msg = probe.connect_wireless(hp)
            self.status_var.set(msg)
            reload_list()
            if not ok:
                messagebox.showinfo("ADB Connect", msg, parent=win)

        ui.flat_btn(wf, "Connect", connect_wireless, bg=ui.CARD, padx=10, pady=4).pack(side=tk.LEFT, padx=4)
        ui.flat_btn(wf, "Scan mDNS", reload_list, bg=ui.CARD, fg="#60A5FA", padx=10, pady=4).pack(side=tk.LEFT)

        # Pair Wireless Debugging (Android 11+) row
        pf = tk.Frame(win, bg=ui.BG)
        pf.pack(fill=tk.X, padx=14, pady=4)
        tk.Label(pf, text="Pair IP:Port:", bg=ui.BG, fg=ui.MUTED, width=9, anchor=tk.W, font=("Segoe UI", 9)).pack(side=tk.LEFT)
        pair_hp = tk.Entry(pf, bg=ui.CARD, fg=ui.FG, insertbackground=ui.FG, width=18, relief=tk.FLAT)
        pair_hp.pack(side=tk.LEFT, padx=4, ipady=3)
        tk.Label(pf, text="Code:", bg=ui.BG, fg=ui.MUTED, font=("Segoe UI", 9)).pack(side=tk.LEFT)
        pair_code = tk.Entry(pf, bg=ui.CARD, fg=ui.FG, insertbackground=ui.FG, width=8, relief=tk.FLAT)
        pair_code.pack(side=tk.LEFT, padx=4, ipady=3)

        def pair_wireless():
            hp = pair_hp.get().strip()
            code = pair_code.get().strip()
            if not hp or not code:
                messagebox.showinfo("Missing Info", "Enter Pair IP:Port and 6-digit code.", parent=win)
                return
            ok, msg = probe.pair_wireless(hp, code)
            messagebox.showinfo("ADB Pair", msg, parent=win)
            if ok:
                reload_list()

        ui.flat_btn(pf, "Pair", pair_wireless, bg=ui.CARD, fg="#34D399", padx=10, pady=4).pack(side=tk.LEFT, padx=4)

        cont_var = tk.BooleanVar(value=bool(probe.config.data.get("continuous_tcpip", True)))
        tk.Checkbutton(
            win,
            text="Continuous Wireless (lock static port 5555 + auto-enable grant + watchdog)",
            variable=cont_var,
            bg=ui.BG,
            fg=ui.FG,
            selectcolor=ui.CARD,
            activebackground=ui.BG,
            activeforeground=ui.FG,
        ).pack(anchor=tk.W, padx=14, pady=(8, 2))

        hybrid_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            win,
            text="Hybrid Tunnel Video (stream fast via adb forward + Phone Host if paired)",
            variable=hybrid_var,
            bg=ui.BG,
            fg=ui.MUTED,
            selectcolor=ui.CARD,
            activebackground=ui.BG,
            activeforeground=ui.FG,
        ).pack(anchor=tk.W, padx=14, pady=(0, 8))

        def start_sel():
            sel = lb.curselection()
            if sel:
                kind, target = targets[sel[0]]
            elif targets:
                kind, target = targets[0]
            else:
                messagebox.showinfo("No Device", "Connect USB, scan mDNS, or pair Wireless ADB first.", parent=win)
                return
            probe.config.data["continuous_tcpip"] = cont_var.get()
            probe.config.save()
            if kind in ("mdns", "saved"):
                ok, msg = probe.connect_wireless(target)
                if not ok:
                    messagebox.showinfo("ADB Connect Failed", msg, parent=win)
                    return
                serial = probe.config.data.get("last_serial") or target
            else:
                serial = target
            win.destroy()
            self._start_adb(serial, continuous=cont_var.get(), hybrid_tunnel=hybrid_var.get())

        lb.bind("<Double-Button-1>", lambda _e: start_sel())
        ui.flat_btn(win, "Start Continuous ADB Control", start_sel, bg="#0F766E", hover_bg="#115E59", padx=16, pady=8, bold=True).pack(pady=12)

    def _start_adb(self, serial: str, continuous: bool = True, hybrid_tunnel: bool = True):
        self.client.disconnect()
        self._stop_adb()
        adb = AdbMobileBridge(serial=serial)
        self._adb = adb
        self._adb_stop.clear()
        self.connect_btn._base_bg = ui.BAD_HOVER
        self.connect_btn.configure(text="Disconnect", bg=ui.BAD_HOVER)
        self.status_var.set(f"ADB Initializing • {serial}...")

        def _loop():
            active_serial = serial
            if continuous:
                try:
                    info = adb.setup_continuous_session(enable_tcpip=True, serial=serial)
                    if info.get("serial"):
                        active_serial = info["serial"]
                    note = info.get("tcpip_msg") or active_serial
                    self.ui_queue.put({"kind": "status", "text": f"ADB Continuous • {note}"})
                except Exception:
                    pass

            # Optional Hybrid Tunnel: if device is already paired in MobileViewerApp, stream frames over `adb forward`
            # while continuing to inject low-latency clicks/swipes/keys via ADB!
            hybrid_started = False
            if hybrid_tunnel and adb.setup_forward(18765, 8765):
                last_ip = str(adb.config.data.get("last_ip") or "")
                saved_dev = next((d for d in self.config.devices if d.get("host") == last_ip and d.get("token")), None)
                if saved_dev is None and self.config.devices:
                    saved_dev = next((d for d in self.config.devices if d.get("token")), None)
                if saved_dev and saved_dev.get("token"):
                    self.client.start_connect(
                        [{"url": "ws://127.0.0.1:18765", "is_relay": False, "label": "ADB-Tunnel"}],
                        token=saved_dev["token"],
                        no_screen=False,
                    )
                    hybrid_started = True

            fail_streak = 0
            while not self._adb_stop.is_set():
                if not hybrid_started or not self.connected:
                    try:
                        res = adb.capture_jpeg(scale=0.55, quality=60)
                        if res is not None:
                            jpg, ow, oh = res
                            self.frame_size = (ow, oh)
                            self.ui_queue.put({"kind": "frame", "data": jpg})
                            fail_streak = 0
                        else:
                            fail_streak += 1
                    except Exception:
                        fail_streak += 1
                else:
                    # Watchdog check even while hybrid WS streams
                    if active_serial not in {d["serial"] for d in adb.list_devices()}:
                        fail_streak += 1
                    else:
                        fail_streak = 0

                if continuous and fail_streak >= 3:
                    self.ui_queue.put({"kind": "status", "text": "ADB dropped — auto-reconnecting..."})
                    ok, re_serial = adb.ensure_connected()
                    if ok and re_serial:
                        active_serial = re_serial
                        fail_streak = 0
                        if hybrid_tunnel:
                            adb.setup_forward(18765, 8765)
                        self.ui_queue.put({"kind": "status", "text": f"ADB Reconnected • {re_serial}"})
                    else:
                        self._adb_stop.wait(2.0)
                        continue
                self._adb_stop.wait(0.8 if hybrid_started else 0.16)

        self._adb_thread = threading.Thread(target=_loop, daemon=True)
        self._adb_thread.start()

    def _stop_adb(self):
        self._adb_stop.set()
        adb = self._adb
        self._adb = None
        if self._adb_thread is not None:
            self._adb_thread.join(timeout=1.5)
            self._adb_thread = None
        if adb is not None:
            adb.close()
        self.client.disconnect()
        self.connect_btn._base_bg = ui.PRIMARY
        self.connect_btn.configure(text="Connect / Pair", bg=ui.PRIMARY)
        self.status_var.set("Disconnected.")

    def _show_stats_popup(self, stats: dict):
        bat = stats.get("battery", {}) or {}
        ram = stats.get("ram", {}) or {}
        wifi = stats.get("wifi", {}) or {}
        win = tk.Toplevel(self.root)
        win.title("Remote Device Stats")
        win.configure(bg=ui.BG)
        ui.apply_window_icon(win)

        tk.Label(win, text="Device Telemetry", bg=ui.BG, fg=ui.FG, font=("Segoe UI", 13, "bold")).pack(
            anchor="w", padx=18, pady=(14, 10)
        )
        card = tk.Frame(win, bg=ui.CARD, padx=16, pady=12, highlightbackground=ui.BORDER, highlightthickness=1)
        card.pack(fill=tk.X, padx=18)
        rows = [
            ("CPU Usage", f"{stats.get('cpu_percent', '-')}%"),
            ("Memory (RAM)", f"{ram.get('used_gb', '-')}/{ram.get('total_gb', '-')} GB ({ram.get('percent', '-')}%)"),
            ("Battery", f"{bat.get('percent', '-')}%  •  {'Charging' if bat.get('charging') else 'On battery'} (Health: {bat.get('health_percent', '-')}%)"),
            ("Temp / GPU", f"{stats.get('temp_c', '-')} °C  •  GPU {stats.get('gpu_percent', '-')}%"),
            ("Wi-Fi", f"{wifi.get('ssid') or wifi.get('ip') or '-'} ({wifi.get('signal_percent', '-')}%)"),
        ]
        for label, val in rows:
            r = tk.Frame(card, bg=ui.CARD)
            r.pack(fill=tk.X, pady=4)
            tk.Label(r, text=label, bg=ui.CARD, fg=ui.MUTED, font=("Segoe UI", 9, "bold"), width=14, anchor="w").pack(side=tk.LEFT)
            tk.Label(r, text=val, bg=ui.CARD, fg=ui.FG, font=("Segoe UI", 10), anchor="w").pack(side=tk.LEFT, fill=tk.X, expand=True)

        ui.flat_btn(win, "Close", win.destroy, bg=ui.PRIMARY, padx=18, pady=7, bold=True).pack(pady=14)
        ui.center_window(win, 400, 260)

    def _show_apps_popup(self, apps: list):
        win = tk.Toplevel(self.root)
        win.title("Launch Remote App")
        win.configure(bg=ui.BG)
        ui.apply_window_icon(win)
        tk.Label(win, text="Installed / Launchable Apps", bg=ui.BG, fg=ui.FG, font=("Segoe UI", 11, "bold")).pack(
            anchor="w", padx=14, pady=(12, 6)
        )
        lb = tk.Listbox(win, bg=ui.CARD, fg=ui.FG, selectbackground=ui.PRIMARY, highlightthickness=0,
                        borderwidth=0, font=("Segoe UI", 10), width=48, height=16)
        lb.pack(padx=14, pady=(0, 10), fill=tk.BOTH, expand=True)
        for a in apps:
            lb.insert(tk.END, a.get("name", ""))

        def launch(_e=None):
            sel = lb.curselection()
            if not sel:
                return
            item = apps[sel[0]]
            self.client.send_cmd({"type": "launch_app", "target": item.get("target", item.get("name", ""))})
            win.destroy()

        lb.bind("<Double-Button-1>", launch)
        ui.flat_btn(win, "Launch", launch, bg=ui.PRIMARY, padx=18, pady=7, bold=True).pack(pady=(0, 12))

    def _send_clipboard(self):
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = ""
        if text:
            self.client.send_cmd({"type": "set_clipboard", "text": text[:32768]})
            self.status_var.set("Sent clipboard text to device.")

    # --- Coordinate mapping & canvas input ---
    def _canvas_to_norm(self, x: int, y: int) -> tuple[float, float] | None:
        if not self.disp_rect:
            return None
        left, top, dw, dh = self.disp_rect
        if dw <= 1 or dh <= 1:
            return None
        nx = min(1.0, max(0.0, (x - left) / dw))
        ny = min(1.0, max(0.0, (y - top) / dh))
        return nx, ny

    def _on_left_down(self, event):
        self.canvas.focus_set()
        self._pressed = True
        self._dragging = False
        self._down_xy = (event.x, event.y)
        norm = self._canvas_to_norm(event.x, event.y)
        if self._adb is not None:
            self._adb_down_norm = norm
            return
        if norm:
            self.client.send_cmd({"type": "mouse_move", "x": norm[0], "y": norm[1]})

    def _on_left_drag(self, event):
        if not self._pressed:
            return
        dx = event.x - self._down_xy[0]
        dy = event.y - self._down_xy[1]
        norm = self._canvas_to_norm(event.x, event.y)
        if not norm:
            return
        if self._adb is not None:
            if (dx * dx + dy * dy) >= 36:
                self._dragging = True
            return
        if not self._dragging and (dx * dx + dy * dy) >= 36:
            self._dragging = True
            self.client.send_cmd({"type": "drag_start", "button": "left"})
        if self._dragging:
            now = time.monotonic()
            if now - self._last_move_sent >= 0.025:
                self._last_move_sent = now
                self.client.send_cmd({"type": "mouse_move", "x": norm[0], "y": norm[1]})

    def _on_left_up(self, event):
        if not self._pressed:
            return
        self._pressed = False
        norm = self._canvas_to_norm(event.x, event.y)
        if self._adb is not None:
            if norm and self._adb_down_norm:
                w, h = max(1, self.frame_size[0]), max(1, self.frame_size[1])
                x1, y1 = int(self._adb_down_norm[0] * w), int(self._adb_down_norm[1] * h)
                x2, y2 = int(norm[0] * w), int(norm[1] * h)
                if self._dragging:
                    self._adb.swipe(x1, y1, x2, y2)
                else:
                    self._adb.tap(x2, y2)
            self._dragging = False
            self._adb_down_norm = None
            return
        if self._dragging:
            if norm:
                self.client.send_cmd({"type": "mouse_move", "x": norm[0], "y": norm[1]})
            self.client.send_cmd({"type": "drag_end", "button": "left"})
        else:
            if norm:
                self.client.send_cmd({"type": "mouse_move", "x": norm[0], "y": norm[1]})
            self.client.send_cmd({"type": "click", "button": "left"})
        self._dragging = False

    def _on_double_click(self, event):
        if self._adb is not None:
            return
        norm = self._canvas_to_norm(event.x, event.y)
        if norm:
            self.client.send_cmd({"type": "mouse_move", "x": norm[0], "y": norm[1]})
        self.client.send_cmd({"type": "double_click"})

    def _on_right_click(self, event):
        if self._adb is not None:
            self._adb.keyevent(4)
            return
        norm = self._canvas_to_norm(event.x, event.y)
        if norm:
            self.client.send_cmd({"type": "mouse_move", "x": norm[0], "y": norm[1]})
        self.client.send_cmd({"type": "click", "button": "right"})

    def _on_wheel(self, event):
        if self._adb is not None:
            w, h = max(1, self.frame_size[0]), max(1, self.frame_size[1])
            dy = int(h * (0.22 if event.delta > 0 else -0.22))
            self._adb.swipe(w // 2, h // 2, w // 2, max(10, min(h - 10, h // 2 + dy)), 180)
            return
        step = 3 if event.delta > 0 else -3
        if event.state & 0x1:  # Shift -> horizontal scroll
            self.client.send_cmd({"type": "scroll", "h_amount": step})
        else:
            self.client.send_cmd({"type": "scroll", "amount": step})

    def _on_key(self, event):
        if self._adb is not None:
            kcode = {"BackSpace": 67, "Return": 66, "Escape": 4, "Tab": 61, "Delete": 112}.get(event.keysym)
            if kcode is not None:
                self._adb.keyevent(kcode)
            elif event.char and ord(event.char) >= 32:
                self._adb.input_text(event.char)
            return
        special = {
            "BackSpace": "backspace",
            "Return": "enter",
            "Escape": "esc",
            "Tab": "tab",
            "Delete": "delete",
            "Left": "left",
            "Right": "right",
            "Up": "up",
            "Down": "down",
        }.get(event.keysym)
        if special:
            self.client.send_cmd({"type": "key_special", "key": special})
        elif event.char and ord(event.char) >= 32:
            self.client.send_cmd({"type": "key_text", "text": event.char})

    def _render_current_frame(self):
        cw = max(1, self.canvas.winfo_width())
        ch = max(1, self.canvas.winfo_height())
        img = self._last_pil_image
        if img is None:
            self.canvas.delete("all")
            pw, ph = min(280, max(180, cw - 80)), min(440, max(240, ch - 80))
            x0, y0 = (cw - pw) // 2, (ch - ph) // 2
            ui.draw_round_rect(self.canvas, x0, y0, x0 + pw, y0 + ph, 26, fill=ui.SURFACE, outline=ui.BORDER, width=2)
            ui.draw_round_rect(self.canvas, x0 + pw // 2 - 28, y0 + 14, x0 + pw // 2 + 28, y0 + 20, 3, fill=ui.CARD)
            cy = y0 + ph // 2 - 20
            self.canvas.create_text(cw // 2, cy, text="📱", fill=ui.ACCENT, font=("Segoe UI", 28))
            self.canvas.create_text(cw // 2, cy + 44, text="Ready to Connect", fill=ui.FG, font=("Segoe UI", 12, "bold"))
            self.canvas.create_text(
                cw // 2,
                cy + 74,
                text="Scan LAN, pick a saved phone,\nor launch ADB Mode above",
                fill=ui.MUTED,
                font=("Segoe UI", 9),
                justify="center",
            )
            return
        scale = min((cw - 16) / img.width, (ch - 16) / img.height)
        dw = max(1, int(img.width * scale))
        dh = max(1, int(img.height * scale))
        left = (cw - dw) // 2
        top = (ch - dh) // 2
        self.disp_rect = (left, top, dw, dh)
        resized = img.resize((dw, dh), Image.Resampling.BILINEAR)
        self.latest_photo = ImageTk.PhotoImage(resized)
        self.canvas.delete("all")
        ui.draw_round_rect(self.canvas, left - 4, top - 4, left + dw + 4, top + dh + 4, 12, fill=ui.SURFACE, outline=ui.BORDER, width=1.5)
        self.canvas.create_image(left, top, anchor=tk.NW, image=self.latest_photo)

    def _poll_queue(self):
        latest_frame_bytes = None
        while True:
            try:
                ev = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            kind = ev["kind"]
            if kind == "frame":
                latest_frame_bytes = ev["data"]
            elif kind == "lan_scan":
                self._pick_scanned_device(ev["devices"])
            elif kind == "status":
                self.status_var.set(ev["text"])
            elif kind == "pair_ok":
                msg = ev["msg"]
                ep = ev["endpoint"]
                self.pin_var.set("")
                self.config.upsert({
                    "name": msg.get("pc_name") or "Device",
                    "host": ep.get("host"),
                    "port": ep.get("port", 8765),
                    "token": msg.get("token"),
                    "pc_id": msg.get("pc_id") or ep.get("pc_id"),
                    "relay_url": msg.get("relay_url") or (ep["url"] if ep.get("is_relay") else ""),
                    "relay_client_key": msg.get("relay_client_key") or ep.get("relay_client_key") or "",
                })
                self._refresh_saved_dropdown(select_first=True)
            elif kind == "auth_ok":
                self.connected = True
                self.connect_btn._base_bg = ui.BAD_HOVER
                self.connect_btn.configure(text="Disconnect", bg=ui.BAD_HOVER)
                msg = ev["msg"]
                if msg.get("relay_client_key"):
                    cur_key = msg.get("pc_id")
                    for d in self.config.devices:
                        if d.get("pc_id") == cur_key or d.get("name") == msg.get("pc_name"):
                            if d.get("relay_client_key") != msg.get("relay_client_key"):
                                d["relay_client_key"] = msg["relay_client_key"]
                                self.config.save()
                            break
                self.frame_size = (msg.get("screen_w", 1), msg.get("screen_h", 1))
                self._apply_quality()
                self.status_var.set(
                    f"Connected ({ev['label']}) • {msg.get('pc_name', 'Device')} ({self.frame_size[0]}×{self.frame_size[1]})"
                )
            elif kind == "ping_sent":
                self.ping_times[ev["id"]] = ev["ts"]
            elif kind == "pong":
                ts = self.ping_times.pop(ev["sent_id"], None)
                if ts is not None:
                    rtt = int((time.monotonic() - ts) * 1000)
                    cur = self.status_var.get().split(" | ")[0]
                    self.status_var.set(f"{cur} | {rtt} ms")
            elif kind == "clipboard":
                text = ev.get("text", "")
                if text and text != self._remote_clipboard:
                    self._remote_clipboard = text
                    self.root.clipboard_clear()
                    self.root.clipboard_append(text)
            elif kind == "dir_list":
                self._show_file_browser(ev["msg"])
            elif kind == "refresh_dir":
                self.client.send_cmd({"type": "ls", "path": self._current_dir})
            elif kind == "stats_update":
                self._show_stats_popup(ev["stats"])
            elif kind == "app_list":
                self._show_apps_popup(ev["apps"])
            elif kind in ("error", "disconnected"):
                self.connected = False
                self.connect_btn._base_bg = ui.PRIMARY
                self.connect_btn.configure(text="Connect / Pair", bg=ui.PRIMARY)
                self.status_var.set(ev["text"])

        if latest_frame_bytes is not None:
            try:
                self._last_pil_image = Image.open(io.BytesIO(latest_frame_bytes))
                self._render_current_frame()
            except Exception:
                pass
        self.root.after(20, self._poll_queue)

    def _on_close(self):
        self._stop_adb()
        self.client.disconnect()
        self.root.destroy()


def main():
    root = tk.Tk()
    MobileViewerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
