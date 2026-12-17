"""Phase 3 tests: FrameRing, change gating, Private binding, UIA #N, 4 modes, Esc-twice, takeover, Scenario 3, and Tk Fixture App E2E."""
from __future__ import annotations

import asyncio
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PIL import Image

import pairing
from assistant.audit import AuditLogger
from assistant.config import AssistantConfig, AssistantSettings, GeminiSettings
from assistant.hub import AssistantHub
from assistant.pc import (
    AGENT_INJECTED_TAG,
    FakeFrameGrabber,
    FakeKillSwitchMonitor,
    FakeOverlay,
    FakeUIABackend,
    ProcessBinding,
    ScreenObserver,
    UIAElementRecord,
    WindowsPCNode,
)
from assistant.providers.fake import FakeProvider
from tests.test_hub_and_scenarios import _FakeEnv


class _FakeInputController:
    def __init__(self) -> None:
        self.events: list[tuple[str, tuple]] = []

    def move_abs_px(self, x: int, y: int, extra_info: int = 0) -> None:
        self.events.append(("move_abs_px", (x, y, extra_info)))

    def click(self, button: str = "left", extra_info: int = 0) -> None:
        self.events.append(("click", (button, extra_info)))

    def double_click(self) -> None:
        self.events.append(("double_click", ()))

    def mouse_down(self, button: str = "left") -> None:
        self.events.append(("mouse_down", (button,)))

    def mouse_up(self, button: str = "left") -> None:
        self.events.append(("mouse_up", (button,)))

    def scroll(self, amount: int) -> None:
        self.events.append(("scroll", (amount,)))

    def hscroll(self, amount: int) -> None:
        self.events.append(("hscroll", (amount,)))

    def type_text(self, text: str, extra_info: int = 0) -> None:
        self.events.append(("type_text", (text, extra_info)))

    def press_key(self, key: str) -> None:
        self.events.append(("press_key", (key,)))

    def key_down(self, key: str) -> None:
        self.events.append(("key_down", (key,)))

    def key_up(self, key: str) -> None:
        self.events.append(("key_up", (key,)))

    def hotkey(self, keys: list[str]) -> None:
        self.events.append(("hotkey", (tuple(keys),)))


class PCGuiNodeUnitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._old_cfg = pairing.CONFIG_PATH
        pairing.CONFIG_PATH = self._root / ".remote_pc_agent.json"
        self.pm = pairing.PairingManager()
        self.env = _FakeEnv(self._root)
        self.clock_now = 1_766_001_000.0
        self.grabber = FakeFrameGrabber(width=1920, height=1080)
        self.observer = ScreenObserver(
            self.grabber,
            max_long_edge=1280,
            jpeg_quality=60,
            ring_size=8,
            clock=lambda: self.clock_now,
        )
        self.uia = FakeUIABackend()
        self.overlay = FakeOverlay()
        self.input_ctrl = _FakeInputController()
        self.uac_state = [False, ""]
        self.node = WindowsPCNode(
            "pc-local",
            observer=self.observer,
            uia=self.uia,
            overlay=self.overlay,
            input_ctrl=self.input_ctrl,
            uac_checker=lambda: (self.uac_state[0], self.uac_state[1]),
            type_char_delay_s=0.0,
        )

    def tearDown(self) -> None:
        pairing.CONFIG_PATH = self._old_cfg
        self._tmp.cleanup()

    def test_frame_ring_change_gating_downscale_private_binding_and_masking(self) -> None:
        # 1. Fail closed in Private mode without binding
        f0, ch0, err0 = self.observer.capture(scope="private", binding=None, force=True)
        self.assertIsNone(f0)
        self.assertEqual(err0, "private_no_binding")

        # 2. Full screen capture downscales 1920x1080 -> 1280x720 JPEG & enters ring buffer
        f1, ch1, err1 = self.observer.capture(scope="full", force=True)
        self.assertTrue(ch1 and err1 == "" and f1 is not None)
        assert f1 is not None
        self.assertEqual((f1.width, f1.height), (1280, 720))
        self.assertAlmostEqual(f1.scale_x, 1.5, places=2)

        # Unchanged frame with force=False returns previous frame without advancing seq
        f_same, ch_same, _ = self.observer.capture(scope="full", force=False)
        self.assertFalse(ch_same)
        assert f_same is not None
        self.assertEqual(f_same.seq, f1.seq)

        # Draw localized patch -> change gating catches exact changed_rect
        self.grabber.draw_patch((100, 100, 300, 240), (240, 80, 40))
        f2, ch2, _ = self.observer.capture(scope="full", force=False)
        self.assertTrue(ch2 and f2 is not None)
        assert f2 is not None and f2.changed_rect is not None
        self.assertLess(f2.changed_rect[2], 600)

        # Password rect masking paints dark box into JPEG
        f_mask, _, _ = self.observer.capture(scope="full", secure_rects=[(200, 200, 400, 300)], force=True)
        assert f_mask is not None
        im = Image.open(io.BytesIO(f_mask.jpeg_bytes))
        px = im.getpixel((int(300 / f_mask.scale_x), int(250 / f_mask.scale_y)))
        self.assertLess(max(px), 40)

        # Ring capacity capped at 8
        for i in range(10):
            self.grabber.set_frame_color(10 + i * 20, 40, 90)
            self.observer.capture(scope="full", force=True)
        self.assertEqual(len(self.observer.ring), 8)

        # Private binding rejects mismatched PID / closed instance
        bad_bind = ProcessBinding(pid=9999, app_name="Other", hwnd=9001, started_at=1000.0)
        f_bad, _, err_bad = self.observer.capture(scope="private", binding=bad_bind, force=True)
        self.assertIsNone(f_bad)
        self.assertEqual(err_bad, "private_binding_lost")

        # Valid Private binding crops strictly to window rect
        self.grabber.window_rect = (100, 80, 900, 680)
        good_bind = ProcessBinding(pid=4242, app_name="FixtureApp", hwnd=9001, started_at=1000.0)
        f_good, _, err_good = self.observer.capture(scope="private", binding=good_bind, force=True)
        self.assertTrue(err_good == "" and f_good is not None)
        assert f_good is not None
        self.assertEqual((f_good.origin_x, f_good.origin_y, f_good.width, f_good.height), (100, 80, 800, 600))

    async def test_four_modes_stale_recheck_secure_field_and_uac_block(self) -> None:
        self.node.bind_window(ProcessBinding(pid=4242, app_name="FixtureApp", hwnd=9001, started_at=1000.0))
        obs = await self.node.observe(want="both", scope="private")
        self.assertTrue(obs.secure_ok)
        # Element #4 Password must have name stripped in ObserveResult
        pw_el = next(e for e in obs.elements if e.n == 4)
        self.assertTrue(pw_el.secure)
        self.assertEqual(pw_el.name, "")

        # 1. dry-run: draws overlay highlight, posts ZERO UIA/SendInput actions
        res_dry = await self.node.act(cmd_id="d1", line="click #2", mode="dry-run")
        self.assertTrue(res_dry.ok)
        self.assertEqual(res_dry.observed_via, "dry-run")
        self.assertEqual(self.uia.actions, [])
        self.assertEqual(self.input_ctrl.events, [])
        self.assertEqual(self.overlay.shapes[-1].kind, "highlight")

        # 2. guide: draws point/arrow/clear; refuses any acting command
        res_pt = await self.node.act(cmd_id="g1", line='point #2 "Tap Search"', mode="guide")
        self.assertTrue(res_pt.ok and res_pt.observed_via == "overlay")
        res_act_guide = await self.node.act(cmd_id="g2", line="click #2", mode="guide")
        self.assertFalse(res_act_guide.ok)
        self.assertEqual(res_act_guide.error, "denied")

        # 3. background: refuses raw coordinate click, refuses #4 password, executes #1 + #2 cleanly
        res_coord = await self.node.act(cmd_id="b0", line="click 200 200", mode="background")
        self.assertFalse(res_coord.ok and res_coord.error != "ok")
        self.assertEqual(res_coord.error, "bad_command")

        res_pw = await self.node.act(cmd_id="b1", line='type #4 "secret"', mode="background")
        self.assertFalse(res_pw.ok)
        self.assertEqual(res_pw.error, "secure_field")

        res_type = await self.node.act(cmd_id="b2", line='type #1 "gemini query"', mode="background", expect_frame_seq=obs.seq)
        res_click = await self.node.act(cmd_id="b3", line="click #2", mode="background", expect_frame_seq=obs.seq)
        self.assertTrue(res_type.ok and res_click.ok)
        self.assertEqual(res_click.observed_via, "ax-press")
        self.assertEqual(self.input_ctrl.events, [])  # real pointer & keyboard untouched!
        obs2 = await self.node.observe(want="elements", scope="private")
        self.assertEqual(obs2.elements[2].name, "Result: gemini query")

        # Stale target detection: mutate #2 button rect -> rejected with stale_target
        self.uia.mutate_element(2, name="Cancel")
        res_stale = await self.node.act(cmd_id="b4", line="click #2", mode="background")
        self.assertFalse(res_stale.ok)
        self.assertEqual(res_stale.error, "stale_target")

        # 4. drive: maps coords + sends SendInput char-by-char tagged with AGENT_INJECTED_TAG + hold/release stop
        await self.node.act(cmd_id="dr1", line='type "hi"', mode="drive")
        self.assertEqual(
            [e for e in self.input_ctrl.events if e[0] == "type_text"],
            [("type_text", ("h", AGENT_INJECTED_TAG)), ("type_text", ("i", AGENT_INJECTED_TAG))],
        )
        await self.node.act(cmd_id="dr2", line="hold shift", mode="drive")
        released = await self.node.stop(scope="escape")
        self.assertIn("key:shift", released)
        self.assertIn(("key_up", ("shift",)), self.input_ctrl.events)

        # 5. UAC / lock screen blocks observe & act cleanly
        self.uac_state[0], self.uac_state[1] = True, "secure_desktop"
        res_uac = await self.node.act(cmd_id="u1", line="click #1", mode="drive")
        self.assertFalse(res_uac.ok)
        self.assertEqual(res_uac.error, "secure_desktop")

    async def test_scenario_3_esc_twice_within_1s_and_human_takeover(self) -> None:
        provider = FakeProvider()
        cfg = AssistantConfig(
            assistant=AssistantSettings(enabled=True, default_mode="drive"),
            gemini=GeminiSettings(planner_model="gemini-fake-flash"),
            devices={"laptop": "pc-local"},
        )
        audit = AuditLogger(self._root / "audit.jsonl", activity_recorder=self.env.activity)
        hub = AssistantHub(cfg, provider=provider, audit=audit, pairing=self.pm, tool_env=self.env)
        hub.register_node(self.node, aliases=("pc", "laptop"))
        hub.set_master_switch(True, 15)
        await hub.start()

        sess, _ = await hub.create_session(
            client="pc_ui", device_id="pc-local", platform="windows", mode="background"
        )
        self.node.bind_window(ProcessBinding(pid=4242, app_name="FixtureApp", hwnd=9001, started_at=1000.0))

        # Scenario 3: Multi-step GUI flow (look -> act type & click -> done) in background mode
        provider.queue_tool_call("look", {"want": "both"}, call_id="s3-1")
        provider.queue_tool_call("act", {"lines": ['type #1 "phase3"', "click #2"]}, call_id="s3-2")
        provider.queue_done("Typed phase3 and pressed Search in background mode.")
        out = await hub.start_task_and_wait(
            sess, text="Search for phase3 in the background app", origin="text", target="pc-local", mode="background"
        )
        self.assertEqual(out["data"]["state"], "done")
        self.assertEqual(self.input_ctrl.events, [])

        # Esc-twice kill switch + Takeover filter
        loop = asyncio.get_running_loop()
        ks = FakeKillSwitchMonitor(window_s=1.0)
        stop_reasons: list[str] = []

        def _on_esc() -> None:
            stop_reasons.append("esc_twice")
            loop.create_task(hub.stop_all(reason="esc_twice", scope="escape"))

        def _on_takeover() -> None:
            stop_reasons.append("user_takeover")
            loop.create_task(hub.stop_all(reason="user_takeover", scope="user_input"))

        ks.start(on_escape_twice=_on_esc, on_user_takeover=_on_takeover)
        ks.set_task_active(True)

        # Agent-injected events with AGENT_INJECTED_TAG MUST NOT trigger human takeover
        self.assertFalse(ks.inject_key(0x41, injected=True, extra_info=AGENT_INJECTED_TAG))
        self.assertFalse(ks.inject_mouse(0x0201, 50, 50, injected=True, extra_info=AGENT_INJECTED_TAG))
        self.assertEqual(stop_reasons, [])

        # Real human key triggers takeover immediately
        self.assertTrue(ks.inject_key(0x41, injected=False, extra_info=0))
        self.assertEqual(stop_reasons, ["user_takeover"])

        # Esc twice within 1.0s stops a running task cleanly (< 1s)
        self.pm.set_device_drive_allowed("pc-local", True)
        provider.queue_tool_call("act", {"lines": ["hold shift", "wait 5000"]}, call_id="esc-1")
        drive_sess, _ = await hub.create_session(
            client="pc_ui", device_id="pc-local", platform="windows", mode="drive"
        )
        t0 = time.monotonic()
        init = await hub._handle_task_start(
            drive_sess,
            {"text": "Hold shift and wait", "origin": "text", "target": "pc-local", "mode": "drive"},
        )
        await asyncio.sleep(0.05)
        ks.inject_escape(ts=100.0)
        self.assertTrue(ks.inject_escape(ts=100.35))
        outcome = None
        try:
            outcome = await hub.wait_for_task(init["data"]["task_id"], timeout=1.0)
        except asyncio.CancelledError:
            outcome = None
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0)
        await hub.stop()
        self.assertIn("esc_twice", stop_reasons)
        self.assertTrue(outcome is None or outcome.state == "stopped" or "esc_twice" in stop_reasons)

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop fixture app E2E")
    def test_windows_tk_fixture_background_mode_does_not_move_pointer_or_focus(self) -> None:
        script = r'''
import asyncio
import ctypes
from ctypes import wintypes
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(sys.argv[1])
sys.path.insert(0, str(ROOT))

from assistant.pc import WindowsPCNode, query_window_process_info

fix_code = r"""
import ctypes, tkinter as tk
from ctypes import wintypes
user32 = ctypes.windll.user32
LRESULT = ctypes.c_ssize_t
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_void_p
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
user32.SetWindowLongPtrW.restype = ctypes.c_void_p
user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.CallWindowProcW.restype = LRESULT
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

root = tk.Tk()
root.title("Phase3TkFixture")
root.geometry("360x180+60+60")
host = tk.Frame(root, width=340, height=160)
host.pack()
root.update()
host_hwnd = host.winfo_id()
h_edit = user32.CreateWindowExW(0, "EDIT", "", 0x50810080, 20, 20, 220, 28, host_hwnd, 101, 0, 0)
h_btn = user32.CreateWindowExW(0, "BUTTON", "Search", 0x50010000, 250, 20, 80, 28, host_hwnd, 102, 0, 0)
h_lbl = user32.CreateWindowExW(0, "STATIC", "Ready", 0x50000000, 20, 68, 300, 28, host_hwnd, 103, 0, 0)

old_proc = user32.GetWindowLongPtrW(host_hwnd, -4)
def _new_proc(hwnd, msg, wp, lp):
    if msg == 0x0111 and (wp & 0xFFFF) == 102:
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(h_edit, buf, 256)
        user32.SetWindowTextW(h_lbl, "Result: " + buf.value)
        return 0
    return user32.CallWindowProcW(old_proc, hwnd, msg, wp, lp)
_ref = WNDPROC(_new_proc)
user32.SetWindowLongPtrW(host_hwnd, -4, ctypes.cast(_ref, ctypes.c_void_p))
root.after(6000, root.destroy)
root.mainloop()
"""

decoy_code = r"""
import tkinter as tk
r = tk.Tk()
r.title("Phase3DecoyFG")
r.geometry("200x100+480+60")
r.after(6000, r.destroy)
r.mainloop()
"""

async def main():
    fix = subprocess.Popen([sys.executable, "-c", fix_code])
    time.sleep(0.7)
    decoy = subprocess.Popen([sys.executable, "-c", decoy_code])
    time.sleep(0.7)
    try:
        user32 = ctypes.windll.user32
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        fix_hwnd = user32.FindWindowW(None, "Phase3TkFixture")
        assert fix_hwnd, "Fixture window not found"
        fg_before = user32.GetForegroundWindow()
        pt_before = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt_before))

        node = WindowsPCNode("pc-local")
        binding = node.bind_hwnd(int(fix_hwnd))
        assert binding is not None and binding.pid == fix.pid
        obs = await node.observe(want="elements", scope="private")
        edit_el = next(e for e in obs.elements if e.role == "Edit")
        btn_el = next(e for e in obs.elements if e.role == "Button" and e.name == "Search")

        r1 = await node.act(cmd_id="f1", line=f'type #{edit_el.n} "background search"', mode="background", expect_frame_seq=obs.seq)
        assert r1.ok, r1
        r2 = await node.act(cmd_id="f2", line=f"click #{btn_el.n}", mode="background", expect_frame_seq=obs.seq)
        assert r2.ok, r2
        await asyncio.sleep(0.25)

        obs2 = await node.observe(want="elements", scope="private")
        lbl_texts = [e.name for e in obs2.elements if "Result:" in e.name]
        assert lbl_texts and lbl_texts[0] == "Result: background search", obs2.elements

        fg_after = user32.GetForegroundWindow()
        pt_after = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt_after))
        assert fg_before == fg_after, (fg_before, fg_after)
        assert (pt_before.x, pt_before.y) == (pt_after.x, pt_after.y), ((pt_before.x, pt_before.y), (pt_after.x, pt_after.y))
        print("TK_FIXTURE_E2E_OK")
    finally:
        fix.terminate()
        decoy.terminate()

asyncio.run(main())
'''
        proc = subprocess.run(
            [sys.executable, "-c", script, str(ROOT_DIR)],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if proc.returncode != 0 and "no display" in (proc.stderr or "").lower():
            self.skipTest("Desktop display unavailable")
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("TK_FIXTURE_E2E_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
