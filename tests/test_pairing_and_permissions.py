import hashlib
import hmac
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import crypto_utils  # noqa: E402
import files  # noqa: E402
import pairing  # noqa: E402
import pc_monitor  # noqa: E402
import relay_server  # noqa: E402


class PairingAndPermissionsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_cfg = pairing.CONFIG_PATH
        pairing.CONFIG_PATH = Path(self._tmp.name) / ".remote_pc_agent.json"
        self.pm = pairing.PairingManager()

    def tearDown(self):
        pairing.CONFIG_PATH = self._old_cfg
        self._tmp.cleanup()

    def test_pairing_presets_and_permissions(self):
        for preset_name, expect_input, expect_files, expect_terminal in (
            ("view_only", False, False, False),
            ("standard", True, True, False),
            ("full", True, True, True),
        ):
            pin = self.pm.current_pin
            tok, err = self.pm.try_pin(pin, device_name=f"Dev-{preset_name}", preset=preset_name)
            self.assertIsNone(err)
            did = self.pm.verify_token_device(tok)
            self.assertIsNotNone(did)
            perms = self.pm.get_device_permissions(did)
            self.assertEqual(perms["view_screen"], True)
            self.assertEqual(perms["input"], expect_input)
            self.assertEqual(perms["files"], expect_files)
            self.assertEqual(perms["terminal"], expect_terminal)

    def test_lockout_after_max_fails_rotates_pin(self):
        orig_pin = self.pm.current_pin
        for idx in range(pairing.MAX_FAILS):
            tok, err = self.pm.try_pin("000000" if orig_pin != "000000" else "999999")
            self.assertIsNone(tok)
            expected = "locked" if idx == pairing.MAX_FAILS - 1 else "bad_pin"
            self.assertEqual(err, expected)
        self.assertNotEqual(self.pm.current_pin, orig_pin)
        tok_during_lock, err2 = self.pm.try_pin(self.pm.current_pin)
        self.assertIsNone(tok_during_lock)
        self.assertEqual(err2, "locked")

    def test_pairing_window_expiry(self):
        self.pm._pairing_open_until = time.time() - 5.0
        tok, err = self.pm.try_pin(self.pm.current_pin)
        self.assertIsNone(tok)
        self.assertEqual(err, "pairing_closed")
        self.pm.open_pairing_window(120)
        self.assertTrue(self.pm.is_pairing_open())
        opened_pin = self.pm.current_pin
        self.pm._pairing_open_until = time.time() - 1.0
        self.assertFalse(self.pm.is_pairing_open())
        self.assertEqual(self.pm.pairing_seconds_left(), 0)
        self.assertNotEqual(self.pm.current_pin, opened_pin)

    def test_no_pin_in_tray_notifications_or_console_prints(self):
        import io
        from contextlib import redirect_stdout
        import agent

        pin = self.pm.current_pin
        self.pm.open_pairing_window(120)
        buf = io.StringIO()
        with redirect_stdout(buf):
            print(agent.format_startup_pairing_notice(self.pm))
            print(agent.format_post_pair_notice())
        printed = buf.getvalue()
        self.assertNotIn(pin, printed)
        self.assertIn("Pairing window open for", printed)

        opened_views = []
        events = []
        revealed = []
        notifs = []
        old_notify = agent._show_desktop_notification
        agent._show_desktop_notification = lambda title, msg: notifs.append((title, msg))
        try:
            agent.trigger_show_pin_from_tray(
                lambda: revealed.append(True),
                lambda ev: events.append(ev),
                lambda view=None: opened_views.append(view),
            )
        finally:
            agent._show_desktop_notification = old_notify

        self.assertEqual(revealed, [True])
        self.assertEqual(events, ["reveal_pairing"])
        self.assertEqual(opened_views, ["pairing"])
        self.assertEqual(notifs, [])

    def test_token_expiry_last_seen_and_rotation(self):
        tok1, err = self.pm.try_pin(self.pm.current_pin, device_name="Pixel", expires_days=7)
        self.assertIsNone(err)
        did = self.pm.verify_token_device(tok1)
        self.assertIsNotNone(did)

        tok2 = self.pm.rotate_token(did)
        self.assertIsNotNone(tok2)
        self.assertNotEqual(tok1, tok2)
        self.assertIsNone(self.pm.verify_token_device(tok1))
        self.assertEqual(self.pm.verify_token_device(tok2), did)

        # Force expiration in persisted record
        self.pm.data["devices"][0]["expires_at"] = time.time() - 10
        self.assertIsNone(self.pm.verify_token_device(tok2))

    def test_file_access_limits_and_read_only(self):
        with tempfile.TemporaryDirectory() as allowed_dir, tempfile.TemporaryDirectory() as blocked_dir:
            allowed = Path(allowed_dir)
            blocked = Path(blocked_dir)
            sample = allowed / "note.txt"
            sample.write_text("hi", encoding="utf-8")

            root_listing = files.list_directory("__DRIVES__", allowed_roots=[str(allowed)])
            self.assertEqual(len(root_listing["entries"]), 1)
            self.assertEqual(root_listing["entries"][0]["path"], str(allowed.resolve()))

            denied = files.list_directory(str(blocked), allowed_roots=[str(allowed)])
            self.assertEqual(denied["type"], "dir_list_error")

            ok_ro, msg_ro = files.delete_path(str(sample), allowed_roots=[str(allowed)], read_only=True)
            self.assertFalse(ok_ro)
            self.assertIn("Read-only", msg_ro)

    def test_assistant_open_telegram_and_relay_proof(self):
        mon = pc_monitor.PCMonitor()
        called = []
        mon.launch_app = lambda target, device="": (called.append(target) or True, f"Launched {target}")
        res = mon.run_assistant_query("open telegram")
        self.assertEqual(called, ["telegram"])
        self.assertEqual(res, "Launched telegram")

        # Alias & fuzzy matching for installed apps (e.g. "chrome" -> "Google Chrome",
        # "telegram" -> "Telegram Desktop", "the calculator app" -> "Calculator")
        catalog = [
            {"name": "Google Chrome", "target": "chrome.exe"},
            {"name": "Telegram Desktop", "target": r"C:\Apps\Telegram Desktop.lnk"},
            {"name": "Calculator", "target": r"shell:AppsFolder\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"},
            {"name": "Visual Studio Code", "target": "code"},
        ]
        self.assertEqual(pc_monitor.PCMonitor._match_catalog_app("chrome", catalog)["name"], "Google Chrome")
        self.assertEqual(pc_monitor.PCMonitor._match_catalog_app("telegram", catalog)["name"], "Telegram Desktop")
        self.assertEqual(pc_monitor.PCMonitor._match_catalog_app("the calculator app", catalog)["name"], "Calculator")
        self.assertEqual(pc_monitor.PCMonitor._match_catalog_app("vscode", catalog)["target"], "code")

        pc_id = "pc-test-1"
        client_key = "secret_client_key_hex"
        ts = int(time.time())
        nonce = "abc12345"
        proof = hmac.new(client_key.encode(), f"{pc_id}:{ts}:{nonce}".encode(), hashlib.sha256).hexdigest()
        ok, _ = relay_server._verify_client_proof(
            pc_id, client_key, {"client_ts": ts, "client_nonce": nonce, "client_proof": proof}
        )
        self.assertTrue(ok)
        # Replayed nonce must fail
        ok_replay, reason = relay_server._verify_client_proof(
            pc_id, client_key, {"client_ts": ts, "client_nonce": nonce, "client_proof": proof}
        )
        self.assertFalse(ok_replay)
        self.assertEqual(reason, "bad_client_proof")

    def test_e2e_roundtrip_and_qr(self):
        e2e = crypto_utils.RelayE2E("11" * 32)
        env = json.loads(e2e.encrypt_text('{"type":"ping","id":42}'))
        self.assertEqual(env["type"], "e2e")
        self.assertEqual(json.loads(e2e.decrypt_text(env))["id"], 42)
        qr = crypto_utils.make_qr_image("rpc://pair?h=192.168.1.10:8765&p=123456")
        self.assertIsNotNone(qr)

    def test_location_cache_and_merge(self):
        mon = pc_monitor.PCMonitor()
        mon._windows_geolocation = lambda: {"lat": 25.6, "lng": 85.1, "accuracy_m": 25.0, "source": "windows_gps"}
        mon._ip_geolocation = lambda: {"lat": 25.5, "lng": 85.0, "accuracy_m": 5000.0, "source": "ip_geo", "label": "Patna, Bihar, India"}
        loc = mon.get_location(force=True)
        self.assertEqual(loc["source"], "windows_gps")
        self.assertEqual(loc["label"], "Patna, Bihar, India")
        self.assertEqual(mon.get_location(allow_lookup=False)["lat"], 25.6)

    def test_relay_lightweight_check_does_not_evict_host(self):
        import asyncio

        class _DummyWs:
            def __init__(self):
                self.sent = []

            async def send(self, txt):
                self.sent.append(json.loads(txt))

        pc_id = "pc-check-1"
        client_key = "client_key_secret_123"
        relay_server.waiting_hosts[pc_id] = {
            "client_key": client_key,
            "pc_name": "LAPTOP-TEST",
            "boot_id": "boot123",
            "location": {"lat": 12.3, "lng": 45.6, "label": "Test City"},
        }
        try:
            ws = _DummyWs()
            ts = int(time.time())
            nonce = "chk001"
            proof = hmac.new(client_key.encode(), f"{pc_id}:{ts}:{nonce}".encode(), hashlib.sha256).hexdigest()
            asyncio.run(relay_server._handle_check(ws, {
                "type": "relay_check",
                "pc_id": pc_id,
                "client_ts": ts,
                "client_nonce": nonce,
                "client_proof": proof,
            }))
            self.assertEqual(len(ws.sent), 1)
            msg = ws.sent[0]
            self.assertEqual(msg["type"], "relay_status")
            self.assertTrue(msg["online"])
            self.assertFalse(msg["busy"])
            self.assertEqual(msg["pc_name"], "LAPTOP-TEST")
            self.assertEqual(msg["boot_id"], "boot123")
            # Host slot remains intact in waiting_hosts
            self.assertIn(pc_id, relay_server.waiting_hosts)
        finally:
            relay_server.waiting_hosts.pop(pc_id, None)

    def test_device_uid_replaces_existing_and_deduplicate_cleans_legacy(self):
        pm = pairing.PairingManager()
        # Simulate legacy UID-less same-name duplicates from older app builds
        t1 = pm.issue_device_token(device_name="Xiaomi 2311DRN14I")
        t2 = pm.issue_device_token(device_name="Xiaomi 2311DRN14I")
        # Both unused/UID-less -> second call already replaces stale same-name row
        self.assertEqual(len(pm.list_devices()), 1)
        self.assertIsNone(pm.verify_token_device(t1))
        self.assertIsNotNone(pm.verify_token_device(t2))

        # Re-pairing with device_uid updates in place across multiple pairings
        t3 = pm.issue_device_token(device_name="Xiaomi 2311DRN14I", device_uid="uid_xiaomi_1")
        t4 = pm.issue_device_token(device_name="Xiaomi 2311DRN14I", device_uid="uid_xiaomi_1")
        self.assertEqual(len(pm.list_devices()), 1)
        self.assertIsNone(pm.verify_token_device(t3))
        self.assertIsNotNone(pm.verify_token_device(t4))

        # Different device_uid with same phone model name stays separate
        t5 = pm.issue_device_token(device_name="Xiaomi 2311DRN14I", device_uid="uid_xiaomi_2")
        self.assertEqual(len(pm.list_devices()), 2)
        self.assertIsNotNone(pm.verify_token_device(t4))
        self.assertIsNotNone(pm.verify_token_device(t5))

        # Manual legacy duplicates injected into data are cleaned keeping most recent last_seen
        pm.data["devices"] = [
            {"id": "old1", "name": "Xiaomi 2311DRN14I", "hash": "h1", "paired_at": "2026-12-10 09:00", "last_seen": "2026-12-10 09:00"},
            {"id": "new1", "name": "Xiaomi 2311DRN14I", "hash": "h2", "paired_at": "2026-12-10 09:05", "last_seen": "2026-12-11 10:39"},
            {"id": "old2", "name": "Xiaomi 2311DRN14I", "hash": "h3", "paired_at": "2026-12-10 09:10", "last_seen": "2026-12-10 09:15"},
        ]
        removed = pm.deduplicate_devices()
        self.assertEqual(removed, 2)
        kept = pm.list_devices()
        self.assertEqual([d["id"] for d in kept], ["new1"])


if __name__ == "__main__":
    unittest.main()
