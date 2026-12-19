"""Assistant page (prompt runner, voice wake/PTT, master switch + timer, confirmations, doctor, audit)."""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

from ui.components import (
    DangerButton,
    FluentButton,
    ModernCard,
    PrimaryButton,
    ScrollableFrame,
    SecondaryButton,
    StatusBadge,
    attach_placeholder,
    friendly_device_name,
)
from ui.theme import SPACE_MD, SPACE_SM, theme_mgr


class AssistantPage:
    """Obsidian Studio / Alabaster Paper assistant workspace inside the PC Agent shell."""

    def __init__(
        self,
        parent: tk.Frame,
        ctrl: Any,
        *,
        on_toast: Callable[[str, str], None],
        on_navigate: Callable[[str], None] | None = None,
    ) -> None:
        self.parent = parent
        self.ctrl = ctrl
        self.on_toast = on_toast
        self.on_navigate = on_navigate

        self._confirm_dlg: tk.Toplevel | None = None
        self._active_confirm_id: str | None = None
        self._confirm_deadline_sec: int = 0
        self._confirm_timer_id: str | None = None
        self._sw_countdown_id: str | None = None
        self._output_tab: str = "timeline"
        parent.bind("<Destroy>", self._on_destroy, add="+")

        p = theme_mgr.palette
        self.scroll = ScrollableFrame(parent, bg=p.BG)
        self.scroll.pack(fill="both", expand=True)
        self.body = self.scroll.inner

        # 1. Master Switch & Safety Budget Strip
        sw_card = ModernCard(self.body, bg=p.CARD, padx=16, pady=12)
        sw_card.pack(fill="x", padx=4, pady=(2, SPACE_SM))

        sw_top = tk.Frame(sw_card, bg=p.CARD)
        sw_top.pack(fill="x")
        tk.Label(
            sw_top,
            text="AI Control Switch",
            bg=p.CARD,
            fg=p.FG,
            font=theme_mgr.font(11, bold=True),
        ).pack(side="left")

        self.switch_pill = StatusBadge(sw_top, "OFF", tone="neutral")
        self.switch_pill.pack(side="left", padx=(10, 0))

        self.stop_btn = DangerButton(sw_top, "Stop All", self._stop_all, padx=14, pady=5, size=9)
        self.stop_btn.pack(side="right")

        sw_btns = tk.Frame(sw_card, bg=p.CARD)
        sw_btns.pack(fill="x", pady=(10, 0))
        self._sw_preset_btns: list[tuple[bool, int | None, SecondaryButton]] = []
        for en, mins, label in (
            (False, None, "Off"),
            (True, 15, "On · 15m"),
            (True, 60, "On · 1h"),
            (True, None, "On · Until turned off"),
        ):
            btn = SecondaryButton(sw_btns, label, lambda e=en, m=mins: self._set_switch(e, m), padx=11, pady=4, size=8)
            btn.pack(side="left", padx=(0, 6))
            self._sw_preset_btns.append((en, mins, btn))

        budget_wrap = tk.Frame(sw_btns, bg=p.CARD)
        budget_wrap.pack(side="right")
        self.budget_lbl = tk.Label(budget_wrap, text="Budget: 0 / 500", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8))
        self.budget_lbl.pack(side="left", padx=(0, 8))
        self._budget_bar = ttk.Progressbar(budget_wrap, orient="horizontal", mode="determinate", length=84, maximum=500)
        self._budget_bar.pack(side="left")

        # 2. Voice Studio Strip
        voice_card = ModernCard(self.body, bg=p.SURFACE, padx=16, pady=10)
        voice_card.pack(fill="x", padx=4, pady=(0, SPACE_SM))

        v_left = tk.Frame(voice_card, bg=p.SURFACE)
        v_left.pack(side="left", fill="x", expand=True)
        tk.Label(v_left, text="✦  Voice Studio", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(10, bold=True)).pack(side="left")
        self.voice_pill = StatusBadge(v_left, "Voice: Off", tone="neutral")
        self.voice_pill.pack(side="left", padx=(10, 8))
        self._voice_sub_lbl = tk.Label(
            v_left,
            text="Hey Onyx · Ctrl+Space · Kokoro-82M",
            bg=p.SURFACE,
            fg=p.SUBTLE,
            font=theme_mgr.font(8),
        )
        self._voice_sub_lbl.pack(side="left")

        v_right = tk.Frame(voice_card, bg=p.SURFACE)
        v_right.pack(side="right")
        self.train_wake_btn = SecondaryButton(
            v_right,
            "Train Wake",
            self._open_train_wake,
            padx=10,
            pady=5,
            size=8,
            tooltip="Set up wake word voiceprint (3 quick samples)",
        )
        self.train_wake_btn.pack(side="left", padx=(0, 6))
        self.wake_btn = SecondaryButton(v_right, "Wake: Off", self._toggle_voice, padx=11, pady=5, size=8)
        self.wake_btn.pack(side="left", padx=(0, 6))
        self.mute_btn = SecondaryButton(v_right, "Mute", self._toggle_mute, padx=11, pady=5, size=8)
        self.mute_btn.pack(side="left", padx=(0, 6))
        self.ptt_btn = PrimaryButton(v_right, "◎ Talk Now", self._trigger_ptt, padx=13, pady=5, size=8)
        self.ptt_btn.pack(side="left")

        # 3. Command Composer Card
        run_card = ModernCard(self.body, bg=p.CARD, padx=16, pady=14)
        run_card.pack(fill="x", padx=4, pady=(0, SPACE_SM))

        opt_row = tk.Frame(run_card, bg=p.CARD)
        opt_row.pack(fill="x", pady=(0, 10))

        tk.Label(opt_row, text="Target", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
        self.target_var = tk.StringVar(value="pc")
        self.target_combo = ttk.Combobox(opt_row, textvariable=self.target_var, values=("pc", "phone"), width=11, state="readonly")
        self.target_combo.pack(side="left", padx=(6, 14))

        tk.Label(opt_row, text="Mode", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
        self.mode_var = tk.StringVar(value="dry-run")
        self.mode_combo = ttk.Combobox(
            opt_row, textvariable=self.mode_var, values=("dry-run", "background", "drive", "guide"), width=12, state="readonly"
        )
        self.mode_combo.pack(side="left", padx=(6, 14))

        tk.Label(opt_row, text="Scope", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
        self.scope_var = tk.StringVar(value="private")
        self._last_scope = "private"
        self.scope_combo = ttk.Combobox(opt_row, textvariable=self.scope_var, values=("private", "full"), width=9, state="readonly")
        self.scope_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_scope_selected())
        self.scope_combo.pack(side="left", padx=(6, 0))

        inp_row = tk.Frame(run_card, bg=p.CARD)
        inp_row.pack(fill="x")
        self.prompt_var = tk.StringVar()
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
            font=theme_mgr.font(10),
        )
        self.prompt_entry.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=6)
        self._get_prompt_text = attach_placeholder(
            self.prompt_entry,
            "Ask anything… e.g. open Notepad, check RAM, text Mom",
            var=self.prompt_var,
        )
        self.prompt_entry.bind("<Return>", lambda _e: self._submit_prompt())

        self.run_btn = PrimaryButton(
            inp_row, "Run Task", self._submit_prompt, padx=16, pady=6, size=9, tooltip="Run task (Enter)"
        )
        self.run_btn.pack(side="right")

        chips_row = tk.Frame(run_card, bg=p.CARD)
        chips_row.pack(fill="x", pady=(10, 0))
        tk.Label(chips_row, text="Suggestions:", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left", padx=(0, 8))
        for chip_txt in ("Battery & charging status", "Check CPU & RAM usage", "Open Notepad"):
            chip_btn = FluentButton(
                chips_row,
                chip_txt,
                lambda c=chip_txt: self._use_quick_prompt(c),
                variant="secondary",
                padx=10,
                pady=3,
                size=8,
                tooltip=f"Fill prompt: {chip_txt}",
            )
            chip_btn.configure(highlightbackground=p.ACCENT_SOFT if p.is_dark else p.BORDER_STRONG)
            chip_btn.pack(side="left", padx=(0, 6))

        self._run_hint_lbl = tk.Label(
            run_card,
            text="Dry-run previews actions · R2/R3 steps ask before executing · Windows blocks non-elevated hooks on UAC prompts.",
            bg=p.CARD,
            fg=p.SUBTLE,
            font=theme_mgr.font(8),
            anchor="w",
            wraplength=760,
            justify="left",
        )
        self._run_hint_lbl.pack(fill="x", pady=(8, 0))

        # 3b. AI Control mismatch banner (Master Switch ON while connected/paired phone lacks ai_control)
        self._perm_warn_banner = ModernCard(self.body, bg=p.WARN_BG, border=p.WARN, padx=16, pady=9)
        self._mismatch_device_ids: list[str] = []
        # Pack right-side action buttons before expanding label so buttons never clip or overlap text
        self._grant_ai_btn = PrimaryButton(
            self._perm_warn_banner,
            "Grant AI Control",
            self._grant_mismatch_ai_control,
            padx=10,
            pady=4,
            size=8,
        )
        self._grant_ai_btn.pack(side="right", padx=(6, 0))
        SecondaryButton(
            self._perm_warn_banner,
            "Open Devices →",
            lambda: self.on_navigate("devices") if self.on_navigate else None,
            padx=10,
            pady=4,
            size=8,
            tooltip="Open Devices page to grant AI Control",
        ).pack(side="right")
        self._perm_warn_lbl = tk.Label(
            self._perm_warn_banner,
            text="AI Control is not granted for your phone — enable it in Devices.",
            bg=p.WARN_BG,
            fg=p.FG,
            font=theme_mgr.font(9, bold=True),
            anchor="w",
            wraplength=360,
            justify="left",
        )
        self._perm_warn_lbl.pack(side="left", fill="x", expand=True, padx=(0, 8))

        # 4. Inline Confirmation Banner (packed above output card when active)
        self.confirm_banner = ModernCard(self.body, bg=p.WARN_BG, border=p.WARN, padx=16, pady=10)
        self._confirm_banner_lbl = tk.Label(
            self.confirm_banner,
            text="",
            bg=p.WARN_BG,
            fg=p.FG,
            font=theme_mgr.font(9, bold=True),
            anchor="w",
            wraplength=540,
            justify="left",
        )
        self._confirm_banner_lbl.pack(side="left", fill="x", expand=True)
        DangerButton(self.confirm_banner, "Deny", lambda: self._answer_confirm(False), padx=12, pady=4, size=8).pack(side="right", padx=(6, 0))
        PrimaryButton(self.confirm_banner, "Approve", lambda: self._answer_confirm(True), padx=12, pady=4, size=8).pack(side="right")

        # 5. Tabbed Live Timeline & Diagnostics Workspace
        self._out_card = ModernCard(self.body, bg=p.CARD, padx=16, pady=14)
        self._out_card.pack(fill="x", padx=4, pady=(0, SPACE_MD))

        out_hdr = tk.Frame(self._out_card, bg=p.CARD)
        out_hdr.pack(fill="x", pady=(0, 10))

        self._tab_timeline_btn = FluentButton(
            out_hdr, "Live Timeline", lambda: self._select_output_tab("timeline"), variant="primary", padx=12, pady=4, size=8
        )
        self._tab_timeline_btn.pack(side="left", padx=(0, 6))
        self._tab_diag_btn = FluentButton(
            out_hdr, "Diagnostics & Audit", lambda: self._select_output_tab("diag"), variant="secondary", padx=12, pady=4, size=8
        )
        self._tab_diag_btn.pack(side="left")

        self.task_pill = StatusBadge(out_hdr, "Idle", tone="neutral")
        self.task_pill.pack(side="right")

        # Timeline panel
        self._tl_panel = tk.Frame(self._out_card, bg=p.CARD)
        self.say_lbl = tk.Label(
            self._tl_panel,
            text="No tasks yet — run one above.",
            bg=p.SURFACE_ALT,
            fg=p.MUTED,
            font=theme_mgr.font(9),
            anchor="w",
            padx=12,
            pady=8,
            wraplength=740,
            justify="left",
            highlightthickness=1,
            highlightbackground=p.BORDER,
        )
        self.say_lbl.pack(fill="x", pady=(0, 8))

        self.steps_box = tk.Text(
            self._tl_panel,
            height=9,
            bg=p.SURFACE_ALT,
            fg=p.MUTED,
            relief="flat",
            highlightthickness=1,
            highlightbackground=p.BORDER,
            font=theme_mgr.font(8, mono=True),
            padx=10,
            pady=8,
            state="disabled",
            wrap="word",
        )
        self.steps_box.pack(fill="x")
        self._set_text(self.steps_box, "No tasks yet — run one above to inspect planning and execution steps.")

        # Diagnostics & Audit panel
        self._diag_panel = tk.Frame(self._out_card, bg=p.CARD)
        diag_bar = tk.Frame(self._diag_panel, bg=p.CARD)
        diag_bar.pack(fill="x", pady=(0, 8))
        tk.Label(diag_bar, text="Health check, Gemini models & action audit", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8)).pack(side="left")
        SecondaryButton(diag_bar, "Refresh Audit", self._refresh_audit, padx=10, pady=3, size=8).pack(side="right", padx=(6, 0))
        SecondaryButton(diag_bar, "Auto-Pick Models", lambda: self._run_doctor(pick=True), padx=10, pady=3, size=8).pack(side="right", padx=(6, 0))
        SecondaryButton(diag_bar, "Run Doctor", lambda: self._run_doctor(pick=False), padx=10, pady=3, size=8).pack(side="right")

        self.diag_box = tk.Text(
            self._diag_panel,
            height=10,
            bg=p.SURFACE_ALT,
            fg=p.FG,
            relief="flat",
            highlightthickness=1,
            highlightbackground=p.BORDER,
            font=theme_mgr.font(8, mono=True),
            padx=10,
            pady=8,
            state="disabled",
            wrap="word",
        )
        self.diag_box.pack(fill="x")
        self._set_text(self.diag_box, "No diagnostics run yet — click Run Doctor, Auto-Pick Models, or Refresh Audit.")

        self._select_output_tab("timeline")
        self.scroll.canvas.bind("<Configure>", lambda e: self._relayout(e.width), add="+")
        self.refresh()

    def _relayout(self, width: int) -> None:
        w = max(320, int(width or 0))
        self._run_hint_lbl.configure(wraplength=max(220, w - 56))
        self._perm_warn_lbl.configure(wraplength=max(160, w - 340))
        self._confirm_banner_lbl.configure(wraplength=max(180, w - 220))
        self.say_lbl.configure(wraplength=max(220, w - 72))

    def _select_output_tab(self, tab: str) -> None:
        self._output_tab = tab
        if tab == "diag":
            self._tl_panel.pack_forget()
            self._diag_panel.pack(fill="x")
            self._tab_timeline_btn.set_variant("secondary")
            self._tab_diag_btn.set_variant("primary")
        else:
            self._diag_panel.pack_forget()
            self._tl_panel.pack(fill="x")
            self._tab_timeline_btn.set_variant("primary")
            self._tab_diag_btn.set_variant("secondary")

    def _use_quick_prompt(self, text: str) -> None:
        self.prompt_entry._ph_active = False  # type: ignore[attr-defined]
        self.prompt_entry.configure(fg=theme_mgr.palette.FG)
        self.prompt_var.set(text)
        try:
            self.prompt_entry.focus_set()
            self.prompt_entry.icursor("end")
        except Exception:
            pass

    def filter_output(self, query: str) -> None:
        q = (query or "").strip().lower()
        box = self.diag_box if self._output_tab == "diag" else self.steps_box
        box.tag_remove("search_hit", "1.0", "end")
        if not q:
            return
        box.tag_configure("search_hit", background=theme_mgr.palette.ACCENT_SOFT, foreground=theme_mgr.palette.FG)
        idx = "1.0"
        while True:
            pos = box.search(q, idx, nocase=True, stopindex="end")
            if not pos:
                break
            end = f"{pos}+{len(q)}c"
            box.tag_add("search_hit", pos, end)
            idx = end

    def _set_text(self, box: tk.Text, content: str) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", content)
        box.configure(state="disabled")

    def _ensure_pc_disclosure(self) -> bool:
        try:
            from assistant.config import load_config, save_config
            cfg = load_config()
            if getattr(cfg.privacy, "disclosure_accepted", False):
                return True
            if not self.parent.winfo_viewable():
                return True
            ok = messagebox.askyesno(
                "AI Assistant Privacy Disclosure",
                "• Wake-word detection runs locally on your PC — no audio is uploaded until wake or Push-to-Talk.\n"
                "• Voice clips, prompt text, and requested screen elements/frames are sent directly to Google Gemini using your own API key.\n"
                "• Password fields and OTP codes are redacted locally, and Esc twice or Stop halts any action.\n\n"
                "Accept and continue?",
            )
            if ok:
                cfg.privacy.disclosure_accepted = True
                save_config(cfg)
                return True
            return False
        except Exception:
            return True

    def _on_scope_selected(self) -> None:
        chosen = self.scope_var.get().strip() or "private"
        if chosen == "full" and self._last_scope != "full" and self.parent.winfo_viewable():
            ok = messagebox.askyesno(
                "Expand Privacy Scope to Full Screen?",
                "Full Screen allows the Assistant to inspect windows across your entire screen instead of binding to a single app.\n\nSwitch to Full Screen scope?",
            )
            if not ok:
                self.scope_var.set(self._last_scope)
                return
        self._last_scope = chosen

    def _grant_mismatch_ai_control(self) -> None:
        if hasattr(self.ctrl, "grant_ai_control"):
            ok = bool(self.ctrl.grant_ai_control(self._mismatch_device_ids[0] if self._mismatch_device_ids else None))
            if ok:
                self.on_toast("AI Control granted for paired phone", "good")
                self._safe_after_refresh(80)
                return
        if hasattr(self.ctrl, "set_device_perms") and self._mismatch_device_ids:
            for did in self._mismatch_device_ids:
                self.ctrl.set_device_perms(did, {"ai_control": True})
            self.on_toast("AI Control granted for paired phone", "good")
            self._safe_after_refresh(80)
            return
        if self.on_navigate:
            self.on_navigate("devices")

    def _set_switch(self, enabled: bool, minutes: int | None) -> None:
        if not hasattr(self.ctrl, "set_assistant_enabled"):
            self.on_toast("Assistant hub unavailable in preview mode", "warn")
            return
        if enabled and not self._ensure_pc_disclosure():
            return
        self.ctrl.set_assistant_enabled(enabled, minutes)
        scope = (self.scope_var.get().strip() or "private") if hasattr(self, "scope_var") else "private"
        timer_txt = f"{minutes}m" if (enabled and minutes) else ("until turned off" if enabled else "")
        detail_txt = f" ({timer_txt}, scope={scope})" if timer_txt else ""
        self.on_toast(
            f"AI Control {'enabled' if enabled else 'disabled'}{detail_txt}",
            "good" if enabled else "muted",
        )
        self._safe_after_refresh(120)

    def _stop_all(self) -> None:
        if hasattr(self.ctrl, "stop_assistant"):
            self.ctrl.stop_assistant()
        self.on_toast("Stop signal sent to assistant", "warn")
        self._safe_after_refresh(120)

    def _open_train_wake(self) -> None:
        if not hasattr(self.ctrl, "train_wake_sample"):
            self.on_toast("Voice training unavailable in preview mode", "warn")
            return
        p = theme_mgr.palette
        wcfg = self.ctrl.get_wake_settings() if hasattr(self.ctrl, "get_wake_settings") else {}
        cur_phrase = str((wcfg or {}).get("wake_phrase") or "hey onyx").strip() or "hey onyx"
        cur_sens = float((wcfg or {}).get("wake_sensitivity", 0.5))
        cur_dev = str((wcfg or {}).get("input_device") or "")

        dlg = tk.Toplevel(self.parent)
        dlg.title("Hands-Free Voice Setup")
        dlg.configure(bg=p.SURFACE)
        dlg.minsize(430, 360)
        dlg.resizable(True, True)
        dlg.transient(self.parent.winfo_toplevel())

        tk.Label(
            dlg,
            text="Set Up Hands-Free Wake Word",
            bg=p.SURFACE,
            fg=p.FG,
            font=theme_mgr.font(12, bold=True),
        ).pack(anchor="w", padx=18, pady=(16, 4))

        # 1. Microphone Picker + Level Meter
        mic_row = tk.Frame(dlg, bg=p.SURFACE)
        mic_row.pack(fill="x", padx=18, pady=(4, 6))
        tk.Label(mic_row, text="Microphone", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=12, anchor="w").pack(side="left")
        mics = self.ctrl.list_audio_inputs() if hasattr(self.ctrl, "list_audio_inputs") else []
        mic_choices = ["System Default"] + [f"{m.get('index')}: {m.get('name')}" for m in mics]
        mic_var = tk.StringVar(value="System Default")
        if cur_dev:
            for ch in mic_choices[1:]:
                if cur_dev.lower() in ch.lower():
                    mic_var.set(ch)
                    break
        mic_combo = ttk.Combobox(mic_row, textvariable=mic_var, values=tuple(mic_choices), state="readonly")
        mic_combo.pack(side="left", fill="x", expand=True)

        lvl_row = tk.Frame(dlg, bg=p.SURFACE)
        lvl_row.pack(fill="x", padx=18, pady=(0, 8))
        tk.Label(lvl_row, text="Mic Level", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=12, anchor="w").pack(side="left")
        lvl_bar = ttk.Progressbar(lvl_row, mode="determinate", maximum=100, value=0)
        lvl_bar.pack(side="left", fill="x", expand=True, padx=(0, 8))

        def _selected_dev() -> str:
            val = mic_var.get()
            if val == "System Default":
                return ""
            return val.split(":", 1)[0].strip()

        def _test_mic_level() -> None:
            if not hasattr(self.ctrl, "probe_mic_level"):
                return
            def _probe():
                lvl = float(self.ctrl.probe_mic_level(0.14, _selected_dev()) or 0.0)
                if dlg.winfo_exists():
                    dlg.after(0, lambda v=int(round(lvl * 100)): lvl_bar.configure(value=v))
            threading.Thread(target=_probe, daemon=True, name="mic-level-probe").start()

        SecondaryButton(lvl_row, "Test Mic", _test_mic_level, padx=8, pady=3, size=8).pack(side="right")

        # 2. Wake Phrase + Sensitivity
        phr_row = tk.Frame(dlg, bg=p.SURFACE)
        phr_row.pack(fill="x", padx=18, pady=(0, 6))
        tk.Label(phr_row, text="Wake Phrase", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=12, anchor="w").pack(side="left")
        phrase_var = tk.StringVar(value=cur_phrase)
        phrase_entry = tk.Entry(phr_row, textvariable=phrase_var, bg=p.SURFACE_ALT, fg=p.FG, insertbackground=p.FG, font=theme_mgr.font(9))
        phrase_entry.pack(side="left", fill="x", expand=True)

        sens_row = tk.Frame(dlg, bg=p.SURFACE)
        sens_row.pack(fill="x", padx=18, pady=(0, 8))
        tk.Label(sens_row, text="Sensitivity", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=12, anchor="w").pack(side="left")
        sens_var = tk.DoubleVar(value=cur_sens)
        sens_scale = tk.Scale(
            sens_row,
            from_=0.10,
            to=0.95,
            resolution=0.05,
            orient="horizontal",
            variable=sens_var,
            bg=p.SURFACE,
            fg=p.FG,
            highlightthickness=0,
            troughcolor=p.SURFACE_ALT,
        )
        sens_scale.pack(side="left", fill="x", expand=True)

        # 3. Enrollment Status & Progress
        existing = int(self.ctrl.get_wake_training_count()) if hasattr(self.ctrl, "get_wake_training_count") else 0
        info_lbl = tk.Label(
            dlg,
            text=(
                f"Enroll 3 voice samples for your phrase (current samples: {existing}), "
                f"or save your mic & sensitivity and turn on hands-free below."
            ),
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(9),
            justify="left",
            wraplength=theme_mgr.scaled_px(390, dlg),
        )
        info_lbl.pack(anchor="w", padx=18, pady=(0, 8))
        prog_lbl = tk.Label(dlg, text="Ready to enroll or enable hands-free.", bg=p.SURFACE, fg=p.ACCENT, font=theme_mgr.font(9, bold=True))
        prog_lbl.pack(anchor="w", padx=18, pady=(0, 12))

        bar = tk.Frame(dlg, bg=p.SURFACE)
        bar.pack(fill="x", padx=18, pady=(0, 14))

        def _reset() -> None:
            if hasattr(self.ctrl, "clear_wake_training"):
                self.ctrl.clear_wake_training()
            prog_lbl.configure(text="Cleared saved voiceprints (0/3).", fg=p.MUTED)

        def _enroll() -> None:
            enroll_btn.configure(state="disabled")
            target_phrase = phrase_var.get().strip() or cur_phrase

            def _worker() -> None:
                done_cnt = 0
                for step_i in range(1, 4):
                    if not dlg.winfo_exists():
                        return
                    dlg.after(0, lambda i=step_i, tp=target_phrase: prog_lbl.configure(text=f"Listening ({i}/3)... Say \"{tp}\"", fg=p.GOOD))
                    try:
                        res = self.ctrl.train_wake_sample(1.4, _selected_dev())
                    except TypeError:
                        res = self.ctrl.train_wake_sample(1.4)
                    if res.get("ok"):
                        done_cnt = int(res.get("count", step_i))
                    else:
                        msg = str(res.get("error") or "No clear speech detected — try again.")
                        dlg.after(0, lambda m=msg: (prog_lbl.configure(text=m, fg=p.WARN), enroll_btn.configure(state="normal")))
                        return
                dlg.after(0, lambda c=done_cnt, tp=target_phrase: (
                    prog_lbl.configure(text=f"All set! {c} voice samples enrolled locally.", fg=p.GOOD),
                    enroll_btn.configure(state="normal", text="Re-train"),
                    self.on_toast(f"'{tp}' voice training complete!", "good"),
                ))

            threading.Thread(target=_worker, daemon=True, name="train-wake").start()

        def _turn_on_hands_free() -> None:
            if not self._ensure_pc_disclosure():
                return
            if hasattr(self.ctrl, "enable_hands_free"):
                res = self.ctrl.enable_hands_free(
                    60,
                    input_device=_selected_dev(),
                    wake_phrase=phrase_var.get().strip() or "hey onyx",
                    wake_sensitivity=float(sens_var.get()),
                )
            else:
                if hasattr(self.ctrl, "set_assistant_enabled"):
                    self.ctrl.set_assistant_enabled(True, 60)
                res = self.ctrl.set_voice_listening(True) if hasattr(self.ctrl, "set_voice_listening") else {"ok": True}
            if isinstance(res, dict) and res.get("error"):
                prog_lbl.configure(text=str(res["error"]), fg=p.WARN)
                self.on_toast(str(res["error"]), "warn")
            else:
                self.on_toast("Hands-free assistant enabled (60m)", "good")
                self._safe_after_refresh(120)
                dlg.destroy()

        enroll_btn = SecondaryButton(bar, "Enroll (3×)", _enroll, padx=12, pady=6, size=9)
        enroll_btn.pack(side="left", padx=(0, 6))
        SecondaryButton(bar, "Reset", _reset, padx=10, pady=6, size=9).pack(side="left", padx=(0, 6))
        PrimaryButton(bar, "Turn On Hands-Free", _turn_on_hands_free, padx=12, pady=6, size=9).pack(side="left")
        SecondaryButton(bar, "Done", dlg.destroy, padx=10, pady=6, size=9).pack(side="right")

        dlg._onboarding_widgets = {
            "mic_combo": mic_combo,
            "level_bar": lvl_bar,
            "phrase_entry": phrase_entry,
            "sens_scale": sens_scale,
            "enroll_btn": enroll_btn,
        }

    def _toggle_voice(self) -> None:
        if not hasattr(self.ctrl, "set_voice_listening"):
            self.on_toast("Voice control unavailable in preview mode", "warn")
            return
        cur = self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}
        target = not bool((cur or {}).get("listening", False))

        def _work() -> None:
            res = self.ctrl.set_voice_listening(target)

            def _done() -> None:
                if not self.parent.winfo_exists():
                    return
                if isinstance(res, dict) and res.get("error"):
                    self.on_toast(str(res["error"]), "warn")
                else:
                    self.on_toast(f"Voice wake {'listening' if target else 'stopped'}", "good" if target else "muted")
                self.refresh()

            try:
                if self.parent.winfo_exists():
                    self.parent.after(0, _done)
            except Exception:
                pass

        threading.Thread(target=_work, daemon=True, name="ui-voice-toggle").start()

    def _toggle_mute(self) -> None:
        if not hasattr(self.ctrl, "set_voice_muted"):
            return
        cur = self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}
        target = not bool((cur or {}).get("muted", False))
        self.ctrl.set_voice_muted(target)
        self.on_toast("Microphone muted" if target else "Microphone unmuted", "muted" if target else "good")
        self._safe_after_refresh(100)

    def _trigger_ptt(self) -> None:
        if not hasattr(self.ctrl, "trigger_push_to_talk"):
            self.on_toast("Push-to-talk unavailable in preview mode", "warn")
            return

        def _work() -> None:
            res = self.ctrl.trigger_push_to_talk()

            def _done() -> None:
                if not self.parent.winfo_exists():
                    return
                if isinstance(res, dict) and res.get("error"):
                    self.on_toast(str(res["error"]), "warn")
                self.refresh()

            try:
                if self.parent.winfo_exists():
                    self.parent.after(0, _done)
            except Exception:
                pass

        threading.Thread(target=_work, daemon=True, name="ui-ptt-trigger").start()

    def _submit_prompt(self) -> None:
        txt = self._get_prompt_text()
        if not txt:
            return
        if not hasattr(self.ctrl, "run_assistant_task"):
            self.on_toast("Assistant hub unavailable", "warn")
            return
        self._select_output_tab("timeline")
        res = self.ctrl.run_assistant_task(
            txt,
            target=self.target_var.get().strip(),
            mode=self.mode_var.get().strip() or "dry-run",
            scope=self.scope_var.get().strip() or "private",
        )
        if isinstance(res, dict) and res.get("error"):
            self.on_toast(str(res["error"]), "warn")
        else:
            self.prompt_var.set("")
            self.prompt_entry._ph_active = False  # type: ignore[attr-defined]
        self._safe_after_refresh(120)

    def _answer_confirm(self, approve: bool) -> None:
        cid = self._active_confirm_id
        if cid and hasattr(self.ctrl, "reply_assistant_confirm"):
            self.ctrl.reply_assistant_confirm(cid, approve)
        self._close_confirm_popup()
        self._safe_after_refresh(120)

    def _close_confirm_popup(self) -> None:
        if self._confirm_timer_id:
            try:
                self.parent.after_cancel(self._confirm_timer_id)
            except Exception:
                pass
            self._confirm_timer_id = None
        self._active_confirm_id = None
        self.confirm_banner.pack_forget()
        if self._confirm_dlg is not None:
            try:
                self._confirm_dlg.destroy()
            except Exception:
                pass
            self._confirm_dlg = None

    def show_confirmation(self, confirm_data: dict[str, Any]) -> None:
        cid = str(confirm_data.get("confirm_id") or "")
        if not cid or cid == self._active_confirm_id:
            return
        self._close_confirm_popup()
        self._active_confirm_id = cid
        summary = str(confirm_data.get("summary") or "Confirm assistant action?")
        risk = str(confirm_data.get("risk") or "R2")
        node = str(confirm_data.get("node") or "pc")
        self._confirm_deadline_sec = max(1, int(confirm_data.get("countdown_s") or 30))

        self._confirm_banner_lbl.configure(text=f"[{risk} · {node}] {summary} ({self._confirm_deadline_sec}s)")
        self.confirm_banner.pack(fill="x", padx=4, pady=(0, SPACE_SM), before=self._out_card)

        try:
            p = theme_mgr.palette
            dlg = tk.Toplevel(self.parent)
            dlg.title(f"Confirm Action ({risk})")
            dlg.configure(bg=p.SURFACE)
            dlg.attributes("-topmost", True)
            dlg.minsize(360, 170)
            dlg.resizable(True, True)
            dlg.protocol("WM_DELETE_WINDOW", lambda: self._answer_confirm(False))
            self._confirm_dlg = dlg

            tk.Label(dlg, text=f"Target: {node}  ·  Risk: {risk}", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(
                anchor="w", padx=18, pady=(14, 4)
            )
            tk.Label(dlg, text=summary, bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(10, bold=True), wraplength=380, justify="left").pack(
                anchor="w", padx=18, pady=(0, 10)
            )
            cnt_lbl = tk.Label(dlg, text=f"Auto-deny in {self._confirm_deadline_sec}s", bg=p.SURFACE, fg=p.WARN, font=theme_mgr.font(8))
            cnt_lbl.pack(anchor="w", padx=18, pady=(0, 12))

            btns = tk.Frame(dlg, bg=p.SURFACE)
            btns.pack(fill="x", padx=18, pady=(0, 16))
            DangerButton(btns, "Deny", lambda: self._answer_confirm(False), padx=14, pady=6, size=9).pack(side="right", padx=(8, 0))
            PrimaryButton(btns, "Approve", lambda: self._answer_confirm(True), padx=14, pady=6, size=9).pack(side="right")

            def _tick() -> None:
                if self._active_confirm_id != cid:
                    return
                self._confirm_deadline_sec -= 1
                if self._confirm_deadline_sec <= 0:
                    self._answer_confirm(False)
                    return
                self._confirm_banner_lbl.configure(text=f"[{risk} · {node}] {summary} ({self._confirm_deadline_sec}s)")
                if self._confirm_dlg is not None and cnt_lbl.winfo_exists():
                    cnt_lbl.configure(text=f"Auto-deny in {self._confirm_deadline_sec}s")
                self._confirm_timer_id = self.parent.after(1000, _tick)

            self._confirm_timer_id = self.parent.after(1000, _tick)
        except Exception:
            pass

    def _run_doctor(self, *, pick: bool) -> None:
        self._select_output_tab("diag")
        if not hasattr(self.ctrl, "run_assistant_doctor"):
            self._set_text(self.diag_box, "Doctor unavailable outside live agent controller.")
            return
        self._set_text(self.diag_box, "Running assistant doctor...")

        def _worker() -> None:
            try:
                text = self.ctrl.run_assistant_doctor(pick=pick)
            except Exception as exc:
                text = f"Doctor failed: {exc}"
            try:
                self.parent.after(0, lambda t=text: self._set_text(self.diag_box, t))
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_audit(self) -> None:
        self._select_output_tab("diag")
        if not hasattr(self.ctrl, "get_assistant_audit"):
            self._set_text(self.diag_box, "Audit viewer unavailable outside live agent controller.")
            return
        rows = self.ctrl.get_assistant_audit(40) or []
        if not rows:
            self._set_text(self.diag_box, "No assistant audit entries recorded yet.")
            return
        lines = [
            f"{r.get('ts', '')[11:19]} [{r.get('event', '')}] ({r.get('decision', '-')}/{r.get('risk', '-')}) {r.get('summary', '')}"
            for r in reversed(rows)
        ]
        self._set_text(self.diag_box, "\n".join(lines))

    def _on_destroy(self, event=None) -> None:
        if event is not None and event.widget is not self.parent:
            return
        for aid_attr in ("_sw_countdown_id", "_confirm_timer_id"):
            aid = getattr(self, aid_attr, None)
            if aid:
                try:
                    self.parent.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, aid_attr, None)

    def _safe_after_refresh(self, delay_ms: int = 120) -> None:
        try:
            if self.parent.winfo_exists():
                self.parent.after(delay_ms, lambda: self.parent.winfo_exists() and self.refresh())
        except Exception:
            pass

    def _schedule_switch_countdown(self, active: bool) -> None:
        if self._sw_countdown_id:
            try:
                self.parent.after_cancel(self._sw_countdown_id)
            except Exception:
                pass
            self._sw_countdown_id = None
        if active:
            try:
                if self.parent.winfo_exists():
                    self._sw_countdown_id = self.parent.after(1000, lambda: self.parent.winfo_exists() and self.refresh())
            except Exception:
                pass

    def refresh(self) -> None:
        try:
            if not self.parent.winfo_exists():
                return
        except Exception:
            return
        if not hasattr(self.ctrl, "get_assistant_snapshot"):
            return
        try:
            snap = self.ctrl.get_assistant_snapshot() or {}
        except Exception:
            return

        sw = snap.get("master_switch") or {}
        enabled = bool(sw.get("enabled", False))
        rem = sw.get("remaining_s")
        if enabled:
            if rem is not None:
                rem_i = max(0, int(rem))
                if rem_i >= 3600:
                    rem_txt = f"{rem_i // 3600}h {(rem_i % 3600) // 60:02d}m left"
                elif rem_i >= 60:
                    rem_txt = f"{rem_i // 60}m {rem_i % 60:02d}s left"
                else:
                    rem_txt = f"{rem_i}s left"
                label = f"ON · {rem_txt}"
                self._schedule_switch_countdown(True)
            else:
                label = "ON · Until turned off"
                self._schedule_switch_countdown(False)
            self.switch_pill.set_status(label, "good")
        else:
            self._schedule_switch_countdown(False)
            self.switch_pill.set_status("OFF", "neutral")

        for en, mins, btn in self._sw_preset_btns:
            is_cur = (not enabled and not en) or (enabled and en and ((mins is None and rem is None) or (mins is not None and rem is not None and mins == 15 and rem <= 900) or (mins is not None and rem is not None and mins == 60 and rem > 900)))
            btn.set_variant("primary" if is_cur else "secondary")

        budget = snap.get("budget") or {}
        reqs = int(budget.get("requests", 0) or 0)
        cap = max(1, int(budget.get("daily_request_budget", 500) or 500))
        toks = int(budget.get("total_tokens", 0) or 0)
        self.budget_lbl.configure(text=f"Budget: {reqs} / {cap} reqs · {toks} tok")
        try:
            self._budget_bar.configure(maximum=cap, value=min(cap, reqs))
        except Exception:
            pass

        vst = snap.get("voice") or (self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}) or {}
        wake_phrase = str(vst.get("wake_phrase") or "hey onyx").strip() or "hey onyx"
        disp_phrase = " ".join(w.capitalize() for w in wake_phrase.split())
        try:
            self._voice_sub_lbl.configure(text=f"{disp_phrase} · Ctrl+Space · Kokoro-82M")
        except Exception:
            pass
        v_listening = bool(vst.get("listening", False))
        v_muted = bool(vst.get("muted", False))
        v_state = str(vst.get("state") or "idle")
        v_unavail = bool(vst.get("wake_unavailable", False)) or v_state == "wake_unavailable"
        if v_muted:
            self.voice_pill.set_status("Muted", "warn")
        elif v_state in ("listening", "capturing", "thinking", "speaking"):
            tone = "info" if v_state in ("capturing", "thinking", "speaking") else "good"
            self.voice_pill.set_status(v_state.title(), tone)
        elif v_unavail:
            self.voice_pill.set_status("Wake Unavailable (PTT)", "warn")
        elif v_state == "error":
            self.voice_pill.set_status("Mic Error", "bad")
        else:
            self.voice_pill.set_status("Voice: Off", "neutral")
        try:
            self.wake_btn.set_text("Wake: On" if v_listening else "Wake: Off")
            self.wake_btn.set_variant("good" if v_listening else "secondary")
            self.mute_btn.set_text("Unmute" if v_muted else "Mute")
            self.mute_btn.set_variant("danger" if v_muted else "secondary")
            self.ptt_btn.set_text("Send Clip" if v_state == "capturing" else "◎ Talk Now")
        except Exception:
            pass

        targets = list(snap.get("targets") or ["pc"])
        self.target_combo.configure(values=tuple(targets))
        if self.target_var.get() not in targets and targets:
            self.target_var.set(targets[0])

        latest = snap.get("latest_task") or {}
        st = str(latest.get("state") or "idle")
        tone_map = {
            "done": "good",
            "planning": "info",
            "running": "info",
            "waiting_confirm": "warn",
            "stopped": "warn",
            "error": "bad",
        }
        self.task_pill.set_status(st.replace("_", " ").title(), tone_map.get(st, "neutral"))
        summary = str(latest.get("summary") or snap.get("latest_say") or "").strip()
        if summary:
            self.say_lbl.configure(text=summary, fg=theme_mgr.palette.FG)
        else:
            self.say_lbl.configure(text="No tasks yet — run one above.", fg=theme_mgr.palette.MUTED)
        steps = list(latest.get("steps") or [])
        self._set_text(
            self.steps_box,
            "\n".join(steps) if steps else "No tasks yet — run one above to inspect planning and execution steps.",
        )

        # Surface mismatch warning if Master Switch is ON or a phone is connected without AI Control permission
        mismatch_devices: list[dict] = []
        mm_snap = snap.get("ai_control_mismatch")
        if isinstance(mm_snap, dict) and mm_snap.get("mismatch"):
            mismatch_devices = list(mm_snap.get("devices") or [])
        elif hasattr(self.ctrl, "get_devices"):
            try:
                is_conn = False
                if hasattr(self.ctrl, "get_connection_details"):
                    is_conn = bool((self.ctrl.get_connection_details() or {}).get("connected"))
                if enabled or is_conn:
                    for dev in self.ctrl.get_devices() or []:
                        perms = dev.get("permissions") or {}
                        if not perms.get("ai_control", False):
                            fn, _ms = friendly_device_name(str(dev.get("name") or "Phone"))
                            mismatch_devices.append({"id": str(dev.get("id") or ""), "name": fn})
            except Exception:
                pass
        self._mismatch_device_ids = [str(d.get("id") or "") for d in mismatch_devices if d.get("id")]
        if mismatch_devices:
            who = ", ".join(str(d.get("name") or "Phone") for d in mismatch_devices[:2])
            self._perm_warn_lbl.configure(
                text=f"AI Control is OFF for {who} — phone commands will be denied until allowed."
            )
            if not self._perm_warn_banner.winfo_manager():
                self._perm_warn_banner.pack(fill="x", padx=4, pady=(0, SPACE_SM), before=self._out_card)
        elif self._perm_warn_banner.winfo_manager():
            self._perm_warn_banner.pack_forget()

        pending_cfm = snap.get("pending_confirm")
        if isinstance(pending_cfm, dict) and pending_cfm.get("confirm_id"):
            self.show_confirmation(pending_cfm)
        elif self._active_confirm_id is not None:
            self._close_confirm_popup()
