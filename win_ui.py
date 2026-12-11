"""
Shared modern dark UI theme and Pillow/Tkinter drawing helpers for the Windows PC Agent apps.
Matches the mobile app's slate-navy + vibrant blue/emerald aesthetic.
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import sys
from pathlib import Path

BG = "#0B1120"
SURFACE = "#0F172A"
CARD = "#1E293B"
CARD_HOVER = "#273549"
BORDER = "#334155"
FG = "#F8FAFC"
MUTED = "#94A3B8"
SUBTLE = "#64748B"
ACCENT = "#3B82F6"
PRIMARY = "#2563EB"
PRIMARY_HOVER = "#1D4ED8"
GOOD = "#22C55E"
GOOD_HOVER = "#16A34A"
GOOD_BG = "#14532D"
WARN = "#F59E0B"
BAD = "#EF4444"
BAD_HOVER = "#DC2626"
BAD_BG = "#451A1A"
BUBBLE_IN = "#1E293B"
BUBBLE_OUT = "#2563EB"

_AVATAR_PALETTE = (
    "#2563EB",
    "#7C3AED",
    "#0891B2",
    "#059669",
    "#D97706",
    "#DB2777",
    "#4F46E5",
    "#0D9488",
)


def enable_dpi_awareness():
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def apply_window_icon(root):
    try:
        import tkinter as tk

        base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        logo_path = base_dir / "app_logo.png"
        if logo_path.exists():
            icon = tk.PhotoImage(file=str(logo_path))
            root._win_ui_icon = icon  # keep strong reference
            root.iconphoto(True, icon)
    except Exception:
        pass


def style_ttk(root):
    from tkinter import ttk

    s = ttk.Style(root)
    try:
        s.theme_use("clam")
    except Exception:
        pass
    s.configure(".", background=BG, foreground=FG, fieldbackground=CARD, bordercolor=BORDER)
    s.configure("TFrame", background=BG)
    s.configure("TLabel", background=BG, foreground=FG, font=("Segoe UI", 10))
    s.configure(
        "TEntry",
        fieldbackground=CARD,
        foreground=FG,
        insertcolor=FG,
        bordercolor=BORDER,
        lightcolor=BORDER,
        darkcolor=BORDER,
        padding=(8, 5),
    )
    s.configure(
        "TCombobox",
        fieldbackground=CARD,
        background=CARD_HOVER,
        foreground=FG,
        arrowcolor=FG,
        bordercolor=BORDER,
        lightcolor=BORDER,
        darkcolor=BORDER,
        padding=(8, 4),
    )
    s.map(
        "TCombobox",
        fieldbackground=[("readonly", CARD), ("disabled", SURFACE)],
        foreground=[("readonly", FG), ("disabled", MUTED)],
        background=[("active", CARD_HOVER)],
    )
    try:
        root.option_add("*TCombobox*Listbox.background", CARD)
        root.option_add("*TCombobox*Listbox.foreground", FG)
        root.option_add("*TCombobox*Listbox.selectBackground", PRIMARY)
        root.option_add("*TCombobox*Listbox.selectForeground", FG)
    except Exception:
        pass
    s.configure(
        "Vertical.TScrollbar",
        background=CARD,
        troughcolor=SURFACE,
        bordercolor=SURFACE,
        arrowcolor=MUTED,
        gripcount=0,
    )
    s.map("Vertical.TScrollbar", background=[("active", CARD_HOVER)])
    s.configure(
        "Treeview",
        background=CARD,
        foreground=FG,
        fieldbackground=CARD,
        rowheight=28,
        borderwidth=0,
    )
    s.configure("Treeview.Heading", background=SURFACE, foreground=MUTED, relief="flat")
    s.map("Treeview", background=[("selected", PRIMARY)], foreground=[("selected", FG)])
    s.configure("TButton", background=CARD_HOVER, foreground=FG, borderwidth=0, padding=(12, 6))
    s.map("TButton", background=[("active", BORDER)])
    return s


def center_window(win, min_w: int = 360, min_h: int = 180):
    win.update_idletasks()
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    w = min(max(min_w, win.winfo_reqwidth()), max(320, sw - 40))
    h = min(max(min_h, win.winfo_reqheight()), max(240, sh - 60))
    x = max(0, (sw - w) // 2)
    y = max(0, (sh - h) // 2)
    win.geometry(f"{w}x{h}+{x}+{y}")


def flat_btn(
    parent,
    text: str,
    command,
    bg: str = CARD_HOVER,
    fg: str = FG,
    hover_bg: str | None = None,
    padx: int = 12,
    pady: int = 6,
    size: int = 9,
    bold: bool = False,
    **kw,
):
    import tkinter as tk

    if hover_bg is None:
        hover_bg = PRIMARY_HOVER if bg == PRIMARY else (GOOD_HOVER if bg == GOOD else (BAD_HOVER if bg == BAD else BORDER))
    font = ("Segoe UI", size, "bold" if bold else "normal")
    btn = tk.Button(
        parent,
        text=text,
        command=command,
        bg=bg,
        fg=fg,
        activebackground=hover_bg,
        activeforeground=fg,
        relief="flat",
        bd=0,
        highlightthickness=0,
        padx=padx,
        pady=pady,
        font=font,
        cursor="hand2",
        **kw,
    )
    btn._base_bg = bg
    btn._hover_bg = hover_bg
    btn.bind("<Enter>", lambda _e: btn.configure(bg=btn._hover_bg))
    btn.bind("<Leave>", lambda _e: btn.configure(bg=btn._base_bg))
    return btn


def draw_round_rect(canvas, x0: float, y0: float, x1: float, y1: float, r: float, fill: str, outline: str = "", width: int = 1, tags=()):
    r = max(0.0, min(r, abs(x1 - x0) / 2.0, abs(y1 - y0) / 2.0))
    pts = [
        x0 + r, y0,
        x1 - r, y0,
        x1, y0,
        x1, y0 + r,
        x1, y1 - r,
        x1, y1,
        x1 - r, y1,
        x0 + r, y1,
        x0, y1,
        x0, y1 - r,
        x0, y0 + r,
        x0, y0,
    ]
    return canvas.create_polygon(pts, smooth=True, splinesteps=18, fill=fill, outline=outline, width=width, tags=tags)


def avatar_color(seed: str) -> str:
    digest = hashlib.md5((seed or "?").encode("utf-8", errors="ignore")).digest()
    return _AVATAR_PALETTE[digest[0] % len(_AVATAR_PALETTE)]


def initials_of(label: str, fallback: str = "?") -> str:
    cleaned = "".join(ch for ch in (label or "").strip() if ch.isalnum() or ch.isspace()).strip()
    if not cleaned or not any(ch.isalpha() for ch in cleaned):
        digits = "".join(ch for ch in (label or "") if ch.isdigit())
        return digits[-2:] if digits else fallback
    parts = [p for p in cleaned.split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return parts[0][:2].upper()


def make_avatar_image(size: int, label: str, bg_hex: str | None = None):
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageTk
    except Exception:
        return None
    scale = 2
    s = size * scale
    color = bg_hex or avatar_color(label)
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    draw.ellipse((1, 1, s - 2, s - 2), fill=color)
    text = initials_of(label)
    font = None
    for fname in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            font = ImageFont.truetype(fname, int(s * 0.40))
            break
        except Exception:
            continue
    if font is None:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (s - tw) / 2 - bbox[0]
    ty = (s - th) / 2 - bbox[1]
    draw.text((tx, ty), text, fill="#FFFFFF", font=font)
    im = im.resize((size, size), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(im)


def make_rounded_thumb(raw_bytes: bytes, size: int, radius: int = 16):
    try:
        from PIL import Image, ImageDraw, ImageOps, ImageTk
    except Exception:
        return None
    try:
        im = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
        im = ImageOps.fit(im, (size, size), method=Image.Resampling.LANCZOS)
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
        im.putalpha(mask)
        return ImageTk.PhotoImage(im)
    except Exception:
        return None


def make_rounded_preview(raw_bytes: bytes, max_w: int, max_h: int, radius: int = 16):
    try:
        from PIL import Image, ImageDraw, ImageTk
    except Exception:
        return None
    try:
        im = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
        im.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        w, h = im.size
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=min(radius, w // 4, h // 4), fill=255)
        im.putalpha(mask)
        return ImageTk.PhotoImage(im)
    except Exception:
        return None


class ScrollableFrame:
    """Vertical scrolling container with auto-hiding scrollbar and hover wheel support."""

    def __init__(self, parent, bg: str = BG, padx: int = 0, pady: int = 0):
        import tkinter as tk
        from tkinter import ttk

        self.outer = tk.Frame(parent, bg=bg)
        self.canvas = tk.Canvas(self.outer, bg=bg, highlightthickness=0, bd=0)
        self.vbar = ttk.Scrollbar(self.outer, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_yscroll)

        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=bg, padx=padx, pady=pady)
        self._win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self._vbar_visible = False

        self.inner.bind("<Configure>", self._sync_scrollregion)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)
        self.inner.bind("<Enter>", self._bind_wheel)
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
                self.vbar.pack(side="right", fill="y", padx=(4, 0))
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


def bind_hover_surface(container, children, normal_bg: str = CARD, hover_bg: str = CARD_HOVER, normal_border: str = BORDER, hover_border: str = ACCENT):
    """Apply cohesive hover background + border feedback across a clickable card and its child labels."""
    all_widgets = [container] + list(children)

    def _apply(bg: str, border: str):
        for w in all_widgets:
            try:
                w.configure(bg=bg)
            except Exception:
                pass
        try:
            container.configure(highlightbackground=border)
        except Exception:
            pass

    for w in all_widgets:
        w.bind("<Enter>", lambda _e: _apply(hover_bg, hover_border), add="+")
        w.bind("<Leave>", lambda _e: _apply(normal_bg, normal_border), add="+")
