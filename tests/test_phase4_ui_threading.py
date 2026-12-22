"""Milestone 4.2 tests: ui_call thread marshaller, assert_ui_thread, and UiStallWatchdog (< 500 ms)."""
from __future__ import annotations

import logging
from pathlib import Path
import re
import sys
import threading
import time
import unittest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

try:
    import tkinter as tk

    _probe = tk.Tk()
    _probe.withdraw()
    _probe.destroy()
    _TK_AVAILABLE = True
except Exception:
    tk = None
    _TK_AVAILABLE = False

from ui.threading_utils import (
    UiStallWatchdog,
    assert_ui_thread,
    is_ui_thread,
    register_ui_root,
    run_bg,
    ui_call,
    unregister_ui_root,
)


class Phase4UiThreadingTests(unittest.TestCase):
    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter required")
    def test_ui_call_marshals_off_thread_and_rejects_after_destroy(self) -> None:
        root = tk.Tk()
        root.withdraw()
        register_ui_root(root)
        try:
            assert_ui_thread("test_root")
            seen_threads: list[bool] = []
            done_ev = threading.Event()

            def _bg_work() -> str:
                self.assertFalse(is_ui_thread())
                with self.assertRaises(RuntimeError):
                    assert_ui_thread("illegal_worker_touch")
                return "ok_from_worker"

            def _on_done(val: str) -> None:
                seen_threads.append(is_ui_thread() and val == "ok_from_worker")
                done_ev.set()

            run_bg(root, _bg_work, on_done=_on_done, name="test-marshal")
            deadline = time.monotonic() + 2.0
            while not done_ev.is_set() and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            self.assertEqual(seen_threads, [True])
        finally:
            unregister_ui_root(root)
            root.destroy()

        # After destroy/unregister, ui_call rejects safely without touching Tcl
        self.assertFalse(ui_call(root, lambda: None))

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter required")
    def test_watchdog_logs_stall_over_500ms_and_zero_stalls_during_slow_bg_work(self) -> None:
        from ui.pages.assistant import AssistantPage

        root = tk.Tk()
        root.withdraw()
        register_ui_root(root)
        stalls: list[float] = []
        wd = UiStallWatchdog(root, interval_ms=50, threshold_ms=500.0, on_stall=stalls.append)
        wd.start()
        try:
            class _SlowCtrl:
                def get_assistant_snapshot(self):
                    return {"master_switch": {"enabled": False, "remaining_s": None}, "voice": {"state": "idle"}, "targets": ["pc"]}

                def get_voice_state(self):
                    return {"listening": False, "muted": False, "state": "idle", "detail": ""}

                def get_assistant_audit(self, limit=40):
                    return []

                def run_assistant_doctor(self, pick=False):
                    time.sleep(0.65)
                    return "Doctor OK after async delay"

            page = AssistantPage(root, _SlowCtrl(), on_toast=lambda *a: None)
            # Slow doctor work (>500ms) runs off-thread so UI watchdog sees ZERO >500ms stalls
            page._run_doctor(pick=False)
            deadline = time.monotonic() + 1.5
            while "Doctor OK" not in page.diag_box.get("1.0", "end") and time.monotonic() < deadline:
                root.update()
                time.sleep(0.02)
            self.assertIn("Doctor OK", page.diag_box.get("1.0", "end"))
            self.assertEqual(stalls, [])

            # Inject an intentional 560ms UI-thread block and verify watchdog logs & records it
            with self.assertLogs("ui.threading", level=logging.WARNING) as cm:
                time.sleep(0.56)
                root.update()
            self.assertTrue(any("UI thread stall detected" in m for m in cm.output))
            self.assertGreaterEqual(len(stalls), 1)
            self.assertGreater(wd.max_stall_ms, 500.0)
        finally:
            wd.stop()
            unregister_ui_root(root)
            root.destroy()

    def test_no_worker_threads_call_tk_directly_in_ui_package(self) -> None:
        # Ensures migrated UI pages/bars route background callbacks through ui_call / run_bg
        ui_dir = ROOT_DIR / "ui"
        for py in ui_dir.rglob("*.py"):
            if py.name == "threading_utils.py":
                continue
            txt = py.read_text(encoding="utf-8")
            self.assertNotIn("threading.Thread(", txt, msg=f"Direct threading.Thread found in {py}; use run_bg()")


if __name__ == "__main__":
    unittest.main()
