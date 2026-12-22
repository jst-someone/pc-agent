"""Milestone 4.3 tests: WCAG AA theme contrast, focus/keyboard UX, and modular AssistantPage."""
from __future__ import annotations

import os
import sys
import tkinter as tk
import unittest

PC_AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PC_AGENT_DIR not in sys.path:
    sys.path.insert(0, PC_AGENT_DIR)

from ui.components import ConfirmDialog, FluentButton, StatusBadge, ToggleSwitch, tone_glyph
from ui.pages.assistant import AssistantPage
from ui.pages.assistant_parts import build_confirmation_dialog, resolve_assistant_state
from ui.theme import ACCENT_PRESETS, build_palette, theme_mgr


def _rel_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    rgb = [int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(fg: str, bg: str) -> float:
    l1, l2 = _rel_luminance(fg), _rel_luminance(bg)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


class _FakeAssistantCtrl:
    def get_assistant_snapshot(self):
        return {
            "master_switch": {"enabled": True, "remaining_s": 900},
            "budget": {"requests": 4, "daily_request_budget": 500, "total_tokens": 1200},
            "voice": {
                "listening": False,
                "muted": False,
                "state": "wake_unavailable",
                "wake_phrase": "hey onyx",
                "wake_unavailable": True,
                "unavailable_reason": "Bundled ONNX wake model missing — Push-to-Talk active.",
            },
            "targets": ["pc", "phone"],
            "latest_task": {
                "state": "planning",
                "prompt": "Check CPU usage",
                "summary": "Checking CPU load...",
                "steps": ["1. Gather CPU counters"],
            },
            "audit": [
                {"ts": "2026-12-21T10:15:00", "event": "task_start", "decision": "allow", "risk": "R0", "summary": "Check CPU usage"}
            ],
        }

    def get_voice_state(self):
        return self.get_assistant_snapshot()["voice"]

    def get_devices(self):
        return []

    def get_connection_details(self):
        return {"connected": False}

    def get_wake_settings(self):
        return {"wake_phrase": "hey onyx", "wake_sensitivity": 0.6, "input_device": ""}

    def get_wake_training_count(self):
        return 0

    def train_wake_sample(self, *_a, **_kw):
        return {"ok": True, "count": 1}

    def run_assistant_task(self, *_a, **_kw):
        return {"ok": True}

    def stop_assistant(self):
        return True

    def set_assistant_enabled(self, *_a, **_kw):
        return True


class Phase4AccessibilityAndAssistantUITest(unittest.TestCase):
    def test_wcag_aa_contrast_across_both_themes_and_all_accents(self):
        for mode in ("dark", "light"):
            for preset in ACCENT_PRESETS:
                p = build_palette(mode, preset)
                pairs = [
                    ("FG on BG", p.FG, p.BG),
                    ("FG on CARD", p.FG, p.CARD),
                    ("MUTED on SURFACE", p.MUTED, p.SURFACE),
                    ("MUTED on CARD", p.MUTED, p.CARD),
                    ("SUBTLE on SURFACE", p.SUBTLE, p.SURFACE),
                    ("SUBTLE on CARD", p.SUBTLE, p.CARD),
                    ("PRIMARY_FG on PRIMARY", p.PRIMARY_FG, p.PRIMARY),
                    ("PRIMARY_FG on PRIMARY_HOVER", p.PRIMARY_FG, p.PRIMARY_HOVER),
                    ("ACCENT on ACCENT_SOFT", p.ACCENT, p.ACCENT_SOFT),
                    ("ACCENT on CARD", p.ACCENT, p.CARD),
                    ("GOOD on GOOD_BG", p.GOOD, p.GOOD_BG),
                    ("WARN on WARN_BG", p.WARN, p.WARN_BG),
                    ("BAD_FG on BAD_BG", p.BAD_FG, p.BAD_BG),
                    ("BAD on BAD_BG", p.BAD, p.BAD_BG),
                    ("BAD_FG on danger hover", p.BAD_FG, "#7F1D1D" if p.is_dark else "#FECACA"),
                ]
                for label, fg, bg in pairs:
                    ratio = _contrast_ratio(fg, bg)
                    self.assertGreaterEqual(
                        ratio,
                        4.5,
                        msg=f"{mode}/{preset} {label} contrast {ratio:.2f} < 4.5 ({fg} vs {bg})",
                    )

    def test_focus_rings_keyboard_activation_and_esc_close(self):
        root = tk.Tk()
        root.geometry("320x200+4000+4000")
        try:
            clicked = []
            btn = FluentButton(root, "Action", lambda: clicked.append("btn"), variant="primary")
            btn.pack()
            toggled = []
            sw = ToggleSwitch(root, "Wake", command=lambda v: toggled.append(v))
            sw.pack()
            root.update()

            self.assertGreaterEqual(int(btn.cget("highlightthickness")), 2)
            self.assertTrue(bool(btn.cget("takefocus")))
            btn.focus_force()
            root.update()
            self.assertEqual(btn.cget("highlightbackground"), theme_mgr.palette.ACCENT)
            btn.event_generate("<space>")
            btn.event_generate("<Return>")
            root.update()
            self.assertEqual(len(clicked), 2)

            self.assertGreaterEqual(int(sw.canvas.cget("highlightthickness")), 2)
            sw.canvas.focus_force()
            root.update()
            self.assertEqual(sw.canvas.cget("highlightbackground"), theme_mgr.palette.ACCENT)
            sw.canvas.event_generate("<space>")
            sw.canvas.event_generate("<Return>")
            root.update()
            self.assertEqual(toggled, [True, False])

            # Confirmation dialog and ConfirmDialog.ask both close on <Escape>
            cancelled = []
            dlg, _cnt = build_confirmation_dialog(
                root,
                risk="R2",
                node="pc",
                summary="Run shell step?",
                deadline_s=30,
                on_answer=lambda ok: cancelled.append(ok),
            )
            dlg.update()
            dlg.focus_force()
            dlg.update()
            dlg.event_generate("<Escape>")
            dlg.update()
            self.assertEqual(cancelled, [False])
            dlg.destroy()

            def _send_esc_to_child():
                for child in root.winfo_children():
                    if isinstance(child, tk.Toplevel):
                        child.update()
                        child.focus_force()
                        child.update()
                        child.event_generate("<Escape>")
                        break

            root.after(60, _send_esc_to_child)
            self.assertFalse(ConfirmDialog.ask(root, "Delete?", "Proceed?"))
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_assistant_page_modular_components_states_and_collapsible_settings(self):
        # Verify file modularization size boundary
        assistant_path = os.path.join(PC_AGENT_DIR, "ui", "pages", "assistant.py")
        with open(assistant_path, "r", encoding="utf-8") as fh:
            line_count = sum(1 for _ in fh)
        self.assertLess(line_count, 500, f"assistant.py should stay modular (<500 lines), got {line_count}")

        # Verify state mapping covers idle/listening/thinking/acting/confirm
        expected = {
            ("idle", "idle", False): ("Idle", "neutral"),
            ("idle", "listening", False): ("Listening", "good"),
            ("planning", "idle", False): ("Thinking", "info"),
            ("running", "idle", False): ("Acting", "info"),
            ("idle", "idle", True): ("Confirm", "warn"),
        }
        for (ls, vs, cfm), want in expected.items():
            self.assertEqual(resolve_assistant_state(ls, vs, confirm_active=cfm), want)

        root = tk.Tk()
        root.withdraw()
        try:
            badge = StatusBadge(root, "Thinking", tone="info", prefix_glyph=True)
            self.assertIn(tone_glyph("info"), badge.cget("text"))
            self.assertIn("Thinking", badge.cget("text"))

            page = AssistantPage(root, _FakeAssistantCtrl(), on_toast=lambda *_: None)
            root.update_idletasks()

            # Non-color state glyph + wake reason + live transcript + activity feed
            self.assertIn("Thinking", page.state_pill.cget("text"))
            self.assertIn(tone_glyph("info"), page.state_pill.cget("text"))
            self.assertIn("Push-to-Talk", page.voice_card.reason_lbl.cget("text"))
            self.assertIn("Check CPU usage", page.transcript_lbl.cget("text"))
            self.assertIn("Checking CPU load", page.transcript_lbl.cget("text"))
            self.assertIn("task_start", page.feed_box.get("1.0", "end"))

            # Collapsible Task Options starts collapsed and expands on toggle
            self.assertFalse(bool(page.composer_card.settings_panel.winfo_manager()))
            self.assertTrue(page.toggle_settings(True))
            self.assertTrue(bool(page.composer_card.settings_panel.winfo_manager()))
            self.assertFalse(page.toggle_settings(False))
            self.assertFalse(bool(page.composer_card.settings_panel.winfo_manager()))
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
