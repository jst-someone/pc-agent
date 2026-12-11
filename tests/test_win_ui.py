import io
import sys
import time
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

try:
    import tkinter as tk
    from PIL import Image
    _TK_AVAILABLE = True
except Exception:
    _TK_AVAILABLE = False

import win_ui as ui
import tray
from phone_link import hub
import phone_link_ui
import main_app_ui
from pairing import DEFAULT_UI_PREFS
from ui.theme import theme_mgr


class _FakeController:
    def __init__(self, paired: bool, connected: bool = False):
        self._paired = paired
        self._connected = connected
        self._ui_prefs = dict(DEFAULT_UI_PREFS)

    def is_paired(self):
        return self._paired

    def is_connected(self):
        return self._connected

    def get_connected_names(self):
        return ["Pixel 8"] if self._connected else []

    def get_connection_details(self):
        if not self._connected:
            return {"connected": False, "ip": "-", "via": "-", "connected_at": "-", "name": ""}
        return {"connected": True, "ip": "192.168.1.44", "via": "LAN", "connected_at": "11:20:00", "name": "Pixel 8"}

    def get_transfer_stats(self):
        return {"active": 0, "total": 2}

    def get_ui_prefs(self):
        return dict(self._ui_prefs)

    def update_ui_prefs(self, patch=None, **kw):
        if patch:
            self._ui_prefs.update(patch)
        self._ui_prefs.update(kw)
        return dict(self._ui_prefs)

    def reset_ui_prefs(self):
        self._ui_prefs = dict(DEFAULT_UI_PREFS)
        return dict(self._ui_prefs)

    def get_pairing_info(self):
        return {
            "pin": "123456",
            "pairing_left": 90,
            "pc_name": "TEST-PC",
            "pc_id": "test-pc-id",
            "ips": ["192.168.1.50"],
            "port": 8765,
            "tls_enabled": True,
            "cert_fp": "ab" * 32,
            "relay_url": "",
            "relay_state": "Disabled",
            "e2e_key": "",
        }

    def get_devices(self):
        return [{"id": "d1", "name": "Pixel 8", "preset": "Standard", "last_seen": "now", "expires_label": "Never"}] if self._paired else []

    def get_security(self):
        return {"require_approval": True, "default_preset": "standard", "default_expiry_days": 0, "file_read_only": False, "allowed_folders": []}

    def get_activity(self, limit=80):
        return [{"ts": "10:00", "kind": "agent_start", "detail": "Started"}]

    def get_hosting_enabled(self):
        return True

    def get_keep_awake(self):
        return False

    def get_classic_menu(self):
        return False

    def get_downloads_dir(self):
        return Path(".")

    def open_pairing_window(self):
        return 120

    def set_relay_url(self, _u):
        pass

    def update_security(self, **_kw):
        pass

    def set_device_perms(self, _d, _p):
        pass

    def revoke_device(self, _d):
        pass

    def revoke_all(self):
        pass

    def deduplicate_devices(self):
        return 2

    def disconnect_clients(self):
        pass

    def toggle_hosting(self):
        pass

    def toggle_keep_awake(self):
        return True

    def toggle_classic_menu(self):
        pass

    def pick_and_send_files(self):
        pass

    def open_mobile_viewer(self):
        pass

    def test_notification(self):
        pass

    def restart_agent(self):
        pass

    def quit_agent(self):
        pass


class WinUiTests(unittest.TestCase):
    def test_initials_and_avatar_color(self):
        self.assertEqual(ui.initials_of("Asha Patel"), "AP")
        self.assertEqual(ui.initials_of("Rahul"), "RA")
        self.assertEqual(ui.initials_of("+91 9876543210"), "10")
        self.assertEqual(ui.initials_of(""), "?")
        c1 = ui.avatar_color("Asha")
        c2 = ui.avatar_color("Asha")
        self.assertEqual(c1, c2)
        self.assertTrue(c1.startswith("#"))

    def test_tray_make_icon_and_minimal_menu(self):
        green = tray._make_icon("green")
        gray = tray._make_icon("gray")
        self.assertEqual(green.size, (64, 64))
        self.assertEqual(gray.size, (64, 64))
        opened = []
        t = tray.TrayIcon(on_quit=lambda: None, on_open_app=lambda v=None: opened.append(v or "dashboard"))
        self.assertFalse(t._connected)
        t._open_app()
        self.assertEqual(opened, ["dashboard"])

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter/Pillow required")
    def test_main_app_smart_routing_responsive_and_theme_switch(self):
        try:
            probe = tk.Tk()
            probe.destroy()
        except tk.TclError:
            self.skipTest("No display available")

        w1 = main_app_ui.RemotePCAppWindow(_FakeController(paired=False))
        w1.root.withdraw()
        self.assertEqual(w1.active_view, "pairing")
        w1._switch_view("settings")
        w1.root.update()
        w1.destroy()

        w2 = main_app_ui.RemotePCAppWindow(_FakeController(paired=True, connected=True))
        w2.root.withdraw()
        self.assertEqual(w2.active_view, "dashboard")
        for view in ("pairing", "phone", "messages", "calls", "photos", "devices", "activity", "settings"):
            w2._switch_view(view)
            w2.root.update()

        # Verify responsive breakpoints across compact & wide windows
        w2._apply_responsive_shell(520, 420)
        w2.dashboard_page._relayout(420)
        w2.pairing_page._relayout(420)
        w2.devices_page._on_resize(420)
        w2.activity_page._relayout(420)
        w2.settings_page._relayout(420)
        self.assertTrue(w2._sidebar_compact)
        self.assertEqual(w2._hdr_compact, 2)
        self.assertEqual(w2.dashboard_page._cols_mode, 1)
        self.assertTrue(w2.pairing_page._stacked)
        self.assertTrue(w2.settings_page._narrow)
        w2._on_deduplicate_devices()

        # Verify live Light -> Dark theme toggle rebuilds cleanly while preserving active view
        w2._switch_view("settings")
        w2._quick_toggle_theme()
        self.assertEqual(theme_mgr.theme_name, "light")
        self.assertEqual(w2.active_view, "settings")
        w2._quick_toggle_theme()
        self.assertEqual(theme_mgr.theme_name, "dark")

        w2._apply_responsive_shell(1140, 740)
        self.assertFalse(w2._sidebar_compact)
        w2.destroy()

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter/Pillow required")
    def test_phone_link_window_renders_mobile_screens(self):
        try:
            probe = tk.Tk()
            probe.destroy()
        except tk.TclError:
            self.skipTest("No display available")

        buf = io.BytesIO()
        Image.new("RGB", (200, 200), (37, 99, 235)).save(buf, format="JPEG")
        jpg = buf.getvalue()

        prev_state = (
            hub.connected, dict(hub.status), list(hub.threads),
            dict(hub.messages), dict(hub.call_state), list(hub.calls),
            list(hub.photos), dict(hub.thumbs),
        )
        try:
            now = int(time.time() * 1000)
            hub.connected = True
            hub.status = {
                "model": "Pixel 8", "android": "14", "battery": 82, "charging": True,
                "network": "wifi", "ringer": "normal", "dnd": False, "finding": False,
                "features": {"sms": True, "send_sms": True, "calls": True, "call_control": True, "photos": True},
            }
            hub.threads = [{"address": "+911234", "name": "Asha", "snippet": "Hi!", "date": now, "unread": 1}]
            hub.messages = {"+911234": [{"id": 1, "body": "Hi!", "date": now, "out": False}]}
            hub.call_state = {"state": "ringing", "number": "+911234", "name": "Asha"}
            hub.calls = [{"number": "+911234", "name": "Asha", "kind": "incoming", "date": now, "duration": 60}]
            hub.photos = [{"id": 7, "name": "pic.jpg", "date": now, "size": 102400}]
            hub.thumbs = {7: jpg}

            win = phone_link_ui._PhoneLinkWindow(None)
            win.root.withdraw()
            for tab in ("phone", "messages", "calls", "photos"):
                win._select_tab(tab)
                win.root.update()
            win.selected_address = "+911234"
            win._select_tab("messages")
            win._refresh_conversation()
            win.selected_photo = 7
            win._select_tab("photos")
            win._refresh_photos()
            win.views._relayout_messages(520)
            win.views._relayout_calls(520)
            win.views._relayout_photos(520)
            win.root.update()
            self.assertTrue(win.views._msg_narrow)
            self.assertTrue(win.views._calls_narrow)
            self.assertTrue(win.views._photos_narrow)
            win._close()
        finally:
            (
                hub.connected, hub.status, hub.threads, hub.messages,
                hub.call_state, hub.calls, hub.photos, hub.thumbs,
            ) = prev_state


if __name__ == "__main__":
    unittest.main()
