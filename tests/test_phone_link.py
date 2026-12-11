import base64
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from phone_link import PhoneLinkHub  # noqa: E402


class PhoneLinkHubTests(unittest.TestCase):
    def setUp(self):
        self.hub = PhoneLinkHub()
        self.sent = []
        self.toasts = []
        self.events = []
        self.hub.set_sender(lambda m: self.sent.append(m) or True)
        self.hub.set_notifier(lambda t, b: self.toasts.append((t, b)))
        self.hub.add_listener(self.events.append)

    def test_requests_need_a_connected_phone(self):
        self.assertFalse(self.hub.find_phone(True))
        self.hub.on_connect("dev1")
        self.assertEqual(self.sent[0]["type"], "link_get_status")  # status requested on connect
        self.assertTrue(self.hub.find_phone(True))
        self.assertEqual(self.sent[-1], {"type": "link_find_phone", "on": True})
        self.hub.on_disconnect()
        self.assertFalse(self.hub.find_phone(False))

    def test_non_link_messages_are_ignored(self):
        self.assertFalse(self.hub.handle_message({"type": "ping"}))
        self.assertTrue(self.hub.handle_message({"type": "link_unknown_future"}))

    def test_status_and_find_state(self):
        self.hub.handle_message({"type": "link_status", "battery": 80, "charging": True, "dnd": False, "evil": 1})
        self.assertEqual(self.hub.status["battery"], 80)
        self.assertNotIn("evil", self.hub.status)
        self.hub.handle_message({"type": "link_action_result", "action": "find_phone", "ok": True, "on": True})
        self.assertTrue(self.hub.status["finding"])
        self.hub.handle_message({"type": "link_action_result", "action": "dnd", "ok": True, "on": True})
        self.assertTrue(self.hub.status["dnd"])

    def test_incoming_sms_updates_thread_and_toasts(self):
        self.hub.handle_message({"type": "link_sms_threads", "threads": [
            {"address": "+911", "name": "Asha", "snippet": "hi", "date": 1, "unread": 0}]})
        self.hub.handle_message({"type": "link_sms_incoming", "address": "+911", "name": "Asha", "body": "lunch?", "date": 5})
        self.assertEqual(self.hub.threads[0]["unread"], 1)
        self.assertEqual(self.hub.threads[0]["snippet"], "lunch?")
        self.assertEqual(self.toasts[-1], ("Message from Asha", "lunch?"))
        self.hub.handle_message({"type": "link_sms_incoming", "address": "+922", "body": "new number", "date": 6})
        self.assertEqual(self.hub.threads[0]["address"], "+922")

    def test_send_sms_validates_and_echoes(self):
        self.hub.on_connect("d")
        self.assertFalse(self.hub.send_sms("", "x"))
        self.assertFalse(self.hub.send_sms("+1", "   "))
        self.assertTrue(self.hub.send_sms("+1", "hello"))
        self.assertEqual(self.sent[-1]["type"], "link_sms_send")
        self.assertTrue(self.hub.messages["+1"][-1]["pending"])
        self.hub.handle_message({"type": "link_sms_result", "ok": False, "error": "x", "to": "+1"})
        self.assertTrue(self.hub.messages["+1"][-1]["failed"])

    def test_call_state_toast_and_actions(self):
        self.hub.on_connect("d")
        self.hub.handle_message({"type": "link_call_state", "state": "ringing", "number": "123", "name": "Bob"})
        self.assertEqual(self.toasts[-1], ("Incoming call", "Bob"))
        self.hub.handle_message({"type": "link_call_state", "state": "offhook"})
        self.assertEqual(self.hub.call_state["name"], "Bob")  # remembered from ringing
        self.assertFalse(self.hub.call_action("hack"))
        self.assertFalse(self.hub.call_action("dial", "  "))
        self.assertTrue(self.hub.call_action("answer"))

    def test_photo_thumbs(self):
        self.hub.handle_message({"type": "link_photos", "photos": [{"id": 7, "name": "a.jpg"}, {"id": "bad"}]})
        self.assertEqual([p["id"] for p in self.hub.photos], [7])
        self.hub.handle_message({"type": "link_photo_thumb", "id": 7, "data": base64.b64encode(b"jpg").decode()})
        self.assertEqual(self.hub.thumbs[7], b"jpg")
        self.hub.handle_message({"type": "link_photo_thumb", "id": 8, "data": "!!notbase64!!"})
        self.assertNotIn(8, self.hub.thumbs)

    def test_errors_recorded_per_feature(self):
        self.hub.handle_message({"type": "link_error", "feature": "sms", "error": "disabled"})
        self.assertEqual(self.hub.last_error["sms"], "disabled")
        self.hub.handle_message({"type": "link_sms_threads", "threads": []})
        self.assertNotIn("sms", self.hub.last_error)


if __name__ == "__main__":
    unittest.main()
