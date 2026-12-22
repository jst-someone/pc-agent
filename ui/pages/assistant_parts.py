"""Modular UI subcomponents and modal builders for the Assistant workspace."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from ui.components import (
    DangerButton,
    FluentButton,
    ModernCard,
    PrimaryButton,
    SecondaryButton,
    StatusBadge,
    attach_placeholder,
    bind_responsive_wrap,
    friendly_device_name,
)
from ui.theme import SPACE_MD, SPACE_SM, px, theme_mgr
from ui.threading_utils import run_bg, ui_call
from ui.window_manager import auto_size_dialog


def format_remaining_time(remaining_s: int | float) -> str:
    rem_i = max(0, int(remaining_s))
    if rem_i >= 3600:
        return f"{rem_i // 3600}h {(rem_i % 3600) // 60:02d}m left"
    if rem_i >= 60:
        return f"{rem_i // 60}m {rem_i % 60:02d}s left"
    return f"{rem_i}s left"


def resolve_assistant_state(
    latest_state: str,
    voice_state: str,
    *,
    confirm_active: bool = False,
) -> tuple[str, str]:
    """Map task/voice states into (label, tone) covering idle/listening/thinking/acting/confirm."""
    ls = (latest_state or "idle").strip().lower()
    vs = (voice_state or "idle").strip().lower()
    if confirm_active or ls == "waiting_confirm":
        return ("Confirm", "warn")
    if ls == "planning" or vs == "thinking":
        return ("Thinking", "info")
    if ls in ("running", "acting"):
        return ("Acting", "info")
    if vs == "capturing":
        return ("Listening", "info")
    if ls == "paused":
        return ("Paused", "warn")
    if ls == "stopped":
        return ("Stopped", "warn")
    if ls == "error" or vs == "error":
        return ("Error", "bad")
    if ls == "done":
        return ("Done", "good")
    if vs == "listening":
        return ("Listening", "good")
    return ("Idle", "neutral")


def describe_wake_reason(vst: dict[str, Any]) -> str:
    v_muted = bool(vst.get("muted", False))
    v_state = str(vst.get("state") or "idle")
    v_unavail = bool(vst.get("wake_unavailable", False)) or v_state == "wake_unavailable"
    explicit = str(vst.get("unavailable_reason") or vst.get("reason") or vst.get("error") or vst.get("detail") or "").strip()
    if v_muted:
        return "Microphone muted — click Unmute to resume voice capture."
    if v_unavail:
        return explicit or "Wake word unavailable on this setup — Push-to-Talk (Talk Now / Ctrl+Space) is active."
    if v_state == "error":
        return explicit or "Microphone error — run Doctor or check your input device."
    if v_state in ("listening", "capturing", "thinking", "speaking"):
        return explicit or f"Voice state: {v_state.replace('_', ' ')}."
    if bool(vst.get("listening", False)):
        return "Listening locally for wake phrase."
    return "Wake listening is off — press Wake: Off or Talk Now."


class AssistantStatusCard(ModernCard):
    """Top status strip: Master Switch + countdown, semantic AI state, and Stop All."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_set_switch: Callable[[bool, int | None], None],
        on_stop_all: Callable[[], None],
    ) -> None:
        p = theme_mgr.palette
        super().__init__(parent, bg=p.CARD, padx=16, pady=12)

        sw_top = tk.Frame(self, bg=p.CARD)
        sw_top.pack(fill="x")
        tk.Label(
            sw_top,
            text="Onyx Assistant",
            bg=p.CARD,
            fg=p.FG,
            font=theme_mgr.font(11, bold=True),
        ).pack(side="left")

        self.switch_pill = StatusBadge(sw_top, "OFF", tone="neutral")
        self.switch_pill.pack(side="left", padx=(px(10, self), 0))

        self.state_pill = StatusBadge(sw_top, "Idle", tone="neutral", prefix_glyph=True)
        self.state_pill.pack(side="left", padx=(px(6, self), 0))

        self.stop_btn = DangerButton(sw_top, "Stop All", on_stop_all, padx=14, pady=5, size=9)
        self.stop_btn.pack(side="right")

        sw_btns = tk.Frame(self, bg=p.CARD)
        self._sw_btns_row = sw_btns
        sw_btns.pack(fill="x", pady=(px(10, self), 0))
        self.preset_buttons: list[tuple[bool, int | None, tk.Button]] = []
        for en, mins, label in (
            (False, None, "Off"),
            (True, 15, "On · 15m"),
            (True, 60, "On · 1h"),
            (True, None, "On · Until turned off"),
        ):
            btn = SecondaryButton(sw_btns, label, lambda e=en, m=mins: on_set_switch(e, m), padx=11, pady=4, size=8)
            btn.pack(side="left", padx=(0, px(6, self)))
            self.preset_buttons.append((en, mins, btn))

        self.meta_lbl = tk.Label(
            self,
            text="Scope: private · Wake: Off",
            bg=p.CARD,
            fg=p.SUBTLE,
            font=theme_mgr.font(8),
            anchor="w",
            justify="left",
        )
        self.meta_lbl.pack(fill="x", pady=(px(8, self), 0))
        bind_responsive_wrap(self.meta_lbl, self, margin_px=32, min_wrap=220)

    def update_state(
        self,
        snap: dict[str, Any],
        vst: dict[str, Any],
        *,
        mode: str,
        scope: str,
        confirm_active: bool,
    ) -> tuple[bool, bool]:
        """Update switch, state pill, and scope/wake summary. Returns (enabled, needs_countdown)."""
        sw = snap.get("master_switch") or {}
        enabled = bool(sw.get("enabled", False))
        rem = sw.get("remaining_s")
        needs_countdown = False
        if enabled:
            if rem is not None:
                label = f"ON · {format_remaining_time(rem)}"
                needs_countdown = True
            else:
                label = "ON · Until turned off"
            self.switch_pill.set_status(label, "good")
        else:
            self.switch_pill.set_status("OFF", "neutral")

        for en, mins, btn in self.preset_buttons:
            is_cur = (not enabled and not en) or (
                enabled
                and en
                and (
                    (mins is None and rem is None)
                    or (mins is not None and rem is not None and mins == 15 and rem <= 900)
                    or (mins is not None and rem is not None and mins == 60 and rem > 900)
                )
            )
            btn.set_variant("primary" if is_cur else "secondary")

        latest = snap.get("latest_task") or {}
        st_lbl, st_tone = resolve_assistant_state(
            str(latest.get("state") or "idle"),
            str(vst.get("state") or "idle"),
            confirm_active=confirm_active,
        )
        self.state_pill.set_status(st_lbl, st_tone, prefix_glyph=True)

        wake_short = describe_wake_reason(vst)
        self.meta_lbl.configure(text=f"Scope: {scope} · {wake_short}")
        return enabled, needs_countdown


class VoiceStudioCard(ModernCard):
    """Voice wake status, reason label, Mute, and Push-to-Talk."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_train_wake: Callable[[], None] | None = None,
        on_toggle_voice: Callable[[], None],
        on_toggle_mute: Callable[[], None],
        on_trigger_ptt: Callable[[], None],
    ) -> None:
        p = theme_mgr.palette
        super().__init__(parent, bg=p.SURFACE, padx=16, pady=10)

        top = tk.Frame(self, bg=p.SURFACE)
        top.pack(fill="x")

        v_left = tk.Frame(top, bg=p.SURFACE)
        v_left.pack(side="left", fill="x", expand=True)
        tk.Label(v_left, text="✦  Voice Studio", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(10, bold=True)).pack(side="left")
        self.voice_pill = StatusBadge(v_left, "Voice: Off", tone="neutral")
        self.voice_pill.pack(side="left", padx=(px(10, self), px(8, self)))
        self.voice_sub_lbl = tk.Label(
            v_left,
            text="Hey Onyx · Ctrl+Space · Kokoro-82M",
            bg=p.SURFACE,
            fg=p.SUBTLE,
            font=theme_mgr.font(8),
        )
        self.voice_sub_lbl.pack(side="left")

        v_right = tk.Frame(top, bg=p.SURFACE)
        v_right.pack(side="right")
        self.wake_btn = SecondaryButton(v_right, "Wake: Off", on_toggle_voice, padx=11, pady=5, size=8)
        self.wake_btn.pack(side="left", padx=(0, px(6, self)))
        self.mute_btn = SecondaryButton(v_right, "Mute", on_toggle_mute, padx=11, pady=5, size=8)
        self.mute_btn.pack(side="left")

        self.reason_lbl = tk.Label(
            self,
            text="Wake listening is off — press Wake: Off or Talk Now.",
            bg=p.SURFACE,
            fg=p.MUTED,
            font=theme_mgr.font(8),
            anchor="w",
            justify="left",
        )
        self.reason_lbl.pack(fill="x", pady=(px(6, self), 0))
        bind_responsive_wrap(self.reason_lbl, self, margin_px=32, min_wrap=220)

    def update_state(self, vst: dict[str, Any]) -> None:
        wake_phrase = str(vst.get("wake_phrase") or "hey onyx").strip() or "hey onyx"
        disp_phrase = " ".join(w.capitalize() for w in wake_phrase.split())
        try:
            self.voice_sub_lbl.configure(text=f"{disp_phrase} · Ctrl+Space · Kokoro-82M")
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

        self.reason_lbl.configure(text=describe_wake_reason(vst))
        try:
            self.wake_btn.set_text("Wake: On" if v_listening else "Wake: Off")
            self.wake_btn.set_variant("good" if v_listening else "secondary")
            self.mute_btn.set_text("Unmute" if v_muted else "Mute")
            self.mute_btn.set_variant("danger" if v_muted else "secondary")
        except Exception:
            pass


class CommandComposerCard(ModernCard):
    """Prompt entry, quick suggestions, and collapsible Target/Mode/Scope settings strip."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_submit: Callable[[], None],
        on_quick_prompt: Callable[[str], None],
        on_scope_selected: Callable[[], None],
    ) -> None:
        p = theme_mgr.palette
        super().__init__(parent, bg=p.CARD, padx=16, pady=14)
        self.settings_expanded = False

        # Collapsible settings header (hidden in minimal default view; shown when More expanded)
        hdr_row = tk.Frame(self, bg=p.CARD)
        self._hdr_row = hdr_row
        hdr_row.pack(fill="x", pady=(0, px(8, self)))
        self.settings_toggle_btn = FluentButton(
            hdr_row,
            "⚙ Task Options ▸",
            self.toggle_settings,
            variant="secondary",
            padx=10,
            pady=3,
            size=8,
            tooltip="Expand or collapse Target and Scope options",
        )
        self.settings_toggle_btn.pack(side="left")
        self.settings_summary_lbl = tk.Label(
            hdr_row,
            text="Target: pc · Scope: private",
            bg=p.CARD,
            fg=p.MUTED,
            font=theme_mgr.font(8),
            anchor="w",
        )
        self.settings_summary_lbl.pack(side="left", padx=(px(10, self), 0))

        self.settings_panel = tk.Frame(self, bg=p.SURFACE_ALT, padx=px(10, self), pady=px(8, self))
        tk.Label(self.settings_panel, text="Target", bg=p.SURFACE_ALT, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
        self.target_var = tk.StringVar(value="pc")
        self.target_combo = ttk.Combobox(self.settings_panel, textvariable=self.target_var, values=("pc", "phone"), width=11, state="readonly")
        self.target_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_summary())
        self.target_combo.pack(side="left", padx=(px(6, self), px(14, self)))

        # Single live execution mode ("drive"); risky R2/R3 steps still ask for confirmation.
        self.mode_var = tk.StringVar(value="drive")

        tk.Label(self.settings_panel, text="Scope", bg=p.SURFACE_ALT, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
        self.scope_var = tk.StringVar(value="private")
        self.scope_combo = ttk.Combobox(self.settings_panel, textvariable=self.scope_var, values=("private", "full"), width=9, state="readonly")
        self.scope_combo.bind("<<ComboboxSelected>>", lambda _e: (on_scope_selected(), self._update_summary()))
        self.scope_combo.pack(side="left", padx=(px(6, self), 0))

        self._inp_row = tk.Frame(self, bg=p.CARD)
        self._inp_row.pack(fill="x")
        self.prompt_var = tk.StringVar()
        self.prompt_entry = tk.Entry(
            self._inp_row,
            textvariable=self.prompt_var,
            bg=p.SURFACE_ALT,
            fg=p.FG,
            insertbackground=p.FG,
            relief="flat",
            highlightthickness=2,
            highlightbackground=p.BORDER,
            highlightcolor=p.ACCENT,
            font=theme_mgr.font(10),
        )
        self.prompt_entry.pack(side="left", fill="x", expand=True, padx=(0, px(8, self)), ipady=px(6, self))
        self.get_prompt_text = attach_placeholder(
            self.prompt_entry,
            "Ask anything… e.g. open Notepad, check RAM, text Mom",
            var=self.prompt_var,
        )
        self.prompt_entry.bind("<Return>", lambda _e: on_submit())

        self.run_btn = PrimaryButton(
            self._inp_row, "Run Task", on_submit, padx=16, pady=6, size=9, tooltip="Run task (Enter). Risky R2/R3 steps ask first."
        )
        self.run_btn.pack(side="right")

        chips_row = tk.Frame(self, bg=p.CARD)
        self._chips_row = chips_row
        chips_row.pack(fill="x", pady=(px(10, self), 0))
        tk.Label(chips_row, text="Suggestions:", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(
            side="left", padx=(0, px(8, self))
        )
        for chip_txt in ("Battery & charging status", "Check CPU & RAM usage", "Open Notepad"):
            chip_btn = FluentButton(
                chips_row,
                chip_txt,
                lambda c=chip_txt: on_quick_prompt(c),
                variant="secondary",
                padx=10,
                pady=3,
                size=8,
                tooltip=f"Fill prompt: {chip_txt}",
            )
            chip_btn.configure(highlightbackground=p.ACCENT_SOFT if p.is_dark else p.BORDER_STRONG)
            chip_btn.pack(side="left", padx=(0, px(6, self)))

        self.run_hint_lbl = tk.Label(
            self,
            text="Risky R2/R3 actions ask before executing · Windows blocks non-elevated hooks on UAC prompts.",
            bg=p.CARD,
            fg=p.SUBTLE,
            font=theme_mgr.font(8),
            anchor="w",
            justify="left",
        )
        self.run_hint_lbl.pack(fill="x", pady=(px(8, self), 0))
        bind_responsive_wrap(self.run_hint_lbl, self, margin_px=36, min_wrap=220)

    def _update_summary(self) -> None:
        self.settings_summary_lbl.configure(
            text=f"Target: {self.target_var.get() or 'pc'} · Scope: {self.scope_var.get() or 'private'}"
        )

    def toggle_settings(self, expanded: bool | None = None) -> bool:
        target = (not self.settings_expanded) if expanded is None else bool(expanded)
        self.settings_expanded = target
        if target:
            self.settings_panel.pack(fill="x", pady=(0, px(10, self)), before=self._inp_row)
            self.settings_toggle_btn.set_text("⚙ Task Options ▾")
        else:
            self.settings_panel.pack_forget()
            self.settings_toggle_btn.set_text("⚙ Task Options ▸")
        self._update_summary()
        return target


class ActivityAndTranscriptCard(ModernCard):
    """Tabbed workspace: Live Transcript + Execution Steps, Activity Feed, and Diagnostics & Audit."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_run_doctor: Callable[[bool], None],
        on_refresh_audit: Callable[[], None],
        on_refresh_feed: Callable[[], None],
    ) -> None:
        p = theme_mgr.palette
        super().__init__(parent, bg=p.CARD, padx=16, pady=14)
        self.output_tab = "timeline"

        out_hdr = tk.Frame(self, bg=p.CARD)
        self._out_hdr = out_hdr
        out_hdr.pack(fill="x", pady=(0, px(10, self)))

        self.tab_timeline_btn = FluentButton(
            out_hdr, "Live Timeline", lambda: self.select_tab("timeline"), variant="primary", padx=12, pady=4, size=8
        )
        self.tab_timeline_btn.pack(side="left", padx=(0, px(6, self)))
        self.tab_feed_btn = FluentButton(
            out_hdr, "Activity Feed", lambda: self.select_tab("feed"), variant="secondary", padx=12, pady=4, size=8
        )
        self.tab_feed_btn.pack(side="left", padx=(0, px(6, self)))
        self.tab_diag_btn = FluentButton(
            out_hdr, "Diagnostics & Audit", lambda: self.select_tab("diag"), variant="secondary", padx=12, pady=4, size=8
        )
        self.tab_diag_btn.pack(side="left")

        self.task_pill = StatusBadge(out_hdr, "Idle", tone="neutral", prefix_glyph=True)
        self.task_pill.pack(side="right")

        # 1. Timeline panel (Live transcript + response + step log)
        self.tl_panel = tk.Frame(self, bg=p.CARD)
        self.transcript_lbl = tk.Label(
            self.tl_panel,
            text="Transcript: waiting for voice or text prompt.",
            bg=p.SURFACE,
            fg=p.SUBTLE,
            font=theme_mgr.font(8),
            anchor="w",
            padx=px(12, self),
            pady=px(6, self),
            justify="left",
            highlightthickness=1,
            highlightbackground=p.BORDER,
        )
        self.transcript_lbl.pack(fill="x", pady=(0, px(6, self)))
        bind_responsive_wrap(self.transcript_lbl, self.tl_panel, margin_px=28, min_wrap=220)

        self.say_lbl = tk.Label(
            self.tl_panel,
            text="No tasks yet — run one above.",
            bg=p.SURFACE_ALT,
            fg=p.MUTED,
            font=theme_mgr.font(9),
            anchor="w",
            padx=px(12, self),
            pady=px(8, self),
            justify="left",
            highlightthickness=1,
            highlightbackground=p.BORDER,
        )
        self.say_lbl.pack(fill="x", pady=(0, px(8, self)))
        bind_responsive_wrap(self.say_lbl, self.tl_panel, margin_px=28, min_wrap=220)

        self.steps_box = tk.Text(
            self.tl_panel,
            height=6,
            bg=p.SURFACE_ALT,
            fg=p.MUTED,
            relief="flat",
            highlightthickness=1,
            highlightbackground=p.BORDER,
            font=theme_mgr.font(8, mono=True),
            padx=px(10, self),
            pady=px(8, self),
            state="disabled",
            wrap="word",
        )
        self.steps_box.pack(fill="x")
        self.set_text(self.steps_box, "No tasks yet — run one above to inspect planning and execution steps.")

        # 2. Activity Feed panel
        self.feed_panel = tk.Frame(self, bg=p.CARD)
        feed_bar = tk.Frame(self.feed_panel, bg=p.CARD)
        feed_bar.pack(fill="x", pady=(0, px(8, self)))
        tk.Label(feed_bar, text="Recent transcripts, tool steps & audit feed", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8)).pack(side="left")
        SecondaryButton(feed_bar, "Refresh Feed", on_refresh_feed, padx=10, pady=3, size=8).pack(side="right")
        self.feed_box = tk.Text(
            self.feed_panel,
            height=11,
            bg=p.SURFACE_ALT,
            fg=p.FG,
            relief="flat",
            highlightthickness=1,
            highlightbackground=p.BORDER,
            font=theme_mgr.font(8, mono=True),
            padx=px(10, self),
            pady=px(8, self),
            state="disabled",
            wrap="word",
        )
        self.feed_box.pack(fill="x")
        self.set_text(self.feed_box, "No assistant activity recorded yet.")

        # 3. Diagnostics & Audit panel
        self.diag_panel = tk.Frame(self, bg=p.CARD)
        diag_bar = tk.Frame(self.diag_panel, bg=p.CARD)
        diag_bar.pack(fill="x", pady=(0, px(8, self)))
        tk.Label(diag_bar, text="Health check, Gemini models & action audit", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8)).pack(side="left")
        SecondaryButton(diag_bar, "Refresh Audit", on_refresh_audit, padx=10, pady=3, size=8).pack(side="right", padx=(px(6, self), 0))
        SecondaryButton(diag_bar, "Auto-Pick Models", lambda: on_run_doctor(True), padx=10, pady=3, size=8).pack(side="right", padx=(px(6, self), 0))
        SecondaryButton(diag_bar, "Run Doctor", lambda: on_run_doctor(False), padx=10, pady=3, size=8).pack(side="right")

        self.diag_box = tk.Text(
            self.diag_panel,
            height=10,
            bg=p.SURFACE_ALT,
            fg=p.FG,
            relief="flat",
            highlightthickness=1,
            highlightbackground=p.BORDER,
            font=theme_mgr.font(8, mono=True),
            padx=px(10, self),
            pady=px(8, self),
            state="disabled",
            wrap="word",
        )
        self.diag_box.pack(fill="x")
        self.set_text(self.diag_box, "No diagnostics run yet — click Run Doctor, Auto-Pick Models, or Refresh Audit.")

        self.select_tab("timeline")

    def select_tab(self, tab: str) -> None:
        self.output_tab = tab
        for panel in (self.tl_panel, self.feed_panel, self.diag_panel):
            panel.pack_forget()
        self.tab_timeline_btn.set_variant("primary" if tab == "timeline" else "secondary")
        self.tab_feed_btn.set_variant("primary" if tab == "feed" else "secondary")
        self.tab_diag_btn.set_variant("primary" if tab == "diag" else "secondary")
        if tab == "diag":
            self.diag_panel.pack(fill="x")
        elif tab == "feed":
            self.feed_panel.pack(fill="x")
        else:
            self.tl_panel.pack(fill="x")

    def active_text_box(self) -> tk.Text:
        if self.output_tab == "diag":
            return self.diag_box
        if self.output_tab == "feed":
            return self.feed_box
        return self.steps_box

    @staticmethod
    def set_text(box: tk.Text, content: str) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", content)
        box.configure(state="disabled")

    def update_state(self, snap: dict[str, Any], feed_rows: list[dict[str, Any]] | None = None) -> None:
        p = theme_mgr.palette
        latest = snap.get("latest_task") or {}
        st = str(latest.get("state") or "idle")
        tone_map = {
            "done": "good",
            "planning": "info",
            "running": "info",
            "waiting_confirm": "warn",
            "paused": "warn",
            "stopped": "warn",
            "error": "bad",
        }
        self.task_pill.set_status(st.replace("_", " ").title(), tone_map.get(st, "neutral"), prefix_glyph=True)

        prompt_txt = str(latest.get("prompt") or latest.get("user_text") or snap.get("latest_transcript") or "").strip()
        summary = str(latest.get("summary") or snap.get("latest_say") or "").strip()
        # Clean plain-text summary (never display raw JSON dicts or duplicate text across both rows)
        if summary.startswith("{") and summary.endswith("}"):
            summary = "Action completed."
        if prompt_txt and summary:
            self.transcript_lbl.configure(text=f"You: {prompt_txt}  →  Assistant: {summary}", fg=p.FG)
            self.say_lbl.configure(text="", fg=p.MUTED)
            if self.say_lbl.winfo_manager():
                self.say_lbl.pack_forget()
        elif prompt_txt:
            self.transcript_lbl.configure(text=f"You: {prompt_txt}", fg=p.FG)
            self.say_lbl.configure(text="Working...", fg=p.MUTED)
            if not self.say_lbl.winfo_manager():
                self.say_lbl.pack(fill="x", pady=(0, px(8, self)), before=self.steps_box)
        elif summary:
            self.transcript_lbl.configure(text=f"Assistant: {summary}", fg=p.FG)
            self.say_lbl.configure(text="", fg=p.MUTED)
            if self.say_lbl.winfo_manager():
                self.say_lbl.pack_forget()
        else:
            self.transcript_lbl.configure(text="Ready — type a command or click Talk.", fg=p.SUBTLE)
            self.say_lbl.configure(text="No tasks yet — run one above.", fg=p.MUTED)
            if not self.say_lbl.winfo_manager():
                self.say_lbl.pack(fill="x", pady=(0, px(8, self)), before=self.steps_box)

        def _humanize_step(raw_step: str) -> str:
            s = str(raw_step or "").strip()
            if "{" in s and "}" in s and ("\"" in s or "'" in s):
                head = s.split("{", 1)[0].rstrip(" :,-with")
                return head or "Step completed"
            return s

        steps = [_humanize_step(x) for x in (latest.get("steps") or []) if str(x or "").strip()]
        # Deduplicate consecutive identical step lines
        deduped: list[str] = []
        for s in steps:
            if not deduped or deduped[-1] != s:
                deduped.append(s)
        self.set_text(
            self.steps_box,
            "\n".join(deduped) if deduped else "No steps yet.",
        )

        if feed_rows is not None:
            if feed_rows:
                lines = [
                    f"{str(r.get('ts', ''))[11:19]} [{r.get('event', '')}] ({r.get('decision', '-')}/{r.get('risk', '-')}) {r.get('summary', '')}"
                    for r in reversed(feed_rows)
                ]
                self.set_text(self.feed_box, "\n".join(lines))
            elif summary:
                self.set_text(self.feed_box, f"[{st}] {summary}")


def install_declutter_controls(page: Any) -> None:
    """Attaches compact Pause/Resume, More drawer toggle, and inline Mic button."""
    p = page.parent
    sw_hdr = page.switch_pill.master
    page.more_btn = SecondaryButton(
        sw_hdr, "⚙ More ▸", page.toggle_more_drawer, padx=10, pady=5, size=8,
        tooltip="Voice, Switch Presets, Task Options & Diagnostics",
    )
    page.more_btn.pack(side="right", padx=(0, px(6, p)), before=page.stop_btn)
    page.pause_btn = SecondaryButton(
        sw_hdr, "Pause", page._toggle_pause, padx=10, pady=5, size=8,
        tooltip="Pause/Resume active drive task",
    )
    page.pause_btn.pack(side="right", padx=(0, px(6, p)), before=page.more_btn)
    page.inline_mic_btn = SecondaryButton(
        page.run_btn.master, "🎙 Talk", page._trigger_ptt, padx=12, pady=6, size=9,
        tooltip="Push-to-talk (Ctrl+Space)",
    )
    page.inline_mic_btn.pack(side="right", padx=(0, px(6, p)), before=page.run_btn)
    # Compact cursor-speed slider inside overflow More drawer
    pal = theme_mgr.palette
    spd_row = tk.Frame(page.more_drawer, bg=pal.SURFACE, padx=px(12, p), pady=px(6, p))
    tk.Label(spd_row, text="Cursor speed", bg=pal.SURFACE, fg=pal.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
    cur_spd = 1.0
    try:
        if hasattr(page.ctrl, "get_assistant_snapshot"):
            cur_spd = float((page.ctrl.get_assistant_snapshot() or {}).get("cursor_speed", 1.0) or 1.0)
    except Exception:
        cur_spd = 1.0
    page.cursor_speed_var = tk.DoubleVar(value=max(0.25, min(3.0, cur_spd)))
    spd_val_lbl = tk.Label(spd_row, text=f"{page.cursor_speed_var.get():.2f}×", bg=pal.SURFACE, fg=pal.FG, font=theme_mgr.font(8, bold=True), width=5)

    def _on_speed_change(raw: str) -> None:
        try:
            val = max(0.25, min(3.0, float(raw)))
        except Exception:
            return
        spd_val_lbl.configure(text=f"{val:.2f}×")
        if hasattr(page.ctrl, "set_cursor_speed"):
            page.ctrl.set_cursor_speed(val)

    tk.Scale(
        spd_row,
        from_=0.25,
        to=3.0,
        resolution=0.25,
        orient="horizontal",
        showvalue=False,
        variable=page.cursor_speed_var,
        command=_on_speed_change,
        bg=pal.SURFACE,
        fg=pal.FG,
        highlightthickness=0,
        troughcolor=pal.SURFACE_ALT,
        length=px(140, p),
    ).pack(side="left", padx=(px(8, p), px(6, p)))
    spd_val_lbl.pack(side="left")
    spd_row.pack(fill="x", padx=px(4, p), pady=(0, px(6, p)))
    page._cursor_speed_row = spd_row
    ff_bar = tk.Frame(page.status_card, bg=pal.CARD)
    ff_bar.pack(fill="x", pady=(px(8, p), 0))
    tk.Label(ff_bar, text="Mode:", bg=pal.CARD, fg=pal.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left", padx=(0, px(6, p)))
    mode_btns: dict[str, Any] = {}
    for m_key, m_lbl in (("background", "Background"), ("dry-run", "Dry-run"), ("drive", "Drive"), ("guide", "Guide")):
        b = SecondaryButton(ff_bar, m_lbl, lambda mk=m_key: page._select_freefall_mode(mk), padx=9, pady=3, size=8)
        b.pack(side="left", padx=(0, px(4, p)))
        mode_btns[m_key] = b
    page._mode_pill_btns = mode_btns

    def _sync_mode_pills(active_m: str) -> None:
        for k, btn in mode_btns.items():
            try:
                btn.set_variant("primary" if k == active_m else "secondary")
            except Exception:
                pass

    page._sync_mode_pills = _sync_mode_pills
    page.engine_btn = SecondaryButton(ff_bar, "⚡ Engine", page._open_freefall_settings, padx=10, pady=3, size=8, tooltip="Configure Multi-Provider Engine (Freefall + DeskDive + CLI)")
    page.engine_btn.pack(side="right")
    _sync_mode_pills(page.mode_var.get().strip() or "background")

    apply_assistant_declutter(page, expanded=False)


def apply_assistant_declutter(page: Any, *, expanded: bool) -> None:
    """Shows minimal single-screen Assistant UI when collapsed; reveals secondary chrome in More drawer."""
    for attr in ("_sw_btns_row", "meta_lbl"):
        w = getattr(page.status_card, attr, None)
        if w is None:
            continue
        if expanded:
            w.pack(fill="x", pady=(px(6, page.parent), 0))
        else:
            w.pack_forget()
    composer = getattr(page, "composer_card", None)
    if composer is not None:
        for attr in ("_hdr_row", "_chips_row", "run_hint_lbl"):
            cw = getattr(composer, attr, None)
            if cw is None:
                continue
            if expanded:
                if attr == "_hdr_row":
                    cw.pack(fill="x", pady=(0, px(8, page.parent)), before=composer._inp_row)
                else:
                    cw.pack(fill="x", pady=(px(6, page.parent), 0))
            else:
                cw.pack_forget()
    out_card = getattr(page, "_out_card", None)
    if out_card is not None:
        out_hdr = getattr(out_card, "_out_hdr", None)
        if out_hdr is not None:
            if expanded:
                anchor_panel = next(
                    (
                        pnl
                        for pnl in (
                            getattr(out_card, "tl_panel", None),
                            getattr(out_card, "feed_panel", None),
                            getattr(out_card, "diag_panel", None),
                        )
                        if pnl is not None and pnl.winfo_manager() == "pack"
                    ),
                    None,
                )
                if anchor_panel is not None:
                    out_hdr.pack(fill="x", pady=(0, px(10, page.parent)), before=anchor_panel)
                else:
                    out_hdr.pack(fill="x", pady=(0, px(10, page.parent)))
            else:
                out_hdr.pack_forget()
    if expanded:
        page.more_drawer.pack(fill="x", before=page._out_card)
        page.more_btn.set_text("⚙ More ▾")
    else:
        page.more_drawer.pack_forget()
        page.more_btn.set_text("⚙ More ▸")


def open_wake_onboarding_dialog(
    parent: tk.Misc,
    ctrl: Any,
    *,
    ensure_disclosure: Callable[[], bool],
    on_toast: Callable[[str, str], None],
    on_refresh: Callable[[], None],
) -> tk.Toplevel:
    """Modal wake-word onboarding wizard (mic picker, level probe, phrase, sensitivity, enrollment)."""
    p = theme_mgr.palette
    wcfg = ctrl.get_wake_settings() if hasattr(ctrl, "get_wake_settings") else {}
    cur_phrase = str((wcfg or {}).get("wake_phrase") or "hey onyx").strip() or "hey onyx"
    cur_sens = float((wcfg or {}).get("wake_sensitivity", 0.5))
    cur_dev = str((wcfg or {}).get("input_device") or "")

    dlg = tk.Toplevel(parent)
    dlg.title("Hands-Free Voice Setup")
    dlg.configure(bg=p.SURFACE)
    dlg.transient(parent.winfo_toplevel())

    pad_x = px(18, dlg)
    lbl_w = 12

    tk.Label(
        dlg,
        text="Set Up Hands-Free Wake Word",
        bg=p.SURFACE,
        fg=p.FG,
        font=theme_mgr.font(12, bold=True),
    ).pack(anchor="w", padx=pad_x, pady=(px(16, dlg), px(4, dlg)))

    mic_row = tk.Frame(dlg, bg=p.SURFACE)
    mic_row.pack(fill="x", padx=pad_x, pady=(px(4, dlg), px(6, dlg)))
    tk.Label(mic_row, text="Microphone", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=lbl_w, anchor="w").pack(side="left")
    mic_var = tk.StringVar(value="System Default")
    mic_combo = ttk.Combobox(mic_row, textvariable=mic_var, values=("System Default",), state="readonly")
    mic_combo.pack(side="left", fill="x", expand=True)

    if hasattr(ctrl, "list_audio_inputs"):
        def _apply_mics(mics_list: list[dict]) -> None:
            choices = ["System Default"] + [f"{m.get('index')}: {m.get('name')}" for m in (mics_list or [])]
            mic_combo.configure(values=tuple(choices))
            if cur_dev:
                for ch in choices[1:]:
                    if cur_dev.lower() in ch.lower():
                        mic_var.set(ch)
                        break

        try:
            _apply_mics(ctrl.list_audio_inputs() or [])
        except Exception:
            run_bg(dlg, lambda: ctrl.list_audio_inputs() or [], on_done=_apply_mics, name="list-audio-inputs")

    lvl_row = tk.Frame(dlg, bg=p.SURFACE)
    lvl_row.pack(fill="x", padx=pad_x, pady=(0, px(8, dlg)))
    tk.Label(lvl_row, text="Mic Level", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=lbl_w, anchor="w").pack(side="left")
    lvl_bar = ttk.Progressbar(lvl_row, mode="determinate", maximum=100, value=0)
    lvl_bar.pack(side="left", fill="x", expand=True, padx=(0, px(8, dlg)))

    def _selected_dev() -> str:
        val = mic_var.get()
        return "" if val == "System Default" else val.split(":", 1)[0].strip()

    def _test_mic_level() -> None:
        if not hasattr(ctrl, "probe_mic_level"):
            return
        dev_sel = _selected_dev()
        run_bg(
            dlg,
            lambda: float(ctrl.probe_mic_level(0.14, dev_sel) or 0.0),
            on_done=lambda lvl: lvl_bar.configure(value=int(round(lvl * 100))),
            name="mic-level-probe",
        )

    SecondaryButton(lvl_row, "Test Mic", _test_mic_level, padx=8, pady=3, size=8).pack(side="right")

    phr_row = tk.Frame(dlg, bg=p.SURFACE)
    phr_row.pack(fill="x", padx=pad_x, pady=(0, px(6, dlg)))
    tk.Label(phr_row, text="Wake Phrase", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=lbl_w, anchor="w").pack(side="left")
    phrase_var = tk.StringVar(value=cur_phrase)
    phrase_entry = tk.Entry(phr_row, textvariable=phrase_var, bg=p.SURFACE_ALT, fg=p.FG, insertbackground=p.FG, font=theme_mgr.font(9))
    phrase_entry.pack(side="left", fill="x", expand=True)

    sens_row = tk.Frame(dlg, bg=p.SURFACE)
    sens_row.pack(fill="x", padx=pad_x, pady=(0, px(8, dlg)))
    tk.Label(sens_row, text="Sensitivity", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=lbl_w, anchor="w").pack(side="left")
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

    info_lbl = tk.Label(
        dlg,
        text="Uses the bundled on-device wake model (hey_onyx). Pick your microphone and sensitivity, then turn on hands-free below.",
        bg=p.SURFACE,
        fg=p.MUTED,
        font=theme_mgr.font(9),
        justify="left",
        wraplength=px(390, dlg),
    )
    info_lbl.pack(fill="x", padx=pad_x, pady=(0, px(8, dlg)))
    bind_responsive_wrap(info_lbl, dlg, margin_px=38, min_wrap=220)
    prog_lbl = tk.Label(dlg, text="Ready to enable hands-free.", bg=p.SURFACE, fg=p.ACCENT, font=theme_mgr.font(9, bold=True))
    prog_lbl.pack(anchor="w", padx=pad_x, pady=(0, px(12, dlg)))

    bar = tk.Frame(dlg, bg=p.SURFACE)
    bar.pack(fill="x", padx=pad_x, pady=(0, px(14, dlg)))

    def _turn_on_hands_free() -> None:
        if not ensure_disclosure():
            return
        dev_sel = _selected_dev()
        phr = phrase_var.get().strip() or "hey onyx"
        sens = float(sens_var.get())
        turn_on_btn.configure(state="disabled")
        prog_lbl.configure(text="Starting hands-free wake listening...", fg=p.ACCENT)

        def _enable_work() -> dict:
            if hasattr(ctrl, "enable_hands_free"):
                return ctrl.enable_hands_free(60, input_device=dev_sel, wake_phrase=phr, wake_sensitivity=sens)
            if hasattr(ctrl, "set_assistant_enabled"):
                ctrl.set_assistant_enabled(True, 60)
            return ctrl.set_voice_listening(True) if hasattr(ctrl, "set_voice_listening") else {"ok": True}

        def _enable_done(res: Any) -> None:
            if isinstance(res, dict) and res.get("error"):
                turn_on_btn.configure(state="normal")
                prog_lbl.configure(text=str(res["error"]), fg=p.WARN)
                on_toast(str(res["error"]), "warn")
            else:
                on_toast("Hands-free assistant enabled (60m)", "good")
                on_refresh()
                dlg.destroy()

        run_bg(dlg, _enable_work, on_done=_enable_done, name="enable-hands-free")

    turn_on_btn = PrimaryButton(bar, "Turn On Hands-Free", _turn_on_hands_free, padx=12, pady=6, size=9)
    turn_on_btn.pack(side="left")
    SecondaryButton(bar, "Done", dlg.destroy, padx=10, pady=6, size=9).pack(side="right")

    dlg._onboarding_widgets = {  # type: ignore[attr-defined]
        "mic_combo": mic_combo,
        "level_bar": lvl_bar,
        "phrase_entry": phrase_entry,
        "sens_scale": sens_scale,
    }
    auto_size_dialog(dlg, parent.winfo_toplevel(), min_w=430, min_h=340, resizable=True, bind_esc=True)
    return dlg


def build_confirmation_dialog(
    parent: tk.Misc,
    *,
    risk: str,
    node: str,
    summary: str,
    deadline_s: int,
    on_answer: Callable[[bool], None],
) -> tuple[tk.Toplevel, tk.Label]:
    """Create auto-sized confirmation modal with Esc-to-deny."""
    p = theme_mgr.palette
    dlg = tk.Toplevel(parent)
    dlg.title(f"Confirm Action ({risk})")
    dlg.configure(bg=p.SURFACE)
    dlg.attributes("-topmost", True)
    dlg.protocol("WM_DELETE_WINDOW", lambda: on_answer(False))

    pad_x = px(18, dlg)
    tk.Label(dlg, text=f"Target: {node}  ·  Risk: {risk}", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(
        anchor="w", padx=pad_x, pady=(px(14, dlg), px(4, dlg))
    )
    sum_lbl = tk.Label(
        dlg,
        text=summary,
        bg=p.SURFACE,
        fg=p.FG,
        font=theme_mgr.font(10, bold=True),
        wraplength=px(380, dlg),
        justify="left",
        anchor="w",
    )
    sum_lbl.pack(fill="x", padx=pad_x, pady=(0, px(10, dlg)))
    bind_responsive_wrap(sum_lbl, dlg, margin_px=38, min_wrap=200)
    cnt_lbl = tk.Label(dlg, text=f"Auto-deny in {deadline_s}s", bg=p.SURFACE, fg=p.WARN, font=theme_mgr.font(8))
    cnt_lbl.pack(anchor="w", padx=pad_x, pady=(0, px(12, dlg)))

    btns = tk.Frame(dlg, bg=p.SURFACE)
    btns.pack(fill="x", padx=pad_x, pady=(0, px(16, dlg)))
    DangerButton(btns, "Deny", lambda: on_answer(False), padx=14, pady=6, size=9).pack(side="right", padx=(px(8, dlg), 0))
    PrimaryButton(btns, "Approve", lambda: on_answer(True), padx=14, pady=6, size=9).pack(side="right")
    auto_size_dialog(
        dlg,
        parent.winfo_toplevel(),
        min_w=360,
        min_h=170,
        resizable=True,
        bind_esc=True,
        on_cancel=lambda: on_answer(False),
    )
    return dlg, cnt_lbl


def build_perm_warn_banner(
    parent: tk.Misc,
    *,
    on_grant: Callable[[], None],
    on_open_devices: Callable[[], None],
) -> tuple[ModernCard, tk.Label, tk.Button]:
    p = theme_mgr.palette
    banner = ModernCard(parent, bg=p.WARN_BG, border=p.WARN, padx=16, pady=9)
    grant_btn = PrimaryButton(banner, "Grant AI Control", on_grant, padx=10, pady=4, size=8)
    grant_btn.pack(side="right", padx=(px(6, parent), 0))
    SecondaryButton(
        banner,
        "Open Devices →",
        on_open_devices,
        padx=10,
        pady=4,
        size=8,
        tooltip="Open Devices page to grant AI Control",
    ).pack(side="right")
    lbl = tk.Label(
        banner,
        text="AI Control is not granted for your phone — enable it in Devices.",
        bg=p.WARN_BG,
        fg=p.FG,
        font=theme_mgr.font(9, bold=True),
        anchor="w",
        justify="left",
    )
    lbl.pack(side="left", fill="x", expand=True, padx=(0, px(8, parent)))
    bind_responsive_wrap(lbl, banner, margin_px=240, min_wrap=160)
    return banner, lbl, grant_btn


def build_confirm_banner(
    parent: tk.Misc,
    *,
    on_answer: Callable[[bool], None],
) -> tuple[ModernCard, tk.Label]:
    p = theme_mgr.palette
    banner = ModernCard(parent, bg=p.WARN_BG, border=p.WARN, padx=16, pady=10)
    lbl = tk.Label(
        banner,
        text="",
        bg=p.WARN_BG,
        fg=p.FG,
        font=theme_mgr.font(9, bold=True),
        anchor="w",
        justify="left",
    )
    lbl.pack(side="left", fill="x", expand=True)
    bind_responsive_wrap(lbl, banner, margin_px=180, min_wrap=180)
    DangerButton(banner, "Deny", lambda: on_answer(False), padx=12, pady=4, size=8).pack(
        side="right", padx=(px(6, parent), 0)
    )
    PrimaryButton(banner, "Approve", lambda: on_answer(True), padx=12, pady=4, size=8).pack(side="right")
    return banner, lbl


def compute_ai_control_mismatch(ctrl: Any, snap: dict[str, Any], enabled: bool) -> list[dict[str, str]]:
    mm_snap = snap.get("ai_control_mismatch")
    if isinstance(mm_snap, dict) and mm_snap.get("mismatch"):
        return list(mm_snap.get("devices") or [])
    if not hasattr(ctrl, "get_devices"):
        return []
    mismatch: list[dict[str, str]] = []
    try:
        is_conn = bool((ctrl.get_connection_details() or {}).get("connected")) if hasattr(ctrl, "get_connection_details") else False
        if enabled or is_conn:
            for dev in ctrl.get_devices() or []:
                if not (dev.get("permissions") or {}).get("ai_control", False):
                    fn, _ms = friendly_device_name(str(dev.get("name") or "Phone"))
                    mismatch.append({"id": str(dev.get("id") or ""), "name": fn})
    except Exception:
        pass
    return mismatch


def format_audit_lines(rows: list[dict[str, Any]]) -> str:
    return "\n".join(
        f"{str(r.get('ts', ''))[11:19]} [{r.get('event', '')}] ({r.get('decision', '-')}/{r.get('risk', '-')}) {r.get('summary', '')}"
        for r in reversed(rows)
    )


def handle_freefall_mode_select(page: Any, mode: str) -> None:
    m = (mode or "background").strip().lower()
    if m not in ("background", "dry-run", "drive", "guide"):
        return
    page.mode_var.set(m)
    if hasattr(page.ctrl, "set_assistant_mode"):
        page.ctrl.set_assistant_mode(m)
    if hasattr(page, "_sync_mode_pills"):
        page._sync_mode_pills(m)
    page.on_toast(f"Mode: {m}", "good")
    page._safe_after_refresh(80)


def sync_freefall_header_state(page: Any, snap: dict[str, Any], cur_mode: str) -> None:
    if hasattr(page, "_sync_mode_pills"):
        page._sync_mode_pills(cur_mode)
    if hasattr(page, "engine_btn"):
        ff_info = snap.get("freefall") if isinstance(snap.get("freefall"), dict) else {}
        prov_lbl = str(ff_info.get("active_provider") or ff_info.get("provider") or "auto")[:24]
        page.engine_btn.set_text(f"⚡ {prov_lbl}")


def confirm_enable_if_switch_off(page: Any) -> bool:
    """Prompts 1-click enable (plus Freefall v0.3.0 pre-frame service consent) if Master Switch is OFF."""
    from tkinter import messagebox as _mb

    try:
        snap = page.ctrl.get_assistant_snapshot() if hasattr(page.ctrl, "get_assistant_snapshot") else {}
        sw_map = snap.get("master_switch") if isinstance(snap, dict) and isinstance(snap.get("master_switch"), dict) else {}
        is_enabled = bool(sw_map.get("enabled", snap.get("enabled", False))) if isinstance(snap, dict) else False
        if snap and not is_enabled and page.parent.winfo_viewable():
            if _mb.askyesno("Enable AI Assistant?", "AI Control is currently OFF. Turn it ON for 1 hour and run your command now?"):
                page._set_switch(True, 60)
                return True
            return False
    except Exception:
        pass
    return True


def ensure_pre_frame_consent(parent: tk.Misc) -> bool:
    """Freefall v0.3.0 consent gate: names every hosted service receiving screen/text/audio before frame 1."""
    from tkinter import messagebox as _mb

    try:
        from assistant.config import load_config, save_config
        from assistant.privacy_consent import build_consent_disclosure, requires_first_frame_consent

        cfg = load_config()
        if not requires_first_frame_consent(cfg):
            return True
        if not parent.winfo_viewable():
            return True
        disc = build_consent_disclosure(cfg)
        if _mb.askyesno("AI Assistant Privacy & Hosted Services Consent", disc.summary_text + "\n\nAccept and continue?"):
            cfg.privacy.disclosure_accepted = True
            cfg.privacy.consented_services_hash = disc.digest
            save_config(cfg)
            return True
        return False
    except Exception:
        return True


def open_freefall_settings_dialog(parent: tk.Misc, ctrl: Any, *, on_toast: Callable[[str, str], None], on_refresh: Callable[[], None]) -> tk.Toplevel:
    """Fused Freefall + DeskDive + Open-Skydive multi-provider, decider, whisper-local, and privacy modal."""
    p = theme_mgr.palette
    cur = ctrl.get_freefall_settings() if hasattr(ctrl, "get_freefall_settings") else {}
    dlg = tk.Toplevel(parent)
    dlg.title("Freefall Assistant Engine & Privacy")
    dlg.configure(bg=p.SURFACE)
    dlg.transient(parent.winfo_toplevel())
    pad_x = px(18, dlg)
    lbl_w = 16

    tk.Label(dlg, text="Fused Assistant Engine (Multi-Provider · Streaming · Privacy)", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(11, bold=True)).pack(anchor="w", padx=pad_x, pady=(px(14, dlg), px(8, dlg)))

    def _row(label: str) -> tk.Frame:
        r = tk.Frame(dlg, bg=p.SURFACE)
        r.pack(fill="x", padx=pad_x, pady=(0, px(6, dlg)))
        tk.Label(r, text=label, bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(9, bold=True), width=lbl_w, anchor="w").pack(side="left")
        return r

    prov_var = tk.StringVar(value=str(cur.get("provider") or "auto"))
    ttk.Combobox(_row("Planner Provider"), textvariable=prov_var, values=("auto", "gemini:gemini-2.5-flash", "openai:gpt-4o-mini", "anthropic:claude-sonnet-4-5", "openrouter:openai/gpt-4o-mini", "deepseek:deepseek-chat", "ollama:qwen2.5vl:latest", "lmstudio:local-model", "claudecode:", "codex:", "fake:demo")).pack(side="left", fill="x", expand=True)

    dec_var = tk.StringVar(value=str(cur.get("decider") or "local"))
    ttk.Combobox(_row("Fast Decider"), textvariable=dec_var, values=("local", "gemini:gemini-2.5-flash-lite", "openai:gpt-4o-mini", "ollama:qwen2.5:3b")).pack(side="left", fill="x", expand=True)

    stt_var = tk.StringVar(value=str(cur.get("stt_backend") or "auto"))
    ttk.Combobox(_row("Voice STT"), textvariable=stt_var, values=("auto", "whisper-local", "provider"), state="readonly").pack(side="left", fill="x", expand=True)

    whisper_var = tk.StringVar(value=str(cur.get("whisper_local_url") or "http://127.0.0.1:8178/inference"))
    tk.Entry(_row("Whisper-Local URL"), textvariable=whisper_var, bg=p.SURFACE_ALT, fg=p.FG, insertbackground=p.FG, font=theme_mgr.font(9)).pack(side="left", fill="x", expand=True)

    base_url_var = tk.StringVar(value=str(cur.get("openai_base_url") or ""))
    tk.Entry(_row("Custom Base URL"), textvariable=base_url_var, bg=p.SURFACE_ALT, fg=p.FG, insertbackground=p.FG, font=theme_mgr.font(9)).pack(side="left", fill="x", expand=True)

    dexter_var = tk.StringVar(value=str(cur.get("dexter_url") or ""))
    tk.Entry(_row("Dexter Pointer WS"), textvariable=dexter_var, bg=p.SURFACE_ALT, fg=p.FG, insertbackground=p.FG, font=theme_mgr.font(9)).pack(side="left", fill="x", expand=True)

    excl_var = tk.StringVar(value=", ".join(cur.get("excluded_apps") or []))
    tk.Entry(_row("Excluded Apps"), textvariable=excl_var, bg=p.SURFACE_ALT, fg=p.FG, insertbackground=p.FG, font=theme_mgr.font(9)).pack(side="left", fill="x", expand=True)

    key_vendor_var = tk.StringVar(value="gemini")
    key_var = tk.StringVar(value="")
    key_row = _row("Save API Key")
    ttk.Combobox(key_row, textvariable=key_vendor_var, values=("gemini", "openai", "anthropic", "openrouter", "deepseek"), width=11, state="readonly").pack(side="left", padx=(0, px(6, dlg)))
    tk.Entry(key_row, textvariable=key_var, show="•", bg=p.SURFACE_ALT, fg=p.FG, insertbackground=p.FG, font=theme_mgr.font(9)).pack(side="left", fill="x", expand=True)

    stream_var = tk.BooleanVar(value=bool(cur.get("streaming_lines", True)))
    tk.Checkbutton(dlg, text="Stream & execute planner commands line-by-line (Freefall)", variable=stream_var, bg=p.SURFACE, fg=p.FG, selectcolor=p.SURFACE_ALT, activebackground=p.SURFACE, font=theme_mgr.font(8)).pack(anchor="w", padx=pad_x, pady=(px(4, dlg), px(2, dlg)))

    stale_var = tk.BooleanVar(value=bool(cur.get("reject_on_human_activity", True)))
    tk.Checkbutton(dlg, text="Abort stale actions immediately on human mouse/key takeover (OpenDive)", variable=stale_var, bg=p.SURFACE, fg=p.FG, selectcolor=p.SURFACE_ALT, activebackground=p.SURFACE, font=theme_mgr.font(8)).pack(anchor="w", padx=pad_x, pady=(0, px(2, dlg)))

    a11y_var = tk.BooleanVar(value=bool(cur.get("accessibility_first", False)))
    tk.Checkbutton(dlg, text="Accessibility-first privacy mode (UIA tree only, no cloud screenshots)", variable=a11y_var, bg=p.SURFACE, fg=p.FG, selectcolor=p.SURFACE_ALT, activebackground=p.SURFACE, font=theme_mgr.font(8)).pack(anchor="w", padx=pad_x, pady=(0, px(2, dlg)))

    lh_var = tk.BooleanVar(value=bool(cur.get("long_horizon_mode", True)))
    tk.Checkbutton(dlg, text="Long-horizon multi-app planner (50 steps, sub-task checklist & verifier)", variable=lh_var, bg=p.SURFACE, fg=p.FG, selectcolor=p.SURFACE_ALT, activebackground=p.SURFACE, font=theme_mgr.font(8)).pack(anchor="w", padx=pad_x, pady=(0, px(2, dlg)))

    clean_drv_var = tk.BooleanVar(value=bool(cur.get("clean_vision_in_drive", True)))
    tk.Checkbutton(dlg, text="Clean screenshots + zoom() in full Drive mouse/keyboard mode", variable=clean_drv_var, bg=p.SURFACE, fg=p.FG, selectcolor=p.SURFACE_ALT, activebackground=p.SURFACE, font=theme_mgr.font(8)).pack(anchor="w", padx=pad_x, pady=(0, px(10, dlg)))

    bar = tk.Frame(dlg, bg=p.SURFACE)
    bar.pack(fill="x", padx=pad_x, pady=(0, px(14, dlg)))

    def _save() -> None:
        updates = {
            "provider": prov_var.get().strip() or "auto",
            "decider": dec_var.get().strip() or "local",
            "stt_backend": stt_var.get().strip() or "auto",
            "whisper_local_url": whisper_var.get().strip(),
            "openai_base_url": base_url_var.get().strip(),
            "dexter_url": dexter_var.get().strip(),
            "pointer_backend": "dexter" if dexter_var.get().strip() else "off",
            "excluded_apps": excl_var.get().strip(),
            "streaming_lines": bool(stream_var.get()),
            "reject_on_human_activity": bool(stale_var.get()),
            "accessibility_first": bool(a11y_var.get()),
            "long_horizon_mode": bool(lh_var.get()),
            "verify_before_done": bool(lh_var.get()),
            "clean_vision_in_drive": bool(clean_drv_var.get()),
        }
        if hasattr(ctrl, "save_freefall_settings"):
            res = ctrl.save_freefall_settings(updates, api_key=key_var.get().strip(), api_vendor=key_vendor_var.get().strip())
            if isinstance(res, dict) and res.get("error"):
                on_toast(str(res["error"]), "warn")
                return
        on_toast(f"Engine saved ({updates['provider']})", "good")
        on_refresh()
        dlg.destroy()

    PrimaryButton(bar, "Save Engine", _save, padx=14, pady=6, size=9).pack(side="left")
    SecondaryButton(bar, "Cancel", dlg.destroy, padx=12, pady=6, size=9).pack(side="right")
    auto_size_dialog(dlg, parent.winfo_toplevel(), min_w=490, min_h=410, resizable=True, bind_esc=True)
    return dlg
