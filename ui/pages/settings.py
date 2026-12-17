"""
Categorized, Searchable Windows 11 Settings Page for PC Agent.

Categories:
1. Appearance (Dark/Light theme, Accent colour, Density)
2. General (Language, Windows startup, Default page)
3. Window (Minimize to tray, Close to tray, Remember size & position)
4. Connection (LAN/TLS, Internet Relay, Hosting active, Keep PC Awake, Win11 Context Menu)
5. Devices (Quick link to Devices & Security policies)
6. Notifications (Connected, Disconnected, File Received, File Sent, SMS, Calls, Errors + Test)
7. File Transfer (Download folder picker + Open folder)
8. Privacy & Security (Approval, Read-Only, Revoke All shortcut)
9. Advanced (Open Log file, Copy Diagnostics, Restart Agent, Quit Completely)
10. About (Version 1.1.0, GitHub link, stack info)
"""
from __future__ import annotations

import os
from pathlib import Path
import platform
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk
from typing import Callable
import webbrowser

from ui.components import (
    ConfirmDialog,
    DangerButton,
    FluentButton,
    ModernCard,
    PrimaryButton,
    ScrollableFrame,
    SearchBar,
    SecondaryButton,
    SectionHeader,
    ToggleSwitch,
)
from ui.theme import ACCENT_PRESETS, SPACE_MD, SPACE_SM, theme_mgr


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "PCHelper"


def _query_startup_task() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, _RUN_NAME)
            if str(val).strip():
                return True
    except OSError:
        pass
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
    import winreg

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if not enabled:
        ok = False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                try:
                    winreg.DeleteValue(k, _RUN_NAME)
                except FileNotFoundError:
                    pass
                ok = True
        except OSError:
            pass
        for tname in ("RemotePCAgent", "PCHelperStartup"):
            try:
                subprocess.run(["schtasks", "/Delete", "/TN", tname, "/F"], capture_output=True, timeout=5, creationflags=flags)
            except Exception:
                pass
        return ok

    if getattr(sys, "frozen", False):
        tr = f'"{Path(sys.executable).resolve()}" --tray --no-replace'
    else:
        py = Path(sys.executable).resolve()
        pyw = py.with_name("pythonw.exe")
        runner = str(pyw if pyw.is_file() else py)
        agent_py = str(Path(__file__).resolve().parent.parent.parent / "agent.py")
        tr = f'"{runner}" "{agent_py}" --tray --no-replace'

    reg_ok = False
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            winreg.SetValueEx(k, _RUN_NAME, 0, winreg.REG_SZ, tr)
            reg_ok = True
    except OSError:
        reg_ok = False

    # Also update user scheduled task cleanly (fallback / repair)
    try:
        res = subprocess.run(
            ["schtasks", "/Create", "/TN", "RemotePCAgent", "/SC", "ONLOGON", "/TR", tr, "/F"],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=flags,
        )
        if res.returncode != 0:
            subprocess.run(
                ["schtasks", "/Create", "/TN", "PCHelperStartup", "/SC", "ONLOGON", "/TR", tr, "/F"],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=flags,
            )
    except Exception:
        pass
    return reg_ok


class SettingsPage:
    def __init__(
        self,
        parent,
        ctrl,
        *,
        on_toast: Callable[[str, str], None],
        on_navigate: Callable[[str], None],
        on_theme_changed: Callable[[], None],
        on_window_prefs_changed: Callable[[dict], None],
    ):
        self.parent = parent
        self.ctrl = ctrl
        self.on_toast = on_toast
        self.on_navigate = on_navigate
        self.on_theme_changed = on_theme_changed
        self.on_window_prefs_changed = on_window_prefs_changed
        self._cards: list[tuple[str, tk.Frame]] = []  # (search_keywords, card)
        self._build()

    def _get_prefs(self) -> dict:
        if hasattr(self.ctrl, "get_ui_prefs"):
            return self.ctrl.get_ui_prefs()
        return {}

    def _save_prefs(self, **kw) -> dict:
        if hasattr(self.ctrl, "update_ui_prefs"):
            return self.ctrl.update_ui_prefs(**kw)
        return {}

    def _build(self):
        p = theme_mgr.palette
        prefs = self._get_prefs()

        top_bar = tk.Frame(self.parent, bg=p.BG)
        top_bar.pack(fill="x", pady=(0, SPACE_SM))
        self.search_bar = SearchBar(top_bar, "Search settings...", on_change=self._filter_cards, width=26)
        self.search_bar.pack(side="left", fill="x", expand=True, padx=(0, SPACE_SM))
        SecondaryButton(top_bar, "↺ Reset Defaults", self._on_reset_defaults, padx=12, pady=6, size=9).pack(side="right")

        self.scroll = ScrollableFrame(self.parent, bg=p.BG)
        self.scroll.pack(fill="both", expand=True)
        root = self.scroll.inner

        def add_cat(title: str, subtitle: str, keywords: str) -> tk.Frame:
            card = ModernCard(root, bg=p.SURFACE, padx=18, pady=14)
            card.pack(fill="x", pady=(0, SPACE_MD))
            SectionHeader(card, title, subtitle, bg=p.SURFACE, size=11).pack(fill="x", pady=(0, SPACE_SM))
            self._cards.append((f"{title} {subtitle} {keywords}".lower(), card))
            return card

        # 1. Appearance
        c_app = add_cat("◐  Appearance", "Theme, accent color, and layout density", "dark light mode color accent fluent")
        r_th = tk.Frame(c_app, bg=p.SURFACE)
        r_th.pack(fill="x", pady=(0, SPACE_SM))
        tk.Label(r_th, text="Theme:", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(10), width=14, anchor="w").pack(side="left")
        cur_theme = prefs.get("theme", theme_mgr.theme_name)
        for tkey, tlbl in (("dark", "◐ Dark"), ("light", "◑ Light")):
            FluentButton(
                r_th,
                tlbl,
                lambda tkv=tkey: self._set_theme(theme=tkv),
                variant="primary" if cur_theme == tkey else "secondary",
                padx=12,
                pady=5,
                size=9,
            ).pack(side="left", padx=(0, 6))

        r_ac = tk.Frame(c_app, bg=p.SURFACE)
        r_ac.pack(fill="x", pady=(0, SPACE_SM))
        tk.Label(r_ac, text="Accent Color:", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(10), width=14, anchor="w").pack(side="left", anchor="n")
        self._acc_wrap = tk.Frame(r_ac, bg=p.SURFACE)
        self._acc_wrap.pack(side="left", fill="x", expand=True)
        self._acc_btns = []
        cur_acc = prefs.get("accent", theme_mgr.accent_name)
        for akey, vals in ACCENT_PRESETS.items():
            pri = vals[1]
            mark = "✓ " if cur_acc == akey else ""
            btn = tk.Button(
                self._acc_wrap,
                text=f"{mark}{akey.capitalize()}",
                command=lambda ak=akey: self._set_theme(accent=ak),
                bg=pri,
                fg="#FFFFFF",
                activebackground=pri,
                activeforeground="#FFFFFF",
                relief="flat",
                bd=0,
                padx=10,
                pady=4,
                cursor="hand2",
                font=theme_mgr.font(8, bold=True),
            )
            self._acc_btns.append(btn)

        r_dn = tk.Frame(c_app, bg=p.SURFACE)
        r_dn.pack(fill="x")
        tk.Label(r_dn, text="Density:", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(10), width=14, anchor="w").pack(side="left")
        cur_den = prefs.get("density", theme_mgr.density)
        for dkey, dlbl in (("comfortable", "Comfortable"), ("compact", "Compact")):
            FluentButton(
                r_dn,
                dlbl,
                lambda dk=dkey: self._set_theme(density=dk),
                variant="primary" if cur_den == dkey else "secondary",
                padx=12,
                pady=4,
                size=8,
            ).pack(side="left", padx=(0, 6))

        # 2. General
        c_gen = add_cat("⚙  General", "Default startup screen, auto-start on Windows sign-in, and language", "startup boot language page")
        self.sw_startup = ToggleSwitch(
            c_gen,
            "Start PC Agent quietly in system tray when Windows signs in",
            subtitle="Keeps background phone connection & notifications ready on boot",
            command=self._on_toggle_startup,
            bg=p.SURFACE,
        )
        self.sw_startup.pack(fill="x", pady=(0, SPACE_SM))

        r_def = tk.Frame(c_gen, bg=p.SURFACE)
        r_def.pack(fill="x")
        self._gen_p_grp = tk.Frame(r_def, bg=p.SURFACE)
        self._gen_p_grp.pack(side="left", padx=(0, SPACE_MD), pady=2)
        tk.Label(self._gen_p_grp, text="Default Landing Page:", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9)).pack(side="left", padx=(0, 8))
        self._page_label_to_key = {
            "Smart (last used)": "smart",
            "Dashboard": "dashboard",
            "Phone Status": "phone",
            "Messages": "messages",
            "Calls": "calls",
            "Photos": "photos",
        }
        self._page_key_to_label = {v: k for k, v in self._page_label_to_key.items()}
        cur_dp = str(prefs.get("default_page", "smart"))
        self.def_page_var = tk.StringVar(value=self._page_key_to_label.get(cur_dp, "Smart (last used)"))
        dp_cb = ttk.Combobox(
            self._gen_p_grp,
            textvariable=self.def_page_var,
            values=list(self._page_label_to_key.keys()),
            state="readonly",
            width=17,
        )
        dp_cb.pack(side="left")
        dp_cb.bind(
            "<<ComboboxSelected>>",
            lambda _e: (
                self._save_prefs(default_page=self._page_label_to_key.get(self.def_page_var.get(), "smart")),
                self.on_toast("Saved default page", "good"),
            ),
        )

        self._gen_l_grp = tk.Frame(r_def, bg=p.SURFACE)
        self._gen_l_grp.pack(side="left", pady=2)
        tk.Label(self._gen_l_grp, text="Language:", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9)).pack(side="left", padx=(0, 8))
        self._lang_label_to_key = {"English": "en", "Hindi": "hi", "Hinglish": "hinglish"}
        self._lang_key_to_label = {v: k for k, v in self._lang_label_to_key.items()}
        cur_lang = str(prefs.get("language", "en")).strip()
        self.lang_var = tk.StringVar(value=self._lang_key_to_label.get(cur_lang, "English" if cur_lang.lower() == "english" else cur_lang))
        lg_cb = ttk.Combobox(self._gen_l_grp, textvariable=self.lang_var, values=list(self._lang_label_to_key.keys()), state="readonly", width=11)
        lg_cb.pack(side="left")
        lg_cb.bind(
            "<<ComboboxSelected>>",
            lambda _e: (
                self._save_prefs(language=self._lang_label_to_key.get(self.lang_var.get(), "en")),
                self.on_toast("Saved language preference", "good"),
            ),
        )

        # 3. Window
        c_win = add_cat(
            "◫  Window & Tray Behaviour",
            "Minimize to taskbar natively while Close (X) hides to system tray cleanly",
            "minimize maximize close tray restore remember size position",
        )
        self.sw_close_tray = ToggleSwitch(
            c_win,
            "Close button (X) hides window to system tray",
            subtitle="Background phone sync, file transfers & notifications stay running when hidden",
            initial=bool(prefs.get("close_to_tray", True)),
            command=lambda v: self._save_window_pref(close_to_tray=v),
            bg=p.SURFACE,
        )
        self.sw_close_tray.pack(fill="x", pady=(0, 6))

        self.sw_min_tray = ToggleSwitch(
            c_win,
            "Minimize to tray instead of Windows taskbar",
            subtitle="OFF (recommended): Minimize (-) goes to Windows taskbar & Alt+Tab normally",
            initial=bool(prefs.get("minimize_to_tray", False)),
            command=lambda v: self._save_window_pref(minimize_to_tray=v),
            bg=p.SURFACE,
        )
        self.sw_min_tray.pack(fill="x", pady=(0, 6))

        self.sw_rem_geom = ToggleSwitch(
            c_win,
            "Remember window size, monitor position & maximized state",
            subtitle="Restores your exact window layout when reopening or restoring from tray",
            initial=bool(prefs.get("remember_geometry", True)),
            command=lambda v: self._save_window_pref(remember_geometry=v),
            bg=p.SURFACE,
        )
        self.sw_rem_geom.pack(fill="x")

        # 4. Connection
        c_con = add_cat("◈  Connection & Internet Relay", "Configure remote relay server, hosting, keep-awake & Windows right-click menu", "relay url hosting awake context menu lan")
        self._rel_sub_lbl = tk.Label(
            c_con,
            text="Allows your phone to connect over mobile data outside home Wi-Fi (e.g. wss://your-relay.onrender.com).",
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(9),
            anchor="w",
            justify="left",
        )
        self._rel_sub_lbl.pack(fill="x", pady=(0, 6))
        rel_row = tk.Frame(c_con, bg=p.SURFACE)
        rel_row.pack(fill="x", pady=(0, SPACE_SM))
        self.relay_var = tk.StringVar()
        self._rel_entry = tk.Entry(
            rel_row,
            textvariable=self.relay_var,
            bg=p.CARD,
            fg=p.FG,
            insertbackground=p.FG,
            relief="flat",
            highlightbackground=p.BORDER,
            highlightthickness=1,
            font=theme_mgr.font(10),
        )
        self._rel_btns = tk.Frame(rel_row, bg=p.SURFACE)
        PrimaryButton(self._rel_btns, "Save Relay", self._on_save_relay, padx=14, pady=5).pack(side="left", padx=(0, 6))
        SecondaryButton(self._rel_btns, "Disable", self._on_clear_relay, padx=12, pady=5).pack(side="left")

        self.sw_hosting = ToggleSwitch(
            c_con,
            "Accept incoming phone connections (Hosting active)",
            subtitle="Disable temporarily to pause all remote access without quitting",
            initial=bool(self.ctrl.get_hosting_enabled()),
            command=lambda _v: (self.ctrl.toggle_hosting(), self.on_toast("Updated hosting state", "info")),
            bg=p.SURFACE,
        )
        self.sw_hosting.pack(fill="x", pady=(0, 6))

        self.sw_awake = ToggleSwitch(
            c_con,
            "Keep PC awake while PC Agent runs",
            subtitle="Prevents display/system sleep during active transfers or mobile sessions",
            initial=bool(self.ctrl.get_keep_awake()),
            command=lambda _v: (self.ctrl.toggle_keep_awake(), self.on_toast("Updated Keep PC Awake", "info")),
            bg=p.SURFACE,
        )
        self.sw_awake.pack(fill="x", pady=(0, 6))

        self.sw_classic = ToggleSwitch(
            c_con,
            "Win11: Direct right-click 'Send to Mobile / Connected Device'",
            subtitle="Uses Windows 11 classic Explorer context menu (restarts Explorer on change)",
            initial=bool(self.ctrl.get_classic_menu()),
            command=lambda _v: (self.ctrl.toggle_classic_menu(), self.on_toast("Updating Windows context menu...", "info")),
            bg=p.SURFACE,
        )
        self.sw_classic.pack(fill="x")

        # 5. Devices shortcut
        c_dev = add_cat("⛨  Devices & Security", "Manage paired phones, token expiries, and folder access restrictions", "devices security permissions folders")
        dev_bar = tk.Frame(c_dev, bg=p.SURFACE)
        dev_bar.pack(fill="x")
        self.dev_summary_lbl = tk.Label(dev_bar, text="", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9), anchor="w")
        self.dev_summary_lbl.pack(side="left", fill="x", expand=True)
        SecondaryButton(dev_bar, "Open Devices & Security →", lambda: self.on_navigate("devices"), padx=12, pady=6).pack(side="right")

        # 6. Notifications
        c_not = add_cat("◎  Notifications", "Choose which background Windows desktop alerts are shown", "notifications alerts messages calls files")
        notifs = prefs.get("notifications", {})
        self._notif_switches: dict[str, ToggleSwitch] = {}
        notif_defs = [
            ("file_received", "File received", "Alert when a file upload from phone finishes saving"),
            ("file_sent", "File transfer completed", "Alert when a file sent from PC finishes"),
            ("sms", "Incoming message (SMS)", "Show Windows notification for incoming text messages"),
            ("calls", "Incoming call", "Show Windows alert when your phone rings"),
            ("errors", "Connection & transfer errors", "Alert when Relay or file transfer fails"),
        ]
        for nkey, nlbl, nsub in notif_defs:
            sw = ToggleSwitch(
                c_not,
                nlbl,
                subtitle=nsub,
                initial=bool(notifs.get(nkey, True)),
                command=lambda v, k=nkey: self._save_notif(k, v),
                bg=p.SURFACE,
            )
            sw.pack(fill="x", pady=2)
            self._notif_switches[nkey] = sw
        SecondaryButton(
            c_not,
            "◎ Send Test Notification",
            lambda: (self.ctrl.test_notification() if hasattr(self.ctrl, "test_notification") else None),
            padx=12,
            pady=5,
            size=8,
        ).pack(anchor="w", pady=(SPACE_SM, 0))

        # 7. File Transfer
        c_ft = add_cat("▤  File Transfer", "Choose default folder for files and photos sent from phone", "download folder save path")
        ft_row = tk.Frame(c_ft, bg=p.SURFACE)
        ft_row.pack(fill="x")
        self.dl_var = tk.StringVar(value=str(self.ctrl.get_downloads_dir()))
        self._ft_entry = tk.Entry(
            ft_row,
            textvariable=self.dl_var,
            bg=p.CARD,
            fg=p.FG,
            relief="flat",
            state="readonly",
            font=theme_mgr.font(9),
        )
        self._ft_btns = tk.Frame(ft_row, bg=p.SURFACE)
        SecondaryButton(self._ft_btns, "Change Folder...", self._pick_downloads_dir, padx=12, pady=5).pack(side="left", padx=(0, 6))
        SecondaryButton(self._ft_btns, "Open Folder", self._open_dl_folder, padx=12, pady=5).pack(side="left")

        # 8. Privacy & Security
        c_sec = add_cat("◈  Privacy & Auth", "Pairing PIN lifecycle, TLS certificate pinning, and device revocation", "privacy auth pin tls revoke")
        self._sec_sub_lbl = tk.Label(
            c_sec,
            text="Tokens are stored locally as SHA-256 hashes only. Relay connections add AES-256-GCM end-to-end encryption.",
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(9),
            anchor="w",
            justify="left",
        )
        self._sec_sub_lbl.pack(fill="x", pady=(0, SPACE_SM))
        sec_btns = tk.Frame(c_sec, bg=p.SURFACE)
        sec_btns.pack(fill="x")
        self._sec_b1 = SecondaryButton(sec_btns, "⇄ Pairing & Security Keys", lambda: self.on_navigate("pairing"), padx=12, pady=6)
        self._sec_b2 = DangerButton(sec_btns, "Revoke All Paired Devices", self._revoke_all, padx=12, pady=6)
        self._sec_b1.pack(side="left", padx=(0, 8), pady=2)
        self._sec_b2.pack(side="left", pady=2)

        # 9. Advanced
        c_adv = add_cat("⚙  Advanced & Diagnostics", "Logs, system diagnostics, background service restart, and clean exit", "logs diagnostics restart quit debug")
        self._adv_row = tk.Frame(c_adv, bg=p.SURFACE)
        self._adv_row.pack(fill="x")
        self._adv_btns = [
            SecondaryButton(self._adv_row, "≡ Open Agent Log", self._open_log, padx=10, pady=6, size=8),
            SecondaryButton(self._adv_row, "▤ Copy Diagnostics", self._copy_diagnostics, padx=10, pady=6, size=8),
            SecondaryButton(self._adv_row, "↻ Restart Service", self.ctrl.restart_agent, padx=10, pady=6, size=8),
            DangerButton(self._adv_row, "Quit PC Agent", self._quit_confirmed, padx=10, pady=6, size=8),
        ]

        # 10. About
        c_abt = add_cat("ⓘ  About PC Agent", "Windows 11 Phone Companion & Remote Controller", "about version github license")
        self._abt_lbl1 = tk.Label(
            c_abt,
            text=f"PC Helper / PC Agent v1.1.0  •  Python {platform.python_version()}  •  Windows {platform.release()}",
            bg=p.SURFACE,
            fg=p.FG,
            font=theme_mgr.font(9, bold=True),
            anchor="w",
            justify="left",
        )
        self._abt_lbl1.pack(fill="x")
        self._abt_lbl2 = tk.Label(
            c_abt,
            text="Preserves TLS-pinned LAN & AES-256-GCM Relay remote control, Phone Link (SMS, Calls, Photos), and background file transfers.",
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(8),
            anchor="w",
            justify="left",
        )
        self._abt_lbl2.pack(fill="x", pady=(2, SPACE_SM))
        SecondaryButton(
            c_abt,
            "↗ Open GitHub (jst-someone/pc-agent)",
            lambda: webbrowser.open("https://github.com/jst-someone/pc-agent"),
            padx=12,
            pady=5,
            size=8,
        ).pack(anchor="w")

        self._narrow: bool | None = None
        self.scroll.canvas.bind("<Configure>", lambda e: self._relayout(e.width), add="+")
        self._relayout(760)
        self.refresh()

    def _relayout(self, width: int):
        w = max(300, int(width or 0))
        wrap = max(180, w - 72)
        for lbl in (self._rel_sub_lbl, self._sec_sub_lbl, self._abt_lbl1, self._abt_lbl2, self.dev_summary_lbl):
            lbl.configure(wraplength=wrap)
        narrow = w < 580
        if narrow == self._narrow:
            return
        self._narrow = narrow

        # Accent swatches (5 buttons -> 3+2 grid when narrow)
        for b in self._acc_btns:
            b.grid_forget()
            b.pack_forget()
        acc_cols = 3 if narrow else len(self._acc_btns)
        for idx, b in enumerate(self._acc_btns):
            b.grid(row=idx // acc_cols, column=idx % acc_cols, padx=(0, 6), pady=2, sticky="w")

        # Default Landing Page + Language
        self._gen_p_grp.pack_forget()
        self._gen_l_grp.pack_forget()
        if narrow:
            self._gen_p_grp.pack(anchor="w", pady=2)
            self._gen_l_grp.pack(anchor="w", pady=2)
        else:
            self._gen_p_grp.pack(side="left", padx=(0, SPACE_MD), pady=2)
            self._gen_l_grp.pack(side="left", pady=2)

        # Relay row & File Transfer row
        for entry, btns in ((self._rel_entry, self._rel_btns), (self._ft_entry, self._ft_btns)):
            entry.pack_forget()
            btns.pack_forget()
            if narrow:
                entry.pack(fill="x", ipady=5, pady=(0, 6))
                btns.pack(anchor="w")
            else:
                entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, SPACE_SM))
                btns.pack(side="left")

        # Advanced buttons (4 -> 2x2 grid when narrow)
        for b in self._adv_btns:
            b.grid_forget()
            b.pack_forget()
        if narrow:
            for idx, b in enumerate(self._adv_btns):
                b.grid(row=idx // 2, column=idx % 2, padx=(0, 6), pady=3, sticky="ew")
                self._adv_row.columnconfigure(idx % 2, weight=1)
        else:
            for idx, b in enumerate(self._adv_btns):
                if idx < 3:
                    b.pack(side="left", padx=(0, 6))
                else:
                    b.pack(side="right")

    def _filter_cards(self, query: str):
        q = query.strip().lower()
        for keywords, card in self._cards:
            if not q or q in keywords:
                if not card.winfo_ismapped():
                    card.pack(fill="x", pady=(0, SPACE_MD))
            else:
                card.pack_forget()

    def _set_theme(self, **kw):
        self._save_prefs(**kw)
        theme_mgr.set_theme(
            theme=kw.get("theme"),
            accent=kw.get("accent"),
            density=kw.get("density"),
        )
        self.on_theme_changed()

    def _save_window_pref(self, **kw):
        prefs = self._save_prefs(**kw)
        self.on_window_prefs_changed(prefs)
        self.on_toast("Window behaviour updated", "good")

    def _save_notif(self, key: str, val: bool):
        prefs = self._get_prefs()
        notifs = dict(prefs.get("notifications") or {})
        notifs[key] = bool(val)
        self._save_prefs(notifications=notifs)

    def _on_save_relay(self):
        val = self.relay_var.get().strip()
        self.ctrl.set_relay_url(val)
        self.on_toast("Relay URL updated" if val else "Relay disabled", "good")

    def _on_clear_relay(self):
        self.relay_var.set("")
        self.ctrl.set_relay_url("")
        self.on_toast("Relay disabled", "muted")

    def _on_toggle_startup(self, want: bool):
        def _worker():
            ok = _set_startup_task(want)
            try:
                if self.parent.winfo_exists():
                    self.parent.after(0, lambda: self._finish_startup(ok, want))
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_startup(self, ok: bool, want: bool):
        if ok:
            self.on_toast("Windows startup enabled" if want else "Windows startup disabled", "good")
        else:
            self.sw_startup.set(not want)
            self.on_toast("Could not update Windows startup task", "bad")

    def _pick_downloads_dir(self):
        chosen = filedialog.askdirectory(parent=self.parent, initialdir=self.dl_var.get(), title="Select Downloads Folder")
        if chosen:
            self._save_prefs(downloads_dir=chosen)
            self.dl_var.set(chosen)
            self.on_toast(f"Download location updated to {chosen}", "good")

    def _open_dl_folder(self):
        folder = Path(self.dl_var.get() or str(self.ctrl.get_downloads_dir()))
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:
            self.on_toast("Could not open folder", "bad")

    def _revoke_all(self):
        if ConfirmDialog.ask(
            self.parent,
            "Revoke All Devices?",
            "Removes all paired phones immediately.",
            confirm_text="Revoke All",
            danger=True,
        ):
            self.ctrl.revoke_all()
            self.on_toast("All paired devices revoked", "warn")
            self.refresh()

    def _open_log(self):
        log_path = self.ctrl.get_log_path() if hasattr(self.ctrl, "get_log_path") else (Path.home() / ".remote_pc_agent.log")
        try:
            if os.name == "nt" and Path(log_path).exists():
                os.startfile(str(log_path))  # type: ignore[attr-defined]
            else:
                self.on_toast(f"Log file not found yet: {log_path}", "warn")
        except Exception:
            self.on_toast("Could not open log file", "bad")

    def _copy_diagnostics(self):
        info = self.ctrl.get_pairing_info()
        sec = self.ctrl.get_security()
        devs = self.ctrl.get_devices()
        report = (
            f"PC Agent v1.1.0\n"
            f"OS: Windows {platform.release()} ({platform.version()})\n"
            f"PC ID: {info.get('pc_id')} | LAN IPs: {info.get('ips')} | Port: {info.get('port')} | TLS: {info.get('tls_enabled')}\n"
            f"Relay State: {info.get('relay_state')} | Paired Devices: {len(devs)}\n"
            f"Security: require_approval={sec.get('require_approval')}, read_only={sec.get('file_read_only')}\n"
            f"Downloads Dir: {self.ctrl.get_downloads_dir()}\n"
        )
        self.parent.clipboard_clear()
        self.parent.clipboard_append(report)
        self.on_toast("Diagnostics copied to clipboard", "good")

    def _quit_confirmed(self):
        if ConfirmDialog.ask(
            self.parent,
            "Quit PC Agent Completely?",
            "Stops background connectivity, tray status, and Phone Link until you start PC Agent again.",
            confirm_text="Quit Completely",
            danger=True,
        ):
            self.ctrl.quit_agent()

    def _on_reset_defaults(self):
        if ConfirmDialog.ask(
            self.parent,
            "Reset UI & Notification Settings?",
            "Restores theme, window behaviour, and notification toggles to defaults (keeps paired devices).",
            confirm_text="Reset Defaults",
            danger=False,
        ):
            if hasattr(self.ctrl, "reset_ui_prefs"):
                prefs = self.ctrl.reset_ui_prefs()
                theme_mgr.set_theme(theme=prefs.get("theme"), accent=prefs.get("accent"), density=prefs.get("density"))
                self.on_window_prefs_changed(prefs)
                self.on_theme_changed()
                self.on_toast("Settings reset to defaults", "good")

    def refresh(self):
        info = self.ctrl.get_pairing_info()
        devs = self.ctrl.get_devices()
        self.relay_var.set(info.get("relay_url") or "")
        self.dl_var.set(str(self.ctrl.get_downloads_dir()))
        self.dev_summary_lbl.configure(text=f"{len(devs)} paired device(s) • Click to configure permissions & folders")
        self.sw_hosting.set(bool(self.ctrl.get_hosting_enabled()))
        self.sw_awake.set(bool(self.ctrl.get_keep_awake()))
        self.sw_classic.set(bool(self.ctrl.get_classic_menu()))
        def _load_startup():
            val = _query_startup_task()
            try:
                if self.parent.winfo_exists():
                    self.parent.after(0, lambda v=val: self.sw_startup.set(v) if self.sw_startup.winfo_exists() else None)
            except Exception:
                pass

        threading.Thread(target=_load_startup, daemon=True).start()
