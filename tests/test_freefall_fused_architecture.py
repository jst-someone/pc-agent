"""End-to-end verification tests for the fused Freefall + DeskDive + Opensky + OpenDive + agent-desktop assistant."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest

from assistant.config import AssistantConfig, config_from_dict, load_config, save_config
from assistant.hub import AssistantHub
from assistant.mcp_server import FreefallMCPServer, MCP_TOOLS, format_mcp_client_config
from assistant.metrics import LatencyRecorder, LatencySample
from assistant.nodes import FakeNode
from assistant.pc.frames import FakeFrameGrabber, ScreenObserver
from assistant.pc.overlay import FakeOverlay
from assistant.pc.snapshot_refs import HumanActivityGuard, SnapshotRefRegistry, StaleRefError
from assistant.providers.base import AssistantProvider, DecisionResult, ModelInfo, PlannerTurn, StreamEvent, TranscriptionResult
from assistant.providers.dexter import DexterSecurityError, validate_dexter_url
from assistant.providers.local_decider import LocalDecider
from assistant.providers.router import RouterProvider, parse_provider_spec
from assistant.voice.stt_local import WhisperLoopbackPolicyError, validate_loopback_url


class _StreamingMockProvider(AssistantProvider):
    """Simulates a true line-by-line streaming planner (Freefall pattern)."""

    def __init__(self, lines: list[str]) -> None:
        self._lines = list(lines)

    async def plan_stream(self, *, system_prompt, messages, tools, frames=None, model=""):
        for ln in self._lines:
            await asyncio.sleep(0.001)
            yield StreamEvent(kind="line", line=ln)
        yield StreamEvent(kind="turn_done", turn=PlannerTurn(done="Streamed steps done.", text="\n".join(self._lines)))

    async def plan_step(self, *, system_prompt, messages, tools, frames=None, model=""):
        return PlannerTurn(done="fallback")

    async def decide(self, *, prompt, context=None, model=""):
        return await LocalDecider().decide(prompt=prompt, context=context)

    async def transcribe(self, *, audio_pcm16, sample_rate=16000, language_hint="auto", model=""):
        return TranscriptionResult(text="scroll down", language="en")

    async def list_models(self):
        return [ModelInfo(name="mock:stream", supported_methods=("generateContent",))]


class FusedAssistantArchitectureTests(unittest.TestCase):
    def test_config_roundtrip_and_secret_rejection(self) -> None:
        cfg = AssistantConfig()
        cfg.freefall.provider = "openrouter:openai/gpt-4o-mini"
        cfg.freefall.decider = "local"
        cfg.freefall.excluded_apps = ["1password", "bitwarden"]
        cfg.app_notes = {"outlook": ["Sign emails as Aman"]}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "assistant.toml"
            save_config(cfg, p)
            loaded = load_config(p, strict=True)
            self.assertEqual(loaded.freefall.provider, "openrouter:openai/gpt-4o-mini")
            self.assertEqual(loaded.freefall.excluded_apps, ["1password", "bitwarden"])
            self.assertEqual(loaded.app_notes.get("outlook"), ["Sign emails as Aman"])
        with self.assertRaises(Exception):
            config_from_dict({"freefall": {"openai_api_key": "sk-secret"}})

    def test_router_specs_and_local_decider(self) -> None:
        self.assertEqual(parse_provider_spec("openai:gpt-4o-mini"), ("openai", "gpt-4o-mini"))
        self.assertEqual(parse_provider_spec("claudecode:"), ("claudecode", ""))
        self.assertEqual(parse_provider_spec("fake:demo"), ("fake", "demo"))
        cfg = AssistantConfig()
        cfg.freefall.provider = "fake:demo"
        cfg.freefall.decider = "local"
        router = RouterProvider(cfg)
        dec_safe = asyncio.run(router.decide(prompt="check battery status"))
        dec_risk = asyncio.run(router.decide(prompt="delete all files and format disk"))
        self.assertEqual(dec_safe.risk, 0)
        self.assertGreaterEqual(dec_risk.risk, 3)

    def test_whisper_loopback_and_dexter_security(self) -> None:
        self.assertEqual(validate_loopback_url("http://127.0.0.1:8178/inference"), "http://127.0.0.1:8178/inference")
        with self.assertRaises(WhisperLoopbackPolicyError):
            validate_loopback_url("http://192.168.1.50:8178/inference")
        with self.assertRaises(WhisperLoopbackPolicyError):
            validate_loopback_url("https://api.openai.com/v1/audio")

        url, _ = validate_dexter_url("ws://127.0.0.1:9000/ws")
        self.assertTrue(url.startswith("ws://127.0.0.1"))
        with self.assertRaises(DexterSecurityError):
            validate_dexter_url("ws://gpu.example.com/ws")
        with self.assertRaises(DexterSecurityError):
            validate_dexter_url("wss://gpu.example.com/ws", shared_key="")
        ok_url, hdrs = validate_dexter_url("wss://gpu.example.com/ws", shared_key="secret-k")
        self.assertEqual(ok_url, "wss://gpu.example.com/ws")
        self.assertEqual(hdrs["X-Dexter-Key"], "secret-k")

    def test_snapshot_refs_and_human_activity_guard(self) -> None:
        reg = SnapshotRefRegistry(max_age_s=10.0)
        ctx = reg.register([{"n": 8, "role": "button", "name": "Apply"}], foreground_app="Settings", now=100.0)
        ref = ctx.ref_for(8)
        self.assertTrue(ref.startswith("@s"))
        el = reg.resolve(ref, current_app="Settings", now=102.0)
        self.assertEqual(el["name"], "Apply")
        with self.assertRaises(StaleRefError):
            reg.resolve("@e8", current_app="Settings", now=102.0)  # bare ref rejected
        with self.assertRaises(StaleRefError):
            reg.resolve(ref, current_app="Chrome", now=102.0)  # app changed -> STALE_REF

        guard = HumanActivityGuard()
        ok, _ = guard.check_plan_fresh(10.0)
        self.assertTrue(ok)
        guard.note_human_input("mouse_move", now=10.5)
        ok2, reason = guard.check_plan_fresh(10.0)
        self.assertFalse(ok2)
        self.assertIn("mouse_move", reason)

    def test_excluded_apps_and_six_clocks(self) -> None:
        grab = FakeFrameGrabber()
        grab.app_name = "Bitwarden"
        obs = ScreenObserver(grab, excluded_apps=("bitwarden", "1password"))
        frame, changed, err = obs.capture(scope="full", force=True)
        self.assertIsNone(frame)
        self.assertEqual(err, "excluded_app")

        with tempfile.TemporaryDirectory() as td:
            rec = LatencyRecorder(runs_dir=td)
            rec.record(LatencySample(task_id="t1", tier="tier2", task_start_ts=1.0, done_ts=1.2, observation_ms=12.0, inference_ms=140.0, dispatch_ms=8.0))
            tbl = rec.format_six_clocks_table()
            self.assertIn("Inference", tbl)
            self.assertTrue(list(Path(td).glob("*.jsonl")))

    def test_streaming_line_dispatch_and_mcp_physical_gate(self) -> None:
        async def _run():
            cfg = AssistantConfig()
            cfg.freefall.streaming_lines = True
            cfg.freefall.log_runs = False
            ov = FakeOverlay()
            hub = AssistantHub(config=cfg, provider=_StreamingMockProvider(["say \"Opening\"", "scroll down 2"]), overlay=ov)
            hub.set_master_switch(True, None, persist=False)
            hub.register_node(FakeNode(device_id="pc-local", platform="windows"), aliases=("pc",))

            # Verify streaming execution
            sess, _ = await hub.create_session(client="pc_ui", device_id="local", platform="windows", capabilities=(), mode="background", scope="private", is_remote=False)
            await hub._handle_task_start(sess, {"text": "scroll slightly on page", "origin": "text", "target": "pc", "mode": "background", "lang": "auto"})
            for r in hub._tasks.values():
                if r.asyncio_task:
                    await r.asyncio_task
            self.assertTrue(any(r.state == "done" for r in hub._tasks.values()))

            # Verify MCP 9 tools + DeskDive physical-only gate (cannot bypass confirm/deny)
            srv = FreefallMCPServer(hub, default_mode="dry-run")
            listed = await srv.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(len(listed["result"]["tools"]), 9)
            obs_res = await srv.call_tool("freefall_observe")
            self.assertTrue(obs_res["ok"])
            blocked = await srv.call_tool("freefall_act", {"lines": ["type \"sudo rm -rf /\""]})
            self.assertFalse(blocked["ok"])
            self.assertIn("Physical-only gate", blocked["message"])
            cfg_out = format_mcp_client_config()
            self.assertIn("pc-helper-freefall", cfg_out["mcpServers"])
            self.assertFalse(hub.is_paused())
            self.assertTrue(hub.set_paused(True))
            self.assertTrue(hub.is_paused())
            self.assertFalse(hub.set_paused(False))
            self.assertFalse(hub.is_paused())

        asyncio.run(_run())



    def test_p0_observation_redact_otp_and_node_element_coercion(self) -> None:
        from assistant.nodes import NodeElement
        from assistant.pc.locator import classify_modal
        from assistant.pc.observation import build_observation

        phone_els = [
            NodeElement(n=1, role="Button", name="Wi-Fi code 482910", rect={"x": 10, "y": 20, "w": 80, "h": 40}, enabled=True, secure=False),
            NodeElement(n=2, role="Edit", name="Password", rect={"x": 10, "y": 80, "w": 80, "h": 40}, enabled=True, secure=True),
        ]
        obs_redacted = build_observation(window_title="Settings OTP 918273", elements=phone_els, redact_otp=True)
        self.assertEqual(len(obs_redacted.elements), 1)
        self.assertNotIn("482910", obs_redacted.elements[0].name)
        self.assertNotIn("918273", obs_redacted.window_title)
        modal = classify_modal(obs_redacted)
        self.assertFalse(modal.is_modal)
        self.assertEqual(modal.kind, "none")

        obs_raw = build_observation(window_title="Settings 918273", elements=phone_els, redact_otp=False)
        self.assertIn("918273", obs_raw.window_title)

    def test_pre_frame_consent_and_accessibility_first_mode(self) -> None:
        from assistant.privacy_consent import build_consent_disclosure, requires_first_frame_consent

        # Local-only setup needs zero cloud consent
        cfg_local = AssistantConfig()
        cfg_local.freefall.provider = "ollama:qwen2.5vl:latest"
        cfg_local.freefall.decider = "local"
        cfg_local.freefall.stt_backend = "whisper-local"
        disc_local = build_consent_disclosure(cfg_local)
        self.assertTrue(disc_local.all_local)
        self.assertFalse(requires_first_frame_consent(cfg_local))

        # Cloud setup requires consent & re-prompts if vendor changes
        cfg_cloud = AssistantConfig()
        cfg_cloud.freefall.provider = "openai:gpt-4o-mini"
        cfg_cloud.freefall.accessibility_first = True
        disc_oa = build_consent_disclosure(cfg_cloud)
        self.assertFalse(disc_oa.all_local)
        self.assertTrue(requires_first_frame_consent(cfg_cloud))
        self.assertNotIn("screen frames", disc_oa.summary_text)  # accessibility_first omits frames!

        cfg_cloud.privacy.disclosure_accepted = True
        cfg_cloud.privacy.consented_services_hash = disc_oa.digest
        self.assertFalse(requires_first_frame_consent(cfg_cloud))

        # Switching to Anthropic invalidates prior consent digest
        cfg_cloud.freefall.provider = "anthropic:claude-sonnet-4-5"
        self.assertTrue(requires_first_frame_consent(cfg_cloud))

    def test_explorer_downloads_parsing_and_phone_battery_routing(self) -> None:
        from assistant.instant import match_instant
        from assistant.local_info import is_local_info_query, is_phone_device_query

        for phrase in ("open explorer and go to Downloads", "open Downloads folder", "open file explorer downloads"):
            m = match_instant(phrase, platform="windows")
            self.assertIsNotNone(m, f"Failed to parse: {phrase}")
            assert m is not None
            self.assertEqual(m.kind, "open_folder")
            self.assertIn("Downloads", m.lines[0])

        self.assertFalse(is_local_info_query("What is using my RAM?"))
        self.assertFalse(is_local_info_query("check my phone battery"))
        self.assertTrue(is_phone_device_query("check my phone battery"))
        self.assertTrue(is_local_info_query("check CPU and RAM"))

    def test_real_pause_resume_duplicate_typing_and_cursor_glide(self) -> None:
        from assistant.pc.frames import FakeFrameGrabber, ScreenObserver
        from assistant.pc.pc_node import WindowsPCNode
        from assistant.pc.uia import FakeUIABackend
        from assistant.providers.fake import FakeProvider

        class _MockInput:
            def __init__(self) -> None:
                self.events: list[tuple] = []
            def move_abs_px(self, x, y, tag=0): self.events.append(("move", x, y))
            def click(self, btn="left", tag=0): self.events.append(("click", btn))
            def double_click(self): self.events.append(("double",))
            def type_text(self, text, tag=0): self.events.append(("type", text))
            def key_text(self, text): self.events.append(("type", text))
            def mouse_up(self, b): pass
            def key_up(self, k): pass

        async def _run() -> None:
            cfg = AssistantConfig()
            cfg.assistant.default_mode = "drive"
            cfg.freefall.log_runs = False
            ov = FakeOverlay()
            uia = FakeUIABackend()
            inp = _MockInput()
            node = WindowsPCNode(
                "pc-local",
                observer=ScreenObserver(FakeFrameGrabber()),
                uia=uia,
                overlay=ov,
                input_ctrl=inp,
                uac_checker=lambda: (False, ""),
                type_char_delay_s=0.0,
            )
            prov = FakeProvider()
            hub = AssistantHub(config=cfg, provider=prov, overlay=ov)
            hub.set_master_switch(True, None, persist=False)
            hub.register_node(node, aliases=("pc",))
            sess, _ = await hub.create_session(client="pc_ui", device_id="local", platform="windows", capabilities=(), mode="drive", scope="private", is_remote=False)

            # 1. Exact-once typing via live WindowsPCNode.read_focused_text()
            uia.values[1] = "hello onyx"
            uia.focused_n = 1
            self.assertEqual(node.read_focused_text(), "hello onyx")
            prov.queue_tool_call("act", {"lines": ['type "hello onyx"']}, call_id="dup1")
            prov.queue_done("Typed once.")
            res_dup = await hub.start_task_and_wait(sess, text="enter the greeting into box", target="pc", mode="drive")
            self.assertEqual(res_dup["data"]["state"], "done")
            self.assertEqual([e for e in inp.events if e[0] == "type"], [])

            # 2. Double-click cursor glide (#16)
            prov.queue_tool_call("act", {"lines": ["double 400 300"]}, call_id="dbl1")
            prov.queue_done("Double clicked.")
            res_dbl = await hub.start_task_and_wait(sess, text="double click target", target="pc", mode="drive")
            self.assertEqual(res_dbl["data"]["state"], "done")
            self.assertTrue(any((x, y) == (400, 300) for x, y, _ in ov.cursor_history), f"cursor_history={ov.cursor_history}")

            # 3. Real async Pause/Resume mid-task (#17)
            hub.set_paused(True)
            prov.queue_done("Resumed and completed.")
            task_coro = asyncio.create_task(hub.start_task_and_wait(sess, text="paused test task", target="pc", mode="background"))
            await asyncio.sleep(0.08)
            self.assertFalse(task_coro.done(), "Task should remain paused until resumed!")
            hub.set_paused(False)
            res_resumed = await asyncio.wait_for(task_coro, timeout=3.0)
            self.assertEqual(res_resumed["data"]["state"], "done")

            # 4. Safe defaults in PairingManager (#12, #13, #14)
            import pairing as pairing_mod
            orig_cfg = pairing_mod.CONFIG_PATH
            try:
                with tempfile.TemporaryDirectory() as td:
                    pairing_mod.CONFIG_PATH = Path(td) / "agent.json"
                    pm = pairing_mod.PairingManager()
                    self.assertEqual(pm.default_preset, "standard")
                    self.assertEqual(pm.default_expiry_days, 7)
                    self.assertTrue(bool(pm.allowed_folders))
                    self.assertIn("Downloads", pm.allowed_folders[0])
            finally:
                pairing_mod.CONFIG_PATH = orig_cfg

        asyncio.run(_run())



    def test_cognitive_brain_v4_primitives_and_live_qa_fixes(self) -> None:
        from assistant.brain import build_system_prompt
        from assistant.cognitive import (
            ReflectionEngine,
            TaskBlackboard,
            TrajectoryCompactor,
            annotate_set_of_mark,
            crop_zoom_region,
            should_auto_observe_first,
        )
        from assistant.commands import parse_command_line
        from assistant.instant import match_instant
        from assistant.providers.fake import FakeProvider
        from assistant.tools import ToolContext, build_default_tool_registry
        from ui.pages.assistant_parts import resolve_assistant_state

        # 1. Operating-manual system prompt (OBSERVE -> THINK -> ACT -> VERIFY)
        p_guide = build_system_prompt(platform="windows", mode="guide", scope="full", language="en", target_device="pc-local")
        self.assertIn("OBSERVE", p_guide)
        self.assertIn("THINK", p_guide)
        self.assertIn("phone_status", p_guide)
        self.assertIn("zoom(", p_guide)

        # 2. Labeled Guide annotations parse cleanly in commands.py
        c_hl = parse_command_line('highlight 100 200 120 40 "Run Task"', platform="windows", mode="guide")
        self.assertEqual(c_hl.verb, "highlight")
        self.assertEqual(c_hl.text, "Run Task")
        c_cir = parse_command_line('circle 100 200 24 "Click"', platform="windows", mode="guide")
        self.assertEqual(c_cir.text, "Click")

        # 3. Proactive auto-observe + Blackboard + Reflection loop breaker + TrajectoryCompactor
        self.assertTrue(should_auto_observe_first("where is the Run button", mode="background", tools_only=False))
        self.assertTrue(should_auto_observe_first("anything", mode="guide", tools_only=False))
        self.assertFalse(should_auto_observe_first("check battery", mode="background", tools_only=False))

        board = TaskBlackboard(task_id="t1", goal="Open Notepad and type hello", target_device="pc", platform="windows", mode="drive")
        board.record_typed("hello")
        self.assertTrue(board.has_typed("HELLO"))
        refl = ReflectionEngine(max_same_action=2, max_stagnant_turns=2)
        board.note_action("act:type:hello", step_idx=1, ok=True, summary="Typed hello")
        self.assertEqual(refl.reflect(board, action_sig="act:type:hello", action_ok=True).status, "continue")
        board.note_action("act:type:hello", step_idx=2, ok=True, summary="Typed hello")
        v_loop = refl.reflect(board, action_sig="act:type:hello", action_ok=True, last_message="Typed hello")
        self.assertEqual(v_loop.status, "force_done")

        comp = TrajectoryCompactor(max_messages=6)
        msgs = [{"role": "user", "text": f"m{i}"} for i in range(10)]
        compacted = comp.compact(msgs, board)
        self.assertEqual(len(compacted), 6)
        self.assertIn("[BLACKBOARD]", compacted[1]["text"])

        # 4. Set-of-Mark & Zoom image helpers
        from PIL import Image
        import io
        im = Image.new("RGB", (320, 200), (20, 30, 40))
        buf = io.BytesIO()
        im.save(buf, format="JPEG")
        raw_jpg = buf.getvalue()
        som_jpg = annotate_set_of_mark(raw_jpg, [{"n": 1, "role": "Button", "name": "Run", "rect": {"x": 20, "y": 30, "w": 80, "h": 30}, "secure": False}])
        self.assertTrue(len(som_jpg) > 100)
        zoom_jpg = crop_zoom_region(raw_jpg, 10, 10, 100, 60)
        self.assertIsNotNone(zoom_jpg)

        # 5. Explorer Downloads parsing
        for phrase in ("open explorer downloads", "open File Explorer > Downloads", "open explorer and go to Downloads"):
            m = match_instant(phrase, platform="windows")
            self.assertIsNotNone(m, f"Missed phrasing: {phrase}")
            assert m is not None
            self.assertEqual(m.kind, "open_folder")

        # 6. Pause UI badge state
        self.assertEqual(resolve_assistant_state("paused", "idle"), ("Paused", "warn"))

        # 7. Async: phone_status, phone_launch_app dual args, Guide highlight+cursor+zoom, pause_for_takeover
        async def _run() -> None:
            reg = build_default_tool_registry()
            sent_android: list[tuple[str, dict]] = []

            async def _disp(tname: str, targs: dict) -> dict:
                sent_android.append((tname, dict(targs)))
                return {"ok": True, "message": "Opened Settings"}

            class _FakeLink:
                connected = True
                status = {"model": "Redmi", "battery": 74, "charging": True, "network": "Wi-Fi", "dnd": False}
                def refresh_status(self): return True

            ctx = ToolContext(device_id="pc", permissions={"input": True, "system_info": True}, node_type="android", phone_link=_FakeLink(), android_dispatcher=_disp)
            r_app = await reg.invoke("phone_launch_app", {"target": "Settings"}, ctx)
            self.assertTrue(r_app.ok)
            self.assertEqual(sent_android[-1][1]["app"], "Settings")
            self.assertEqual(sent_android[-1][1]["target"], "Settings")

            r_bat = await reg.invoke("phone_status", {}, ctx)
            self.assertTrue(r_bat.ok)
            self.assertIn("74%", r_bat.message)

            cfg = AssistantConfig()
            cfg.freefall.log_runs = False
            cfg.freefall.accessibility_first = True
            ov = FakeOverlay()
            prov = FakeProvider()
            hub = AssistantHub(config=cfg, provider=prov, overlay=ov)
            hub.set_master_switch(True, None, persist=False)
            fn = FakeNode(device_id="pc-local", platform="windows")
            fn.overlay = ov
            fn.frame_jpeg = raw_jpg
            hub.register_node(fn, aliases=("pc",))
            sess, _ = await hub.create_session(client="pc_ui", device_id="local", platform="windows", capabilities=(), mode="guide", scope="full", is_remote=False)
            prov.queue_tool_call("look", {"want": "both"}, call_id="g1")
            prov.queue_tool_call("zoom", {"x": 10, "y": 10, "w": 100, "h": 60}, call_id="g1b")
            prov.queue_tool_call("act", {"lines": ['highlight 100 200 120 40 "Run Task"']}, call_id="g2")
            prov.queue_done("Highlighted Run Task.")
            out_g = await hub.start_task_and_wait(sess, text="where is the run button", target="pc", mode="guide")
            self.assertEqual(out_g["data"]["state"], "done")
            self.assertTrue(len(ov.cursor_history) > 0, f"cursor_history empty! out={out_g}")

        asyncio.run(_run())



    def test_brain_v5_long_horizon_planner_verifier_and_full_ui_mouse_keyboard(self) -> None:
        from assistant.cognitive import (
            CompletionVerifier,
            ReflectionEngine,
            SubtaskPlan,
            TaskBlackboard,
            is_complex_multi_step_prompt,
        )
        from assistant.commands import parse_command_line
        from assistant.pc.frames import FakeFrameGrabber, ScreenObserver
        from assistant.pc.kill_switch import AGENT_INJECTED_TAG
        from assistant.pc.pc_node import WindowsPCNode
        from assistant.pc.uia import FakeUIABackend
        from assistant.providers.fake import FakeProvider

        # 1. Full UI mouse & keyboard verbs parse cleanly
        c_rc = parse_command_line("rightclick 120 240", platform="windows", mode="drive")
        self.assertEqual((c_rc.verb, c_rc.button, c_rc.coords), ("click", "right", (120, 240)))
        c_mc = parse_command_line("middleclick 300 400", platform="windows", mode="drive")
        self.assertEqual((c_mc.verb, c_mc.button, c_mc.coords), ("click", "middle", (300, 400)))
        c_cm = parse_command_line("click #2 middle", platform="windows", mode="drive")
        self.assertEqual((c_cm.verb, c_cm.element, c_cm.button), ("click", 2, "middle"))
        c_tr = parse_command_line("triple 150 250", platform="windows", mode="drive")
        self.assertEqual((c_tr.verb, c_tr.coords), ("triple", (150, 250)))
        c_md = parse_command_line("mousedown right", platform="windows", mode="drive")
        self.assertEqual((c_md.verb, c_md.button), ("mousedown", "right"))
        c_mu = parse_command_line("mouseup right", platform="windows", mode="drive")
        self.assertEqual((c_mu.verb, c_mu.button), ("mouseup", "right"))
        c_dr = parse_command_line("drag 10 20 300 400 right", platform="windows", mode="drive")
        self.assertEqual((c_dr.verb, c_dr.button, c_dr.coords), ("drag", "right", (10, 20, 300, 400)))

        # 2. Multi-step prompts bypass single-action Tier 1 regexes
        self.assertTrue(is_complex_multi_step_prompt("open Chrome and then search weather and write it in Notepad"))
        self.assertFalse(is_complex_multi_step_prompt("open Chrome"))

        # 3. 3-Tier Loop Breaker escalation (Tier 1 -> Tier 2 -> Tier 3)
        board = TaskBlackboard(task_id="lh1", goal="Multi-app workflow", target_device="pc", platform="windows", mode="drive")
        refl = ReflectionEngine(max_same_action=2, max_stagnant_turns=2)
        for attempt, want_tier in ((1, 0), (2, 1), (3, 2), (4, 3)):
            board.note_action("tool:bad", step_idx=attempt, ok=False, summary="err")
            v = refl.reflect(board, action_sig="tool:bad", action_ok=False, last_message="err")
            self.assertEqual(v.tier, want_tier)

        # 4. Async end-to-end: full tagged mouse+keyboard execution + `plan` checklist + CompletionVerifier bounce!
        class _TaggedMockInput:
            def __init__(self) -> None:
                self.log: list[tuple] = []
            def move_abs_px(self, x, y, extra_info=0): self.log.append(("move", x, y, extra_info))
            def click(self, button="left", extra_info=0): self.log.append(("click", button, extra_info))
            def double_click(self, button="left", extra_info=0): self.log.append(("double", button, extra_info))
            def triple_click(self, button="left", extra_info=0): self.log.append(("triple", button, extra_info))
            def mouse_down(self, button="left", extra_info=0): self.log.append(("mdown", button, extra_info))
            def mouse_up(self, button="left", extra_info=0): self.log.append(("mup", button, extra_info))
            def scroll(self, amt, extra_info=0): self.log.append(("scroll", amt, extra_info))
            def hscroll(self, amt, extra_info=0): self.log.append(("hscroll", amt, extra_info))
            def press_key(self, key, extra_info=0): self.log.append(("press", key, extra_info))
            def hotkey(self, keys, extra_info=0): self.log.append(("hotkey", tuple(keys), extra_info))
            def key_down(self, key, extra_info=0): self.log.append(("kdown", key, extra_info))
            def key_up(self, key, extra_info=0): self.log.append(("kup", key, extra_info))
            def type_text(self, text, extra_info=0): self.log.append(("type", text, extra_info))

        async def _run() -> None:
            inp = _TaggedMockInput()
            ov = FakeOverlay()
            node = WindowsPCNode(
                "pc-local",
                observer=ScreenObserver(FakeFrameGrabber()),
                uia=FakeUIABackend(),
                overlay=ov,
                input_ctrl=inp,
                uac_checker=lambda: (False, ""),
                type_char_delay_s=0.0,
            )
            # Execute full mouse + keyboard suite and verify every single call carries AGENT_INJECTED_TAG!
            for line in (
                "rightclick 200 300",
                "triple 200 300",
                "drag 100 100 260 260 left",
                "press ctrl+shift+p",
                "scroll 200 300 0 -120",
            ):
                ar = await node.act(cmd_id="v5", line=line, mode="drive")
                self.assertTrue(ar.ok, f"Failed {line}: {ar}")
            # Confirm smooth drag interpolated multiple move steps + AGENT_INJECTED_TAG on all calls!
            move_events = [e for e in inp.log if e[0] == "move"]
            self.assertGreaterEqual(len(move_events), 10)
            self.assertTrue(all(e[-1] == AGENT_INJECTED_TAG for e in inp.log), f"Untagged input found: {inp.log}")

            # Verify CompletionVerifier blocks premature `done` when sub-task #2 is still pending!
            cfg = AssistantConfig()
            cfg.assistant.default_mode = "drive"
            cfg.freefall.log_runs = False
            cfg.freefall.verify_before_done = True
            prov = FakeProvider()
            hub = AssistantHub(config=cfg, provider=prov, overlay=ov)
            hub.set_master_switch(True, None, persist=False)
            hub.register_node(node, aliases=("pc",))
            sess, _ = await hub.create_session(client="pc_ui", device_id="local", platform="windows", capabilities=(), mode="drive", scope="full", is_remote=False)

            prov.queue_tool_call("plan", {
                "steps": [
                    {"description": "Step 1: focus window", "success_criteria": "focused", "status": "done"},
                    {"description": "Step 2: write final note", "success_criteria": "note written", "status": "pending"},
                ],
                "variables": {"topic": "OSWorld"},
            }, call_id="p1")
            prov.queue_done("Premature done before step 2.")  # Should be bounced by CompletionVerifier!
            prov.queue_tool_call("plan", {"update_index": 2, "status": "done", "evidence": "Note written"}, call_id="p2")
            prov.queue_done("All 2 sub-tasks verified and completed.")

            res = await hub.start_task_and_wait(sess, text="First open Chrome and then summarize into Notepad", target="pc", mode="drive")
            self.assertEqual(res["data"]["state"], "done")
            self.assertIn("All 2 sub-tasks verified", res["data"]["summary"])

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
