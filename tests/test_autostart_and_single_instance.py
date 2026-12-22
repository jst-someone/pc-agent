"""Tests for single canonical Windows autostart configuration, upgrade deduplication, and single-instance mutex."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import agent
import installer


class AutostartAndSingleInstanceTests(unittest.TestCase):
    def test_installer_configure_autostart_writes_only_hkcu_run_and_removes_legacy_tasks(self) -> None:
        exe = Path(r"C:\Users\test\AppData\Local\Programs\PC Helper\RemotePCAgent.exe")
        set_calls: list[tuple[str, str]] = []
        del_reg_calls: list[str] = []
        schtasks_cmds: list[list[str]] = []

        class _FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        def _fake_set_val(_k, name, _res, _typ, val):
            set_calls.append((name, val))

        def _fake_del_val(_k, name):
            del_reg_calls.append(name)

        def _fake_run(cmd, **_kw):
            schtasks_cmds.append(list(cmd))
            # Simulate RemotePCAgent delete denied -> triggers /Change /DISABLE fallback; PCHelperStartup deleted ok
            if cmd[:4] == ["schtasks", "/Delete", "/TN", "RemotePCAgent"]:
                return mock.MagicMock(returncode=1)
            return mock.MagicMock(returncode=0)

        with (
            mock.patch.object(installer.winreg, "CreateKey", return_value=_FakeKey()),
            mock.patch.object(installer.winreg, "OpenKey", return_value=_FakeKey()),
            mock.patch.object(installer.winreg, "SetValueEx", side_effect=_fake_set_val),
            mock.patch.object(installer.winreg, "DeleteValue", side_effect=_fake_del_val),
            mock.patch.object(installer.subprocess, "run", side_effect=_fake_run),
        ):
            res = installer.configure_autostart(exe, True)

        self.assertEqual(res["method"], "hkcu_run")
        self.assertEqual(set_calls, [("PCHelper", f'"{exe}" --tray --no-replace')])
        self.assertFalse(any("/Create" in c for c in schtasks_cmds), f"Must never create scheduled tasks: {schtasks_cmds}")
        self.assertIn(["schtasks", "/Delete", "/TN", "RemotePCAgent", "/F"], schtasks_cmds)
        self.assertIn(["schtasks", "/Change", "/TN", "RemotePCAgent", "/DISABLE"], schtasks_cmds)
        self.assertIn(["schtasks", "/Delete", "/TN", "PCHelperStartup", "/F"], schtasks_cmds)
        self.assertEqual(res["tasks"], {"RemotePCAgent": "disabled", "PCHelperStartup": "deleted"})

        schtasks_cmds.clear()
        with (
            mock.patch.object(installer.winreg, "OpenKey", return_value=_FakeKey()),
            mock.patch.object(installer.winreg, "DeleteValue", side_effect=_fake_del_val),
            mock.patch.object(installer.subprocess, "run", side_effect=_fake_run),
        ):
            res_off = installer.configure_autostart(exe, False)
        self.assertEqual(res_off["method"], "none")
        self.assertIn("PCHelper", del_reg_calls)

    def test_agent_deduplicate_autostart_cleans_legacy_tasks_only_when_run_key_exists(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Windows-only registry test")

        class _FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        import winreg

        # Case 1: HKCU Run\PCHelper absent -> never touches scheduled tasks
        with (
            mock.patch.object(winreg, "OpenKey", side_effect=OSError("missing")),
            mock.patch.object(agent.subprocess, "run") as m_run,
        ):
            self.assertEqual(agent.deduplicate_autostart_on_startup(), [])
            m_run.assert_not_called()

        # Case 2: HKCU Run\PCHelper present -> queries & deletes/disables legacy tasks
        cmds: list[list[str]] = []

        def _fake_run(cmd, **_kw):
            cmds.append(list(cmd))
            if cmd[:4] == ["schtasks", "/Query", "/TN", "RemotePCAgent"]:
                return mock.MagicMock(returncode=0)
            if cmd[:4] == ["schtasks", "/Delete", "/TN", "RemotePCAgent"]:
                return mock.MagicMock(returncode=0)
            if cmd[:4] == ["schtasks", "/Query", "/TN", "PCHelperStartup"]:
                return mock.MagicMock(returncode=1)
            return mock.MagicMock(returncode=0)

        with (
            mock.patch.object(winreg, "OpenKey", return_value=_FakeKey()),
            mock.patch.object(winreg, "QueryValueEx", return_value=(r'"C:\App\RemotePCAgent.exe" --tray --no-replace', 1)),
            mock.patch.object(agent.subprocess, "run", side_effect=_fake_run),
        ):
            cleaned = agent.deduplicate_autostart_on_startup()
        self.assertEqual(cleaned, ["RemotePCAgent:deleted"])
        self.assertIn(["schtasks", "/Delete", "/TN", "RemotePCAgent", "/F"], cmds)

    @unittest.skipUnless(sys.platform == "win32", "Windows named mutex test")
    def test_single_instance_mutex_blocks_second_process_and_releases_on_exit(self) -> None:
        mutex_name = "Local\\RemotePCAgentTestMutex_Phase4Prep"
        holder_code = f"""
import ctypes, sys, time
h = ctypes.windll.kernel32.CreateMutexW(None, False, {mutex_name!r})
assert h, "CreateMutexW failed"
assert ctypes.windll.kernel32.GetLastError() != 183, "Mutex already held unexpectedly"
print("HELD", flush=True)
sys.stdin.read(1)
ctypes.windll.kernel32.CloseHandle(h)
"""
        probe_code = f"""
import ctypes
h = ctypes.windll.kernel32.CreateMutexW(None, False, {mutex_name!r})
err = ctypes.windll.kernel32.GetLastError()
if h:
    ctypes.windll.kernel32.CloseHandle(h)
print("DUP" if err == 183 else "ACQUIRED", flush=True)
"""
        with subprocess.Popen(
            [sys.executable, "-c", holder_code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as p1:
            try:
                assert p1.stdout is not None
                self.assertEqual(p1.stdout.readline().strip(), "HELD")
                r2 = subprocess.run([sys.executable, "-c", probe_code], capture_output=True, text=True, check=True)
                self.assertEqual(r2.stdout.strip(), "DUP")
            finally:
                if p1.stdin:
                    p1.stdin.write("x")
                    p1.stdin.flush()
                    p1.stdin.close()
                p1.wait(timeout=5)

        r3 = subprocess.run([sys.executable, "-c", probe_code], capture_output=True, text=True, check=True)
        self.assertEqual(r3.stdout.strip(), "ACQUIRED")


if __name__ == "__main__":
    unittest.main()
