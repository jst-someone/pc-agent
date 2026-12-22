"""
Main 4-Area Windows 11 Fluent Application Shell for PC Agent.

Areas:
1. Collapsible Sidebar (brand, live device profile, active nav indicators, badges, tooltips, bottom pinned footer)
2. Header (page title, contextual search, notification bell popover, theme toggle, quick actions)
3. Main Content Host (Dashboard, Phone, Messages, Calls, Photos, Devices, Activity, Pairing, Settings)
4. Bottom Status Strip (connection state, LAN/Relay info, background transfers, service status)
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import sys
import tkinter as tk
from typing import Callable

from phone_link import hub
from phone_link_ui import PhoneLinkViews
from ui.components import (
    FluentButton,
    IconButton,
    ModernCard,
    PrimaryButton,
    SearchBar,
    SecondaryButton,
    StatusBadge,
    ToastNotification,
    Tooltip,
    bind_responsive_wrap,
    friendly_device_name,
)
from ui.pages.activity import ActivityPage
from ui.pages.assistant import AssistantPage
from ui.pages.dashboard import DashboardPage
from ui.pages.devices import DevicesPage
from ui.pages.pairing import PairingPage
from ui.pages.settings import SettingsPage
from ui.quick_command_bar import QuickCommandBar
from ui.theme import SPACE_MD, SPACE_SM, px, sync_tk_scaling, theme_mgr
from ui.threading_utils import UiStallWatchdog, register_ui_root
from ui.window_manager import (
    WindowManager,
    apply_dwm_chrome,
    auto_size_dialog,
    get_monitor_work_area,
    install_dpi_change_handler,
)
import win_ui as ui

log = logging.getLogger("app_shell")


def ellipsize_px(text: str, measure_fn: Callable[[str], int], avail_px: int) -> tuple[str, bool]:
    """Ellipsizes text to fit avail_px; returns (display_text, was_truncated)."""
    raw = str(text or "")
    if not raw or avail_px <= 16:
        return ("…" if raw else "", bool(raw))
    if measure_fn(raw) <= avail_px:
        return (raw, False)
    lo, hi = 0, len(raw)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure_fn(raw[:mid] + "…") <= avail_px:
            lo = mid
        else:
            hi = mid - 1
    return ((raw[:lo] + "…") if lo > 0 else "…", True)


def compute_sidebar_metrics(
    titles: list[str] | tuple[str, ...],
    measure_fn: Callable[[str], int],
    *,
    scale: float = 1.0,
) -> dict[str, int]:
    """Computes DPI-scaled expanded/compact sidebar widths from actual measured nav labels."""
    s = max(1.0, min(2.5, float(scale)))
    icon_px = max(24, int(round(28 * s)))
    badge_px = int(round(36 * s))
    chrome_px = int(round(60 * s)) + badge_px
    widest = max((int(measure_fn(t)) for t in titles), default=80)
    min_exp = int(round(212 * s))
    max_exp = int(round(360 * s))
    expanded_w = max(min_exp, min(max_exp, icon_px + widest + chrome_px))
    compact_w = max(62, int(round(72 * s)))
    compact_thresh = min(1040, max(880, expanded_w + int(round(520 * min(s, 1.35)))))
    text_avail_px = max(48, expanded_w - icon_px - chrome_px + int(round(8 * s)))
    return {
        "expanded_w": expanded_w,
        "compact_w": compact_w,
        "compact_thresh": compact_thresh,
        "text_avail_px": text_avail_px,
    }


class AppShell:
    """Orchestrates WindowManager, 4-area Fluent shell, pages, theme switching, and tray restore."""

    def __init__(
        self,
        controller,
        *,
        initial_view: str | None = None,
        poll_events_cb: Callable[[], tuple[bool, str | None, list[str], bool]] | None = None,
        start_hidden: bool = False,
    ):
        ui.enable_dpi_awareness()
        self.ctrl = controller
        self._poll_events_cb = poll_events_cb

        prefs = self._safe_ui_prefs()
        theme_mgr.set_theme(
            theme=prefs.get("theme", "dark"),
            accent=prefs.get("accent", "blue"),
            density=prefs.get("density", "comfortable"),
        )

        self.root = tk.Tk()
        sync_tk_scaling(self.root)
        register_ui_root(self.root)
        self.root.title("PC Agent — Windows Phone Companion")
        ui.apply_window_icon(self.root)
        ui.style_ttk(self.root)

        self.active_view = initial_view or self._resolve_default_view(prefs)
        self._manual_sidebar_compact: bool | None = None
        self._sidebar_compact: bool | None = None
        self._hdr_compact: bool | None = None
        self._poll_id = None
        self._pin_timer_sec = 0
        self._logo_tk = None
        self._notifications_log: list[tuple[str, str, str]] = []  # (cat, title, body)
        self._notif_popover = None
        self._pending_dirty_while_hidden = False

        wl, wt, wr, wb = get_monitor_work_area(self.root)
        shell_min_w = min(px(720, self.root), max(480, (wr - wl) - 24))
        shell_min_h = min(px(520, self.root), max(380, (wb - wt) - 24))
        self.wm = WindowManager(
            self.root,
            remember_geometry=bool(prefs.get("remember_geometry", True)),
            close_to_tray=bool(prefs.get("close_to_tray", True)),
            minimize_to_tray=bool(prefs.get("minimize_to_tray", False)),
            initial_bounds=prefs.get("window_bounds"),
            on_save_bounds=self._persist_window_bounds,
            on_state_changed=lambda _st: self._refresh_status_bar(),
            on_close_exit=self.ctrl.quit_agent,
            min_w=shell_min_w,
            min_h=shell_min_h,
        )

        self._sidebar_metrics = {"expanded_w": px(224, self.root), "compact_w": px(72, self.root), "compact_thresh": px(880, self.root), "text_avail_px": px(130, self.root)}
        self._shell_frame = None
        self._build_shell()
        self.root.bind("<Destroy>", self._on_root_destroy, add="+")
        install_dpi_change_handler(self.root, self._on_dpi_changed)
        apply_dwm_chrome(self.root, dark=theme_mgr.palette.is_dark)
        self.quick_bar = QuickCommandBar(
            self.root,
            self.ctrl,
            on_open_full=lambda: (self.switch_view("assistant"), self.wm.restore(bring_to_front=True)),
            on_toast=self.show_toast,
        )

        hub.add_listener(self._on_hub_event)
        self.root.bind("<Configure>", self._on_root_configure, add="+")

        self.switch_view(self.active_view)
        self.refresh_all()
        if hub.connected:
            hub.refresh_status()
        self._apply_responsive_shell(self.root.winfo_width() or 1140, self.root.winfo_height() or 740)
        if start_hidden:
            try:
                self.wm.hide_to_tray()
            except Exception:
                self.root.withdraw()
        self.stall_watchdog = UiStallWatchdog(self.root, interval_ms=100, threshold_ms=500.0)
        self.stall_watchdog.start()
        self._poll_id = self.root.after(250, self._poll)

    def _safe_ui_prefs(self) -> dict:
        if hasattr(self.ctrl, "get_ui_prefs"):
            try:
                return self.ctrl.get_ui_prefs()
            except Exception:
                pass
        return {}

    def _persist_window_bounds(self, bounds: dict):
        if hasattr(self.ctrl, "update_ui_prefs"):
            try:
                self.ctrl.update_ui_prefs(window_bounds=bounds)
            except Exception:
                pass

    def _resolve_default_view(self, prefs: dict) -> str:
        paired = bool(self.ctrl.is_paired())
        if not paired:
            return "pairing"
        pref_page = str(prefs.get("default_page", "smart") or "smart")
        if pref_page != "smart" and pref_page in (
            "dashboard", "phone", "messages", "calls", "photos", "devices", "activity", "pairing", "settings"
        ):
            return pref_page
        return "dashboard"

    def run(self):
        self.root.mainloop()

    def _on_hub_event(self, event: str):
        # Forwarded via controller poll queue from main_app_ui
        pass

    def _on_root_destroy(self, event=None):
        if event is not None and event.widget is not self.root:
            return
        if getattr(self, "stall_watchdog", None) is not None:
            self.stall_watchdog.stop()
        if self._poll_id is not None:
            try:
                self.root.after_cancel(self._poll_id)
            except Exception:
                pass
            self._poll_id = None

    def destroy(self):
        hub.remove_listener(self._on_hub_event)
        self._on_root_destroy()
        self.wm.cleanup()
        if hasattr(self, "quick_bar"):
            self.quick_bar.destroy()
        self.root.destroy()

    # ------------------------------------------------------------------ Shell Construction

    def _build_shell(self):
        if self._shell_frame is not None:
            self._shell_frame.destroy()
            self._shell_frame = None

        p = theme_mgr.palette
        self.root.configure(bg=p.BG)
        ui.style_ttk(self.root)

        self._shell_frame = tk.Frame(self.root, bg=p.BG)
        self._shell_frame.pack(fill="both", expand=True)

        body_split = tk.Frame(self._shell_frame, bg=p.BG)
        body_split.pack(fill="both", expand=True)

        # 1. Left NavigationView Sidebar (width measured from labels & DPI-scaled)
        self.sidebar = tk.Frame(body_split, bg=p.SURFACE, width=self._sidebar_metrics["expanded_w"])
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        tk.Frame(body_split, bg=p.BORDER, width=1).pack(side="left", fill="y")

        # Brand + Collapse Hamburger
        brand = tk.Frame(self.sidebar, bg=p.SURFACE, padx=12, pady=12)
        brand.pack(fill="x")
        self._brand_logo_lbl = tk.Label(brand, bg=p.SURFACE)
        self._brand_logo_lbl.pack(side="left", padx=(0, 8))
        self._load_brand_logo(self._brand_logo_lbl)

        self._brand_txt = tk.Frame(brand, bg=p.SURFACE)
        self._brand_txt.pack(side="left", fill="x", expand=True)
        tk.Label(self._brand_txt, text="PC Agent", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(13, bold=True), anchor="w").pack(anchor="w")
        tk.Label(self._brand_txt, text="Windows 11", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(8), anchor="w").pack(anchor="w")

        self.collapse_btn = IconButton(brand, "☰", self._toggle_sidebar_collapse, tooltip="Toggle compact sidebar", size=11)
        self.collapse_btn.pack(side="right")

        tk.Frame(self.sidebar, bg=p.BORDER, height=1).pack(fill="x", padx=12, pady=(0, 8))

        # Nav items (uniform fixed icon column + aligned title + badge)
        self._nav_items: dict[str, dict] = {}
        nav_top = tk.Frame(self.sidebar, bg=p.SURFACE)
        nav_top.pack(fill="both", expand=True, padx=8)

        self._nav_defs = [
            ("dashboard", "⌂", "Dashboard"),
            ("assistant", "✦", "Assistant"),
            ("phone", "▤", "Phone"),
            ("messages", "◈", "Messages"),
            ("calls", "✆", "Calls"),
            ("photos", "◫", "Photos"),
            ("devices", "⛨", "Devices"),
            ("activity", "≡", "Activity Log"),
        ]
        for key, icon, title in self._nav_defs:
            self._add_nav_item(nav_top, key, icon, title)

        # Persistent Bottom Footer Nav
        tk.Frame(self.sidebar, bg=p.BORDER, height=1).pack(fill="x", padx=12, pady=(6, 6))
        nav_foot = tk.Frame(self.sidebar, bg=p.SURFACE)
        nav_foot.pack(fill="x", padx=8, pady=(0, 10))
        self._add_nav_item(nav_foot, "pairing", "⇄", "Pairing")
        self._add_nav_item(nav_foot, "settings", "⚙", "Settings")
        self._recompute_sidebar_metrics()

        # Right Workspace
        right = tk.Frame(body_split, bg=p.BG)
        right.pack(side="left", fill="both", expand=True)

        # 2. Header Area (responsive 1-row when wide, 2-row when narrow / app-over-app)
        hdr = tk.Frame(right, bg=p.SURFACE, padx=16, pady=10)
        hdr.pack(fill="x")
        self._hdr_frame = hdr
        tk.Frame(right, bg=p.BORDER, height=1).pack(fill="x")

        self._hdr_top = tk.Frame(hdr, bg=p.SURFACE)
        self._hdr_top.pack(fill="x")

        hdr_l = tk.Frame(self._hdr_top, bg=p.SURFACE)
        hdr_l.pack(side="left", fill="x", expand=True)
        self.page_title = tk.Label(hdr_l, text="Dashboard", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(15, bold=True), anchor="w")
        self.page_title.pack(anchor="w")
        self.page_sub = tk.Label(hdr_l, text="", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(8), anchor="w")
        self.page_sub.pack(anchor="w")

        self._hdr_r = tk.Frame(self._hdr_top, bg=p.SURFACE)
        self._hdr_r.pack(side="right")

        self.global_search = SearchBar(self._hdr_r, "Search...", on_change=self._on_global_search, width=15)
        self.global_search.pack(side="left", padx=(0, 8))

        self.notif_btn = SecondaryButton(
            self._hdr_r, "◎ Alerts", self._toggle_notif_popover, padx=9, pady=5, size=9, tooltip="View recent notifications"
        )
        self.notif_btn.pack(side="left", padx=(0, 6))

        self.theme_btn = SecondaryButton(
            self._hdr_r,
            "◐ Light" if p.is_dark else "◑ Dark",
            self._quick_toggle_theme,
            tooltip="Switch between Dark and Light theme",
            padx=9,
            pady=5,
            size=9,
        )
        self.theme_btn.pack(side="left", padx=(0, 6))

        # Parent = _hdr_frame so it can pack inside _hdr_r OR below _hdr_top cleanly
        self._hdr_actions = tk.Frame(self._hdr_frame, bg=p.SURFACE)
        self._hdr_actions.pack(side="left", in_=self._hdr_r)

        self.hdr_pair_btn = SecondaryButton(
            self._hdr_actions, "⇄ Pair Info", lambda: self.switch_view("pairing"), padx=10, pady=5, size=9
        )
        self.hdr_pair_btn.pack(side="left", padx=(0, 6))

        self.hdr_send_btn = SecondaryButton(
            self._hdr_actions, "↗ Send File", self.ctrl.pick_and_send_files, padx=10, pady=5, size=9
        )
        self.hdr_send_btn.pack(side="left", padx=(0, 6))

        self.hdr_screen_btn = PrimaryButton(
            self._hdr_actions, "◰ Screen", self.ctrl.open_mobile_viewer, padx=12, pady=5, size=9
        )
        self.hdr_screen_btn.pack(side="left")

        # 3. Main Content Host
        self.view_host = tk.Frame(right, bg=p.BG)
        self.view_host.pack(fill="both", expand=True, padx=14, pady=(10, 4))

        self.views: dict[str, tk.Frame] = {}
        for k in ("dashboard", "assistant", "pairing", "phone", "messages", "calls", "photos", "devices", "activity", "settings"):
            self.views[k] = tk.Frame(self.view_host, bg=p.BG)

        self.dashboard_page = DashboardPage(
            self.views["dashboard"],
            self.ctrl,
            on_navigate=self.switch_view,
            on_send_files=self.ctrl.pick_and_send_files,
            on_open_folder=self._open_downloads_dir,
            on_open_viewer=self.ctrl.open_mobile_viewer,
            on_toast=self.show_toast,
        )
        self.assistant_page = AssistantPage(
            self.views["assistant"],
            self.ctrl,
            on_toast=self.show_toast,
            on_navigate=self.switch_view,
        )
        self.pairing_page = PairingPage(
            self.views["pairing"],
            self.ctrl,
            on_navigate=self.switch_view,
            on_toast=self.show_toast,
        )
        self.phone_views = PhoneLinkViews(
            self.root,
            self.views["phone"],
            self.views["messages"],
            self.views["calls"],
            self.views["photos"],
            received_folder=self.ctrl.get_downloads_dir(),
            on_toast=self.show_toast,
            on_select_tab=self.switch_view,
            on_status_changed=self._refresh_sidebar_badges,
        )
        self.devices_page = DevicesPage(
            self.views["devices"],
            self.ctrl,
            on_navigate=self.switch_view,
            on_toast=self.show_toast,
            on_changed=self.refresh_all,
        )
        self.activity_page = ActivityPage(
            self.views["activity"],
            self.ctrl,
            on_toast=self.show_toast,
        )
        self.settings_page = SettingsPage(
            self.views["settings"],
            self.ctrl,
            on_toast=self.show_toast,
            on_navigate=self.switch_view,
            on_theme_changed=self._rebuild_for_theme,
            on_window_prefs_changed=self._apply_window_prefs,
        )

        # In-app Toast overlay strip
        self.toast_bar = ToastNotification(right, bg=p.BG)
        self.toast_bar.pack(fill="x", padx=14, pady=(0, 2))

        # 4. Persistent Bottom Status Bar
        tk.Frame(self._shell_frame, bg=p.BORDER, height=1).pack(fill="x")
        sbar = tk.Frame(self._shell_frame, bg=p.SURFACE, padx=14, pady=5)
        sbar.pack(fill="x")
        self.bot_conn_lbl = tk.Label(sbar, text="○ Idle", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(8, bold=True))
        self.bot_conn_lbl.pack(side="left")
        self.bot_xfer_lbl = tk.Label(sbar, text="Transfers: Idle", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(8))
        self.bot_xfer_lbl.pack(side="left", padx=(16, 0))
        self.bot_svc_lbl = tk.Label(sbar, text="Background Service Active", bg=p.SURFACE, fg=p.GOOD, font=theme_mgr.font(8))
        self.bot_svc_lbl.pack(side="right")

        self._sidebar_compact = None
        self._hdr_compact = None

    def _load_brand_logo(self, target_lbl):
        p = theme_mgr.palette
        try:
            from PIL import Image, ImageTk

            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
            logo_p = base / "app_logo.png"
            if logo_p.exists():
                im = Image.open(logo_p).convert("RGBA").resize((34, 34), Image.Resampling.LANCZOS)
                self._logo_tk = ImageTk.PhotoImage(im, master=self.root)
                target_lbl.configure(image=self._logo_tk)
                return
        except Exception:
            pass
        target_lbl.configure(text="▤", bg=p.PRIMARY, fg="#FFFFFF", font=theme_mgr.font(11, bold=True), padx=6, pady=2)

    def _add_nav_item(self, parent, key: str, icon: str, title: str):
        p = theme_mgr.palette
        row = tk.Frame(parent, bg=p.SURFACE, cursor="hand2")
        row.pack(fill="x", pady=1)
        bar = tk.Frame(row, bg=p.SURFACE, width=4)
        bar.pack(side="left", fill="y", pady=5)

        content = tk.Frame(row, bg=p.SURFACE, padx=6, pady=theme_mgr.pad(5), cursor="hand2")
        content.pack(side="left", fill="x", expand=True)

        # Fixed-width icon cell guarantees identical gap across Photos, Devices & Security, etc.
        icon_lbl = tk.Label(
            content,
            text=icon,
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(11),
            width=2,
            anchor="center",
            cursor="hand2",
        )
        icon_lbl.pack(side="left")

        text_lbl = tk.Label(
            content,
            text=title,
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(10, bold=True),
            anchor="w",
            cursor="hand2",
        )
        text_lbl.pack(side="left", fill="x", expand=True, padx=(6, 0))

        badge_lbl = tk.Label(
            content,
            text="",
            bg=p.PRIMARY,
            fg=p.PRIMARY_FG,
            font=theme_mgr.font(8, bold=True),
            padx=5,
            pady=1,
            cursor="hand2",
        )

        click_widgets = (row, bar, content, icon_lbl, text_lbl, badge_lbl)
        for w in click_widgets:
            w.bind("<Button-1>", lambda _e, k=key: self.switch_view(k), add="+")
            w.bind("<Enter>", lambda _e, k=key: self._on_nav_hover(k, True), add="+")
            w.bind("<Leave>", lambda _e, k=key: self._on_nav_hover(k, False), add="+")

        tip = Tooltip(row, title)
        self._nav_items[key] = {
            "row": row,
            "bar": bar,
            "content": content,
            "icon": icon_lbl,
            "text": text_lbl,
            "badge": badge_lbl,
            "tip": tip,
            "title": title,
            "base_icon": icon,
        }

    def _on_nav_hover(self, key: str, entering: bool):
        if key == self.active_view or key not in self._nav_items:
            return
        p = theme_mgr.palette
        item = self._nav_items[key]
        bg = p.CARD_HOVER if entering else p.SURFACE
        fg = p.FG if entering else p.MUTED
        for k in ("row", "content", "icon", "text"):
            item[k].configure(bg=bg)
        item["icon"].configure(fg=fg)
        item["text"].configure(fg=fg)

    # ------------------------------------------------------------------ Responsive & Theme

    def _toggle_sidebar_collapse(self):
        cur = bool(self._sidebar_compact)
        self._manual_sidebar_compact = not cur
        self._apply_responsive_shell(self.root.winfo_width() or 1140, self.root.winfo_height() or 740)

    def _on_dpi_changed(self, scale: float, suggested_rect: tuple[int, int, int, int] | None = None):
        """Updates Tk minsize, sidebar metrics, and responsive layout when monitor DPI changes."""
        if not self.root.winfo_exists():
            return
        self.root._ui_dpi_scale = max(1.0, min(2.5, float(scale)))
        wl, wt, wr, wb = get_monitor_work_area(self.root)
        new_min_w = min(px(720, self.root, scale=scale), max(480, (wr - wl) - 24))
        new_min_h = min(px(520, self.root, scale=scale), max(380, (wb - wt) - 24))
        self.wm.update_minsize(new_min_w, new_min_h)
        self._recompute_sidebar_metrics(scale_override=scale)
        if suggested_rect is not None:
            l, t, r, b = suggested_rect
            sw = max(new_min_w, r - l)
            sh = max(new_min_h, b - t)
            try:
                self.root.geometry(f"{sw}x{sh}+{l}+{t}")
            except Exception:
                pass
        self._apply_responsive_shell(self.root.winfo_width() or 1140, self.root.winfo_height() or 740)

    def _on_root_configure(self, event):
        if event.widget is self.root:
            self._apply_responsive_shell(event.width, event.height)

    def _recompute_sidebar_metrics(self, scale_override: float | None = None) -> dict[str, int]:
        from tkinter import font as tkfont

        scale = theme_mgr.dpi_scale(self.root) if scale_override is None else max(1.0, float(scale_override))
        fnt = tkfont.Font(root=self.root, font=theme_mgr.font(10, bold=True, root=self.root))
        titles = [
            str(item["title"])
            for item in getattr(self, "_nav_items", {}).values()
        ] or [t for _k, _i, t in getattr(self, "_nav_defs", [])] + ["Pairing", "Settings"]
        metrics = compute_sidebar_metrics(titles, fnt.measure, scale=scale)
        self._sidebar_metrics = metrics
        self._sidebar_fnt = fnt
        if hasattr(self, "sidebar") and self.sidebar.winfo_exists():
            compact = bool(self._sidebar_compact)
            self.sidebar.configure(width=metrics["compact_w"] if compact else metrics["expanded_w"])
        return metrics

    def _apply_responsive_shell(self, width: int, height: int):
        if width < 100 or height < 100:
            return
        metrics = getattr(self, "_sidebar_metrics", None) or self._recompute_sidebar_metrics()
        compact_side = (width < metrics["compact_thresh"]) if self._manual_sidebar_compact is None else self._manual_sidebar_compact
        target_w = metrics["compact_w"] if compact_side else metrics["expanded_w"]
        if compact_side != self._sidebar_compact or int(self.sidebar.cget("width") or 0) != target_w:
            self._sidebar_compact = compact_side
            self.sidebar.configure(width=target_w)
            if compact_side:
                self._brand_txt.pack_forget()
                self._brand_logo_lbl.pack_forget()
                self.collapse_btn.pack_configure(side="top", pady=2)
            else:
                self.collapse_btn.pack_configure(side="right", pady=0)
                self._brand_logo_lbl.pack(side="left", padx=(0, 8), before=self.collapse_btn)
                self._brand_txt.pack(side="left", fill="x", expand=True, before=self.collapse_btn)
            self._refresh_sidebar_badges()
            self._refresh_status_bar()
        # Keep all nav items visible even on shorter windows by tightening vertical padding below 700px
        nav_pady = 2 if height < 700 else theme_mgr.pad(5)
        for item in self._nav_items.values():
            try:
                item["content"].configure(pady=nav_pady)
            except Exception:
                pass

        # Header mode: 0 = full 1 row | 1 = no search, compact buttons | 2 = stacked 2 rows (< 780px / narrow)
        hdr_mode = 2 if width < px(780, self.root) else (1 if width < px(1020, self.root) else 0)
        if hdr_mode != self._hdr_compact:
            self._hdr_compact = hdr_mode
            self._hdr_actions.pack_forget()
            self.global_search.pack_forget()
            if hdr_mode == 0:
                self.global_search.pack(side="left", padx=(0, 8), before=self.notif_btn)
                self._hdr_actions.pack(side="left", in_=self._hdr_r)
                self.hdr_pair_btn.configure(text="⇄ Pair Info", padx=10)
                self.hdr_send_btn.configure(text="↗ Send File", padx=10)
                self.hdr_screen_btn.configure(text="◰ Screen", padx=12)
                self._hdr_frame.configure(padx=16, pady=10)
                self.view_host.pack_configure(padx=14, pady=(10, 4))
            elif hdr_mode == 1:
                self._hdr_actions.pack(side="left", in_=self._hdr_r)
                self.hdr_pair_btn.configure(text="⇄ Pair", padx=9)
                self.hdr_send_btn.configure(text="↗ Send", padx=9)
                self.hdr_screen_btn.configure(text="◰ Screen", padx=10)
                self._hdr_frame.configure(padx=12, pady=8)
                self.view_host.pack_configure(padx=10, pady=(8, 2))
            else:
                # 2nd row under title so nothing ever squeezes offscreen in half-screen / overlay size
                self._hdr_actions.pack(fill="x", pady=(6, 0), in_=self._hdr_frame)
                self.hdr_pair_btn.configure(text="⇄ Pair", padx=8)
                self.hdr_send_btn.configure(text="↗ Send", padx=8)
                self.hdr_screen_btn.configure(text="◰ Screen", padx=9)
                self._hdr_frame.configure(padx=10, pady=8)
                self.view_host.pack_configure(padx=8, pady=(6, 2))

        if height < 560:
            self.page_sub.pack_forget()
        elif not self.page_sub.winfo_ismapped():
            self.page_sub.pack(anchor="w")

        # Hide secondary bottom bar items on narrow windows so nothing clips
        if width < 600:
            self.bot_xfer_lbl.pack_forget()
            self.bot_svc_lbl.pack_forget()
        else:
            if not self.bot_xfer_lbl.winfo_ismapped():
                self.bot_xfer_lbl.pack(side="left", padx=(16, 0))
            if not self.bot_svc_lbl.winfo_ismapped():
                self.bot_svc_lbl.pack(side="right")

    def _quick_toggle_theme(self):
        new_theme = "light" if theme_mgr.theme_name == "dark" else "dark"
        if hasattr(self.ctrl, "update_ui_prefs"):
            self.ctrl.update_ui_prefs(theme=new_theme)
        theme_mgr.set_theme(theme=new_theme)
        self._rebuild_for_theme()

    def _rebuild_for_theme(self):
        cur_view = self.active_view
        apply_dwm_chrome(self.root, dark=theme_mgr.palette.is_dark)
        self._build_shell()
        self.switch_view(cur_view)
        self.refresh_all()
        self._apply_responsive_shell(self.root.winfo_width() or 1140, self.root.winfo_height() or 740)

    def _apply_window_prefs(self, prefs: dict):
        self.wm.update_preferences(
            remember_geometry=bool(prefs.get("remember_geometry", True)),
            close_to_tray=bool(prefs.get("close_to_tray", True)),
            minimize_to_tray=bool(prefs.get("minimize_to_tray", False)),
        )

    # ------------------------------------------------------------------ Navigation & Header Search

    def switch_view(self, key: str):
        if key not in self.views:
            key = "dashboard"
        self.active_view = key
        for k, frame in self.views.items():
            if k == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()

        titles = {
            "dashboard": ("Dashboard", "Device overview, quick actions, and live recent activity"),
            "assistant": ("AI Assistant", "Text control across your PC & Android phone with safety gate and audit log"),
            "pairing": ("Pairing & Connection Details", "PIN countdown, QR code, LAN IP & Internet Relay details"),
            "phone": ("Phone Status", "Battery, connectivity, Ring My Phone & Do Not Disturb"),
            "messages": ("Messages", "Read and reply to SMS conversations"),
            "calls": ("Calls", "Recent calls, incoming call alerts & keypad"),
            "photos": ("Photos", "Browse phone gallery and save full originals"),
            "devices": ("Devices & Security", "Paired phones, granular permissions & folder limits"),
            "activity": ("Activity Log", "Searchable history of sessions, transfers & events"),
            "settings": ("Settings", "Appearance, Window behaviour, Notifications & Service controls"),
        }
        t, sub = titles.get(key, ("PC Agent", ""))
        self.page_title.configure(text=t)
        self.page_sub.configure(text=sub)
        self._refresh_sidebar_badges()

        if key == "dashboard":
            self.dashboard_page.refresh()
        elif key == "assistant":
            self.assistant_page.refresh()
        elif key in ("phone", "messages", "calls", "photos"):
            self.phone_views.ensure_tab_loaded(key)
        elif key == "pairing":
            self.pairing_page.refresh()
        elif key == "devices":
            self.devices_page.refresh()
        elif key == "activity":
            self.activity_page.refresh()
        elif key == "settings":
            self.settings_page.refresh()

    def _on_global_search(self, query: str):
        q = (query or "").strip()
        if self.active_view == "messages":
            self.phone_views.search_threads(q)
        elif self.active_view == "calls" and hasattr(self.phone_views, "filter_calls"):
            self.phone_views.filter_calls(q)
        elif self.active_view == "photos" and hasattr(self.phone_views, "filter_photos"):
            self.phone_views.filter_photos(q)
        elif self.active_view == "activity":
            self.activity_page.search_bar.var.set(q)
        elif self.active_view == "settings":
            self.settings_page.search_bar.var.set(q)
        elif self.active_view == "devices" and hasattr(self.devices_page, "filter_devices"):
            self.devices_page.filter_devices(q)
        elif self.active_view == "assistant" and hasattr(self.assistant_page, "filter_output"):
            self.assistant_page.filter_output(q)
        elif self.active_view == "dashboard" and q:
            self.switch_view("activity")
            self.activity_page.search_bar.var.set(q)

    # ------------------------------------------------------------------ Notifications Popover & Toasts

    def show_toast(self, text: str, tone: str = "info"):
        self.toast_bar.show(text, tone=tone)

    def _record_notification(self, cat: str, title: str, body: str):
        self._notifications_log.insert(0, (cat, title, body))
        del self._notifications_log[25:]
        count = len(self._notifications_log)
        if hasattr(self, "notif_btn"):
            self.notif_btn.configure(text=f"◎ Alerts ({count})" if count else "◎ Alerts")

    def _toggle_notif_popover(self):
        if self._notif_popover is not None and self._notif_popover.winfo_exists():
            self._notif_popover.destroy()
            self._notif_popover = None
            return
        p = theme_mgr.palette
        pop = tk.Toplevel(self.root)
        pop.title("Notifications")
        pop.configure(bg=p.SURFACE)
        pop.transient(self.root)
        pop.resizable(True, True)
        self._notif_popover = pop

        hdr = tk.Frame(pop, bg=p.SURFACE, padx=14, pady=10)
        hdr.pack(fill="x")
        tk.Label(hdr, text="Recent Notifications", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(11, bold=True)).pack(side="left")

        def _clr():
            self._notifications_log.clear()
            self.notif_btn.configure(text="◎ Alerts")
            pop.destroy()

        SecondaryButton(hdr, "Clear", _clr, padx=8, pady=3, size=8).pack(side="right")
        tk.Frame(pop, bg=p.BORDER, height=1).pack(fill="x")

        body = tk.Frame(pop, bg=p.BG, padx=10, pady=10)
        body.pack(fill="both", expand=True)
        if not self._notifications_log:
            tk.Label(body, text="No new notifications yet.", bg=p.BG, fg=p.MUTED, font=theme_mgr.font(9), pady=px(18, pop)).pack()
        else:
            for _cat, title, msg in self._notifications_log[:8]:
                row = tk.Frame(body, bg=p.CARD, padx=px(10, pop), pady=px(6, pop), highlightbackground=p.BORDER, highlightthickness=1)
                row.pack(fill="x", pady=px(3, pop))
                tk.Label(row, text=title, bg=p.CARD, fg=p.FG, font=theme_mgr.font(9, bold=True), anchor="w").pack(fill="x")
                if msg:
                    ml = tk.Label(row, text=msg, bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8), anchor="w", wraplength=px(280, pop), justify="left")
                    ml.pack(fill="x")
                    bind_responsive_wrap(ml, row, margin_px=24, min_wrap=140)

        w, h, rx, ry = auto_size_dialog(pop, self.root, min_w=330, min_h=160, max_frac=0.75, resizable=True, bind_esc=True)
        try:
            wl, wt, wr, wb = get_monitor_work_area(self.root)
            btn_x = max(wl + 12, self.notif_btn.winfo_rootx() - max(px(220, pop), w - self.notif_btn.winfo_width()))
            btn_y = self.notif_btn.winfo_rooty() + self.notif_btn.winfo_height() + px(6, pop)
            rx = max(wl + 8, min(btn_x, wr - w - 8))
            ry = max(wt + 8, min(btn_y, wb - h - 8))
            pop.geometry(f"{w}x{h}+{rx}+{ry}")
        except Exception:
            pass

    # ------------------------------------------------------------------ Refresh & Polling

    def _refresh_sidebar_badges(self):
        p = theme_mgr.palette
        unread = sum(int(t.get("unread", 0) or 0) for t in hub.threads)
        call_st = (hub.call_state or {}).get("state", "idle")
        compact = bool(self._sidebar_compact)
        metrics = getattr(self, "_sidebar_metrics", None) or self._recompute_sidebar_metrics()
        fnt = getattr(self, "_sidebar_fnt", None)
        for key, item in self._nav_items.items():
            icon = "✆" if (key == "calls" and call_st == "ringing") else item["base_icon"]
            title = item["title"]
            badge_txt = ""
            if key == "messages" and unread > 0:
                badge_txt = str(min(99, unread))
            elif key == "calls" and call_st == "ringing":
                badge_txt = "!"
            elif key == "calls" and call_st == "offhook":
                badge_txt = "ON"

            avail = metrics["text_avail_px"]
            disp_title, truncated = ellipsize_px(title, fnt.measure, avail) if (fnt is not None and not compact) else (title, False)
            tip_text = f"{title} ({badge_txt})" if badge_txt else title
            item["tip"].set_text(tip_text if (compact or truncated) else "")
            active = key == self.active_view
            ringing = key == "calls" and call_st == "ringing" and not active

            bg = p.GOOD_BG if ringing else (p.ACCENT_SOFT if active else p.SURFACE)
            fg = p.GOOD if ringing else (p.ACCENT if active else p.MUTED)
            txt_fg = p.GOOD if ringing else (p.FG if active else p.MUTED)
            border_c = p.GOOD if ringing else (p.BORDER_STRONG if active else p.SURFACE)

            item["row"].configure(bg=bg, highlightbackground=border_c, highlightthickness=1)
            item["bar"].configure(bg=bg)
            item["content"].configure(bg=bg)
            item["icon"].configure(text=icon, bg=bg, fg=fg, width=2)
            item["text"].configure(text=disp_title, bg=bg, fg=txt_fg)

            if compact:
                item["text"].pack_forget()
                if badge_txt:
                    item["badge"].configure(text=badge_txt, bg=p.GOOD if ringing else p.PRIMARY)
                    item["badge"].pack(side="right", padx=(2, 0))
                else:
                    item["badge"].pack_forget()
            else:
                if not item["text"].winfo_ismapped():
                    item["text"].pack(side="left", fill="x", expand=True, padx=(6, 0))
                if badge_txt:
                    item["badge"].configure(text=badge_txt, bg=p.GOOD if ringing else p.PRIMARY)
                    item["badge"].pack(side="right", padx=(4, 0))
                else:
                    item["badge"].pack_forget()

    def _refresh_status_bar(self):
        p = theme_mgr.palette
        connected = bool(self.ctrl.is_connected())
        names = self.ctrl.get_connected_names()
        info = self.ctrl.get_pairing_info()
        conn = self.ctrl.get_connection_details() if hasattr(self.ctrl, "get_connection_details") else {}
        t_stats = self.ctrl.get_transfer_stats() if hasattr(self.ctrl, "get_transfer_stats") else {"active": 0, "total": 0}

        if connected:
            raw_who = ", ".join(names) if names else conn.get("name") or "Phone"
            who, _sub = friendly_device_name(raw_who)
            via = conn.get("via") or "LAN"
            self.bot_conn_lbl.configure(text=f"● Connected — {who} ({via})", fg=p.GOOD)
        else:
            self.bot_conn_lbl.configure(text=f"○ Disconnected • Relay: {info.get('relay_state', 'Disabled')}", fg=p.MUTED)

        active_t = int(t_stats.get("active", 0) or 0)
        total_t = int(t_stats.get("total", 0) or 0)
        self.bot_xfer_lbl.configure(
            text=f"Transfers: {active_t} active" if active_t else f"Transfers: Idle ({total_t} completed)",
            fg=p.ACCENT if active_t else p.MUTED,
        )

    def refresh_all(self):
        self._refresh_status_bar()
        self._refresh_sidebar_badges()
        self.phone_views.received_folder = self.ctrl.get_downloads_dir()
        self.phone_views.refresh_all()
        if self.active_view == "dashboard":
            self.dashboard_page.refresh()
        elif self.active_view == "assistant":
            self.assistant_page.refresh()
        elif self.active_view == "pairing":
            self.pairing_page.refresh()
        elif self.active_view == "devices":
            self.devices_page.refresh()
        elif self.active_view == "activity":
            self.activity_page.refresh()
        elif self.active_view == "settings":
            self.settings_page.refresh()

    def _open_downloads_dir(self):
        folder = Path(self.ctrl.get_downloads_dir())
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:
            self.show_toast("Could not open folder", "bad")

    def _poll(self):
        if self._poll_events_cb is None:
            self._poll_id = self.root.after(250, self._poll)
            return

        quit_now, pending_view, events, open_req = self._poll_events_cb()
        if quit_now:
            self.destroy()
            return

        for ev in events:
            if ev.startswith("toast:"):
                parts = ev.split(":", 3)
                if len(parts) == 4:
                    self._record_notification(parts[1], parts[2], parts[3])

        if "open_quick_bar" in events and hasattr(self, "quick_bar"):
            self.quick_bar.open_bar(trigger_voice=True)

        if "reveal_pairing" in events and hasattr(self, "pairing_page"):
            self.pairing_page.reveal_from_window()

        if any(e.startswith("ai:") for e in events) and hasattr(self, "quick_bar") and self.quick_bar.is_open():
            self.quick_bar.refresh()

        if open_req:
            if pending_view:
                self.switch_view(pending_view)
            self.wm.restore(bring_to_front=True)
            self.refresh_all()
            self._pending_dirty_while_hidden = False

        if not self.wm.is_ui_active():
            if events:
                self._pending_dirty_while_hidden = True
            self._poll_id = self.root.after(400, self._poll)
            return

        if self._pending_dirty_while_hidden:
            self._pending_dirty_while_hidden = False
            self.refresh_all()

        hub_evs = [e[4:] for e in events if e.startswith("hub:")]
        agent_evs = [e for e in events if not e.startswith("hub:") and not e.startswith("toast:")]

        for he in hub_evs:
            self.phone_views.apply_event(he)

        if any(e.startswith("ai:") for e in agent_evs) and self.active_view != "assistant":
            # Surface confirmation popups even when another tab is active
            self.assistant_page.refresh()

        if agent_evs or hub_evs:
            if "pair_ok" in agent_evs and self.active_view == "pairing":
                self.switch_view("dashboard")
                self.show_toast("Phone paired and connected!", "good")
            self.refresh_all()
        elif self.active_view == "pairing":
            self._pin_timer_sec = (self._pin_timer_sec + 1) % 4
            if self._pin_timer_sec == 0:
                self.pairing_page.refresh_countdown()

        self._poll_id = self.root.after(250, self._poll)
