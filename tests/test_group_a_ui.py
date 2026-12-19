import json
import sys
import tempfile
import time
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

import phone_link
import phone_link_ui
from tests.test_win_ui import _FakeController
from ui.components import friendly_device_name
from ui.pages.activity import collapse_activity_events, friendly_event_label


class _RichFakeController(_FakeController):
    def __init__(self, *, paired: bool = True, connected: bool = True, ai_perm: bool = True):
        super().__init__(paired=paired, connected=connected)
        self._ai_perm = ai_perm
        self._security = {
            "require_approval": True,
            "default_preset": "standard",
            "default_expiry_days": 0,
            "file_read_only": False,
            "allowed_folders": [],
        }

    def get_connected_names(self):
        return ["Xiaomi 2311DRN14I"] if self._connected else []

    def get_devices(self):
        if not self._paired:
            return []
        return [
            {
                "id": "d1",
                "name": "Xiaomi 2311DRN14I",
                "preset": "Standard",
                "last_seen": "now",
                "expires_label": "Never",
                "permissions": {
                    "view_screen": True,
                    "input": True,
                    "files": True,
                    "terminal": False,
                    "ai_control": self._ai_perm,
                },
            }
        ]

    def get_security(self):
        return dict(self._security)

    def update_security(self, **kw):
        self._security.update(kw)

    def get_downloads_dir(self):
        return Path(tempfile.gettempdir())

    def get_activity(self, limit=80):
        return [
            {"ts": "10:00:01", "kind": "agent_start", "detail": "PC Helper started"},
            {"ts": "10:01:00", "kind": "session_start", "detail": "Phone connected"},
            {"ts": "10:01:05", "kind": "session_end", "detail": "Phone disconnected"},
            {"ts": "10:01:10", "kind": "session_start", "detail": "Phone connected"},
            {"ts": "10:02:00", "kind": "network_online", "detail": "Network restored"},
        ]

    def get_assistant_snapshot(self):
        return {"master_switch": {"enabled": True, "remaining_s": None}, "mode": "dry-run"}


class GroupAUITests(unittest.TestCase):
    def test_friendly_device_name_and_otp_masking(self):
        title, sub = friendly_device_name("Xiaomi 2311DRN14I")
        self.assertEqual(title, "Xiaomi Phone")
        self.assertEqual(sub, "Model: Xiaomi 2311DRN14I")

        masked1 = phone_link.mask_otp_codes("Use 923022 as your One Time Password for login.")
        self.assertNotIn("923022", masked1)
        self.assertIn("••••••", masked1)

        masked2 = phone_link.mask_otp_codes("684741 is your OTP. Valid for 10 mins.")
        self.assertNotIn("684741", masked2)

        normal = phone_link.mask_otp_codes("Your bill is Rs 1499 on 17 Dec 2026.")
        self.assertEqual(normal, "Your bill is Rs 1499 on 17 Dec 2026.")

    def test_activity_friendly_labels_and_flapping_collapse(self):
        self.assertEqual(friendly_event_label("session_start"), "Connected")
        self.assertEqual(friendly_event_label("session_end"), "Disconnected")
        self.assertEqual(friendly_event_label("network_online"), "Network online")

        grouped = collapse_activity_events([
            {"ts": "10:01", "kind": "session_start", "detail": "Phone connected"},
            {"ts": "10:02", "kind": "session_end", "detail": "Phone disconnected"},
            {"ts": "10:03", "kind": "session_start", "detail": "Phone connected"},
            {"ts": "10:04", "kind": "file_upload", "detail": "photo.jpg"},
        ])
        self.assertEqual(len(grouped), 2)
        self.assertEqual(grouped[0]["count"], 3)
        self.assertTrue(grouped[0]["flapping"])
        self.assertEqual(grouped[1]["kind"], "file_upload")

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter unavailable")
    def test_pairing_hidden_by_default_assistant_and_devices_security(self):
        import main_app_ui

        ctrl = _RichFakeController(paired=True, connected=True, ai_perm=False)
        win = main_app_ui.RemotePCAppWindow(ctrl, start_hidden=True)
        try:
            win.refresh_all()

            # Item 1 & 26: Sidebar uses short labels and no duplicate status card
            self.assertEqual(win._nav_items["devices"]["text"].cget("text").strip(), "Devices")
            self.assertEqual(win._nav_items["pairing"]["text"].cget("text").strip(), "Pairing")
            self.assertFalse(hasattr(win, "side_status_card"))

            # Item 4: Friendly device name shown in status bar
            self.assertIn("Xiaomi Phone", win.bot_conn_lbl.cget("text"))
            self.assertNotIn("2311DRN14I", win.bot_conn_lbl.cget("text"))

            # Item 8: Settings uses friendly dropdown labels
            self.assertEqual(win.settings_page.lang_var.get(), "English")
            self.assertEqual(win.settings_page.def_page_var.get(), "Smart (last used)")

            # Item 5, 6 & 23: Assistant placeholder, non-empty initial state, and permission warning banner
            win.switch_view("assistant")
            self.assertIn("Ask anything", win.assistant_page.prompt_entry.get())
            self.assertEqual(win.assistant_page._get_prompt_text(), "")
            self.assertIn("No tasks yet", win.assistant_page.say_lbl.cget("text"))
            self.assertTrue(bool(win.assistant_page._perm_warn_banner.winfo_manager()))

            # Item 23: Devices page risk warning banner + safer policy action
            win.switch_view("devices")
            self.assertTrue(bool(win.devices_page._risk_banner.winfo_manager()))
            win.devices_page._apply_safer_policy()
            self.assertEqual(ctrl.get_security()["default_expiry_days"], 30)
            self.assertTrue(bool(ctrl.get_security()["allowed_folders"]))
            self.assertFalse(bool(win.devices_page._risk_banner.winfo_manager()))

            # Item 25: Pairing page hides PIN/QR until revealed, reveals cleanly, hides when expired
            win.pairing_page.refresh()
            self.assertEqual(win.pairing_page.pin_lbl.cget("text"), "••••••")
            win.pairing_page._open_window()
            self.assertEqual(win.pairing_page.pin_lbl.cget("text"), "123456")

            win.pairing_page.ctrl.get_pairing_info = lambda: {
                "pin": "123456",
                "pairing_left": 0,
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
            win.pairing_page.refresh_countdown()
            self.assertEqual(win.pairing_page.pin_lbl.cget("text"), "••••••")
            self.assertIsNone(win.pairing_page._qr_tk)
            self.assertEqual(str(win.pairing_page.qr_lbl.cget("image")), "")
            self.assertEqual(win.pairing_page._last_uri, "")

            # Tray-triggered reveal opens QR & PIN cleanly
            win.pairing_page.ctrl.get_pairing_info = lambda: {
                "pin": "654321",
                "pairing_left": 115,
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
            win.pairing_page.reveal_from_window()
            self.assertEqual(win.pairing_page.pin_lbl.cget("text"), "654321")
        finally:
            try:
                win.destroy()
            except Exception:
                pass

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter unavailable")
    def test_phone_link_messages_calls_photos_guards(self):
        hub = phone_link.hub
        prev_state = (
            hub.connected, dict(hub.status), list(hub.threads),
            dict(hub.messages), dict(hub.call_state), list(hub.calls),
            list(hub.photos), dict(hub.thumbs),
        )
        now = int(time.time() * 1000)
        win = None
        try:
            hub.connected = True
            hub.status = {
                "model": "Xiaomi 2311DRN14I", "android": "14", "battery": 82, "charging": True,
                "network": "wifi", "ringer": "normal", "dnd": False, "finding": False,
                "features": {"sms": True, "send_sms": True, "calls": True, "call_control": True, "photos": True},
            }
            hub.threads = [
                {
                    "address": "JD-JioPay-S",
                    "name": "Nikhil Kumar / Long Sender Name",
                    "snippet": "Use 923022 as your One Time Password for JioPay transaction.",
                    "date": now,
                    "unread": 2,
                },
                {
                    "address": "AX-SINSDC-S",
                    "name": "AX-SINSDC-S",
                    "snippet": "नमस्ते, आपका पार्सल आज शाम को डिलीवर होने वाला है।",
                    "date": now - 60000,
                    "unread": 0,
                },
            ]
            hub.messages = {
                "JD-JioPay-S": [
                    {
                        "id": 1,
                        "body": "Use 923022 as your One Time Password for JioPay transaction.",
                        "date": now,
                        "out": False,
                    }
                ],
                "AX-SINSDC-S": [
                    {
                        "id": 2,
                        "body": "नमस्ते, आपका पार्सल आज शाम को डिलीवर होने वाला है।",
                        "date": now - 60000,
                        "out": False,
                    }
                ],
            }
            hub.calls = [
                {"name": "", "number": "+919876543210", "kind": "missed", "duration": 12, "date": now},
            ]
            hub.photos = []

            win = phone_link_ui._PhoneLinkWindow(None)
            win.root.withdraw()
            for tab in ("phone", "messages", "calls", "photos"):
                win._select_tab(tab)
                win.root.update()

            v = win.views
            # Item 20: compose & Send disabled until conversation selected
            self.assertEqual(str(v._msg_send_btn.cget("state")), "disabled")
            self.assertEqual(str(v.msg_entry.cget("state")), "disabled")

            # Item 22: photo action buttons disabled when no photo selected
            self.assertEqual(str(v._photos_save_btn.cget("state")), "disabled")
            self.assertEqual(str(v._photos_lightbox_btn.cget("state")), "disabled")
            self.assertEqual(str(v._photos_c_save_btn.cget("state")), "disabled")
            self.assertEqual(str(v._photos_c_lightbox_btn.cget("state")), "disabled")

            # Opening conversation enables compose and masks OTP by default until Show code is clicked
            v.selected_address = "JD-JioPay-S"
            v.refresh_conversation()
            self.assertEqual(str(v._msg_send_btn.cget("state")), "normal")
            self.assertEqual(str(v.msg_entry.cget("state")), "normal")
            canvas_texts = [
                v.msg_canvas.itemcget(item_id, "text")
                for item_id in v.msg_canvas.find_all()
                if v.msg_canvas.type(item_id) == "text"
            ]
            joined_masked = "\n".join(canvas_texts)
            self.assertNotIn("923022", joined_masked)
            self.assertIn("••••••", joined_masked)
            self.assertEqual(v._msg_show_code_btn.cget("text"), "Show code")

            v._toggle_reveal_otp()
            canvas_texts_revealed = [
                v.msg_canvas.itemcget(item_id, "text")
                for item_id in v.msg_canvas.find_all()
                if v.msg_canvas.type(item_id) == "text"
            ]
            self.assertIn("923022", "\n".join(canvas_texts_revealed))
            self.assertEqual(v._msg_show_code_btn.cget("text"), "Hide code")

            v._toggle_reveal_otp()
            canvas_texts_rehidden = [
                v.msg_canvas.itemcget(item_id, "text")
                for item_id in v.msg_canvas.find_all()
                if v.msg_canvas.type(item_id) == "text"
            ]
            self.assertNotIn("923022", "\n".join(canvas_texts_rehidden))
        finally:
            if win is not None:
                try:
                    win._close()
                except Exception:
                    pass
            (
                hub.connected, hub.status, hub.threads, hub.messages,
                hub.call_state, hub.calls, hub.photos, hub.thumbs,
            ) = prev_state

    def test_shared_otp_corpus_and_all_pc_surfaces(self):
        import asyncio
        import agent
        import pc_monitor
        import tray
        from assistant.nodes import FakeNode, NodeRegistry
        from assistant.providers.fake import FakeProvider
        from assistant.tools import ToolContext, _tool_sms_thread, _tool_sms_threads
        from assistant.voice import FakeAudioSource, FakeTTS, FakeWakeEngine, VoicePipeline

        corpus = json.loads((ROOT_DIR / "protocol" / "fixtures" / "otp_cases.json").read_text(encoding="utf-8"))
        for case in corpus["cases"]:
            out = phone_link.mask_otp_codes(case["text"], preview=case.get("preview", True))
            for hidden in case["must_hide"]:
                self.assertNotIn(hidden, out, msg=f"Corpus case {case['id']} leaked {hidden}")
            if not case["must_hide"]:
                self.assertEqual(out, case["text"], msg=f"Negative corpus case {case['id']} altered")
            for kept in case["must_preserve"]:
                self.assertIn(kept, out, msg=f"Corpus case {case['id']} dropped {kept}")

        # Tray notification & ActivityRecorder mask bare + context OTPs
        tray_sent = []
        tr = tray.TrayIcon(on_quit=lambda: None)
        tr.icon.notify = lambda msg, title: tray_sent.append((title, msg))
        tr.notify("SMS 482910", "G-123456")
        self.assertEqual(len(tray_sent), 1)
        self.assertNotIn("482910", tray_sent[0][0])
        self.assertNotIn("123456", tray_sent[0][1])

        with tempfile.TemporaryDirectory() as tmp:
            rec = pc_monitor.ActivityRecorder(path=Path(tmp) / "act.jsonl")
            rec.record("sms", "Your OTP is 739104", "Pixel")
            latest = rec.recent(1)[0]
            self.assertNotIn("739104", latest["detail"])
            self.assertNotIn("739104", (Path(tmp) / "act.jsonl").read_text(encoding="utf-8"))

        # Desktop notification masks OTPs
        events = []
        old_notify = agent.main_app_ui.notify_event
        agent.main_app_ui.notify_event = lambda ev: events.append(ev)
        try:
            agent._show_desktop_notification("Incoming SMS", "123 456", category=None)
        finally:
            agent.main_app_ui.notify_event = old_notify
        self.assertTrue(any("toast:" in e and "123 456" not in e for e in events))

        # Assistant SMS tools mask snippets/bodies before returning to planner
        hub_mock = phone_link.PhoneLinkHub()
        hub_mock.connected = True
        hub_mock.threads = [{"address": "+1234", "snippet": "G-654321"}]
        hub_mock.messages = {"+1234": [{"id": 1, "body": "Use 4821 to log in", "out": False}]}
        ctx = ToolContext(
            node=FakeNode(),
            device_id="pc-local",
            permissions={"system_info": True},
            phone_link=hub_mock,
        )
        res_threads = asyncio.run(_tool_sms_threads(ctx, {"limit": 5}))
        self.assertNotIn("654321", res_threads.data["threads"][0]["snippet"])
        res_thread = asyncio.run(_tool_sms_thread(ctx, {"address": "+1234", "limit": 5}))
        self.assertNotIn("4821", res_thread.data["messages"][0]["body"])

        # VoicePipeline TTS redacts OTPs
        tts = FakeTTS()
        vp = VoicePipeline(
            audio_source=FakeAudioSource(),
            wake_engine=FakeWakeEngine(),
            provider=FakeProvider(),
            tts=tts,
            speak_replies="always",
        )
        vp.handle_say("Your OTP is 492817.", speak=True, lang="en")
        self.assertTrue(tts.spoken)
        self.assertNotIn("492817", tts.spoken[0][0])

    @unittest.skipUnless(_TK_AVAILABLE, "Tkinter unavailable")
    def test_sidebar_dpi_scaling_hindi_ellipsize_and_messages_rows(self):
        import main_app_ui
        from ui.app_shell import compute_sidebar_metrics, ellipsize_px

        # Pure metric computation across 100/125/150/200% DPI and Hindi/long labels
        titles = ["Dashboard", "Devices & Security Settings", "गतिविधि लॉग और सुरक्षा विवरण"]
        widths = {}
        for sc in (1.0, 1.25, 1.5, 2.0):
            m = compute_sidebar_metrics(titles, lambda s, k=sc: int(len(s) * 8 * k), scale=sc)
            widths[sc] = m["expanded_w"]
            self.assertGreaterEqual(m["compact_w"], int(round(62 * sc)))
        self.assertLess(widths[1.0], widths[1.25])
        self.assertLess(widths[1.25], widths[1.5])
        self.assertLess(widths[1.5], widths[2.0])

        disp, trunc = ellipsize_px("गतिविधि लॉग और सुरक्षा विवरण", lambda s: len(s) * 10, 100)
        self.assertTrue(trunc)
        self.assertTrue(disp.endswith("…"))

        ctrl = _RichFakeController(paired=True, connected=True, ai_perm=False)
        win = main_app_ui.RemotePCAppWindow(ctrl, start_hidden=True)
        try:
            win._nav_items["activity"]["title"] = "गतिविधि लॉग और सुरक्षा विवरण"
            win._manual_sidebar_compact = False
            win._recompute_sidebar_metrics(scale_override=1.5)
            win._apply_responsive_shell(1400, 800)
            win._refresh_sidebar_badges()
            self.assertGreaterEqual(int(win.sidebar.cget("width")), 300)
            # Compact mode sets tooltip with full title and badge
            win._manual_sidebar_compact = True
            win._apply_responsive_shell(900, 700)
            self.assertTrue(win._sidebar_compact)
            self.assertEqual(win._nav_items["activity"]["tip"]._text, "गतिविधि लॉग और सुरक्षा विवरण")
        finally:
            win.destroy()


if __name__ == "__main__":
    unittest.main()
