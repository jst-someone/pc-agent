"""Milestone 4.1 tests: ui.px scaling, Tk scaling sync, WM_DPICHANGED handling, auto-sized dialogs, and responsive wrap."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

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

import ui
from ui.components import bind_responsive_wrap
from ui.theme import sync_tk_scaling, theme_mgr
from ui.window_manager import auto_size_dialog


class Phase4ScalingAndDialogTests(unittest.TestCase):
    def test_px_helper_and_tk_scaling_sync(self) -> None:
        self.assertEqual(ui.px(100, scale=1.0), 100)
        self.assertEqual(ui.px(100, scale=1.25), 125)
        self.assertEqual(ui.px(100, scale=1.5), 150)
        self.assertEqual(ui.px(100, scale=2.0), 200)
        self.assertEqual(theme_mgr.px(100, scale=1.5), 150)
        self.assertEqual(ui.px(0, scale=1.5), 0)

        if not _TK_AVAILABLE:
            return
        root = tk.Tk()
        root.withdraw()
        try:
            scale_150 = sync_tk_scaling(root, dpi=144)
            self.assertEqual(scale_150, 1.5)
            self.assertAlmostEqual(float(root.tk.call("tk", "scaling")), 2.0, places=2)
            self.assertEqual(ui.px(200, root), 300)

            scale_200 = sync_tk_scaling(root, dpi=192)
            self.assertEqual(scale_200, 2.0)
            self.assertAlmostEqual(float(root.tk.call("tk", "scaling")), 192.0 / 72.0, delta=0.02)
            self.assertEqual(ui.px(200, root), 400)
        finally:
            root.destroy()

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter required")
    def test_auto_size_dialog_clamps_to_monitor_centers_and_binds_escape(self) -> None:
        root = tk.Tk()
        root.geometry("800x600+50+40")
        root.withdraw()
        try:
            dlg = tk.Toplevel(root)
            dlg.withdraw()
            cancelled = []
            long_msg = "Long dialog line word " * 80
            lbl = tk.Label(dlg, text=long_msg, wraplength=420, justify="left")
            lbl.pack(fill="x", padx=16, pady=16)

            with mock.patch("ui.window_manager.get_monitor_work_area", return_value=(100, 50, 900, 650)):
                w, h, x, y = auto_size_dialog(
                    dlg,
                    root,
                    min_w=340,
                    min_h=160,
                    max_frac=0.85,
                    resizable=True,
                    bind_esc=True,
                    on_cancel=lambda: (cancelled.append(True), dlg.destroy()),
                )

            # Clamped to 85% of (800 x 600) monitor work area -> max 680 x 510
            self.assertLessEqual(w, 680)
            self.assertLessEqual(h, 510)
            self.assertGreaterEqual(x, 108)
            self.assertGreaterEqual(y, 58)
            self.assertEqual(dlg.resizable(), (True, True))

            # Esc closes dialog cleanly
            dlg.deiconify()
            dlg.update()
            dlg.focus_force()
            dlg.event_generate("<Escape>")
            dlg.update()
            self.assertEqual(cancelled, [True])
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter required")
    def test_bind_responsive_wrap_and_wm_dpichanged_callback(self) -> None:
        from main_app_ui import RemotePCAppWindow
        from tests.test_win_ui import _FakeController

        w = RemotePCAppWindow(_FakeController(paired=True, connected=True))
        w.root.withdraw()
        try:
            # Responsive wrap helper binds Configure on container
            probe_win = tk.Toplevel(w.root)
            probe_win.geometry("520x180+60+60")
            host = tk.Frame(probe_win, width=500, height=120)
            host.pack(fill="both", expand=True)
            lbl = tk.Label(host, text="Sample long text", wraplength=100)
            lbl.pack(fill="x")
            bind_responsive_wrap(lbl, host, margin_px=40, min_wrap=120)
            probe_win.update()
            self.assertGreaterEqual(int(lbl.cget("wraplength")), ui.px(120, lbl))
            probe_win.destroy()

            # WM_DPICHANGED callback rescales minsize & sidebar metrics cleanly
            w._manual_sidebar_compact = False
            with mock.patch("ui.app_shell.get_monitor_work_area", return_value=(0, 0, 2560, 1440)):
                w._on_dpi_changed(1.5, (10, 20, 1150, 820))
            mw, mh = w.root.minsize()
            self.assertEqual((mw, mh), (int(round(720 * 1.5)), int(round(520 * 1.5))))
            self.assertGreaterEqual(int(w.sidebar.cget("width")), 280)
        finally:
            w.destroy()


if __name__ == "__main__":
    unittest.main()
