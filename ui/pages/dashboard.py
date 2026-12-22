"""
Dashboard Page: Central Windows 11 Fluent Control Panel.

Includes:
A. Device connection card (name, status, IP, LAN/Relay, last connected, battery, TLS/Relay + actions)
B. System overview cards (real Device, Battery, Network, Messages, Calls, Transfers metrics only)
C. Quick actions (Send Files, Receive Files, Remote Screen, Ring My Phone, Open Messages, Open Photos)
D. Recent activity feed with "View All ->" link
"""
from __future__ import annotations

import tkinter as tk
from typing import Callable

from phone_link import hub
from ui.components import (
    EmptyState,
    FluentButton,
    ModernCard,
    PrimaryButton,
    ScrollableFrame,
    SecondaryButton,
    SectionHeader,
    StatusBadge,
    friendly_device_name,
)
from ui.theme import SPACE_MD, SPACE_SM, theme_mgr
import win_ui as ui


class DashboardPage:
    def __init__(
        self,
        parent,
        ctrl,
        *,
        on_navigate: Callable[[str], None],
        on_send_files: Callable[[], None],
        on_open_folder: Callable[[], None],
        on_open_viewer: Callable[[], None],
        on_toast: Callable[[str, str], None],
    ):
        self.parent = parent
        self.ctrl = ctrl
        self.on_navigate = on_navigate
        self.on_send_files = on_send_files
        self.on_open_folder = on_open_folder
        self.on_open_viewer = on_open_viewer
        self.on_toast = on_toast

        self._cols_mode: int | None = None
        self._hero_stacked: bool | None = None
        self._ov_cols_mode: int | None = None
        self._act_wrap_w = 340
        self._build()

    def _build(self):
        p = theme_mgr.palette
        self.scroll = ScrollableFrame(self.parent, bg=p.BG)
        self.scroll.pack(fill="both", expand=True)
        root = self.scroll.inner

        # A. Device Connection Card
        self.hero = ModernCard(root, bg=p.CARD, border=p.BORDER, padx=18, pady=16)
        self.hero.pack(fill="x", pady=(0, SPACE_MD))

        self.hero_left = tk.Frame(self.hero, bg=p.CARD)
        self.hero_left.pack(side="left", fill="both", expand=True)

        top_row = tk.Frame(self.hero_left, bg=p.CARD)
        top_row.pack(fill="x")
        self.conn_badge = StatusBadge(top_row, "○  Idle", tone="neutral", size=9)
        self.conn_badge.pack(side="left")
        self.conn_type_badge = StatusBadge(top_row, "LAN Ready", tone="neutral", size=8)
        self.conn_type_badge.pack(side="left", padx=(SPACE_SM, 0))

        self.hero_title = tk.Label(
            self.hero_left,
            text="No device connected",
            bg=p.CARD,
            fg=p.FG,
            font=theme_mgr.font(16, bold=True),
            anchor="w",
        )
        self.hero_title.pack(fill="x", pady=(SPACE_SM, 2))
        self.hero_meta = tk.Label(
            self.hero_left,
            text="",
            bg=p.CARD,
            fg=p.MUTED,
            font=theme_mgr.font(9),
            anchor="w",
            justify="left",
        )
        self.hero_meta.pack(fill="x")

        self.hero_right = tk.Frame(self.hero, bg=p.CARD)
        self.hero_right.pack(side="right", padx=(SPACE_MD, 0))
        self.connect_btn = PrimaryButton(
            self.hero_right,
            "⇄  Connection Details",
            self._on_connect_or_disconnect,
            padx=14,
            pady=7,
            size=9,
        )
        self.connect_btn.pack(fill="x", pady=(0, 6))

        btn_r2 = tk.Frame(self.hero_right, bg=p.CARD)
        btn_r2.pack(fill="x")
        SecondaryButton(
            btn_r2, "▤ Phone", lambda: self.on_navigate("phone"), padx=10, pady=5, size=8
        ).pack(side="left", fill="x", expand=True, padx=(0, 4))
        SecondaryButton(
            btn_r2, "⇄ Pair Info", lambda: self.on_navigate("pairing"), padx=10, pady=5, size=8
        ).pack(side="left", fill="x", expand=True, padx=(0, 4))
        SecondaryButton(
            btn_r2, "↻", self._on_refresh_click, padx=9, pady=5, size=9, tooltip="Refresh status"
        ).pack(side="left")

        # B. System Overview Cards (Real Metrics Only)
        ov_hdr = SectionHeader(root, "Overview", "Live phone & background session status", bg=p.BG, size=11)
        ov_hdr.pack(fill="x", pady=(0, SPACE_SM))
        self.ov_grid = tk.Frame(root, bg=p.BG)
        self.ov_grid.pack(fill="x", pady=(0, SPACE_MD))

        self._ov_cards: dict[str, tuple[tk.Frame, tk.Label, tk.Label]] = {}
        ov_defs = [
            ("device", "▤", "Device"),
            ("battery", "⚡", "Battery"),
            ("network", "◈", "Network"),
            ("messages", "✦", "Messages"),
            ("calls", "✆", "Calls"),
            ("transfers", "↗", "Transfers"),
        ]
        for key, ico, label in ov_defs:
            card = ModernCard(self.ov_grid, bg=p.SURFACE, padx=14, pady=12, hover=True)
            tk.Label(card, text=f"{ico}  {label}", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(8, bold=True), anchor="w").pack(fill="x")
            val_lbl = tk.Label(card, text="--", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(13, bold=True), anchor="w")
            val_lbl.pack(fill="x", pady=(3, 0))
            sub_lbl = tk.Label(card, text="", bg=p.SURFACE, fg=p.SUBTLE, font=theme_mgr.font(8), anchor="w")
            sub_lbl.pack(fill="x")
            self._ov_cards[key] = (card, val_lbl, sub_lbl)

        # C. Quick Actions
        qa_hdr = SectionHeader(root, "Quick Actions", "", bg=p.BG, size=11)
        qa_hdr.pack(fill="x", pady=(0, SPACE_SM))
        self.qa_grid = tk.Frame(root, bg=p.BG)
        self.qa_grid.pack(fill="x", pady=(0, SPACE_MD))

        self._qa_cards = [
            self._make_qa_card("↗  Send Files", "Pick files or folders to push to phone", self.on_send_files),
            self._make_qa_card("↘  Receive Files", "Open saved Documents\\Remote PC folder", self.on_open_folder),
            self._make_qa_card("◰  Remote Screen", "View & control mobile screen in real time", self.on_open_viewer),
            self._make_qa_card("◎  Ring My Phone", "Play alarm loudly to locate your device", self._ring_phone),
            self._make_qa_card("◈  Open Messages", "Read and reply to SMS conversations", lambda: self.on_navigate("messages")),
            self._make_qa_card("◫  Open Photos", "Browse phone photos and save originals", lambda: self.on_navigate("photos")),
        ]

        # D. Recent Activity
        act_card = ModernCard(root, bg=p.SURFACE, padx=16, pady=14)
        act_card.pack(fill="x", pady=(0, 28))
        act_hdr = SectionHeader(act_card, "Recent Activity", "Transfers, sessions, calls & alerts", bg=p.SURFACE, size=11)
        act_hdr.pack(fill="x", pady=(0, SPACE_SM))
        SecondaryButton(
            act_hdr.actions, "View All →", lambda: self.on_navigate("activity"), padx=10, pady=4, size=8
        ).pack(side="right")
        self.act_list = tk.Frame(act_card, bg=p.SURFACE)
        self.act_list.pack(fill="x")

        self.scroll.canvas.bind("<Configure>", lambda e: self._relayout(e.width), add="+")
        self._relayout(860)

    def _make_qa_card(self, title: str, sub: str, cmd):
        p = theme_mgr.palette
        card = tk.Frame(
            self.qa_grid,
            bg=p.CARD,
            padx=14,
            pady=10,
            cursor="hand2",
            highlightbackground=p.BORDER,
            highlightthickness=1,
        )
        t_lbl = tk.Label(card, text=title, bg=p.CARD, fg=p.FG, font=theme_mgr.font(10, bold=True), anchor="w")
        t_lbl.pack(fill="x")
        s_lbl = tk.Label(card, text=sub, bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8), anchor="w", justify="left")
        s_lbl.pack(fill="x", pady=(3, 0))
        for w in (card, t_lbl, s_lbl):
            w.configure(cursor="hand2")
            w.bind("<Button-1>", lambda _e, fn=cmd: fn())
        ui.bind_hover_surface(card, (t_lbl, s_lbl))
        return (card, t_lbl, s_lbl)

    def _relayout(self, width: int):
        w = max(280, int(width or 0))
        self.hero_meta.configure(wraplength=max(200, w - 340 if w >= 660 else w - 56))
        self._act_wrap_w = max(160, w - 180)

        stacked = w < 660
        if stacked != self._hero_stacked:
            self._hero_stacked = stacked
            self.hero_left.pack_forget()
            self.hero_right.pack_forget()
            if stacked:
                self.hero_left.pack(fill="x")
                self.hero_right.pack(fill="x", pady=(12, 0))
            else:
                self.hero_left.pack(side="left", fill="both", expand=True)
                self.hero_right.pack(side="right", padx=(SPACE_MD, 0))

        ov_cols = 3 if w >= 680 else 2
        if ov_cols != self._ov_cols_mode:
            self._ov_cols_mode = ov_cols
            for c_i in range(3):
                self.ov_grid.columnconfigure(c_i, weight=1 if c_i < ov_cols else 0)
            for idx, (card, _v, _s) in enumerate(self._ov_cards.values()):
                r, col = divmod(idx, ov_cols)
                px = (0, 6) if col == 0 else ((6, 0) if col == ov_cols - 1 else (3, 3))
                card.grid(row=r, column=col, sticky="nsew", padx=px, pady=(0, 8))

        cols = 3 if w >= 740 else (2 if w >= 460 else 1)
        if cols != self._cols_mode:
            self._cols_mode = cols
            for c_i in range(3):
                self.qa_grid.columnconfigure(c_i, weight=1 if c_i < cols else 0)
            for idx, (card, _t, s_lbl) in enumerate(self._qa_cards):
                r, col = divmod(idx, cols)
                px = (0, 0) if cols == 1 else ((0, 6) if col == 0 else ((6, 0) if col == cols - 1 else (4, 4)))
                card.grid(row=r, column=col, sticky="nsew", padx=px, pady=(0, 8))
                s_lbl.configure(wraplength=max(160, (w // cols) - 44))

    def _on_connect_or_disconnect(self):
        if self.ctrl.is_connected():
            if hasattr(self.ctrl, "disconnect_clients"):
                self.ctrl.disconnect_clients()
                self.on_toast("Disconnected current session", "warn")
        else:
            self.on_navigate("pairing")

    def _on_refresh_click(self):
        if hub.connected:
            hub.refresh_status()
        self.refresh()
        self.on_toast("Status refreshed", "info")

    def _ring_phone(self):
        if not hub.find_phone(not bool(hub.status.get("finding"))):
            self.on_toast("Connect your phone first to ring it", "warn")
        else:
            self.on_toast("Sending ring command to phone...", "info")

    def refresh(self):
        p = theme_mgr.palette
        connected = bool(self.ctrl.is_connected())
        names = self.ctrl.get_connected_names()
        devices = self.ctrl.get_devices()
        info = self.ctrl.get_pairing_info()
        conn = self.ctrl.get_connection_details() if hasattr(self.ctrl, "get_connection_details") else {}
        t_stats = self.ctrl.get_transfer_stats() if hasattr(self.ctrl, "get_transfer_stats") else {"active": 0, "total": 0}
        st = hub.status or {}

        batt = st.get("battery")
        batt_str = f"{batt}%{' ⚡' if st.get('charging') else ''}" if isinstance(batt, int) and batt >= 0 else "--"

        if connected:
            raw_who = ", ".join(names) if names else conn.get("name") or st.get("model") or "Phone"
            who, model_sub = friendly_device_name(raw_who)
            via = conn.get("via") or "LAN"
            via_friendly = "Internet Relay" if "relay" in via.lower() else "Home Wi-Fi (LAN)"
            enc_label = "TLS Encrypted" if info.get("tls_enabled") or "relay" in via.lower() else "Local"
            self.conn_badge.set_status("●  Connected", "good")
            self.conn_type_badge.set_status(f"{via_friendly}  •  {enc_label}", "info")
            self.hero_title.configure(text=who, fg=p.FG)
            sub_prefix = f"{model_sub}  •  " if model_sub else ""
            self.hero_meta.configure(
                text=f"{sub_prefix}{via_friendly}  •  {enc_label}  •  Session active  •  Battery: {batt_str}"
            )
            self.connect_btn.configure(text="⏏  Disconnect Session", bg=p.BAD_BG, fg=p.BAD_FG)
            self.connect_btn._base_bg = p.BAD_BG
        else:
            last_seen_dev = devices[0] if devices else None
            last_seen = (last_seen_dev.get("last_seen") or last_seen_dev.get("paired_at")) if last_seen_dev else "Never"
            self.conn_badge.set_status("○  Idle", "neutral")
            self.conn_type_badge.set_status(f"Relay: {info.get('relay_state', 'Disabled')}", "neutral")
            self.hero_title.configure(
                text=f"Ready — {len(devices)} paired device(s)" if devices else "No phone paired yet",
                fg=p.FG,
            )
            self.hero_meta.configure(
                text=f"Last connected: {last_seen}   •   {len(devices)} paired   •   Open Pairing for network details"
            )
            self.connect_btn.configure(text="⇄  Connection Details", bg=p.PRIMARY, fg=p.PRIMARY_FG)
            self.connect_btn._base_bg = p.PRIMARY

        # Update Overview cards with strictly real values (no raw IPs/model codes)
        d_card, d_val, d_sub = self._ov_cards["device"]
        if connected and names:
            f_dev, f_mod = friendly_device_name(names[0])
            d_val.configure(text=f_dev)
            d_sub.configure(text=f_mod or st.get("model") or "Live session")
        else:
            d_val.configure(text="Standby" if devices else "Unpaired")
            d_sub.configure(text=f"{len(devices)} saved")

        _bc, b_val, b_sub = self._ov_cards["battery"]
        b_val.configure(text=batt_str)
        b_sub.configure(text=("Charging" if st.get("charging") else ("On battery" if batt_str != "--" else "Offline")))

        _nc, n_val, n_sub = self._ov_cards["network"]
        if connected:
            via = conn.get("via") or "LAN"
            n_val.configure(text="Internet Relay" if "relay" in via.lower() else "Wi-Fi (LAN)")
            n_sub.configure(text="TLS • Session active")
        else:
            n_val.configure(text=info.get("relay_state", "Offline"))
            n_sub.configure(text="Ready to connect")

        unread = sum(int(t.get("unread", 0) or 0) for t in hub.threads)
        _mc, m_val, m_sub = self._ov_cards["messages"]
        m_val.configure(text=f"{unread} unread" if unread else f"{len(hub.threads)} chats")
        m_sub.configure(text="Synced from phone" if hub.connected else "Connect phone to sync")

        call_st = str((hub.call_state or {}).get("state", "idle")).capitalize()
        _cc, c_val, c_sub = self._ov_cards["calls"]
        c_val.configure(text=call_st if hub.connected else "Idle")
        c_sub.configure(text=(hub.call_state.get("name") or hub.call_state.get("number") or "No active call") if hub.connected else "Offline")

        _tc, t_val, t_sub = self._ov_cards["transfers"]
        active_t = int(t_stats.get("active", 0) or 0)
        total_t = int(t_stats.get("total", 0) or 0)
        t_val.configure(text=f"{active_t} active" if active_t else f"{total_t} done")
        t_sub.configure(text="Transferring..." if active_t else "Session file transfers")

        # Update Recent Activity
        for w in self.act_list.winfo_children():
            w.destroy()
        items = self.ctrl.get_activity(8) if hasattr(self.ctrl, "get_activity") else []
        if not items:
            EmptyState(
                self.act_list,
                "≡",
                "No recent activity yet",
                "Connections, file transfers, calls, and security actions appear here.",
                bg=p.SURFACE,
            ).pack(fill="x")
            return

        for item in list(reversed(items))[:6]:
            kind = str(item.get("kind", "")).lower()
            row = tk.Frame(self.act_list, bg=p.CARD, padx=12, pady=8, highlightbackground=p.BORDER, highlightthickness=1)
            row.pack(fill="x", pady=3)
            tone = "good" if "start" in kind or "send" in kind or "upload" in kind or "download" in kind else (
                "warn" if "end" in kind or "revoke" in kind else ("bad" if "error" in kind or "fail" in kind else "neutral")
            )
            StatusBadge(row, kind or "event", tone=tone, size=8).pack(side="left", padx=(0, SPACE_SM))
            tk.Label(
                row, text=str(item.get("ts", "")), bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8)
            ).pack(side="right", padx=(SPACE_SM, 0))
            det_lbl = tk.Label(
                row,
                text=str(item.get("detail", "")),
                bg=p.CARD,
                fg=p.FG,
                font=theme_mgr.font(9),
                anchor="w",
                justify="left",
                wraplength=self._act_wrap_w,
            )
            det_lbl.pack(side="left", fill="x", expand=True)
