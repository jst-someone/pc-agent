"""Shared Phase 17 E2E harness: real Hub + Brain + ToolRegistry + SafetyGate on fakes.

No network, microphone, or real desktop is required. Actions mutate a small
in-memory FakeDesktopState so Observation, ElementLocator, ActionVerifier,
adapters, cursor glides, annotations, and the Stop pill all run end to end.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
import tempfile
import time
from typing import Any, Callable

from assistant.config import AssistantConfig, AssistantSettings, GeminiSettings, PrivacySettings
from assistant.gate import SafetyGate
from assistant.hub import AssistantHub, ClientSession
from assistant.nodes import NodeRegistry
from assistant.pc.coords import CoordinateMapper, MonitorInfo
from assistant.pc.kill_switch import AGENT_INJECTED_TAG, FakeKillSwitchMonitor
from assistant.pc.observation import Observation, OcrBlock, ScreenMetrics, build_observation
from assistant.pc.overlay import FakeOverlay
from assistant.pc.uia import UIAElementRecord
from assistant.providers.fake import FakeProvider
from assistant.protocol import make_envelope
from assistant.tools import ToolRegistry, build_default_tool_registry


@dataclass
class FakeWindow:
    title: str
    process_name: str
    url_or_tab: str = ""
    elements: list[UIAElementRecord] = field(default_factory=list)
    rect: tuple[int, int, int, int] = (0, 0, 1280, 720)


class FakeDesktopState:
    """Mutable fake desktop so actions really change observable state."""

    def __init__(self) -> None:
        self.windows: dict[str, FakeWindow] = {}
        self.active_window_key: str = ""
        self.files: dict[str, str] = {}
        self.processes: set[str] = set()
        self.ocr_blocks: list[OcrBlock] = []
        self.typed_events: list[dict[str, Any]] = []
        self.click_events: list[dict[str, Any]] = []
        self.metrics: ScreenMetrics = ScreenMetrics(monitor_id="primary", width=1920, height=1080, dpi=96, scale=1.0)
        self.clipboard: str = ""
        self.default_notepad_tab: str = "Untitled - Notepad"

    def set_window(
        self,
        key: str,
        title: str,
        process_name: str,
        *,
        elements: list[UIAElementRecord] | None = None,
        url_or_tab: str = "",
        activate: bool = True,
    ) -> FakeWindow:
        win = FakeWindow(
            title=title,
            process_name=process_name,
            url_or_tab=url_or_tab,
            elements=list(elements or []),
        )
        self.windows[key] = win
        self.processes.add(process_name.lower())
        if activate:
            self.active_window_key = key
        return win

    def active_window(self) -> FakeWindow | None:
        return self.windows.get(self.active_window_key)

    def build_observation(self, *, redact_otp: bool = True) -> Observation:
        win = self.active_window()
        if win is None:
            return build_observation(
                window_title="Desktop",
                process_name="explorer.exe",
                elements=[],
                ocr_blocks=self.ocr_blocks,
                metrics=self.metrics,
                redact_otp=redact_otp,
            )
        focused = next((el for el in win.elements if el.role.lower() in ("edit", "document")), None)
        return build_observation(
            window_title=win.title,
            process_name=win.process_name,
            focused_element=focused,
            elements=win.elements,
            ocr_blocks=self.ocr_blocks,
            url_or_tab_title=win.url_or_tab,
            metrics=self.metrics,
            redact_otp=redact_otp,
        )


class HarnessPCNode:
    """Fake PC node compatible with AssistantBrain + Phase 17 observe/act/verify."""

    def __init__(
        self,
        desktop: FakeDesktopState,
        overlay: FakeOverlay,
        kill_switch: FakeKillSwitchMonitor,
        *,
        device_id: str = "local_pc",
        cursor_speed: float = 1.0,
    ) -> None:
        self.desktop = desktop
        self.overlay = overlay
        self.kill_switch = kill_switch
        self.device_id = device_id
        self.name = "Test PC"
        self.platform = "windows"
        self.node_kind = "pc"
        self.cursor_speed = cursor_speed
        self.last_elements: list[UIAElementRecord] = []
        self.observe_calls: int = 0
        self.cursor_moves: list[tuple[int, int, float]] = []
        self.action_log: list[dict[str, Any]] = []
        self.stopped: bool = False
        self._text_values: dict[str, str] = {}
        self.mapper = CoordinateMapper(MonitorInfo(id="primary", origin_x=0, origin_y=0, width=1920, height=1080))

    def to_session_summary(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "platform": self.platform,
            "online": True,
            "capabilities": ["input", "system_info", "uia"],
        }

    def observe(self) -> Observation:
        self.observe_calls += 1
        obs = self.desktop.build_observation(redact_otp=True)
        self.last_elements = list(obs.elements)
        return obs

    def _glide_and_tag(self, x: int, y: int, label: str = "") -> None:
        self.overlay.move_cursor_smooth(0, 0, x, y, speed=self.cursor_speed, label=label)
        self.cursor_moves.append((x, y, self.cursor_speed))
        # Tagged event so TakeoverFilter ignores it
        self.kill_switch.takeover.is_human_mouse(msg=0x0200, x=x, y=y, injected=True, extra_info=AGENT_INJECTED_TAG)

    def _click_element_center(self, el: UIAElementRecord, label: str = "") -> tuple[int, int]:
        cx = (el.rect[0] + el.rect[2]) // 2
        cy = (el.rect[1] + el.rect[3]) // 2
        sx, sy = self.mapper.frame_to_screen(cx, cy) if hasattr(self.mapper, "frame_to_screen") else (cx, cy)
        self._glide_and_tag(sx, sy, label=label or f"Clicking {el.name}")
        self.desktop.click_events.append({"x": sx, "y": sy, "element": el.name, "tag": AGENT_INJECTED_TAG})
        return sx, sy

    def read_focused_text(self) -> str:
        return self._text_values.get(self.desktop.active_window_key, "")

    async def get_state(self) -> Any:
        from types import SimpleNamespace

        win = self.desktop.active_window()
        return SimpleNamespace(foreground_app=(win.title if win else "Desktop"), locked=False, secure_ok=True)

    @property
    def secure_ok(self) -> bool:
        return True

    async def stop(self, scope: str = "escape") -> list[str]:
        self.stopped = True
        self.overlay.clear()
        self.overlay.hide_stop_pill()
        return []

    async def execute(self, cmd: Any, *, mode: str = "drive", scope: str = "private", **kw: Any) -> dict[str, Any]:
        self.action_log.append({"verb": getattr(cmd, "verb", ""), "text": getattr(cmd, "text", ""), "mode": mode})
        verb = str(getattr(cmd, "verb", "") or "").lower()
        text = str(getattr(cmd, "text", "") or "")
        if verb == "open":
            low = text.lower()
            if "notepad" in low:
                existing = self.desktop.windows.get("notepad")
                if existing is None:
                    self.desktop.set_window(
                        "notepad",
                        self.desktop.default_notepad_tab,
                        "notepad.exe",
                        elements=[UIAElementRecord(n=1, role="Document", name="Text Editor", rect=(100, 100, 900, 600), automation_id="editor")],
                    )
                else:
                    self.desktop.active_window_key = "notepad"
                return {"ok": True, "message": "Opened Notepad", "via": "uia"}
            if "code" in low or "vs code" in low:
                self.desktop.set_window(
                    "vscode",
                    "Visual Studio Code",
                    "code.exe",
                    elements=[UIAElementRecord(n=1, role="Edit", name="Editor", rect=(200, 100, 1200, 700), automation_id="vscode.editor")],
                )
                return {"ok": True, "message": "Opened Visual Studio Code", "via": "L1"}
            return {"ok": True, "message": f"Opened {text}", "via": "L1"}
        if verb == "type":
            win = self.desktop.active_window()
            if win is not None:
                for idx, el in enumerate(win.elements):
                    if el.role.lower() in ("edit", "document"):
                        new_val = (el.value or "") + text
                        win.elements[idx] = UIAElementRecord(
                            n=el.n, role=el.role, name=el.name, rect=el.rect,
                            enabled=el.enabled, value=new_val, automation_id=el.automation_id,
                            is_password=el.is_password,
                        )
                        self.desktop.typed_events.append({"window": win.title, "text": text, "result": new_val})
                        return {"ok": True, "message": f"Typed into {el.name}", "via": "uia"}
            return {"ok": False, "error": "no_focused_editor", "message": "No focused text editor found"}
        if verb == "click":
            if mode == "drive":
                x = int(getattr(cmd, "x", 100) or 100)
                y = int(getattr(cmd, "y", 100) or 100)
                self._glide_and_tag(x, y, label="Clicking")
                self.desktop.click_events.append({"x": x, "y": y, "tag": AGENT_INJECTED_TAG})
            return {"ok": True, "message": "Clicked", "via": "sendinput" if mode == "drive" else "uia"}
        if verb == "look":
            obs = self.observe()
            return {"ok": True, "message": f"Observed {obs.window_title}", "observation": obs.to_dict()}
        return {"ok": True, "message": f"Executed {verb}", "via": "uia"}

    async def act(self, *, cmd_id: str, line: str, mode: str = "drive", element: Any = None, expect_frame_seq: Any = None) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(ok=True, observed_via="uia", error="", detail=f"ok:{line}")


class HarnessClient:
    """In-memory websocket-less client recording all envelopes from AssistantHub."""

    def __init__(self) -> None:
        self.envelopes: list[dict[str, Any]] = []

    async def send(self, env: dict[str, Any]) -> None:
        self.envelopes.append(env)

    def of_type(self, msg_type: str) -> list[dict[str, Any]]:
        return [e for e in self.envelopes if e.get("type") == msg_type]

    def clear(self) -> None:
        self.envelopes.clear()


class FakeTTS:
    def __init__(self) -> None:
        self.spoken: list[tuple[str, str]] = []
        self.stopped_count: int = 0
        self.is_speaking: bool = False

    def speak(self, text: str, lang: str = "en") -> None:
        self.is_speaking = True
        self.spoken.append((text, lang))

    def stop(self) -> None:
        self.is_speaking = False
        self.stopped_count += 1


class AssistantE2EHarness:
    """Constructs a real AssistantHub + Brain + ToolRegistry + SafetyGate on fakes."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        default_mode: str = "drive",
        cursor_speed: float = 1.0,
        tmp_dir: Path | None = None,
        phone_link: Any = None,
        android_dispatcher: Any = None,
    ) -> None:
        self._owns_tmp = tmp_dir is None
        self._tmp_obj = tempfile.TemporaryDirectory() if tmp_dir is None else None
        self.tmp_dir = Path(self._tmp_obj.name) if self._tmp_obj is not None else Path(tmp_dir)  # type: ignore[arg-type]
        self.checkpoint_path = self.tmp_dir / "task_checkpoints.json"

        self.clock_now = 1_700_000_000.0
        self._msg_seq = 0
        self.desktop = FakeDesktopState()
        self.overlay = FakeOverlay()
        self.kill_switch = FakeKillSwitchMonitor(window_s=1.0)
        self.pc_node = HarnessPCNode(
            self.desktop, self.overlay, self.kill_switch, cursor_speed=cursor_speed
        )
        self.provider = FakeProvider()
        self.tts = FakeTTS()
        self.client = HarnessClient()

        self.config = AssistantConfig(
            assistant=AssistantSettings(
                enabled=enabled,
                wake_enabled=False,
                default_mode=default_mode,
                cursor_speed=cursor_speed,
                follow_up_window_s=8.0,
                confirm_countdown_s=5,
            ),
            gemini=GeminiSettings(planner_model="gemini-fake"),
            privacy=PrivacySettings(scope="private", redact_otp=True, disclosure_accepted=True),
        )
        self.nodes = NodeRegistry()
        self.nodes.register(self.pc_node)
        self.tools: ToolRegistry = build_default_tool_registry()
        self.gate = SafetyGate(use_decider=False)
        self.hub = AssistantHub(
            config=self.config,
            nodes=self.nodes,
            tools=self.tools,
            provider=self.provider,
            gate=self.gate,
            phone_link=phone_link,
            android_dispatcher=android_dispatcher,
            clock=lambda: self.clock_now,
            risky_voice_delay_s=0.0,
            checkpoint_path=self.checkpoint_path,
            overlay=self.overlay,
        )
        self.session: ClientSession | None = None

    async def start_session(self, *, client: str = "pc_ui", device_id: str = "local_pc", is_remote: bool = False) -> ClientSession:
        sess, _ = await self.hub.create_session(
            client=client,
            device_id=device_id,
            platform="windows",
            mode=self.config.assistant.default_mode,
            scope=self.config.privacy.scope,
            is_remote=is_remote,
            send_fn=self.client.send,
        )
        self.session = sess
        return sess

    async def run_task(self, text: str, *, target: str = "pc", mode: str = "", origin: str = "text") -> dict[str, Any]:
        if self.session is None:
            await self.start_session()
        assert self.session is not None
        self._msg_seq += 1
        res = await self.hub.handle_envelope(
            make_envelope(
                "ai.task.start",
                f"e2e-{self._msg_seq}",
                {"text": text, "target": target, "mode": mode or self.session.mode, "origin": origin, "lang": "auto"},
                session=self.session.session_id,
                ts=self.clock_now,
            ),
            session=self.session,
            is_remote=self.session.is_remote,
            device_id=self.session.device_id,
            send_fn=self.client.send,
        )
        tid = (res.get("data") or {}).get("task_id") if isinstance(res, dict) else None
        if isinstance(res, dict) and res.get("type") == "ai.task.updated" and tid:
            try:
                await self.hub.wait_for_task(tid, timeout=10.0)
            except Exception:
                pass
            updates = [e for e in self.client.of_type("ai.task.updated") if (e.get("data") or {}).get("task_id") == tid]
            if updates:
                return updates[-1]
        return res

    def close(self) -> None:
        if self._tmp_obj is not None:
            try:
                self._tmp_obj.cleanup()
            except Exception:
                pass
