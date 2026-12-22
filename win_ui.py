"""
Shared Windows UI palette, DPI, icon, geometry, and custom-drawn Canvas helpers.
Synchronizes colors with ui.theme.theme_mgr so Dark/Light/Accent themes apply globally.
"""
from __future__ import annotations

import hashlib
import io
import sys
from pathlib import Path

from ui.components import ScrollableFrame
from ui.theme import theme_mgr


def _sync_palette_globals(_pal=None):
    p = _pal or theme_mgr.palette
    globals().update(
        BG=p.BG,
        SURFACE=p.SURFACE,
        CARD=p.CARD,
        CARD_HOVER=p.CARD_HOVER,
        BORDER=p.BORDER,
        FG=p.FG,
        MUTED=p.MUTED,
        SUBTLE=p.SUBTLE,
        ACCENT=p.ACCENT,
        PRIMARY=p.PRIMARY,
        PRIMARY_HOVER=p.PRIMARY_HOVER,
        GOOD=p.GOOD,
        GOOD_HOVER=p.GOOD_HOVER,
        GOOD_BG=p.GOOD_BG,
        WARN=p.WARN,
        BAD=p.BAD,
        BAD_HOVER=p.BAD_HOVER,
        BAD_BG=p.BAD_BG,
        BAD_FG=getattr(p, "BAD_FG", p.BAD),
        BUBBLE_IN=p.BUBBLE_IN,
        BUBBLE_OUT=p.BUBBLE_OUT,
    )


_sync_palette_globals()
theme_mgr.subscribe(_sync_palette_globals)

_AVATAR_PALETTE = [
    "#2563EB",
    "#7C3AED",
    "#DB2777",
    "#059669",
    "#D97706",
    "#0891B2",
    "#4F46E5",
    "#0D9488",
]

_dpi_done = False


def enable_dpi_awareness():
    global _dpi_done
    if _dpi_done or sys.platform != "win32":
        return
    _dpi_done = True
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def apply_window_icon(root):
    try:
        import tkinter as tk

        base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        ico_path = base_dir / "app_logo.ico"
        if sys.platform == "win32" and ico_path.exists():
            try:
                root.iconbitmap(str(ico_path))
            except Exception:
                pass
        logo_path = base_dir / "app_logo.png"
        if logo_path.exists():
            icon = tk.PhotoImage(file=str(logo_path), master=root)
            root._win_ui_icon = icon
            root.iconphoto(True, icon)
    except Exception:
        pass


def style_ttk(root):
    from tkinter import ttk

    p = theme_mgr.palette
    s = ttk.Style(root)
    try:
        s.theme_use("clam")
    except Exception:
        pass
    fam = theme_mgr.resolve_font_family(root)
    s.configure(".", background=p.BG, foreground=p.FG, fieldbackground=p.SURFACE_ALT, bordercolor=p.BORDER)
    s.configure("TFrame", background=p.BG)
    s.configure("TLabel", background=p.BG, foreground=p.FG, font=(fam, 10))
    s.configure(
        "TEntry",
        fieldbackground=p.SURFACE_ALT,
        foreground=p.FG,
        insertcolor=p.FG,
        bordercolor=p.BORDER,
        lightcolor=p.BORDER,
        darkcolor=p.BORDER,
        padding=(10, 6),
    )
    s.map("TEntry", bordercolor=[("focus", p.ACCENT)], lightcolor=[("focus", p.ACCENT)])
    s.configure(
        "TCombobox",
        fieldbackground=p.SURFACE_ALT,
        background=p.CARD,
        foreground=p.FG,
        arrowcolor=p.MUTED,
        bordercolor=p.BORDER,
        lightcolor=p.BORDER,
        darkcolor=p.BORDER,
        padding=(10, 5),
    )
    s.map(
        "TCombobox",
        fieldbackground=[("readonly", p.SURFACE_ALT), ("disabled", p.SURFACE)],
        foreground=[("readonly", p.FG), ("disabled", p.MUTED)],
        background=[("active", p.CARD_HOVER)],
        bordercolor=[("focus", p.ACCENT)],
        arrowcolor=[("active", p.FG), ("focus", p.ACCENT)],
    )
    try:
        root.option_add("*TCombobox*Listbox.background", p.CARD)
        root.option_add("*TCombobox*Listbox.foreground", p.FG)
        root.option_add("*TCombobox*Listbox.selectBackground", p.PRIMARY)
        root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
    except Exception:
        pass
    s.configure(
        "Horizontal.TProgressbar",
        background=p.PRIMARY,
        troughcolor=p.SURFACE_ALT,
        bordercolor=p.BORDER,
        lightcolor=p.PRIMARY,
        darkcolor=p.PRIMARY,
        thickness=6,
    )
    s.configure(
        "Vertical.TScrollbar",
        background=p.BORDER_STRONG,
        troughcolor=p.SURFACE_ALT,
        bordercolor=p.SURFACE_ALT,
        arrowcolor=p.MUTED,
        gripcount=0,
        width=10,
    )
    s.map("Vertical.TScrollbar", background=[("active", p.MUTED)])
    s.configure("Treeview", background=p.SURFACE, foreground=p.FG, fieldbackground=p.SURFACE, rowheight=30, borderwidth=0)
    s.configure("Treeview.Heading", background=p.SURFACE_ALT, foreground=p.MUTED, relief="flat", font=(fam, 9, "bold"))
    s.map("Treeview", background=[("selected", p.ACCENT_SOFT)], foreground=[("selected", p.FG)])
    s.configure("TButton", background=p.CARD_HOVER, foreground=p.FG, borderwidth=0, padding=(12, 6))
    s.map("TButton", background=[("active", p.BORDER)])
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
    bg: str | None = None,
    fg: str | None = None,
    hover_bg: str | None = None,
    padx: int = 12,
    pady: int = 6,
    size: int = 9,
    bold: bool = False,
):
    import tkinter as tk

    p = theme_mgr.palette
    use_bg = bg if bg is not None else p.CARD_HOVER
    use_fg = fg if fg is not None else p.FG
    if hover_bg is None:
        if use_bg == p.PRIMARY:
            hover_bg = p.PRIMARY_HOVER
        elif use_bg == p.GOOD:
            hover_bg = p.GOOD_HOVER
        elif use_bg == p.BAD:
            hover_bg = p.BAD_HOVER
        elif use_bg == p.CARD:
            hover_bg = p.CARD_HOVER
        else:
            hover_bg = p.BORDER

    font_spec = theme_mgr.font(size, bold=bold)
    btn = tk.Button(
        parent,
        text=text,
        command=command,
        bg=use_bg,
        fg=use_fg,
        activebackground=hover_bg,
        activeforeground=use_fg,
        relief="flat",
        bd=0,
        highlightthickness=0,
        padx=padx,
        pady=pady,
        cursor="hand2",
        font=font_spec,
    )
    btn._base_bg = use_bg
    btn._hover_bg = hover_bg
    btn.bind("<Enter>", lambda _e: btn.configure(bg=btn._hover_bg))
    btn.bind("<Leave>", lambda _e: btn.configure(bg=btn._base_bg))
    return btn


def draw_round_rect(canvas, x0: float, y0: float, x1: float, y1: float, r: float, fill: str = "", outline: str = "", width: float = 1, tags=()):
    r = max(0.0, min(r, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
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


def make_avatar_image(size: int, label: str, bg_hex: str | None = None, master=None):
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
    text = "✆" if label == "✆" else initials_of(label)
    font = None
    for fname in ("segoeuib.ttf", "segoeui.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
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
    return ImageTk.PhotoImage(im, master=master) if master is not None else ImageTk.PhotoImage(im)


def make_rounded_thumb(raw_bytes: bytes, size: int, radius: int = 16, master=None):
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
        return ImageTk.PhotoImage(im, master=master) if master is not None else ImageTk.PhotoImage(im)
    except Exception:
        return None


def make_rounded_preview(raw_bytes: bytes, max_w: int, max_h: int, radius: int = 16, master=None):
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
        return ImageTk.PhotoImage(im, master=master) if master is not None else ImageTk.PhotoImage(im)
    except Exception:
        return None


def bind_hover_surface(container, children, normal_bg: str | None = None, hover_bg: str | None = None, normal_border: str | None = None, hover_border: str | None = None):
    p = theme_mgr.palette
    nb = normal_bg or p.CARD
    hb = hover_bg or p.CARD_HOVER
    nbr = normal_border or p.BORDER
    hbr = hover_border or p.ACCENT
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
        w.bind("<Enter>", lambda _e: _apply(hb, hbr), add="+")
        w.bind("<Leave>", lambda _e: _apply(nb, nbr), add="+")
