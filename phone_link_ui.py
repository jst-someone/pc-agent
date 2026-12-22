"""
Phone Link UI (Windows): Mobile-styled Status, Messages, Calls and Photos for the linked Android phone.

Provides `PhoneLinkViews` (embedded directly inside the main PC Helper desktop app) as well as
`open_window()` for standalone window use. Communicates exclusively with `phone_link.hub`.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from phone_link import hub, mask_otp_codes
from ui.components import friendly_device_name
import win_ui as ui

log = logging.getLogger("phone_link_ui")

_window_lock = threading.Lock()
_window_open = False
_raise_request = threading.Event()

THUMB = 128


def _fmt_time(ms) -> str:
    try:
        ms = int(ms)
        if ms <= 0:
            return ""
        t = time.localtime(ms / 1000.0)
        if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d"):
            return time.strftime("%H:%M", t)
        return time.strftime("%d %b %H:%M", t)
    except Exception:
        return ""


def _fmt_day(ms) -> str:
    try:
        ms = int(ms)
        if ms <= 0:
            return ""
        t = time.localtime(ms / 1000.0)
        now = time.localtime()
        if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d", now):
            return "Today"
        yest = time.localtime(time.time() - 86400)
        if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d", yest):
            return "Yesterday"
        return time.strftime("%d %b %Y", t)
    except Exception:
        return ""


def _fmt_duration(sec) -> str:
    try:
        sec = int(sec)
    except Exception:
        return ""
    if sec <= 0:
        return "0:00"
    if sec >= 3600:
        return f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"
    return f"{sec // 60}:{sec % 60:02d}"


def _fmt_size(sz) -> str:
    try:
        b = int(sz)
    except Exception:
        return ""
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f} KB"
    return f"{b / (1024 * 1024):.1f} MB"


class PhoneLinkViews:
    """Builds and updates the 4 mobile-styled Phone Link screens inside host frames."""

    def __init__(
        self,
        root,
        page_phone,
        page_msgs,
        page_calls,
        page_photos,
        received_folder: Path | None = None,
        on_toast=None,
        on_select_tab=None,
        on_status_changed=None,
    ):
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk = tk, ttk
        self.root = root
        self.page_phone = page_phone
        self.page_msgs = page_msgs
        self.page_calls = page_calls
        self.page_photos = page_photos
        self.received_folder = received_folder
        self._on_toast_cb = on_toast
        self._on_select_tab_cb = on_select_tab
        self._on_status_changed_cb = on_status_changed

        self.photo_images: dict[int, object] = {}
        self.preview_images: dict[int, object] = {}
        self.avatar_cache: dict[tuple[int, str], object] = {}
        self.selected_photo: int | None = None
        self.selected_address: str | None = None
        self.compose_new = False
        self.call_filter = "all"

        self._thread_hitboxes: list[tuple[int, int, str]] = []
        self._call_hitboxes: list[tuple[int, int, int, int, str, str]] = []
        self._photo_slots: list[tuple[int, int, int, int, int]] = []
        self._phone_cols_mode: int | None = None
        self._msg_narrow: bool | None = None
        self._msg_show_chat = False
        self._calls_narrow: bool | None = None
        self._calls_pane = "recent"
        self._photos_narrow: bool | None = None
        self._last_conv_sig: tuple | None = None
        self._otp_revealed_addr: str | None = None

        self._build_status()
        self._build_messages()
        self._build_calls()
        self._build_photos()

    def _label(self, parent, text="", fg=None, size=10, bold=False, bg=None, **kw):
        font = ("Segoe UI", size, "bold" if bold else "normal")
        return self.tk.Label(
            parent,
            text=text,
            fg=ui.FG if fg is None else fg,
            bg=ui.BG if bg is None else bg,
            font=font,
            anchor="w",
            **kw,
        )

    def _show_toast(self, text: str, color: str | None = None):
        if self._on_toast_cb is not None:
            self._on_toast_cb(text, ui.MUTED if color is None else color)

    def _switch_tab(self, key: str):
        if self._on_select_tab_cb is not None:
            self._on_select_tab_cb(key)

    def _get_avatar(self, size: int, label: str):
        key = (size, label or "?")
        img = self.avatar_cache.get(key)
        if img is None:
            img = ui.make_avatar_image(size, label or "?", master=self.root)
            if img is not None:
                if len(self.avatar_cache) > 200:
                    self.avatar_cache.clear()
                self.avatar_cache[key] = img
        return img

    @staticmethod
    def _error_text(feature: str, err: str) -> str:
        if err == "disabled":
            return f"{feature} is switched off in the phone app (Settings > Phone Link)."
        if err == "permission":
            return f"{feature}: Android permission not granted yet. Toggle it in the phone app (Settings > Phone Link)."
        return f"{feature}: {err}"

    def apply_event(self, ev: str):
        if ev in ("connection", "status", "error"):
            self.refresh_status()
        if ev in ("sms_threads", "connection"):
            self.refresh_threads()
        if ev in ("sms_thread",):
            self.refresh_conversation()
        if ev in ("calls", "call_state", "connection"):
            self.refresh_calls()
        if ev in ("photos", "thumb"):
            self.refresh_photos()
        if ev == "result":
            r = hub.last_result
            if r:
                ok = bool(r.get("ok"))
                kind = r.get("kind", "")
                if ok and kind == "photo_send":
                    msg = f"Saved photo '{r.get('name') or 'photo'}' to Documents\\Remote PC"
                elif ok:
                    msg = "Done ✓"
                else:
                    msg = f"Failed: {r.get('error') or 'unknown error'}"
                self._show_toast(msg, ui.GOOD if ok else ui.BAD)
        if self._on_status_changed_cb is not None:
            self._on_status_changed_cb()

    def refresh_all(self):
        self.refresh_status()
        self.refresh_threads()
        self.refresh_conversation()
        self.refresh_calls()
        self.refresh_photos()

    def ensure_tab_loaded(self, key: str):
        if not hub.connected:
            return
        if key == "messages" and not hub.threads:
            hub.load_sms_threads()
        elif key == "calls" and not hub.calls:
            hub.load_calls()
        elif key == "photos" and not hub.photos:
            hub.load_photos()

    # ------------------------------------------------------------------ Phone tab

    def _build_status(self):
        tk = self.tk
        self._phone_scroll = ui.ScrollableFrame(self.page_phone, bg=ui.BG)
        self._phone_scroll.pack(fill="both", expand=True)

        center = tk.Frame(self._phone_scroll.inner, bg=ui.BG, padx=10, pady=6)
        center.pack(fill="both", expand=True)

        hero = tk.Frame(center, bg=ui.CARD, padx=18, pady=16, highlightbackground=ui.BORDER, highlightthickness=1)
        hero.pack(fill="x", pady=(4, 12))

        self.batt_canvas = tk.Canvas(hero, width=104, height=104, bg=ui.CARD, highlightthickness=0)
        self.batt_canvas.pack(side="left", padx=(0, 16))

        info = tk.Frame(hero, bg=ui.CARD)
        info.pack(side="left", fill="both", expand=True)
        self.st_model = self._label(info, "No phone linked", size=15, bold=True, bg=ui.CARD)
        self.st_model.pack(fill="x")
        self.st_sub = self._label(info, "Open PC Helper on your phone to link", size=10, fg=ui.MUTED, bg=ui.CARD)
        self.st_sub.pack(fill="x", pady=(2, 8))
        info.bind(
            "<Configure>",
            lambda e: (
                self.st_model.configure(wraplength=max(160, int(e.width) - 12)),
                self.st_sub.configure(wraplength=max(160, int(e.width) - 12)),
            ),
            add="+",
        )

        chips = tk.Frame(info, bg=ui.CARD)
        chips.pack(fill="x")
        self.chip_net = tk.Label(chips, text="Network: --", bg=ui.SURFACE, fg=ui.FG, font=("Segoe UI", 9), padx=8, pady=4)
        self.chip_net.pack(side="left", padx=(0, 6), pady=2)
        self.chip_ringer = tk.Label(chips, text="Sound: --", bg=ui.SURFACE, fg=ui.FG, font=("Segoe UI", 9), padx=8, pady=4)
        self.chip_ringer.pack(side="left", padx=(0, 6), pady=2)
        self.chip_dnd = tk.Label(chips, text="DND: --", bg=ui.SURFACE, fg=ui.FG, font=("Segoe UI", 9), padx=8, pady=4)
        self.chip_dnd.pack(side="left", pady=2)

        tiles = tk.Frame(center, bg=ui.BG)
        tiles.pack(fill="x", pady=(0, 12))
        self._phone_tiles_frame = tiles

        self.tile_ring = self._make_tile(tiles, 0, 0, "◎  Ring My Phone", "Play loud alarm to find phone", self.toggle_ring, hover=False)
        self.tile_dnd = self._make_tile(tiles, 0, 1, "◐  Do Not Disturb", "Silence calls & notifications", self.toggle_dnd, hover=False)
        self.tile_msgs = self._make_tile(tiles, 1, 0, "◈  Messages", "Read & reply to SMS on PC", lambda: self._switch_tab("messages"))
        self.tile_photos = self._make_tile(tiles, 1, 1, "◫  Recent Photos", "Browse & save phone photos", lambda: self._switch_tab("photos"))
        self._phone_tile_cards = [self.tile_ring, self.tile_dnd, self.tile_msgs, self.tile_photos]

        feat_card = tk.Frame(center, bg=ui.CARD, padx=18, pady=14, highlightbackground=ui.BORDER, highlightthickness=1)
        feat_card.pack(fill="x", pady=(0, 8))
        top_f = tk.Frame(feat_card, bg=ui.CARD)
        top_f.pack(fill="x", pady=(0, 8))
        self._label(top_f, "Phone Link Features", size=11, bold=True, bg=ui.CARD).pack(side="left")
        ui.flat_btn(top_f, "↻ Refresh", hub.refresh_status, bg=ui.SURFACE, padx=10, pady=4, size=9).pack(side="right")

        self.feat_labels: dict[str, tk.Label] = {}
        grid_f = tk.Frame(feat_card, bg=ui.CARD)
        grid_f.pack(fill="x")
        self._phone_feat_grid = grid_f
        for idx, (key, title) in enumerate((
            ("status", "Status & Battery"),
            ("sms", "Messages"),
            ("send_sms", "Send SMS"),
            ("calls", "Call Log"),
            ("call_control", "Answer / Dial"),
            ("photos", "Photos"),
        )):
            lbl = tk.Label(grid_f, text=f"○  {title}", bg=ui.SURFACE, fg=ui.MUTED, font=("Segoe UI", 9), padx=10, pady=5, anchor="w")
            self.feat_labels[key] = lbl

        self.st_hint = self._label(
            feat_card,
            "Enable individual permissions inside the mobile app under Settings > Phone Link.",
            size=9,
            fg=ui.MUTED,
            bg=ui.CARD,
        )
        self.st_hint.pack(fill="x", pady=(6, 0))
        self._phone_scroll.canvas.bind("<Configure>", lambda e: self._relayout_status(e.width), add="+")
        self._relayout_status(720)

    def _relayout_status(self, width: int):
        w = max(320, int(width or 0))
        self.st_sub.configure(wraplength=max(200, w - 180))
        self.st_hint.configure(wraplength=max(240, w - 70))
        cols = 1 if w < 520 else 2
        if cols == self._phone_cols_mode:
            return
        self._phone_cols_mode = cols

        for c in range(2):
            self._phone_tiles_frame.columnconfigure(c, weight=1 if c < cols else 0)
        for idx, (card, _t, _s) in enumerate(self._phone_tile_cards):
            r, col = (idx, 0) if cols == 1 else divmod(idx, 2)
            px = (0, 0) if cols == 1 else ((0, 6) if col == 0 else (6, 0))
            card.grid(row=r, column=col, sticky="ew", padx=px, pady=(0, 8))

        f_cols = 2 if cols == 1 else 3
        for c in range(3):
            self._phone_feat_grid.columnconfigure(c, weight=1 if c < f_cols else 0)
        for idx, lbl in enumerate(self.feat_labels.values()):
            r, col = divmod(idx, f_cols)
            lbl.grid(row=r, column=col, sticky="ew", padx=(0, 6), pady=(0, 6))

    def _make_tile(self, parent, row: int, col: int, title: str, sub: str, cmd, hover: bool = True):
        tk = self.tk
        card = tk.Frame(parent, bg=ui.CARD, padx=14, pady=12, cursor="hand2", highlightbackground=ui.BORDER, highlightthickness=1)
        card.grid(row=row, column=col, sticky="ew", padx=(0 if col == 0 else 6, 6 if col == 0 else 0), pady=(0, 10))
        t_lbl = self._label(card, title, size=11, bold=True, bg=ui.CARD)
        t_lbl.pack(fill="x")
        s_lbl = self._label(card, sub, size=9, fg=ui.MUTED, bg=ui.CARD)
        s_lbl.pack(fill="x", pady=(2, 0))
        for w in (card, t_lbl, s_lbl):
            w.configure(cursor="hand2")
            w.bind("<Button-1>", lambda _e, fn=cmd: fn())
        if hover:
            ui.bind_hover_surface(card, (t_lbl, s_lbl))
        return (card, t_lbl, s_lbl)

    def _draw_battery_ring(self, pct: int | None, charging: bool):
        c = self.batt_canvas
        c.delete("all")
        c.create_oval(10, 10, 94, 94, outline=ui.SURFACE, width=9)
        if pct is not None and pct >= 0:
            color = ui.GOOD if pct > 30 else (ui.WARN if pct > 15 else ui.BAD)
            extent = -(max(1, min(100, pct)) * 3.6)
            c.create_arc(10, 10, 94, 94, start=90, extent=extent, style="arc", outline=color, width=9)
            label = f"{pct}%"
            sub = "⚡ Charging" if charging else "Battery"
        else:
            label = "--"
            sub = "Offline" if not hub.connected else "Unknown"
        c.create_text(52, 46, text=label, fill=ui.FG, font=("Segoe UI", 16, "bold"))
        c.create_text(52, 68, text=sub, fill=ui.MUTED, font=("Segoe UI", 8))

    def toggle_ring(self):
        if not hub.find_phone(not bool(hub.status.get("finding"))):
            self._show_toast("Phone not connected", ui.BAD)

    def toggle_dnd(self):
        if not hub.set_dnd(not bool(hub.status.get("dnd"))):
            self._show_toast("Phone not connected", ui.BAD)

    def refresh_status(self):
        st = hub.status
        if not hub.connected:
            self.st_model.configure(text="No phone connected right now")
            self.st_sub.configure(text="Open PC Helper on your phone once; it reconnects automatically on LAN or Relay.")
            self.chip_net.configure(text="Network: --")
            self.chip_ringer.configure(text="Sound: --")
            self.chip_dnd.configure(text="DND: --", fg=ui.FG)
            self._draw_battery_ring(None, False)
            titles = {"status": "Status & Battery", "sms": "Messages", "send_sms": "Send SMS", "calls": "Call Log", "call_control": "Answer / Dial", "photos": "Photos"}
            for key, lbl in self.feat_labels.items():
                lbl.configure(text=f"○  {titles[key]}", fg=ui.MUTED)
            return

        raw_model = st.get("model") or "Android Phone"
        friendly_who, model_sub = friendly_device_name(raw_model)
        android_v = st.get("android")
        b = st.get("battery", -1)
        charging = bool(st.get("charging"))
        net = str(st.get("network", "unknown")).capitalize()
        ringer = str(st.get("ringer", "normal")).capitalize()
        dnd_on = bool(st.get("dnd"))
        finding = bool(st.get("finding"))

        self.st_model.configure(text=friendly_who)
        sub_parts = [p for p in (model_sub, f"Android {android_v}" if android_v else "", "Linked and active") if p]
        self.st_sub.configure(text=" • ".join(sub_parts))
        self.chip_net.configure(text=f"◈ {net}")
        self.chip_ringer.configure(text=f"◎ {ringer}")
        self.chip_dnd.configure(text=f"◐ DND {'On' if dnd_on else 'Off'}", fg=ui.WARN if dnd_on else ui.FG)
        self._draw_battery_ring(b if isinstance(b, int) else None, charging)

        card, t_lbl, s_lbl = self.tile_ring
        if finding:
            card.configure(bg=ui.GOOD_BG)
            t_lbl.configure(text="◎  Stop Ringing", bg=ui.GOOD_BG, fg=ui.GOOD)
            s_lbl.configure(text="Phone alarm is currently ringing", bg=ui.GOOD_BG)
        else:
            card.configure(bg=ui.CARD)
            t_lbl.configure(text="◎  Ring My Phone", bg=ui.CARD, fg=ui.FG)
            s_lbl.configure(text="Play loud alarm to find phone", bg=ui.CARD)

        d_card, d_t, d_s = self.tile_dnd
        if dnd_on:
            dnd_bg = ui.ACCENT_SOFT
            d_card.configure(bg=dnd_bg)
            d_t.configure(text="◐  Do Not Disturb: ON", bg=dnd_bg, fg=ui.ACCENT)
            d_s.configure(text="Tap to turn Do Not Disturb off", bg=dnd_bg)
        else:
            d_card.configure(bg=ui.CARD)
            d_t.configure(text="◐  Do Not Disturb: OFF", bg=ui.CARD, fg=ui.FG)
            d_s.configure(text="Silence calls & notifications", bg=ui.CARD)

        feats = st.get("features") or {}
        titles = {"status": "Status & Battery", "sms": "Messages", "send_sms": "Send SMS", "calls": "Call Log", "call_control": "Answer / Dial", "photos": "Photos"}
        for key, lbl in self.feat_labels.items():
            ready = True if key == "status" else bool(feats.get(key))
            lbl.configure(text=f"{'✓' if ready else '○'}  {titles[key]}", fg=ui.GOOD if ready else ui.MUTED)

        err = hub.last_error.get("status")
        if err == "disabled":
            self._show_toast("Phone status is switched off in the phone app (Settings > Phone Link).", ui.BAD)

    # ------------------------------------------------------------------ Messages tab

    def _build_messages(self):
        tk, ttk = self.tk, self.ttk
        f = self.page_msgs

        left = tk.Frame(f, bg=ui.SURFACE, width=290, highlightbackground=ui.BORDER, highlightthickness=1)
        left.pack(side="left", fill="y", padx=(0, 12))
        left.pack_propagate(False)
        self._msg_left = left

        l_head = tk.Frame(left, bg=ui.SURFACE, padx=14, pady=12)
        l_head.pack(fill="x")
        self._label(l_head, "Chats", size=13, bold=True, bg=ui.SURFACE).pack(side="left")
        ui.flat_btn(l_head, "↻", lambda: hub.load_sms_threads(), bg=ui.CARD, padx=9, pady=4, size=9).pack(side="right")
        ui.flat_btn(l_head, "+ New", self._new_message_compose, bg=ui.PRIMARY, fg="#FFFFFF", padx=11, pady=4, size=9, bold=True).pack(side="right", padx=(0, 6))

        search_outer = tk.Frame(left, bg=ui.SURFACE, padx=12)
        search_outer.pack(fill="x", pady=(0, 8))
        search_box = tk.Frame(search_outer, bg=ui.CARD, padx=8, pady=3, highlightbackground=ui.BORDER, highlightthickness=1)
        search_box.pack(fill="x")
        tk.Label(search_box, text="⌕", bg=ui.CARD, fg=ui.MUTED, font=("Segoe UI", 10)).pack(side="left", padx=(0, 4))
        self.msg_search_var = tk.StringVar()
        search_entry = tk.Entry(
            search_box,
            textvariable=self.msg_search_var,
            bg=ui.CARD,
            fg=ui.FG,
            insertbackground=ui.FG,
            relief="flat",
            font=("Segoe UI", 9),
        )
        search_entry.pack(side="left", fill="x", expand=True, ipady=4)
        search_entry.bind("<FocusIn>", lambda _e: search_box.configure(highlightbackground=ui.ACCENT), add="+")
        search_entry.bind("<FocusOut>", lambda _e: search_box.configure(highlightbackground=ui.BORDER), add="+")
        self._bind_placeholder(search_entry, self.msg_search_var, "Search conversations...")

        t_wrap = tk.Frame(left, bg=ui.SURFACE)
        t_wrap.pack(fill="both", expand=True)
        self.thread_canvas = tk.Canvas(t_wrap, bg=ui.SURFACE, highlightthickness=0)
        t_sb = ttk.Scrollbar(t_wrap, orient="vertical", command=self.thread_canvas.yview)
        self.thread_canvas.configure(yscrollcommand=t_sb.set)
        t_sb.pack(side="right", fill="y")
        self.thread_canvas.pack(side="left", fill="both", expand=True)
        self.thread_canvas.bind("<Button-1>", self._on_thread_canvas_click)
        self.thread_canvas.bind("<Configure>", lambda _e: self.refresh_threads())
        self.thread_canvas.bind("<MouseWheel>", lambda e: self.thread_canvas.yview_scroll(int(-e.delta / 120), "units"))
        self.msg_search_var.trace_add("write", lambda *_: self.refresh_threads())

        right = tk.Frame(f, bg=ui.SURFACE, highlightbackground=ui.BORDER, highlightthickness=1)
        right.pack(side="left", fill="both", expand=True)
        self._msg_right = right

        chat_hdr = tk.Frame(right, bg=ui.CARD, padx=16, pady=11)
        chat_hdr.pack(fill="x")
        self._msg_chat_hdr = chat_hdr
        self._msg_hdr_sep = tk.Frame(right, bg=ui.BORDER, height=1)
        self._msg_hdr_sep.pack(fill="x")

        self._msg_back_btn = ui.flat_btn(chat_hdr, "← Back", self._msg_go_back, bg=ui.SURFACE, padx=10, pady=4, size=9, bold=True)
        self.chat_avatar_lbl = tk.Label(chat_hdr, bg=ui.CARD)
        self.chat_avatar_lbl.pack(side="left", padx=(0, 10))
        hdr_text = tk.Frame(chat_hdr, bg=ui.CARD)
        hdr_text.pack(side="left", fill="x", expand=True)
        self.msg_title = self._label(hdr_text, "Messages", size=12, bold=True, bg=ui.CARD)
        self.msg_title.pack(fill="x")
        self.msg_subtitle = self._label(hdr_text, "Choose a conversation or tap + New", size=8, fg=ui.MUTED, bg=ui.CARD)
        self.msg_subtitle.pack(fill="x")

        self._msg_call_btn = ui.flat_btn(chat_hdr, "✆ Call", self._call_current_chat, bg=ui.GOOD, fg="#FFFFFF", padx=12, pady=5, size=9, bold=True)
        self._msg_call_btn.pack(side="right")
        self._msg_show_code_btn = ui.flat_btn(chat_hdr, "Show code", self._toggle_reveal_otp, bg=ui.SURFACE, fg=ui.FG, padx=10, pady=5, size=9, bold=True)
        self._msg_show_code_btn.pack(side="right", padx=(0, 6))

        # Shown ONLY when composing a new message (+ New)
        self.to_row = tk.Frame(right, bg=ui.SURFACE, padx=16, pady=8)
        self._label(self.to_row, "To:", size=9, bold=True, fg=ui.MUTED, bg=ui.SURFACE).pack(side="left", padx=(0, 8))
        to_box = tk.Frame(self.to_row, bg=ui.CARD, padx=10, pady=3, highlightbackground=ui.BORDER, highlightthickness=1)
        to_box.pack(side="left", fill="x", expand=True)
        self.to_var = tk.StringVar()
        self.to_entry = tk.Entry(
            to_box,
            textvariable=self.to_var,
            bg=ui.CARD,
            fg=ui.FG,
            insertbackground=ui.FG,
            relief="flat",
            font=("Segoe UI", 10),
        )
        self.to_entry.pack(fill="x", ipady=3)
        self.to_entry.bind("<FocusIn>", lambda _e: to_box.configure(highlightbackground=ui.ACCENT), add="+")
        self.to_entry.bind("<FocusOut>", lambda _e: to_box.configure(highlightbackground=ui.BORDER), add="+")

        c_wrap = tk.Frame(right, bg=ui.BG)
        c_wrap.pack(fill="both", expand=True)
        self._msg_c_wrap = c_wrap
        self.msg_canvas = tk.Canvas(c_wrap, bg=ui.BG, highlightthickness=0)
        m_sb = ttk.Scrollbar(c_wrap, orient="vertical", command=self.msg_canvas.yview)
        self.msg_canvas.configure(yscrollcommand=m_sb.set)
        m_sb.pack(side="right", fill="y")
        self.msg_canvas.pack(side="left", fill="both", expand=True)
        self.msg_canvas.bind("<Configure>", lambda _e: self.refresh_conversation(keep_scroll=True))
        self.msg_canvas.bind("<MouseWheel>", lambda e: self.msg_canvas.yview_scroll(int(-e.delta / 120), "units"))

        tk.Frame(right, bg=ui.BORDER, height=1).pack(fill="x")
        comp = tk.Frame(right, bg=ui.SURFACE, padx=14, pady=10)
        comp.pack(fill="x")
        input_pill = tk.Frame(comp, bg=ui.CARD, padx=12, pady=3, highlightbackground=ui.BORDER, highlightthickness=1)
        input_pill.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.body_var = tk.StringVar()
        self.msg_entry = tk.Entry(
            input_pill,
            textvariable=self.body_var,
            bg=ui.CARD,
            fg=ui.FG,
            insertbackground=ui.FG,
            relief="flat",
            font=("Segoe UI", 10),
        )
        self.msg_entry.pack(fill="x", ipady=6)
        self.msg_entry.bind("<FocusIn>", lambda _e: input_pill.configure(highlightbackground=ui.ACCENT), add="+")
        self.msg_entry.bind("<FocusOut>", lambda _e: input_pill.configure(highlightbackground=ui.BORDER), add="+")
        self.msg_entry.bind("<Return>", lambda _e: self._send_sms())
        self._bind_placeholder(self.msg_entry, self.body_var, "Type a message...")
        self._msg_send_btn = ui.flat_btn(comp, "Send  ➤", self._send_sms, bg=ui.PRIMARY, fg="#FFFFFF", padx=16, pady=8, size=10, bold=True)
        self._msg_send_btn.pack(side="right")
        self.to_var.trace_add("write", lambda *_: self._sync_msg_compose_state())
        self._sync_msg_compose_state()
        f.bind("<Configure>", lambda e: self._relayout_messages(e.width), add="+")

    def _sync_msg_compose_state(self):
        has_chat = bool(self.selected_address or self.compose_new)
        has_target = bool(self.selected_address or (self.compose_new and self.to_var.get().strip()))
        try:
            self.msg_entry.configure(state="normal" if has_chat else "disabled")
            self._msg_send_btn.configure(state="normal" if has_chat else "disabled")
            if has_target:
                self._msg_call_btn.pack(side="right")
                self._msg_call_btn.configure(state="normal")
            else:
                self._msg_call_btn.configure(state="disabled")
                self._msg_call_btn.pack_forget()
        except Exception:
            pass

    def _msg_go_back(self):
        self._msg_show_chat = False
        self._relayout_messages(self.page_msgs.winfo_width(), force=True)

    def _relayout_messages(self, width: int, force: bool = False):
        if width < 80:
            return
        narrow = width < 640
        if not force and narrow == self._msg_narrow:
            return
        self._msg_narrow = narrow
        self._msg_left.pack_forget()
        self._msg_right.pack_forget()
        if narrow:
            if self._msg_show_chat:
                self._msg_back_btn.pack(side="left", padx=(0, 10), before=self.chat_avatar_lbl)
                self._msg_right.pack(fill="both", expand=True)
            else:
                self._msg_back_btn.pack_forget()
                self._msg_left.pack_propagate(True)
                self._msg_left.pack(fill="both", expand=True)
        else:
            self._msg_back_btn.pack_forget()
            self._msg_left.configure(width=270 if width < 780 else 300)
            self._msg_left.pack_propagate(False)
            self._msg_left.pack(side="left", fill="y", padx=(0, 12))
            self._msg_right.pack(side="left", fill="both", expand=True)

    @staticmethod
    def _bind_placeholder(entry, var, placeholder: str):
        entry._ph = placeholder
        var.set(placeholder)
        entry.configure(fg=ui.SUBTLE)

        def on_in(_e):
            if var.get() == placeholder:
                var.set("")
                entry.configure(fg=ui.FG)

        def on_out(_e):
            if not var.get().strip():
                var.set(placeholder)
                entry.configure(fg=ui.SUBTLE)

        entry.bind("<FocusIn>", on_in)
        entry.bind("<FocusOut>", on_out)

    def _new_message_compose(self):
        self.compose_new = True
        self._msg_show_chat = True
        self._otp_revealed_addr = None
        self.selected_address = None
        self.to_var.set("")
        if not self.to_row.winfo_ismapped():
            self.to_row.pack(fill="x", before=self._msg_c_wrap)
        self.msg_title.configure(text="New Message")
        self.msg_subtitle.configure(text="Enter recipient phone number below")
        self.chat_avatar_lbl.configure(image="")
        if self._msg_narrow:
            self._relayout_messages(self.page_msgs.winfo_width(), force=True)
        self._sync_msg_compose_state()
        self.refresh_threads()
        self.refresh_conversation()
        self.to_entry.focus_set()

    def _toggle_reveal_otp(self):
        addr = self.selected_address
        if not addr:
            return
        if self._otp_revealed_addr == addr:
            self._otp_revealed_addr = None
            hub.load_sms_thread(addr, reveal_otp=False)
        else:
            self._otp_revealed_addr = addr
            hub.load_sms_thread(addr, reveal_otp=True)
        self.refresh_conversation(keep_scroll=True)

    def _call_current_chat(self):
        num = (self.to_var.get() or self.selected_address or "").strip()
        if not num:
            self._show_toast("Select a conversation or enter a number first", ui.WARN)
            return
        self.dial_var.set(num)
        self._dial(num)
        self._switch_tab("calls")

    def refresh_threads(self):
        c = self.thread_canvas
        c.delete("all")
        self._thread_hitboxes = []
        w = max(250, c.winfo_width())
        raw_q = (self.msg_search_var.get() or "").strip()
        query = "" if raw_q == "Search conversations..." else raw_q.lower()

        threads = hub.threads
        if query:
            threads = [
                t for t in threads
                if query in (t.get("name") or "").lower()
                or query in (t.get("address") or "").lower()
                or query in mask_otp_codes(t.get("snippet") or "").lower()
            ]

        if not threads:
            msg = (
                "No matching conversations"
                if query
                else ("Loading conversations..." if hub.connected and not hub.last_error.get("sms") else "Connect phone to view messages")
            )
            c.create_text(w // 2, 120, text=msg, fill=ui.MUTED, font=("Segoe UI", 10), width=w - 32, justify="center")
            c.configure(scrollregion=(0, 0, w, 240))
            err = hub.last_error.get("sms")
            if err:
                self._show_toast(self._error_text("Messages", err), ui.BAD)
            elif hub.connected and not hub.threads and not err:
                hub.load_sms_threads()
            return

        import tkinter.font as tkfont

        f_name = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        f_time = tkfont.Font(family="Segoe UI", size=8)
        f_snip = tkfont.Font(family="Segoe UI", size=9)

        def _fit_px(text: str, fnt: tkfont.Font, avail_px: int) -> str:
            if not text or avail_px <= 16:
                return ""
            if fnt.measure(text) <= avail_px:
                return text
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if fnt.measure(text[:mid] + "…") <= avail_px:
                    lo = mid
                else:
                    hi = mid - 1
            return (text[:lo] + "…") if lo > 0 else "…"

        name_h = max(16, int(f_name.metrics("linespace")))
        snip_h = max(14, int(f_snip.metrics("linespace")))
        time_h = max(12, int(f_time.metrics("linespace")))
        scale = max(1.0, name_h / 18.0)
        row_pad = max(10, int(round(10 * scale)))
        row_gap = max(6, int(round(6 * scale)))
        mid_gap = max(4, int(round(4 * scale)))
        line1_off = row_pad + name_h // 2
        line2_off = row_pad + name_h + mid_gap + snip_h // 2
        card_h = row_pad + name_h + mid_gap + snip_h + row_pad
        row_h = card_h + row_gap
        av_size = max(36, min(58, int(round(42 * min(scale, 1.4)))))
        av_cx = 16 + av_size // 2
        text_x = 16 + av_size + 12

        y = 8
        for t in threads:
            addr = t["address"]
            name = (t.get("name") or addr or "").replace("\n", " ").strip()
            snippet = mask_otp_codes((t.get("snippet") or "").replace("\n", " ").strip())
            unread = int(t.get("unread", 0) or 0)
            ts = _fmt_time(t.get("date"))
            is_sel = addr == self.selected_address

            fill = ui.CARD_HOVER if is_sel else ui.SURFACE
            outline = ui.ACCENT if is_sel else ""
            ui.draw_round_rect(c, 8, y, w - 10, y + card_h, 12, fill=fill, outline=outline, width=1.5 if is_sel else 0)
            if is_sel:
                c.create_rectangle(8, y + 12, 12, y + card_h - 12, fill=ui.ACCENT, outline="")

            av = self._get_avatar(av_size, name)
            if av is not None:
                c.create_image(av_cx, y + card_h // 2, image=av)

            ts_w = f_time.measure(ts) if ts else 0
            name_avail = max(60, (w - 22 - ts_w - 10) - text_x)
            disp_name = _fit_px(name, f_name, name_avail)
            c.create_text(text_x, y + line1_off, anchor="w", text=disp_name, fill=ui.FG, font=("Segoe UI", 10, "bold"))
            if ts:
                c.create_text(w - 18, y + line1_off, anchor="e", text=ts, fill=ui.ACCENT if unread else ui.MUTED, font=("Segoe UI", 8, "bold" if unread else "normal"))

            badge_text = str(min(99, unread)) if unread > 0 else ""
            badge_w = max(int(round(22 * scale)), f_time.measure(badge_text) + 12) if unread > 0 else 0
            badge_reserve = (badge_w + 22) if unread > 0 else 18
            snip_avail = max(60, (w - badge_reserve) - text_x)
            disp_snip = _fit_px(snippet or "(No text)", f_snip, snip_avail)
            c.create_text(text_x, y + line2_off, anchor="w", text=disp_snip, fill=ui.FG if unread else ui.MUTED, font=("Segoe UI", 9, "bold" if unread else "normal"))

            if unread > 0:
                rx = max(10, badge_w // 2)
                ry = max(9, time_h // 2 + 2)
                bx = w - 18 - rx
                by = y + line2_off
                c.create_oval(bx - rx, by - ry, bx + rx, by + ry, fill=ui.PRIMARY, outline="")
                c.create_text(bx, by, text=badge_text, fill="#FFFFFF", font=("Segoe UI", 8, "bold"))

            self._thread_hitboxes.append((y, y + card_h, addr))
            y += row_h

        c.configure(scrollregion=(0, 0, w, y + 8))
        err = hub.last_error.get("sms")
        if err:
            self._show_toast(self._error_text("Messages", err), ui.BAD)

    def _on_thread_canvas_click(self, event):
        y = self.thread_canvas.canvasy(event.y)
        for y0, y1, addr in self._thread_hitboxes:
            if y0 <= y <= y1:
                self.compose_new = False
                self._msg_show_chat = True
                if self._otp_revealed_addr != addr:
                    self._otp_revealed_addr = None
                self.to_row.pack_forget() if self.to_row.winfo_ismapped() else None
                self.selected_address = addr
                self.to_var.set(addr)
                self._sync_msg_compose_state()
                for t in hub.threads:
                    if t.get("address") == addr:
                        t["unread"] = 0
                hub.load_sms_thread(addr)
                if self._msg_narrow:
                    self._relayout_messages(self.page_msgs.winfo_width(), force=True)
                self.refresh_threads()
                self.refresh_conversation()
                if self._on_status_changed_cb is not None:
                    self._on_status_changed_cb()
                return

    def search_threads(self, query: str):
        q = (query or "").strip()
        if q:
            self.msg_search_var.set(q)
            self.refresh_threads()

    def refresh_conversation(self, keep_scroll: bool = False):
        c = self.msg_canvas
        w = max(180, c.winfo_width())
        addr = self.selected_address
        otp_revealed = bool(addr and self._otp_revealed_addr == addr)
        if hasattr(self, "_msg_show_code_btn"):
            self._msg_show_code_btn.configure(text="Hide code" if otp_revealed else "Show code")
        msgs = hub.messages.get(addr, []) if addr else []
        last_m = msgs[-1] if msgs else {}
        sig = (
            addr,
            otp_revealed,
            self.compose_new,
            w,
            len(msgs),
            last_m.get("id"),
            last_m.get("pending"),
            last_m.get("failed"),
            ui.BG,
            ui.BUBBLE_OUT,
        )
        if sig == self._last_conv_sig:
            return
        self._last_conv_sig = sig

        prev_y = c.yview()[0] if keep_scroll else 1.0
        c.delete("all")

        if not addr:
            self._sync_msg_compose_state()
            av = self._get_avatar(36, self.to_var.get().strip() or "+")
            if self.compose_new and av is not None:
                self.chat_avatar_lbl.configure(image=av)
            else:
                self.chat_avatar_lbl.configure(image="")
            msg = "Enter a phone number above and write your message below" if self.compose_new else "Select a conversation to start messaging"
            c.create_text(w // 2, 140, text=msg, fill=ui.MUTED, font=("Segoe UI", 10), width=max(140, w - 40), justify="center")
            c.configure(scrollregion=(0, 0, w, 280))
            return

        self._sync_msg_compose_state()
        name = next((t.get("name") for t in hub.threads if t.get("address") == addr), "") or addr
        self.msg_title.configure(text=name)
        self.msg_subtitle.configure(text=f"{addr}  •  SMS" if name != addr else "SMS Conversation")
        av = self._get_avatar(38, name)
        if av is not None:
            self.chat_avatar_lbl.configure(image=av)

        if not msgs:
            c.create_text(w // 2, 140, text="Loading messages...", fill=ui.MUTED, font=("Segoe UI", 10))
            c.configure(scrollregion=(0, 0, w, 280))
            return

        y = 14
        last_day = ""
        max_bubble_w = max(140, min(460, int(w * 0.68)))
        pad_x = 14
        pad_y = 9
        mini_av = self._get_avatar(24, name)

        for idx, m in enumerate(msgs):
            day = _fmt_day(m.get("date"))
            if day and day != last_day:
                last_day = day
                pill_w = max(78, len(day) * 7 + 20)
                ui.draw_round_rect(c, (w - pill_w) // 2, y, (w + pill_w) // 2, y + 24, 12, fill=ui.CARD)
                c.create_text(w // 2, y + 12, text=day, fill=ui.MUTED, font=("Segoe UI", 8, "bold"))
                y += 34

            out = bool(m.get("out"))
            failed = bool(m.get("failed"))
            pending = bool(m.get("pending"))
            prev_out = bool(msgs[idx - 1].get("out")) if idx > 0 else None
            next_out = bool(msgs[idx + 1].get("out")) if idx + 1 < len(msgs) else None
            same_as_next = next_out is not None and next_out == out and _fmt_day(msgs[idx + 1].get("date")) == day

            raw_body = str(m.get("body", "") or "").strip() or " "
            body = raw_body if otp_revealed else mask_otp_codes(raw_body)
            meta = _fmt_time(m.get("date"))
            if pending:
                meta = f"{meta}  • Sending…"
            elif failed:
                meta = f"{meta}  • Failed"
            elif out:
                meta = f"{meta}  ✓"

            tid = c.create_text(0, 0, text=body, font=("Segoe UI", 10), width=max_bubble_w - pad_x * 2, anchor="nw")
            bx0, by0, bx1, by1 = c.bbox(tid)
            c.delete(tid)
            tw = max(44, bx1 - bx0)
            th = max(18, by1 - by0)

            mid = c.create_text(0, 0, text=meta, font=("Segoe UI", 8))
            mx0, my0, mx1, my1 = c.bbox(mid)
            c.delete(mid)
            mw = mx1 - mx0

            bw = max(tw, mw) + pad_x * 2
            bh = th + pad_y * 2 + 16

            if out:
                x1 = w - 16
                x0 = x1 - bw
                fill = ui.BAD_BG if failed else ui.BUBBLE_OUT
                outline = ui.BAD if failed else ""
                text_fg = "#FECACA" if failed else "#FFFFFF"
                meta_fg = "#FCA5A5" if failed else "#DBEAFE"
            else:
                x0 = 46 if mini_av is not None else 16
                x1 = x0 + bw
                fill = ui.BUBBLE_IN
                outline = ui.BORDER
                text_fg = ui.FG
                meta_fg = ui.MUTED

            ui.draw_round_rect(c, x0, y, x1, y + bh, 15, fill=fill, outline=outline, width=1 if outline else 0)
            if not out and mini_av is not None and not same_as_next:
                c.create_image(24, y + bh - 12, image=mini_av)
            c.create_text(x0 + pad_x, y + pad_y, anchor="nw", text=body, fill=text_fg, font=("Segoe UI", 10), width=max_bubble_w - pad_x * 2)
            c.create_text(x1 - pad_x, y + bh - 11, anchor="e", text=meta, fill=meta_fg, font=("Segoe UI", 8))
            y += bh + (4 if same_as_next else 12)

        c.configure(scrollregion=(0, 0, w, y + 10))
        if keep_scroll and prev_y < 0.95:
            c.yview_moveto(prev_y)
        else:
            c.yview_moveto(1.0)

    def _send_sms(self):
        to = self.to_var.get().strip()
        raw_body = self.body_var.get().strip()
        body = "" if raw_body == "Type a message..." else raw_body
        if not to or not body:
            return
        if hub.send_sms(to, body):
            self.body_var.set("")
            self.compose_new = False
            if self.to_row.winfo_ismapped():
                self.to_row.pack_forget()
            self.selected_address = to
            self.refresh_conversation()
            self.refresh_threads()
        else:
            self._show_toast("Phone not connected", ui.BAD)

    # ------------------------------------------------------------------ Calls tab

    def _build_calls(self):
        tk, ttk = self.tk, self.ttk
        f = self.page_calls

        self.call_card = tk.Frame(f, bg=ui.GOOD_BG, padx=18, pady=14, highlightbackground=ui.GOOD, highlightthickness=1)
        self.call_card_avatar = tk.Label(self.call_card, bg=ui.GOOD_BG)
        self.call_card_avatar.pack(side="left", padx=(0, 14))
        self._call_card_mid = tk.Frame(self.call_card, bg=ui.GOOD_BG)
        c_mid = self._call_card_mid
        c_mid.pack(side="left", fill="x", expand=True)
        self.call_card_status = self._label(c_mid, "Incoming call...", size=10, bold=True, fg=ui.GOOD, bg=ui.GOOD_BG)
        self.call_card_status.pack(fill="x")
        self.call_card_who = self._label(c_mid, "Unknown", size=15, bold=True, bg=ui.GOOD_BG)
        self.call_card_who.pack(fill="x")
        self._call_card_btns = tk.Frame(self.call_card, bg=ui.GOOD_BG)
        c_btns = self._call_card_btns
        c_btns.pack(side="right")
        self.answer_btn = ui.flat_btn(c_btns, "✆ Answer", lambda: hub.call_action("answer"), bg=ui.GOOD, padx=16, pady=8, size=10, bold=True)
        self.answer_btn.pack(side="left", padx=(0, 8))
        self.reject_btn = ui.flat_btn(c_btns, "⊘ Decline", lambda: hub.call_action("reject"), bg=ui.BAD, padx=16, pady=8, size=10, bold=True)
        self.reject_btn.pack(side="left")

        self._calls_mode_bar = tk.Frame(f, bg=ui.BG)
        self._calls_mode_btns: dict[str, tk.Button] = {}
        for p_key, p_title in (("recent", "✆  Recent Calls"), ("keypad", "#  Keypad")):
            mb = ui.flat_btn(
                self._calls_mode_bar,
                p_title,
                lambda k=p_key: self._set_calls_pane(k),
                bg=ui.PRIMARY if p_key == "recent" else ui.CARD,
                padx=12,
                pady=6,
                size=9,
                bold=True,
            )
            mb.pack(side="left", padx=(0, 8))
            self._calls_mode_btns[p_key] = mb

        self.calls_cols = tk.Frame(f, bg=ui.BG)
        self.calls_cols.pack(fill="both", expand=True)
        cols = self.calls_cols

        left = tk.Frame(cols, bg=ui.SURFACE, highlightbackground=ui.BORDER, highlightthickness=1)
        left.pack(side="left", fill="both", expand=True, padx=(0, 12))
        self._calls_left = left

        l_hdr = tk.Frame(left, bg=ui.SURFACE, padx=14, pady=10)
        l_hdr.pack(fill="x")
        self._label(l_hdr, "Recent Calls", size=13, bold=True, bg=ui.SURFACE).pack(side="left")
        ui.flat_btn(l_hdr, "↻ Reload", lambda: hub.load_calls(), bg=ui.CARD, padx=10, pady=4, size=9).pack(side="right")

        filt_row = tk.Frame(left, bg=ui.SURFACE, padx=14)
        filt_row.pack(fill="x", pady=(0, 8))
        self._call_filter_btns: dict[str, tk.Button] = {}
        for key, title in (("all", "All"), ("missed", "Missed"), ("incoming", "Incoming"), ("outgoing", "Outgoing")):
            b = ui.flat_btn(filt_row, title, lambda k=key: self._set_call_filter(k), bg=ui.CARD, padx=10, pady=4, size=9)
            b.pack(side="left", padx=(0, 6))
            self._call_filter_btns[key] = b
        self._sync_call_filter_buttons()

        c_wrap = tk.Frame(left, bg=ui.SURFACE)
        c_wrap.pack(fill="both", expand=True)
        self.call_canvas = tk.Canvas(c_wrap, bg=ui.SURFACE, highlightthickness=0)
        c_sb = ttk.Scrollbar(c_wrap, orient="vertical", command=self.call_canvas.yview)
        self.call_canvas.configure(yscrollcommand=c_sb.set)
        c_sb.pack(side="right", fill="y")
        self.call_canvas.pack(side="left", fill="both", expand=True)
        self.call_canvas.bind("<Button-1>", self._on_call_canvas_click)
        self.call_canvas.bind("<Configure>", lambda _e: self.refresh_calls())
        self.call_canvas.bind("<MouseWheel>", lambda e: self.call_canvas.yview_scroll(int(-e.delta / 120), "units"))

        dial_card = tk.Frame(cols, bg=ui.SURFACE, width=290, padx=16, pady=14, highlightbackground=ui.BORDER, highlightthickness=1)
        dial_card.pack(side="right", fill="y")
        dial_card.pack_propagate(False)
        self._calls_dial_card = dial_card

        self._label(dial_card, "Keypad", size=12, bold=True, bg=ui.SURFACE).pack(fill="x", pady=(0, 8))
        num_box = tk.Frame(dial_card, bg=ui.CARD, padx=10, pady=6, highlightbackground=ui.BORDER, highlightthickness=1)
        num_box.pack(fill="x", pady=(0, 12))
        self.dial_var = tk.StringVar()
        dial_entry = tk.Entry(
            num_box,
            textvariable=self.dial_var,
            bg=ui.CARD,
            fg=ui.FG,
            insertbackground=ui.FG,
            relief="flat",
            justify="center",
            font=("Segoe UI", 16, "bold"),
        )
        dial_entry.pack(side="left", fill="x", expand=True, ipady=4)
        self._bind_placeholder(dial_entry, self.dial_var, "Enter number")
        dial_entry.bind("<Return>", lambda _e: self._dial(self.dial_var.get()))
        ui.flat_btn(num_box, "⌫", self._dial_backspace, bg=ui.CARD_HOVER, padx=8, pady=4, size=11).pack(side="right")

        pad = tk.Frame(dial_card, bg=ui.SURFACE)
        pad.pack(fill="both", expand=True)
        keys = [
            ("1", " "), ("2", "ABC"), ("3", "DEF"),
            ("4", "GHI"), ("5", "JKL"), ("6", "MNO"),
            ("7", "PQRS"), ("8", "TUV"), ("9", "WXYZ"),
            ("*", ""), ("0", "+"), ("#", ""),
        ]
        for idx, (digit, sub) in enumerate(keys):
            r, col = divmod(idx, 3)
            pad.columnconfigure(col, weight=1)
            pad.rowconfigure(r, weight=1)
            txt = f"{digit}\n{sub}" if sub else digit
            btn = ui.flat_btn(
                pad,
                txt,
                lambda d=digit: self._dial_append(d),
                bg=ui.CARD,
                hover_bg=ui.CARD_HOVER,
                padx=4,
                pady=6,
                size=12,
                bold=True,
            )
            btn.grid(row=r, column=col, sticky="nsew", padx=5, pady=5)

        ui.flat_btn(
            dial_card,
            "📞  Call",
            lambda: self._dial(self.dial_var.get()),
            bg=ui.GOOD,
            padx=16,
            pady=10,
            size=12,
            bold=True,
        ).pack(fill="x", pady=(10, 0))
        f.bind("<Configure>", lambda e: self._relayout_calls(e.width), add="+")

    def _set_calls_pane(self, pane: str):
        self._calls_pane = pane
        for k, b in self._calls_mode_btns.items():
            active = k == pane
            b._base_bg = ui.PRIMARY if active else ui.CARD
            b.configure(bg=b._base_bg, fg=ui.FG if active else ui.MUTED)
        self._relayout_calls(self.page_calls.winfo_width(), force=True)

    def _relayout_calls(self, width: int, force: bool = False):
        if width < 80:
            return
        narrow = width < 640
        if not force and narrow == self._calls_narrow:
            return
        self._calls_narrow = narrow
        self._calls_left.pack_forget()
        self._calls_dial_card.pack_forget()
        self._calls_mode_bar.pack_forget()
        if narrow:
            self._calls_mode_bar.pack(fill="x", pady=(0, 8), before=self.calls_cols)
            if self._calls_pane == "keypad":
                self._calls_dial_card.pack_propagate(True)
                self._calls_dial_card.pack(fill="both", expand=True)
            else:
                self._calls_left.pack(fill="both", expand=True)
        else:
            self._calls_dial_card.configure(width=270 if width < 780 else 290)
            self._calls_dial_card.pack_propagate(False)
            self._calls_left.pack(side="left", fill="both", expand=True, padx=(0, 12))
            self._calls_dial_card.pack(side="right", fill="y")

    def _dial_append(self, ch: str):
        cur = self.dial_var.get() or ""
        if cur == "Enter number":
            cur = ""
        self.dial_var.set(cur + ch)

    def _dial_backspace(self):
        cur = self.dial_var.get() or ""
        if cur and cur != "Enter number":
            self.dial_var.set(cur[:-1])

    def filter_calls(self, query: str):
        self._calls_search_q = (query or "").strip().lower()
        self.refresh_calls()

    def _set_call_filter(self, key: str):
        self.call_filter = key
        self._sync_call_filter_buttons()
        self.refresh_calls()

    def _sync_call_filter_buttons(self):
        for key, btn in self._call_filter_btns.items():
            active = key == self.call_filter
            btn._base_bg = ui.PRIMARY if active else ui.CARD
            btn.configure(bg=btn._base_bg, fg=ui.FG if active else ui.MUTED)

    def _dial(self, number: str):
        num = (number or "").strip()
        if not num or num == "Enter number":
            return
        if not hub.call_action("dial", num):
            self._show_toast("Phone not connected", ui.BAD)
        else:
            self._show_toast(f"Dialing {num} on phone...", ui.ACCENT)

    def refresh_calls(self):
        cs = hub.call_state or {}
        state = cs.get("state", "idle")
        who = cs.get("name") or cs.get("number") or "Unknown caller"
        if state in ("ringing", "offhook"):
            self.call_card.pack(fill="x", pady=(0, 10), before=self.calls_cols)
            av = self._get_avatar(44, who)
            if av is not None:
                self.call_card_avatar.configure(image=av)
            self.call_card_who.configure(text=who)
            if state == "ringing":
                c_bg = ui.GOOD_BG
                for w in (self.call_card, self.call_card_avatar, self._call_card_mid, self.call_card_who, self._call_card_btns):
                    w.configure(bg=c_bg)
                self.call_card.configure(highlightbackground=ui.GOOD)
                self.call_card_status.configure(text="Incoming call…", fg=ui.GOOD, bg=c_bg)
                if not self.answer_btn.winfo_manager():
                    self.answer_btn.pack(side="left", padx=(0, 8), before=self.reject_btn)
                self.reject_btn.configure(text="⊘ Decline")
            else:
                c_bg = ui.ACCENT_SOFT
                for w in (self.call_card, self.call_card_avatar, self._call_card_mid, self.call_card_who, self._call_card_btns):
                    w.configure(bg=c_bg)
                self.call_card.configure(highlightbackground=ui.ACCENT)
                self.call_card_status.configure(text="Active call on phone", fg=ui.ACCENT, bg=c_bg)
                self.answer_btn.pack_forget()
                self.reject_btn.configure(text="⊘ Hang Up")
        else:
            self.call_card.pack_forget()

        c = self.call_canvas
        c.delete("all")
        self._call_hitboxes = []
        w = max(320, c.winfo_width())

        calls = hub.calls
        if self.call_filter != "all":
            calls = [x for x in calls if str(x.get("kind", "")).lower() == self.call_filter]
        cq = getattr(self, "_calls_search_q", "")
        if cq:
            calls = [x for x in calls if cq in str(x.get("name", "")).lower() or cq in str(x.get("number", "")).lower()]

        if not calls:
            msg = "No matching calls" if cq else ("No calls in this filter" if hub.calls else ("Loading call log..." if hub.connected and not hub.last_error.get("calls") else "Connect phone to view call log"))
            c.create_text(w // 2, 140, text=msg, fill=ui.MUTED, font=("Segoe UI", 10))
            c.configure(scrollregion=(0, 0, w, 280))
            err = hub.last_error.get("calls")
            if err:
                self._show_toast(self._error_text("Calls", err), ui.BAD)
            elif hub.connected and not hub.calls and not err:
                hub.load_calls()
            return

        y = 6
        row_h = 66
        kind_meta = {
            "incoming": ("↙ Incoming", ui.GOOD),
            "outgoing": ("↗ Outgoing", ui.ACCENT),
            "missed": ("↙ Missed", ui.BAD),
            "rejected": ("⊘ Rejected", ui.WARN),
        }
        for item in calls:
            number = str(item.get("number", "") or "")
            raw_name = str(item.get("name") or "").strip()
            name = raw_name or number or "Unknown"
            has_named_contact = bool(raw_name and any(ch.isalpha() for ch in raw_name))
            kind = str(item.get("kind", "") or "other").lower()
            k_lbl, k_col = kind_meta.get(kind, ("• Call", ui.MUTED))
            when = _fmt_time(item.get("date"))
            dur = _fmt_duration(item.get("duration"))

            ui.draw_round_rect(c, 10, y, w - 12, y + row_h - 4, 12, fill=ui.CARD)
            av = self._get_avatar(40, raw_name if has_named_contact else "✆")
            if av is not None:
                c.create_image(36, y + (row_h - 4) // 2, image=av)

            name_fg = ui.BAD if kind == "missed" else ui.FG
            c.create_text(66, y + 20, anchor="w", text=name[:26], fill=name_fg, font=("Segoe UI", 10, "bold"))
            sub_txt = f"{k_lbl}  •  {number}" if number and number != name else k_lbl
            if dur and dur != "0:00" and kind not in ("missed", "rejected"):
                sub_txt += f"  ({dur})"
            c.create_text(66, y + 44, anchor="w", text=sub_txt, fill=k_col if kind == "missed" else ui.MUTED, font=("Segoe UI", 9))

            if when:
                c.create_text(w - 98, y + 31, anchor="e", text=when, fill=ui.MUTED, font=("Segoe UI", 8))

            if number:
                mx0, my0, mx1, my1 = w - 88, y + 16, w - 56, y + 46
                ui.draw_round_rect(c, mx0, my0, mx1, my1, 10, fill=ui.SURFACE)
                c.create_text((mx0 + mx1) // 2, (my0 + my1) // 2, text="◈", fill=ui.FG, font=("Segoe UI", 10))
                self._call_hitboxes.append((mx0, my0, mx1, my1, "sms", number))

                dx0, dy0, dx1, dy1 = w - 50, y + 16, w - 18, y + 46
                ui.draw_round_rect(c, dx0, dy0, dx1, dy1, 10, fill=ui.GOOD_BG)
                c.create_text((dx0 + dx1) // 2, (dy0 + dy1) // 2, text="✆", fill=ui.GOOD, font=("Segoe UI", 10))
                self._call_hitboxes.append((dx0, dy0, dx1, dy1, "dial", number))

            y += row_h

        c.configure(scrollregion=(0, 0, w, y + 8))
        err = hub.last_error.get("calls")
        if err:
            self._show_toast(self._error_text("Calls", err), ui.BAD)

    def _on_call_canvas_click(self, event):
        x = event.x
        y = self.call_canvas.canvasy(event.y)
        for x0, y0, x1, y1, action, number in self._call_hitboxes:
            if x0 <= x <= x1 and y0 <= y <= y1:
                if action == "dial":
                    self.dial_var.set(number)
                    self._dial(number)
                elif action == "sms":
                    self.compose_new = False
                    self._msg_show_chat = True
                    self.selected_address = number
                    self.to_var.set(number)
                    hub.load_sms_thread(number)
                    if self._msg_narrow:
                        self._relayout_messages(self.page_msgs.winfo_width(), force=True)
                    self._switch_tab("messages")
                    self.refresh_threads()
                    self.refresh_conversation()
                return

    # ------------------------------------------------------------------ Photos tab

    def _build_photos(self):
        tk, ttk = self.tk, self.ttk
        f = self.page_photos

        bar = tk.Frame(f, bg=ui.SURFACE, padx=14, pady=10, highlightbackground=ui.BORDER, highlightthickness=1)
        bar.pack(fill="x", pady=(0, 10))
        self._label(bar, "Photos", size=13, bold=True, bg=ui.SURFACE).pack(side="left")
        self.photo_count_lbl = self._label(bar, "", size=9, fg=ui.MUTED, bg=ui.SURFACE)
        self.photo_count_lbl.pack(side="left", padx=(10, 0))

        self._photos_open_dir_btn = ui.flat_btn(bar, "▤ Open Saved Folder", self._open_received, bg=ui.CARD, padx=12, pady=5, size=9)
        self._photos_open_dir_btn.pack(side="right")
        self._photos_reload_btn = ui.flat_btn(bar, "↻ Reload", lambda: hub.load_photos(), bg=ui.CARD, padx=10, pady=5, size=9)
        self._photos_reload_btn.pack(side="right", padx=(0, 8))

        split = tk.Frame(f, bg=ui.BG)
        split.pack(fill="both", expand=True)
        self._photos_split = split

        grid_wrap = tk.Frame(split, bg=ui.SURFACE, highlightbackground=ui.BORDER, highlightthickness=1)
        grid_wrap.pack(side="left", fill="both", expand=True, padx=(0, 12))
        self._photos_grid_wrap = grid_wrap

        self.canvas = tk.Canvas(grid_wrap, bg=ui.SURFACE, highlightthickness=0)
        sb = ttk.Scrollbar(grid_wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._on_canvas_click)
        self.canvas.bind("<Double-Button-1>", self._on_canvas_double_click)
        self.canvas.bind("<Motion>", self._on_photo_hover)
        self.canvas.bind("<Configure>", lambda _e: self.refresh_photos())
        self.canvas.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(int(-e.delta / 120), "units"))

        prev = tk.Frame(split, bg=ui.SURFACE, width=270, padx=14, pady=14, highlightbackground=ui.BORDER, highlightthickness=1)
        prev.pack(side="right", fill="y")
        prev.pack_propagate(False)
        self._photos_prev_pane = prev

        self._label(prev, "Preview", size=11, bold=True, bg=ui.SURFACE).pack(fill="x", pady=(0, 8))
        # Pack bottom buttons and metadata before expanding preview_box so labels never squeeze vertically.
        self._photos_lightbox_btn = ui.flat_btn(prev, "⌕  Open Lightbox", self._open_photo_lightbox, bg=ui.CARD, padx=12, pady=7, size=9)
        self._photos_lightbox_btn.pack(side="bottom", fill="x")
        self._photos_save_btn = ui.flat_btn(prev, "↘  Save Selected to PC", self._send_photo, bg=ui.PRIMARY, padx=12, pady=8, size=10, bold=True)
        self._photos_save_btn.pack(side="bottom", fill="x", pady=(0, 6))
        self.photo_meta = self._label(prev, "Select a photo to save or inspect", size=9, fg=ui.MUTED, bg=ui.SURFACE)
        self.photo_meta.pack(side="bottom", fill="x", pady=(2, 12))
        self.photo_info = self._label(prev, "No photo selected", size=10, bold=True, bg=ui.SURFACE)
        self.photo_info.pack(side="bottom", fill="x")
        self.preview_box = tk.Label(
            prev,
            text="Tap any photo\nto preview",
            bg=ui.BG,
            fg=ui.MUTED,
            font=("Segoe UI", 10),
            relief="flat",
            wraplength=200,
            justify="center",
        )
        self.preview_box.pack(fill="both", expand=True, pady=(0, 10))
        prev.bind(
            "<Configure>",
            lambda e: (
                self.preview_box.configure(wraplength=max(80, int(e.width) - 32)),
                self.photo_info.configure(wraplength=max(80, int(e.width) - 32)),
                self.photo_meta.configure(wraplength=max(80, int(e.width) - 32)),
            ),
            add="+",
        )

        # Compact bottom selection bar used instead of side preview on narrow screens
        self._photos_compact_bar = tk.Frame(f, bg=ui.CARD, padx=12, pady=8, highlightbackground=ui.BORDER, highlightthickness=1)
        self._photos_compact_lbl = self._label(self._photos_compact_bar, "Tap a photo to select or double-tap to preview", size=9, fg=ui.MUTED, bg=ui.CARD)
        self._photos_compact_lbl.pack(side="left", fill="x", expand=True)
        self._photos_c_lightbox_btn = ui.flat_btn(self._photos_compact_bar, "⌕ Preview", self._open_photo_lightbox, bg=ui.SURFACE, padx=10, pady=5, size=9)
        self._photos_c_lightbox_btn.pack(side="right", padx=(6, 0))
        self._photos_c_save_btn = ui.flat_btn(self._photos_compact_bar, "↘ Save", self._send_photo, bg=ui.PRIMARY, padx=10, pady=5, size=9, bold=True)
        self._photos_c_save_btn.pack(side="right")

        self._sync_photo_buttons()
        f.bind("<Configure>", lambda e: self._relayout_photos(e.width), add="+")

    def _sync_photo_buttons(self):
        st = "normal" if self.selected_photo is not None else "disabled"
        for btn in (self._photos_save_btn, self._photos_lightbox_btn, self._photos_c_save_btn, self._photos_c_lightbox_btn):
            try:
                btn.configure(state=st)
            except Exception:
                pass

    def filter_photos(self, query: str):
        self._photos_search_q = (query or "").strip().lower()
        self.refresh_photos()

    def _on_photo_hover(self, event):
        if self.selected_photo is not None:
            return
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        for pid, x0, y0, x1, y1 in self._photo_slots:
            if x0 <= x <= x1 and y0 <= y <= y1:
                p = next((it for it in hub.photos if it["id"] == pid), None)
                if p:
                    name = str(p.get("name", "photo.jpg"))
                    d = _fmt_time(p.get("date"))
                    self.photo_info.configure(text=name if len(name) <= 28 else name[:25] + "…")
                    self.photo_meta.configure(text=f"Hover • {d}" if d else "Hover • Click to select")
                return

    def _relayout_photos(self, width: int):
        if width < 80:
            return
        narrow = width < 660
        if narrow == self._photos_narrow:
            return
        self._photos_narrow = narrow
        self._photos_grid_wrap.pack_forget()
        self._photos_prev_pane.pack_forget()
        self._photos_compact_bar.pack_forget()
        if narrow:
            self._photos_open_dir_btn.configure(text="▤ Saved")
            self._photos_reload_btn.configure(text="↻")
            self._photos_grid_wrap.pack(fill="both", expand=True)
            self._photos_compact_bar.pack(fill="x", pady=(8, 0))
        else:
            self._photos_open_dir_btn.configure(text="▤ Open Saved Folder")
            self._photos_reload_btn.configure(text="↻ Reload")
            self._photos_grid_wrap.pack(side="left", fill="both", expand=True, padx=(0, 12))
            self._photos_prev_pane.pack(side="right", fill="y")

    def refresh_photos(self):
        c = self.canvas
        c.delete("all")
        self._photo_slots = []
        cw = max(320, c.winfo_width())
        self._sync_photo_buttons()

        pq = getattr(self, "_photos_search_q", "")
        items = hub.photos
        if pq:
            items = [x for x in items if pq in str(x.get("name", "")).lower() or pq in _fmt_day(x.get("date")).lower()]

        if not items:
            msg = "No matching photos" if pq else ("Loading recent photos..." if hub.connected and not hub.last_error.get("photos") else "Connect phone to browse recent photos")
            c.create_text(cw // 2, 160, text=msg, fill=ui.MUTED, font=("Segoe UI", 10))
            c.configure(scrollregion=(0, 0, cw, 320))
            self.photo_count_lbl.configure(text="")
            err = hub.last_error.get("photos")
            if err:
                self._show_toast(self._error_text("Photos", err), ui.BAD)
            elif hub.connected and not hub.photos and not err:
                hub.load_photos()
            return

        self.photo_count_lbl.configure(text=f"{len(items)} items")
        pad = 12
        cols = max(2, (cw - pad) // (THUMB + pad))

        groups: list[tuple[str, list[dict]]] = []
        by_day: dict[str, list[dict]] = {}
        for p in items:
            day = _fmt_day(p.get("date")) or "Recent"
            if day not in by_day:
                by_day[day] = []
                groups.append((day, by_day[day]))
            by_day[day].append(p)

        cur_y = pad
        for day, g_items in groups:
            c.create_text(pad, cur_y + 10, anchor="w", text=day, fill=ui.MUTED, font=("Segoe UI", 9, "bold"))
            cur_y += 26
            for i, p in enumerate(g_items):
                pid = p["id"]
                col, row = i % cols, i // cols
                x0 = pad + col * (THUMB + pad)
                y0 = cur_y + row * (THUMB + pad)
                raw = hub.thumbs.get(pid)
                if raw is not None:
                    img = self.photo_images.get(pid)
                    if img is None:
                        img = ui.make_rounded_thumb(raw, THUMB, radius=14, master=self.root)
                        if img is not None:
                            self.photo_images[pid] = img
                    if img is not None:
                        c.create_image(x0 + THUMB // 2, y0 + THUMB // 2, image=img)
                else:
                    ui.draw_round_rect(c, x0, y0, x0 + THUMB, y0 + THUMB, 14, fill=ui.CARD)
                    c.create_text(x0 + THUMB // 2, y0 + THUMB // 2, text="…", fill=ui.MUTED, font=("Segoe UI", 12))
                    hub.request_thumb(pid)

                if pid == self.selected_photo:
                    ui.draw_round_rect(c, x0 - 2, y0 - 2, x0 + THUMB + 2, y0 + THUMB + 2, 16, fill="", outline=ui.ACCENT, width=3)
                    c.create_oval(x0 + THUMB - 24, y0 + 6, x0 + THUMB - 6, y0 + 24, fill=ui.PRIMARY, outline=ui.FG, width=1.5)
                    c.create_text(x0 + THUMB - 15, y0 + 15, text="✓", fill=ui.FG, font=("Segoe UI", 8, "bold"))

                self._photo_slots.append((pid, x0, y0, x0 + THUMB, y0 + THUMB))
            g_rows = (len(g_items) + cols - 1) // cols
            cur_y += g_rows * (THUMB + pad) + 4

        c.configure(scrollregion=(0, 0, cw, cur_y + pad))
        self._update_preview_pane()
        err = hub.last_error.get("photos")
        if err:
            self._show_toast(self._error_text("Photos", err), ui.BAD)

    def _update_preview_pane(self):
        self._sync_photo_buttons()
        pid = self.selected_photo
        if pid is None:
            return
        p = next((x for x in hub.photos if x["id"] == pid), None)
        if not p:
            return
        name = str(p.get("name", "photo.jpg"))
        self.photo_info.configure(text=name if len(name) <= 28 else name[:25] + "…")
        meta_parts = [x for x in (_fmt_size(p.get("size")), _fmt_time(p.get("date"))) if x]
        meta_txt = "  •  ".join(meta_parts)
        self.photo_meta.configure(text=meta_txt)
        if hasattr(self, "_photos_compact_lbl"):
            disp = name if len(name) <= 24 else name[:21] + "…"
            self._photos_compact_lbl.configure(text=f"{disp} ({meta_txt})" if meta_txt else disp, fg=ui.FG)
        raw = hub.thumbs.get(pid)
        if raw is not None:
            prev_img = self.preview_images.get(pid)
            if prev_img is None:
                prev_img = ui.make_rounded_preview(raw, 240, 240, radius=14, master=self.root)
                if prev_img is not None:
                    if len(self.preview_images) > 80:
                        self.preview_images.clear()
                    self.preview_images[pid] = prev_img
            if prev_img is not None:
                self.preview_box.configure(image=prev_img, text="", width=0, height=0)

    def _on_canvas_click(self, event):
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        for pid, x0, y0, x1, y1 in self._photo_slots:
            if x0 <= x <= x1 and y0 <= y <= y1:
                self.selected_photo = pid
                self.refresh_photos()
                return

    def _on_canvas_double_click(self, event):
        self._on_canvas_click(event)
        if self.selected_photo is not None:
            self._open_photo_lightbox()

    def _open_photo_lightbox(self):
        pid = self.selected_photo
        if pid is None:
            self._show_toast("Select a photo first", ui.WARN)
            return
        p = next((x for x in hub.photos if x["id"] == pid), {})
        raw = hub.thumbs.get(pid)
        if raw is None:
            self._show_toast("Thumbnail is still loading...", ui.MUTED)
            return
        win = self.tk.Toplevel(self.root)
        win.title(p.get("name", "Photo Preview"))
        win.configure(bg=ui.BG)
        ui.apply_window_icon(win)
        img = ui.make_rounded_preview(raw, 560, 520, radius=16)
        if img is not None:
            lbl = self.tk.Label(win, image=img, bg=ui.BG)
            lbl.image = img
            lbl.pack(padx=18, pady=(18, 10))
        self._label(win, f"{p.get('name', '')}  •  {_fmt_size(p.get('size'))}", size=10, bold=True, bg=ui.BG).pack(padx=18)
        row = self.tk.Frame(win, bg=ui.BG)
        row.pack(pady=14)
        ui.flat_btn(row, "⬇ Send Full Photo to PC", lambda: (self._send_photo(), win.destroy()), bg=ui.PRIMARY, padx=16, pady=7, size=10, bold=True).pack(side="left", padx=6)
        ui.flat_btn(row, "Close", win.destroy, bg=ui.CARD, padx=16, pady=7, size=10).pack(side="left", padx=6)
        ui.center_window(win, 420, 360)

    def _send_photo(self):
        if self.selected_photo is None:
            self._show_toast("Select a photo first", ui.BAD)
        elif hub.send_photo_to_pc(self.selected_photo):
            self._show_toast("Sending full photo to Documents\\Remote PC...", ui.ACCENT)
        else:
            self._show_toast("Phone not connected", ui.BAD)

    def _open_received(self):
        folder = self.received_folder
        if folder is None:
            return
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:
            log.exception("cannot open received folder")


def open_window(received_folder: Path | None = None) -> bool:
    """Opens the standalone Phone Link window (or raises it if already open)."""
    global _window_open
    try:
        import tkinter  # noqa: F401
    except Exception:
        log.warning("tkinter not available; cannot open Phone Link window")
        return False
    with _window_lock:
        if _window_open:
            _raise_request.set()
            return True
        _window_open = True
    threading.Thread(target=_run, args=(received_folder,), daemon=True, name="phone-link-ui").start()
    return True


def _run(received_folder: Path | None):
    global _window_open
    try:
        _PhoneLinkWindow(received_folder).run()
    except Exception:
        log.exception("Phone Link window crashed")
    finally:
        with _window_lock:
            _window_open = False


class _PhoneLinkWindow:
    def __init__(self, received_folder: Path | None):
        import tkinter as tk
        from tkinter import ttk

        ui.enable_dpi_awareness()
        self.tk, self.ttk = tk, ttk
        self.dirty: set[str] = set()
        self.dirty_lock = threading.Lock()
        self.active_tab = "phone"
        self._toast_clear_id = None
        self._poll_after_id = None

        self.root = tk.Tk()
        self.root.title("Phone Link — Mobile Companion")
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        init_w = min(1040, max(620, int(sw * 0.78)))
        init_h = min(720, max(480, int(sh * 0.80)))
        self.root.geometry(f"{init_w}x{init_h}")
        self.root.minsize(480, 380)
        self.root.resizable(True, True)
        self.root.configure(bg=ui.BG)
        ui.apply_window_icon(self.root)
        ui.style_ttk(self.root)

        self._build(received_folder)
        hub.add_listener(self._on_event)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._poll_after_id = self.root.after(250, self._poll)
        self.views.refresh_all()
        self._refresh_chrome()
        if hub.connected:
            hub.refresh_status()

    def run(self):
        self.root.mainloop()

    def _close(self):
        hub.remove_listener(self._on_event)
        for aid in (self._poll_after_id, self._toast_clear_id):
            if aid is not None:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
        self._poll_after_id = None
        self._toast_clear_id = None
        self.root.destroy()

    def _on_event(self, event: str):
        with self.dirty_lock:
            self.dirty.add(event)

    def _poll(self):
        try:
            if not self.root.winfo_exists():
                return
        except Exception:
            return
        if _raise_request.is_set():
            _raise_request.clear()
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        with self.dirty_lock:
            events, self.dirty = self.dirty, set()
        for ev in events:
            self.views.apply_event(ev)
        if events:
            self._refresh_chrome()
        try:
            if self.root.winfo_exists():
                self._poll_after_id = self.root.after(250, self._poll)
        except Exception:
            self._poll_after_id = None

    def _show_toast(self, text: str, color: str = ui.MUTED):
        try:
            if not self.root.winfo_exists():
                return
        except Exception:
            return
        self.toast.configure(text=text, fg=color)
        if self._toast_clear_id is not None:
            try:
                self.root.after_cancel(self._toast_clear_id)
            except Exception:
                pass
        if text:
            self._toast_clear_id = self.root.after(
                5000,
                lambda: self.root.winfo_exists() and self.toast.configure(text=""),
            )

    def _build(self, received_folder: Path | None):
        tk = self.tk
        topbar = tk.Frame(self.root, bg=ui.SURFACE, padx=16, pady=10)
        topbar.pack(fill="x")
        tk.Frame(self.root, bg=ui.BORDER, height=1).pack(fill="x")

        left = tk.Frame(topbar, bg=ui.SURFACE)
        left.pack(side="left")
        logo_lbl = tk.Label(left, bg=ui.SURFACE, bd=0)
        try:
            from PIL import Image, ImageTk

            base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
            logo_p = base_dir / "app_logo.png"
            if logo_p.exists():
                im = Image.open(logo_p).convert("RGBA").resize((30, 30), Image.Resampling.LANCZOS)
                self._topbar_logo_tk = ImageTk.PhotoImage(im, master=self.root)
                logo_lbl.configure(image=self._topbar_logo_tk)
            else:
                logo_lbl.configure(text="📱", bg=ui.PRIMARY, fg=ui.FG, font=("Segoe UI", 11, "bold"), padx=7, pady=2)
        except Exception:
            logo_lbl.configure(text="📱", bg=ui.PRIMARY, fg=ui.FG, font=("Segoe UI", 11, "bold"), padx=7, pady=2)
        logo_lbl.pack(side="left", padx=(0, 10))
        title_col = tk.Frame(left, bg=ui.SURFACE)
        title_col.pack(side="left")
        tk.Label(title_col, text="Phone Link", fg=ui.FG, bg=ui.SURFACE, font=("Segoe UI", 13, "bold"), anchor="w").pack(anchor="w")
        self.hdr_sub = tk.Label(title_col, text="Waiting for linked phone", fg=ui.MUTED, bg=ui.SURFACE, font=("Segoe UI", 9), anchor="w")
        self.hdr_sub.pack(anchor="w")

        right = tk.Frame(topbar, bg=ui.SURFACE)
        right.pack(side="right")
        self.pill_batt = tk.Label(right, text="🔋 --", bg=ui.CARD, fg=ui.MUTED, font=("Segoe UI", 9, "bold"), padx=10, pady=4)
        self.pill_batt.pack(side="left", padx=(0, 6))
        self.pill_net = tk.Label(right, text="📶 --", bg=ui.CARD, fg=ui.MUTED, font=("Segoe UI", 9, "bold"), padx=10, pady=4)
        self.pill_net.pack(side="left", padx=(0, 6))
        self.pill_conn = tk.Label(right, text="○ Offline", bg=ui.BAD_BG, fg=ui.BAD_FG, font=("Segoe UI", 9, "bold"), padx=10, pady=4)
        self.pill_conn.pack(side="left", padx=(0, 8))

        body = tk.Frame(self.root, bg=ui.BG)
        body.pack(fill="both", expand=True, padx=14, pady=(10, 6))

        self.page_phone = tk.Frame(body, bg=ui.BG)
        self.page_msgs = tk.Frame(body, bg=ui.BG)
        self.page_calls = tk.Frame(body, bg=ui.BG)
        self.page_photos = tk.Frame(body, bg=ui.BG)

        self.views = PhoneLinkViews(
            self.root,
            self.page_phone,
            self.page_msgs,
            self.page_calls,
            self.page_photos,
            received_folder=received_folder,
            on_toast=self._show_toast,
            on_select_tab=self._select_tab,
            on_status_changed=self._update_nav_badges,
        )
        self.hdr_ring_btn = ui.flat_btn(right, "🔔 Ring", self.views.toggle_ring, bg=ui.CARD, padx=10, pady=4, size=9)
        self.hdr_ring_btn.pack(side="left", padx=(0, 6))
        self.hdr_dnd_btn = ui.flat_btn(right, "🌙 DND", self.views.toggle_dnd, bg=ui.CARD, padx=10, pady=4, size=9)
        self.hdr_dnd_btn.pack(side="left")

        self.toast = tk.Label(self.root, text="", fg=ui.MUTED, bg=ui.BG, font=("Segoe UI", 9), anchor="w")
        self.toast.pack(fill="x", padx=16, pady=(0, 4))

        tk.Frame(self.root, bg=ui.BORDER, height=1).pack(fill="x")
        nav_wrap = tk.Frame(self.root, bg=ui.SURFACE, pady=6, padx=16)
        nav_wrap.pack(fill="x")
        self._nav_buttons: dict[str, tk.Button] = {}
        self._nav_specs = [
            ("phone", "📱", "Phone"),
            ("messages", "💬", "Messages"),
            ("calls", "📞", "Calls"),
            ("photos", "🖼️", "Photos"),
        ]
        for key, icon, label in self._nav_specs:
            btn = tk.Button(
                nav_wrap,
                text=f"{icon}  {label}",
                command=lambda k=key: self._select_tab(k),
                bg=ui.SURFACE,
                fg=ui.MUTED,
                activebackground=ui.CARD,
                activeforeground=ui.FG,
                relief="flat",
                bd=0,
                highlightthickness=0,
                font=("Segoe UI", 10, "bold"),
                pady=8,
                cursor="hand2",
            )
            btn.pack(side="left", fill="x", expand=True, padx=4)
            self._nav_buttons[key] = btn

        self._select_tab("phone")

    def _select_tab(self, key: str):
        self.active_tab = key
        pages = {
            "phone": self.page_phone,
            "messages": self.page_msgs,
            "calls": self.page_calls,
            "photos": self.page_photos,
        }
        for k, frame in pages.items():
            if k == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        self._update_nav_badges()
        self.views.ensure_tab_loaded(key)

    def _refresh_chrome(self):
        st = hub.status
        if hub.connected:
            self.pill_conn.configure(text="● Connected", bg=ui.GOOD_BG, fg=ui.GOOD)
            model = st.get("model") or "Android Phone"
            android_v = st.get("android")
            b = st.get("battery", -1)
            charging = bool(st.get("charging"))
            net = str(st.get("network", "unknown")).capitalize()
            self.hdr_sub.configure(text=f"{model}" + (f" • Android {android_v}" if android_v else ""))
            batt_str = f"🔋 {b}%{' ⚡' if charging else ''}" if (b is not None and b >= 0) else "🔋 --"
            self.pill_batt.configure(text=batt_str, fg=ui.GOOD if (b and b > 25) else ui.WARN)
            self.pill_net.configure(text=f"📶 {net}", fg=ui.FG)
            self.hdr_ring_btn.configure(text="🔕 Stop Ring" if st.get("finding") else "🔔 Ring")
            self.hdr_dnd_btn.configure(text="🌙 DND On" if st.get("dnd") else "🌙 DND")
        else:
            self.pill_conn.configure(text="○ Offline", bg=ui.BAD_BG, fg=ui.BAD_FG)
            self.hdr_sub.configure(text="Open PC Helper on phone to link")
            self.pill_batt.configure(text="🔋 --", fg=ui.MUTED)
            self.pill_net.configure(text="📶 --", fg=ui.MUTED)
        self._update_nav_badges()

    def _update_nav_badges(self):
        unread = sum(int(t.get("unread", 0) or 0) for t in hub.threads)
        call_st = (hub.call_state or {}).get("state", "idle")
        for key, icon, label in self._nav_specs:
            btn = self._nav_buttons[key]
            txt = f"{icon}  {label}"
            if key == "messages" and unread > 0:
                txt = f"{icon}  {label} ({unread})"
            elif key == "calls" and call_st == "ringing":
                txt = "📲  Incoming!"
            elif key == "calls" and call_st == "offhook":
                txt = "📞  On Call"
            is_active = self.active_tab == key
            if key == "calls" and call_st == "ringing" and not is_active:
                btn.configure(text=txt, bg=ui.GOOD_BG, fg=ui.GOOD)
            elif is_active:
                btn.configure(text=txt, bg=ui.PRIMARY, fg=ui.FG)
            else:
                btn.configure(text=txt, bg=ui.SURFACE, fg=ui.MUTED)

    # Compatibility delegates for tests or callers
    def _refresh_conversation(self, keep_scroll: bool = False):
        self.views.refresh_conversation(keep_scroll=keep_scroll)

    def _refresh_photos(self):
        self.views.refresh_photos()

    def _dial_append(self, ch: str):
        self.views._dial_append(ch)

    def _dial_backspace(self):
        self.views._dial_backspace()

    def _open_photo_lightbox(self):
        self.views._open_photo_lightbox()

    @property
    def selected_address(self):
        return self.views.selected_address

    @selected_address.setter
    def selected_address(self, val):
        self.views.selected_address = val

    @property
    def selected_photo(self):
        return self.views.selected_photo

    @selected_photo.setter
    def selected_photo(self, val):
        self.views.selected_photo = val
