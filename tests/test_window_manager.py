import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

try:
    import tkinter as tk
    _TK_AVAILABLE = True
except Exception:
    _TK_AVAILABLE = False

from ui.window_manager import WindowManager, WindowState, clamp_bounds_to_screen


class _DummyRoot:
    def __init__(self, sw=1920, sh=1080):
        self._sw = sw
        self._sh = sh

    def winfo_screenwidth(self):
        return self._sw

    def winfo_screenheight(self):
        return self._sh


class WindowManagerTests(unittest.TestCase):
    def test_clamp_bounds_keeps_offscreen_window_visible(self):
        dummy = _DummyRoot(1366, 768)
        w, h, x, y = clamp_bounds_to_screen(dummy, 900, 620, x=4000, y=2500)
        self.assertEqual((w, h), (900, 620))
        self.assertLessEqual(x, 1366 - 120)
        self.assertLessEqual(y, 768 - 90)
        w2, h2, _, _ = clamp_bounds_to_screen(dummy, 300, 200)
        self.assertEqual((w2, h2), (480, 380))

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter required")
    def test_minimize_vs_close_to_tray_and_restore(self):
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("No display available")

        saved = []
        wm = WindowManager(
            root,
            remember_geometry=True,
            close_to_tray=True,
            minimize_to_tray=False,
            initial_bounds={"w": 920, "h": 620, "x": 80, "y": 60, "maximized": False},
            on_save_bounds=lambda b: saved.append(b),
        )
        root.update_idletasks()
        self.assertEqual(wm.state, WindowState.VISIBLE)
        self.assertTrue(wm.is_ui_active())

        # Native minimize sets MINIMIZED (not HIDDEN_TO_TRAY)
        wm.minimize()
        root.update_idletasks()
        self.assertEqual(wm.state, WindowState.MINIMIZED)
        self.assertFalse(wm.is_ui_active())

        # Restore back to VISIBLE with saved geometry preserved
        wm.restore(bring_to_front=False)
        root.update_idletasks()
        self.assertEqual(wm.state, WindowState.VISIBLE)
        self.assertTrue(wm.is_ui_active())
        self.assertEqual(wm.current_bounds_payload()["w"], 920)
        self.assertEqual(wm.current_bounds_payload()["h"], 620)

        # Close request hides to tray (separate from minimize)
        wm.handle_close_request()
        root.update_idletasks()
        self.assertEqual(wm.state, WindowState.HIDDEN_TO_TRAY)
        self.assertFalse(wm.is_ui_active())

        # Tray restore brings it back cleanly
        wm.restore(bring_to_front=False)
        root.update_idletasks()
        self.assertEqual(wm.state, WindowState.VISIBLE)

        # Opt-in minimize_to_tray redirects minimize() to tray
        wm.update_preferences(minimize_to_tray=True)
        wm.minimize()
        self.assertEqual(wm.state, WindowState.HIDDEN_TO_TRAY)

        wm.cleanup()
        root.destroy()
        self.assertTrue(len(saved) >= 1)


if __name__ == "__main__":
    unittest.main()
