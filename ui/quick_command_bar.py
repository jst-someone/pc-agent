"""Floating Ctrl+Space Spotlight-style Command & Voice Bar for quick PC/Phone tasks."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from ui.components import DangerButton, ModernCard, PrimaryButton, SecondaryButton, StatusBadge, bind_responsive_wrap
from ui.theme import SPACE_SM, px, theme_mgr
from ui.threading_utils import run_bg, ui_call
from ui.window_manager import apply_dwm_chrome, get_monitor_work_area


class QuickCommandBar:
    """Always-on-top command bar triggered by Ctrl+Space with live voice capture + text bar."""

    def __init__(
        self,
        root: tk.Misc,
        ctrl: Any,
        *,
        on_open_full: Callable[[], None] | None = None,
        on_toast: Callable[[str, str], None] | None = None,
    ) -> None:
        self.root = root
        self.ctrl = ctrl
        self.on_open_full = on_open_full
        self.on_toast = on_toast
        self.win: tk.Toplevel | None = None
        self._built_theme: str | None = None

        self.target_var = tk.StringVar(value="pc")
        self.mode_var = tk.StringVar(value="background")
        self.prompt_var = tk.StringVar()

    def _ensure_built(self) -> None:
        cur_theme = f"{theme_mgr.theme_name}:{theme_mgr.accent_name}"
        if self.win is not None and self.win.winfo_exists():
            if self._built_theme == cur_theme:
                return
            self.destroy()

        p = theme_mgr.palette
        win = tk.Toplevel(self.root)
        win.title("Onyx Assistant")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=p.BORDER_STRONG)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _e: self.close())
        self.win = win
        self._built_theme = cur_theme

        card = ModernCard(win, bg=p.SURFACE, border=p.ACCENT, padx=16, pady=12)
        card.pack(fill="both", expand=True, padx=1, pady=1)

        # Header row: brand + live voice pill + quick Enable + Full UI + close
        hdr = tk.Frame(card, bg=p.SURFACE)
        hdr.pack(fill="x", pady=(0, 8))

        tk.Label(
            hdr,
            text="✦  Onyx Assistant",
            bg=p.SURFACE,
            fg=p.FG,
            font=theme_mgr.font(10, bold=True),
        ).pack(side="left")

        self.voice_badge = StatusBadge(hdr, "Voice: Ready", tone="neutral", size=8)
        self.voice_badge.pack(side="left", padx=(10, 6))

        self.switch_badge = StatusBadge(hdr, "Switch: OFF", tone="neutral", size=8)
        self.switch_badge.pack(side="left", padx=(0, 6))

        self.enable_btn = SecondaryButton(hdr, "Enable 1h", self._enable_switch, padx=8, pady=2, size=8)
        self.grant_ai_btn = SecondaryButton(hdr, "Grant Phone AI", self._grant_ai_control, padx=8, pady=2, size=8)

        SecondaryButton(hdr, "×", self.close, padx=8, pady=2, size=8, tooltip="Close (Esc)").pack(side="right")
        if self.on_open_full is not None:
            SecondaryButton(
                hdr, "Full UI", self._open_full, padx=9, pady=2, size=8, tooltip="Open full Assistant workspace"
            ).pack(side="right", padx=(0, 6))

        # Command composer bar + voice mic trigger
        inp_row = tk.Frame(card, bg=p.SURFACE)
        inp_row.pack(fill="x")

        self.prompt_entry = tk.Entry(
            inp_row,
            textvariable=self.prompt_var,
            bg=p.SURFACE_ALT,
            fg=p.FG,
            insertbackground=p.FG,
            relief="flat",
            highlightthickness=1,
            highlightbackground=p.BORDER,
            highlightcolor=p.ACCENT,
            font=theme_mgr.font(11),
        )
        self.prompt_entry.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=6)
        self.prompt_entry.bind("<Return>", lambda _e: self._submit_text())
        self.prompt_entry.bind("<Escape>", lambda _e: self.close())

        self.target_combo = ttk.Combobox(
            inp_row, textvariable=self.target_var, values=("pc", "phone"), width=6, state="readonly"
        )
        self.target_combo.pack(side="left", padx=(0, 6))

        self.mic_btn = SecondaryButton(
            inp_row, "◎ Mic", self._toggle_mic, padx=10, pady=5, size=9, tooltip="Listen / Send Voice Clip"
        )
        self.mic_btn.pack(side="left", padx=(0, 6))

        self.run_btn = PrimaryButton(inp_row, "Run", self._submit_text, padx=13, pady=5, size=9)
        self.run_btn.pack(side="left", padx=(0, 6))

        self.stop_btn = DangerButton(inp_row, "Stop", self._stop_all, padx=10, pady=5, size=9)
        self.stop_btn.pack(side="left")

        # Footer reply / hint line
        self.status_lbl = tk.Label(
            card,
            text="Listening for voice or write a task and press Enter (Esc to close)",
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(8),
            anchor="w",
            wraplength=px(640, win),
            justify="left",
        )
        self.status_lbl.pack(fill="x", pady=(px(8, win), 0))
        bind_responsive_wrap(self.status_lbl, card, margin_px=36, min_wrap=220)
        win.bind("<Escape>", lambda _e: self.close(), add="+")

        win.withdraw()
        apply_dwm_chrome(win, dark=p.is_dark)

    def is_open(self) -> bool:
        try:
            return self.win is not None and self.win.winfo_exists() and str(self.win.state()) != "withdrawn"
        except Exception:
            return False

    def open_bar(self, *, trigger_voice: bool = True) -> None:
        self._ensure_built()
        assert self.win is not None
        wl, wt, wr, wb = get_monitor_work_area(self.root)
        work_w = max(480, wr - wl)
        work_h = max(360, wb - wt)
        w = min(px(700, self.win), max(px(420, self.win), work_w - px(32, self.win)))
        h = min(max(px(148, self.win), int(self.win.winfo_reqheight() or 0)), work_h - px(32, self.win))
        x = wl + max(12, (work_w - w) // 2)
        y = wt + max(24, int(work_h * 0.16))
        self.win.geometry(f"{w}x{h}+{x}+{y}")
        self.win.deiconify()
        self.win.lift()
        try:
            self.win.focus_force()
            self.prompt_entry.focus_set()
            self.prompt_entry.selection_range(0, "end")
        except Exception:
            pass
        self.refresh()

        if trigger_voice and hasattr(self.ctrl, "trigger_push_to_talk"):
            vst = self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}
            if str((vst or {}).get("state") or "") != "capturing":
                def _on_ptt_done(res: Any) -> None:
                    if isinstance(res, dict) and res.get("error"):
                        if self.status_lbl.winfo_exists():
                            self.status_lbl.configure(text=f"Mic: {res['error']}")
                    else:
                        self.refresh()

                run_bg(self.root, lambda: self.ctrl.trigger_push_to_talk(), on_done=_on_ptt_done, name="quick-bar-ptt")

    def close(self) -> None:
        if hasattr(self.ctrl, "cancel_voice_capture"):
            vst = self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}
            if str((vst or {}).get("state") or "") == "capturing":
                try:
                    self.ctrl.cancel_voice_capture()
                except Exception:
                    pass
        if self.win is not None and self.win.winfo_exists():
            try:
                self.win.withdraw()
            except Exception:
                pass

    def _open_full(self) -> None:
        self.close()
        if self.on_open_full is not None:
            self.on_open_full()

    def _enable_switch(self) -> None:
        if hasattr(self.ctrl, "set_assistant_enabled"):
            self.ctrl.set_assistant_enabled(True, 60)
            ui_call(self.root, self.refresh, delay_ms=100)

    def _grant_ai_control(self) -> None:
        if hasattr(self.ctrl, "grant_ai_control"):
            if self.ctrl.grant_ai_control():
                if self.on_toast:
                    self.on_toast("AI Control granted for paired phone", "good")
                ui_call(self.root, self.refresh, delay_ms=80)
                return
        self._open_full()

    def _toggle_mic(self) -> None:
        if not hasattr(self.ctrl, "trigger_push_to_talk"):
            return

        def _on_mic_done(res: Any) -> None:
            if isinstance(res, dict) and res.get("error") and self.on_toast:
                self.on_toast(str(res["error"]), "warn")
            self.refresh()

        run_bg(self.root, lambda: self.ctrl.trigger_push_to_talk(), on_done=_on_mic_done, name="quick-bar-mic")

    def _stop_all(self) -> None:
        if hasattr(self.ctrl, "cancel_voice_capture"):
            self.ctrl.cancel_voice_capture()
        if hasattr(self.ctrl, "stop_assistant"):
            self.ctrl.stop_assistant()
        ui_call(self.root, self.refresh, delay_ms=100)

    def _submit_text(self) -> None:
        txt = self.prompt_var.get().strip()
        if not txt:
            vst = self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}
            if str((vst or {}).get("state") or "") == "capturing" and hasattr(self.ctrl, "trigger_push_to_talk"):
                self._toggle_mic()
            return
        if hasattr(self.ctrl, "cancel_voice_capture"):
            self.ctrl.cancel_voice_capture()
        if not hasattr(self.ctrl, "run_assistant_task"):
            return
        res = self.ctrl.run_assistant_task(
            txt,
            target=self.target_var.get().strip() or "pc",
            mode=(self.mode_var.get().strip() or "background"),
            scope="private",
        )
        if isinstance(res, dict) and res.get("error"):
            self.status_lbl.configure(text=str(res["error"]))
            if self.on_toast:
                self.on_toast(str(res["error"]), "warn")
        else:
            self.prompt_var.set("")
            self.status_lbl.configure(text=f"Running: {txt[:110]}")
        ui_call(self.root, self.refresh, delay_ms=120)

    def refresh(self) -> None:
        if self.win is None or not self.win.winfo_exists():
            return
        if not hasattr(self.ctrl, "get_assistant_snapshot"):
            return
        try:
            snap = self.ctrl.get_assistant_snapshot() or {}
        except Exception:
            return

        cfg_mode = str(snap.get("default_mode") or "").strip().lower()
        if cfg_mode in ("dry-run", "background", "drive", "guide"):
            self.mode_var.set(cfg_mode)
        sw = snap.get("master_switch") or {}
        enabled = bool(sw.get("enabled", False))
        rem = sw.get("remaining_s")
        if enabled:
            lbl = f"ON · {max(1, (int(rem) + 59) // 60)}m · Private" if rem is not None else "ON · Until turned off · Private"
            self.switch_badge.set_status(lbl, "good")
            self.enable_btn.pack_forget()
        else:
            self.switch_badge.set_status("Switch: OFF", "warn")
            if not self.enable_btn.winfo_manager():
                self.enable_btn.pack(side="left", padx=(0, 6), after=self.switch_badge)

        vst = snap.get("voice") or (self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}) or {}
        v_state = str(vst.get("state") or "idle")
        v_muted = bool(vst.get("muted", False))
        if v_muted:
            self.voice_badge.set_status("Muted", "warn")
        elif v_state in ("listening", "capturing", "thinking", "speaking"):
            self.voice_badge.set_status(v_state.title(), "info" if v_state != "listening" else "good")
        elif v_state == "error":
            self.voice_badge.set_status("Mic Error", "bad")
        else:
            self.voice_badge.set_status("Voice: Ready", "neutral")

        try:
            self.mic_btn.set_text("Send Voice" if v_state == "capturing" else "◎ Mic")
            self.mic_btn.set_variant("primary" if v_state == "capturing" else "secondary")
        except Exception:
            pass

        targets = list(snap.get("targets") or ["pc"])
        self.target_combo.configure(values=tuple(targets))
        if self.target_var.get() not in targets and targets:
            self.target_var.set(targets[0])

        latest = snap.get("latest_task") or {}
        summary = str(latest.get("summary") or snap.get("latest_say") or "").strip()
        mismatch = snap.get("ai_control_mismatch") or {}
        has_mismatch = bool(isinstance(mismatch, dict) and mismatch.get("mismatch"))
        if has_mismatch:
            if not self.grant_ai_btn.winfo_manager():
                self.grant_ai_btn.pack(side="left", padx=(0, 6))
        elif self.grant_ai_btn.winfo_manager():
            self.grant_ai_btn.pack_forget()

        if summary:
            self.status_lbl.configure(text=summary[:220])
        elif has_mismatch and mismatch.get("message"):
            self.status_lbl.configure(text=str(mismatch["message"])[:220])
        elif not enabled:
            self.status_lbl.configure(text="Assistant is OFF — click Enable (60m, private) to run PC commands.")
        elif v_state == "capturing":
            self.status_lbl.configure(text="Listening now... speak your command or type in the bar above.")
        else:
            self.status_lbl.configure(text="Speak now or type a task and press Enter (Esc to close)")

    def destroy(self) -> None:
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None
