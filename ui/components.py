"""
Reusable Windows 11 Fluent UI components built on ui.theme.
All widgets support Light/Dark palettes, 8px spacing tokens, and keyboard navigation.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from ui.theme import SPACE_MD, SPACE_SM, SPACE_XS, px, theme_mgr
from ui.window_manager import auto_size_dialog


def bind_responsive_wrap(label, container=None, *, margin_px: int = 32, min_wrap: int = 140) -> None:
    """Keeps a Tkinter Label's wraplength synced to its container width scaled by DPI."""
    host = container if container is not None else (label.master if getattr(label, "master", None) is not None else label)

    def _update(ev=None):
        try:
            if not label.winfo_exists():
                return
            w = int(getattr(ev, "width", 0) or host.winfo_width() or 0)
            if w > 1:
                label.configure(wraplength=max(px(min_wrap, label), w - px(margin_px, label)))
        except Exception:
            pass

    try:
        host.bind("<Configure>", _update, add="+")
    except Exception:
        pass
    _update()


def _pal():
    return theme_mgr.palette


class Tooltip:
    """Lightweight delayed hover tooltip (used heavily in Compact Icon-Only sidebar mode)."""

    def __init__(self, widget, text: str | Callable[[], str], delay_ms: int = 420):
        self.widget = widget
        self._text = text
        self._delay = delay_ms
        self._tip_win = None
        self._after_id = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress-1>", self._hide, add="+")
        widget.bind("<Destroy>", self._on_destroy, add="+")

    def set_text(self, text: str | Callable[[], str]):
        self._text = text

    def _schedule(self, _e=None):
        self._cancel()
        try:
            self._after_id = self.widget.after(self._delay, self._show)
        except Exception:
            pass

    def _cancel(self):
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self):
        self._after_id = None
        if self._tip_win is not None:
            return
        try:
            if not self.widget.winfo_ismapped():
                return
            txt = self._text() if callable(self._text) else self._text
            if not txt:
                return
            p = _pal()
            win = tk.Toplevel(self.widget)
            win.wm_overrideredirect(True)
            try:
                win.attributes("-topmost", True)
            except Exception:
                pass
            lbl = tk.Label(
                win,
                text=str(txt),
                bg=p.CARD_HOVER if p.is_dark else p.FG,
                fg=p.FG if p.is_dark else "#FFFFFF",
                font=theme_mgr.font(9),
                padx=10,
                pady=5,
                highlightbackground=p.BORDER_STRONG,
                highlightthickness=1,
            )
            lbl.pack()
            x = self.widget.winfo_rootx() + self.widget.winfo_width() + 6
            y = self.widget.winfo_rooty() + max(0, (self.widget.winfo_height() - 26) // 2)
            sw = self.widget.winfo_screenwidth()
            win.update_idletasks()
            if x + win.winfo_reqwidth() > sw - 12:
                x = max(8, self.widget.winfo_rootx() - win.winfo_reqwidth() - 6)
            win.wm_geometry(f"+{x}+{y}")
            self._tip_win = win
        except Exception:
            self._tip_win = None

    def _hide(self, _e=None):
        self._cancel()
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except Exception:
                pass
            self._tip_win = None

    def _on_destroy(self, e):
        if e.widget is self.widget:
            self._hide()


class ScrollableFrame:
    """Vertical scrolling container with auto-hiding scrollbar and hover wheel support."""

    def __init__(self, parent, bg: str | None = None, padx: int = 0, pady: int = 0):
        use_bg = bg or _pal().BG
        self.outer = tk.Frame(parent, bg=use_bg)
        self.canvas = tk.Canvas(self.outer, bg=use_bg, highlightthickness=0, bd=0)
        self.vbar = ttk.Scrollbar(self.outer, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_yscroll)

        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=use_bg, padx=padx, pady=pady)
        self._win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self._vbar_visible = False

        self.inner.bind("<Configure>", self._sync_scrollregion)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.outer.bind("<Enter>", self._bind_wheel)
        self.outer.bind("<Leave>", self._unbind_wheel)
        self.outer.bind("<Destroy>", self._on_destroy)

    def pack(self, **kw):
        self.outer.pack(**kw)
        return self

    def grid(self, **kw):
        self.outer.grid(**kw)
        return self

    def _on_yscroll(self, first: str, last: str):
        self.vbar.set(first, last)
        try:
            f0, f1 = float(first), float(last)
            need = (f0 > 0.001) or (f1 < 0.999)
            if need and not self._vbar_visible:
                self.vbar.pack(side="right", fill="y", padx=(SPACE_XS, 0))
                self._vbar_visible = True
            elif not need and self._vbar_visible:
                self.vbar.pack_forget()
                self._vbar_visible = False
        except Exception:
            pass

    def _sync_scrollregion(self, _e=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except Exception:
            pass

    def _on_canvas_configure(self, e):
        try:
            self.canvas.itemconfigure(self._win_id, width=e.width)
        except Exception:
            pass

    def _on_wheel(self, e):
        try:
            if not self.canvas.winfo_exists():
                return
            # Avoid stealing scroll events when the pointer is over an inner scrollable Text/Listbox/Treeview
            w = getattr(e, "widget", None)
            if w is not None and w is not self.canvas and w.winfo_class() in ("Text", "Listbox", "Treeview"):
                return
            first, last = self.canvas.yview()
            if float(first) <= 0.0 and float(last) >= 1.0:
                return
            delta = -int(e.delta / 120) if abs(e.delta) >= 120 else (-1 if e.delta > 0 else 1)
            self.canvas.yview_scroll(delta, "units")
        except Exception:
            pass

    def _bind_wheel(self, _e=None):
        try:
            self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        except Exception:
            pass

    def _unbind_wheel(self, _e=None):
        try:
            self.canvas.unbind_all("<MouseWheel>")
        except Exception:
            pass

    def _on_destroy(self, e):
        if e.widget is self.outer:
            self._unbind_wheel()


class ModernCard(tk.Frame):
    """Consistent bordered card container with optional hover border feedback."""

    def __init__(
        self,
        parent,
        *,
        bg: str | None = None,
        hover_bg: str | None = None,
        border: str | None = None,
        padx: int | None = None,
        pady: int | None = None,
        hover: bool = False,
        **kw,
    ):
        p = _pal()
        use_bg = bg or p.CARD
        use_border = border or p.BORDER
        super().__init__(
            parent,
            bg=use_bg,
            padx=theme_mgr.pad(SPACE_MD if padx is None else padx),
            pady=theme_mgr.pad(SPACE_MD if pady is None else pady),
            highlightbackground=use_border,
            highlightthickness=1,
            **kw,
        )
        self._normal_bg = use_bg
        self._hover_bg = hover_bg or p.CARD_HOVER
        self._normal_border = use_border
        if hover:
            self.bind("<Enter>", lambda _e: self._set_bg(self._hover_bg, p.ACCENT), add="+")
            self.bind("<Leave>", lambda _e: self._set_bg(self._normal_bg, self._normal_border), add="+")

    def _set_bg(self, bg: str, border: str):
        try:
            self.configure(bg=bg, highlightbackground=border)
        except Exception:
            pass


class SectionHeader(tk.Frame):
    """Consistent section header with title, muted subtitle, and right-aligned action slot."""

    def __init__(self, parent, title: str, subtitle: str = "", bg: str | None = None, size: int = 12):
        p = _pal()
        use_bg = bg or p.SURFACE
        super().__init__(parent, bg=use_bg)
        self.actions = tk.Frame(self, bg=use_bg)
        self.actions.pack(side="right", padx=(px(8, self), 0))
        left = tk.Frame(self, bg=use_bg)
        left.pack(side="left", fill="x", expand=True)
        self.title_lbl = tk.Label(
            left, text=title, bg=use_bg, fg=p.FG, font=theme_mgr.font(size, bold=True), anchor="w", justify="left"
        )
        self.title_lbl.pack(fill="x", anchor="w")
        bind_responsive_wrap(self.title_lbl, left, margin_px=8, min_wrap=140)
        self.sub_lbl = None
        if subtitle:
            self.sub_lbl = tk.Label(
                left, text=subtitle, bg=use_bg, fg=p.MUTED, font=theme_mgr.font(9), anchor="w", justify="left"
            )
            self.sub_lbl.pack(fill="x", anchor="w", pady=(2, 0))
            bind_responsive_wrap(self.sub_lbl, left, margin_px=8, min_wrap=140)


TONE_GLYPHS: dict[str, str] = {
    "good": "●",
    "warn": "▲",
    "bad": "✕",
    "info": "◆",
    "neutral": "○",
    "muted": "○",
}


def tone_glyph(tone: str) -> str:
    return TONE_GLYPHS.get((tone or "").lower(), "•")


class StatusBadge(tk.Label):
    """Semantic status pill (good / warn / bad / info / neutral)."""

    def __init__(
        self,
        parent,
        text: str = "",
        tone: str = "neutral",
        size: int = 9,
        prefix_glyph: bool = False,
        **kw,
    ):
        self._tone = tone
        self._prefix_glyph = bool(prefix_glyph)
        bg, fg = self._colors(tone)
        display = f"{tone_glyph(tone)} {text}".strip() if (self._prefix_glyph and text) else text
        super().__init__(
            parent,
            text=display,
            bg=bg,
            fg=fg,
            font=theme_mgr.font(size, bold=True),
            padx=theme_mgr.px(10),
            pady=theme_mgr.px(4),
            **kw,
        )

    @staticmethod
    def _colors(tone: str) -> tuple[str, str]:
        p = _pal()
        mapping = {
            "good": (p.GOOD_BG, p.GOOD),
            "warn": (p.WARN_BG, p.WARN),
            "bad": (p.BAD_BG, p.BAD_FG if p.is_dark else p.BAD),
            "info": (p.PRIMARY, p.PRIMARY_FG),
            "neutral": (p.SURFACE_ALT, p.MUTED),
        }
        return mapping.get(tone, mapping["neutral"])

    def set_status(self, text: str, tone: str = "neutral", prefix_glyph: bool | None = None):
        self._tone = tone
        if prefix_glyph is not None:
            self._prefix_glyph = bool(prefix_glyph)
        bg, fg = self._colors(tone)
        display = f"{tone_glyph(tone)} {text}".strip() if (self._prefix_glyph and text) else text
        self.configure(text=display, bg=bg, fg=fg)


def FluentButton(
    parent,
    text: str,
    command,
    *,
    variant: str = "secondary",   # "primary" | "secondary" | "danger" | "good" | "ghost"
    padx: int = 14,
    pady: int = 7,
    size: int = 9,
    bold: bool = False,
    tooltip: str = "",
    **extra,
) -> tk.Button:
    p = _pal()
    styles = {
        "primary": (p.PRIMARY, p.PRIMARY_FG, p.PRIMARY_HOVER, p.PRIMARY),
        "secondary": (p.CARD_HOVER if not p.is_dark else p.CARD, p.FG, p.CARD_HOVER, p.BORDER_STRONG),
        "danger": (p.BAD_BG, p.BAD_FG, "#7F1D1D" if p.is_dark else "#FECACA", p.BAD),
        "good": (p.GOOD_BG, p.GOOD, p.GOOD_BG, p.GOOD),
        "ghost": (p.SURFACE, p.MUTED, p.CARD, p.SURFACE),
    }
    bg, fg, hover, base_border = styles.get(variant, styles["secondary"])
    btn = tk.Button(
        parent,
        text=text,
        command=command,
        bg=extra.pop("bg", bg),
        fg=extra.pop("fg", fg),
        activebackground=extra.pop("activebackground", hover),
        activeforeground=extra.pop("activeforeground", fg),
        disabledforeground=p.SUBTLE,
        relief="flat",
        bd=0,
        highlightthickness=2,
        highlightbackground=base_border,
        highlightcolor=p.ACCENT,
        padx=theme_mgr.pad(padx),
        pady=theme_mgr.pad(pady),
        cursor="hand2",
        takefocus=True,
        font=theme_mgr.font(size, bold=bold or variant == "primary"),
        **extra,
    )
    btn._base_bg = btn.cget("bg")
    btn._hover_bg = hover
    btn._base_border = base_border
    btn._variant_styles = styles

    def _set_text(new_text: str):
        btn.configure(text=new_text)

    def _set_variant(new_variant: str):
        v_bg, v_fg, v_hov, v_border = btn._variant_styles.get(new_variant, btn._variant_styles["secondary"])
        btn._base_bg = v_bg
        btn._hover_bg = v_hov
        btn._base_border = v_border
        btn.configure(
            bg=v_bg,
            fg=v_fg,
            activebackground=v_hov,
            activeforeground=v_fg,
            highlightbackground=v_border,
        )

    btn.set_text = _set_text  # type: ignore[attr-defined]
    btn.set_variant = _set_variant  # type: ignore[attr-defined]
    btn.bind("<Enter>", lambda _e: btn.configure(bg=btn._hover_bg) if str(btn.cget("state")) != "disabled" else None, add="+")
    btn.bind("<Leave>", lambda _e: btn.configure(bg=btn._base_bg), add="+")
    btn.bind("<FocusIn>", lambda _e: btn.configure(highlightbackground=_pal().ACCENT), add="+")
    btn.bind("<FocusOut>", lambda _e: btn.configure(highlightbackground=btn._base_border), add="+")
    btn.bind("<Return>", lambda _e: btn.invoke() if str(btn.cget("state")) != "disabled" else None, add="+")
    btn.bind("<space>", lambda _e: (btn.invoke(), "break")[1] if str(btn.cget("state")) != "disabled" else "break", add="+")
    if tooltip:
        Tooltip(btn, tooltip)
    return btn


def PrimaryButton(parent, text: str, command, **kw) -> tk.Button:
    return FluentButton(parent, text, command, variant="primary", bold=True, **kw)


def SecondaryButton(parent, text: str, command, **kw) -> tk.Button:
    return FluentButton(parent, text, command, variant="secondary", **kw)


def DangerButton(parent, text: str, command, **kw) -> tk.Button:
    return FluentButton(parent, text, command, variant="danger", bold=True, **kw)


def IconButton(parent, icon: str, command, tooltip: str = "", variant: str = "ghost", size: int = 11, **kw) -> tk.Button:
    return FluentButton(parent, icon, command, variant=variant, padx=9, pady=5, size=size, tooltip=tooltip, **kw)


class ToggleSwitch(tk.Frame):
    """Fluent Windows 11 pill toggle switch + label + optional subtitle."""

    def __init__(
        self,
        parent,
        label: str,
        initial: bool = False,
        command: Callable[[bool], None] | None = None,
        subtitle: str = "",
        bg: str | None = None,
    ):
        p = _pal()
        use_bg = bg or p.SURFACE
        super().__init__(parent, bg=use_bg)
        self._value = bool(initial)
        self._cmd = command
        self._bg = use_bg

        txt_col = tk.Frame(self, bg=use_bg)
        txt_col.pack(side="left", fill="x", expand=True)
        self.label_lbl = tk.Label(txt_col, text=label, bg=use_bg, fg=p.FG, font=theme_mgr.font(10), anchor="w", justify="left")
        self.label_lbl.pack(anchor="w", fill="x")
        self.sub_lbl = None
        if subtitle:
            self.sub_lbl = tk.Label(txt_col, text=subtitle, bg=use_bg, fg=p.MUTED, font=theme_mgr.font(8), anchor="w", justify="left")
            self.sub_lbl.pack(anchor="w", fill="x", pady=(1, 0))

        self.canvas = tk.Canvas(
            self,
            width=44,
            height=24,
            bg=use_bg,
            highlightthickness=2,
            highlightbackground=use_bg,
            highlightcolor=p.ACCENT,
            cursor="hand2",
            takefocus=True,
        )
        self.canvas.pack(side="right", padx=(SPACE_SM, 0))
        self.canvas.bind("<Button-1>", self._toggle)
        self.canvas.bind("<space>", self._toggle)
        self.canvas.bind("<Return>", self._toggle)
        self.canvas.bind("<FocusIn>", lambda _e: self.canvas.configure(highlightbackground=_pal().ACCENT))
        self.canvas.bind("<FocusOut>", lambda _e: self.canvas.configure(highlightbackground=use_bg))
        self.label_lbl.bind("<Button-1>", self._toggle)
        if self.sub_lbl is not None:
            self.sub_lbl.bind("<Button-1>", self._toggle)
        txt_col.bind("<Configure>", self._sync_wrap, add="+")
        self._draw()

    def _sync_wrap(self, e):
        w = max(140, int(e.width) - 8)
        self.label_lbl.configure(wraplength=w)
        if self.sub_lbl is not None:
            self.sub_lbl.configure(wraplength=w)

    def get(self) -> bool:
        return self._value

    def set(self, val: bool, fire: bool = False):
        self._value = bool(val)
        self._draw()
        if fire and self._cmd is not None:
            self._cmd(self._value)

    def _toggle(self, _e=None):
        self._value = not self._value
        self._draw()
        if self._cmd is not None:
            self._cmd(self._value)

    def _draw(self):
        p = _pal()
        c = self.canvas
        c.delete("all")
        if self._value:
            track = p.PRIMARY
            outline = p.PRIMARY
            knob = "#FFFFFF"
            kx = 31
        else:
            track = p.SURFACE_ALT
            outline = p.BORDER_STRONG
            knob = p.MUTED
            kx = 13
        # Smooth pill via overlapping ovals & rect
        c.create_oval(2, 2, 22, 22, fill=track, outline=outline, width=1.5)
        c.create_oval(22, 2, 42, 22, fill=track, outline=outline, width=1.5)
        c.create_rectangle(12, 2, 32, 22, fill=track, outline="")
        c.create_line(12, 2.5, 32, 2.5, fill=outline, width=1.5)
        c.create_line(12, 21.5, 32, 21.5, fill=outline, width=1.5)
        c.create_oval(kx - 7, 5, kx + 7, 19, fill=knob, outline="")


class SearchBar(tk.Frame):
    """Fluent search bar with live callback, placeholder, and instant clear button."""

    def __init__(
        self,
        parent,
        placeholder: str = "Search...",
        on_change: Callable[[str], None] | None = None,
        bg: str | None = None,
        width: int | None = None,
    ):
        p = _pal()
        box_bg = p.CARD
        super().__init__(
            parent,
            bg=box_bg,
            highlightbackground=p.BORDER,
            highlightthickness=1,
            padx=8,
            pady=3,
        )
        self._ph = placeholder
        self._on_change = on_change
        self.var = tk.StringVar()

        tk.Label(self, text="⌕", bg=box_bg, fg=p.MUTED, font=theme_mgr.font(10)).pack(side="left", padx=(0, 5))
        self.entry = tk.Entry(
            self,
            textvariable=self.var,
            bg=box_bg,
            fg=p.SUBTLE,
            insertbackground=p.FG,
            relief="flat",
            font=theme_mgr.font(9),
            width=width or 22,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=3)
        self.clear_btn = tk.Button(
            self,
            text="✕",
            command=self.clear,
            bg=box_bg,
            fg=p.MUTED,
            activebackground=p.CARD_HOVER,
            relief="flat",
            bd=0,
            cursor="hand2",
            font=theme_mgr.font(8, bold=True),
            padx=4,
        )
        self.var.set(placeholder)
        self.entry.bind("<FocusIn>", self._on_focus_in)
        self.entry.bind("<FocusOut>", self._on_focus_out)
        self.var.trace_add("write", self._handle_trace)

    def value(self) -> str:
        raw = self.var.get()
        return "" if raw == self._ph else raw.strip()

    def clear(self):
        self.var.set("")
        if str(self.entry.focus_get()) != str(self.entry):
            self._on_focus_out(None)

    def _on_focus_in(self, _e):
        p = _pal()
        self.configure(highlightbackground=p.ACCENT)
        if self.var.get() == self._ph:
            self.var.set("")
            self.entry.configure(fg=p.FG)

    def _on_focus_out(self, _e):
        p = _pal()
        self.configure(highlightbackground=p.BORDER)
        if not self.var.get().strip():
            self.var.set(self._ph)
            self.entry.configure(fg=p.SUBTLE)

    def _handle_trace(self, *_args):
        q = self.value()
        if q:
            if not self.clear_btn.winfo_ismapped():
                self.clear_btn.pack(side="right")
        else:
            self.clear_btn.pack_forget()
        if self._on_change is not None:
            self._on_change(q)


class EmptyState(tk.Frame):
    """Consistent centered empty state card with icon, message, and optional CTA."""

    def __init__(
        self,
        parent,
        icon: str,
        title: str,
        subtitle: str = "",
        action_text: str = "",
        action_cmd=None,
        bg: str | None = None,
    ):
        p = _pal()
        use_bg = bg or p.SURFACE
        super().__init__(parent, bg=use_bg, padx=SPACE_MD, pady=SPACE_LG)
        tk.Label(self, text=icon, bg=use_bg, fg=p.MUTED, font=theme_mgr.font(24)).pack()
        tk.Label(self, text=title, bg=use_bg, fg=p.FG, font=theme_mgr.font(11, bold=True)).pack(pady=(SPACE_SM, 2))
        if subtitle:
            sub_lbl = tk.Label(self, text=subtitle, bg=use_bg, fg=p.MUTED, font=theme_mgr.font(9), wraplength=px(380, self), justify="center")
            sub_lbl.pack(fill="x")
            bind_responsive_wrap(sub_lbl, self, margin_px=32, min_wrap=180)
        if action_text and action_cmd is not None:
            PrimaryButton(self, action_text, action_cmd, padx=16, pady=6).pack(pady=(SPACE_MD, 0))


class LoadingState(tk.Frame):
    """Lightweight animated loading indicator for photos/device refreshes."""

    def __init__(self, parent, text: str = "Loading...", bg: str | None = None):
        p = _pal()
        use_bg = bg or p.SURFACE
        super().__init__(parent, bg=use_bg, padx=SPACE_MD, pady=SPACE_MD)
        self.lbl = tk.Label(self, text=f"◌  {text}", bg=use_bg, fg=p.MUTED, font=theme_mgr.font(10))
        self.lbl.pack()

    def set_text(self, text: str):
        self.lbl.configure(text=text)


class ConfirmDialog:
    """Themed modal confirmation dialog for destructive actions (Revoke, Reset, Quit)."""

    @staticmethod
    def ask(
        parent,
        title: str,
        message: str,
        confirm_text: str = "Confirm",
        cancel_text: str = "Cancel",
        danger: bool = True,
    ) -> bool:
        p = _pal()
        res = {"ok": False}
        dlg = tk.Toplevel(parent)
        dlg.title(title)
        dlg.configure(bg=p.BG)
        dlg.transient(parent)
        dlg.grab_set()
        dlg.minsize(340, 150)
        dlg.resizable(True, True)

        box = ModernCard(dlg, bg=p.SURFACE, border=p.BORDER_STRONG, padx=px(20, dlg), pady=px(18, dlg))
        box.pack(fill="both", expand=True, padx=px(14, dlg), pady=px(14, dlg))
        tk.Label(box, text=title, bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(13, bold=True), anchor="w").pack(fill="x")
        msg_lbl = tk.Label(
            box,
            text=message,
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(10),
            wraplength=px(360, dlg),
            justify="left",
            anchor="w",
        )
        msg_lbl.pack(fill="x", pady=(px(SPACE_SM, dlg), px(SPACE_MD, dlg)))
        bind_responsive_wrap(msg_lbl, box, margin_px=40, min_wrap=180)

        btns = tk.Frame(box, bg=p.SURFACE)
        btns.pack(fill="x")

        def _accept():
            res["ok"] = True
            dlg.destroy()

        def _cancel():
            res["ok"] = False
            dlg.destroy()

        if danger:
            DangerButton(btns, confirm_text, _accept, padx=16, pady=7).pack(side="right", padx=(SPACE_SM, 0))
        else:
            PrimaryButton(btns, confirm_text, _accept, padx=16, pady=7).pack(side="right", padx=(SPACE_SM, 0))
        SecondaryButton(btns, cancel_text, _cancel, padx=14, pady=7).pack(side="right")

        dlg.bind("<Return>", lambda _e: _accept())
        dlg.protocol("WM_DELETE_WINDOW", _cancel)
        auto_size_dialog(dlg, parent, min_w=360, min_h=160, resizable=True, bind_esc=True, on_cancel=_cancel)
        dlg.wait_window()
        return res["ok"]


class ToastNotification(tk.Frame):
    """Floating bottom toast notification bar with semantic accent dot."""

    def __init__(self, parent, bg: str | None = None):
        p = _pal()
        super().__init__(parent, bg=bg or p.BG)
        self._after_id = None
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.pill = tk.Frame(
            self,
            bg=p.CARD,
            highlightbackground=p.BORDER_STRONG,
            highlightthickness=1,
            padx=14,
            pady=6,
        )
        self.dot = tk.Label(self.pill, text="●", bg=p.CARD, fg=p.ACCENT, font=theme_mgr.font(9, bold=True))
        self.dot.pack(side="left", padx=(0, 6))
        self.msg = tk.Label(self.pill, text="", bg=p.CARD, fg=p.FG, font=theme_mgr.font(9))
        self.msg.pack(side="left")

    def _on_destroy(self, event=None):
        if event is not None and event.widget is not self:
            return
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def show(self, text: str, tone: str = "info", duration_ms: int = 4500):
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        p = _pal()
        tone_map = {"good": p.GOOD, "warn": p.WARN, "bad": p.BAD, "info": p.ACCENT, "muted": p.MUTED}
        color = tone_map.get(tone, tone if str(tone).startswith("#") else p.ACCENT)
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        self.dot.configure(fg=color)
        self.msg.configure(text=text)
        if not self.pill.winfo_ismapped():
            self.pill.pack(anchor="w", pady=2)
        if duration_ms > 0:
            self._after_id = self.after(duration_ms, self.clear)

    def clear(self):
        self._after_id = None
        try:
            if not self.winfo_exists():
                return
            self.pill.pack_forget()
            self.msg.configure(text="")
        except Exception:
            pass


def friendly_device_name(raw_name: str, alias: str = "") -> tuple[str, str]:
    """Converts OEM model identifiers (e.g. 'Xiaomi 2311DRN14I') into (friendly_title, model_subtitle)."""
    clean_alias = str(alias or "").strip()
    raw = str(raw_name or "").strip()
    if clean_alias and clean_alias.lower() != raw.lower():
        return clean_alias, (f"Model: {raw}" if raw else "")
    if not raw:
        return "Android Phone", ""

    import re as _re

    looks_like_model = bool(_re.search(r"\b(?:[A-Z]{2,5}-?[A-Z0-9]{4,}|[0-9]{4,}[A-Z0-9]{2,})\b", raw))
    if looks_like_model:
        low = raw.lower()
        brand_map = (
            ("xiaomi", "Xiaomi Phone"),
            ("redmi", "Redmi Phone"),
            ("poco", "POCO Phone"),
            ("samsung", "Samsung Galaxy"),
            ("sm-", "Samsung Galaxy"),
            ("oneplus", "OnePlus Phone"),
            ("pixel", "Google Pixel"),
            ("vivo", "vivo Phone"),
            ("oppo", "OPPO Phone"),
            ("realme", "realme Phone"),
            ("motorola", "Motorola Phone"),
            ("moto", "Motorola Phone"),
            ("nothing", "Nothing Phone"),
        )
        for prefix, friendly in brand_map:
            if prefix in low:
                return friendly, f"Model: {raw}"
        return "Android Phone", f"Model: {raw}"
    return raw, ""


def attach_placeholder(entry: tk.Entry, placeholder: str, var: tk.StringVar | None = None) -> Callable[[], str]:
    """Attaches focus-aware placeholder behavior to a tk.Entry and returns a getter for non-placeholder text."""
    entry._ph_text = placeholder  # type: ignore[attr-defined]
    entry._ph_active = False  # type: ignore[attr-defined]

    def _show_ph():
        cur_p = _pal()
        if not entry.get().strip():
            entry._ph_active = True  # type: ignore[attr-defined]
            entry.delete(0, "end")
            entry.insert(0, placeholder)
            entry.configure(fg=cur_p.SUBTLE)

    def _hide_ph(_e=None):
        cur_p = _pal()
        if getattr(entry, "_ph_active", False):
            entry._ph_active = False  # type: ignore[attr-defined]
            entry.delete(0, "end")
            entry.configure(fg=cur_p.FG)

    def _on_out(_e=None):
        cur_p = _pal()
        entry.configure(highlightbackground=cur_p.BORDER)
        _show_ph()

    def _on_in(_e=None):
        cur_p = _pal()
        entry.configure(highlightbackground=cur_p.ACCENT)
        _hide_ph()

    if var is not None:
        def _on_var(*_args):
            val = var.get()
            if val and val != placeholder:
                entry._ph_active = False  # type: ignore[attr-defined]
                entry.configure(fg=_pal().FG)
        var.trace_add("write", _on_var)

    entry.bind("<FocusIn>", _on_in, add="+")
    entry.bind("<FocusOut>", _on_out, add="+")
    _show_ph()

    def _get_clean() -> str:
        raw = entry.get()
        if raw == placeholder:
            return ""
        return raw.strip()

    return _get_clean


class DeviceCard(ModernCard):
    """Paired device management card with preset pills, expandable permissions, and Revoke."""

    def __init__(
        self,
        parent,
        device: dict,
        *,
        narrow: bool = False,
        on_preset: Callable[[str, str], None],
        on_perm_toggle: Callable[[str, dict], None],
        on_revoke: Callable[[str, str], None],
        **kw,
    ):
        super().__init__(parent, padx=16, pady=12, **kw)
        p = _pal()
        did = str(device.get("id", ""))
        raw_name = str(device.get("name", "Phone"))
        dname, model_sub = friendly_device_name(raw_name, str(device.get("alias", "")))
        preset = str(device.get("preset", "Standard"))
        perms = dict(device.get("permissions") or {})
        exp_label = str(device.get("expires_label", "Never") or "Never")

        top = tk.Frame(self, bg=p.CARD)
        top.pack(fill="x")

        info = tk.Frame(top, bg=p.CARD)
        head_line = tk.Frame(info, bg=p.CARD)
        head_line.pack(fill="x")
        name_lbl = tk.Label(head_line, text=f"▤  {dname}", bg=p.CARD, fg=p.FG, font=theme_mgr.font(11, bold=True), anchor="w", justify="left")
        name_lbl.pack(fill="x", anchor="w")
        bind_responsive_wrap(name_lbl, head_line, margin_px=8, min_wrap=140)

        badge_line = tk.Frame(info, bg=p.CARD)
        badge_line.pack(fill="x", pady=(px(4, self), 0))
        StatusBadge(badge_line, preset, tone="info", size=8).pack(side="left")
        if exp_label.lower() == "never":
            StatusBadge(badge_line, "Token Expiry: Never", tone="warn", size=8).pack(side="left", padx=(px(6, self), 0))

        model_part = f"{model_sub}  •  " if model_sub else ""
        meta = f"{model_part}ID: {did}  •  Last seen: {device.get('last_seen') or device.get('paired_at') or '-'}  •  Expiry: {exp_label}"
        meta_lbl = tk.Label(info, text=meta, bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8), anchor="w", justify="left")
        meta_lbl.pack(fill="x", pady=(px(4, self), 0))
        bind_responsive_wrap(meta_lbl, info, margin_px=8, min_wrap=140)

        btns = tk.Frame(top, bg=p.CARD)
        if narrow:
            info.pack(fill="x")
            btns.pack(fill="x", pady=(SPACE_SM, 0))
        else:
            info.pack(side="left", fill="x", expand=True)
            btns.pack(side="right", padx=(SPACE_SM, 0))

        for p_key, p_lbl in (("view_only", "View-Only"), ("standard", "Standard"), ("full", "Full")):
            active = preset.lower().replace("-", "_").startswith(p_key.split("_")[0])
            FluentButton(
                btns,
                p_lbl,
                lambda pk=p_key: on_preset(did, pk),
                variant="primary" if active else "secondary",
                padx=9,
                pady=4,
                size=8,
            ).pack(side="left", padx=2)

        DangerButton(
            btns,
            "Revoke",
            lambda: on_revoke(did, dname),
            padx=10,
            pady=4,
            size=8,
        ).pack(side="right" if narrow else "left", padx=(SPACE_SM, 0))

        # Per-permission pill toggles cleanly wrapped underneath
        perm_bar = tk.Frame(self, bg=p.CARD)
        perm_bar.pack(fill="x", pady=(SPACE_SM, 0))
        perm_defs = [
            ("view_screen", "Screen"),
            ("input", "Mouse/Keys"),
            ("files", "Files"),
            ("clipboard", "Clipboard"),
            ("power", "Power"),
            ("audio", "Audio"),
            ("terminal", "Terminal"),
            ("ai_control", "AI Control"),
            ("ai_drive", "Drive Mode"),
        ]
        cols = 4 if narrow else 5
        for idx, (pkey, plabel) in enumerate(perm_defs):
            if pkey == "ai_drive":
                enabled = bool(device.get("ai_drive", False))
            else:
                enabled = bool(perms.get(pkey, pkey not in ("terminal", "ai_control")))
            btn = FluentButton(
                perm_bar,
                f"{'✓' if enabled else '○'} {plabel}",
                lambda k=pkey, cur=perms, drv=bool(device.get("ai_drive", False)): _flip(k, cur, drv),
                variant="good" if enabled else "secondary",
                padx=8,
                pady=3,
                size=8,
            )
            btn.grid(row=idx // cols, column=idx % cols, padx=(0, 6), pady=2, sticky="w")

        def _flip(key: str, cur_perms: dict, cur_drive: bool):
            updated = dict(cur_perms)
            if key == "ai_drive":
                updated["ai_drive"] = not bool(cur_drive)
            else:
                updated[key] = not bool(updated.get(key, key not in ("terminal", "ai_control")))
            on_perm_toggle(did, updated)
