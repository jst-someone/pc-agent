import ctypes
import logging
import os
import socket
import subprocess
import threading
import urllib.parse
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

from crypto_utils import format_fingerprint, make_qr_image
from pairing import PERMISSION_PRESETS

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
        on_toggle_hosting=None,
        get_hosting_enabled=None,
        on_toggle_keep_awake=None,
        get_keep_awake=None,
        get_activity=None,
        on_set_device_perms=None,
        on_open_pairing=None,
        get_pairing_left=None,
        get_cert_fp=None,
        get_e2e_key=None,
        on_rotate_device=None,
        get_security_settings=None,
        on_update_security=None,
        on_restart=None,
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
        self._on_toggle_hosting = on_toggle_hosting
        self._get_hosting_enabled = get_hosting_enabled or (lambda: True)
        self._on_toggle_keep_awake = on_toggle_keep_awake
        self._get_keep_awake = get_keep_awake or (lambda: False)
        self._get_activity = get_activity or (lambda: [])
        self._on_set_device_perms = on_set_device_perms
        self._on_open_pairing = on_open_pairing
        self._get_pairing_left = get_pairing_left or (lambda: 0)
        self._get_cert_fp = get_cert_fp or (lambda: "")
        self._get_e2e_key = get_e2e_key or (lambda: "")
        self._on_rotate_device = on_rotate_device
        self._get_security_settings = get_security_settings or (lambda: {})
        self._on_update_security = on_update_security
        self._on_restart = on_restart
        self._connected = False
        self._relay_state = "Disabled"
        self.icon = pystray.Icon(
            "RemotePCAgent",
            self._idle_icon,
            "Remote PC Agent (idle)",
            menu=pystray.Menu(
                pystray.MenuItem(
                    lambda item: f"Status: {'Phone connected' if self._connected else ('Paused' if not self._get_hosting_enabled() else 'Idle')}",
                    None,
                    enabled=False,
                ),
                pystray.MenuItem(
                    lambda item: f"Internet Relay: {self._relay_state}",
                    None,
                    enabled=False,
                ),
                pystray.MenuItem("Show pairing PIN & IP", self._show_pin, default=True),
                pystray.MenuItem(
                    lambda item: (
                        f"Pairing Mode (Open: {self._get_pairing_left()}s)"
                        if self._get_pairing_left() > 0
                        else "Open Pairing Mode (2 min)"
                    ),
                    self._open_pairing_mode,
                    visible=lambda item: self._on_open_pairing is not None,
                ),
                pystray.MenuItem("Control Mobile / Remote Device...", self._open_viewer),
                pystray.MenuItem(
                    lambda item: "Pause Hosting" if self._get_hosting_enabled() else "Resume Hosting",
                    self._toggle_hosting,
                    visible=lambda item: self._on_toggle_hosting is not None,
                ),
                pystray.MenuItem(
                    lambda item: f"Keep PC Awake: {'ON' if self._get_keep_awake() else 'OFF'}",
                    self._toggle_keep_awake,
                    visible=lambda item: self._on_toggle_keep_awake is not None,
                ),
                pystray.MenuItem("Configure Internet Relay...", self._configure_relay),
                pystray.MenuItem("Security & File Access", pystray.Menu(self._build_security_menu)),
                pystray.MenuItem("Open received files", self._open_folder),
                pystray.MenuItem("View Activity Log", self._show_activity),
                pystray.MenuItem("Manage paired phones", pystray.Menu(self._build_devices_menu)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    "Restart Agent",
                    self._restart,
                    visible=lambda item: self._on_restart is not None,
                ),
                pystray.MenuItem("Quit", self._quit),
            ),
        )

    def _sec(self) -> dict:
        try:
            return self._get_security_settings() or {}
        except Exception:
            return {}

    def _build_security_menu(self):
        sec = self._sec()
        req_app = bool(sec.get("require_approval", True))
        def_preset = sec.get("default_preset", "standard")
        def_exp = int(sec.get("default_expiry_days", 0) or 0)
        ro = bool(sec.get("file_read_only", False))
        folders = sec.get("allowed_folders") or []

        yield pystray.MenuItem(
            "Require PC Approval on Pair",
            lambda _: self._on_update_security and self._on_update_security(require_approval=not self._sec().get("require_approval", True)),
            checked=lambda _: bool(self._sec().get("require_approval", True)),
        )

        def _preset_menu():
            for key, title in (("view_only", "View only"), ("standard", "Standard (Recommended)"), ("full", "Full (incl. Terminal)")):
                yield pystray.MenuItem(
                    title,
                    lambda _, k=key: self._on_update_security and self._on_update_security(default_preset=k),
                    checked=lambda _, k=key: self._sec().get("default_preset", "standard") == k,
                )

        yield pystray.MenuItem(f"Default Pairing Preset ({def_preset})", pystray.Menu(_preset_menu))

        def _expiry_menu():
            for days, title in ((0, "Never"), (7, "7 days"), (30, "30 days"), (90, "90 days")):
                yield pystray.MenuItem(
                    title,
                    lambda _, d=days: self._on_update_security and self._on_update_security(default_expiry_days=d),
                    checked=lambda _, d=days: int(self._sec().get("default_expiry_days", 0) or 0) == d,
                )

        exp_txt = "Never" if def_exp == 0 else f"{def_exp}d"
        yield pystray.MenuItem(f"Default Token Expiry ({exp_txt})", pystray.Menu(_expiry_menu))
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem(
            "Files: Read-Only Mode",
            lambda _: self._on_update_security and self._on_update_security(file_read_only=not self._sec().get("file_read_only", False)),
            checked=lambda _: bool(self._sec().get("file_read_only", False)),
        )
        folder_lbl = f"Files: Allowed Folders ({len(folders)} set)" if folders else "Files: Allowed Folders (All drives)"
        yield pystray.MenuItem(folder_lbl, self._configure_allowed_folders)

    def _configure_allowed_folders(self, icon, item):
        if self._on_update_security is None:
            return

        def dlg():
            try:
                import tkinter as tk
                from tkinter import filedialog

                root = tk.Tk()
                root.title("Allowed Folders for Remote File Access")
                root.configure(bg="#0F172A")
                row = tk.Frame(root, bg="#0F172A")
                row.pack(side="bottom", fill="x", padx=14, pady=12)
                tk.Label(
                    root,
                    text="Restrict phone file browser & uploads to these folders.\nLeave empty to allow all drives:",
                    bg="#0F172A", fg="#CBD5E1", justify="left", font=("Segoe UI", 9),
                ).pack(anchor="w", padx=14, pady=(12, 8))

                lb = tk.Listbox(root, bg="#1E293B", fg="#F8FAFC", selectbackground="#2563EB", height=8)
                lb.pack(fill="both", expand=True, padx=14)
                for p in (self._sec().get("allowed_folders") or []):
                    lb.insert(tk.END, p)

                def _add():
                    chosen = filedialog.askdirectory(parent=root, title="Choose Allowed Folder")
                    if chosen and chosen not in lb.get(0, tk.END):
                        lb.insert(tk.END, chosen)

                def _remove():
                    sel = list(lb.curselection())
                    for i in reversed(sel):
                        lb.delete(i)

                def _clear():
                    lb.delete(0, tk.END)

                def _save():
                    self._on_update_security(allowed_folders=list(lb.get(0, tk.END)))
                    root.destroy()

                tk.Button(row, text="+ Add Folder", command=_add, bg="#2563EB", fg="white", relief="flat", padx=10, pady=4).pack(side="left")
                tk.Button(row, text="Remove", command=_remove, bg="#334155", fg="white", relief="flat", padx=10, pady=4).pack(side="left", padx=6)
                tk.Button(row, text="Allow All", command=_clear, bg="#334155", fg="#FBBF24", relief="flat", padx=10, pady=4).pack(side="left")
                tk.Button(row, text="Save", command=_save, bg="#16A34A", fg="white", relief="flat", padx=14, pady=4).pack(side="right")
                root.mainloop()
            except Exception:
                log.exception("allowed folders dialog failed")

        threading.Thread(target=dlg, daemon=True).start()

    def _build_devices_menu(self):
        devices = self._get_devices()
        if not devices:
            yield pystray.MenuItem("No paired phones", None, enabled=False)
            return
        for dev in devices:
            did = dev.get("id", "")
            mode_tag = dev.get("preset", "Standard")
            last_seen = dev.get("last_seen") or dev.get("paired_at") or ""
            exp_lbl = dev.get("expires_label", "Never")
            label = f"{dev.get('name', 'Phone')} (last: {last_seen}, exp: {exp_lbl}) [{mode_tag}]"
            if self._on_set_device_perms is not None:
                def _make_dev_submenu(target_id=did):
                    yield pystray.MenuItem(
                        "Preset: View-Only",
                        lambda _, tid=target_id: self._on_set_device_perms(tid, dict(PERMISSION_PRESETS["view_only"])),
                    )
                    yield pystray.MenuItem(
                        "Preset: Standard (No Terminal)",
                        lambda _, tid=target_id: self._on_set_device_perms(tid, dict(PERMISSION_PRESETS["standard"])),
                    )
                    yield pystray.MenuItem(
                        "Preset: Full (incl. Terminal)",
                        lambda _, tid=target_id: self._on_set_device_perms(tid, dict(PERMISSION_PRESETS["full"])),
                    )
                    if self._on_revoke_device is not None:
                        yield pystray.Menu.SEPARATOR
                        yield pystray.MenuItem("Revoke Device", lambda _, tid=target_id: self._on_revoke_device(tid))

                yield pystray.MenuItem(label, pystray.Menu(_make_dev_submenu))
            elif self._on_revoke_device is not None:
                yield pystray.MenuItem(f"Revoke {label}", lambda _, target=did: self._on_revoke_device(target))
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
    def _open_pairing_mode(self, icon, item):
        self._show_pin(icon, item)

    def _build_pair_uri(self, primary_ip: str | None) -> str:
        params: list[tuple[str, str]] = []
        if primary_ip:
            params.append(("h", f"{primary_ip}:{self._port}"))
        pc_id = self._get_pc_id()
        if pc_id:
            params.append(("id", pc_id))
        pin = self._get_pin()
        if pin:
            params.append(("p", pin))
        fp = (self._get_cert_fp() or "").strip().lower()
        if fp:
            params.append(("fp", fp))
        relay = (self._get_relay_url() or "").strip()
        if relay:
            params.append(("r", relay))
        return "rpc://pair?" + urllib.parse.urlencode(params)

    def _show_pin(self, icon, item):
        if self._on_open_pairing is not None:
            self._on_open_pairing()
        ips = _local_ips()
        ip_line = ", ".join(ips) if ips else "Check ipconfig"
        relay = self._get_relay_url() or "Not configured"
        pc_id = self._get_pc_id()
        fp = (self._get_cert_fp() or "").strip()
        fp_line = format_fingerprint(fp)[:47] + ("..." if len(fp) > 32 else "") if fp else "Disabled (ws://)"
        pin = self._get_pin()
        left = self._get_pairing_left()
        window_note = f"Valid for {left}s" if left > 0 else "Always ready"
        pair_uri = self._build_pair_uri(ips[0] if ips else None)
        text = (
            f"PC Name: {socket.gethostname()}\n"
            f"LAN IP: {ip_line} (Port {self._port})\n"
            f"TLS Cert SHA-256: {fp_line}\n"
            f"PC ID: {pc_id}\n"
            f"Internet Relay: {relay} ({self._relay_state})\n\n"
            f"Pairing PIN: {pin} ({window_note})"
        )

        def box():
            try:
                import tkinter as tk
                from PIL import ImageTk

                root = tk.Tk()
                root.title("Pair Mobile Device — PC Helper")
                root.configure(bg="#0F172A")
                root.resizable(False, False)
                try:
                    root.attributes("-topmost", True)
                except Exception:
                    pass

                tk.Label(
                    root,
                    text=f"PIN: {pin}",
                    bg="#0F172A",
                    fg="#38BDF8",
                    font=("Consolas", 22, "bold"),
                ).pack(pady=(14, 2))
                tk.Label(
                    root,
                    text=text,
                    bg="#0F172A",
                    fg="#E2E8F0",
                    justify="left",
                    font=("Segoe UI", 9),
                ).pack(padx=18, pady=(0, 10))

                qr_img = make_qr_image(pair_uri, box_size=5, border=3)
                if qr_img is not None:
                    tk_img = ImageTk.PhotoImage(qr_img)
                    lbl = tk.Label(root, image=tk_img, bg="white", bd=4, relief="flat")
                    lbl.image = tk_img
                    lbl.pack(pady=(0, 8))
                    tk.Label(
                        root,
                        text="Scan QR with Phone Camera or paste link in PC Helper",
                        bg="#0F172A",
                        fg="#94A3B8",
                        font=("Segoe UI", 8),
                    ).pack(pady=(0, 8))

                btn_row = tk.Frame(root, bg="#0F172A")
                btn_row.pack(fill="x", padx=18, pady=(0, 14))
                copied_var = tk.StringVar(value="Copy Pairing Link")

                def _copy():
                    root.clipboard_clear()
                    root.clipboard_append(pair_uri)
                    copied_var.set("Copied ✓")
                    root.after(1800, lambda: copied_var.set("Copy Pairing Link"))

                tk.Button(
                    btn_row,
                    textvariable=copied_var,
                    command=_copy,
                    bg="#2563EB",
                    fg="white",
                    relief="flat",
                    padx=12,
                    pady=5,
                ).pack(side="left")
                tk.Button(
                    btn_row,
                    text="Close",
                    command=root.destroy,
                    bg="#334155",
                    fg="white",
                    relief="flat",
                    padx=14,
                    pady=5,
                ).pack(side="right")

                root.mainloop()
            except Exception:
                try:
                    ctypes.windll.user32.MessageBoxW(0, text + f"\n\nLink: {pair_uri}", "Remote PC Agent", 0x40 | 0x40000)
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

    def _open_viewer(self, icon, item):
        try:
            import sys
            if getattr(sys, "frozen", False):
                subprocess.Popen(
                    [sys.executable, "--viewer"],
                    cwd=str(Path(sys.executable).resolve().parent),
                )
            else:
                viewer_path = Path(__file__).resolve().with_name("mobile_viewer.py")
                exe = sys.executable
                subprocess.Popen(
                    [exe, str(viewer_path)],
                    cwd=str(viewer_path.parent),
                )
        except Exception:
            log.exception("cannot open mobile viewer")

    def _open_folder(self, icon, item):
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            os.startfile(self._folder)
        except Exception:
            log.exception("cannot open folder")

    def _toggle_hosting(self, icon, item):
        if self._on_toggle_hosting is not None:
            self._on_toggle_hosting()

    def _toggle_keep_awake(self, icon, item):
        if self._on_toggle_keep_awake is not None:
            self._on_toggle_keep_awake()

    def _show_activity(self, icon, item):
        items = self._get_activity() or []
        lines = [f"[{x.get('ts', '')}] {x.get('kind', '')}: {x.get('detail', '')}" for x in items[:18]]
        text = "\n".join(lines) if lines else "No activity recorded yet."

        def box():
            try:
                ctypes.windll.user32.MessageBoxW(0, text, "Remote PC Activity Log", 0x40 | 0x40000)
            except Exception:
                log.info(text)

        threading.Thread(target=box, daemon=True).start()

    def _revoke(self, icon, item):
        self._on_revoke()

    def _restart(self, icon, item):
        if self._on_restart is not None:
            self._on_restart()

    def _quit(self, icon, item):
        self._on_quit()
