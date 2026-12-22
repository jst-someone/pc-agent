"""Milestone 4.4 tests: UI snapshot matrix bounds/clipping validation & scripted voice-task stall gate."""
from __future__ import annotations

import os
import sys
import time
import unittest

PC_AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PC_AGENT_DIR not in sys.path:
    sys.path.insert(0, PC_AGENT_DIR)

from tools.ui_snapshots import SnapshotController, run_snapshot_matrix
from ui.app_shell import AppShell


class _ScriptedVoiceController(SnapshotController):
    """Fake controller simulating multi-stage voice/STT/plan/confirm timings on background threads."""

    def __init__(self) -> None:
        super().__init__(theme="dark")
        self.events: list[str] = []
        self._confirm_data = None
        self._task_state = "idle"
        self._summary = ""
        self._steps: list[str] = []

    def set_voice_listening(self, listening: bool):
        time.sleep(0.12)
        self.events.append(f"voice:{listening}")
        return {"ok": True, "listening": listening}

    def trigger_push_to_talk(self):
        time.sleep(0.18)
        self.events.append("ptt_captured")
        self._task_state = "waiting_confirm"
        self._summary = "Prepared action: open Notepad."
        self._steps = ["1. Captured voice prompt", "2. Planned Notepad launch [R2]"]
        self._confirm_data = {
            "confirm_id": "cfm-scripted-1",
            "risk": "R2",
            "node": "pc",
            "summary": "Open Notepad.exe?",
            "countdown_s": 15,
        }
        return {"ok": True}

    def run_assistant_task(self, text: str, **kw):
        self.events.append(f"run:{text}")
        self._task_state = "running"
        return {"ok": True}

    def reply_assistant_confirm(self, cid: str, approve: bool):
        self.events.append(f"confirm:{cid}:{approve}")
        self._confirm_data = None
        self._task_state = "done" if approve else "stopped"
        self._summary = "Opened Notepad." if approve else "Cancelled by user."
        self._steps.append("3. Executed Notepad launch" if approve else "3. Cancelled")
        return True

    def get_assistant_snapshot(self):
        snap = super().get_assistant_snapshot()
        snap["latest_task"] = {
            "state": self._task_state,
            "prompt": "Open Notepad please",
            "summary": self._summary,
            "steps": list(self._steps),
        }
        if self._confirm_data is not None:
            snap["pending_confirm"] = dict(self._confirm_data)
        return snap


class Phase4SnapshotsAndAcceptanceTests(unittest.TestCase):
    def test_ui_snapshots_zero_overflow_or_clipped_text_across_scales_sizes_and_themes(self):
        res = run_snapshot_matrix(
            scales=(1.0, 1.25, 1.5, 2.0),
            sizes=("min", "default"),
            themes=("dark", "light"),
            out_dir=None,
        )
        self.assertGreaterEqual(res["checks"], 160)
        self.assertEqual(res["issues"], [], msg="\n".join(res["issues"][:20]))

    def test_scripted_voice_task_has_no_tk_stall_over_500ms(self):
        ctrl = _ScriptedVoiceController()
        shell = AppShell(ctrl, initial_view="assistant", start_hidden=True)
        try:
            root = shell.root
            page = shell.assistant_page
            shell.switch_view("assistant")
            shell.stall_watchdog.stalls.clear()
            shell.stall_watchdog.max_stall_ms = 0.0

            t_end = time.monotonic() + 2.0
            page._toggle_voice()
            page._trigger_ptt()

            # Pump UI event loop like mainloop while async PTT + confirmation settle
            confirmed = False
            while time.monotonic() < t_end:
                root.update()
                if not confirmed and page._active_confirm_id == "cfm-scripted-1":
                    page._answer_confirm(True)
                    confirmed = True
                if confirmed and "confirm:cfm-scripted-1:True" in ctrl.events and ctrl._task_state == "done":
                    page.refresh()
                    root.update()
                    break
                time.sleep(0.015)

            self.assertIn("voice:False", ctrl.events)
            self.assertIn("ptt_captured", ctrl.events)
            self.assertTrue(confirmed)
            self.assertEqual(ctrl._task_state, "done")
            self.assertEqual(
                shell.stall_watchdog.stalls,
                [],
                msg=f"Detected UI stalls > 500ms during voice task: {shell.stall_watchdog.stalls}",
            )
            self.assertLess(shell.stall_watchdog.max_stall_ms, 500.0)
        finally:
            try:
                shell.stall_watchdog.stop()
            except Exception:
                pass
            try:
                shell.root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
