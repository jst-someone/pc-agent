import ctypes
import logging
import os
import socket
import subprocess
import threading
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

log = logging.getLogger("tray")


def _make_icon(color):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((6, 6, 58, 58), fill=color)
    return img


def _local_ips() -> list[str]:
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127."):
                ips.append(primary)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


class TrayIcon:
    """
    Gray = idle, green = phone connected. Menu: show connection info & pairing PIN,
    configure Internet Relay URL, revoke all paired phones, open received-files
    folder, and Quit.
    """

    def __init__(
        self,
        on_quit,
        get_pin,
        on_revoke,
        folder,
        port=8765,
        get_pc_id=None,
        get_relay_url=None,
        on_set_relay_url=None,
        get_devices=None,
        on_revoke_device=None,
    ):
        self._idle_icon = _make_icon("gray")
        self._active_icon = _make_icon("green")
        self._on_quit = on_quit
        self._get_pin = get_pin
        self._on_revoke = on_revoke
        self._folder = Path(folder)
        self._port = port
        self._get_pc_id = get_pc_id or (lambda: "")
        self._get_relay_url = get_relay_url or (lambda: "")
        self._on_set_relay_url = on_set_relay_url
        self._get_devices = get_devices or (lambda: [])
        self._on_revoke_device = on_revoke_device
        self._connected = False
        self._relay_state = "Disabled"
        self.icon = pystray.Icon(
            "RemotePCAgent",
            self._idle_icon,
            "Remote PC Agent (idle)",
            menu=pystray.Menu(
                pystray.MenuItem(
                    lambda item: f"Status: {'Phone connected' if self._connected else 'Idle'}",
                    None,
                    enabled=False,
                ),
                pystray.MenuItem(
                    lambda item: f"Internet Relay: {self._relay_state}",
                    None,
                    enabled=False,
                ),
                pystray.MenuItem("Show pairing PIN & IP", self._show_pin, default=True),
                pystray.MenuItem("Configure Internet Relay...", self._configure_relay),
                pystray.MenuItem("Open received files", self._open_folder),
                pystray.MenuItem("Manage paired phones", pystray.Menu(self._build_devices_menu)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", self._quit),
            ),
        )

    def _build_devices_menu(self):
        devices = self._get_devices()
        if not devices:
            yield pystray.MenuItem("No paired phones", None, enabled=False)
            return
        for dev in devices:
            did = dev.get("id", "")
            label = f"Revoke {dev.get('name', 'Phone')} ({dev.get('paired_at', '')})"
            if self._on_revoke_device is not None:
                yield pystray.MenuItem(label, lambda _, target=did: self._on_revoke_device(target))
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem("Revoke all paired phones", self._revoke)

    def update_menu(self):
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def set_connected(self, connected: bool):
        self._connected = connected
        try:
            self.icon.icon = self._active_icon if connected else self._idle_icon
            self.icon.title = "Remote PC Agent (session active)" if connected else "Remote PC Agent (idle)"
            self.icon.update_menu()
            if connected:
                self.icon.notify("A phone just connected to this PC")
        except Exception:
            log.exception("tray update failed")

    def set_relay_status(self, state: str):
        self._relay_state = state
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def start_in_thread(self):
        def run():
            try:
                self.icon.run()
            except Exception:
                log.exception("tray crashed")
        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        try:
            self.icon.stop()
        except Exception:
            pass

    # --- menu handlers (run on the tray thread) ---
    def _show_pin(self, icon, item):
        ips = _local_ips()
        ip_line = ", ".join(ips) if ips else "Check ipconfig"
        relay = self._get_relay_url() or "Not configured"
        pc_id = self._get_pc_id()
        text = (
            f"PC Name: {socket.gethostname()}\n"
            f"LAN IP: {ip_line} (Port {self._port})\n"
            f"PC ID: {pc_id}\n"
            f"Internet Relay: {relay} ({self._relay_state})\n\n"
            f"Pairing PIN: {self._get_pin()}\n\n"
            "Enter this PIN once in the Android app."
        )

        def box():
            try:
                ctypes.windll.user32.MessageBoxW(0, text, "Remote PC Agent", 0x40 | 0x40000)
            except Exception:
                log.info(text)

        threading.Thread(target=box, daemon=True).start()

    def _configure_relay(self, icon, item):
        if self._on_set_relay_url is None:
            return
        current = self._get_relay_url().replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$f = New-Object System.Windows.Forms.Form; "
            "$f.Text = 'Remote PC Internet Relay'; $f.Width = 440; $f.Height = 170; "
            "$f.StartPosition = 'CenterScreen'; $f.FormBorderStyle = 'FixedDialog'; $f.MaximizeBox = $false; "
            "$l = New-Object System.Windows.Forms.Label; $l.Left = 14; $l.Top = 12; $l.Width = 395; "
            "$l.Text = 'Relay WebSocket URL (e.g. wss://your-relay.onrender.com). Empty = disabled:'; "
            "$tb = New-Object System.Windows.Forms.TextBox; $tb.Left = 14; $tb.Top = 38; $tb.Width = 395; "
            f"$tb.Text = '{current}'; "
            "$ok = New-Object System.Windows.Forms.Button; $ok.Text = 'Save'; $ok.Left = 244; $ok.Top = 78; $ok.DialogResult = 'OK'; "
            "$ca = New-Object System.Windows.Forms.Button; $ca.Text = 'Cancel'; $ca.Left = 330; $ca.Top = 78; $ca.DialogResult = 'Cancel'; "
            "$f.AcceptButton = $ok; $f.CancelButton = $ca; "
            "$f.Controls.AddRange(@($l, $tb, $ok, $ca)); "
            "if ($f.ShowDialog() -eq 'OK') { Write-Output ('OK:' + $tb.Text.Trim()) }"
        )

        def prompt():
            try:
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
                    capture_output=True,
                    text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                out = res.stdout.strip()
                if res.returncode == 0 and out.startswith("OK:"):
                    self._on_set_relay_url(out[3:].strip())
            except Exception:
                log.exception("relay prompt failed")

        threading.Thread(target=prompt, daemon=True).start()

    def _open_folder(self, icon, item):
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            os.startfile(self._folder)
        except Exception:
            log.exception("cannot open folder")

    def _revoke(self, icon, item):
        self._on_revoke()

    def _quit(self, icon, item):
        self._on_quit()
