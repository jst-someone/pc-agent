import asyncio
import csv
import ctypes
import io
import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import websockets
import main_app_ui
import phone_link_ui

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

from capture import ScreenCapture
from crypto_utils import E2E_MAGIC, RelayE2E, build_ssl_context, ensure_tls_cert, format_fingerprint
from discovery import DiscoveryResponder
from files import (
    DOWNLOAD_MAGIC,
    FileReceiver,
    is_path_allowed,
)
from assistant.config import DEFAULT_CONFIG_PATH, load_config as load_assistant_config, save_config as save_assistant_config
from assistant.doctor import run_doctor as run_assistant_doctor_async
from assistant.android_adb import AdbPhoneNode
from assistant.hub import AssistantHub, ClientSession
from assistant.nodes import ActionResult, BaseNode, NodeScreen, NodeState, ObserveResult
from assistant.pc import Win32KillSwitchMonitor, WindowsPCNode
from assistant.phone_node import RemotePhoneNode
from assistant.protocol import KIND_AUDIO_IN, KIND_SCREEN_FRAME, ProtocolError, is_assistant_message_type, make_envelope
from assistant.tools import (
    LegacyContext,
    build_default_tool_registry,
    build_legacy_command_registry,
)
from input_control import InputController
from pairing import PairingManager
from phone_link import hub as phone_link_hub, mask_otp_codes
from pc_audio import WasapiLoopbackStream
from pc_monitor import ActivityRecorder, PCMonitor
from tray import TrayIcon, _local_ips
from win_helpers import (
    LaserOverlay,
    ensure_shell_send_menu,
    get_clipboard_seq,
    get_clipboard_text,
    get_uac_or_elevated_status,
    get_volume_state,
    is_win11_classic_context_menu_enabled,
    lock_pc,
    set_clipboard_text,
    set_volume_mute,
    set_volume_percent,
    set_win11_classic_context_menu,
    sleep_pc,
)

HOST = "0.0.0.0"
PORT = 8765
BROKER_URL = "ws://127.0.0.1:8769"
BROKER_KEY_PATH = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "RemotePC" / "broker.key"
DOWNLOADS_DIR = Path.home() / "Documents" / "Remote PC"
LOG_PATH = Path.home() / ".remote_pc_agent.log"
IPC_INFO_PATH = Path.home() / ".remote_pc_ipc.json"
AUTH_TIMEOUT_SECONDS = 15
MAX_MESSAGE_BYTES = 4 * 1024 * 1024  # incoming; file chunks from the app are 64 KB
MAX_FILE_BYTES = 2 * 1024 ** 3
CURSOR_HZ = 60

log = logging.getLogger("agent")


def trigger_show_pin_from_tray(open_pairing_fn, notify_event_fn, open_app_fn) -> None:
    """Opens the 2-minute pairing reveal window in the local UI without desktop PIN notifications."""
    open_pairing_fn()
    notify_event_fn("reveal_pairing")
    open_app_fn("pairing")


def format_startup_pairing_notice(pairing_mgr) -> str:
    """Returns a PIN-free startup console notice describing the pairing window state."""
    if pairing_mgr.is_pairing_open():
        mins = max(1, (pairing_mgr.pairing_seconds_left() + 59) // 60)
        return f"Pairing window open for {mins} minute(s) — open PC Helper -> Pairing -> Reveal to view PIN/QR."
    return "Pairing window closed — open PC Helper -> Pairing -> Reveal (2 Min) to pair a device."


def format_post_pair_notice() -> str:
    """Returns a PIN-free console notice after a device pairs."""
    return "\nDevice paired. Open PC Helper -> Pairing -> Reveal to pair another device.\n"

pairing = PairingManager()
capture = ScreenCapture()
input_ctrl = InputController()
activity = ActivityRecorder()
pc_monitor = PCMonitor(activity=activity)
laser = LaserOverlay()
tray = None
connected_clients = {}  # ws -> device_id
_client_meta: dict[object, dict] = {}
_active_transfers = 0
_total_transfers = 0
_last_notify_at: dict[tuple[str, str], float] = {}
_main_loop: asyncio.AbstractEventLoop | None = None


def _get_downloads_dir() -> Path:
    try:
        custom = str((pairing.get_ui_prefs().get("downloads_dir") or "")).strip()
        if custom:
            return Path(custom).expanduser()
    except Exception:
        pass
    return DOWNLOADS_DIR


def _notify_category_enabled(category: str) -> bool:
    try:
        notif = pairing.get_ui_prefs().get("notifications", {})
        return bool(notif.get(category, True))
    except Exception:
        return True


def _phone_link_send(msg: dict) -> bool:
    """Thread-safe: sends one Phone Link request to the connected phone (called from the UI thread)."""
    loop = _main_loop
    if loop is None or not connected_clients:
        return False
    ws = next(iter(connected_clients))
    payload = json.dumps(msg)

    async def _go():
        try:
            await ws.send(payload)
        except Exception:
            pass

    asyncio.run_coroutine_threadsafe(_go(), loop)
    return True
_hosting_enabled = True
_mutex_handle = None
BOOT_SESSION_ID = uuid.uuid4().hex[:12]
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


def _release_single_instance():
    global _mutex_handle
    if sys.platform == "win32" and _mutex_handle:
        try:
            ctypes.windll.kernel32.CloseHandle(_mutex_handle)
        except Exception:
            pass
        _mutex_handle = None


def deduplicate_autostart_on_startup() -> list[str]:
    """On Windows upgrade, ensures only one autostart entry exists (removes/disables legacy tasks if HKCU Run\\PCHelper is present)."""
    if sys.platform != "win32":
        return []
    cleaned: list[str] = []
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ) as rk:
            val, _ = winreg.QueryValueEx(rk, "PCHelper")
        if not str(val or "").strip():
            return []
    except OSError:
        return []

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for task_name in ("RemotePCAgent", "PCHelperStartup"):
        try:
            q = subprocess.run(["schtasks", "/Query", "/TN", task_name], capture_output=True, timeout=4, creationflags=flags)
            if q.returncode != 0:
                continue
            d = subprocess.run(["schtasks", "/Delete", "/TN", task_name, "/F"], capture_output=True, timeout=4, creationflags=flags)
            if d.returncode == 0:
                cleaned.append(f"{task_name}:deleted")
                continue
            dis = subprocess.run(["schtasks", "/Change", "/TN", task_name, "/DISABLE"], capture_output=True, timeout=4, creationflags=flags)
            if dis.returncode == 0:
                cleaned.append(f"{task_name}:disabled")
        except Exception:
            pass
    return cleaned


def _stop_existing_agent_processes():
    """Stop any running RemotePCAgent / agent.py instances before taking over."""
    if sys.platform != "win32":
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(
            ["schtasks", "/End", "/TN", "RemotePCAgent"],
            capture_output=True,
            timeout=5,
            creationflags=flags,
        )
    except Exception:
        pass

    my_pid = os.getpid()
    parent_pid = os.getppid()
    ps_script = (
        f"$skip = @({my_pid}, {parent_pid}); "
        "Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
        "$_.ProcessId -notin $skip -and ("
        "$_.Name -ieq 'RemotePCAgent.exe' -or "
        "(($_.Name -ieq 'python.exe' -or $_.Name -ieq 'pythonw.exe') -and $_.CommandLine -match 'agent\\.py')"
        ") } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            capture_output=True,
            timeout=8,
            creationflags=flags,
        )
    except Exception:
        pass
    time.sleep(0.4)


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
CERT_FINGERPRINT = ""
TLS_ENABLED = False


def _prompt_pairing_approval(
    device_name: str,
    remote_ip: str,
    default_preset: str = "standard",
    default_expiry_days: int = 0,
) -> tuple[bool, str, int]:
    """Prompts on the Windows desktop to approve/deny a pairing request and choose preset & expiry."""
    result = {"ok": False, "preset": default_preset, "days": default_expiry_days}
    try:
        import tkinter as tk
        from tkinter import ttk
        import win_ui as ui

        ui.enable_dpi_awareness()
        root = tk.Tk()
        root.title("Approve Device Pairing")
        root.configure(bg=ui.BG)
        ui.apply_window_icon(root)
        ui.style_ttk(root)
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass

        # Pack action buttons FIRST on the bottom edge so they can never be pushed off-screen
        btn_row = tk.Frame(root, bg=ui.BG)
        btn_row.pack(side="bottom", fill="x", padx=18, pady=(8, 16))

        tk.Label(
            root,
            text="Allow Pairing Request?",
            bg=ui.BG,
            fg=ui.FG,
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w", padx=18, pady=(16, 4))

        info = tk.Frame(root, bg=ui.CARD, padx=14, pady=10, highlightbackground=ui.BORDER, highlightthickness=1)
        info.pack(fill="x", padx=18, pady=(0, 12))
        tk.Label(
            info,
            text=f"Device: {device_name}\nAddress: {remote_ip}",
            bg=ui.CARD,
            fg=ui.FG,
            justify="left",
            font=("Segoe UI", 10),
        ).pack(anchor="w")

        preset_map = [
            ("standard", "Standard (Screen, Input, Files, Power — No Terminal)"),
            ("view_only", "View only (Screen + Stats only)"),
            ("full", "Full (All + Remote Terminal)"),
        ]
        preset_labels = [lbl for _, lbl in preset_map]
        idx_p = next((i for i, (k, _) in enumerate(preset_map) if k == default_preset), 0)
        preset_var = tk.StringVar(value=preset_labels[idx_p])

        tk.Label(root, text="Permission preset:", bg=ui.BG, fg=ui.MUTED, font=("Segoe UI", 9)).pack(anchor="w", padx=18)
        ttk.Combobox(root, textvariable=preset_var, values=preset_labels, state="readonly", width=48).pack(fill="x", padx=18, pady=(2, 10))

        exp_map = [(0, "Never"), (7, "7 days"), (30, "30 days"), (90, "90 days")]
        exp_labels = [lbl for _, lbl in exp_map]
        idx_e = next((i for i, (d, _) in enumerate(exp_map) if d == default_expiry_days), 0)
        exp_var = tk.StringVar(value=exp_labels[idx_e])

        tk.Label(root, text="Token expiry:", bg=ui.BG, fg=ui.MUTED, font=("Segoe UI", 9)).pack(anchor="w", padx=18)
        ttk.Combobox(root, textvariable=exp_var, values=exp_labels, state="readonly", width=24).pack(anchor="w", padx=18, pady=(2, 10))

        def _accept():
            p_lbl = preset_var.get()
            result["preset"] = next((k for k, l in preset_map if l == p_lbl), default_preset)
            e_lbl = exp_var.get()
            result["days"] = next((d for d, l in exp_map if l == e_lbl), default_expiry_days)
            result["ok"] = True
            root.destroy()

        def _deny():
            result["ok"] = False
            root.destroy()

        ui.flat_btn(btn_row, "Approve / Allow", _accept, bg=ui.GOOD, padx=18, pady=7, size=10, bold=True).pack(side="right", padx=(8, 0))
        ui.flat_btn(btn_row, "Deny", _deny, bg=ui.CARD, padx=16, pady=7, size=10).pack(side="right")

        root.update_idletasks()
        w = max(460, root.winfo_reqwidth() + 12)
        h = root.winfo_reqheight() + 8
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
        root.resizable(False, False)
        root.bind("<Return>", lambda _e: _accept())
        root.bind("<Escape>", lambda _e: _deny())

        root.protocol("WM_DELETE_WINDOW", _deny)
        root.after(60000, _deny)
        root.mainloop()
        return result["ok"], result["preset"], result["days"]
    except Exception:
        if sys.platform == "win32":
            rc = ctypes.windll.user32.MessageBoxW(
                0,
                f"Allow '{device_name}' ({remote_ip}) to pair with this PC?",
                "Remote PC Agent",
                0x04 | 0x20 | 0x40000,  # MB_YESNO | MB_ICONQUESTION | MB_TOPMOST
            )
            return (rc == 6), default_preset, default_expiry_days
        return True, default_preset, default_expiry_days


class _E2EWebSocket:
    """Transparent AES-256-GCM proxy over a Relay WebSocket."""

    def __init__(self, inner_ws, e2e: RelayE2E | None = None):
        self._inner = inner_ws
        self.e2e = e2e
        self.e2e_active = False

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def send(self, data):
        if self.e2e_active and self.e2e is not None:
            if isinstance(data, str):
                data = self.e2e.encrypt_text(data)
            elif isinstance(data, (bytes, bytearray)):
                data = self.e2e.encrypt_binary(bytes(data))
        return await self._inner.send(data)

    async def recv(self):
        raw = await self._inner.recv()
        if isinstance(raw, (bytes, bytearray)):
            b = bytes(raw)
            if self.e2e is not None and b.startswith(E2E_MAGIC):
                self.e2e_active = True
                return self.e2e.decrypt_binary(b)
            return raw
        if isinstance(raw, str) and self.e2e is not None and '"e2e"' in raw:
            obj = json.loads(raw)
            if isinstance(obj, dict) and obj.get("type") == "e2e":
                self.e2e_active = True
                return self.e2e.decrypt_text(obj)
        return raw

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self.recv()
        except websockets.ConnectionClosed:
            raise StopAsyncIteration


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
    "restart": ["shutdown", "/r", "/t", "10", "/c", "Remote PC Agent: restart requested"],
    "shutdown": ["shutdown", "/s", "/t", "10", "/c", "Remote PC Agent: shutdown requested"],
}


def _run_power_cmd(action: str):
    """Execute a Windows power management command (lock, sleep, restart, shutdown)."""
    if sys.platform != "win32":
        return
    if action == "lock":
        lock_pc()
        return
    if action == "sleep":
        sleep_pc()
        return
    cmd = _POWER_COMMANDS.get(action)
    if cmd:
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


class _WinlogonBridge:
    """Bridges frames and input via the LocalSystem broker while Windows is on Winlogon."""

    def __init__(self):
        self.ws = None
        self.task = None
        self.is_active = False

    @staticmethod
    def _read_key() -> str:
        try:
            if BROKER_KEY_PATH.exists():
                return BROKER_KEY_PATH.read_text(encoding="utf-8").strip()
        except OSError:
            pass
        return ""

    async def start(self, client_ws, stream_gate: asyncio.Event) -> bool:
        if self.is_active:
            return True
        secret = self._read_key()
        if not secret:
            return False
        try:
            bws = await websockets.connect(BROKER_URL, max_size=MAX_MESSAGE_BYTES, open_timeout=2)
            await bws.send(json.dumps({"type": "broker_auth", "secret": secret}))
            ack = json.loads(await asyncio.wait_for(bws.recv(), timeout=2))
            if ack.get("type") != "broker_ok":
                await bws.close()
                return False
            await bws.send(json.dumps({"type": "start_winlogon"}))
            self.ws = bws
            self.is_active = True

            async def _pump():
                try:
                    async for msg in bws:
                        if isinstance(msg, (bytes, bytearray)) and stream_gate.is_set():
                            await client_ws.send(bytes(msg))
                except (asyncio.CancelledError, websockets.ConnectionClosed):
                    pass
                finally:
                    self.is_active = False

            self.task = asyncio.create_task(_pump())
            log.info("Winlogon SYSTEM bridge activated")
            return True
        except Exception as e:
            log.debug("Winlogon SYSTEM bridge unavailable: %s", e)
            await self.stop()
            return False

    async def forward(self, data: dict):
        if self.ws is not None and self.is_active:
            try:
                await self.ws.send(json.dumps(data))
            except Exception:
                pass

    async def send_sas(self) -> bool:
        if self.ws is not None and self.is_active:
            try:
                await self.ws.send(json.dumps({"type": "send_sas"}))
                return True
            except Exception:
                pass
        secret = self._read_key()
        if not secret:
            return False
        try:
            async with websockets.connect(BROKER_URL, open_timeout=2) as bws:
                await bws.send(json.dumps({"type": "broker_auth", "secret": secret}))
                ack = json.loads(await asyncio.wait_for(bws.recv(), timeout=2))
                if ack.get("type") == "broker_ok":
                    await bws.send(json.dumps({"type": "send_sas"}))
                    return True
        except Exception:
            pass
        return False

    async def stop(self):
        self.is_active = False
        bws = self.ws
        self.ws = None
        if bws is not None:
            try:
                await bws.send(json.dumps({"type": "stop_winlogon"}))
            except Exception:
                pass
            try:
                await bws.close()
            except Exception:
                pass
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None


_WINLOGON_FORWARDED = {
    "mouse_move",
    "mouse_rel",
    "click",
    "double_click",
    "drag_start",
    "drag_end",
    "scroll",
    "key_text",
    "key_special",
    "hotkey",
}


def _show_desktop_notification(title: str, body: str, category: str | None = None):
    """Shows a non-blocking Windows notification respecting user notification prefs & cooldown."""
    if category and not _notify_category_enabled(category):
        return
    clean_title = mask_otp_codes(title or "PC Agent")[:80]
    clean_body = mask_otp_codes(body or "")[:200]
    key = (category or "general", f"{clean_title}|{clean_body}")
    now = time.monotonic()
    prev = _last_notify_at.get(key, 0.0)
    if now - prev < 2.5:
        return
    _last_notify_at[key] = now
    if len(_last_notify_at) > 64:
        _last_notify_at.clear()
    main_app_ui.notify_event(f"toast:{category or 'info'}:{clean_title}:{clean_body}")
    if sys.platform != "win32":
        return
    if tray is not None:
        try:
            view_map = {
                "sms": "messages",
                "calls": "calls",
                "errors": "activity",
                "file_received": "dashboard",
                "file_sent": "dashboard",
            }
            tray.notify(clean_title, clean_body, view=view_map.get(category or "", "dashboard"))
            return
        except Exception:
            pass
    try:
        env = dict(os.environ)
        env["RPC_TITLE"] = clean_title
        env["RPC_BODY"] = clean_body
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Information; "
            "$n.Visible = $true; "
            "$n.ShowBalloonTip(4000, $env:RPC_TITLE, $env:RPC_BODY, [System.Windows.Forms.ToolTipIcon]::Info); "
            "Start-Sleep -Milliseconds 4200; $n.Dispose()"
        )
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


_INPUT_CMDS = {
    "mouse_move", "mouse_rel", "click", "double_click", "drag_start", "drag_end",
    "scroll", "key_text", "key_special", "key_down", "key_up", "hotkey", "send_sas",
}


class _AgentCommandEnv:
    """Binds agent module globals dynamically so tests/patches stay transparent."""

    @property
    def pairing(self):
        return pairing

    @property
    def capture(self):
        return capture

    @property
    def input_ctrl(self):
        return input_ctrl

    @property
    def pc_monitor(self):
        return pc_monitor

    @property
    def activity(self):
        return activity

    @property
    def laser(self):
        return laser

    @property
    def phone_link_hub(self):
        return phone_link_hub

    @property
    def tray(self):
        return tray

    @property
    def input_cmds(self):
        return _INPUT_CMDS

    @property
    def winlogon_forwarded(self):
        return _WINLOGON_FORWARDED

    @property
    def power_commands(self):
        return _POWER_COMMANDS

    @property
    def saved_snippets(self):
        return pc_monitor.SAVED_SNIPPETS

    async def run_input(self, fn, *args):
        return await run_input(fn, *args)

    def run_power_cmd(self, action: str):
        _run_power_cmd(action)

    def read_tail_logs(self, max_lines: int = 100) -> str:
        return _read_tail_logs(max_lines)

    def get_downloads_dir(self):
        return _get_downloads_dir()

    def show_desktop_notification(self, title: str, body: str, category: str | None = None):
        _show_desktop_notification(title, body, category=category)

    def notify_ui_event(self, event: str):
        main_app_ui.notify_event(event)

    def on_transfer_event(self, kind: str):
        global _active_transfers, _total_transfers
        if kind == "ready":
            _active_transfers += 1
        elif kind == "done":
            _total_transfers += 1

    async def stream_shell_command(self, ws, command: str, shell: str = "powershell", device_id: str = ""):
        await _stream_shell_command(ws, command, shell, device_id)

    def get_volume_state(self):
        return get_volume_state()

    def set_volume_percent(self, percent: int):
        return set_volume_percent(percent)

    def set_volume_mute(self, muted: bool | None = None):
        return set_volume_mute(muted)

    def get_clipboard_text(self):
        return get_clipboard_text()

    def set_clipboard_text(self, text: str) -> bool:
        return set_clipboard_text(text)

    def get_clipboard_seq(self) -> int:
        return get_clipboard_seq()

    async def push_files_to_connected_device(self, paths: list[str]) -> dict:
        return await _push_files_to_connected_device(paths)


_agent_cmd_env = _AgentCommandEnv()
legacy_registry = build_legacy_command_registry()
tool_registry = build_default_tool_registry()


class _LocalPCNode(WindowsPCNode):
    """Local Windows PC node wired to agent's InputController, Overlay & UAC/lock-screen checker."""

    def __init__(self, device_id: str) -> None:
        from ui.assistant_overlay import WindowsClickThroughOverlay

        super().__init__(
            device_id=device_id,
            overlay=WindowsClickThroughOverlay(),
            input_ctrl=input_ctrl,
            uac_checker=get_uac_or_elevated_status,
        )
        self.screen = NodeScreen(width=max(1, capture.width), height=max(1, capture.height), scale=1.0)


class _RemotePhoneNode(RemotePhoneNode):
    """Connected Android phone proxy node with optional ADB pixel fallback."""

    def __init__(self, device_id: str, send_json_fn=None, adb_fallback_node=None) -> None:
        super().__init__(device_id, send_json_fn=send_json_fn, adb_fallback_node=adb_fallback_node)


async def _dispatch_android_tool(tool_name: str, args: dict) -> dict:
    hub = assistant_hub
    if hub is None:
        return {"ok": False, "error": "phone_disconnected", "message": "Assistant hub unavailable"}
    phone_node = None
    for n in hub.nodes.list_nodes():
        if n.platform == "android" and hasattr(n, "dispatch_tool"):
            phone_node = n
            break
    if phone_node is None:
        return {"ok": False, "error": "phone_disconnected", "message": "Phone is not connected."}
    return await phone_node.dispatch_tool(tool_name, args)


assistant_hub: AssistantHub | None = None
_pc_ai_session: ClientSession | None = None
_app_controller_ref = None
_voice_pipeline = None
_voice_hotkey = None
_kill_switch: Win32KillSwitchMonitor | None = None
_voice_ui_cache: dict = {
    "listening": False,
    "muted": False,
    "state": "idle",
    "detail": "",
}
_assistant_ui_cache: dict = {
    "latest_task": {},
    "latest_say": "",
    "pending_confirm": None,
}


def should_auto_start_wake(hub: AssistantHub | None) -> bool:
    """Wake listening may auto-start ONLY when both master switch and wake opt-in are enabled."""
    if hub is None:
        return False
    return bool(hub.is_master_enabled() and getattr(hub.config.assistant, "wake_enabled", False))


def maybe_stop_voice_on_master_off(voice_pipeline, loop=None) -> bool:
    """Stops active mic/wake capture immediately when master switch turns OFF."""
    if voice_pipeline is None:
        return False
    is_active = bool(getattr(voice_pipeline, "listening", False) or getattr(voice_pipeline, "state", "idle") == "capturing")
    if not is_active:
        return False
    try:
        running_loop = loop or asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None
    if running_loop is not None:
        running_loop.create_task(voice_pipeline.stop())
    else:
        voice_pipeline.cancel_capture()
        voice_pipeline.listening = False
        try:
            voice_pipeline.audio.stop()
        except Exception:
            pass
    return True


def compute_ai_control_mismatch(
    devices: list[dict],
    connected_ids: set[str] | list[str] | tuple[str, ...] | None = None,
    *,
    master_enabled: bool = False,
) -> dict:
    """Computes whether connected (or paired when switch ON) phone(s) lack ai_control permission."""
    conn_set = {str(x) for x in (connected_ids or ()) if x}
    mismatched: list[dict[str, str]] = []
    for dev in devices or []:
        did = str(dev.get("id") or "")
        if not did:
            continue
        is_conn = did in conn_set
        if not is_conn and not master_enabled:
            continue
        perms = dev.get("permissions") or {}
        if not perms.get("ai_control", False):
            mismatched.append({
                "id": did,
                "name": str(dev.get("name") or "Phone"),
                "connected": is_conn,
            })
    if not mismatched:
        return {"mismatch": False, "devices": [], "message": ""}
    who = ", ".join(d["name"] for d in mismatched[:2])
    return {
        "mismatch": True,
        "devices": mismatched,
        "message": f"⚠ AI Control is OFF for {who} — phone commands are blocked until allowed in Devices.",
    }


def _on_assistant_hub_event(kind: str, payload: dict) -> None:
    if kind == "task_updated":
        _assistant_ui_cache["latest_task"] = dict(payload)
        st = str(payload.get("state") or "")
        tid = str(payload.get("task_id") or "")
        rec = assistant_hub._tasks.get(tid) if assistant_hub is not None else None
        if _kill_switch is not None:
            active = st in ("planning", "running", "waiting_confirm")
            if active and rec is not None:
                active = rec.mode in ("drive", "dry-run")
            _kill_switch.set_task_active(active)
        if st in ("done", "stopped", "error") and assistant_hub is not None:
            try:
                pc_node = assistant_hub.nodes.get(pairing.pc_id or "pc-local")
                ov = getattr(pc_node, "overlay", None) if pc_node is not None else None
                if ov is not None:
                    if st in ("stopped", "error") or (rec is not None and rec.mode not in ("guide", "dry-run")):
                        ov.clear()
                    elif hasattr(ov, "clear_after"):
                        ov.clear_after(8.0)
                    else:
                        ov.clear()
            except Exception:
                pass
    elif kind == "say":
        _assistant_ui_cache["latest_say"] = str(payload.get("text") or "")
        want_speak = bool(payload.get("speak"))
        say_lang = str(payload.get("lang") or "auto")
        if _voice_pipeline is not None:
            try:
                _voice_pipeline.handle_say(
                    _assistant_ui_cache["latest_say"],
                    speak=want_speak,
                    lang=say_lang,
                )
            except Exception:
                pass
        elif want_speak and _assistant_ui_cache["latest_say"]:
            try:
                hub = get_or_create_assistant_hub()
                if str(hub.config.assistant.speak_replies or "voice_only").lower() != "off":
                    tts_obj = getattr(hub, "_shared_tts", None)
                    if tts_obj is None:
                        from assistant.voice import create_default_tts
                        tts_obj = create_default_tts(hub.config.assistant)
                        hub._shared_tts = tts_obj
                    from assistant.audit import redact_otp
                    tts_obj.speak(redact_otp(_assistant_ui_cache["latest_say"]), lang=say_lang)
            except Exception:
                pass
    elif kind == "confirm_request":
        _assistant_ui_cache["pending_confirm"] = dict(payload)
    elif kind == "confirm_closed":
        cur = _assistant_ui_cache.get("pending_confirm")
        if isinstance(cur, dict) and cur.get("confirm_id") == payload.get("confirm_id"):
            _assistant_ui_cache["pending_confirm"] = None
    elif kind == "master_switch":
        if not payload.get("enabled"):
            maybe_stop_voice_on_master_off(_voice_pipeline)
        if tray is not None:
            tray.update_menu()
    elif kind == "task_error":
        _assistant_ui_cache["latest_say"] = str(payload.get("message") or "")
        if tray is not None:
            tray.update_menu()
        main_app_ui.notify_event("ai:error")
    elif kind == "permissions_changed":
        if tray is not None:
            tray.update_menu()
        main_app_ui.notify_event("ai:permissions")
    elif kind == "error":
        _assistant_ui_cache["latest_say"] = str(payload.get("message") or "")
    main_app_ui.notify_event(f"ai:{kind}")


def get_or_create_assistant_hub(provider_override=None) -> AssistantHub:
    global assistant_hub
    if assistant_hub is not None:
        return assistant_hub
    cfg = load_assistant_config()
    def _synthesize_voice_out(text: str, lang: str = "auto") -> bytes | None:
        pipe = _voice_pipeline
        tts_obj = pipe.tts if pipe is not None else None
        if tts_obj is None:
            try:
                from assistant.voice import create_default_tts
                tts_obj = create_default_tts(cfg.assistant)
                # Cache onto hub so resident Kokoro worker stays warm across phone requests
                if not hasattr(hub, "_shared_tts"):
                    hub._shared_tts = tts_obj
                else:
                    tts_obj = hub._shared_tts
            except Exception:
                return None
        synth = getattr(tts_obj, "synthesize_pcm16", None)
        if synth is None:
            return None
        res = synth(text, lang=lang)
        return res[1] if res else None

    from assistant.pc.overlay import create_default_overlay

    hub = AssistantHub(
        config=cfg,
        provider=provider_override,
        tools=tool_registry,
        pairing=pairing,
        tool_env=_agent_cmd_env,
        phone_link=phone_link_hub,
        android_dispatcher=_dispatch_android_tool,
        voice_out_synthesizer=_synthesize_voice_out,
        config_path=DEFAULT_CONFIG_PATH,
        overlay=create_default_overlay(ttl_s=8.0),
    )
    pc_id = pairing.pc_id or "pc-local"
    hub.register_node(_LocalPCNode(pc_id), aliases=("pc", "laptop", pc_id))
    hub.add_state_listener(_on_assistant_hub_event)
    assistant_hub = hub
    return hub


async def _ensure_pc_ai_session(hub: AssistantHub, mode: str | None = None, scope: str | None = None) -> ClientSession:
    global _pc_ai_session
    if _pc_ai_session is not None and _pc_ai_session.session_id in hub._sessions:
        return _pc_ai_session

    async def _local_send(_env: dict) -> None:
        return None

    _pc_ai_session, _ = await hub.create_session(
        client="pc_ui",
        device_id="local_pc",
        platform="windows",
        capabilities=(),
        mode=mode or hub.config.assistant.default_mode,
        scope=scope or hub.config.privacy.scope,
        is_remote=False,
        send_fn=_local_send,
    )
    return _pc_ai_session


def _build_pc_voice_pipeline(require_wake_model: bool = True):
    global _voice_pipeline
    if _voice_pipeline is not None:
        if require_wake_model and getattr(_voice_pipeline, "wake_unavailable", False):
            _voice_pipeline = None
        else:
            return _voice_pipeline
    from assistant.voice import (
        OpenWakeWordEngine,
        SoundDeviceSource,
        VoicePipeline,
        WakeEngine,
        WindowsSpeechWakeEngine,
        create_default_tts,
    )

    hub = get_or_create_assistant_hub()
    cfg = hub.config.assistant

    class _PttOnlyWake(WakeEngine):
        def start(self, on_wake) -> None:
            return None

        def process_chunk(self, pcm16: bytes):
            return None

        def stop(self) -> None:
            return None

    def _has_openwakeword_model(phrase: str) -> bool:
        from pathlib import Path
        slug = phrase.strip().lower().replace(" ", "_")
        bases = [Path(__file__).resolve().parent / "assistant" / "voice"]
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            bases.append(Path(meipass) / "assistant" / "voice")
        if any((b / "models" / f"{slug}.onnx").exists() for b in bases):
            return True
        custom_dir = Path.home() / ".remote_pc_wake_models"
        if any((custom_dir / f"{n}.onnx").exists() for n in (slug, phrase.strip())):
            return True
        try:
            import openwakeword  # type: ignore

            return slug in (getattr(openwakeword, "MODELS", {}) or {})
        except Exception:
            return False

    wake_eng: WakeEngine
    wake_unavailable = False
    try:
        from assistant.voice.wake import WakeModelUnavailableError

        # Single wake engine: bundled openWakeWord ONNX model (hey_onyx v3).
        # No silent fallback to legacy SAPI or voiceprint engines.
        if not _has_openwakeword_model(cfg.wake_phrase):
            raise WakeModelUnavailableError(
                f"Wake word unavailable for {cfg.wake_phrase!r} — using push-to-talk"
            )
        wake_eng = OpenWakeWordEngine(
            wake_phrase=cfg.wake_phrase,
            sensitivity=float(getattr(cfg, "wake_threshold", 0.6)),
            consecutive_frames=int(getattr(cfg, "wake_consecutive_frames", 3)),
        )
    except Exception:
        if require_wake_model:
            raise
        wake_eng = _PttOnlyWake()
        wake_unavailable = True

    async def _on_arbitrate(score: float, ts: float, phrase: str) -> bool:
        sess = await _ensure_pc_ai_session(hub)
        res = await hub.arbitrate_wake(sess, score, ts, phrase)
        return bool(res.get("won"))

    async def _on_transcript(text: str, origin: str, lang: str) -> None:
        from assistant.instant import is_steering_phrase

        sess = await _ensure_pc_ai_session(hub)
        _assistant_ui_cache["latest_say"] = f'Heard: "{text}"'
        main_app_ui.notify_event("ai:say")
        # Voice commands execute live rather than silent "dry-run" no-ops.
        exec_mode = "drive" if (sess.mode == "dry-run" and origin in ("wake", "voice")) else sess.mode
        conv = sess.ensure_conversation(hub.config.assistant.follow_up_window_s)
        active_tid = conv.active_task_id or hub.brain.memory.active_task_id or ""
        active_rec = hub._tasks.get(active_tid) if active_tid else None
        is_active = active_rec is not None and active_rec.state in ("planning", "running", "waiting_confirm")
        if is_steering_phrase(text) and (is_active or conv.in_follow_up_window(time.time())):
            env_res = await hub._handle_task_steer(
                sess,
                {"task_id": active_tid, "text": text, "origin": origin, "lang": lang or "auto"},
            )
        else:
            env_res = await hub._handle_task_start(
                sess,
                {"text": text, "origin": origin, "target": "", "mode": exec_mode, "lang": lang or "auto"},
            )
        if isinstance(env_res, dict) and env_res.get("type") == "ai.error":
            err_data = env_res.get("data") or {}
            err_code = str(err_data.get("code") or "")
            err_msg = str(err_data.get("message") or "Could not run command.")
            _assistant_ui_cache["latest_say"] = err_msg
            main_app_ui.notify_event("ai:error")
            if _voice_pipeline is not None:
                try:
                    _voice_pipeline.tts.speak(err_msg, lang=lang or "en")
                except Exception:
                    pass
            if err_code == "assistant_disabled" and _app_controller_ref is not None:
                try:
                    main_app_ui.open_quick_command(_app_controller_ref)
                except Exception:
                    pass

    async def _on_local_stop() -> None:
        await hub.stop_all(reason="voice_stop_phrase")

    def _on_voice_state(state: str, detail: str) -> None:
        pipe = _voice_pipeline
        _voice_ui_cache.update({
            "listening": bool(pipe.listening) if pipe else False,
            "muted": bool(pipe.muted) if pipe else False,
            "state": state,
            "detail": detail,
            "wake_phrase": pipe.wake_phrase if pipe else cfg.wake_phrase,
            "wake_unavailable": bool(pipe.wake_unavailable) if pipe else False,
            "wake_to_capture_ms": pipe.last_wake_to_capture_ms if pipe else None,
        })
        if pipe is not None and pipe.last_wake_to_capture_ms is not None and _pc_ai_session is not None:
            hub.record_wake_capture_latency(_pc_ai_session.session_id, pipe.last_wake_to_capture_ms)
        if tray is not None:
            tray.update_menu()
        main_app_ui.notify_event("ai:voice")

    tts_eng = getattr(hub, "_shared_tts", None) or create_default_tts(cfg)
    hub._shared_tts = tts_eng
    if hasattr(tts_eng, "warmup"):
        tts_eng.warmup()

    _voice_pipeline = VoicePipeline(
        audio_source=SoundDeviceSource(input_device=getattr(cfg, "input_device", "") or None),
        wake_engine=wake_eng,
        provider=hub.provider,
        tts=tts_eng,
        wake_phrase=cfg.wake_phrase,
        language_hint=cfg.language,
        speak_replies=cfg.speak_replies,
        wake_unavailable=wake_unavailable,
        on_wake_arbitrate=_on_arbitrate,
        on_transcript=_on_transcript,
        on_local_stop=_on_local_stop,
        on_state_change=_on_voice_state,
    )
    if wake_unavailable:
        _on_voice_state("wake_unavailable", "Wake word unavailable — using push-to-talk")
    return _voice_pipeline


def _start_voice_hotkey(hotkey: str, callback) -> None:
    global _voice_hotkey
    if _voice_hotkey is not None:
        return
    try:
        from assistant.voice import GlobalHotkeyListener

        _hk = GlobalHotkeyListener(hotkey)
        if _hk.start(callback):
            _voice_hotkey = _hk
    except Exception:
        pass


def _start_kill_switch(loop, hub: AssistantHub) -> None:
    global _kill_switch
    if _kill_switch is not None:
        return
    try:
        _ks = Win32KillSwitchMonitor(window_s=1.0)
        _started = _ks.start(
            on_escape_twice=lambda: loop.call_soon_threadsafe(
                lambda: asyncio.create_task(hub.stop_all(reason="esc_twice", scope="escape"))
            ),
            on_user_takeover=lambda: loop.call_soon_threadsafe(
                lambda: asyncio.create_task(hub.pause_for_takeover(reason="user_takeover"))
            ),
        )
        if _started:
            _kill_switch = _ks
    except Exception:
        pass


async def _stop_voice_runtime() -> None:
    global _voice_pipeline, _voice_hotkey, _kill_switch
    if _kill_switch is not None:
        try:
            _kill_switch.stop()
        except Exception:
            pass
        _kill_switch = None
    if _voice_hotkey is not None:
        try:
            _voice_hotkey.stop()
        except Exception:
            pass
        _voice_hotkey = None
    if _voice_pipeline is not None:
        try:
            tts_obj = getattr(_voice_pipeline, "tts", None)
            if tts_obj is not None and hasattr(tts_obj, "close"):
                tts_obj.close()
        except Exception:
            pass
        try:
            await _voice_pipeline.stop()
        except Exception:
            pass
        _voice_pipeline = None
    _voice_ui_cache.update({"listening": False, "muted": False, "state": "idle", "detail": ""})


async def handle_command(
    ws,
    receiver,
    held_buttons,
    held_keys,
    data,
    clip_state=None,
    stream_gate=None,
    bridge=None,
    device_id=None,
    audio_ctrl=None,
):
    ctx = LegacyContext(
        ws=ws,
        receiver=receiver,
        held_buttons=held_buttons,
        held_keys=held_keys,
        clip_state=clip_state,
        stream_gate=stream_gate,
        bridge=bridge,
        device_id=device_id,
        audio_ctrl=audio_ctrl,
    )
    await legacy_registry.dispatch(_agent_cmd_env, ctx, data)


async def _stream_shell_command(ws, command: str, shell: str = "powershell", device_id: str = ""):
    """Runs cmd/powershell cleanly and streams output lines up to 60 seconds."""
    if sys.platform != "win32":
        await ws.send(json.dumps({"type": "command_done", "exit_code": -1, "summary": "Windows only"}))
        return
    activity.record("terminal", f"{shell}: {command[:120]}", device_id)
    argv = pc_monitor.build_shell_argv(command, shell)
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = asyncio.get_running_loop().time() + 60.0
        assert proc.stdout is not None
        while True:
            left = deadline - asyncio.get_running_loop().time()
            if left <= 0:
                proc.kill()
                await ws.send(json.dumps({"type": "command_output", "chunk": "\n[Timed out after 60s]\n"}))
                break
            raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=left)
            if not raw_line:
                break
            text_line = raw_line.decode("utf-8", errors="replace")
            await ws.send(json.dumps({"type": "command_output", "chunk": text_line}))
        rc = await proc.wait()
        await ws.send(json.dumps({"type": "command_done", "exit_code": int(rc or 0)}))
    except (asyncio.CancelledError, websockets.ConnectionClosed):
        if proc and proc.returncode is None:
            proc.kill()
    except Exception as e:
        try:
            await ws.send(json.dumps({"type": "command_done", "exit_code": -1, "summary": str(e)}))
        except Exception:
            pass


async def _stream_file_download(ws, raw_path: str, offset: int = 0, check_allowed: bool = True, is_relay: bool = False):
    """Streams a local PC file to the phone in binary frames with backpressure (supports offset resume)."""
    global _active_transfers, _total_transfers
    _active_transfers += 1
    main_app_ui.notify_event("transfers")
    try:
        p = Path(str(raw_path)).resolve()
        if check_allowed and not is_path_allowed(p, pairing.allowed_folders):
            await ws.send(json.dumps({"type": "file_get_error", "reason": "Path is outside allowed folders"}))
            return
        if not p.is_file():
            await ws.send(json.dumps({"type": "file_get_error", "reason": "Not a regular file"}))
            return
        size = p.stat().st_size
        if size > MAX_FILE_BYTES:
            await ws.send(json.dumps({"type": "file_get_error", "reason": "File exceeds 2 GB limit"}))
            return
        start_pos = max(0, min(size, int(offset or 0)))
        chunk_size = 32768 if is_relay else 65536
        raw_sock = getattr(ws, "_inner", ws)
        await ws.send(json.dumps({"type": "file_get_start", "name": p.name, "size": size, "offset": start_pos}))
        with open(p, "rb") as f:
            if start_pos > 0:
                f.seek(start_pos)
            while True:
                if is_relay:
                    transport = getattr(raw_sock, "transport", None)
                    if transport is not None:
                        waited = 0
                        while transport.get_write_buffer_size() > 262_144 and waited < 200:
                            await asyncio.sleep(0.015)
                            waited += 1
                chunk = await asyncio.to_thread(f.read, chunk_size)
                if not chunk:
                    break
                await ws.send(DOWNLOAD_MAGIC + chunk)
                await asyncio.sleep(0.002 if is_relay else 0)  # yield so PONGs & input stay responsive
        await ws.send(json.dumps({"type": "file_get_end", "name": p.name}))
        _total_transfers += 1
        _show_desktop_notification("Transfer Completed", f"Sent {p.name}", category="file_sent")
    except (asyncio.CancelledError, websockets.ConnectionClosed):
        pass
    except OSError as e:
        _show_desktop_notification("Transfer Error", str(e), category="errors")
        try:
            await ws.send(json.dumps({"type": "file_get_error", "reason": str(e)}))
        except Exception:
            pass
    finally:
        _active_transfers = max(0, _active_transfers - 1)
        main_app_ui.notify_event("transfers")


async def handle_client(ws, is_relay: bool = False):
    if not _hosting_enabled:
        await ws.close(1008, "hosting paused")
        return

    if is_relay:
        ws = _E2EWebSocket(ws, RelayE2E(pairing.e2e_key))

    authed = False
    device_id = None
    stream_task = None
    cursor_task = None
    events_task = None
    download_task = None
    audio_task = None
    audio_stream: WasapiLoopbackStream | None = None
    held_buttons = set()
    held_keys = set()
    clip_state = {"last_seq": get_clipboard_seq(), "last_text": None}
    stream_gate = asyncio.Event()
    stream_gate.set()
    bridge = _WinlogonBridge()
    receiver = FileReceiver(DOWNLOADS_DIR, MAX_FILE_BYTES)
    loop = asyncio.get_running_loop()
    last_rx = [time.monotonic()]
    idle_watchdog_task = None
    ws_ai_session: ClientSession | None = None

    async def _stop_audio():
        nonlocal audio_task, audio_stream
        if audio_task is not None:
            audio_task.cancel()
            await asyncio.gather(audio_task, return_exceptions=True)
            audio_task = None
        if audio_stream is not None:
            audio_stream.stop()
            audio_stream = None

    async def _start_audio() -> dict:
        nonlocal audio_task, audio_stream
        await _stop_audio()
        try:
            q: asyncio.Queue = asyncio.Queue(maxsize=16)
            stream = WasapiLoopbackStream()
            stream.start(loop, q)
            audio_stream = stream

            async def _pump():
                try:
                    while True:
                        chunk = await q.get()
                        await ws.send(chunk)
                except (asyncio.CancelledError, websockets.ConnectionClosed):
                    pass

            audio_task = asyncio.create_task(_pump())
            activity.record("audio", f"Started audio stream ({stream.sample_rate} Hz)", device_id or "")
            return {"enabled": True, "sample_rate": stream.sample_rate, "channels": stream.channels}
        except Exception as e:
            log.warning("PC audio capture unavailable: %s", e)
            return {"enabled": False, "error": str(e)}

    audio_ctrl = {"start": _start_audio, "stop": _stop_audio}

    try:
        raw_sock = ws.transport.get_extra_info("socket")
        if raw_sock is not None:
            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass

    def _auth_timeout():
        if not authed:
            asyncio.ensure_future(ws.close(1008, "auth timeout"))

    timeout_handle = loop.call_later(AUTH_TIMEOUT_SECONDS, _auth_timeout)

    async def _relay_idle_watchdog():
        try:
            while True:
                await asyncio.sleep(5.0)
                transfer_busy = receiver.is_active or (download_task is not None and not download_task.done())
                if authed and is_relay and not transfer_busy and (time.monotonic() - last_rx[0]) > 135.0:
                    log.info("Relay client idle for >135s without heartbeat; releasing relay slot")
                    await ws.close(1001, "idle_timeout")
                    break
        except (asyncio.CancelledError, websockets.ConnectionClosed):
            pass

    if is_relay:
        idle_watchdog_task = asyncio.create_task(_relay_idle_watchdog())

    try:
        async for message in ws:
            last_rx[0] = time.monotonic()
            if isinstance(message, (bytes, bytearray)):
                raw_bytes = bytes(message)
                if authed and not receiver.is_active and len(raw_bytes) >= 13 and raw_bytes[0] in (KIND_AUDIO_IN, KIND_SCREEN_FRAME):
                    if raw_bytes[0] == KIND_SCREEN_FRAME:
                        try:
                            get_or_create_assistant_hub().append_screen_frame(device_id or "phone", raw_bytes)
                        except ProtocolError:
                            pass
                        continue
                    if not pairing.get_device_permissions(device_id).get("ai_control", False):
                        continue
                    hub = get_or_create_assistant_hub()
                    if ws_ai_session is None:
                        sids = hub._device_session_ids.get(device_id or "phone")
                        if sids:
                            ws_ai_session = hub._sessions.get(next(iter(sids)))
                        else:
                            async def _ws_send_ai_bin(env_dict: dict, sock=ws) -> None:
                                await sock.send(json.dumps(env_dict))

                            ws_ai_session, _ = await hub.create_session(
                                client="phone_app",
                                device_id=device_id or "phone",
                                platform="android",
                                is_remote=True,
                                send_fn=_ws_send_ai_bin,
                            )
                    try:
                        hub.append_audio_frame(ws_ai_session.session_id, raw_bytes)
                    except ProtocolError as pe:
                        await ws.send(json.dumps(make_envelope(
                            "ai.error",
                            f"ae-{uuid.uuid4().hex[:8]}",
                            {"code": pe.code, "message": pe.message},
                            session=ws_ai_session.session_id,
                        )))
                    continue
                if authed and pairing.get_device_permissions(device_id).get("files", True):
                    reply = receiver.write(raw_bytes)
                    if reply:
                        if reply.get("type") in ("file_done", "file_error"):
                            global _active_transfers, _total_transfers
                            _active_transfers = max(0, _active_transfers - 1)
                            if reply.get("type") == "file_done":
                                _total_transfers += 1
                                fname = reply.get("name") or "file"
                                _show_desktop_notification(
                                    "File Received",
                                    f"Saved {fname} to {receiver.directory}",
                                    category="file_received",
                                )
                            else:
                                _show_desktop_notification("File Transfer Error", str(reply.get("reason") or "Failed"), category="errors")
                            main_app_ui.notify_event("transfers")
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
                    pin_err = pairing.verify_pin_only(data.get("pin"))
                    if pin_err is not None:
                        log.warning("Failed pairing attempt from %s (%s)", ws.remote_address, pin_err)
                        await ws.send(json.dumps({"type": "pair_fail", "reason": pin_err}))
                        continue

                    dev_name = pairing._clean_device_name(data.get("device_name"))
                    chosen_preset = pairing.default_preset
                    chosen_days = pairing.default_expiry_days
                    if pairing.require_approval and os.environ.get("REMOTE_PC_NO_PAIR_PROMPT", "0") != "1":
                        timeout_handle.cancel()
                        remote_ip = str(ws.remote_address[0]) if ws.remote_address else "Relay"
                        approved, chosen_preset, chosen_days = await asyncio.to_thread(
                            _prompt_pairing_approval,
                            dev_name,
                            remote_ip,
                            pairing.default_preset,
                            pairing.default_expiry_days,
                        )
                        if not approved:
                            log.warning("Pairing from %s (%s) denied on PC", dev_name, remote_ip)
                            await ws.send(json.dumps({"type": "pair_fail", "reason": "denied"}))
                            continue

                    token = pairing.issue_device_token(
                        device_name=dev_name,
                        expires_days=chosen_days,
                        preset=chosen_preset,
                        device_uid=data.get("device_uid"),
                    )
                    log.info("New device paired from %s (preset=%s)", ws.remote_address, chosen_preset)
                    print(format_post_pair_notice())
                    if tray:
                        tray.update_menu()
                    main_app_ui.notify_event("pair_ok")
                    await ws.send(json.dumps({
                        "type": "pair_ok",
                        "token": token,
                        "pc_name": socket.gethostname(),
                        "pc_id": pairing.pc_id,
                        "relay_url": pairing.relay_url,
                        "relay_client_key": pairing.relay_client_key,
                        "e2e_key": pairing.e2e_key,
                        "cert_fp": CERT_FINGERPRINT,
                        "tls": TLS_ENABLED,
                        "mac": MAC_ADDRESS,
                    }))
                elif msg_type == "auth":
                    device_id = pairing.verify_token_device(data.get("token"))
                    if device_id is not None:
                        authed = True
                        pairing.mark_seen(device_id)
                        perms = pairing.get_device_permissions(device_id)
                        if data.get("no_screen") or not perms.get("view_screen", True):
                            stream_gate.clear()
                        capture.set_crop(0.0, 0.0, 1.0, 1.0)
                        capture.refresh_monitors()
                        connected_clients[ws] = device_id
                        remote_ip = str(ws.remote_address[0]) if getattr(ws, "remote_address", None) else ("Relay" if is_relay else "-")
                        dev_name = next((d.get("name", "Phone") for d in pairing.list_devices() if d.get("id") == device_id), "Phone")
                        _client_meta[ws] = {
                            "device_id": device_id,
                            "name": dev_name,
                            "ip": remote_ip,
                            "via": "Internet Relay" if is_relay else "LAN",
                            "connected_at": time.strftime("%H:%M:%S"),
                        }
                        activity.record("session_start", f"Device connected from {remote_ip} ({'Relay' if is_relay else 'LAN'})", device_id)
                        phone_link_hub.on_connect(device_id)
                        hub = get_or_create_assistant_hub()

                        async def _ws_send_node(env_dict: dict, sock=ws) -> None:
                            await sock.send(json.dumps(env_dict))

                        adb_fb = None
                        try:
                            from adb_bridge import AdbMobileBridge

                            _ab = AdbMobileBridge()
                            if _ab.available() and _ab.list_devices():
                                adb_fb = AdbPhoneNode(f"adb-{device_id}", bridge=_ab)
                        except Exception:
                            adb_fb = None

                        hub.register_node(
                            _RemotePhoneNode(device_id, send_json_fn=_ws_send_node, adb_fallback_node=adb_fb),
                            aliases=("phone",),
                        )
                        if tray:
                            tray.set_connected(True, dev_name)
                            if is_relay:
                                tray.set_relay_status("Session active")
                        main_app_ui.notify_event("connected")
                        await ws.send(json.dumps({
                            "type": "auth_ok",
                            "screen_w": capture.width,
                            "screen_h": capture.height,
                            "pc_name": socket.gethostname(),
                            "boot_id": BOOT_SESSION_ID,
                            "monitors": capture.monitor_count,
                            "monitor_index": capture.monitor_index,
                            "pc_id": pairing.pc_id,
                            "relay_url": pairing.relay_url,
                            "relay_client_key": pairing.relay_client_key,
                            "e2e_key": pairing.e2e_key,
                            "cert_fp": CERT_FINGERPRINT,
                            "tls": TLS_ENABLED,
                            "file_read_only": pairing.file_read_only,
                            "allowed_folders": pairing.allowed_folders,
                            "mac": MAC_ADDRESS,
                            "screen_enabled": stream_gate.is_set(),
                            "permissions": dict(perms, ai_drive=pairing.get_device_drive_allowed(device_id)),
                            "location": pc_monitor.get_location(allow_lookup=False),
                        }))
                        main_app_ui.notify_event("ai:permissions")

                        async def _push_initial_status(sock=ws, via="relay" if is_relay else "lan"):
                            try:
                                loc = await asyncio.to_thread(pc_monitor.get_location, False, True)
                                await sock.send(json.dumps({
                                    "type": "pc_online",
                                    "pc_name": socket.gethostname(),
                                    "boot_id": BOOT_SESSION_ID,
                                    "via": via,
                                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    "location": loc,
                                }))
                                if loc is not None:
                                    await sock.send(json.dumps({"type": "location_update", "location": loc}))
                            except Exception:
                                pass

                        asyncio.create_task(_push_initial_status())
                        stream_task = asyncio.create_task(stream_screen(ws, stream_gate, bridge))
                        cursor_task = asyncio.create_task(stream_cursor(ws, stream_gate))
                        events_task = asyncio.create_task(stream_session_events(ws, clip_state, stream_gate, bridge))
                    else:
                        log.warning("Bad token from %s", ws.remote_address)
                        await ws.send(json.dumps({"type": "auth_fail"}))
                continue

            if msg_type == "get_file":
                if not pairing.get_device_permissions(device_id).get("files", True):
                    await ws.send(json.dumps({"type": "permission_denied", "permission": "files", "command": "get_file"}))
                    continue
                if download_task and not download_task.done():
                    download_task.cancel()
                activity.record("file_download", f"Download {data.get('path', '')}", device_id or "")
                download_task = asyncio.create_task(_stream_file_download(ws, data.get("path", ""), int(data.get("offset", 0) or 0), is_relay=is_relay))
                continue

            if msg_type == "ai_android_tool_result":
                hub = get_or_create_assistant_hub()
                pnode = hub.nodes.get(device_id or "phone")
                if pnode is not None and hasattr(pnode, "on_tool_result"):
                    pnode.on_tool_result(data)
                continue

            if is_assistant_message_type(msg_type):
                hub = get_or_create_assistant_hub()

                async def _ws_send_ai(env_dict: dict, sock=ws) -> None:
                    await sock.send(json.dumps(env_dict))

                async def _ws_send_ai_binary(raw_bytes: bytes, sock=ws) -> None:
                    await sock.send(raw_bytes)

                req_sid = str(data.get("session") or "")
                target_sess = hub._sessions.get(req_sid) if req_sid else ws_ai_session
                if target_sess is None and device_id:
                    existing_sids = hub._device_session_ids.get(device_id)
                    if existing_sids:
                        target_sess = hub._sessions.get(next(iter(existing_sids)))
                if target_sess is not None and getattr(target_sess, "send_binary_fn", None) is None:
                    target_sess.send_binary_fn = _ws_send_ai_binary
                resp_env = await hub.handle_envelope(
                    data,
                    session=target_sess,
                    is_remote=True,
                    send_fn=_ws_send_ai,
                    device_id=device_id or "phone",
                )
                if resp_env and resp_env.get("type") == "ai.session.created":
                    ws_ai_session = hub._sessions.get(resp_env["data"]["session"])
                    if ws_ai_session is not None:
                        ws_ai_session.send_binary_fn = _ws_send_ai_binary
                elif ws_ai_session is None and device_id:
                    sids = hub._device_session_ids.get(device_id)
                    if sids:
                        ws_ai_session = hub._sessions.get(next(iter(sids)))
                continue

            try:
                await handle_command(
                    ws,
                    receiver,
                    held_buttons,
                    held_keys,
                    data,
                    clip_state,
                    stream_gate,
                    bridge,
                    device_id=device_id,
                    audio_ctrl=audio_ctrl,
                )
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
        if idle_watchdog_task:
            idle_watchdog_task.cancel()
        await _stop_audio()
        if stream_task:
            stream_task.cancel()
        if cursor_task:
            cursor_task.cancel()
        if events_task:
            events_task.cancel()
        if download_task:
            download_task.cancel()
        await bridge.stop()
        receiver.abort()
        laser.hide()
        if authed and device_id:
            activity.record("session_end", "Session disconnected", device_id)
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
        prev_meta = _client_meta.pop(ws, None)
        connected_clients.pop(ws, None)
        if authed and device_id and assistant_hub is not None:
            still_connected = any(did == device_id for did in connected_clients.values())
            if not still_connected:
                assistant_hub.disconnect_device(device_id)
                assistant_hub.unregister_node(device_id)
        if not connected_clients:
            phone_link_hub.on_disconnect()
        if not connected_clients and tray:
            tray.set_connected(False)
        main_app_ui.notify_event("disconnected")


async def stream_screen(ws, stream_gate: asyncio.Event | None = None, bridge: _WinlogonBridge | None = None):
    try:
        while True:
            if stream_gate is not None and not stream_gate.is_set():
                await stream_gate.wait()
            async for frame_bytes in capture.frame_stream():
                if stream_gate is not None and not stream_gate.is_set():
                    break
                if bridge is not None and bridge.is_active:
                    continue
                await ws.send(frame_bytes)
    except (asyncio.CancelledError, websockets.ConnectionClosed):
        pass
    except Exception:
        log.exception("stream failed")


async def stream_cursor(ws, stream_gate: asyncio.Event | None = None):
    last_pos = None
    interval = 1.0 / CURSOR_HZ
    try:
        while True:
            if stream_gate is not None and not stream_gate.is_set():
                await stream_gate.wait()
                last_pos = None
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


async def stream_session_events(ws, clip_state: dict, stream_gate: asyncio.Event | None = None, bridge: _WinlogonBridge | None = None):
    last_uac = None
    last_loc_push = time.monotonic()
    try:
        while True:
            # Refresh location periodically (~3 min) so last recorded offline location stays current
            now_mono = time.monotonic()
            if now_mono - last_loc_push >= 180.0:
                last_loc_push = now_mono
                loc = await asyncio.to_thread(pc_monitor.get_location, True, True)
                if loc is not None:
                    await ws.send(json.dumps({"type": "location_update", "location": loc}))
            # Clipboard sync check (~0.5s)
            seq = get_clipboard_seq()
            if seq != clip_state["last_seq"]:
                clip_state["last_seq"] = seq
                text = await asyncio.to_thread(get_clipboard_text)
                if text and text != clip_state.get("last_text"):
                    clip_state["last_text"] = text
                    await ws.send(json.dumps({"type": "clipboard", "text": text}))

            # Elevated window / Winlogon secure desktop check (~0.5s)
            active_uac, reason = await asyncio.to_thread(get_uac_or_elevated_status)
            if bridge is not None and stream_gate is not None:
                if active_uac and reason == "secure_desktop":
                    if not bridge.is_active:
                        await bridge.start(ws, stream_gate)
                    if bridge.is_active:
                        reason = "secure_desktop_bridged"
                elif bridge.is_active:
                    await bridge.stop()
                    capture._config_version += 1

            uac_state = (active_uac, reason)
            if uac_state != last_uac:
                last_uac = uac_state
                await ws.send(json.dumps({
                    "type": "uac_warning",
                    "active": active_uac,
                    "reason": reason,
                }))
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


_idle_relay_ws = None


async def _broadcast_pc_online(via: str, ips: list[str] | None = None):
    if not connected_clients:
        return
    loc = await asyncio.to_thread(pc_monitor.get_location, False, True)
    payload = json.dumps({
        "type": "pc_online",
        "pc_name": socket.gethostname(),
        "boot_id": BOOT_SESSION_ID,
        "via": via,
        "ips": ips or _local_ips(),
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "location": loc,
    })
    for sock in list(connected_clients.keys()):
        try:
            await sock.send(payload)
            if loc is not None:
                await sock.send(json.dumps({"type": "location_update", "location": loc}))
        except Exception:
            pass


async def _network_watcher(stop: asyncio.Event, wakeup: asyncio.Event, discovery: DiscoveryResponder):
    """Detects LAN/Wi-Fi connect, IP changes, or PC wake from sleep; broadcasts LAN beacon and wakes Relay."""
    prev_ips = tuple(sorted(_local_ips()))
    if prev_ips:
        await asyncio.to_thread(discovery.announce_online)
    last_tick = time.monotonic()
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=4.0)
            break
        except asyncio.TimeoutError:
            pass
        now = time.monotonic()
        woke_from_sleep = (now - last_tick) > 12.0
        last_tick = now
        cur_ips = tuple(sorted(_local_ips()))
        if cur_ips != prev_ips or (woke_from_sleep and cur_ips):
            prev_ips = cur_ips
            if cur_ips:
                log.info("Network changed/connected (%s); notifying clients and waking relay", ", ".join(cur_ips))
                activity.record("network_online", f"Network connected ({', '.join(cur_ips)})")
                await asyncio.to_thread(discovery.announce_online)
                wakeup.set()
                await _broadcast_pc_online("lan", list(cur_ips))


async def relay_loop(stop: asyncio.Event, wakeup: asyncio.Event):
    global _idle_relay_ws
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
                compression=None,
                open_timeout=30,
                happy_eyeballs_delay=0.25,
                ping_interval=15,
                ping_timeout=60,
            ) as ws:
                _idle_relay_ws = ws
                reg_payload = {
                    "type": "relay_register",
                    "pc_id": pairing.pc_id,
                    "secret": pairing.relay_secret,
                    "client_key": pairing.relay_client_key,
                    "pc_name": socket.gethostname(),
                    "boot_id": BOOT_SESSION_ID,
                    "location": pc_monitor.get_location(allow_lookup=False),
                    "pairing_open_seconds": pairing.pairing_seconds_left(),
                }
                relay_key = os.environ.get("RELAY_KEY", "").strip()
                if relay_key:
                    reg_payload["relay_key"] = relay_key
                await ws.send(json.dumps(reg_payload))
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
                        main_app_ui.notify_event("relay")
                        await _broadcast_pc_online("relay")
                    elif mtype == "relay_session_start":
                        _idle_relay_ws = None
                        if tray:
                            tray.set_relay_status("Connecting client...")
                        main_app_ui.notify_event("relay")
                        await handle_client(ws, is_relay=True)
                        backoff = 0.8
                        main_app_ui.notify_event("relay")
                        break
                    elif mtype == "relay_error":
                        log.warning("Relay rejected registration: %s", msg.get("reason"))
                        if tray:
                            tray.set_relay_status(f"Error ({msg.get('reason')})")
                        _show_desktop_notification("Relay Error", str(msg.get("reason") or "Registration rejected"), category="errors")
                        main_app_ui.notify_event("relay")
                        break
        except asyncio.CancelledError:
            _idle_relay_ws = None
            break
        except Exception as e:
            log.warning("Relay connection error: %s", e)
            if tray:
                tray.set_relay_status("Reconnecting...")
            main_app_ui.notify_event("relay")
        finally:
            _idle_relay_ws = None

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
        main_app_ui.notify_event("devices")
        log.info("Revoked device %s", device_id)


def _disconnect_all():  # runs on the event loop
    for c in list(connected_clients):
        asyncio.ensure_future(c.close(1000, "user_disconnect"))
    main_app_ui.notify_event("disconnected")


def _revoke_all():  # runs on the event loop
    pairing.revoke_all()
    for c in list(connected_clients):
        asyncio.ensure_future(c.close(1008, "revoked"))
    if tray:
        tray.update_menu()
    main_app_ui.notify_event("devices")
    log.info("All paired devices revoked")


def _toggle_hosting():  # runs on the event loop
    global _hosting_enabled
    _hosting_enabled = not _hosting_enabled
    if not _hosting_enabled:
        for c in list(connected_clients):
            asyncio.ensure_future(c.close(1008, "hosting paused"))
    activity.record("hosting_toggle", f"Hosting enabled = {_hosting_enabled}")
    if tray:
        tray.update_menu()
    main_app_ui.notify_event("hosting")


def _set_device_perms(device_id: str, perms: dict):  # runs on the event loop
    updated = pairing.set_device_permissions(device_id, perms)
    if "ai_drive" in (perms or {}):
        pairing.set_device_drive_allowed(device_id, bool(perms["ai_drive"]))
    if updated is not None:
        drive_ok = pairing.get_device_drive_allowed(device_id)
        wire_perms = dict(updated, ai_drive=drive_ok)
        activity.record("permission_change", f"Updated permissions for {device_id}: {wire_perms}", device_id)
        for c, did in list(connected_clients.items()):
            if did == device_id:
                asyncio.ensure_future(c.send(json.dumps({"type": "permissions_info", "permissions": wire_perms})))
        if assistant_hub is not None:
            asyncio.ensure_future(assistant_hub.notify_permissions_changed(device_id))
        if tray:
            tray.update_menu()
        main_app_ui.notify_event("devices")
        main_app_ui.notify_event("ai:permissions")


def _setup_logging():
    handlers = [logging.FileHandler(LOG_PATH, encoding="utf-8")]
    if sys.stdout is not None:  # None under pythonw
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def main(replace_existing: bool = False, start_in_tray: bool = False):
    global tray, CERT_FINGERPRINT, TLS_ENABLED, _main_loop
    _setup_logging()
    if replace_existing:
        log.info("Stopping any previous PC Agent instance before starting...")
        _stop_existing_agent_processes()
    acquired = _acquire_single_instance()
    if not acquired and replace_existing:
        for _ in range(16):
            time.sleep(0.25)
            acquired = _acquire_single_instance()
            if acquired:
                break
    if not acquired:
        log.info("Remote PC Agent is already running; exiting duplicate instance.")
        return

    if sys.platform == "win32" and "pytest" not in sys.modules and "unittest" not in sys.modules:
        threading.Thread(target=deduplicate_autostart_on_startup, daemon=True, name="autostart-dedup").start()

    ips_list = _local_ips()
    ssl_ctx = None
    if os.environ.get("REMOTE_PC_TLS", "1") != "0":
        try:
            cert_p, key_p, CERT_FINGERPRINT = ensure_tls_cert(socket.gethostname(), ips_list)
            ssl_ctx = build_ssl_context(cert_p, key_p)
            TLS_ENABLED = True
        except Exception as e:
            log.warning("TLS disabled (cert init failed): %s", e)
            TLS_ENABLED = False

    loop = asyncio.get_running_loop()
    _main_loop = loop
    def _phone_link_notify(title: str, body: str):
        low = (title or "").lower()
        cat = "calls" if "call" in low else "sms"
        _show_desktop_notification(title, body, category=cat)

    phone_link_hub.set_sender(_phone_link_send)
    phone_link_hub.set_notifier(_phone_link_notify)
    stop = asyncio.Event()
    relay_wakeup = asyncio.Event()
    restart_requested = False

    def _request_restart():
        nonlocal restart_requested
        restart_requested = True
        loop.call_soon_threadsafe(stop.set)

    def _update_relay_url(new_url: str):
        pairing.set_relay_url(new_url)
        loop.call_soon_threadsafe(relay_wakeup.set)
        main_app_ui.notify_event("relay")

    def _toggle_keep_awake():
        enabled = pc_monitor.set_keep_awake(not pc_monitor._sleep_prevented)
        if tray:
            tray.update_menu()
        main_app_ui.notify_event("keep_awake")
        return enabled

    def _tray_send_files():
        import threading as _threading

        def _pick():
            try:
                import tkinter as tk
                from tkinter import filedialog

                root = tk.Tk()
                root.withdraw()
                try:
                    root.attributes("-topmost", True)
                except Exception:
                    pass
                chosen = filedialog.askopenfilenames(parent=root, title="Send files to Connected Device")
                root.destroy()
            except Exception:
                return
            if not chosen:
                return

            async def _dispatch():
                resp = await _push_files_to_connected_device(list(chosen))
                if not resp.get("ok") and not resp.get("cancelled"):
                    _show_send_error_box(str(resp.get("message") or "Could not send file."))

            loop.call_soon_threadsafe(lambda: asyncio.create_task(_dispatch()))

        _threading.Thread(target=_pick, daemon=True, name="tray-send-files").start()

    def _toggle_classic_menu():
        import threading as _threading

        target_state = not is_win11_classic_context_menu_enabled()

        def _apply():
            if set_win11_classic_context_menu(target_state, restart_explorer=True):
                if tray:
                    tray.update_menu()
                msg = (
                    "Enabled classic right-click menu: 'Send to Mobile / Connected Device' now appears directly on right-click."
                    if target_state
                    else "Restored Windows 11 default right-click menu ('Send to' stays under Show more options)."
                )
                _show_desktop_notification("PC Helper", msg)

        _threading.Thread(target=_apply, daemon=True, name="classic-menu-toggle").start()

    def _open_pairing():
        secs = pairing.open_pairing_window()
        async def _notify_relay():
            ws_ref = _idle_relay_ws
            if ws_ref is not None:
                try:
                    await ws_ref.send(json.dumps({
                        "type": "relay_pairing_window",
                        "pairing_open_seconds": secs,
                    }))
                except Exception:
                    pass
        loop.call_soon_threadsafe(lambda: asyncio.create_task(_notify_relay()))
        return secs

    def _apply_security_update(**kw):
        def _do():
            if "require_approval" in kw:
                pairing.set_require_approval(kw["require_approval"])
            if "default_preset" in kw:
                pairing.set_default_preset(kw["default_preset"])
            if "default_expiry_days" in kw:
                pairing.set_default_expiry_days(kw["default_expiry_days"])
            if "file_read_only" in kw:
                pairing.set_file_read_only(kw["file_read_only"])
            if "allowed_folders" in kw:
                pairing.set_allowed_folders(kw["allowed_folders"])
            if tray:
                tray.update_menu()
            main_app_ui.notify_event("devices")
        loop.call_soon_threadsafe(_do)

    def _open_mobile_viewer():
        try:
            if getattr(sys, "frozen", False):
                subprocess.Popen(
                    [sys.executable, "--viewer"],
                    cwd=str(Path(sys.executable).resolve().parent),
                )
            else:
                viewer_path = Path(__file__).resolve().with_name("mobile_viewer.py")
                subprocess.Popen([sys.executable, str(viewer_path)], cwd=str(viewer_path.parent))
        except Exception:
            log.exception("cannot open mobile viewer")

    class _AppController:
        def is_paired(self) -> bool:
            return bool(pairing.list_devices())

        def is_connected(self) -> bool:
            return bool(connected_clients)

        def get_connected_names(self) -> list[str]:
            name_map = {d["id"]: d.get("name", "Phone") for d in pairing.list_devices()}
            return [name_map.get(did, did or "Phone") for did in connected_clients.values()]

        def get_pairing_info(self) -> dict:
            left = pairing.pairing_seconds_left()
            return {
                "pin": pairing.current_pin if left > 0 else "",
                "pairing_left": left,
                "pc_name": socket.gethostname(),
                "pc_id": pairing.pc_id,
                "ips": _local_ips(),
                "port": PORT,
                "tls_enabled": TLS_ENABLED,
                "cert_fp": CERT_FINGERPRINT,
                "relay_url": pairing.relay_url,
                "relay_state": tray._relay_state if tray else ("Disabled" if not pairing.relay_url else "Connecting..."),
                "e2e_key": pairing.e2e_key,
            }

        def get_devices(self) -> list[dict]:
            return pairing.list_devices()

        def get_security(self) -> dict:
            return {
                "require_approval": pairing.require_approval,
                "default_preset": pairing.default_preset,
                "default_expiry_days": pairing.default_expiry_days,
                "file_read_only": pairing.file_read_only,
                "allowed_folders": pairing.allowed_folders,
            }

        def get_activity(self, limit: int = 80) -> list[dict]:
            return activity.recent(limit)

        def get_connection_details(self) -> dict:
            if not _client_meta:
                return {"connected": False, "ip": "-", "via": "-", "connected_at": "-", "name": ""}
            first = next(iter(_client_meta.values()))
            return {
                "connected": True,
                "ip": first.get("ip", "-"),
                "via": first.get("via", "LAN"),
                "connected_at": first.get("connected_at", "-"),
                "name": first.get("name", "Phone"),
            }

        def get_transfer_stats(self) -> dict:
            return {"active": _active_transfers, "total": _total_transfers}

        def get_ui_prefs(self) -> dict:
            return pairing.get_ui_prefs()

        def update_ui_prefs(self, patch: dict | None = None, **kw) -> dict:
            return pairing.update_ui_prefs(patch, **kw)

        def reset_ui_prefs(self) -> dict:
            return pairing.reset_ui_prefs()

        def get_log_path(self) -> Path:
            return LOG_PATH

        def disconnect_clients(self):
            loop.call_soon_threadsafe(_disconnect_all)

        def test_notification(self, title: str = "PC Agent", body: str = "Desktop notifications are active!"):
            _show_desktop_notification(title, body)

        def get_hosting_enabled(self) -> bool:
            return _hosting_enabled

        def get_keep_awake(self) -> bool:
            return pc_monitor._sleep_prevented

        def get_classic_menu(self) -> bool:
            return is_win11_classic_context_menu_enabled()

        def get_downloads_dir(self) -> Path:
            return _get_downloads_dir()

        def open_pairing_window(self) -> int:
            return _open_pairing()

        def set_relay_url(self, url: str):
            _update_relay_url(url)

        def update_security(self, **kw):
            _apply_security_update(**kw)

        def set_device_perms(self, did: str, perms: dict):
            loop.call_soon_threadsafe(_set_device_perms, did, perms)

        def revoke_device(self, did: str):
            loop.call_soon_threadsafe(_revoke_device, did)

        def revoke_all(self):
            loop.call_soon_threadsafe(_revoke_all)

        def deduplicate_devices(self) -> int:
            removed = pairing.deduplicate_devices()
            if removed and tray:
                tray.update_menu()
            return removed

        def toggle_hosting(self):
            loop.call_soon_threadsafe(_toggle_hosting)

        def toggle_keep_awake(self):
            return _toggle_keep_awake()

        def toggle_classic_menu(self):
            _toggle_classic_menu()

        def pick_and_send_files(self):
            _tray_send_files()

        def open_mobile_viewer(self):
            _open_mobile_viewer()

        def get_assistant_snapshot(self) -> dict:
            hub = get_or_create_assistant_hub()
            targets = ["pc"]
            for n in hub.nodes.list_nodes():
                if n.platform == "android" and "phone" not in targets:
                    targets.append("phone")
            mismatch = compute_ai_control_mismatch(
                pairing.list_devices(),
                connected_clients.values(),
                master_enabled=hub.is_master_enabled(),
            )
            return {
                "master_switch": hub.master_switch_state(),
                "default_mode": str(getattr(hub.config.assistant, "default_mode", "dry-run") or "dry-run"),
                "paused": hub.is_paused(),
                "freefall": hub.get_freefall_settings(),
                "wake_enabled": bool(getattr(hub.config.assistant, "wake_enabled", False)),
                "cursor_speed": float(getattr(hub.config.assistant, "cursor_speed", 1.0)),
                "budget": hub.budget.snapshot(),
                "targets": targets,
                "latest_task": dict(_assistant_ui_cache.get("latest_task") or {}),
                "latest_say": str(_assistant_ui_cache.get("latest_say") or ""),
                "pending_confirm": _assistant_ui_cache.get("pending_confirm"),
                "voice": dict(_voice_ui_cache),
                "latency": hub.get_latency_report(),
                "ai_control_mismatch": mismatch,
            }

        def grant_ai_control(self, device_id: str | None = None) -> bool:
            hub = get_or_create_assistant_hub()
            did = str(device_id or "").strip()
            if not did:
                mm = compute_ai_control_mismatch(
                    pairing.list_devices(),
                    connected_clients.values(),
                    master_enabled=True,
                )
                devs = mm.get("devices") or []
                if devs:
                    did = str(devs[0].get("id") or "")
            if not did:
                all_devs = pairing.list_devices()
                if all_devs:
                    did = str(all_devs[0].get("id") or "")
            if not did:
                return False
            loop.call_soon_threadsafe(_set_device_perms, did, {"ai_control": True})
            return True

        def set_assistant_enabled(self, enabled: bool, duration_minutes: int | None = None):
            hub = get_or_create_assistant_hub()
            loop.call_soon_threadsafe(
                lambda: hub.set_master_switch(bool(enabled), duration_minutes, persist=True)
            )

        def run_assistant_task(self, text: str, target: str = "pc", mode: str = "dry-run", scope: str = "private") -> dict:
            hub = get_or_create_assistant_hub()
            loop.call_soon_threadsafe(hub.set_paused, False)

            async def _go():
                global _pc_ai_session

                async def _local_send(env: dict) -> None:
                    return None

                try:
                    if _pc_ai_session is None or _pc_ai_session.session_id not in hub._sessions:
                        _pc_ai_session, _ = await hub.create_session(
                            client="pc_ui",
                            device_id="local_pc",
                            platform="windows",
                            capabilities=(),
                            mode=mode,
                            scope=scope,
                            is_remote=False,
                            send_fn=_local_send,
                        )
                    else:
                        _pc_ai_session.mode = mode
                        _pc_ai_session.scope = scope
                    conv = _pc_ai_session.ensure_conversation(hub.config.assistant.follow_up_window_s)
                    active_tid = conv.active_task_id or hub.brain.memory.active_task_id or ""
                    active_rec = hub._tasks.get(active_tid) if active_tid else None
                    is_active = active_rec is not None and active_rec.state in ("planning", "running", "waiting_confirm")
                    from assistant.instant import is_steering_phrase

                    if is_active and is_steering_phrase(text):
                        env_type = "ai.task.steer"
                        env_data = {"task_id": active_tid, "text": text, "origin": "text", "lang": "auto"}
                    else:
                        env_type = "ai.task.start"
                        env_data = {"text": text, "origin": "text", "target": target, "mode": mode, "lang": "auto"}
                    await hub.handle_envelope(
                        make_envelope(
                            env_type,
                            f"pc-{uuid.uuid4().hex[:10]}",
                            env_data,
                            session=_pc_ai_session.session_id,
                        ),
                        session=_pc_ai_session,
                        is_remote=False,
                        device_id="local_pc",
                        send_fn=_local_send,
                    )
                except Exception as exc:
                    log.exception("PC UI run_assistant_task failed (%s)", exc)
                    _assistant_ui_cache["latest_say"] = f"Task failed: {exc}"
                    _assistant_ui_cache["latest_task"] = {
                        "state": "error",
                        "prompt": text,
                        "summary": f"Task failed: {exc}",
                        "steps": [f"Error: {exc}"],
                    }
                    main_app_ui.notify_event("ai:error")

            asyncio.run_coroutine_threadsafe(_go(), loop)
            return {"ok": True}

        def set_assistant_paused(self, paused: bool) -> bool:
            hub = get_or_create_assistant_hub()
            loop.call_soon_threadsafe(hub.set_paused, bool(paused))
            return bool(paused)

        def stop_assistant(self):
            hub = get_or_create_assistant_hub()
            loop.call_soon_threadsafe(hub.set_paused, False)
            asyncio.run_coroutine_threadsafe(hub.stop_all(reason="pc_ui_stop"), loop)

        def get_freefall_settings(self) -> dict:
            hub = get_or_create_assistant_hub()
            return hub.get_freefall_settings()

        def save_freefall_settings(self, updates: dict, api_key: str = "", api_vendor: str = "") -> dict:
            hub = get_or_create_assistant_hub()
            if api_key.strip():
                try:
                    from assistant.config import store_provider_api_key

                    store_provider_api_key(api_vendor or "gemini", api_key.strip())
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}
            res = hub.update_freefall_settings(dict(updates or {}), persist=True)
            return {"ok": True, "settings": res}

        def set_assistant_mode(self, mode: str) -> str:
            hub = get_or_create_assistant_hub()
            m = str(mode or "background").strip().lower()
            if m in ("dry-run", "background", "drive", "guide"):
                hub.config.assistant.default_mode = m
                if _pc_ai_session is not None:
                    _pc_ai_session.mode = m
                try:
                    save_assistant_config(hub.config, DEFAULT_CONFIG_PATH)
                except Exception:
                    pass
            return str(hub.config.assistant.default_mode)

        def set_cursor_speed(self, speed: float) -> float:
            hub = get_or_create_assistant_hub()
            val = max(0.25, min(3.0, float(speed)))
            hub.config.assistant.cursor_speed = val
            try:
                from assistant.config import save_config

                save_config(hub.config, DEFAULT_CONFIG_PATH)
            except Exception:
                pass
            return val

        def reply_assistant_confirm(self, confirm_id: str, approve: bool):
            hub = get_or_create_assistant_hub()
            loop.call_soon_threadsafe(hub.answer_confirmation, confirm_id, bool(approve))

        def run_assistant_doctor(self, pick: bool = False) -> str:
            hub = get_or_create_assistant_hub()
            fut = asyncio.run_coroutine_threadsafe(
                run_assistant_doctor_async(hub.config, provider=hub.provider, pick=pick),
                loop,
            )
            rep = fut.result(timeout=20.0)
            lat = hub.get_latency_report().get("summary", "")
            return f"{rep.format_text()}\n\nLatency:\n{lat}" if lat else rep.format_text()

        def get_assistant_audit(self, limit: int = 40) -> list[dict]:
            hub = get_or_create_assistant_hub()
            return hub.audit.read_recent(limit)

        def toggle_assistant_from_tray(self, minutes: int | None = None):
            hub = get_or_create_assistant_hub()
            if minutes == -1:
                loop.call_soon_threadsafe(lambda: hub.set_master_switch(False, None, persist=True))
            elif minutes is not None:
                dur = None if minutes == 0 else int(minutes)
                loop.call_soon_threadsafe(lambda: hub.set_master_switch(True, dur, persist=True))
            else:
                new_state = not hub.is_master_enabled()
                dur = hub.config.assistant.master_switch_default_minutes if new_state else None
                loop.call_soon_threadsafe(lambda: hub.set_master_switch(new_state, dur, persist=True))

        def get_voice_state(self) -> dict:
            if _voice_pipeline is not None:
                return _voice_pipeline.state_snapshot()
            return dict(_voice_ui_cache)

        def set_voice_listening(self, enabled: bool) -> dict:
            async def _go():
                try:
                    hub = get_or_create_assistant_hub()
                    if enabled:
                        if not hub.is_master_enabled():
                            return {"ok": False, "error": "Enable AI Control before starting wake listening."}
                        pipe = _build_pc_voice_pipeline(require_wake_model=False)
                        if getattr(pipe, "wake_unavailable", False):
                            return {"ok": False, "error": "Wake model/mic unavailable — Push-to-Talk (Ctrl+Space / Talk) is ready."}
                        await pipe.start()
                        want = True
                    else:
                        if _voice_pipeline is not None:
                            await _voice_pipeline.stop()
                        want = False
                    if bool(hub.config.assistant.wake_enabled) != want:
                        hub.config.assistant.wake_enabled = want
                        try:
                            save_assistant_config(hub.config, DEFAULT_CONFIG_PATH)
                        except Exception:
                            pass
                    return {"ok": True}
                except Exception as exc:
                    action = "start" if enabled else "stop"
                    log.exception("Failed to %s wake listening: %s", action, exc)
                    if enabled:
                        _voice_ui_cache.update({
                            "listening": False,
                            "state": "wake_unavailable",
                            "wake_unavailable": True,
                            "unavailable_reason": str(exc),
                            "detail": str(exc),
                        })
                        main_app_ui.notify_event("ai:voice")
                    return {"ok": False, "error": str(exc)}

            fut = asyncio.run_coroutine_threadsafe(_go(), loop)
            return fut.result(timeout=20.0)

        def get_wake_training_count(self) -> int:
            try:
                from assistant.voice.voiceprint import VoicePrintStore

                return VoicePrintStore().count()
            except Exception:
                return 0

        def clear_wake_training(self) -> None:
            try:
                from assistant.voice.voiceprint import VoicePrintStore

                VoicePrintStore().clear()
                if _voice_pipeline is not None and hasattr(_voice_pipeline.wake, "reload_voiceprint"):
                    _voice_pipeline.wake.reload_voiceprint()
            except Exception:
                pass

        def list_audio_inputs(self) -> list[dict]:
            from assistant.voice.audio import list_input_devices

            return list_input_devices()

        def get_wake_settings(self) -> dict:
            hub = get_or_create_assistant_hub()
            a = hub.config.assistant
            return {
                "input_device": getattr(a, "input_device", "") or "",
                "wake_phrase": getattr(a, "wake_phrase", "hey onyx") or "hey onyx",
                "wake_sensitivity": float(getattr(a, "wake_sensitivity", 0.5)),
                "training_count": self.get_wake_training_count(),
                "listening": bool(self.get_voice_state().get("listening", False)),
                "master_enabled": hub.is_master_enabled(),
            }

        def save_wake_settings(
            self,
            *,
            input_device: str | None = None,
            wake_phrase: str | None = None,
            wake_sensitivity: float | None = None,
        ) -> dict:
            global _voice_pipeline
            hub = get_or_create_assistant_hub()
            if input_device is not None:
                hub.config.assistant.input_device = str(input_device).strip()
            if wake_phrase is not None and str(wake_phrase).strip():
                hub.config.assistant.wake_phrase = str(wake_phrase).strip()
            if wake_sensitivity is not None:
                hub.config.assistant.wake_sensitivity = max(0.05, min(0.99, float(wake_sensitivity)))
            try:
                save_assistant_config(hub.config, DEFAULT_CONFIG_PATH)
            except Exception:
                pass
            was_listening = bool(_voice_pipeline is not None and _voice_pipeline.listening)
            if _voice_pipeline is not None:
                try:
                    asyncio.run_coroutine_threadsafe(_voice_pipeline.stop(), loop).result(timeout=5.0)
                except Exception:
                    pass
                _voice_pipeline = None
            _voice_ui_cache["wake_phrase"] = hub.config.assistant.wake_phrase
            main_app_ui.notify_event("ai:voice")
            if was_listening:
                return self.set_voice_listening(True)
            return {"ok": True}

        def probe_mic_level(self, seconds: float = 0.12, input_device: str = "") -> float:
            try:
                from assistant.voice.audio import SoundDeviceSource, compute_pcm16_level

                chunks: list[bytes] = []
                dev = (input_device or getattr(get_or_create_assistant_hub().config.assistant, "input_device", "")) or None
                src = SoundDeviceSource(input_device=dev)
                src.start(chunks.append)
                time.sleep(max(0.05, min(0.4, float(seconds))))
                src.stop()
                return compute_pcm16_level(b"".join(chunks))
            except Exception:
                return 0.0

        def enable_hands_free(
            self,
            duration_minutes: int = 60,
            *,
            input_device: str | None = None,
            wake_phrase: str | None = None,
            wake_sensitivity: float | None = None,
        ) -> dict:
            self.save_wake_settings(
                input_device=input_device,
                wake_phrase=wake_phrase,
                wake_sensitivity=wake_sensitivity,
            )
            hub = get_or_create_assistant_hub()
            fut_sw = asyncio.run_coroutine_threadsafe(
                asyncio.sleep(0, result=hub.set_master_switch(True, duration_minutes, persist=True)),
                loop,
            )
            fut_sw.result(timeout=5.0)
            return self.set_voice_listening(True)

        def train_wake_sample(self, seconds: float = 1.4, input_device: str | None = None) -> dict:
            """Records a short local mic sample and enrolls it into the iPhone-style DTW voiceprint."""
            try:
                from assistant.voice.audio import SoundDeviceSource
                from assistant.voice.voiceprint import VoicePrintStore

                chunks: list[bytes] = []
                dev = (input_device or getattr(get_or_create_assistant_hub().config.assistant, "input_device", "")) or None
                src = SoundDeviceSource(input_device=dev)
                src.start(chunks.append)
                time.sleep(max(0.8, min(2.5, float(seconds))))
                src.stop()
                pcm = b"".join(chunks)
                store = VoicePrintStore()
                ok = store.add_sample_pcm16(pcm)
                if ok and _voice_pipeline is not None and hasattr(_voice_pipeline.wake, "reload_voiceprint"):
                    _voice_pipeline.wake.reload_voiceprint()
                phrase = getattr(get_or_create_assistant_hub().config.assistant, "wake_phrase", "hey onyx")
                return {"ok": ok, "count": store.count(), "error": "" if ok else f"No clear speech heard — speak {phrase!r} closer to mic."}
            except Exception as exc:
                return {"ok": False, "count": 0, "error": str(exc)}

        def set_voice_muted(self, muted: bool) -> None:
            if _voice_pipeline is not None:
                loop.call_soon_threadsafe(_voice_pipeline.set_muted, bool(muted))
            else:
                _voice_ui_cache["muted"] = bool(muted)
                main_app_ui.notify_event("ai:voice")

        def trigger_push_to_talk(self) -> dict:
            async def _go():
                try:
                    pipe = _build_pc_voice_pipeline(require_wake_model=False)
                    if pipe.state == "capturing":
                        pipe.flush_capture()
                    else:
                        await pipe.start_push_to_talk()
                    return {"ok": True}
                except Exception as exc:
                    _voice_ui_cache.update({"state": "error", "detail": str(exc)})
                    main_app_ui.notify_event("ai:voice")
                    return {"ok": False, "error": str(exc)}

            fut = asyncio.run_coroutine_threadsafe(_go(), loop)
            return fut.result(timeout=20.0)

        def cancel_voice_capture(self) -> None:
            if _voice_pipeline is not None:
                loop.call_soon_threadsafe(_voice_pipeline.cancel_capture)

        def open_quick_command(self) -> None:
            main_app_ui.open_quick_command(self)

        def toggle_voice_from_tray(self) -> None:
            cur = bool(self.get_voice_state().get("listening", False))
            res = self.set_voice_listening(not cur)
            if isinstance(res, dict) and res.get("error"):
                _show_desktop_notification("Assistant Voice", str(res["error"]), category="errors")

        def restart_agent(self):
            _request_restart()

        def quit_agent(self):
            loop.call_soon_threadsafe(stop.set)

    app_controller = _AppController()
    global _app_controller_ref
    _app_controller_ref = app_controller
    _open_app = lambda target_view=None: main_app_ui.open_window(app_controller, target_view=target_view)

    def _show_pin_from_tray():
        trigger_show_pin_from_tray(_open_pairing, main_app_ui.notify_event, _open_app)

    hub = get_or_create_assistant_hub()
    await hub.start()

    tray = TrayIcon(
        on_quit=lambda: loop.call_soon_threadsafe(stop.set),
        on_open_app=_open_app,
        on_show_pin=_show_pin_from_tray,
        on_toggle_ai=app_controller.toggle_assistant_from_tray,
        get_ai_state=hub.master_switch_state,
        on_stop_ai=app_controller.stop_assistant,
        on_toggle_voice=app_controller.toggle_voice_from_tray,
        get_voice_state=app_controller.get_voice_state,
        on_push_to_talk=app_controller.trigger_push_to_talk,
        get_ai_mismatch=lambda: compute_ai_control_mismatch(
            pairing.list_devices(),
            connected_clients.values(),
            master_enabled=hub.is_master_enabled(),
        ),
    )
    _start_voice_hotkey(hub.config.assistant.hotkey, lambda: app_controller.open_quick_command())
    _start_kill_switch(loop, hub)
    if should_auto_start_wake(hub):
        async def _auto_wake():
            try:
                pipe = _build_pc_voice_pipeline(require_wake_model=False)
                await pipe.start()
            except Exception as exc:
                log.warning("Auto-starting wake listener failed: %s", exc)
        asyncio.create_task(_auto_wake())
    activity.record("agent_start", f"Agent started on port {PORT} ({'wss' if TLS_ENABLED else 'ws'})")
    await asyncio.to_thread(ensure_shell_send_menu)
    ipc_key = secrets.token_hex(24)
    ipc_server = await _start_local_ipc(ipc_key, on_open_app=_open_app)
    discovery = DiscoveryResponder(PORT, tls=TLS_ENABLED, cert_fp=CERT_FINGERPRINT, pc_id=pairing.pc_id, mac=MAC_ADDRESS)
    discovery.start()
    tray.start_in_thread()
    if not start_in_tray:
        _open_app()
    relay_task = asyncio.create_task(relay_loop(stop, relay_wakeup))
    net_task = asyncio.create_task(_network_watcher(stop, relay_wakeup, discovery))

    ips = ", ".join(ips_list) or "unknown"
    print("=" * 56)
    print("Remote PC Agent running (tray icon -> Quit to stop)")
    print(f"PC Name: {socket.gethostname()} | LAN IP: {ips} | Port: {PORT} | LAN TLS: {'ON (wss)' if TLS_ENABLED else 'OFF (ws)'}")
    if CERT_FINGERPRINT:
        print(f"TLS Cert SHA-256: {format_fingerprint(CERT_FINGERPRINT)}")
    print(f"PC ID (for Relay): {pairing.pc_id} | MAC: {MAC_ADDRESS}")
    print(f"Internet Relay: {pairing.relay_url or 'Not configured (tray -> Configure Internet Relay)'}")
    print(f"Relay Seed (RELAY_SEED_SECRETS): {pairing.pc_id}={pairing.relay_secret_hash}")
    print(format_startup_pairing_notice(pairing))
    print("=" * 56)

    async with websockets.serve(
        handle_client,
        HOST,
        PORT,
        max_size=MAX_MESSAGE_BYTES,
        compression=None,
        ping_interval=15,
        ping_timeout=60,
        ssl=ssl_ctx,
    ):
        await stop.wait()
    await _stop_voice_runtime()
    await hub.stop()
    pc_monitor.set_keep_awake(False)
    relay_task.cancel()
    net_task.cancel()
    await asyncio.gather(relay_task, net_task, return_exceptions=True)
    ipc_server.close()
    await ipc_server.wait_closed()
    try:
        IPC_INFO_PATH.unlink(missing_ok=True)
    except OSError:
        pass
    tray.stop()
    main_app_ui.close_window()
    _release_single_instance()
    if restart_requested:
        log.info("Restarting Remote PC Agent...")
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--restart"]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve()), "--restart"]
        env = os.environ.copy()
        env.pop("_MEIPASS2", None)
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
        try:
            subprocess.Popen(
                cmd,
                cwd=str(Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent),
                env=env,
                close_fds=True,
                creationflags=creationflags,
            )
        except Exception as e:
            log.error("Failed to spawn restarted agent: %s", e)


def _choose_target_device_dialog(candidates: list[tuple[str, str]], file_label: str) -> str | None:
    """When multiple phones/devices are connected, lets the PC user pick which one receives the file."""
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0][0]
    try:
        import tkinter as tk
        import win_ui as ui

        ui.enable_dpi_awareness()
        chosen = {"id": candidates[0][0]}
        root = tk.Tk()
        root.title("Send to Connected Device")
        root.configure(bg=ui.BG)
        ui.apply_window_icon(root)
        root.attributes("-topmost", True)
        tk.Label(
            root,
            text=f"Send '{file_label}' to:",
            bg=ui.BG,
            fg=ui.FG,
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", padx=16, pady=(14, 10))
        for dev_id, dev_name in candidates:
            ui.flat_btn(
                root,
                f"📱  {dev_name} ({dev_id})",
                lambda did=dev_id: (chosen.__setitem__("id", did), root.destroy()),
                bg=ui.PRIMARY,
                padx=14,
                pady=8,
                size=10,
                bold=True,
            ).pack(fill="x", padx=16, pady=4)
        ui.flat_btn(
            root,
            "Cancel",
            lambda: (chosen.__setitem__("id", None), root.destroy()),
            bg=ui.CARD,
            padx=14,
            pady=7,
            size=9,
        ).pack(fill="x", padx=16, pady=(6, 14))
        root.update_idletasks()
        w = max(360, root.winfo_reqwidth() + 16)
        h = root.winfo_reqheight() + 8
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
        root.resizable(False, False)
        root.mainloop()
        return chosen["id"]
    except Exception:
        return candidates[0][0]


async def _push_files_to_connected_device(paths: list[str]) -> dict:
    valid_files: list[Path] = []
    temp_dirs: list[Path] = []
    for raw in paths:
        try:
            p = Path(str(raw).strip().strip('"')).resolve()
            if p.is_file():
                valid_files.append(p)
            elif p.is_dir():
                tmp_dir = Path(tempfile.mkdtemp(prefix="remotepc_send_"))
                temp_dirs.append(tmp_dir)
                archive_base = str(tmp_dir / p.name)
                zipped = Path(await asyncio.to_thread(shutil.make_archive, archive_base, "zip", str(p.parent), p.name))
                if zipped.is_file():
                    valid_files.append(zipped)
        except OSError:
            continue
    if not valid_files:
        for td in temp_dirs:
            shutil.rmtree(td, ignore_errors=True)
        return {"ok": False, "message": "Selected item is not a valid file or folder."}

    name_map = {d["id"]: d["name"] for d in pairing.list_devices()}
    by_dev: dict[str, object] = {}
    for ws, dev_id in list(connected_clients.items()):
        key = dev_id or "connected_device"
        by_dev[key] = ws
    if not by_dev:
        for td in temp_dirs:
            shutil.rmtree(td, ignore_errors=True)
        return {
            "ok": False,
            "message": f"No mobile or connected device is online right now.\nOpen PC Helper on your phone to receive '{valid_files[0].name}'.",
        }

    candidates = [(did, name_map.get(did, did)) for did in by_dev.keys()]
    label = valid_files[0].name if len(valid_files) == 1 else f"{len(valid_files)} files"
    chosen_id = await asyncio.to_thread(_choose_target_device_dialog, candidates, label)
    if not chosen_id or chosen_id not in by_dev:
        for td in temp_dirs:
            shutil.rmtree(td, ignore_errors=True)
        return {"ok": False, "cancelled": True, "message": "Cancelled"}

    target_ws = by_dev[chosen_id]
    dev_name = name_map.get(chosen_id, chosen_id)
    _show_desktop_notification("File Transfer", f"Sending {label} to {dev_name}...", category="file_sent")

    async def _do_send():
        try:
            for p in valid_files:
                activity.record("file_send", f"Sent {p.name} to {dev_name}", chosen_id)
                await _stream_file_download(target_ws, str(p), 0, check_allowed=False)
        finally:
            for td in temp_dirs:
                shutil.rmtree(td, ignore_errors=True)

    asyncio.create_task(_do_send())
    return {"ok": True, "device": dev_name, "count": len(valid_files)}


async def _start_local_ipc(ipc_key: str, on_open_app=None):
    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=4.0)
            req = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(req, dict) or req.get("key") != ipc_key:
                writer.write(json.dumps({"ok": False, "message": "Unauthorized IPC"}).encode() + b"\n")
                await writer.drain()
                return
            if req.get("action") == "send_file":
                resp = await _push_files_to_connected_device(req.get("paths") or [])
                writer.write(json.dumps(resp).encode() + b"\n")
                await writer.drain()
            elif req.get("action") == "open_app":
                if on_open_app is not None:
                    on_open_app(req.get("view"))
                writer.write(json.dumps({"ok": True}).encode() + b"\n")
                await writer.drain()
            else:
                writer.write(json.dumps({"ok": False, "message": "Unknown IPC action"}).encode() + b"\n")
                await writer.drain()
        except Exception as e:
            try:
                writer.write(json.dumps({"ok": False, "message": str(e)}).encode() + b"\n")
                await writer.drain()
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    IPC_INFO_PATH.write_text(json.dumps({"port": port, "key": ipc_key}), encoding="utf-8")
    return server


def _show_send_error_box(msg: str):
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(0, msg, "Send to Connected Device", 0x30 | 0x40000)
    else:
        print(msg)


def _cli_send_files(paths: list[str]):
    if not paths:
        _show_send_error_box("No file path provided.")
        return
    try:
        info = json.loads(IPC_INFO_PATH.read_text(encoding="utf-8"))
        port = int(info["port"])
        key = str(info["key"])
    except Exception:
        _show_send_error_box("Remote PC Agent is not running.\nStart RemotePCAgent.exe and connect your mobile device first.")
        return
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
            sock.settimeout(65.0)
            payload = json.dumps({"key": key, "action": "send_file", "paths": paths}).encode("utf-8") + b"\n"
            sock.sendall(payload)
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        resp = json.loads(buf.decode("utf-8", errors="replace")) if buf else {"ok": False, "message": "No response from agent."}
        if not resp.get("ok") and not resp.get("cancelled"):
            _show_send_error_box(str(resp.get("message") or "Could not send file."))
    except OSError:
        _show_send_error_box("Could not reach running Remote PC Agent.\nMake sure RemotePCAgent.exe is running and try again.")
    except Exception as e:
        _show_send_error_box(f"Send failed: {e}")


def _try_signal_existing_app(view: str | None = None) -> bool:
    """If PC Helper is already running, asks it to open/raise its main window instead of restarting."""
    try:
        info = json.loads(IPC_INFO_PATH.read_text(encoding="utf-8"))
        port = int(info["port"])
        key = str(info["key"])
    except Exception:
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5) as sock:
            sock.settimeout(2.5)
            payload = {"key": key, "action": "open_app"}
            if view:
                payload["view"] = view
            sock.sendall(json.dumps(payload).encode("utf-8") + b"\n")
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = sock.recv(1024)
                if not chunk:
                    break
                buf += chunk
        resp = json.loads(buf.decode("utf-8", errors="replace")) if buf else {}
        return bool(resp.get("ok"))
    except Exception:
        return False


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--viewer" in args:
        from mobile_viewer import main as viewer_main
        viewer_main()
    elif "--send" in args:
        idx = args.index("--send")
        send_paths = [a for a in args[idx + 1 :] if not a.startswith("--")]
        _cli_send_files(send_paths)
    else:
        restart_flag = "--restart" in args
        tray_flag = ("--tray" in args) or ("--minimized" in args)
        if not restart_flag and not tray_flag and _try_signal_existing_app():
            sys.exit(0)
        should_replace = restart_flag or (
            getattr(sys, "frozen", False) and "--no-replace" not in args and not tray_flag
        )
        asyncio.run(main(replace_existing=should_replace, start_in_tray=tray_flag))
