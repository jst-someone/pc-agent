"""
Activity Log Page: searchable, filterable event timeline for sessions, transfers,
Phone Link, and security updates.
"""
from __future__ import annotations

import csv
import datetime
import json
import tkinter as tk
from tkinter import filedialog
from typing import Callable

from assistant.otp import mask_otp_text
from ui.components import (
    EmptyState,
    FluentButton,
    ModernCard,
    ScrollableFrame,
    SearchBar,
    SecondaryButton,
    SectionHeader,
    StatusBadge,
    Tooltip,
)
from ui.theme import SPACE_MD, SPACE_SM, theme_mgr
from ui.threading_utils import run_bg

_EVENT_LABELS = {
    "session_start": "Connected",
    "session_end": "Disconnected",
    "network_online": "Network online",
    "network_offline": "Network offline",
    "agent_start": "Agent started",
    "agent_stop": "Agent stopped",
    "file_upload": "File received",
    "file_download": "File sent",
    "file_error": "File error",
    "pair_success": "Device paired",
    "pair_fail": "Pairing failed",
    "device_revoke": "Device revoked",
    "security_update": "Security updated",
    "phone_link": "Phone Link",
}
_FLAPPING_KINDS = {"session_start", "session_end", "network_online", "network_offline"}


def friendly_event_label(kind: str) -> str:
    k = (kind or "event").strip().lower()
    return _EVENT_LABELS.get(k, k.replace("_", " ").capitalize())


def collapse_activity_events(items: list[dict]) -> list[dict]:
    """Collapse consecutive repeated events (such as connect/disconnect flapping)."""
    out: list[dict] = []
    for it in items:
        kind = str(it.get("kind", "event")).lower()
        detail = str(it.get("detail", ""))
        ts = str(it.get("ts", ""))
        if out:
            prev = out[-1]
            same_event = prev["kind"] == kind and prev["detail"] == detail
            flapping_pair = (
                kind in _FLAPPING_KINDS
                and prev["kind"] in _FLAPPING_KINDS
                and (
                    (kind in {"session_start", "session_end"} and prev["kind"] in {"session_start", "session_end"})
                    or (kind in {"network_online", "network_offline"} and prev["kind"] in {"network_online", "network_offline"})
                )
            )
            if same_event or flapping_pair:
                prev["count"] += 1
                prev["last_ts"] = ts or prev["last_ts"]
                if flapping_pair and prev["kind"] != kind:
                    prev["flapping"] = True
                continue
        out.append({
            "kind": kind,
            "detail": detail,
            "ts": ts,
            "last_ts": ts,
            "count": 1,
            "flapping": False,
        })
    return out


class ActivityPage:
    def __init__(self, parent, ctrl, *, on_toast: Callable[[str, str], None]):
        self.parent = parent
        self.ctrl = ctrl
        self.on_toast = on_toast
        self.filter_kind = "all"
        self.search_query = ""
        self._filter_btns: dict[str, tk.Button] = {}
        self._build()

    def _build(self):
        p = theme_mgr.palette
        card = ModernCard(self.parent, bg=p.SURFACE, padx=16, pady=14)
        card.pack(fill="both", expand=True)

        hdr = SectionHeader(card, "Activity Log", "Live events, file transfers, and security audit trail", bg=p.SURFACE, size=12)
        hdr.pack(fill="x", pady=(0, SPACE_SM))
        ref_btn = SecondaryButton(hdr.actions, "↻ Refresh", self.refresh, padx=10, pady=4, size=9)
        ref_btn.pack(side="right")
        Tooltip(ref_btn, "Reload recent activity log")
        exp_btn = SecondaryButton(hdr.actions, "Export...", self._export_log, padx=10, pady=4, size=9)
        exp_btn.pack(side="right", padx=(0, SPACE_SM))
        Tooltip(exp_btn, "Save visible activity entries as CSV or JSON")

        tools = tk.Frame(card, bg=p.SURFACE)
        tools.pack(fill="x", pady=(0, SPACE_SM))

        self.search_bar = SearchBar(tools, "Search activity...", on_change=self._on_search, width=20)
        self._tools = tools
        self._chips_frame = tk.Frame(tools, bg=p.SURFACE)
        for key, label in (
            ("all", "All"),
            ("transfers", "Transfers"),
            ("sessions", "Sessions"),
            ("security", "Security"),
            ("errors", "Warnings"),
        ):
            b = FluentButton(
                self._chips_frame,
                label,
                lambda k=key: self._set_filter(k),
                variant="primary" if key == "all" else "secondary",
                padx=10,
                pady=4,
                size=8,
            )
            b.pack(side="left", padx=(0, 6), pady=2)
            self._filter_btns[key] = b

        self.scroll = ScrollableFrame(card, bg=p.SURFACE)
        self.scroll.pack(fill="both", expand=True)
        self._narrow: bool | None = None
        self._wrap_w = 420
        self.scroll.canvas.bind("<Configure>", lambda e: self._relayout(e.width), add="+")
        self._relayout(760)

    def _relayout(self, width: int):
        w = max(280, int(width or 0))
        self._wrap_w = max(180, w - 160)
        narrow = w < 560
        if narrow != self._narrow:
            self._narrow = narrow
            self.search_bar.pack_forget()
            self._chips_frame.pack_forget()
            if narrow:
                self.search_bar.pack(fill="x", pady=(0, 6))
                self._chips_frame.pack(fill="x")
            else:
                self.search_bar.pack(side="right", padx=(SPACE_SM, 0))
                self._chips_frame.pack(side="left", fill="x", expand=True)

    def _on_search(self, q: str):
        self.search_query = q.lower()
        self.refresh()

    def _set_filter(self, key: str):
        p = theme_mgr.palette
        self.filter_kind = key
        for k, b in self._filter_btns.items():
            active = k == key
            b._base_bg = p.PRIMARY if active else p.CARD
            b.configure(bg=b._base_bg, fg=p.PRIMARY_FG if active else p.MUTED)
        self.refresh()

    @staticmethod
    def _matches_filter(kind: str, fkey: str) -> bool:
        if fkey == "all":
            return True
        if fkey == "transfers":
            return "file" in kind
        if fkey == "sessions":
            return "session" in kind or "network" in kind or "agent" in kind
        if fkey == "security":
            return "perm" in kind or "revoke" in kind or "token" in kind or "hosting" in kind
        if fkey == "errors":
            return "fail" in kind or "error" in kind or "deny" in kind
        return True

    def refresh(self):
        p = theme_mgr.palette
        wrap = self.scroll.inner
        for w in wrap.winfo_children():
            w.destroy()

        self._visible_items = []
        items = self.ctrl.get_activity(120) if hasattr(self.ctrl, "get_activity") else []
        filtered = []
        for it in reversed(items):
            kind = str(it.get("kind", "")).lower()
            label = friendly_event_label(kind).lower()
            detail = str(it.get("detail", ""))
            ts = str(it.get("ts", ""))
            if not self._matches_filter(kind, self.filter_kind):
                continue
            if self.search_query and self.search_query not in f"{kind} {label} {detail} {ts}".lower():
                continue
            filtered.append(it)

        if not filtered:
            EmptyState(
                wrap,
                "≡",
                "No matching activity events",
                "Try clearing filters or start a session / file transfer.",
                bg=p.SURFACE,
            ).pack(fill="x")
            return

        grouped = collapse_activity_events(filtered[:160])
        self._visible_items = grouped

        for item in grouped[:80]:
            kind = item["kind"]
            row = tk.Frame(wrap, bg=p.CARD, padx=12, pady=8, highlightbackground=p.BORDER, highlightthickness=1)
            row.pack(fill="x", pady=3)
            tone = "good" if "start" in kind or "file" in kind or "online" in kind or "pair_success" in kind else (
                "warn" if "end" in kind or "revoke" in kind or "offline" in kind or item["flapping"]
                else ("bad" if "error" in kind or "fail" in kind else "neutral")
            )
            badge_text = "Connection flapped" if item["flapping"] else friendly_event_label(kind)
            StatusBadge(row, badge_text, tone=tone, size=8).pack(side="left", padx=(0, SPACE_SM))
            ts_txt = str(item.get("ts", ""))
            if item["count"] > 1 and item.get("last_ts") and item["last_ts"] != ts_txt:
                ts_txt = f"{ts_txt} ({item['count']} events)"
            tk.Label(
                row, text=ts_txt, bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8), anchor="e"
            ).pack(side="right", padx=(SPACE_SM, 0))
            detail_txt = mask_otp_text(str(item.get("detail", "")), context_required=False)
            if item["count"] > 1:
                detail_txt = f"{detail_txt} (×{item['count']})" if detail_txt else f"(×{item['count']})"
            tk.Label(
                row,
                text=detail_txt,
                bg=p.CARD,
                fg=p.FG,
                font=theme_mgr.font(9),
                anchor="w",
                justify="left",
                wraplength=self._wrap_w,
            ).pack(side="left", fill="x", expand=True)

    def _export_log(self):
        rows = getattr(self, "_visible_items", None) or []
        if not rows:
            self.on_toast("No activity events to export", "warn")
            return
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        path = filedialog.asksaveasfilename(
            parent=self.parent,
            title="Export Activity Log",
            initialfile=f"pc-helper-activity-{stamp}.csv",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("JSON files", "*.json")],
        )
        if not path:
            return
        snapshot = list(rows)

        def _write_export() -> None:
            if path.lower().endswith(".json"):
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(snapshot, fh, indent=2, ensure_ascii=False)
            else:
                with open(path, "w", encoding="utf-8", newline="") as fh:
                    w = csv.writer(fh)
                    w.writerow(["Timestamp", "Event", "Kind", "Detail", "Count"])
                    for it in snapshot:
                        w.writerow([
                            it.get("ts", ""),
                            "Connection flapped" if it.get("flapping") else friendly_event_label(it.get("kind", "")),
                            it.get("kind", ""),
                            it.get("detail", ""),
                            it.get("count", 1),
                        ])

        run_bg(
            self.parent,
            _write_export,
            on_done=lambda _r: self.on_toast("Activity log exported", "good"),
            on_error=lambda exc: self.on_toast(f"Export failed: {exc}", "bad"),
            name="export-activity-log",
        )
