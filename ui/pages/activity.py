"""
Activity Log Page: searchable, filterable event timeline for sessions, transfers,
Phone Link, and security updates.
"""
from __future__ import annotations

import tkinter as tk
from typing import Callable

from ui.components import (
    EmptyState,
    FluentButton,
    ModernCard,
    ScrollableFrame,
    SearchBar,
    SecondaryButton,
    SectionHeader,
    StatusBadge,
)
from ui.theme import SPACE_MD, SPACE_SM, theme_mgr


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
        SecondaryButton(hdr.actions, "↻ Refresh", self.refresh, padx=10, pady=4, size=9).pack(side="right")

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

        items = self.ctrl.get_activity(120) if hasattr(self.ctrl, "get_activity") else []
        filtered = []
        for it in reversed(items):
            kind = str(it.get("kind", "")).lower()
            detail = str(it.get("detail", ""))
            ts = str(it.get("ts", ""))
            if not self._matches_filter(kind, self.filter_kind):
                continue
            if self.search_query and self.search_query not in f"{kind} {detail} {ts}".lower():
                continue
            filtered.append(it)

        if not filtered:
            EmptyState(
                wrap,
                "📜",
                "No matching activity events",
                "Try clearing filters or start a session / file transfer.",
                bg=p.SURFACE,
            ).pack(fill="x")
            return

        for item in filtered[:80]:
            kind = str(item.get("kind", "event")).lower()
            row = tk.Frame(wrap, bg=p.CARD, padx=12, pady=8, highlightbackground=p.BORDER, highlightthickness=1)
            row.pack(fill="x", pady=3)
            tone = "good" if "start" in kind or "file" in kind else (
                "warn" if "end" in kind or "revoke" in kind else ("bad" if "error" in kind or "fail" in kind else "neutral")
            )
            StatusBadge(row, kind, tone=tone, size=8).pack(side="left", padx=(0, SPACE_SM))
            tk.Label(
                row,
                text=str(item.get("detail", "")),
                bg=p.CARD,
                fg=p.FG,
                font=theme_mgr.font(9),
                anchor="w",
                justify="left",
                wraplength=self._wrap_w,
            ).pack(side="left", fill="x", expand=True)
            tk.Label(
                row, text=str(item.get("ts", "")), bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8)
            ).pack(side="right", padx=(SPACE_SM, 0))
