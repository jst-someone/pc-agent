"""Phase 16 tests: platform abstraction factory, 10 interfaces, macOS/Linux stubs, and doctor table."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from assistant.doctor import check_platform_capabilities
from assistant.platform import get_platform_bundle


class TestPhase16PlatformAbstraction(unittest.TestCase):
    def test_factory_returns_ten_capabilities_for_all_os_targets(self) -> None:
        for plat, expected_name in (("win32", "windows"), ("darwin", "macos"), ("linux", "linux-x11")):
            with patch.dict(os.environ, {"WAYLAND_DISPLAY": "", "XDG_SESSION_TYPE": "x11"}, clear=False):
                bundle = get_platform_bundle(plat)
            self.assertEqual(bundle.platform_name, expected_name)
            report = bundle.capability_report()
            self.assertEqual(len(report), 10)
            table = bundle.format_capability_table()
            self.assertIn("Capability", table)
            self.assertIn(expected_name, table)

    def test_unknown_platform_returns_unavailable_never_crashes(self) -> None:
        bundle = get_platform_bundle("freebsd14")
        res = bundle.input_injector.click(10, 20)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "capability_unavailable")

    def test_macos_onboarding_and_linux_wayland_notes(self) -> None:
        mac = get_platform_bundle("darwin")
        self.assertTrue(any("Screen Recording" in n for n in mac.notes))
        self.assertTrue(any("LaunchAgent" in n for n in mac.notes))

        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0", "XDG_SESSION_TYPE": "wayland"}, clear=False):
            lin = get_platform_bundle("linux")
        self.assertEqual(lin.platform_name, "linux-wayland")
        self.assertFalse(lin.screen_capture.status().available)
        self.assertFalse(lin.input_injector.status().available)
        self.assertTrue(any("Wayland" in n for n in lin.notes))

    def test_doctor_reports_platform_capabilities(self) -> None:
        checks = check_platform_capabilities()
        self.assertTrue(len(checks) >= 1)
        self.assertEqual(checks[0].name, "platform_capabilities")


if __name__ == "__main__":
    unittest.main()
