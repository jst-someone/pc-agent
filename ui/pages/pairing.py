"""
Pairing & Connection Details Page: QR code, live 6-digit PIN countdown,
LAN IP / Port / PC ID / TLS fingerprint / Relay breakdown, and quick copy actions.
"""
from __future__ import annotations

import tkinter as tk
from typing import Callable
import urllib.parse

from crypto_utils import format_fingerprint, make_qr_image
from ui.components import ConfirmDialog, ModernCard, PrimaryButton, ScrollableFrame, SecondaryButton, Tooltip
from ui.theme import SPACE_MD, SPACE_SM, px, theme_mgr


class PairingPage:
    def __init__(self, parent, ctrl, *, on_navigate: Callable[[str], None], on_toast: Callable[[str, str], None]):
        self.parent = parent
        self.ctrl = ctrl
        self.on_navigate = on_navigate
        self.on_toast = on_toast
        self._qr_tk = None
        self._last_uri = ""
        self._stacked: bool | None = None
        self._revealed = False
        self._last_pin = ""
        self._last_device_count = len(self.ctrl.get_devices() or []) if hasattr(self.ctrl, "get_devices") else 0
        self._build()

    def _build(self):
        p = theme_mgr.palette
        self.scroll = ScrollableFrame(self.parent, bg=p.BG)
        self.scroll.pack(fill="both", expand=True)
        root = self.scroll.inner

        banner = ModernCard(root, bg=p.CARD, padx=18, pady=12)
        banner.pack(fill="x", pady=(0, SPACE_MD))
        self.banner_title = tk.Label(
            banner, text="Connect your Android Phone to this PC", bg=p.CARD, fg=p.FG, font=theme_mgr.font(13, bold=True), anchor="w", justify="left"
        )
        self.banner_title.pack(fill="x")
        self.banner_sub = tk.Label(
            banner,
            text="Open PC Helper on Android → Add PC → Scan QR code or enter the PIN and LAN IP below.",
            bg=p.CARD,
            fg=p.MUTED,
            font=theme_mgr.font(9),
            anchor="w",
            justify="left",
        )
        self.banner_sub.pack(fill="x", pady=(2, 0))

        cols = tk.Frame(root, bg=p.BG)
        cols.pack(fill="x")
        self.left = ModernCard(cols, bg=p.SURFACE, padx=18, pady=16)

        pin_box = ModernCard(self.left, bg=p.CARD, border=p.ACCENT, padx=16, pady=12)
        pin_box.pack(fill="x", pady=(0, SPACE_MD))
        tk.Label(pin_box, text="PAIRING PIN", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(anchor="center")
        self.pin_lbl = tk.Label(pin_box, text="••••••", bg=p.CARD, fg=p.ACCENT, font=theme_mgr.font(26, bold=True, mono=True))
        self.pin_lbl.pack(pady=(2, 2))
        self.win_lbl = tk.Label(pin_box, text="Hidden for security", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(9))
        self.win_lbl.pack()

        btn_row = tk.Frame(self.left, bg=p.SURFACE)
        btn_row.pack(fill="x", pady=(0, SPACE_MD))
        self._btn_row = btn_row
        self._reveal_btn = PrimaryButton(btn_row, "◎ Reveal (2 Min)", self._open_window, padx=10, pady=6, size=9)
        self._copy_link_btn = SecondaryButton(btn_row, "▤ Copy Link", self._copy_link, padx=10, pady=6, size=9)
        self._copy_pin_btn = SecondaryButton(btn_row, "◈ Copy PIN", self._copy_pin, padx=10, pady=6, size=9)
        self._copy_link_btn.configure(state="disabled")
        self._copy_pin_btn.configure(state="disabled")
        Tooltip(self._reveal_btn, "Open a 2-minute pairing window and reveal PIN + QR")
        Tooltip(self._copy_link_btn, "Copy pairing URI (requires revealed 2-minute window)")
        Tooltip(self._copy_pin_btn, "Copy 6-digit pairing PIN (requires revealed 2-minute window)")
        self._pair_btns = [self._reveal_btn, self._copy_link_btn, self._copy_pin_btn]
        for b in self._pair_btns:
            b.pack(side="left", padx=(0, SPACE_SM), pady=2)

        tk.Label(self.left, text="Connection Details", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(11, bold=True), anchor="w").pack(fill="x", pady=(0, 6))
        details = ModernCard(self.left, bg=p.CARD, padx=14, pady=10)
        details.pack(fill="x")
        self.detail_labels: dict[str, tk.Label] = {}
        for key, title in (
            ("pc_name", "PC Name"),
            ("lan_ip", "LAN IP"),
            ("pc_id", "PC ID"),
            ("tls_fp", "TLS SHA-256"),
            ("relay", "Internet Relay"),
        ):
            r = tk.Frame(details, bg=p.CARD)
            r.pack(fill="x", pady=4)
            tk.Label(r, text=title, bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=13, anchor="w").pack(side="left")
            lbl = tk.Label(r, text="-", bg=p.CARD, fg=p.FG, font=theme_mgr.font(9), anchor="w")
            lbl.pack(side="left", fill="x", expand=True)
            self.detail_labels[key] = lbl

        self.right = ModernCard(cols, bg=p.SURFACE, padx=18, pady=16)
        self.right.configure(width=310)
        tk.Label(self.right, text="Scan QR to Pair", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(12, bold=True)).pack(anchor="center", pady=(0, SPACE_SM))
        qr_wrap = tk.Frame(self.right, bg="#FFFFFF", padx=12, pady=12)
        qr_wrap.pack(pady=(4, 10))
        self.qr_lbl = tk.Label(qr_wrap, bg="#FFFFFF", text="QR unavailable", justify="center", wraplength=px(190, self.parent))
        self.qr_lbl.pack()
        self.qr_hint = tk.Label(
            self.right,
            text="Scan inside PC Helper → Add PC.\nIncludes LAN IP, TLS fingerprint, Relay URL & PIN.",
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(9),
            justify="center",
        )
        self.qr_hint.pack(fill="x", pady=(4, 10))
        self.back_btn = SecondaryButton(self.right, "← Back to Dashboard", lambda: self.on_navigate("dashboard"), padx=14, pady=7, size=9)
        self.back_btn.pack(side="bottom", fill="x")

        self.scroll.canvas.bind("<Configure>", lambda e: self._relayout(e.width), add="+")
        self._relayout(860)

    def _relayout(self, width: int):
        w = max(px(320, self.parent), int(width or 0))
        self.banner_title.configure(wraplength=max(px(240, self.parent), w - px(60, self.parent)))
        self.banner_sub.configure(wraplength=max(px(240, self.parent), w - px(60, self.parent)))
        stacked = w < px(720, self.parent)
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self.left.pack_forget()
        self.right.pack_forget()
        if stacked:
            self.right.pack_propagate(True)
            self.left.pack(fill="x", pady=(0, px(12, self.parent)))
            self.right.pack(fill="x", pady=(0, px(8, self.parent)))
            self.qr_hint.configure(wraplength=max(px(240, self.parent), w - px(70, self.parent)))
        else:
            self.right.configure(width=px(310, self.parent))
            self.right.pack_propagate(False)
            self.left.pack(side="left", fill="both", expand=True, padx=(0, px(12, self.parent)))
            self.right.pack(side="right", fill="y")
            self.qr_hint.configure(wraplength=px(260, self.parent))

    @staticmethod
    def _build_pair_uri(info: dict) -> str:
        params: list[tuple[str, str]] = []
        ips = info.get("ips") or []
        if ips:
            params.append(("h", f"{ips[0]}:{info.get('port', 8765)}"))
        for k, ik in (("id", "pc_id"), ("p", "pin")):
            if info.get(ik):
                params.append((k, info[ik]))
        fp = (info.get("cert_fp") or "").strip().lower()
        if fp:
            params.append(("fp", fp))
        relay = (info.get("relay_url") or "").strip()
        if relay:
            params.append(("r", relay))
        return "rpc://pair?" + urllib.parse.urlencode(params)

    def _sync_secret_visibility(self, info: dict) -> bool:
        p = theme_mgr.palette
        cur_pin = str(info.get("pin") or "")
        left = int(info.get("pairing_left", 0) or 0)
        cur_count = len(self.ctrl.get_devices() or []) if hasattr(self.ctrl, "get_devices") else self._last_device_count
        # Auto-hide whenever a pairing succeeds (device added or PIN rotated) or the 2-min window expires.
        if cur_count > self._last_device_count or (self._last_pin and cur_pin and cur_pin != self._last_pin):
            self._revealed = False
        self._last_device_count = cur_count
        if left <= 0:
            self._revealed = False

        visible = bool(self._revealed and left > 0)
        if visible:
            self._last_pin = cur_pin
            self.pin_lbl.configure(text=cur_pin or "------", fg=p.ACCENT)
            self.win_lbl.configure(text=f"Pairing window open: {left}s remaining", fg=p.GOOD)
            self._reveal_btn.configure(text="↻ Reset 2-Min Window")
            self._copy_link_btn.configure(state="normal")
            self._copy_pin_btn.configure(state="normal")
        else:
            self._last_pin = ""
            self._last_uri = ""
            self._qr_tk = None
            self.pin_lbl.configure(text="••••••", fg=p.MUTED)
            self.win_lbl.configure(
                text="Hidden — click Reveal to open a 2-minute pairing window",
                fg=p.MUTED,
            )
            self._reveal_btn.configure(text="◎ Reveal (2 Min)")
            self._copy_link_btn.configure(state="disabled")
            self._copy_pin_btn.configure(state="disabled")
            self.qr_lbl.configure(
                image="",
                text="🔒 Pairing QR Hidden\n\nClick 'Reveal (2 Min)' on the left\nto display QR & PIN safely.",
                fg=p.MUTED,
                font=theme_mgr.font(9),
                pady=24,
            )
        return visible

    def refresh_countdown(self):
        info = self.ctrl.get_pairing_info()
        was_revealed = self._revealed
        visible = self._sync_secret_visibility(info)
        if was_revealed and not visible:
            self._last_uri = ""

    def refresh(self):
        info = self.ctrl.get_pairing_info()
        paired = bool(self.ctrl.is_paired())
        if paired:
            self.banner_title.configure(text="Pair Another Device or View Connection Details")
            if not self.back_btn.winfo_ismapped():
                self.back_btn.pack(side="bottom", fill="x")
        else:
            self.banner_title.configure(text="No Phone Paired Yet — Let's Connect Your Device")
            self.back_btn.pack_forget()

        visible = self._sync_secret_visibility(info)
        ips = info.get("ips") or []
        ip_line = ", ".join(ips) if ips else "Check Wi-Fi / ipconfig"
        fp = (info.get("cert_fp") or "").strip()
        fp_line = (format_fingerprint(fp)[:41] + "...") if fp else "Disabled (ws://)"
        relay = info.get("relay_url") or "Not configured"
        self.detail_labels["pc_name"].configure(text=info.get("pc_name") or "-")
        self.detail_labels["lan_ip"].configure(text=f"{ip_line}  (Port {info.get('port', 8765)})")
        self.detail_labels["pc_id"].configure(text=info.get("pc_id") or "-")
        self.detail_labels["tls_fp"].configure(text=fp_line)
        self.detail_labels["relay"].configure(text=f"{relay} ({info.get('relay_state', 'Disabled')})")

        if not visible:
            return
        pair_uri = self._build_pair_uri(info)
        if pair_uri != self._last_uri:
            self._last_uri = pair_uri
            try:
                from PIL import ImageTk

                qr_img = make_qr_image(pair_uri, box_size=5, border=2)
                if qr_img is not None:
                    self._qr_tk = ImageTk.PhotoImage(qr_img)
                    self.qr_lbl.configure(image=self._qr_tk, text="", pady=0)
            except Exception:
                pass

    def reveal_from_window(self):
        """Reveals PIN & QR when the 2-minute window was already opened (e.g. from tray)."""
        self._revealed = True
        self._last_uri = ""
        self.refresh()

    def _open_window(self):
        self.ctrl.open_pairing_window()
        self._revealed = True
        self._last_uri = ""
        self.refresh()
        self.on_toast("Pairing PIN & QR revealed for 2 minutes", "good")

    def _confirm_copy(self, kind: str) -> bool:
        if not self._revealed:
            self.on_toast("Click Reveal (2 Min) before copying pairing credentials", "warn")
            return False
        if self.parent.winfo_viewable():
            return bool(ConfirmDialog.ask(
                self.parent,
                f"Copy Pairing {kind}?",
                f"The pairing {kind} grants remote device pairing access to this PC. "
                "Only copy or share it with a device you trust.",
                confirm_text=f"Copy {kind}",
            ))
        return True

    def _copy_link(self):
        if not self._confirm_copy("Link"):
            return
        uri = self._last_uri or self._build_pair_uri(self.ctrl.get_pairing_info())
        self.parent.clipboard_clear()
        self.parent.clipboard_append(uri)
        self.on_toast("Pairing link copied to clipboard", "good")

    def _copy_pin(self):
        if not self._confirm_copy("PIN"):
            return
        pin = str(self.ctrl.get_pairing_info().get("pin") or "")
        if pin:
            self.parent.clipboard_clear()
            self.parent.clipboard_append(pin)
            self.on_toast("Pairing PIN copied to clipboard", "good")
