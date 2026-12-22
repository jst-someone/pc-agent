"""Assistant page orchestrator coordinating modular status, voice, composer, and feed cards."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox
from typing import Any, Callable

from ui.components import ScrollableFrame
from ui.pages.assistant_parts import (
    ActivityAndTranscriptCard,
    AssistantStatusCard,
    CommandComposerCard,
    VoiceStudioCard,
    apply_assistant_declutter,
    install_declutter_controls,
    build_confirm_banner,
    build_confirmation_dialog,
    build_perm_warn_banner,
    compute_ai_control_mismatch,
    format_audit_lines,
    open_wake_onboarding_dialog,
)
from ui.theme import SPACE_MD, SPACE_SM, px, theme_mgr
from ui.threading_utils import run_bg, ui_call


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
        self._last_scope: str = "private"
        self._mismatch_device_ids: list[str] = []
        self._mode_synced_from_config: bool = False
        self._more_expanded: bool = False
        parent.bind("<Destroy>", self._on_destroy, add="+")
        parent.bind("<F5>", lambda _e: self.refresh(), add="+")

        p = theme_mgr.palette
        self.scroll = ScrollableFrame(parent, bg=p.BG)
        self.scroll.pack(fill="both", expand=True)
        self.body = self.scroll.inner

        pad_x = px(4, parent)

        # Collapsible "More" drawer holding secondary controls (hidden by default for single-screen minimalism)
        self.more_drawer = tk.Frame(self.body, bg=p.BG)

        # 1. Compact Header Strip (always visible): Status pill, Master switch toggle, Mode, Pause/Resume, Stop All, More
        self.status_card = AssistantStatusCard(
            self.body,
            on_set_switch=self._set_switch,
            on_stop_all=self._stop_all,
        )
        self.status_card.pack(fill="x", padx=pad_x, pady=(px(2, parent), SPACE_SM))
        self.switch_pill = self.status_card.switch_pill
        self.state_pill = self.status_card.state_pill
        self.stop_btn = self.status_card.stop_btn
        self._sw_preset_btns = self.status_card.preset_buttons

        self._paused: bool = False

        # 2. Voice Studio Strip -> inside collapsible More drawer (Talk button stays visible beside Run!)
        self.voice_card = VoiceStudioCard(
            self.more_drawer,
            on_toggle_voice=self._toggle_voice,
            on_toggle_mute=self._toggle_mute,
            on_trigger_ptt=self._trigger_ptt,
        )
        self.voice_card.pack(fill="x", padx=pad_x, pady=(0, SPACE_SM))
        self.voice_pill = self.voice_card.voice_pill
        self._voice_sub_lbl = self.voice_card.voice_sub_lbl
        self.wake_btn = self.voice_card.wake_btn
        self.mute_btn = self.voice_card.mute_btn

        # 3b & 4. AI Control mismatch & inline Confirmation banners (always visible when active)
        self._perm_warn_banner, self._perm_warn_lbl, self._grant_ai_btn = build_perm_warn_banner(
            self.body,
            on_grant=self._grant_mismatch_ai_control,
            on_open_devices=lambda: self.on_navigate("devices") if self.on_navigate else None,
        )
        self.confirm_banner, self._confirm_banner_lbl = build_confirm_banner(
            self.body,
            on_answer=self._answer_confirm,
        )

        # 5. Clean single-panel Timeline (always visible above input box — Skydive-like conversation flow!)
        self._out_card = ActivityAndTranscriptCard(
            self.body,
            on_run_doctor=lambda pick: self._run_doctor(pick=pick),
            on_refresh_audit=self._refresh_audit,
            on_refresh_feed=self._refresh_feed,
        )
        self._out_card.pack(fill="x", padx=pad_x, pady=(0, SPACE_SM))
        self.task_pill = self._out_card.task_pill
        self.transcript_lbl = self._out_card.transcript_lbl
        self.say_lbl = self._out_card.say_lbl
        self.steps_box = self._out_card.steps_box
        self.feed_box = self._out_card.feed_box
        self.diag_box = self._out_card.diag_box

        # 3. Minimal Composer Row (always visible on one screen!) + inline Mic/Talk button
        self.composer_card = CommandComposerCard(
            self.body,
            on_submit=self._submit_prompt,
            on_quick_prompt=self._use_quick_prompt,
            on_scope_selected=self._on_scope_selected,
        )
        self.composer_card.pack(fill="x", padx=pad_x, pady=(0, SPACE_SM))
        self.target_var = self.composer_card.target_var
        self.target_combo = self.composer_card.target_combo
        self.mode_var = self.composer_card.mode_var
        self.scope_var = self.composer_card.scope_var
        self.scope_combo = self.composer_card.scope_combo
        self.prompt_var = self.composer_card.prompt_var
        self.prompt_entry = self.composer_card.prompt_entry
        self._get_prompt_text = self.composer_card.get_prompt_text
        self.run_btn = self.composer_card.run_btn
        self._run_hint_lbl = self.composer_card.run_hint_lbl
        install_declutter_controls(self)
        self.refresh()

    def toggle_more_drawer(self, expanded: bool | None = None) -> bool:
        self._more_expanded = (not self._more_expanded) if expanded is None else bool(expanded)
        apply_assistant_declutter(self, expanded=self._more_expanded)
        return self._more_expanded

    def _toggle_pause(self) -> None:
        self._paused = not self._paused
        if hasattr(self.ctrl, "set_assistant_paused"):
            self.ctrl.set_assistant_paused(self._paused)
        self.pause_btn.set_text("Resume" if self._paused else "Pause")
        self.on_toast("Task paused" if self._paused else "Task resumed", "warn" if self._paused else "good")

    def toggle_settings(self, expanded: bool | None = None) -> bool:
        return self.composer_card.toggle_settings(expanded)

    def _select_output_tab(self, tab: str) -> None:
        self._out_card.select_tab(tab)

    def _use_quick_prompt(self, text: str) -> None:
        self.prompt_entry._ph_active = False  # type: ignore[attr-defined]
        self.prompt_entry.configure(fg=theme_mgr.palette.FG)
        self.prompt_var.set(text)
        self.prompt_entry.focus_set()
        self.prompt_entry.icursor("end")

    def filter_output(self, query: str) -> None:
        q, box = (query or "").strip().lower(), self._out_card.active_text_box()
        box.tag_remove("search_hit", "1.0", "end")
        if not q:
            return
        box.tag_configure("search_hit", background=theme_mgr.palette.ACCENT_SOFT, foreground=theme_mgr.palette.FG)
        idx = "1.0"
        while (pos := box.search(q, idx, nocase=True, stopindex="end")):
            idx = f"{pos}+{len(q)}c"
            box.tag_add("search_hit", pos, idx)

    def _set_text(self, box: tk.Text, content: str) -> None:
        ActivityAndTranscriptCard.set_text(box, content)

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
        open_wake_onboarding_dialog(
            self.parent,
            self.ctrl,
            ensure_disclosure=self._ensure_pc_disclosure,
            on_toast=self.on_toast,
            on_refresh=lambda: self._safe_after_refresh(120),
        )

    def _toggle_voice(self) -> None:
        if not hasattr(self.ctrl, "set_voice_listening"):
            self.on_toast("Voice control unavailable in preview mode", "warn")
            return
        cur = self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}
        target = not bool((cur or {}).get("listening", False))

        def _done(res: Any) -> None:
            if isinstance(res, dict) and res.get("error"):
                self.on_toast(str(res["error"]), "warn")
            else:
                self.on_toast(f"Voice wake {'listening' if target else 'stopped'}", "good" if target else "muted")
            self.refresh()

        run_bg(self.parent, lambda: self.ctrl.set_voice_listening(target), on_done=_done, name="ui-voice-toggle")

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

        def _done(res: Any) -> None:
            if isinstance(res, dict) and res.get("error"):
                self.on_toast(str(res["error"]), "warn")
            self.refresh()

        run_bg(self.parent, lambda: self.ctrl.trigger_push_to_talk(), on_done=_done, name="ui-ptt-trigger")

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
            mode="drive",
            scope=self.scope_var.get().strip() or "private",
        )
        if isinstance(res, dict) and (res.get("error") or res.get("ok") is False):
            self.on_toast(str(res.get("error") or "Could not start task"), "warn")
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
        self.confirm_banner.pack(fill="x", padx=px(4, self.parent), pady=(0, SPACE_SM), before=self._out_card)

        try:
            dlg, cnt_lbl = build_confirmation_dialog(
                self.parent,
                risk=risk,
                node=node,
                summary=summary,
                deadline_s=self._confirm_deadline_sec,
                on_answer=self._answer_confirm,
            )
            self._confirm_dlg = dlg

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
        if not self._more_expanded:
            self.toggle_more_drawer(True)
        self._select_output_tab("diag")
        if not hasattr(self.ctrl, "run_assistant_doctor"):
            self._set_text(self.diag_box, "Doctor unavailable outside live agent controller.")
            return
        self._set_text(self.diag_box, "Running assistant doctor...")
        run_bg(
            self.parent,
            lambda: self.ctrl.run_assistant_doctor(pick=pick),
            on_done=lambda text: self._set_text(self.diag_box, str(text)),
            on_error=lambda exc: self._set_text(self.diag_box, f"Doctor failed: {exc}"),
            name="ui-assistant-doctor",
        )

    def _refresh_audit(self) -> None:
        self._select_output_tab("diag")
        if not hasattr(self.ctrl, "get_assistant_audit"):
            self._set_text(self.diag_box, "Audit viewer unavailable outside live agent controller.")
            return
        rows = self.ctrl.get_assistant_audit(40) or []
        if not rows:
            self._set_text(self.diag_box, "No assistant audit entries recorded yet.")
            return
        self._set_text(self.diag_box, format_audit_lines(rows))

    def _refresh_feed(self) -> None:
        self._select_output_tab("feed")
        self.refresh()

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
        ui_call(self.parent, self.refresh, delay_ms=delay_ms)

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
            if not self.parent.winfo_exists() or not hasattr(self.ctrl, "get_assistant_snapshot"):
                return
            snap = self.ctrl.get_assistant_snapshot() or {}
        except Exception:
            return
        vst = snap.get("voice") or (self.ctrl.get_voice_state() if hasattr(self.ctrl, "get_voice_state") else {}) or {}
        if not self._mode_synced_from_config:
            self._mode_synced_from_config = True
            self.mode_var.set("drive")
        enabled, needs_cd = self.status_card.update_state(
            snap,
            vst,
            mode="drive",
            scope=self.scope_var.get().strip() or "private",
            confirm_active=self._active_confirm_id is not None,
        )
        self._schedule_switch_countdown(needs_cd)
        self.voice_card.update_state(vst)
        targets = list(snap.get("targets") or ["pc"])
        self.target_combo.configure(values=tuple(targets))
        if self.target_var.get() not in targets and targets:
            self.target_var.set(targets[0])
        self.composer_card._update_summary()
        feed_rows = snap.get("audit")
        if feed_rows is None and hasattr(self.ctrl, "get_assistant_audit"):
            try:
                feed_rows = self.ctrl.get_assistant_audit(20)
            except Exception:
                feed_rows = None
        self._out_card.update_state(snap, feed_rows=feed_rows if isinstance(feed_rows, list) else None)
        mismatch_devices = compute_ai_control_mismatch(self.ctrl, snap, enabled)
        self._mismatch_device_ids = [str(d.get("id") or "") for d in mismatch_devices if d.get("id")]
        if mismatch_devices:
            who = ", ".join(str(d.get("name") or "Phone") for d in mismatch_devices[:2])
            self._perm_warn_lbl.configure(
                text=f"AI Control is OFF for {who} — phone commands will be denied until allowed."
            )
            if not self._perm_warn_banner.winfo_manager():
                self._perm_warn_banner.pack(fill="x", padx=px(4, self.parent), pady=(0, SPACE_SM), before=self._out_card)
        elif self._perm_warn_banner.winfo_manager():
            self._perm_warn_banner.pack_forget()

        pending_cfm = snap.get("pending_confirm")
        if isinstance(pending_cfm, dict) and pending_cfm.get("confirm_id"):
            self.show_confirmation(pending_cfm)
        elif self._active_confirm_id is not None:
            self._close_confirm_popup()
