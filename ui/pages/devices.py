"""
Devices & Security Page: paired phones, per-permission toggles, presets,
folder access limits, duplicate cleanup, and ConfirmDialog protection.
"""
from __future__ import annotations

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
)
from ui.theme import SPACE_MD, SPACE_SM, theme_mgr


class DevicesPage:
    def __init__(self, parent, ctrl, *, on_navigate: Callable[[str], None], on_toast: Callable[[str, str], None], on_changed: Callable[[], None]):
        self.parent = parent
        self.ctrl = ctrl
        self.on_navigate = on_navigate
        self.on_toast = on_toast
        self.on_changed = on_changed
        self._narrow = False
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
        self.preset_var = tk.StringVar(value="standard")
        p_cb = ttk.Combobox(self._p_grp, textvariable=self.preset_var, values=["view_only", "standard", "full"], state="readonly", width=12)
        p_cb.pack(side="left")
        p_cb.bind("<<ComboboxSelected>>", lambda _e: self.ctrl.update_security(default_preset=self.preset_var.get()))

        self._e_grp = tk.Frame(row2, bg=p.SURFACE)
        self._e_grp.pack(side="left", pady=2)
        tk.Label(self._e_grp, text="Token Expiry (days, 0=Never):", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9)).pack(side="left", padx=(0, 6))
        self.exp_var = tk.StringVar(value="0")
        e_cb = ttk.Combobox(self._e_grp, textvariable=self.exp_var, values=["0", "7", "30", "90"], state="readonly", width=7)
        e_cb.pack(side="left")
        e_cb.bind("<<ComboboxSelected>>", lambda _e: self.ctrl.update_security(default_expiry_days=int(self.exp_var.get())))

        f_row = tk.Frame(sec_card, bg=p.SURFACE)
        f_row.pack(fill="x", pady=(4, 0))
        self.folders_lbl = tk.Label(
            f_row, text="Allowed Folders: All drives", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9), anchor="w"
        )
        self.folders_lbl.pack(side="left", fill="x", expand=True)
        SecondaryButton(f_row, "Allowed Folders...", self._open_folders_dialog, padx=12, pady=5, size=9).pack(side="right", padx=(SPACE_SM, 0))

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
        self.preset_var.set(str(sec.get("default_preset", "standard")))
        self.exp_var.set(str(int(sec.get("default_expiry_days", 0) or 0)))
        folders = sec.get("allowed_folders") or []
        self.folders_lbl.configure(
            text="Allowed Folders: " + (", ".join(folders) if folders else "All drives (unrestricted)")
        )

        for w in self.list_wrap.winfo_children():
            w.destroy()

        devices = self.ctrl.get_devices()
        if not devices:
            EmptyState(
                self.list_wrap,
                "🛡️",
                "No devices paired",
                "Open Pairing & Connection Details to scan the QR code or enter PIN on your phone.",
                action_text="Pair a Phone",
                action_cmd=lambda: self.on_navigate("pairing"),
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

    def _on_preset(self, did: str, preset_key: str):
        self.ctrl.set_device_perms(did, dict(PERMISSION_PRESETS[preset_key]))
        self.on_toast(f"Applied '{preset_key}' preset", "good")
        self.parent.after(150, self.refresh)

    def _on_perm_toggle(self, did: str, perms: dict):
        self.ctrl.set_device_perms(did, perms)
        self.on_toast("Updated device permissions", "good")
        self.parent.after(150, self.refresh)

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
            self.parent.after(150, self.on_changed)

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
            self.parent.after(150, self.on_changed)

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
        dlg.geometry("500x360")
        dlg.minsize(380, 260)
        dlg.resizable(True, True)
        dlg.transient(self.parent)
        dlg.grab_set()

        tk.Label(
            dlg,
            text="Restrict mobile file browsing to these folders (empty = all drives):",
            bg=p.BG,
            fg=p.MUTED,
            font=theme_mgr.font(9),
        ).pack(anchor="w", padx=16, pady=(14, 8))

        lb = tk.Listbox(
            dlg, bg=p.CARD, fg=p.FG, selectbackground=p.PRIMARY, relief="flat", highlightthickness=1, highlightbackground=p.BORDER
        )
        lb.pack(fill="both", expand=True, padx=16, pady=(0, 10))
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
            self.parent.after(150, self.refresh)

        SecondaryButton(bar, "+ Add Folder", _add, padx=10, pady=5).pack(side="left", padx=(0, 6))
        SecondaryButton(bar, "Remove Selected", _rem, padx=10, pady=5).pack(side="left", padx=(0, 6))
        SecondaryButton(bar, "Clear All", lambda: lb.delete(0, "end"), padx=10, pady=5).pack(side="left")
        PrimaryButton(bar, "Save", _save, padx=16, pady=5).pack(side="right")
