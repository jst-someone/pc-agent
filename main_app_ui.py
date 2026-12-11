"""
Main PC Helper Windows Desktop Application.

Provides a Windows 11 Fluent-inspired workspace with left NavigationView sidebar:
- Smart routing on open: shows Pairing & Connection Details when no device is paired,
  or the Main Dashboard when paired.
- Always keeps a prominent button to reopen Pairing & Connection Details.
- Embeds the mobile-styled Phone Link screens (Phone, Messages, Calls, Photos),
  plus Devices & Security, Activity Log, and Settings.
- Closing the window hides it to the system tray; clicking the tray icon or
  re-launching the app raises it again.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import urllib.parse
from pathlib import Path

from crypto_utils import format_fingerprint, make_qr_image
from pairing import PERMISSION_PRESETS
from phone_link import hub
from phone_link_ui import PhoneLinkViews
import win_ui as ui

log = logging.getLogger("main_app_ui")

_lock = threading.Lock()
_thread_started = False
_open_requested = threading.Event()
_quit_requested = threading.Event()
_pending_view: str | None = None
_active_controller = None
_dirty_events: set[str] = set()
_dirty_lock = threading.Lock()


def open_window(controller, target_view: str | None = None) -> bool:
    """Opens or raises the main PC Helper Windows app."""
    global _thread_started, _active_controller, _pending_view
    try:
        import tkinter  # noqa: F401
    except Exception:
        log.warning("tkinter unavailable; cannot open PC Helper window")
        return False

    with _lock:
        _active_controller = controller
        _pending_view = target_view
        _open_requested.set()
        if _thread_started:
            return True
        _thread_started = True

    threading.Thread(
        target=_run_ui_thread,
        args=(controller, target_view),
        daemon=True,
        name="pc-helper-app-ui",
    ).start()
    return True


def notify_event(event: str):
    """Notifies the open app window to refresh relevant state."""
    with _dirty_lock:
        _dirty_events.add(event)


def close_window():
    """Requests clean shutdown of the UI thread when quitting the agent."""
    _quit_requested.set()


def _run_ui_thread(controller, initial_view: str | None):
    global _thread_started
    try:
        RemotePCAppWindow(controller, initial_view=initial_view).run()
    except Exception:
        log.exception("Main PC Helper window crashed")
    finally:
        with _lock:
            _thread_started = False


def _is_startup_task_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        res = subprocess.run(
            ["schtasks", "/Query", "/TN", "RemotePCAgent"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return res.returncode == 0
    except Exception:
        return False


def _set_startup_task(enabled: bool) -> bool:
    if sys.platform != "win32":
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if not enabled:
        try:
            subprocess.run(["schtasks", "/Delete", "/TN", "RemotePCAgent", "/F"], capture_output=True, timeout=5, creationflags=flags)
            return True
        except Exception:
            return False

    if getattr(sys, "frozen", False):
        exe = str(Path(sys.executable).resolve())
        tr = f'"{exe}" --tray --no-replace'
    else:
        py = Path(sys.executable).resolve()
        pyw = py.with_name("pythonw.exe")
        runner = str(pyw if pyw.is_file() else py)
        agent_py = str(Path(__file__).resolve().with_name("agent.py"))
        tr = f'"{runner}" "{agent_py}" --tray --no-replace'
    try:
        res = subprocess.run(
            ["schtasks", "/Create", "/TN", "RemotePCAgent", "/SC", "ONLOGON", "/TR", tr, "/F"],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=flags,
        )
        return res.returncode == 0
    except Exception:
        return False


class RemotePCAppWindow:
    def __init__(self, controller, initial_view: str | None = None):
        import tkinter as tk
        from tkinter import ttk

        ui.enable_dpi_awareness()
        self.tk, self.ttk = tk, ttk
        self.ctrl = controller
        self.active_view = initial_view or self._default_view_for_state()
        self._was_paired = bool(self.ctrl.is_paired())
        self._visible = True
        self._poll_id = None
        self._toast_id = None
        self._qr_tk = None
        self._logo_tk = None
        self._pin_timer_sec = 0
        self._sidebar_compact: bool | None = None
        self._hdr_compact: bool | None = None
        self._dash_cols_mode: int | None = None
        self._dash_hero_stacked: bool | None = None
        self._pair_stacked: bool | None = None
        self._dev_narrow: bool | None = None
        self._set_narrow: bool | None = None

        self.root = tk.Tk()
        self.root.title("PC Helper")
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        init_w = min(1140, max(760, int(sw * 0.80)))
        init_h = min(740, max(540, int(sh * 0.82)))
        pos_x = max(0, (sw - init_w) // 2)
        pos_y = max(0, (sh - init_h) // 2)
        self.root.geometry(f"{init_w}x{init_h}+{pos_x}+{pos_y}")
        self.root.minsize(640, 480)
        self.root.configure(bg=ui.BG)
        ui.apply_window_icon(self.root)
        ui.style_ttk(self.root)

        self._build()
        hub.add_listener(self._on_hub_event)
        self.root.protocol("WM_DELETE_WINDOW", self._hide_to_tray)
        self.root.bind("<Configure>", self._on_root_configure)

        self._switch_view(self.active_view)
        self._refresh_all()
        self._apply_responsive_shell(init_w, init_h)
        if hub.connected:
            hub.refresh_status()
        self._poll_id = self.root.after(250, self._poll)

    def _default_view_for_state(self) -> str:
        return "dashboard" if self.ctrl.is_paired() else "pairing"

    def run(self):
        self.root.mainloop()

    def _on_hub_event(self, event: str):
        notify_event(f"hub:{event}")

    def _hide_to_tray(self):
        self._visible = False
        self.root.withdraw()

    def destroy(self):
        hub.remove_listener(self._on_hub_event)
        for aid in (self._poll_id, self._toast_id):
            if aid is not None:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
        self._poll_id = None
        self._toast_id = None
        self.root.destroy()

    def _show_from_tray(self, target_view: str | None = None):
        self._visible = True
        view = target_view or self._default_view_for_state()
        self._switch_view(view)
        self._refresh_all()
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _poll(self):
        global _pending_view
        if _quit_requested.is_set():
            self.destroy()
            return

        if _open_requested.is_set():
            _open_requested.clear()
            with _lock:
                tv = _pending_view
                _pending_view = None
            self._show_from_tray(tv)

        with _dirty_lock:
            events = list(_dirty_events)
            _dirty_events.clear()

        hub_evs = [e[4:] for e in events if e.startswith("hub:")]
        agent_evs = [e for e in events if not e.startswith("hub:")]

        for he in hub_evs:
            self.phone_views.apply_event(he)

        if agent_evs or hub_evs:
            now_paired = bool(self.ctrl.is_paired())
            if not self._was_paired and now_paired and self.active_view == "pairing":
                self._was_paired = True
                self._switch_view("dashboard")
                self._show_toast("Device paired successfully! Welcome to PC Helper.", ui.GOOD)
            else:
                self._was_paired = now_paired
            self._refresh_all()

        # Refresh pairing countdown label while on pairing view
        if self._visible and self.active_view == "pairing":
            self._refresh_pairing_countdown()

        self._poll_id = self.root.after(250, self._poll)

    def _show_toast(self, text: str, color: str = ui.MUTED):
        self.toast.configure(text=text, fg=color)
        if self._toast_id is not None:
            try:
                self.root.after_cancel(self._toast_id)
            except Exception:
                pass
        if text:
            self._toast_id = self.root.after(5000, lambda: self.toast.configure(text=""))

    # ------------------------------------------------------------------ layout chrome

    def _label(self, parent, text="", fg=ui.FG, size=10, bold=False, bg=ui.BG, **kw):
        return self.tk.Label(parent, text=text, fg=fg, bg=bg, font=("Segoe UI", size, "bold" if bold else "normal"), anchor="w", **kw)

    def _build(self):
        tk = self.tk

        shell = tk.Frame(self.root, bg=ui.BG)
        shell.pack(fill="both", expand=True)

        # Left NavigationView Sidebar
        self.sidebar = tk.Frame(shell, bg=ui.SURFACE, width=236)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        tk.Frame(shell, bg=ui.BORDER, width=1).pack(side="left", fill="y")

        # Brand block
        brand = tk.Frame(self.sidebar, bg=ui.SURFACE, padx=14, pady=14)
        brand.pack(fill="x")
        self._brand_frame = brand
        self._logo_lbl = tk.Label(brand, bg=ui.SURFACE)
        self._logo_lbl.pack(side="left", padx=(0, 10))
        self._load_brand_logo(self._logo_lbl)
        b_txt = tk.Frame(brand, bg=ui.SURFACE)
        b_txt.pack(side="left", fill="x")
        self._brand_txt = b_txt
        self._label(b_txt, "PC Helper", size=13, bold=True, bg=ui.SURFACE).pack(anchor="w")
        self._label(b_txt, "Windows Software", size=8, fg=ui.MUTED, bg=ui.SURFACE).pack(anchor="w")

        # Live Status Pill inside sidebar
        self.side_status_card = tk.Frame(
            self.sidebar, bg=ui.CARD, padx=10, pady=9, highlightbackground=ui.BORDER, highlightthickness=1
        )
        self.side_status_card.pack(fill="x", padx=12, pady=(0, 12))
        self.side_status_dot = self._label(self.side_status_card, "○  Idle", size=10, bold=True, fg=ui.MUTED, bg=ui.CARD)
        self.side_status_dot.pack(fill="x")
        self.side_status_sub = self._label(self.side_status_card, "Waiting for device", size=8, fg=ui.MUTED, bg=ui.CARD)
        self.side_status_sub.pack(fill="x", pady=(2, 0))

        # Sidebar Nav Items
        self._nav_items: dict[str, tuple[tk.Frame, tk.Frame, tk.Button]] = {}
        nav_top = tk.Frame(self.sidebar, bg=ui.SURFACE)
        nav_top.pack(fill="both", expand=True, padx=10)

        self._nav_defs = [
            ("dashboard", "🏠", "Dashboard"),
            ("phone", "📱", "Phone"),
            ("messages", "💬", "Messages"),
            ("calls", "📞", "Calls"),
            ("photos", "🖼️", "Photos"),
            ("devices", "🛡️", "Devices & Security"),
            ("activity", "📜", "Activity Log"),
        ]
        for key, icon, title in self._nav_defs:
            self._add_nav_item(nav_top, key, icon, title)

        # Sidebar Footer (always pinned at bottom!)
        tk.Frame(self.sidebar, bg=ui.BORDER, height=1).pack(fill="x", padx=14, pady=(6, 8))
        nav_foot = tk.Frame(self.sidebar, bg=ui.SURFACE)
        nav_foot.pack(fill="x", padx=10, pady=(0, 12))
        self._add_nav_item(nav_foot, "pairing", "🔗", "Pair / Connection Details")
        self._add_nav_item(nav_foot, "settings", "⚙️", "Settings")

        # Right Main Content Area
        right = tk.Frame(shell, bg=ui.BG)
        right.pack(side="left", fill="both", expand=True)

        # Top Header Bar
        hdr = tk.Frame(right, bg=ui.SURFACE, padx=16, pady=10)
        hdr.pack(fill="x")
        self._hdr_frame = hdr
        tk.Frame(right, bg=ui.BORDER, height=1).pack(fill="x")

        hdr_l = tk.Frame(hdr, bg=ui.SURFACE)
        hdr_l.pack(side="left", fill="x", expand=True)
        self.page_title = self._label(hdr_l, "Dashboard", size=15, bold=True, bg=ui.SURFACE)
        self.page_title.pack(anchor="w")
        self.page_sub = self._label(hdr_l, "", size=9, fg=ui.MUTED, bg=ui.SURFACE)
        self.page_sub.pack(anchor="w")

        hdr_r = tk.Frame(hdr, bg=ui.SURFACE)
        hdr_r.pack(side="right")
        self.hdr_pair_btn = ui.flat_btn(
            hdr_r,
            "🔗 Connection Details",
            lambda: self._switch_view("pairing"),
            bg=ui.CARD,
            padx=12,
            pady=6,
            size=9,
            bold=True,
        )
        self.hdr_pair_btn.pack(side="left", padx=(0, 8))
        self.hdr_send_btn = ui.flat_btn(
            hdr_r,
            "📤 Send File",
            self._on_send_files,
            bg=ui.CARD,
            fg="#34D399",
            padx=12,
            pady=6,
            size=9,
        )
        self.hdr_send_btn.pack(side="left", padx=(0, 8))
        self.hdr_screen_btn = ui.flat_btn(
            hdr_r,
            "📺 Remote Screen",
            self._on_open_viewer,
            bg=ui.PRIMARY,
            padx=12,
            pady=6,
            size=9,
            bold=True,
        )
        self.hdr_screen_btn.pack(side="left")

        # View Host
        self.view_host = tk.Frame(right, bg=ui.BG)
        self.view_host.pack(fill="both", expand=True, padx=14, pady=(10, 4))

        self.views: dict[str, tk.Frame] = {}
        for k in ("dashboard", "pairing", "phone", "messages", "calls", "photos", "devices", "activity", "settings"):
            self.views[k] = tk.Frame(self.view_host, bg=ui.BG)

        self._build_dashboard()
        self._build_pairing()
        self.phone_views = PhoneLinkViews(
            self.root,
            self.views["phone"],
            self.views["messages"],
            self.views["calls"],
            self.views["photos"],
            received_folder=self.ctrl.get_downloads_dir(),
            on_toast=self._show_toast,
            on_select_tab=self._switch_view,
            on_status_changed=self._refresh_sidebar_badges,
        )
        self._build_devices()
        self._build_activity()
        self._build_settings()

        # Bottom Toast Strip
        self.toast = self._label(right, "", size=9, fg=ui.MUTED, bg=ui.BG)
        self.toast.pack(fill="x", padx=20, pady=(0, 8))

    def _load_brand_logo(self, target_lbl):
        try:
            from PIL import Image, ImageTk

            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
            p = base / "app_logo.png"
            if p.exists():
                im = Image.open(p).convert("RGBA").resize((34, 34), Image.Resampling.LANCZOS)
                self._logo_tk = ImageTk.PhotoImage(im)
                target_lbl.configure(image=self._logo_tk)
                return
        except Exception:
            pass
        target_lbl.configure(text="📱", bg=ui.PRIMARY, fg=ui.FG, font=("Segoe UI", 12, "bold"), padx=6, pady=3)

    def _add_nav_item(self, parent, key: str, icon: str, title: str):
        tk = self.tk
        row = tk.Frame(parent, bg=ui.SURFACE)
        row.pack(fill="x", pady=2)
        bar = tk.Frame(row, bg=ui.SURFACE, width=4)
        bar.pack(side="left", fill="y", pady=6)
        btn = tk.Button(
            row,
            text=f"  {icon}   {title}",
            command=lambda k=key: self._switch_view(k),
            bg=ui.SURFACE,
            fg=ui.MUTED,
            activebackground=ui.CARD,
            activeforeground=ui.FG,
            relief="flat",
            bd=0,
            highlightthickness=0,
            anchor="w",
            font=("Segoe UI", 10, "bold"),
            padx=8,
            pady=8,
            cursor="hand2",
        )
        btn.pack(side="left", fill="x", expand=True)
        self._nav_items[key] = (row, bar, btn)

    def _switch_view(self, key: str):
        if key not in self.views:
            key = "dashboard"
        self.active_view = key
        for k, frame in self.views.items():
            if k == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()

        titles = {
            "dashboard": ("Dashboard", "Overview, quick actions, and paired device controls"),
            "pairing": ("Pair & Connection Details", "PIN, QR code, LAN IP, and Internet Relay info"),
            "phone": ("Phone Status", "Live battery, network, Ring My Phone, and Do Not Disturb"),
            "messages": ("Messages", "Read and reply to SMS conversations like on mobile"),
            "calls": ("Calls", "Recent calls, incoming call alerts, and mobile keypad"),
            "photos": ("Photos", "Browse phone gallery and save full photos to this PC"),
            "devices": ("Devices & Security", "Paired phones, permission presets, and folder limits"),
            "activity": ("Activity Log", "Recent connection, transfer, and control events"),
            "settings": ("Settings", "Internet Relay, Windows startup, context menu, and agent controls"),
        }
        t, sub = titles.get(key, ("PC Helper", ""))
        self.page_title.configure(text=t)
        self.page_sub.configure(text=sub)
        self._refresh_sidebar_badges()

        if key in ("phone", "messages", "calls", "photos"):
            self.phone_views.ensure_tab_loaded(key)
        elif key == "pairing":
            self._refresh_pairing()
        elif key == "devices":
            self._refresh_devices()
        elif key == "activity":
            self._refresh_activity()
        elif key == "settings":
            self._refresh_settings()

    def _on_root_configure(self, event):
        if event.widget is self.root:
            self._apply_responsive_shell(event.width, event.height)

    def _apply_responsive_shell(self, width: int, height: int):
        if width < 100 or height < 100:
            return
        compact_side = width < 880
        if compact_side != self._sidebar_compact:
            self._sidebar_compact = compact_side
            self.sidebar.configure(width=68 if compact_side else 236)
            if compact_side:
                self._brand_txt.pack_forget()
                self._logo_lbl.pack_configure(padx=(4, 0))
                self.side_status_sub.pack_forget()
                self.side_status_dot.configure(anchor="center")
                self.side_status_card.configure(padx=6, pady=6)
            else:
                self._logo_lbl.pack_configure(padx=(0, 10))
                self._brand_txt.pack(side="left", fill="x")
                self.side_status_card.configure(padx=10, pady=9)
                self.side_status_dot.configure(anchor="w")
                self.side_status_sub.pack(fill="x", pady=(2, 0))
            self._refresh_sidebar_badges()
            self._refresh_status_pill()

        compact_hdr = width < 780
        if compact_hdr != self._hdr_compact:
            self._hdr_compact = compact_hdr
            if compact_hdr:
                self.hdr_pair_btn.configure(text="🔗 Pair", padx=9)
                self.hdr_send_btn.configure(text="📤 Send", padx=9)
                self.hdr_screen_btn.configure(text="📺 Screen", padx=9)
                self._hdr_frame.configure(padx=12, pady=8)
                self.view_host.pack_configure(padx=10, pady=(8, 2))
            else:
                self.hdr_pair_btn.configure(text="🔗 Connection Details", padx=12)
                self.hdr_send_btn.configure(text="📤 Send File", padx=12)
                self.hdr_screen_btn.configure(text="📺 Remote Screen", padx=12)
                self._hdr_frame.configure(padx=16, pady=10)
                self.view_host.pack_configure(padx=14, pady=(10, 4))

        if height < 560:
            self.page_sub.pack_forget()
        elif not self.page_sub.winfo_ismapped():
            self.page_sub.pack(anchor="w")

    def _refresh_status_pill(self):
        connected = bool(self.ctrl.is_connected())
        names = self.ctrl.get_connected_names()
        info = self.ctrl.get_pairing_info()
        compact = bool(self._sidebar_compact)
        if connected:
            who = ", ".join(names) if names else "Phone"
            self.side_status_dot.configure(text="●" if compact else "●  Session on", fg=ui.GOOD)
            self.side_status_sub.configure(text=who)
        else:
            self.side_status_dot.configure(text="○" if compact else "○  Idle", fg=ui.MUTED)
            self.side_status_sub.configure(text=f"Relay: {info.get('relay_state', 'Disabled')}")

    def _refresh_sidebar_badges(self):
        unread = sum(int(t.get("unread", 0) or 0) for t in hub.threads)
        call_st = (hub.call_state or {}).get("state", "idle")
        compact = bool(self._sidebar_compact)
        base_labels = {
            "dashboard": ("🏠", "Dashboard"),
            "phone": ("📱", "Phone"),
            "messages": ("💬", f"Messages ({unread})" if unread > 0 else "Messages"),
            "calls": ("📲" if call_st == "ringing" else "📞", "Calls • Incoming!" if call_st == "ringing" else ("Calls • On Call" if call_st == "offhook" else "Calls")),
            "photos": ("🖼️", "Photos"),
            "devices": ("🛡️", "Devices & Security"),
            "activity": ("📜", "Activity Log"),
            "pairing": ("🔗", "Pair / Connection Details"),
            "settings": ("⚙️", "Settings"),
        }
        for key, (row, bar, btn) in self._nav_items.items():
            icon, txt = base_labels[key]
            if compact:
                short_txt = f"{icon}{min(99, unread)}" if (key == "messages" and unread > 0) else icon
                btn.configure(text=short_txt, anchor="center", padx=2)
            else:
                btn.configure(text=f"  {icon}   {txt}", anchor="w", padx=8)
            active = key == self.active_view
            if key == "calls" and call_st == "ringing" and not active:
                row.configure(bg=ui.GOOD_BG)
                bar.configure(bg=ui.GOOD)
                btn.configure(bg=ui.GOOD_BG, fg=ui.GOOD)
            elif active:
                row.configure(bg=ui.CARD)
                bar.configure(bg=ui.ACCENT)
                btn.configure(bg=ui.CARD, fg=ui.FG)
            else:
                row.configure(bg=ui.SURFACE)
                bar.configure(bg=ui.SURFACE)
                btn.configure(bg=ui.SURFACE, fg=ui.MUTED)

    # ------------------------------------------------------------------ Dashboard view

    def _build_dashboard(self):
        tk = self.tk
        self._dash_scroll = ui.ScrollableFrame(self.views["dashboard"], bg=ui.BG)
        self._dash_scroll.pack(fill="both", expand=True)
        f = self._dash_scroll.inner

        # Hero Status Card
        hero = tk.Frame(f, bg=ui.CARD, padx=20, pady=16, highlightbackground=ui.BORDER, highlightthickness=1)
        hero.pack(fill="x", pady=(0, 12))
        self._dash_hero = hero

        hero_l = tk.Frame(hero, bg=ui.CARD)
        hero_l.pack(side="left", fill="both", expand=True)
        self._dash_hero_l = hero_l
        self.dash_state = self._label(hero_l, "Idle — Ready for connection", size=15, bold=True, bg=ui.CARD)
        self.dash_state.pack(fill="x")
        self.dash_sub = self._label(hero_l, "", size=10, fg=ui.MUTED, bg=ui.CARD)
        self.dash_sub.pack(fill="x", pady=(4, 0))

        hero_r = tk.Frame(hero, bg=ui.CARD)
        hero_r.pack(side="right", padx=(12, 0))
        self._dash_hero_r = hero_r
        ui.flat_btn(
            hero_r,
            "🔗  Pairing & Connection Details",
            lambda: self._switch_view("pairing"),
            bg=ui.PRIMARY,
            padx=14,
            pady=8,
            size=10,
            bold=True,
        ).pack(side="top", fill="x", pady=(0, 6))
        ui.flat_btn(
            hero_r,
            "📺  Control Mobile Screen",
            self._on_open_viewer,
            bg=ui.SURFACE,
            padx=14,
            pady=7,
            size=9,
        ).pack(side="top", fill="x")

        # Quick Actions Responsive Cards
        grid = tk.Frame(f, bg=ui.BG)
        grid.pack(fill="x", pady=(0, 12))
        self._dash_grid = grid

        self._dash_cards = [
            self._make_dash_card(grid, "💬  Messages & Calls", "View mobile texts, call log, and dialpad", lambda: self._switch_view("messages")),
            self._make_dash_card(grid, "🖼️  Phone Photos", "Browse recent photos & save to PC", lambda: self._switch_view("photos")),
            self._make_dash_card(grid, "📤  Send Files to Device", "Pick files to send immediately", self._on_send_files),
            self._make_dash_card(grid, "📁  Received Files", "Open Documents\\Remote PC folder", self._on_open_folder),
            self._make_dash_card(grid, "☀️  Keep PC Awake: OFF", "Prevent sleep during active sessions", self._on_toggle_keep_awake, hover=False),
            self._make_dash_card(grid, "🟢  Hosting: Active", "Pause or resume incoming connections", self._on_toggle_hosting, hover=False),
        ]
        self.dash_awake_card = self._dash_cards[4]
        self.dash_host_card = self._dash_cards[5]

        # Paired Devices Summary Card
        dev_box = tk.Frame(f, bg=ui.SURFACE, padx=18, pady=14, highlightbackground=ui.BORDER, highlightthickness=1)
        dev_box.pack(fill="x", pady=(0, 6))
        d_top = tk.Frame(dev_box, bg=ui.SURFACE)
        d_top.pack(fill="x", pady=(0, 8))
        self._label(d_top, "Paired Devices", size=12, bold=True, bg=ui.SURFACE).pack(side="left")
        ui.flat_btn(d_top, "+ Pair New Device", lambda: self._switch_view("pairing"), bg=ui.PRIMARY, padx=12, pady=5, size=9, bold=True).pack(side="right")
        ui.flat_btn(d_top, "Manage Security", lambda: self._switch_view("devices"), bg=ui.CARD, padx=12, pady=5, size=9).pack(side="right", padx=(0, 8))

        self.dash_dev_list = tk.Frame(dev_box, bg=ui.SURFACE)
        self.dash_dev_list.pack(fill="x")
        self._dash_scroll.canvas.bind("<Configure>", lambda e: self._relayout_dashboard(e.width), add="+")
        self._relayout_dashboard(860)

    def _make_dash_card(self, parent, title: str, sub: str, cmd, hover: bool = True):
        tk = self.tk
        card = tk.Frame(
            parent,
            bg=ui.CARD,
            padx=14,
            pady=14,
            cursor="hand2",
            highlightbackground=ui.BORDER,
            highlightthickness=1,
        )
        t_lbl = self._label(card, title, size=11, bold=True, bg=ui.CARD)
        t_lbl.pack(fill="x")
        s_lbl = self._label(card, sub, size=9, fg=ui.MUTED, bg=ui.CARD)
        s_lbl.pack(fill="x", pady=(3, 0))
        for w in (card, t_lbl, s_lbl):
            w.configure(cursor="hand2")
            w.bind("<Button-1>", lambda _e, fn=cmd: fn())
        if hover:
            ui.bind_hover_surface(card, (t_lbl, s_lbl))
        return (card, t_lbl, s_lbl)

    def _relayout_dashboard(self, width: int):
        w = max(320, int(width or 0))
        self.dash_sub.configure(wraplength=max(220, w - 310 if w >= 660 else w - 56))
        stacked_hero = w < 660
        if stacked_hero != self._dash_hero_stacked:
            self._dash_hero_stacked = stacked_hero
            self._dash_hero_l.pack_forget()
            self._dash_hero_r.pack_forget()
            if stacked_hero:
                self._dash_hero_l.pack(fill="x")
                self._dash_hero_r.pack(fill="x", pady=(12, 0))
            else:
                self._dash_hero_l.pack(side="left", fill="both", expand=True)
                self._dash_hero_r.pack(side="right", padx=(12, 0))

        cols = 3 if w >= 740 else (2 if w >= 450 else 1)
        if cols != self._dash_cols_mode:
            self._dash_cols_mode = cols
            for c_i in range(3):
                self._dash_grid.columnconfigure(c_i, weight=1 if c_i < cols else 0)
            for idx, (card, _t, s_lbl) in enumerate(self._dash_cards):
                r, col = divmod(idx, cols)
                px = (0, 0) if cols == 1 else ((0, 6) if col == 0 else ((6, 0) if col == cols - 1 else (4, 4)))
                card.grid(row=r, column=col, sticky="nsew", padx=px, pady=(0, 10))
                s_lbl.configure(wraplength=max(160, (w // cols) - 44))
        else:
            for _card, _t, s_lbl in self._dash_cards:
                s_lbl.configure(wraplength=max(160, (w // max(1, cols)) - 44))

    def _refresh_dashboard(self):
        connected = bool(self.ctrl.is_connected())
        names = self.ctrl.get_connected_names()
        devices = self.ctrl.get_devices()
        info = self.ctrl.get_pairing_info()

        if connected:
            who = ", ".join(names) if names else "Phone"
            self.dash_state.configure(text=f"Session on — {who}", fg=ui.GOOD)
            self.dash_sub.configure(
                text=f"Relay: {info['relay_state']}  •  LAN Port: {info['port']}  •  {len(devices)} paired device(s)"
            )
        else:
            self.dash_state.configure(text="Idle — Ready for connection", fg=ui.FG)
            self.dash_sub.configure(
                text=f"Relay: {info['relay_state']}  •  PC ID: {info['pc_id']}  •  {len(devices)} paired device(s)"
            )

        awake = bool(self.ctrl.get_keep_awake())
        c1, t1, _ = self.dash_awake_card
        c1.configure(bg="#1E293B" if not awake else "#172554")
        t1.configure(text=f"☀️  Keep PC Awake: {'ON' if awake else 'OFF'}", bg=c1.cget("bg"), fg=ui.ACCENT if awake else ui.FG)

        hosting = bool(self.ctrl.get_hosting_enabled())
        c2, t2, _ = self.dash_host_card
        t2.configure(
            text="🟢  Hosting: Active" if hosting else "⏸️  Hosting: Paused",
            fg=ui.GOOD if hosting else ui.WARN,
        )

        for w in self.dash_dev_list.winfo_children():
            w.destroy()
        if not devices:
            self._label(
                self.dash_dev_list,
                "No devices paired yet. Click '+ Pair New Device' to connect your phone.",
                size=10,
                fg=ui.MUTED,
                bg=ui.SURFACE,
            ).pack(anchor="w", pady=10)
        else:
            for d in devices[:4]:
                row = self.tk.Frame(self.dash_dev_list, bg=ui.CARD, padx=14, pady=10, highlightbackground=ui.BORDER, highlightthickness=1)
                row.pack(fill="x", pady=4)
                self._label(row, f"📱  {d.get('name', 'Phone')}", size=10, bold=True, bg=ui.CARD).pack(anchor="w")
                meta = f"Preset: {d.get('preset', 'Standard')}  •  Last seen: {d.get('last_seen') or d.get('paired_at') or '-'}  •  Expires: {d.get('expires_label', 'Never')}"
                self._label(row, meta, size=9, fg=ui.MUTED, bg=ui.CARD).pack(anchor="w", pady=(2, 0))

    # ------------------------------------------------------------------ Pairing & Connection Details view

    def _build_pairing(self):
        tk = self.tk
        self._pair_scroll = ui.ScrollableFrame(self.views["pairing"], bg=ui.BG)
        self._pair_scroll.pack(fill="both", expand=True)
        f = self._pair_scroll.inner

        banner = tk.Frame(f, bg=ui.CARD, padx=18, pady=12, highlightbackground=ui.BORDER, highlightthickness=1)
        banner.pack(fill="x", pady=(0, 12))
        self.pair_banner_title = self._label(banner, "Connect your Android Phone to this PC", size=13, bold=True, bg=ui.CARD)
        self.pair_banner_title.pack(fill="x")
        self.pair_banner_sub = self._label(
            banner,
            "Open PC Helper on your Android phone → Add PC → Scan the QR code or enter the PIN and LAN IP below.",
            size=9,
            fg=ui.MUTED,
            bg=ui.CARD,
        )
        self.pair_banner_sub.pack(fill="x", pady=(2, 0))

        cols = tk.Frame(f, bg=ui.BG)
        cols.pack(fill="x", expand=True)
        self._pair_cols = cols

        # Left column: PIN + Actions + Steps
        left = tk.Frame(cols, bg=ui.SURFACE, padx=18, pady=16, highlightbackground=ui.BORDER, highlightthickness=1)
        self._pair_left = left

        pin_card = tk.Frame(left, bg=ui.CARD, padx=18, pady=14, highlightbackground=ui.ACCENT, highlightthickness=1)
        pin_card.pack(fill="x", pady=(0, 12))
        self._label(pin_card, "PAIRING PIN", size=8, bold=True, fg=ui.MUTED, bg=ui.CARD).pack(anchor="center")
        self.pair_pin_lbl = tk.Label(
            pin_card, text="------", bg=ui.CARD, fg="#38BDF8", font=("Consolas", 28, "bold")
        )
        self.pair_pin_lbl.pack(pady=(2, 2))
        self.pair_win_lbl = tk.Label(pin_card, text="Always ready", bg=ui.CARD, fg=ui.GOOD, font=("Segoe UI", 9))
        self.pair_win_lbl.pack()

        btn_row = tk.Frame(left, bg=ui.SURFACE)
        btn_row.pack(fill="x", pady=(0, 14))
        ui.flat_btn(
            btn_row,
            "🔓 Open 2-Min Pairing Mode",
            self._on_open_pairing_mode,
            bg=ui.PRIMARY,
            padx=12,
            pady=7,
            size=9,
            bold=True,
        ).pack(side="left", padx=(0, 8))
        self.copy_link_var = tk.StringVar(value="📋 Copy Pairing Link")
        cbtn = ui.flat_btn(btn_row, "", self._on_copy_pair_link, bg=ui.CARD, padx=12, pady=7, size=9)
        cbtn.configure(textvariable=self.copy_link_var)
        cbtn.pack(side="left")

        self._label(left, "Connection Details", size=11, bold=True, bg=ui.SURFACE).pack(anchor="w", pady=(2, 6))
        self.pair_details_box = tk.Frame(left, bg=ui.CARD, padx=14, pady=10, highlightbackground=ui.BORDER, highlightthickness=1)
        self.pair_details_box.pack(fill="both", expand=True)
        self.pair_detail_labels: dict[str, tk.Label] = {}
        for k, title in (
            ("pc_name", "PC Name"),
            ("lan_ip", "LAN IP"),
            ("pc_id", "PC ID"),
            ("tls_fp", "TLS SHA-256"),
            ("relay", "Internet Relay"),
        ):
            r = tk.Frame(self.pair_details_box, bg=ui.CARD)
            r.pack(fill="x", pady=4)
            self._label(r, title, size=9, bold=True, fg=ui.MUTED, bg=ui.CARD, width=13).pack(side="left")
            val_lbl = self._label(r, "-", size=9, bg=ui.CARD)
            val_lbl.pack(side="left", fill="x", expand=True)
            self.pair_detail_labels[k] = val_lbl

        # Right column: QR Code Card
        right = tk.Frame(cols, bg=ui.SURFACE, width=320, padx=18, pady=16, highlightbackground=ui.BORDER, highlightthickness=1)
        self._pair_right = right

        self._label(right, "Scan QR to Pair", size=12, bold=True, bg=ui.SURFACE).pack(anchor="center", pady=(0, 8))
        qr_wrap = tk.Frame(right, bg="#FFFFFF", padx=12, pady=12)
        qr_wrap.pack(pady=(4, 10))
        self.qr_lbl = tk.Label(qr_wrap, bg="#FFFFFF", text="QR unavailable")
        self.qr_lbl.pack()
        self.pair_qr_hint = self._label(
            right,
            "Scan with your phone camera or inside PC Helper → Add PC.\nIncludes LAN IP, TLS fingerprint, Relay URL, and PIN.",
            size=9,
            fg=ui.MUTED,
            bg=ui.SURFACE,
            justify="center",
        )
        self.pair_qr_hint.pack(fill="x", pady=(4, 10))
        self.pair_goto_dash_btn = ui.flat_btn(
            right,
            "← Back to Dashboard",
            lambda: self._switch_view("dashboard"),
            bg=ui.CARD,
            padx=14,
            pady=7,
            size=9,
        )
        self.pair_goto_dash_btn.pack(side="bottom", fill="x")
        self._pair_scroll.canvas.bind("<Configure>", lambda e: self._relayout_pairing(e.width), add="+")
        self._relayout_pairing(860)

    def _relayout_pairing(self, width: int):
        w = max(320, int(width or 0))
        self.pair_banner_sub.configure(wraplength=max(240, w - 60))
        stacked = w < 720
        if stacked == self._pair_stacked:
            return
        self._pair_stacked = stacked
        self._pair_left.pack_forget()
        self._pair_right.pack_forget()
        if stacked:
            self._pair_right.pack_propagate(True)
            self._pair_left.pack(fill="x", pady=(0, 12))
            self._pair_right.pack(fill="x", pady=(0, 8))
            self.pair_qr_hint.configure(wraplength=max(240, w - 70))
        else:
            self._pair_right.configure(width=310)
            self._pair_right.pack_propagate(False)
            self._pair_left.pack(side="left", fill="both", expand=True, padx=(0, 12))
            self._pair_right.pack(side="right", fill="y")
            self.pair_qr_hint.configure(wraplength=270)

    def _build_pair_uri(self, info: dict) -> str:
        params: list[tuple[str, str]] = []
        ips = info.get("ips") or []
        if ips:
            params.append(("h", f"{ips[0]}:{info.get('port', 8765)}"))
        if info.get("pc_id"):
            params.append(("id", info["pc_id"]))
        if info.get("pin"):
            params.append(("p", info["pin"]))
        fp = (info.get("cert_fp") or "").strip().lower()
        if fp:
            params.append(("fp", fp))
        relay = (info.get("relay_url") or "").strip()
        if relay:
            params.append(("r", relay))
        return "rpc://pair?" + urllib.parse.urlencode(params)

    def _refresh_pairing_countdown(self):
        info = self.ctrl.get_pairing_info()
        left = int(info.get("pairing_left", 0) or 0)
        self.pair_pin_lbl.configure(text=info.get("pin") or "------")
        self.pair_win_lbl.configure(
            text=f"Pairing window open: {left}s remaining" if left > 0 else "Always ready to pair",
            fg=ui.GOOD if left > 0 else ui.MUTED,
        )

    def _refresh_pairing(self):
        info = self.ctrl.get_pairing_info()
        paired = bool(self.ctrl.is_paired())
        if paired:
            self.pair_banner_title.configure(text="Pair Another Device or View Connection Details")
            self.pair_goto_dash_btn.pack(side="bottom", fill="x")
        else:
            self.pair_banner_title.configure(text="No Phone Paired Yet — Let's Connect Your Device")
            self.pair_goto_dash_btn.pack_forget()

        self._refresh_pairing_countdown()
        ips = info.get("ips") or []
        ip_line = ", ".join(ips) if ips else "Check Wi-Fi / ipconfig"
        fp = (info.get("cert_fp") or "").strip()
        fp_line = (format_fingerprint(fp)[:41] + "...") if fp else "Disabled (ws://)"
        relay = info.get("relay_url") or "Not configured"
        self.pair_detail_labels["pc_name"].configure(text=info.get("pc_name") or "-")
        self.pair_detail_labels["lan_ip"].configure(text=f"{ip_line}  (Port {info.get('port', 8765)})")
        self.pair_detail_labels["pc_id"].configure(text=info.get("pc_id") or "-")
        self.pair_detail_labels["tls_fp"].configure(text=fp_line)
        self.pair_detail_labels["relay"].configure(text=f"{relay} ({info.get('relay_state', 'Disabled')})")

        pair_uri = self._build_pair_uri(info)
        self._last_pair_uri = pair_uri
        try:
            from PIL import ImageTk

            qr_img = make_qr_image(pair_uri, box_size=5, border=2)
            if qr_img is not None:
                self._qr_tk = ImageTk.PhotoImage(qr_img)
                self.qr_lbl.configure(image=self._qr_tk, text="")
        except Exception:
            pass

    def _on_open_pairing_mode(self):
        self.ctrl.open_pairing_window()
        self._refresh_pairing()
        self._show_toast("Pairing window opened for 2 minutes", ui.GOOD)

    def _on_copy_pair_link(self):
        uri = getattr(self, "_last_pair_uri", "") or self._build_pair_uri(self.ctrl.get_pairing_info())
        self.root.clipboard_clear()
        self.root.clipboard_append(uri)
        self.copy_link_var.set("✓ Copied Link")
        self.root.after(1800, lambda: self.copy_link_var.set("📋 Copy Pairing Link"))

    # ------------------------------------------------------------------ Devices & Security view

    def _build_devices(self):
        tk, ttk = self.tk, self.ttk
        self._dev_scroll = ui.ScrollableFrame(self.views["devices"], bg=ui.BG)
        self._dev_scroll.pack(fill="both", expand=True)
        f = self._dev_scroll.inner

        # Security Policy Card
        sec_card = tk.Frame(f, bg=ui.SURFACE, padx=18, pady=14, highlightbackground=ui.BORDER, highlightthickness=1)
        sec_card.pack(fill="x", pady=(0, 12))
        self._label(sec_card, "Pairing & File Access Policy", size=12, bold=True, bg=ui.SURFACE).pack(anchor="w", pady=(0, 10))

        row1 = tk.Frame(sec_card, bg=ui.SURFACE)
        row1.pack(fill="x", pady=(0, 8))
        self.sec_approval_var = tk.BooleanVar(value=True)
        self._sec_chk1 = tk.Checkbutton(
            row1,
            text="Require PC approval on new pair",
            variable=self.sec_approval_var,
            bg=ui.SURFACE,
            fg=ui.FG,
            selectcolor=ui.CARD,
            activebackground=ui.SURFACE,
            activeforeground=ui.FG,
            font=("Segoe UI", 9),
            command=lambda: self.ctrl.update_security(require_approval=self.sec_approval_var.get()),
        )
        self._sec_chk1.pack(side="left", padx=(0, 18))

        self.sec_readonly_var = tk.BooleanVar(value=False)
        self._sec_chk2 = tk.Checkbutton(
            row1,
            text="Files: Read-Only Mode",
            variable=self.sec_readonly_var,
            bg=ui.SURFACE,
            fg=ui.FG,
            selectcolor=ui.CARD,
            activebackground=ui.SURFACE,
            activeforeground=ui.FG,
            font=("Segoe UI", 9),
            command=lambda: self.ctrl.update_security(file_read_only=self.sec_readonly_var.get()),
        )
        self._sec_chk2.pack(side="left")

        row2 = tk.Frame(sec_card, bg=ui.SURFACE)
        row2.pack(fill="x", pady=(0, 8))
        p_grp = tk.Frame(row2, bg=ui.SURFACE)
        p_grp.pack(side="left", padx=(0, 14), pady=2)
        self._label(p_grp, "Default Preset:", size=9, fg=ui.MUTED, bg=ui.SURFACE).pack(side="left", padx=(0, 6))
        self.sec_preset_var = tk.StringVar(value="standard")
        p_cb = ttk.Combobox(p_grp, textvariable=self.sec_preset_var, values=["view_only", "standard", "full"], state="readonly", width=12)
        p_cb.pack(side="left")
        p_cb.bind("<<ComboboxSelected>>", lambda _e: self.ctrl.update_security(default_preset=self.sec_preset_var.get()))

        e_grp = tk.Frame(row2, bg=ui.SURFACE)
        e_grp.pack(side="left", pady=2)
        self._label(e_grp, "Expiry (days, 0=Never):", size=9, fg=ui.MUTED, bg=ui.SURFACE).pack(side="left", padx=(0, 6))
        self.sec_exp_var = tk.StringVar(value="0")
        e_cb = ttk.Combobox(e_grp, textvariable=self.sec_exp_var, values=["0", "7", "30", "90"], state="readonly", width=7)
        e_cb.pack(side="left")
        e_cb.bind("<<ComboboxSelected>>", lambda _e: self.ctrl.update_security(default_expiry_days=int(self.sec_exp_var.get())))

        f_row = tk.Frame(sec_card, bg=ui.SURFACE)
        f_row.pack(fill="x", pady=(2, 0))
        self.sec_folders_lbl = self._label(f_row, "Allowed Folders: All drives", size=9, fg=ui.MUTED, bg=ui.SURFACE)
        self.sec_folders_lbl.pack(side="left", fill="x", expand=True)
        ui.flat_btn(f_row, "Allowed Folders...", self._open_allowed_folders_dialog, bg=ui.CARD, padx=12, pady=5, size=9).pack(side="right", padx=(8, 0))

        # Paired Phones List
        dev_card = tk.Frame(f, bg=ui.SURFACE, padx=18, pady=14, highlightbackground=ui.BORDER, highlightthickness=1)
        dev_card.pack(fill="x", pady=(0, 6))
        d_hdr = tk.Frame(dev_card, bg=ui.SURFACE)
        d_hdr.pack(fill="x", pady=(0, 10))
        self._label(d_hdr, "Paired Phones & Devices", size=12, bold=True, bg=ui.SURFACE).pack(side="left")
        ui.flat_btn(d_hdr, "Revoke All", self._on_revoke_all, bg=ui.BAD_BG, fg="#FCA5A5", hover_bg="#7F1D1D", padx=12, pady=5, size=9).pack(side="right")
        ui.flat_btn(d_hdr, "🧹 Clean Duplicates", self._on_deduplicate_devices, bg=ui.CARD, padx=12, pady=5, size=9).pack(side="right", padx=(0, 8))

        self.devices_container = tk.Frame(dev_card, bg=ui.SURFACE)
        self.devices_container.pack(fill="x")
        self._dev_scroll.canvas.bind("<Configure>", lambda e: self._relayout_devices(e.width), add="+")

    def _relayout_devices(self, width: int):
        w = max(320, int(width or 0))
        self.sec_folders_lbl.configure(wraplength=max(180, w - 190))
        narrow = w < 620
        if narrow != self._dev_narrow:
            self._dev_narrow = narrow
            self._sec_chk1.pack_forget()
            self._sec_chk2.pack_forget()
            if narrow:
                self._sec_chk1.pack(anchor="w", pady=(0, 4))
                self._sec_chk2.pack(anchor="w")
            else:
                self._sec_chk1.pack(side="left", padx=(0, 18))
                self._sec_chk2.pack(side="left")
            if self.active_view == "devices":
                self._refresh_devices()

    def _refresh_devices(self):
        sec = self.ctrl.get_security()
        self.sec_approval_var.set(bool(sec.get("require_approval", True)))
        self.sec_readonly_var.set(bool(sec.get("file_read_only", False)))
        self.sec_preset_var.set(str(sec.get("default_preset", "standard")))
        self.sec_exp_var.set(str(int(sec.get("default_expiry_days", 0) or 0)))
        folders = sec.get("allowed_folders") or []
        self.sec_folders_lbl.configure(
            text="Allowed Folders: " + (", ".join(folders) if folders else "All drives (unrestricted)")
        )

        for w in self.devices_container.winfo_children():
            w.destroy()

        devices = self.ctrl.get_devices()
        if not devices:
            self._label(
                self.devices_container,
                "No paired devices yet. Go to Pair / Connection Details to pair a device.",
                size=10,
                fg=ui.MUTED,
                bg=ui.SURFACE,
            ).pack(anchor="w", pady=12)
            return

        for d in devices:
            did = d.get("id", "")
            row = self.tk.Frame(self.devices_container, bg=ui.CARD, padx=14, pady=10, highlightbackground=ui.BORDER, highlightthickness=1)
            row.pack(fill="x", pady=4)
            info = self.tk.Frame(row, bg=ui.CARD)
            self._label(info, f"📱  {d.get('name', 'Phone')}   [{d.get('preset', 'Standard')}]", size=10, bold=True, bg=ui.CARD).pack(anchor="w")
            self._label(
                info,
                f"ID: {did}  •  Last seen: {d.get('last_seen') or d.get('paired_at') or '-'}  •  Expiry: {d.get('expires_label', 'Never')}",
                size=8,
                fg=ui.MUTED,
                bg=ui.CARD,
            ).pack(anchor="w", pady=(2, 0))

            btns = self.tk.Frame(row, bg=ui.CARD)
            if self._dev_narrow:
                info.pack(fill="x")
                btns.pack(fill="x", pady=(8, 0))
            else:
                info.pack(side="left", fill="x", expand=True)
                btns.pack(side="right", padx=(10, 0))
            for p_key, p_lbl in (("view_only", "View-Only"), ("standard", "Standard"), ("full", "Full")):
                active = str(d.get("preset", "")).lower().replace("-", "_").startswith(p_key.split("_")[0])
                ui.flat_btn(
                    btns,
                    p_lbl,
                    lambda tid=did, pk=p_key: self._on_set_device_preset(tid, pk),
                    bg=ui.PRIMARY if active else ui.SURFACE,
                    padx=8,
                    pady=4,
                    size=8,
                ).pack(side="left", padx=2)
            ui.flat_btn(
                btns,
                "Revoke",
                lambda tid=did: self._on_revoke_device(tid),
                bg=ui.BAD_BG,
                fg="#FCA5A5",
                hover_bg="#7F1D1D",
                padx=10,
                pady=4,
                size=8,
            ).pack(side="right" if self._dev_narrow else "left", padx=(8, 0))

    def _on_deduplicate_devices(self):
        removed = 0
        if hasattr(self.ctrl, "deduplicate_devices"):
            removed = int(self.ctrl.deduplicate_devices() or 0)
        if removed > 0:
            self._show_toast(f"Removed {removed} stale duplicate device entry(ies)", ui.GOOD)
        else:
            self._show_toast("No duplicate devices found", ui.MUTED)
        self._refresh_all()

    def _on_set_device_preset(self, did: str, preset_key: str):
        self.ctrl.set_device_perms(did, dict(PERMISSION_PRESETS[preset_key]))
        self._show_toast(f"Updated preset for {did} -> {preset_key}", ui.GOOD)
        self.root.after(150, self._refresh_devices)

    def _on_revoke_device(self, did: str):
        self.ctrl.revoke_device(did)
        self._show_toast(f"Revoked {did}", ui.WARN)
        self.root.after(150, self._refresh_all)

    def _on_revoke_all(self):
        from tkinter import messagebox

        if messagebox.askyesno("Revoke All Devices", "Remove all paired phones? They will need to pair again.", parent=self.root):
            self.ctrl.revoke_all()
            self._show_toast("All paired devices revoked", ui.WARN)
            self.root.after(150, self._refresh_all)

    def _open_allowed_folders_dialog(self):
        tk = self.tk
        from tkinter import filedialog

        win = tk.Toplevel(self.root)
        win.title("Allowed Folders")
        win.configure(bg=ui.BG)
        ui.apply_window_icon(win)

        tk.Label(win, text="Allowed Folders for Remote File Access", bg=ui.BG, fg=ui.FG, font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=16, pady=(14, 2))
        tk.Label(win, text="Leave empty to allow all drives.", bg=ui.BG, fg=ui.MUTED, font=("Segoe UI", 9)).pack(anchor="w", padx=16, pady=(0, 8))

        lb = tk.Listbox(win, bg=ui.CARD, fg=ui.FG, selectbackground=ui.PRIMARY, highlightthickness=0, borderwidth=0, height=8)
        lb.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        for p in (self.ctrl.get_security().get("allowed_folders") or []):
            lb.insert(tk.END, p)

        row = tk.Frame(win, bg=ui.BG)
        row.pack(fill="x", padx=16, pady=(0, 14))

        def _add():
            chosen = filedialog.askdirectory(parent=win, title="Choose Allowed Folder")
            if chosen and chosen not in lb.get(0, tk.END):
                lb.insert(tk.END, chosen)

        def _remove():
            for i in reversed(list(lb.curselection())):
                lb.delete(i)

        def _save():
            self.ctrl.update_security(allowed_folders=list(lb.get(0, tk.END)))
            win.destroy()
            self.root.after(150, self._refresh_devices)

        ui.flat_btn(row, "+ Add Folder", _add, bg=ui.PRIMARY, padx=10, pady=5, bold=True).pack(side="left")
        ui.flat_btn(row, "Remove", _remove, bg=ui.CARD, padx=10, pady=5).pack(side="left", padx=6)
        ui.flat_btn(row, "Allow All", lambda: lb.delete(0, tk.END), bg=ui.CARD, fg=ui.WARN, padx=10, pady=5).pack(side="left")
        ui.flat_btn(row, "Save", _save, bg=ui.GOOD, padx=16, pady=5, bold=True).pack(side="right")
        ui.center_window(win, 480, 320)

    # ------------------------------------------------------------------ Activity view

    def _build_activity(self):
        tk, ttk = self.tk, self.ttk
        f = self.views["activity"]
        top = tk.Frame(f, bg=ui.BG)
        top.pack(fill="x", pady=(0, 8))
        self._label(top, "Recent Events", size=12, bold=True).pack(side="left")
        ui.flat_btn(top, "↻ Refresh", self._refresh_activity, bg=ui.CARD, padx=12, pady=5, size=9).pack(side="right")

        wrap = tk.Frame(f, bg=ui.SURFACE, highlightbackground=ui.BORDER, highlightthickness=1)
        wrap.pack(fill="both", expand=True)
        self.act_text = tk.Text(
            wrap, bg=ui.SURFACE, fg=ui.FG, wrap="word", borderwidth=0, highlightthickness=0, font=("Consolas", 9), padx=14, pady=12
        )
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.act_text.yview)
        self.act_text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.act_text.pack(side="left", fill="both", expand=True)
        self.act_text.tag_configure("ts", foreground=ui.MUTED)
        self.act_text.tag_configure("kind", foreground=ui.ACCENT, font=("Consolas", 9, "bold"))

    def _refresh_activity(self):
        items = self.ctrl.get_activity() or []
        t = self.act_text
        t.configure(state="normal")
        t.delete("1.0", "end")
        if not items:
            t.insert("end", "No activity recorded yet.")
        else:
            for x in items:
                t.insert("end", f"[{x.get('ts', '')}] ", "ts")
                t.insert("end", f"{x.get('kind', '')} ", "kind")
                t.insert("end", f"{x.get('detail', '')}\n")
        t.configure(state="disabled")

    # ------------------------------------------------------------------ Settings view

    def _build_settings(self):
        tk = self.tk
        self._set_scroll = ui.ScrollableFrame(self.views["settings"], bg=ui.BG)
        self._set_scroll.pack(fill="both", expand=True)
        f = self._set_scroll.inner

        # Internet Relay card
        rel_card = tk.Frame(f, bg=ui.SURFACE, padx=18, pady=14, highlightbackground=ui.BORDER, highlightthickness=1)
        rel_card.pack(fill="x", pady=(0, 12))
        self._label(rel_card, "Internet Relay", size=12, bold=True, bg=ui.SURFACE).pack(anchor="w")
        self._set_rel_sub = self._label(
            rel_card,
            "Allows your phone to connect over mobile data or outside Wi-Fi (e.g. wss://your-relay.onrender.com).",
            size=9,
            fg=ui.MUTED,
            bg=ui.SURFACE,
        )
        self._set_rel_sub.pack(anchor="w", pady=(2, 8))
        rel_row = tk.Frame(rel_card, bg=ui.SURFACE)
        rel_row.pack(fill="x")
        self.relay_url_var = tk.StringVar()
        self._set_rel_entry = tk.Entry(
            rel_row, textvariable=self.relay_url_var, bg=ui.CARD, fg=ui.FG, insertbackground=ui.FG, relief="flat", font=("Segoe UI", 10)
        )
        self._set_rel_btns = tk.Frame(rel_row, bg=ui.SURFACE)
        ui.flat_btn(self._set_rel_btns, "Save Relay", self._on_save_relay, bg=ui.PRIMARY, padx=14, pady=6, bold=True).pack(side="left", padx=(0, 6))
        ui.flat_btn(self._set_rel_btns, "Disable", self._on_clear_relay, bg=ui.CARD, padx=12, pady=6).pack(side="left")

        # Windows Integration card
        win_card = tk.Frame(f, bg=ui.SURFACE, padx=18, pady=14, highlightbackground=ui.BORDER, highlightthickness=1)
        win_card.pack(fill="x", pady=(0, 12))
        self._label(win_card, "Windows Integration", size=12, bold=True, bg=ui.SURFACE).pack(anchor="w", pady=(0, 8))

        self.startup_var = tk.BooleanVar(value=_is_startup_task_enabled())
        self._set_chk_startup = tk.Checkbutton(
            win_card,
            text="Start PC Helper automatically in tray when Windows signs in",
            variable=self.startup_var,
            bg=ui.SURFACE,
            fg=ui.FG,
            selectcolor=ui.CARD,
            activebackground=ui.SURFACE,
            activeforeground=ui.FG,
            font=("Segoe UI", 9),
            justify="left",
            command=self._on_toggle_startup,
        )
        self._set_chk_startup.pack(anchor="w", pady=(0, 6))

        self.classic_menu_var = tk.BooleanVar(value=bool(self.ctrl.get_classic_menu()))
        self._set_chk_classic = tk.Checkbutton(
            win_card,
            text="Win11: Direct right-click 'Send to Mobile / Connected Device' (Classic context menu)",
            variable=self.classic_menu_var,
            bg=ui.SURFACE,
            fg=ui.FG,
            selectcolor=ui.CARD,
            activebackground=ui.SURFACE,
            activeforeground=ui.FG,
            font=("Segoe UI", 9),
            justify="left",
            command=self._on_toggle_classic_menu,
        )
        self._set_chk_classic.pack(anchor="w")

        # App Controls card
        app_card = tk.Frame(f, bg=ui.SURFACE, padx=18, pady=14, highlightbackground=ui.BORDER, highlightthickness=1)
        app_card.pack(fill="x", pady=(0, 6))
        self._label(app_card, "Background Service & App Controls", size=12, bold=True, bg=ui.SURFACE).pack(anchor="w", pady=(0, 4))
        self._set_app_sub = self._label(
            app_card,
            "Closing this window keeps PC Helper running quietly in the system tray.",
            size=9,
            fg=ui.MUTED,
            bg=ui.SURFACE,
        )
        self._set_app_sub.pack(anchor="w", pady=(0, 10))
        brow = tk.Frame(app_card, bg=ui.SURFACE)
        brow.pack(fill="x")
        ui.flat_btn(brow, "Restart Agent", self.ctrl.restart_agent, bg=ui.CARD, padx=14, pady=7, size=9).pack(side="left", padx=(0, 8))
        ui.flat_btn(brow, "Quit PC Helper Completely", self.ctrl.quit_agent, bg=ui.BAD_BG, fg="#FCA5A5", hover_bg="#7F1D1D", padx=14, pady=7, size=9, bold=True).pack(side="left")

        self._set_scroll.canvas.bind("<Configure>", lambda e: self._relayout_settings(e.width), add="+")
        self._relayout_settings(800)

    def _relayout_settings(self, width: int):
        w = max(320, int(width or 0))
        wrap = max(240, w - 70)
        self._set_rel_sub.configure(wraplength=wrap)
        self._set_app_sub.configure(wraplength=wrap)
        self._set_chk_startup.configure(wraplength=wrap)
        self._set_chk_classic.configure(wraplength=wrap)
        narrow = w < 520
        if narrow != self._set_narrow:
            self._set_narrow = narrow
            self._set_rel_entry.pack_forget()
            self._set_rel_btns.pack_forget()
            if narrow:
                self._set_rel_entry.pack(fill="x", ipady=6, pady=(0, 8))
                self._set_rel_btns.pack(anchor="w")
            else:
                self._set_rel_entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
                self._set_rel_btns.pack(side="left")

    def _refresh_settings(self):
        info = self.ctrl.get_pairing_info()
        self.relay_url_var.set(info.get("relay_url") or "")
        self.classic_menu_var.set(bool(self.ctrl.get_classic_menu()))
        self.startup_var.set(_is_startup_task_enabled())

    def _on_save_relay(self):
        val = self.relay_url_var.get().strip()
        self.ctrl.set_relay_url(val)
        self._show_toast("Relay URL updated" if val else "Relay disabled", ui.GOOD)

    def _on_clear_relay(self):
        self.relay_url_var.set("")
        self.ctrl.set_relay_url("")
        self._show_toast("Relay disabled", ui.MUTED)

    def _on_toggle_startup(self):
        want = bool(self.startup_var.get())
        ok = _set_startup_task(want)
        if ok:
            self._show_toast("Windows startup enabled" if want else "Windows startup disabled", ui.GOOD)
        else:
            self.startup_var.set(not want)
            self._show_toast("Could not update Windows startup task", ui.BAD)

    def _on_toggle_classic_menu(self):
        self.ctrl.toggle_classic_menu()
        self._show_toast("Updated Windows 11 right-click menu setting", ui.GOOD)

    # ------------------------------------------------------------------ shared actions & refresh

    def _refresh_all(self):
        self._refresh_status_pill()
        self._refresh_sidebar_badges()
        self._refresh_dashboard()
        self.phone_views.refresh_all()
        if self.active_view == "pairing":
            self._refresh_pairing()
        elif self.active_view == "devices":
            self._refresh_devices()
        elif self.active_view == "activity":
            self._refresh_activity()

    def _on_send_files(self):
        self.ctrl.pick_and_send_files()

    def _on_open_viewer(self):
        self.ctrl.open_mobile_viewer()

    def _on_open_folder(self):
        folder = self.ctrl.get_downloads_dir()
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:
            log.exception("cannot open received folder")

    def _on_toggle_keep_awake(self):
        self.ctrl.toggle_keep_awake()
        self._refresh_dashboard()

    def _on_toggle_hosting(self):
        self.ctrl.toggle_hosting()
        self._refresh_dashboard()
