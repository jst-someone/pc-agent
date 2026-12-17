"""Assistant page (prompt runner, voice wake/PTT, master switch + timer, confirmations, doctor, audit)."""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

from ui.components import (
    DangerButton,
    ModernCard,
    PrimaryButton,
    ScrollableFrame,
    SecondaryButton,
    StatusBadge,
)
from ui.theme import theme_mgr


class AssistantPage:
    """Text-only Phase 1 assistant view inside the PC Agent desktop shell."""

    def __init__(
        self,
        parent: tk.Frame,
        ctrl: Any,
        *,
        on_toast: Callable[[str, str], None],
    ) -> None:
        self.parent = parent
        self.ctrl = ctrl
        self.on_toast = on_toast

        self._confirm_dlg: tk.Toplevel | None = None
        self._active_confirm_id: str | None = None
        self._confirm_deadline_sec: int = 0
        self._confirm_timer_id: str | None = None

        p = theme_mgr.palette
        self.scroll = ScrollableFrame(parent, bg=p.BG)
        self.scroll.pack(fill="both", expand=True)
        self.body = self.scroll.inner

        # 1. Master Switch & Stop Bar
        sw_card = ModernCard(self.body, bg=p.CARD, padx=14, pady=12)
        sw_card.pack(fill="x", padx=4, pady=(2, 8))

        sw_top = tk.Frame(sw_card, bg=p.CARD)
        sw_top.pack(fill="x")
        tk.Label(
            sw_top,
            text="AI Control Master Switch",
            bg=p.CARD,
            fg=p.FG,
            font=theme_mgr.font(11, bold=True),
        ).pack(side="left")

        self.switch_pill = StatusBadge(sw_top, "OFF", tone="neutral")
        self.switch_pill.pack(side="left", padx=(10, 0))

        self.stop_btn = DangerButton(sw_top, "Stop All", self._stop_all, padx=12, pady=4, size=9)
        self.stop_btn.pack(side="right")

        sw_btns = tk.Frame(sw_card, bg=p.CARD)
        sw_btns.pack(fill="x", pady=(8, 0))
        SecondaryButton(sw_btns, "Off", lambda: self._set_switch(False, None), padx=10, pady=4, size=8).pack(side="left", padx=(0, 6))
        SecondaryButton(sw_btns, "On · 15 min", lambda: self._set_switch(True, 15), padx=10, pady=4, size=8).pack(side="left", padx=(0, 6))
        SecondaryButton(sw_btns, "On · 1 hour", lambda: self._set_switch(True, 60), padx=10, pady=4, size=8).pack(side="left", padx=(0, 6))
        SecondaryButton(sw_btns, "On · Until off", lambda: self._set_switch(True, None), padx=10, pady=4, size=8).pack(side="left")

        self.budget_lbl = tk.Label(sw_btns, text="Budget: 0 / 500", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8))
        self.budget_lbl.pack(side="right")

        voice_row = tk.Frame(sw_card, bg=p.CARD)
        voice_row.pack(fill="x", pady=(8, 0))
        tk.Label(voice_row, text="Voice:", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
        self.voice_pill = StatusBadge(voice_row, "Voice: Off", tone="neutral")
        self.voice_pill.pack(side="left", padx=(6, 10))
        self.wake_btn = SecondaryButton(voice_row, "Wake: Off", self._toggle_voice, padx=10, pady=4, size=8)
        self.wake_btn.pack(side="left", padx=(0, 6))
        self.mute_btn = SecondaryButton(voice_row, "Mute", self._toggle_mute, padx=10, pady=4, size=8)
        self.mute_btn.pack(side="left", padx=(0, 6))
        self.ptt_btn = PrimaryButton(voice_row, "Mic · Talk Now", self._trigger_ptt, padx=12, pady=4, size=8)
        self.ptt_btn.pack(side="right")

        # 2. Text Prompt Runner
        run_card = ModernCard(self.body, bg=p.CARD, padx=14, pady=12)
        run_card.pack(fill="x", padx=4, pady=(0, 8))

        opt_row = tk.Frame(run_card, bg=p.CARD)
        opt_row.pack(fill="x", pady=(0, 8))

        tk.Label(opt_row, text="Target:", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
        self.target_var = tk.StringVar(value="pc")
        self.target_combo = ttk.Combobox(opt_row, textvariable=self.target_var, values=("pc", "phone"), width=12, state="readonly")
        self.target_combo.pack(side="left", padx=(4, 12))

        tk.Label(opt_row, text="Mode:", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
        self.mode_var = tk.StringVar(value="dry-run")
        self.mode_combo = ttk.Combobox(
            opt_row, textvariable=self.mode_var, values=("dry-run", "background", "drive", "guide"), width=12, state="readonly"
        )
        self.mode_combo.pack(side="left", padx=(4, 12))

        tk.Label(opt_row, text="Scope:", bg=p.CARD, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(side="left")
        self.scope_var = tk.StringVar(value="private")
        self._last_scope = "private"
        self.scope_combo = ttk.Combobox(opt_row, textvariable=self.scope_var, values=("private", "full"), width=9, state="readonly")
        self.scope_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_scope_selected())
        self.scope_combo.pack(side="left", padx=(4, 0))

        inp_row = tk.Frame(run_card, bg=p.CARD)
        inp_row.pack(fill="x")
        self.prompt_var = tk.StringVar()
        self.prompt_entry = tk.Entry(
            inp_row,
            textvariable=self.prompt_var,
            bg=p.SURFACE,
            fg=p.FG,
            insertbackground=p.FG,
            relief="flat",
            highlightthickness=1,
            highlightbackground=p.BORDER,
            highlightcolor=p.ACCENT,
            font=theme_mgr.font(10),
        )
        self.prompt_entry.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=5)
        self.prompt_entry.bind("<Return>", lambda _e: self._submit_prompt())

        self.run_btn = PrimaryButton(inp_row, "Run Task", self._submit_prompt, padx=14, pady=5, size=9)
        self.run_btn.pack(side="right")

        tk.Label(
            run_card,
            text="Text-only preview · Dry-run previews actions · R2/R3 require confirmation. "
                 "Note: Windows does not deliver non-elevated hooks to UAC/elevated windows.",
            bg=p.CARD,
            fg=p.MUTED,
            font=theme_mgr.font(8),
            anchor="w",
            wraplength=760,
            justify="left",
        ).pack(fill="x", pady=(6, 0))

        # Inline confirmation banner (shown when a confirmation is waiting)
        self.confirm_banner = ModernCard(self.body, bg=p.SURFACE, padx=14, pady=10)
        self._confirm_banner_lbl = tk.Label(
            self.confirm_banner, text="", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(9, bold=True), anchor="w", wraplength=540, justify="left"
        )
        self._confirm_banner_lbl.pack(side="left", fill="x", expand=True)
        DangerButton(self.confirm_banner, "Deny", lambda: self._answer_confirm(False), padx=10, pady=4, size=8).pack(side="right", padx=(6, 0))
        PrimaryButton(self.confirm_banner, "Approve", lambda: self._answer_confirm(True), padx=10, pady=4, size=8).pack(side="right")

        # 3. Live Task Timeline & Reply
        tl_card = ModernCard(self.body, bg=p.CARD, padx=14, pady=12)
        tl_card.pack(fill="x", padx=4, pady=(0, 8))

        tl_top = tk.Frame(tl_card, bg=p.CARD)
        tl_top.pack(fill="x")
        tk.Label(tl_top, text="Latest Task & Timeline", bg=p.CARD, fg=p.FG, font=theme_mgr.font(10, bold=True)).pack(side="left")
        self.task_pill = StatusBadge(tl_top, "Idle", tone="neutral")
        self.task_pill.pack(side="right")

        self.say_lbl = tk.Label(
            tl_card, text="Ready.", bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(9), anchor="w", padx=10, pady=6, wraplength=740, justify="left"
        )
        self.say_lbl.pack(fill="x", pady=(8, 6))

        self.steps_box = tk.Text(
            tl_card,
            height=6,
            bg=p.SURFACE,
            fg=p.MUTED,
            relief="flat",
            highlightthickness=1,
            highlightbackground=p.BORDER,
            font=theme_mgr.font(8, mono=True),
            state="disabled",
            wrap="word",
        )
        self.steps_box.pack(fill="x")

        # 4. Assistant Doctor & Audit Log
        diag_card = ModernCard(self.body, bg=p.CARD, padx=14, pady=12)
        diag_card.pack(fill="x", padx=4, pady=(0, 8))

        diag_top = tk.Frame(diag_card, bg=p.CARD)
        diag_top.pack(fill="x", pady=(0, 6))
        tk.Label(diag_top, text="Diagnostics (Doctor) & Audit Log", bg=p.CARD, fg=p.FG, font=theme_mgr.font(10, bold=True)).pack(side="left")
        SecondaryButton(diag_top, "Refresh Audit", self._refresh_audit, padx=8, pady=3, size=8).pack(side="right", padx=(6, 0))
        SecondaryButton(diag_top, "Auto-Pick Models", lambda: self._run_doctor(pick=True), padx=8, pady=3, size=8).pack(side="right", padx=(6, 0))
        SecondaryButton(diag_top, "Run Doctor", lambda: self._run_doctor(pick=False), padx=8, pady=3, size=8).pack(side="right")

        self.diag_box = tk.Text(
            diag_card,
            height=7,
            bg=p.SURFACE,
            fg=p.FG,
            relief="flat",
            highlightthickness=1,
            highlightbackground=p.BORDER,
            font=theme_mgr.font(8, mono=True),
            state="disabled",
            wrap="word",
        )
        self.diag_box.pack(fill="x")

        self.refresh()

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

    def _set_switch(self, enabled: bool, minutes: int | None) -> None:
        if not hasattr(self.ctrl, "set_assistant_enabled"):
            self.on_toast("Assistant hub unavailable in preview mode", "warn")
            return
        if enabled and not self._ensure_pc_disclosure():
            return
        self.ctrl.set_assistant_enabled(enabled, minutes)
        self.on_toast(
            f"AI Control {'enabled' if enabled else 'disabled'}" + (f" ({minutes}m)" if enabled and minutes else ""),
            "good" if enabled else "muted",
        )
        self.parent.after(120, self.refresh)

    def _stop_all(self) -> None:
        if hasattr(self.ctrl, "stop_assistant"):
            self.ctrl.stop_assistant()
        self.on_toast("Stop signal sent to assistant", "warn")
        self.parent.after(120, self.refresh)

    def _toggle_voice(self) -> None:
        if not hasattr(self.ctrl, "set_voice_listening"):
            self.on_toast("Voice control unavailable in preview mode", "warn")
            return
        cur = self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}
        target = not bool((cur or {}).get("listening", False))
        res = self.ctrl.set_voice_listening(target)
        if isinstance(res, dict) and res.get("error"):
            self.on_toast(str(res["error"]), "warn")
        else:
            self.on_toast(f"Voice wake {'listening' if target else 'stopped'}", "good" if target else "muted")
        self.parent.after(120, self.refresh)

    def _toggle_mute(self) -> None:
        if not hasattr(self.ctrl, "set_voice_muted"):
            return
        cur = self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}
        target = not bool((cur or {}).get("muted", False))
        self.ctrl.set_voice_muted(target)
        self.on_toast("Microphone muted" if target else "Microphone unmuted", "muted" if target else "good")
        self.parent.after(100, self.refresh)

    def _trigger_ptt(self) -> None:
        if not hasattr(self.ctrl, "trigger_push_to_talk"):
            self.on_toast("Push-to-talk unavailable in preview mode", "warn")
            return
        res = self.ctrl.trigger_push_to_talk()
        if isinstance(res, dict) and res.get("error"):
            self.on_toast(str(res["error"]), "warn")
        self.parent.after(120, self.refresh)

    def _submit_prompt(self) -> None:
        txt = self.prompt_var.get().strip()
        if not txt:
            return
        if not hasattr(self.ctrl, "run_assistant_task"):
            self.on_toast("Assistant hub unavailable", "warn")
            return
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
        self.parent.after(120, self.refresh)

    def _answer_confirm(self, approve: bool) -> None:
        cid = self._active_confirm_id
        if cid and hasattr(self.ctrl, "reply_assistant_confirm"):
            self.ctrl.reply_assistant_confirm(cid, approve)
        self._close_confirm_popup()
        self.parent.after(120, self.refresh)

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
        self.confirm_banner.pack(fill="x", padx=4, pady=(0, 8), before=self.diag_box.master)

        try:
            p = theme_mgr.palette
            dlg = tk.Toplevel(self.parent)
            dlg.title(f"Confirm Action ({risk})")
            dlg.configure(bg=p.SURFACE)
            dlg.attributes("-topmost", True)
            dlg.resizable(False, False)
            dlg.protocol("WM_DELETE_WINDOW", lambda: self._answer_confirm(False))
            self._confirm_dlg = dlg

            tk.Label(dlg, text=f"Target: {node}  |  Risk: {risk}", bg=p.SURFACE, fg=p.MUTED, font=theme_mgr.font(8, bold=True)).pack(
                anchor="w", padx=16, pady=(12, 4)
            )
            tk.Label(dlg, text=summary, bg=p.SURFACE, fg=p.FG, font=theme_mgr.font(10, bold=True), wraplength=380, justify="left").pack(
                anchor="w", padx=16, pady=(0, 10)
            )
            cnt_lbl = tk.Label(dlg, text=f"Auto-deny in {self._confirm_deadline_sec}s", bg=p.SURFACE, fg=p.WARN, font=theme_mgr.font(8))
            cnt_lbl.pack(anchor="w", padx=16, pady=(0, 10))

            btns = tk.Frame(dlg, bg=p.SURFACE)
            btns.pack(fill="x", padx=16, pady=(0, 14))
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

    def refresh(self) -> None:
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
            label = f"ON · {max(1, (int(rem) + 59) // 60)}m left" if rem is not None else "ON · Manual"
            self.switch_pill.set_status(label, "good")
        else:
            self.switch_pill.set_status("OFF", "neutral")

        budget = snap.get("budget") or {}
        reqs = int(budget.get("requests", 0) or 0)
        cap = int(budget.get("daily_request_budget", 500) or 500)
        toks = int(budget.get("total_tokens", 0) or 0)
        self.budget_lbl.configure(text=f"Budget: {reqs} / {cap} reqs · {toks} tok")

        vst = snap.get("voice") or (self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}) or {}
        v_listening = bool(vst.get("listening", False))
        v_muted = bool(vst.get("muted", False))
        v_state = str(vst.get("state") or "idle")
        if v_muted:
            self.voice_pill.set_status("Muted", "warn")
        elif v_state in ("listening", "capturing", "thinking", "speaking"):
            tone = "info" if v_state in ("capturing", "thinking", "speaking") else "good"
            self.voice_pill.set_status(v_state.title(), tone)
        elif v_state == "error":
            self.voice_pill.set_status("Mic Error", "bad")
        else:
            self.voice_pill.set_status("Voice: Off", "neutral")
        try:
            self.wake_btn.set_text("Wake: On" if v_listening else "Wake: Off")
            self.mute_btn.set_text("Unmute" if v_muted else "Mute")
            self.ptt_btn.set_text("Send Clip" if v_state == "capturing" else "Mic · Talk Now")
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
        summary = str(latest.get("summary") or snap.get("latest_say") or "Ready.")
        self.say_lbl.configure(text=summary)
        steps = list(latest.get("steps") or [])
        self._set_text(self.steps_box, "\n".join(steps) if steps else "(no steps yet)")

        pending_cfm = snap.get("pending_confirm")
        if isinstance(pending_cfm, dict) and pending_cfm.get("confirm_id"):
            self.show_confirmation(pending_cfm)
        elif self._active_confirm_id is not None:
            self._close_confirm_popup()
