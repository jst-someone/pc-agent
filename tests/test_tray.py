import re
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import tray


class TrayTests(unittest.TestCase):
    def test_tray_icons_and_status_lines(self):
        green = tray._make_icon("green")
        gray = tray._make_icon("gray")
        self.assertEqual(green.size, (64, 64))
        self.assertEqual(gray.size, (64, 64))

        opened_views = []
        shown_pins = []
        quit_calls = []

        t = tray.TrayIcon(
            on_quit=lambda: quit_calls.append(True),
            on_open_app=lambda view=None: opened_views.append(view),
            get_pin=lambda: "482910",
            on_show_pin=lambda: shown_pins.append(True),
        )
        self.assertFalse(t._connected)
        self.assertIn("Disconnected", t._status_line())
        pin_label = t._pin_line()
        self.assertEqual(pin_label, "Show pairing PIN…")
        self.assertNotIn("482910", pin_label)
        self.assertIsNone(re.search(r"\d{6}", pin_label))

        t.set_connected(True, "Pixel 8")
        self.assertTrue(t._connected)
        self.assertIn("Connected", t._status_line())
        self.assertIn("Pixel 8", t._device_line())

        t._open_app("messages")
        t._open_app("settings")
        t._show_pin()
        t._quit()

        self.assertEqual(opened_views, ["messages", "settings"])
        self.assertEqual(shown_pins, [True])
        self.assertEqual(quit_calls, [True])

    def test_balloon_click_opens_notification_view(self):
        opened_views = []
        t = tray.TrayIcon(
            on_quit=lambda: None,
            on_open_app=lambda view=None: opened_views.append(view),
        )
        t.notify("New SMS", "Hello", view="messages")
        if hasattr(t.icon, "_on_notify"):
            t.icon._on_notify(0, 0x0405)  # NIN_BALLOONUSERCLICK
            t.icon._on_notify(0, 0x0203)  # WM_LBUTTONDBLCLK
            self.assertEqual(opened_views, ["messages", "dashboard"])


if __name__ == "__main__":
    unittest.main()
