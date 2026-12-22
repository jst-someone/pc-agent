"""
Devices & Security Page: paired phones, per-permission toggles, presets,
folder access limits, duplicate cleanup, and ConfirmDialog protection.
"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, ttk
from typing import Callable

from pairing import PERMISSION_PRESETS
from ui.components import (
    ConfirmDialog,
    DangerButton,
    DeviceCard,
    EmptyState,
    ModernCard,
    PrimaryButton,
    ScrollableFrame,
    SecondaryButton,
    SectionHeader,
    StatusBadge,
    ToggleSwitch,
    Tooltip,
    bind_responsive_wrap,
    friendly_device_name,
)
from ui.theme import SPACE_MD, SPACE_SM, px, theme_mgr
from ui.threading_utils import run_bg
from ui.window_manager import auto_size_dialog


_PRESET_LABELS = {
    "view_only": "View-Only",
    "standard": "Standard",
    "full": "Full Access",
}
_LABEL_TO_PRESET = {v: k for k, v in _PRESET_LABELS.items()}
_EXPIRY_LABELS = {
    0: "Never (no expiry)",
    7: "7 days",
    30: "30 days",
    90: "90 days",
}
_LABEL_TO_EXPIRY = {v: k for k, v in _EXPIRY_LABELS.items()}


class DevicesPage:
    def __init__(self, parent, ctrl, *, on_navigate: Callable[[str], None], on_toast: Callable[[str, str], None], on_changed: Callable[[], None]):
        self.parent = parent
        self.ctrl = ctrl
        self.on_navigate = on_navigate
        self.on_toast = on_toast
        self.on_changed = on_changed
        self._narrow = False
        self._search_q = ""
        self._build()

    def _build(self):
        p = theme_mgr.palette
        self.scroll = ScrollableFrame(self.parent, bg=p.BG)
        self.scroll.pack(fill="both", expand=True)
        root = self.scroll.inner

        # Security Status & Policy Card
        sec_card = ModernCard(root, bg=p.SURFACE, padx=18, pady=14)
        sec_card.pack(fill="x", pady=(0, SPACE_MD))
        hdr = SectionHeader(sec_card, "Security & Access Policy", "Control pairing approval, default presets, and folder restrictions", bg=p.SURFACE, size=12)
        hdr.pack(fill="x", pady=(0, SPACE_SM))
        self.tls_badge = StatusBadge(hdr.actions, "TLS Enabled", tone="good", size=8)
        self.tls_badge.pack(side="right")

        self.sw_approval = ToggleSwitch(
            sec_card,
            "Require PC approval prompt for every new phone",
            subtitle="Displays a confirmation popup before issuing a device token",
            command=lambda val: self.ctrl.update_security(require_approval=val),
            bg=p.SURFACE,
        )
        self.sw_approval.pack(fill="x", pady=(0, 6))

        self.sw_readonly = ToggleSwitch(
            sec_card,
            "Files: Read-Only Mode",
            subtitle="Blocks uploads, renames, folder creation, and deletes from mobile",
            command=lambda val: self.ctrl.update_security(file_read_only=val),
            bg=p.SURFACE,
        )
        self.sw_readonly.pack(fill="x", pady=(0, SPACE_SM))

        row2 = tk.Frame(sec_card, bg=p.SURFACE)
        row2.pack(fill="x", pady=(2, 6))
        self._p_grp = tk.Frame(row2, bg=p.SURFACE)
        self._p_grp.pack(side="left", padx=(0, SPACE_MD), pady=2)
        tk.Label(self._p_grp, text="Default Preset:", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9)).pack(side="left", padx=(0, 6))
        self.preset_var = tk.StringVar(value="Standard")
        p_cb = ttk.Combobox(
            self._p_grp,
            textvariable=self.preset_var,
            values=list(_PRESET_LABELS.values()),
            state="readonly",
            width=14,
        )
        p_cb.pack(side="left")
        p_cb.bind("<<ComboboxSelected>>", self._on_preset_policy_change)
        Tooltip(p_cb, "Permission level assigned to newly paired phones")

        self._e_grp = tk.Frame(row2, bg=p.SURFACE)
        self._e_grp.pack(side="left", pady=2)
        tk.Label(self._e_grp, text="Token Expiry:", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9)).pack(side="left", padx=(0, 6))
        self.exp_var = tk.StringVar(value="7 days")
        e_cb = ttk.Combobox(
            self._e_grp,
            textvariable=self.exp_var,
            values=list(_EXPIRY_LABELS.values()),
            state="readonly",
            width=17,
        )
        e_cb.pack(side="left")
        e_cb.bind("<<ComboboxSelected>>", self._on_expiry_policy_change)
        Tooltip(e_cb, "Automatically expire pairing tokens after N days")

        f_row = tk.Frame(sec_card, bg=p.SURFACE)
        f_row.pack(fill="x", pady=(4, 0))
        self.folders_lbl = tk.Label(
            f_row, text="Allowed Folders: Downloads (restricted)", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9), anchor="w"
        )
        self.folders_lbl.pack(side="left", fill="x", expand=True)
        folders_btn = SecondaryButton(f_row, "Allowed Folders...", self._open_folders_dialog, padx=12, pady=5, size=9)
        folders_btn.pack(side="right", padx=(SPACE_SM, 0))
        Tooltip(folders_btn, "Choose which folders paired phones can browse")

        self._risk_banner = tk.Frame(
            sec_card,
            bg=p.WARN_BG,
            padx=10,
            pady=8,
            highlightbackground=p.WARN,
            highlightthickness=1,
        )
        self._risk_lbl = tk.Label(
            self._risk_banner,
            text="",
            bg=p.WARN_BG,
            fg=p.WARN,
            font=theme_mgr.font(9, bold=True),
            anchor="w",
            justify="left",
        )
        self._risk_lbl.pack(side="left", fill="x", expand=True, padx=(0, SPACE_SM))
        safer_btn = SecondaryButton(
            self._risk_banner,
            "Apply Safer Policy",
            self._apply_safer_policy,
            padx=10,
            pady=4,
            size=9,
        )
        safer_btn.pack(side="right")
        Tooltip(safer_btn, "Set 30-day token expiry and restrict mobile browsing to Downloads")

        # Paired Devices Container
        dev_card = ModernCard(root, bg=p.SURFACE, padx=18, pady=14)
        dev_card.pack(fill="x", pady=(0, SPACE_SM))
        d_hdr = SectionHeader(dev_card, "Paired Phones & Devices", "Adjust permissions per device or revoke tokens", bg=p.SURFACE, size=12)
        d_hdr.pack(fill="x", pady=(0, SPACE_SM))
        DangerButton(d_hdr.actions, "Revoke All", self._on_revoke_all, padx=12, pady=5, size=9).pack(side="right")
        SecondaryButton(d_hdr.actions, "🧹 Clean Duplicates", self._on_deduplicate, padx=12, pady=5, size=9).pack(side="right", padx=(0, SPACE_SM))

        self.list_wrap = tk.Frame(dev_card, bg=p.SURFACE)
        self.list_wrap.pack(fill="x")
        self.scroll.canvas.bind("<Configure>", lambda e: self._on_resize(e.width), add="+")

    def _on_resize(self, width: int):
        w = max(320, int(width or 0))
        self.folders_lbl.configure(wraplength=max(180, w - 200))
        narrow = w < 640
        if narrow != self._narrow:
            self._narrow = narrow
            self._p_grp.pack_forget()
            self._e_grp.pack_forget()
            if narrow:
                self._p_grp.pack(anchor="w", pady=2)
                self._e_grp.pack(anchor="w", pady=2)
            else:
                self._p_grp.pack(side="left", padx=(0, SPACE_MD), pady=2)
                self._e_grp.pack(side="left", pady=2)
            self.refresh()

    def _on_preset_policy_change(self, _e=None):
        key = _LABEL_TO_PRESET.get(self.preset_var.get(), "standard")
        self.ctrl.update_security(default_preset=key)
        self.on_toast(f"Default preset set to {_PRESET_LABELS.get(key, key)}", "good")

    def _on_expiry_policy_change(self, _e=None):
        days = _LABEL_TO_EXPIRY.get(self.exp_var.get(), 7)
        self.ctrl.update_security(default_expiry_days=int(days))
        self.refresh()

    def _apply_safer_policy(self):
        dl_dir = str(self.ctrl.get_downloads_dir() or os.path.join(os.path.expanduser("~"), "Downloads"))
        self.ctrl.update_security(default_expiry_days=30, allowed_folders=[dl_dir])
        self.on_toast("Applied safer policy (30-day token expiry + Downloads only)", "good")
        self.refresh()

    def filter_devices(self, query: str):
        self._search_q = (query or "").strip().lower()
        self.refresh()

    def refresh(self):
        p = theme_mgr.palette
        sec = self.ctrl.get_security()
        info = self.ctrl.get_pairing_info()
        self.tls_badge.set_status(
            "🔒 LAN TLS Pinned" if info.get("tls_enabled") else "⚠ Plain ws://",
            "good" if info.get("tls_enabled") else "warn",
        )
        self.sw_approval.set(bool(sec.get("require_approval", True)))
        self.sw_readonly.set(bool(sec.get("file_read_only", False)))
        raw_preset = str(sec.get("default_preset", "standard") or "standard").lower()
        self.preset_var.set(_PRESET_LABELS.get(raw_preset, raw_preset.replace("_", " ").title()))
        _raw_exp = sec.get("default_expiry_days")
        exp_days = 7 if _raw_exp is None else max(0, int(_raw_exp))
        self.exp_var.set(_EXPIRY_LABELS.get(exp_days, f"{exp_days} days"))
        folders = sec.get("allowed_folders") or []
        self.folders_lbl.configure(
            text="Allowed Folders: " + (", ".join(folders) if folders else "All drives (unrestricted)"),
            fg=p.WARN if not folders else p.MUTED,
        )

        risks: list[str] = []
        if not folders:
            risks.append("All drives unrestricted")
        if exp_days <= 0:
            risks.append("Tokens never expire")
        if risks:
            self._risk_lbl.configure(text="⚠ Security notice: " + " • ".join(risks))
            if not self._risk_banner.winfo_manager():
                self._risk_banner.pack(fill="x", pady=(8, 0))
        elif self._risk_banner.winfo_manager():
            self._risk_banner.pack_forget()

        for w in self.list_wrap.winfo_children():
            w.destroy()

        devices = self.ctrl.get_devices()
        if self._search_q:
            devices = [
                d for d in devices
                if self._search_q in (
                    f"{d.get('name', '')} {' '.join(friendly_device_name(d.get('name', '')))} "
                    f"{d.get('id', '')} {d.get('preset', '')}"
                ).lower()
            ]
        if not devices:
            EmptyState(
                self.list_wrap,
                "⛨",
                "No matching devices" if self._search_q else "No devices paired",
                "Try a different search query." if self._search_q else "Open Pairing to scan the QR code or enter PIN on your phone.",
                action_text=None if self._search_q else "Pair a Phone",
                action_cmd=None if self._search_q else (lambda: self.on_navigate("pairing")),
                bg=p.SURFACE,
            ).pack(fill="x")
            return

        for d in devices:
            DeviceCard(
                self.list_wrap,
                d,
                narrow=self._narrow,
                on_preset=self._on_preset,
                on_perm_toggle=self._on_perm_toggle,
                on_revoke=self._on_revoke_one,
            ).pack(fill="x", pady=4)

    def _safe_after(self, delay_ms: int, cb: Callable[[], None]):
        from ui.threading_utils import ui_call

        ui_call(self.parent, cb, delay_ms=delay_ms)

    def _on_preset(self, did: str, preset_key: str):
        self.ctrl.set_device_perms(did, dict(PERMISSION_PRESETS[preset_key]))
        self.on_toast(f"Applied '{preset_key}' preset", "good")
        self._safe_after(150, self.refresh)

    def _on_perm_toggle(self, did: str, perms: dict):
        self.ctrl.set_device_perms(did, perms)
        self.on_toast("Updated device permissions", "good")
        self._safe_after(150, self.refresh)

    def _on_revoke_one(self, did: str, name: str):
        if ConfirmDialog.ask(
            self.parent,
            "Revoke Device?",
            f"Disconnect and remove '{name}' ({did})? That device will need to pair again.",
            confirm_text="Revoke Access",
            danger=True,
        ):
            self.ctrl.revoke_device(did)
            self.on_toast(f"Revoked {name}", "warn")
            self._safe_after(150, self.on_changed)

    def _on_revoke_all(self):
        if ConfirmDialog.ask(
            self.parent,
            "Revoke All Paired Devices?",
            "Removes every paired phone immediately and closes active connections.",
            confirm_text="Revoke All",
            danger=True,
        ):
            self.ctrl.revoke_all()
            self.on_toast("All paired devices revoked", "warn")
            self._safe_after(150, self.on_changed)

    def _on_deduplicate(self):
        removed = int(self.ctrl.deduplicate_devices() or 0) if hasattr(self.ctrl, "deduplicate_devices") else 0
        if removed > 0:
            self.on_toast(f"Removed {removed} stale duplicate entry(ies)", "good")
        else:
            self.on_toast("No duplicate devices found", "muted")
        self.on_changed()

    def _open_folders_dialog(self):
        p = theme_mgr.palette
        cur = list(self.ctrl.get_security().get("allowed_folders") or [])
        dlg = tk.Toplevel(self.parent)
        dlg.title("Allowed Folders for Mobile Access")
        dlg.configure(bg=p.BG)
        dlg.transient(self.parent)
        dlg.grab_set()

        hdr_lbl = tk.Label(
            dlg,
            text="Restrict mobile file browsing to these folders (empty = all drives):",
            bg=p.BG,
            fg=p.MUTED,
            font=theme_mgr.font(9),
            justify="left",
            anchor="w",
            wraplength=px(440, dlg),
        )
        hdr_lbl.pack(fill="x", padx=px(16, dlg), pady=(px(14, dlg), px(8, dlg)))
        bind_responsive_wrap(hdr_lbl, dlg, margin_px=36, min_wrap=200)

        lb = tk.Listbox(
            dlg, bg=p.CARD, fg=p.FG, selectbackground=p.PRIMARY, relief="flat", highlightthickness=1, highlightbackground=p.BORDER,
            width=54, height=10,
        )
        lb.pack(fill="both", expand=True, padx=px(16, dlg), pady=(0, px(10, dlg)))
        for fpath in cur:
            lb.insert("end", fpath)

        bar = tk.Frame(dlg, bg=p.BG)
        bar.pack(fill="x", padx=16, pady=(0, 14))

        def _add():
            chosen = filedialog.askdirectory(parent=dlg, title="Choose Allowed Folder")
            if chosen and chosen not in lb.get(0, "end"):
                lb.insert("end", chosen)

        def _rem():
            for idx in reversed(lb.curselection()):
                lb.delete(idx)

        def _save():
            self.ctrl.update_security(allowed_folders=list(lb.get(0, "end")))
            dlg.destroy()
            self.on_toast("Updated allowed folders", "good")
            self._safe_after(150, self.refresh)

        SecondaryButton(bar, "+ Add Folder", _add, padx=10, pady=5).pack(side="left", padx=(0, 6))
        SecondaryButton(bar, "Remove Selected", _rem, padx=10, pady=5).pack(side="left", padx=(0, 6))
        SecondaryButton(bar, "Clear All", lambda: lb.delete(0, "end"), padx=10, pady=5).pack(side="left")
        PrimaryButton(bar, "Save", _save, padx=16, pady=5).pack(side="right")
        auto_size_dialog(dlg, self.parent.winfo_toplevel(), min_w=460, min_h=340, resizable=True, bind_esc=True)
