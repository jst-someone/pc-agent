"""Headless asyncio Assistant Hub coordinating sessions, master switch, confirmation routing, and tasks.

Strictly free of Tkinter and Windows-only top-level imports.
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Any, Awaitable, Callable
import uuid

from assistant.audit import AuditLogger, redact_otp
from assistant.brain import AssistantBrain, DailyBudgetTracker, TaskOutcome
from assistant.config import AssistantConfig, load_api_key, load_config, save_config
from assistant.session import ConversationSession, DEFAULT_FOLLOW_UP_WINDOW_S
from assistant.task_manager import TaskCheckpointStore, TaskManager, TaskState
from assistant.gate import SafetyGate
from assistant.instant import extract_target_override, is_stop_phrase, strip_wake_prefix
from assistant.metrics import LatencyRecorder, LatencySample
from assistant.nodes import BaseNode, NodeRegistry
from assistant.protocol import (
    KIND_AUDIO_IN,
    KIND_SCREEN_FRAME,
    KIND_VOICE_OUT,
    MAX_AUDIO_IN_BYTES,
    ProtocolError,
    ReplayGuard,
    decode_binary_frame,
    encode_binary_frame,
    make_envelope,
    validate_envelope,
)
from assistant.providers.base import AssistantProvider
from assistant.tools import ToolRegistry, build_default_tool_registry

ALL_MODES = ("dry-run", "background", "drive", "guide")
MAX_TASKS_PER_MINUTE = 6


@dataclass
class ClientSession:
    session_id: str
    client: str  # "pc_ui" | "phone_app" | "voice"
    device_id: str
    platform: str
    capabilities: tuple[str, ...]
    mode: str
    scope: str
    scope_app: str | None = None
    is_remote: bool = False
    send_fn: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    send_binary_fn: Callable[[bytes], Awaitable[None]] | None = None
    conversation: ConversationSession | None = None

    def ensure_conversation(self, follow_up_window_s: float = DEFAULT_FOLLOW_UP_WINDOW_S) -> ConversationSession:
        if self.conversation is None:
            self.conversation = ConversationSession(
                session_id=self.session_id,
                follow_up_window_s=follow_up_window_s,
            )
        return self.conversation

    @property
    def has_ui(self) -> bool:
        return self.client in ("pc_ui", "phone_app") and self.send_fn is not None


@dataclass
class _PendingConfirm:
    confirm_id: str
    task_id: str
    initiating_device_id: str
    summary: str
    risk: str
    countdown_s: int
    node_id: str
    future: asyncio.Future[bool]


@dataclass
class TaskRecord:
    task_id: str
    session_id: str
    device_id: str
    target: str
    mode: str
    title: str
    origin: str = "text"
    voice_delay_done: bool = False
    state: str = "planning"
    steps: list[str] = field(default_factory=list)
    summary: str = ""
    asyncio_task: asyncio.Task[Any] | None = None


class AssistantHub:
    """Headless asyncio hub coordinating sessions, brain, safety gate, and node registry."""

    def __init__(
        self,
        config: AssistantConfig | None = None,
        *,
        nodes: NodeRegistry | None = None,
        provider: AssistantProvider | None = None,
        tools: ToolRegistry | None = None,
        gate: SafetyGate | None = None,
        audit: AuditLogger | None = None,
        pairing: Any = None,
        tool_env: Any = None,
        phone_link: Any = None,
        android_dispatcher: Any = None,
        clock: Callable[[], float] | None = None,
        risky_voice_delay_s: float = 1.5,
        voice_out_synthesizer: Callable[[str, str], bytes | None] | None = None,
        config_path: Path | None = None,
        checkpoint_path: Path | None = None,
        overlay: Any = None,
    ) -> None:
        self.config = config or load_config()
        self.config_path = config_path
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path else (Path.home() / ".remote_pc_task_checkpoints.json")
        self.overlay = overlay
        self.nodes = nodes or NodeRegistry(aliases=self.config.devices)
        self.tools = tools or build_default_tool_registry()
        self.pairing = pairing
        self.tool_env = tool_env
        self.phone_link = phone_link
        self.android_dispatcher = android_dispatcher
        self._clock = clock or time.time
        self.risky_voice_delay_s = max(0.0, float(risky_voice_delay_s))
        self.voice_out_synthesizer = voice_out_synthesizer

        api_key = load_api_key(self.config)
        self.audit = audit or AuditLogger(
            activity_recorder=getattr(tool_env, "activity", None),
            redact_otp_codes=self.config.privacy.redact_otp,
            api_key=api_key,
        )
        ff_cfg = getattr(self.config, "freefall", None)
        dec_spec = getattr(ff_cfg, "decider", "local") if ff_cfg is not None else "local"
        self.gate = gate or SafetyGate(use_decider=bool(self.config.gemini.decider_model or (dec_spec and dec_spec != "off")))
        if provider is None:
            from assistant.providers.router import RouterProvider

            provider = RouterProvider(self.config)
        self.provider: AssistantProvider = provider
        self.budget = DailyBudgetTracker(self.config.gemini.daily_request_budget)
        self.brain = AssistantBrain(
            config=self.config,
            provider=self.provider,
            tools=self.tools,
            gate=self.gate,
            audit=self.audit,
            budget=self.budget,
        )

        self.running = False
        self.replay_guard = ReplayGuard(clock=self._clock)

        self._master_enabled: bool = bool(self.config.assistant.enabled)
        self._switch_expires_epoch: float | None = None
        self._switch_timer: asyncio.Task[None] | None = None

        self._sessions: dict[str, ClientSession] = {}
        self._device_session_ids: dict[str, set[str]] = {}
        self._task_rate: dict[str, deque[float]] = {}
        self._tasks: dict[str, TaskRecord] = {}
        self._pending_confirms: dict[str, _PendingConfirm] = {}
        self._wake_candidates: list[dict[str, Any]] = []
        self._audio_buffers: dict[str, bytearray] = {}
        self._voice_timings: dict[str, tuple[float, float]] = {}
        _runs_dir = getattr(getattr(self.config, 'freefall', None), 'runs_dir', '') if getattr(getattr(self.config, 'freefall', None), 'log_runs', False) else None
        self.metrics = LatencyRecorder(runs_dir=_runs_dir)
        self._state_listeners: list[Callable[[str, dict[str, Any]], Any]] = []
        # Phase 17.1: Real TaskManager + redacted TaskCheckpointStore wired into AssistantHub
        self.checkpoint_store = TaskCheckpointStore(self.checkpoint_path)
        self.task_manager = TaskManager(store=self.checkpoint_store, clock=self._clock)
        # Phase 17.7 (Phase 12 audit): PC-authoritative RemoteTaskAuthority wired into hub
        from assistant.remote_agent import RemoteTaskAuthority

        self.remote_authority = RemoteTaskAuthority(clock_fn=self._clock)

    def list_interrupted_tasks(self) -> list[dict[str, Any]]:
        """Returns interrupted tasks loaded from TaskCheckpointStore for restart surfacing."""
        return [r.to_dict() for r in self.task_manager.interrupted_tasks()]

    def _ensure_overlay(self) -> Any:
        if self.overlay is not None:
            return self.overlay
        pc_node = self._first_node_of_platform("windows")
        ov = getattr(pc_node, "overlay", None) if pc_node is not None else None
        if ov is not None:
            self.overlay = ov
            return ov
        return None


    def set_paused(self, paused: bool) -> bool:
        state = self.brain.set_paused(bool(paused))
        ov = self._ensure_overlay()
        if ov is not None and hasattr(ov, "set_companion_state"):
            ov.set_companion_state("paused" if state else "idle", "Paused" if state else "Resumed")
        self._notify_ui_listeners("pause", {"paused": state})
        return state

    def is_paused(self) -> bool:
        return bool(getattr(self.brain, "_paused", False))

    async def pause_for_takeover(self, *, reason: str = "user_takeover") -> None:
        """Pauses active task on human input (releasing held keys) instead of killing it."""
        if not any(r.state in ("planning", "running", "waiting_confirm", "paused") for r in self._tasks.values()):
            return
        self.set_paused(True)
        for node in self.nodes.list_nodes():
            try:
                await node.stop(scope="pause")
            except Exception:
                pass
        self._notify_ui_listeners("pause", {"paused": True, "reason": reason})

    def note_human_activity(self, reason: str = "mouse_or_keyboard") -> None:
        """OpenDive takeover signal: invalidates any in-flight plan started before physical user input."""
        if hasattr(self.brain, "human_guard"):
            self.brain.human_guard.note_human_input(reason)

    def get_freefall_settings(self) -> dict[str, Any]:
        ff = getattr(self.config, "freefall", None)
        active_prov = getattr(self.provider, "active_provider_label", "") or (getattr(ff, "provider", "auto") if ff else "auto")
        return {
            "provider": getattr(ff, "provider", "auto") if ff else "auto",
            "active_provider": active_prov,
            "decider": getattr(ff, "decider", "local") if ff else "local",
            "verifier": getattr(ff, "verifier", "local") if ff else "local",
            "stt_backend": getattr(ff, "stt_backend", "auto") if ff else "auto",
            "whisper_local_url": getattr(ff, "whisper_local_url", "http://127.0.0.1:8178/inference") if ff else "",
            "openai_base_url": getattr(ff, "openai_base_url", "") if ff else "",
            "ollama_url": getattr(ff, "ollama_url", "http://127.0.0.1:11434/v1") if ff else "",
            "pointer_backend": getattr(ff, "pointer_backend", "off") if ff else "off",
            "dexter_url": getattr(ff, "dexter_url", "") if ff else "",
            "streaming_lines": bool(getattr(ff, "streaming_lines", True)) if ff else True,
            "strict_snapshot_refs": bool(getattr(ff, "strict_snapshot_refs", True)) if ff else True,
            "reject_on_human_activity": bool(getattr(ff, "reject_on_human_activity", True)) if ff else True,
            "exclude_hud_from_capture": bool(getattr(ff, "exclude_hud_from_capture", True)) if ff else True,
            "accessibility_first": bool(getattr(ff, "accessibility_first", False)) if ff else False,
            "long_horizon_mode": bool(getattr(ff, "long_horizon_mode", True)) if ff else True,
            "long_horizon_max_steps": int(getattr(ff, "long_horizon_max_steps", 50)) if ff else 50,
            "verify_before_done": bool(getattr(ff, "verify_before_done", True)) if ff else True,
            "clean_vision_in_drive": bool(getattr(ff, "clean_vision_in_drive", True)) if ff else True,
            "assistive_pointer_tolerance": bool(getattr(ff, "assistive_pointer_tolerance", False)) if ff else False,
            "excluded_apps": list(getattr(ff, "excluded_apps", [])) if ff else [],
            "default_mode": str(getattr(self.config.assistant, "default_mode", "dry-run")),
            "app_notes": {k: list(v) for k, v in (getattr(self.config, "app_notes", None) or {}).items()},
        }

    def update_freefall_settings(self, updates: dict[str, Any], *, persist: bool = True) -> dict[str, Any]:
        ff = getattr(self.config, "freefall", None)
        if ff is not None:
            for field_name in ("provider", "decider", "verifier", "stt_backend", "whisper_local_url", "openai_base_url", "ollama_url", "lmstudio_url", "pointer_backend", "dexter_url"):
                if field_name in updates and updates[field_name] is not None:
                    setattr(ff, field_name, str(updates[field_name]).strip())
            for bool_field in ("streaming_lines", "strict_snapshot_refs", "reject_on_human_activity", "exclude_hud_from_capture", "accessibility_first", "long_horizon_mode", "verify_before_done", "clean_vision_in_drive", "assistive_pointer_tolerance"):
                if bool_field in updates:
                    setattr(ff, bool_field, bool(updates[bool_field]))
            if "excluded_apps" in updates:
                raw_ex = updates["excluded_apps"]
                if isinstance(raw_ex, str):
                    ff.excluded_apps = [x.strip().lower() for x in raw_ex.split(",") if x.strip()]
                elif isinstance(raw_ex, (list, tuple)):
                    ff.excluded_apps = [str(x).strip().lower() for x in raw_ex if str(x).strip()]
        if "default_mode" in updates:
            m = str(updates["default_mode"]).strip().lower()
            if m in ALL_MODES:
                self.config.assistant.default_mode = m
        if "app_notes" in updates and isinstance(updates["app_notes"], dict):
            from assistant.config import _normalize_app_notes
            self.config.app_notes = _normalize_app_notes(updates["app_notes"])
        if hasattr(self.provider, "reconfigure") and ff is not None:
            self.provider.reconfigure(provider_spec=ff.provider, decider_spec=ff.decider, stt_backend=ff.stt_backend)
        if persist and self.config_path is not None:
            try:
                save_config(self.config, self.config_path)
            except Exception:
                pass
        self._notify_ui_listeners("settings", self.get_freefall_settings())
        return self.get_freefall_settings()

    def get_latency_report(self) -> dict[str, Any]:
        return {
            "medians": self.metrics.median_by_tier(),
            "summary": self.metrics.format_summary(),
            "sample_count": len(self.metrics.samples()),
        }

    def add_state_listener(self, cb: Callable[[str, dict[str, Any]], Any]) -> None:
        if cb not in self._state_listeners:
            self._state_listeners.append(cb)

    def remove_state_listener(self, cb: Callable[[str, dict[str, Any]], Any]) -> None:
        self._state_listeners = [x for x in self._state_listeners if x is not cb]

    def _notify_ui_listeners(self, kind: str, payload: dict[str, Any]) -> None:
        for cb in list(self._state_listeners):
            try:
                cb(kind, payload)
            except Exception:
                pass

    async def start(self) -> None:
        self.running = True
        self.audit.log("hub_start", summary="Assistant hub started")

    async def stop(self) -> None:
        self.running = False
        if self._switch_timer is not None:
            self._switch_timer.cancel()
            self._switch_timer = None
        await self.stop_all(reason="hub_shutdown")
        self.audit.log("hub_stop", summary="Assistant hub stopped")

    # ---- Master switch ----

    def is_master_enabled(self) -> bool:
        if self._master_enabled and self._switch_expires_epoch is not None:
            if float(self._clock()) >= self._switch_expires_epoch:
                self._master_enabled = False
                self._switch_expires_epoch = None
        return self._master_enabled

    def master_switch_state(self) -> dict[str, Any]:
        enabled = self.is_master_enabled()
        rem: int | None = None
        if enabled and self._switch_expires_epoch is not None:
            rem = max(0, int(round(self._switch_expires_epoch - float(self._clock()))))
        return {
            "enabled": enabled,
            "expires_at": self._switch_expires_epoch if enabled else None,
            "remaining_s": rem,
        }

    def set_master_switch(
        self,
        enabled: bool,
        duration_minutes: int | None = None,
        *,
        persist: bool = False,
    ) -> dict[str, Any]:
        if self._switch_timer is not None:
            self._switch_timer.cancel()
            self._switch_timer = None

        self._master_enabled = bool(enabled)
        if not self._master_enabled:
            self._switch_expires_epoch = None
            # Deny pending confirmations when switch turns off
            for pc in list(self._pending_confirms.values()):
                if not pc.future.done():
                    pc.future.set_result(False)
            for rec in list(self._tasks.values()):
                if rec.asyncio_task and not rec.asyncio_task.done():
                    rec.asyncio_task.cancel()
        else:
            if duration_minutes and int(duration_minutes) > 0:
                secs = int(duration_minutes) * 60
                self._switch_expires_epoch = float(self._clock()) + secs
                try:
                    loop = asyncio.get_running_loop()
                    self._switch_timer = loop.create_task(self._expire_master_switch(secs))
                except RuntimeError:
                    self._switch_timer = None
            else:
                self._switch_expires_epoch = None

        if persist and self.config_path is not None:
            # Persist ON only when user explicitly selected "until turned off" (no timer).
            desired_persist = bool(self._master_enabled and not (duration_minutes and int(duration_minutes) > 0))
            if bool(self.config.assistant.enabled) != desired_persist:
                self.config.assistant.enabled = desired_persist
                try:
                    save_config(self.config, self.config_path)
                except Exception:
                    pass

        st = self.master_switch_state()
        scope = self.config.privacy.scope
        if st["enabled"]:
            timer_desc = f"{int(duration_minutes)}m" if (duration_minutes and int(duration_minutes) > 0) else "until turned off"
        else:
            timer_desc = "off"
        self.audit.log(
            "master_switch",
            decision="allow",
            summary=f"AI Control {'enabled' if st['enabled'] else 'disabled'} ({timer_desc}, scope={scope})",
        )
        self._notify_ui_listeners("master_switch", st)
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._broadcast_session_state())
        except RuntimeError:
            pass
        return st

    async def _broadcast_session_state(self) -> None:
        for sid, sess in list(self._sessions.items()):
            if sess.send_fn is not None:
                try:
                    await self._safe_send(sess, self._build_session_state_env(sid))
                except Exception:
                    pass

    async def _expire_master_switch(self, delay_s: float) -> None:
        try:
            await asyncio.sleep(delay_s)
            self.set_master_switch(False)
        except asyncio.CancelledError:
            pass

    # ---- Permissions & Device Registry ----

    def register_node(self, node: BaseNode, *, aliases: tuple[str, ...] = ()) -> None:
        self.nodes.register(node)
        for alias in aliases:
            if alias:
                self.nodes.set_alias(alias, node.device_id)

    def unregister_node(self, device_id: str) -> None:
        self.nodes.unregister(device_id)

    def _get_permissions(self, device_id: str, *, is_remote: bool) -> dict[str, bool]:
        if not is_remote:
            # Local PC session has owner permissions, still honoring allow_terminal_setting
            return {
                "view_screen": True,
                "input": True,
                "files": True,
                "clipboard": True,
                "power": True,
                "system_info": True,
                "audio": True,
                "terminal": bool(self.config.assistant.allow_terminal_tool),
                "ai_control": True,
            }
        if self.pairing is not None:
            return dict(self.pairing.get_device_permissions(device_id))
        return {
            "view_screen": True,
            "input": True,
            "files": True,
            "clipboard": True,
            "power": True,
            "system_info": True,
            "audio": True,
            "terminal": False,
            "ai_control": False,
        }

    def _is_drive_allowed(self, device_id: str, *, is_remote: bool) -> bool:
        if not is_remote and self.config.assistant.default_mode == "drive":
            return True
        if self.pairing is not None and hasattr(self.pairing, "get_device_drive_allowed"):
            return bool(self.pairing.get_device_drive_allowed(device_id))
        return False

    def resolve_target_node(self, requested_target: str, text: str, origin_device_id: str) -> BaseNode | None:
        """Resolves target node (explicit phrase override -> target field -> domain clue -> default)."""
        alias_override, _ = extract_target_override(text)
        if alias_override:
            found = self.nodes.resolve(alias_override, default_device_id=origin_device_id)
            if found is not None:
                return found

        low = (text or "").lower()
        pc_node = self._first_node_of_platform("windows")
        phone_node = self._first_node_of_platform("android")

        # Strong natural-language cross-device cues (Scenarios 4, 5, 6, 9, 10, 16, S17)
        explicit_phone_cue = (
            any(k in low for k in ("find my phone", "ring my phone", "latest sms", "read my sms", "latest photo", "photos on my phone", "phone battery", "my phone", "mobile battery", "android battery"))
            or ("phone" in low and any(k in low for k in ("battery", "charging", "charge", "status", "storage")))
            or ("send" in low and "photo" in low and "laptop" in low)
        )
        if explicit_phone_cue:
            # Never silently fall back to PC sensors when the user asked about their phone!
            return phone_node

        if requested_target:
            found = self.nodes.resolve(requested_target, default_device_id=origin_device_id)
            if found is not None:
                return found
            low_req = requested_target.lower()
            if low_req in ("pc", "laptop", "computer", "windows") and pc_node is not None:
                return pc_node
            if low_req in ("phone", "mobile", "android"):
                # Explicit phone target must never silently reroute to PC.
                return phone_node

        if pc_node is not None and any(
            k in low for k in ("my laptop", "my pc", "on my pc", "on my laptop", "downloads folder", "ram", "battery")
        ):
            if "phone" not in low or "laptop" in low or "my pc" in low:
                return pc_node

        return self.nodes.resolve(None, default_device_id=origin_device_id) or pc_node or phone_node

    def _first_node_of_platform(self, platform: str) -> BaseNode | None:
        for node in self.nodes.list_nodes():
            if node.platform == platform:
                return node
        return None

    # ---- Sessions ----

    async def create_session(
        self,
        *,
        client: str,
        device_id: str,
        platform: str,
        capabilities: list[str] | tuple[str, ...] = (),
        mode: str = "",
        scope: str = "",
        scope_app: str | None = None,
        is_remote: bool = False,
        send_fn: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> tuple[ClientSession, dict[str, Any]]:
        chosen_mode = mode or self.config.assistant.default_mode
        if chosen_mode not in ALL_MODES:
            chosen_mode = "dry-run"
        if chosen_mode == "drive" and not self._is_drive_allowed(device_id, is_remote=is_remote):
            chosen_mode = "background" if not is_remote else "dry-run"

        chosen_scope = scope or self.config.privacy.scope
        if chosen_scope not in ("private", "full"):
            chosen_scope = "private"

        sid = f"s-{uuid.uuid4().hex[:12]}"
        sess = ClientSession(
            session_id=sid,
            client=client,
            device_id=device_id,
            platform=platform,
            capabilities=tuple(capabilities),
            mode=chosen_mode,
            scope=chosen_scope,
            scope_app=scope_app,
            is_remote=is_remote,
            send_fn=send_fn,
        )
        self._sessions[sid] = sess
        self._device_session_ids.setdefault(device_id, set()).add(sid)

        env = self._build_session_state_env(sid)
        if send_fn is not None:
            await self._safe_send(sess, env)
        return sess, env

    def _build_session_state_env(self, sid: str) -> dict[str, Any]:
        sess = self._sessions.get(sid)
        is_remote = bool(sess.is_remote) if sess is not None else False
        did = sess.device_id if sess is not None else "local_pc"
        perms = self._get_permissions(did, is_remote=is_remote)
        return make_envelope(
            "ai.session.created",
            f"sc-{uuid.uuid4().hex[:10]}",
            {
                "session": sid,
                "nodes": [n.to_session_summary() for n in self.nodes.list_nodes()],
                "modes": list(ALL_MODES),
                "master_switch": self.master_switch_state(),
                "permissions": {
                    "ai_control": bool(perms.get("ai_control", False)),
                    "ai_drive": bool(self._is_drive_allowed(did, is_remote=is_remote)),
                },
            },
            session=sid,
            ts=float(self._clock()),
        )

    def disconnect_device(self, device_id: str) -> None:
        """Closes device sessions and immediately denies any waiting confirmations owned by it."""
        sids = list(self._device_session_ids.pop(device_id, ()))
        for sid in sids:
            self._sessions.pop(sid, None)
        for pc in list(self._pending_confirms.values()):
            if pc.initiating_device_id == device_id and not pc.future.done():
                pc.future.set_result(False)

    async def _safe_send(self, sess: ClientSession, env: dict[str, Any]) -> bool:
        if sess.send_fn is None:
            return False
        try:
            await sess.send_fn(env)
            return True
        except Exception:
            return False

    async def _send_error(self, sess: ClientSession, code: str, message: str) -> dict[str, Any]:
        env = make_envelope(
            "ai.error",
            f"err-{uuid.uuid4().hex[:10]}",
            {"code": code, "message": message},
            session=sess.session_id,
            ts=float(self._clock()),
        )
        await self._safe_send(sess, env)
        self._notify_ui_listeners("error", env["data"])
        return env

    async def _send_permission_refusal(
        self,
        sess: ClientSession,
        *,
        code: str,
        fix: str,
        permission: str,
        legacy_code: str,
        message: str,
        task_id: str = "",
        audit_event: str = "task_rejected",
        speak_reply: bool = True,
    ) -> dict[str, Any]:
        self.audit.log(
            audit_event,
            task_id=task_id,
            device_id=sess.device_id,
            decision="deny",
            risk="R2",
            summary=f"Rejected ({code}): {message[:180]}",
        )
        err_data: dict[str, Any] = {
            "code": code,
            "fix": fix,
            "device_id": sess.device_id,
            "permission": permission,
            "message": message,
        }
        if task_id:
            err_data["task_id"] = task_id
        task_err_env = make_envelope(
            "ai.task.error",
            f"te-{uuid.uuid4().hex[:10]}",
            err_data,
            session=sess.session_id,
            ts=float(self._clock()),
        )
        await self._safe_send(sess, task_err_env)
        self._notify_ui_listeners("task_error", task_err_env["data"])

        say_data = {
            "text": message,
            "speak": bool(speak_reply and self.config.assistant.speak_replies != "off"),
            "lang": self.config.assistant.language or "auto",
        }
        say_env = make_envelope(
            "ai.say",
            f"sy-{uuid.uuid4().hex[:10]}",
            say_data,
            session=sess.session_id,
            ts=float(self._clock()),
        )
        await self._safe_send(sess, say_env)
        self._notify_ui_listeners("say", say_env["data"])
        return await self._send_error(sess, legacy_code, message)

    async def notify_permissions_changed(self, device_id: str) -> None:
        """Stops any active tasks whose permission was revoked mid-task and syncs sessions."""
        if not device_id:
            return
        perms = self._get_permissions(device_id, is_remote=True)
        ai_ok = bool(perms.get("ai_control", False))
        drive_ok = bool(self._is_drive_allowed(device_id, is_remote=True))

        # Stop running tasks owned by this device if their required permission was revoked
        for rec in list(self._tasks.values()):
            if rec.device_id != device_id:
                continue
            active = rec.asyncio_task is not None and not rec.asyncio_task.done()
            if not active:
                continue
            revoked_code = ""
            revoked_fix = ""
            revoked_perm = ""
            revoked_msg = ""
            if not ai_ok:
                revoked_code = "ai_control_not_granted"
                revoked_fix = "grant_ai_control"
                revoked_perm = "ai_control"
                revoked_msg = "Stopped active task: AI Control permission was revoked on this PC. Open PC → Devices & Security to allow."
            elif rec.mode == "drive" and not drive_ok:
                revoked_code = "drive_mode_not_granted"
                revoked_fix = "grant_drive_mode"
                revoked_perm = "ai_drive"
                revoked_msg = "Stopped active task: Drive mode permission was revoked on this PC. Open PC → Devices & Security to allow."
            if not revoked_code:
                continue

            rec.asyncio_task.cancel()
            rec.state = "stopped"
            rec.summary = revoked_msg
            for pc in list(self._pending_confirms.values()):
                if pc.task_id == rec.task_id and not pc.future.done():
                    pc.future.set_result(False)
            for node in self.nodes.list_nodes():
                try:
                    await node.stop(scope="revoked")
                except Exception:
                    pass
            sess = self._sessions.get(rec.session_id)
            upd_env = make_envelope(
                "ai.task.updated",
                f"tu-{uuid.uuid4().hex[:10]}",
                {
                    "task_id": rec.task_id,
                    "state": "stopped",
                    "title": rec.title,
                    "steps": rec.steps + [revoked_msg],
                    "summary": revoked_msg,
                },
                session=rec.session_id,
                ts=float(self._clock()),
            )
            if sess is not None:
                await self._safe_send(sess, upd_env)
                await self._send_permission_refusal(
                    sess,
                    code=revoked_code,
                    fix=revoked_fix,
                    permission=revoked_perm,
                    legacy_code="permission_denied" if revoked_perm == "ai_control" else "drive_not_enabled",
                    message=revoked_msg,
                    task_id=rec.task_id,
                    audit_event="task_revoked",
                    speak_reply=True,
                )
            else:
                self.audit.log("task_revoked", task_id=rec.task_id, device_id=device_id, decision="deny", risk="R2", summary=revoked_msg)
            self._notify_ui_listeners("task_updated", upd_env["data"])

        for sid in list(self._device_session_ids.get(device_id, ())):
            sess = self._sessions.get(sid)
            if sess is not None and sess.send_fn is not None:
                await self._safe_send(sess, self._build_session_state_env(sid))
        self._notify_ui_listeners("permissions_changed", {
            "device_id": device_id,
            "ai_control": ai_ok,
            "ai_drive": drive_ok,
        })

    # ---- Confirmations ----

    def answer_confirmation(self, confirm_id: str, approve: bool) -> bool:
        pc = self._pending_confirms.get(confirm_id)
        if pc is None or pc.future.done():
            return False
        pc.future.set_result(bool(approve))
        return True

    async def _request_confirmation(
        self,
        origin_sess: ClientSession,
        task_id: str,
        summary: str,
        risk: str,
        node_id: str,
    ) -> bool:
        if not origin_sess.has_ui:
            self.audit.log(
                "confirm_denied_no_ui",
                task_id=task_id,
                device_id=origin_sess.device_id,
                target=node_id,
                decision="deny",
                risk=risk,
                summary=f"Client '{origin_sess.client}' has no UI; denied: {summary}",
            )
            return False

        rec = self._tasks.get(task_id)
        if rec is not None and rec.origin in ("voice", "wake") and not rec.voice_delay_done and self.risky_voice_delay_s > 0:
            delay = self.risky_voice_delay_s
            wait_env = make_envelope(
                "ai.say",
                f"sy-{uuid.uuid4().hex[:10]}",
                {
                    "text": f"Risky voice command ({summary[:120]}) — starting in {delay:.1f}s. Say 'stop' to cancel.",
                    "speak": False,
                    "lang": "auto",
                },
                session=origin_sess.session_id,
                ts=float(self._clock()),
            )
            await self._safe_send(origin_sess, wait_env)
            self._notify_ui_listeners("say", wait_env["data"])
            self._notify_ui_listeners("voice_cancel_window", {"task_id": task_id, "delay_s": delay, "summary": summary})
            await asyncio.sleep(delay)
            rec.voice_delay_done = True

        cid = f"cfm-{uuid.uuid4().hex[:10]}"
        countdown_s = max(5, min(300, int(self.config.assistant.confirm_countdown_s)))
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_confirms[cid] = _PendingConfirm(
            confirm_id=cid,
            task_id=task_id,
            initiating_device_id=origin_sess.device_id,
            summary=summary,
            risk=risk,
            countdown_s=countdown_s,
            node_id=node_id,
            future=fut,
        )

        req_env = make_envelope(
            "ai.confirm.request",
            f"cr-{uuid.uuid4().hex[:10]}",
            {
                "confirm_id": cid,
                "task_id": task_id,
                "summary": summary,
                "risk": risk if risk in ("R0", "R1", "R2", "R3") else "R2",
                "countdown_s": countdown_s,
                "node": node_id,
            },
            session=origin_sess.session_id,
            ts=float(self._clock()),
        )
        self.audit.log(
            "confirm_request",
            task_id=task_id,
            device_id=origin_sess.device_id,
            target=node_id,
            decision="confirm",
            risk=risk,
            summary=summary,
        )

        # Route to initiating device; if unreachable/send fails -> immediately deny
        delivered = await self._safe_send(origin_sess, req_env)
        if not delivered:
            self._pending_confirms.pop(cid, None)
            if not fut.done():
                fut.set_result(False)
            return False

        # Also notify attended local PC UI sessions so PC user can see/respond
        for s in list(self._sessions.values()):
            if s.client == "pc_ui" and s.session_id != origin_sess.session_id and s.send_fn is not None:
                await self._safe_send(s, req_env)
        self._notify_ui_listeners("confirm_request", req_env["data"])

        try:
            return bool(await asyncio.wait_for(fut, timeout=float(countdown_s)))
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return False
        finally:
            self._pending_confirms.pop(cid, None)
            self._notify_ui_listeners("confirm_closed", {"confirm_id": cid})

    # ---- Wake Arbitration & Audio Upload (Phase 2) ----

    def append_audio_frame(self, session_id: str, raw_frame: bytes) -> bool:
        """Buffers incoming binary KIND_AUDIO_IN PCM16 frames for a session."""
        frame = decode_binary_frame(raw_frame)
        if frame.kind != KIND_AUDIO_IN:
            return False
        buf = self._audio_buffers.setdefault(session_id, bytearray())
        if len(buf) + len(frame.payload) > MAX_AUDIO_IN_BYTES:
            raise ProtocolError("audio_too_large", "Audio clip exceeds 30s PCM16 16kHz limit")
        buf.extend(frame.payload)
        return True

    def append_screen_frame(self, device_id: str, raw_frame: bytes) -> bool:
        """Routes incoming binary KIND_SCREEN_FRAME JPEG frames to the connected Phone Node."""
        frame = decode_binary_frame(raw_frame)
        if frame.kind != KIND_SCREEN_FRAME:
            return False
        node = self.nodes.get(device_id)
        if node is not None and hasattr(node, "on_screen_frame"):
            node.on_screen_frame(frame.ts, frame.seq, frame.payload)
            return True
        return False

    @staticmethod
    def _wake_rank(score: float, is_remote: bool) -> tuple[float, int]:
        # Higher score wins; exact tie breaks in favor of local PC (not is_remote -> 1 > 0)
        return (round(float(score), 6), 0 if is_remote else 1)

    async def arbitrate_wake(self, sess: ClientSession, score: float, ts: float, phrase: str) -> dict[str, Any]:
        """Resolves cross-device wake detections within 700 ms (highest score wins, tie: PC)."""
        if not self.is_master_enabled():
            reason = "PC assistant is turned off. Enable AI Control first."
            env = make_envelope(
                "ai.wake.ignore",
                f"wi-{uuid.uuid4().hex[:10]}",
                {"reason": reason[:250]},
                session=sess.session_id,
                ts=float(self._clock()),
            )
            await self._safe_send(sess, env)
            self._audio_buffers.pop(sess.session_id, None)
            self.audit.log("wake_ignored", device_id=sess.device_id, decision="deny", summary=reason)
            return {"won": False, "reason": reason, "envelope": env}

        window_s = 0.700
        self._wake_candidates = [c for c in self._wake_candidates if abs(ts - float(c["ts"])) <= window_s]
        my_rank = self._wake_rank(score, sess.is_remote)

        winner_other: dict[str, Any] | None = None
        for other in self._wake_candidates:
            if other["session_id"] == sess.session_id or other.get("superseded"):
                continue
            other_rank = self._wake_rank(other["score"], other["is_remote"])
            if other_rank > my_rank:
                winner_other = other
                break

        entry = {
            "session_id": sess.session_id,
            "device_id": sess.device_id,
            "is_remote": sess.is_remote,
            "score": float(score),
            "ts": float(ts),
            "phrase": phrase,
            "superseded": winner_other is not None,
        }
        self._wake_candidates.append(entry)

        if winner_other is not None:
            reason = (
                f"Wake tie won by PC ({winner_other['device_id']})"
                if abs(winner_other["score"] - float(score)) <= 1e-6 and not winner_other["is_remote"]
                else f"Higher wake score on {winner_other['device_id']}"
            )
            env = make_envelope(
                "ai.wake.ignore",
                f"wi-{uuid.uuid4().hex[:10]}",
                {"reason": reason[:250]},
                session=sess.session_id,
                ts=float(self._clock()),
            )
            await self._safe_send(sess, env)
            self._audio_buffers.pop(sess.session_id, None)
            self.audit.log("wake_ignored", device_id=sess.device_id, decision="deny", summary=reason)
            return {"won": False, "reason": reason, "envelope": env}

        # Supersede any lower-scoring earlier device(s) in the 700 ms window
        for other in list(self._wake_candidates):
            if other is entry or other.get("superseded"):
                continue
            other["superseded"] = True
            other_sess = self._sessions.get(other["session_id"])
            reason = (
                f"Wake tie won by PC ({sess.device_id})"
                if abs(other["score"] - float(score)) <= 1e-6 and not sess.is_remote
                else f"Superseded by higher wake score on {sess.device_id}"
            )
            if other_sess is not None:
                env = make_envelope(
                    "ai.wake.ignore",
                    f"wi-{uuid.uuid4().hex[:10]}",
                    {"reason": reason[:250]},
                    session=other_sess.session_id,
                    ts=float(self._clock()),
                )
                await self._safe_send(other_sess, env)
            self._audio_buffers.pop(other["session_id"], None)

        self.audit.log("wake_won", device_id=sess.device_id, decision="allow", summary=f"Wake won ({score:.2f})")
        return {"won": True, "score": float(score)}

    def record_wake_capture_latency(self, session_id: str, ms: float) -> None:
        prev = self._voice_timings.get(session_id)
        if prev is not None and len(prev) >= 2:
            self._voice_timings[session_id] = (prev[0], prev[1], float(ms))
        else:
            now = float(self._clock())
            self._voice_timings[session_id] = (now, now, float(ms))

    def is_wake_active(self, session_id: str) -> bool:
        for c in reversed(self._wake_candidates):
            if c["session_id"] == session_id:
                return not bool(c.get("superseded", False))
        return True

    async def _handle_audio_end(self, sess: ClientSession, data: dict[str, Any]) -> dict[str, Any] | None:
        buf = bytes(self._audio_buffers.pop(sess.session_id, b""))
        if sess.is_remote and not self._get_permissions(sess.device_id, is_remote=True).get("ai_control", False):
            return await self._send_permission_refusal(
                sess,
                code="ai_control_not_granted",
                fix="grant_ai_control",
                permission="ai_control",
                legacy_code="permission_denied",
                message="This PC hasn't allowed AI control for this phone. Open PC → Devices & Security to allow.",
                audit_event="audio_rejected",
                speak_reply=True,
            )
        if not self.is_master_enabled():
            self.audit.log(
                "audio_rejected",
                device_id=sess.device_id,
                decision="deny",
                risk="R1",
                summary="Rejected audio because PC assistant master switch is OFF",
            )
            return await self._send_error(
                sess,
                "assistant_disabled",
                "PC assistant is turned off. Enable AI Control on the PC first.",
            )
        if not self.is_wake_active(sess.session_id):
            env = make_envelope(
                "ai.wake.ignore",
                f"wi-{uuid.uuid4().hex[:10]}",
                {"reason": "Another device won the wake phrase window"},
                session=sess.session_id,
                ts=float(self._clock()),
            )
            await self._safe_send(sess, env)
            return env
        if not buf:
            return await self._send_error(sess, "empty_audio", "No voice audio received.")

        sr = int(data.get("sample_rate") or 16000)
        speech_end_ts = float(self._clock())
        res = await self.provider.transcribe(
            audio_pcm16=buf,
            sample_rate=sr,
            language_hint=self.config.assistant.language,
        )
        transcript_ready_ts = float(self._clock())
        raw_spoken = (res.text or "").strip()
        transcript = strip_wake_prefix(raw_spoken, self.config.assistant.wake_phrase).strip()
        if not transcript:
            if raw_spoken:
                say_env = make_envelope(
                    "ai.say",
                    f"sy-{uuid.uuid4().hex[:10]}",
                    {"text": "Yes? Listening for your command.", "speak": True, "lang": res.language or "auto"},
                    session=sess.session_id,
                    ts=transcript_ready_ts,
                )
                await self._safe_send(sess, say_env)
                self._notify_ui_listeners("say", say_env["data"])
                return say_env
            return await self._send_error(sess, "empty_transcript", "Could not understand audio.")

        # Echo transcript visually cleanly before acting
        say_env = make_envelope(
            "ai.say",
            f"sy-{uuid.uuid4().hex[:10]}",
            {"text": f"Heard: \"{transcript}\"", "speak": False, "lang": res.language or "auto"},
            session=sess.session_id,
            ts=transcript_ready_ts,
        )
        await self._safe_send(sess, say_env)
        self._notify_ui_listeners("say", say_env["data"])

        self._voice_timings[sess.session_id] = (speech_end_ts, transcript_ready_ts, None)
        return await self._handle_task_start(
            sess,
            {
                "text": transcript,
                "origin": "voice",
                "target": sess.device_id,
                "mode": sess.mode,
                "lang": res.language or self.config.assistant.language or "auto",
            },
        )

    # ---- Message handling ----

    async def handle_envelope(
        self,
        envelope: dict[str, Any],
        *,
        session: ClientSession | None = None,
        is_remote: bool = False,
        send_fn: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        device_id: str = "local_pc",
    ) -> dict[str, Any] | None:
        try:
            validate_envelope(envelope, replay_guard=self.replay_guard, is_remote=is_remote)
        except ProtocolError as exc:
            if session is not None:
                return await self._send_error(session, exc.code, exc.message)
            return make_envelope(
                "ai.error",
                f"err-{uuid.uuid4().hex[:10]}",
                {"code": exc.code, "message": exc.message},
                session=str(envelope.get("session") or ""),
                ts=float(self._clock()),
            )

        msg_type = envelope["type"]
        sid = envelope.get("session") or (session.session_id if session else "")
        data = envelope.get("data") or {}

        if msg_type == "ai.session.create":
            _, created = await self.create_session(
                client=data["client"],
                device_id=device_id if is_remote else data["device_id"],
                platform=data["platform"],
                capabilities=data.get("capabilities", ()),
                mode=data.get("mode", ""),
                scope=data.get("scope", ""),
                scope_app=data.get("scope_app"),
                is_remote=is_remote,
                send_fn=send_fn,
            )
            return created

        active_sess = self._sessions.get(sid) or session
        if active_sess is None:
            # Auto-create ephemeral session if client didn't call ai.session.create first
            active_sess, _ = await self.create_session(
                client="phone_app" if is_remote else "pc_ui",
                device_id=device_id,
                platform="android" if is_remote else "windows",
                is_remote=is_remote,
                send_fn=send_fn,
            )
        elif send_fn is not None and active_sess.send_fn is None:
            active_sess.send_fn = send_fn

        if msg_type == "ai.confirm.reply":
            self.answer_confirmation(str(data["confirm_id"]), bool(data["approve"]))
            return None

        if msg_type == "ai.stop":
            await self.stop_all(reason=str(data.get("reason") or "client_stop"), scope=str(data.get("scope") or "all"))
            return None

        if msg_type == "ai.mode.set":
            req_mode = str(data["mode"])
            if req_mode == "drive" and not self._is_drive_allowed(active_sess.device_id, is_remote=active_sess.is_remote):
                return await self._send_permission_refusal(
                    active_sess,
                    code="drive_mode_not_granted",
                    fix="grant_drive_mode",
                    permission="ai_drive",
                    legacy_code="drive_not_enabled",
                    message="Drive mode is not allowed for this phone. Open PC → Devices & Security to allow Drive mode.",
                    audit_event="mode_rejected",
                    speak_reply=False,
                )
            active_sess.mode = req_mode
            self._notify_ui_listeners("mode", {"session": active_sess.session_id, "mode": req_mode})
            return None

        if msg_type == "ai.master_switch":
            if is_remote and self.pairing is not None:
                perms = self.pairing.get_device_permissions(active_sess.device_id)
                if not perms.get("ai_control", False):
                    return await self._send_permission_refusal(
                        active_sess,
                        code="ai_control_not_granted",
                        fix="grant_ai_control",
                        permission="ai_control",
                        legacy_code="assistant_disabled",
                        message="This PC hasn't allowed AI control for this phone. Open PC → Devices & Security to allow.",
                        audit_event="master_switch_rejected",
                        speak_reply=True,
                    )
            enabled_val = bool(data.get("enabled", False))
            dur_raw = data.get("duration_minutes")
            dur_val = int(dur_raw) if dur_raw is not None else None
            self.set_master_switch(enabled_val, dur_val, persist=True)
            env = self._build_session_state_env(active_sess.session_id)
            await self._safe_send(active_sess, env)
            return env

        if msg_type == "ai.settings.get":
            key = str(data.get("key") or "all")
            val = self._read_whitelisted_setting(key)
            resp = make_envelope(
                "ai.settings.get",
                f"sg-{uuid.uuid4().hex[:10]}",
                {"key": key, "value": val},
                session=active_sess.session_id,
                ts=float(self._clock()),
            )
            await self._safe_send(active_sess, resp)
            return resp

        if msg_type == "ai.wake":
            res = await self.arbitrate_wake(
                active_sess,
                float(data.get("score", 0.5)),
                float(data.get("ts", self._clock())),
                str(data.get("phrase") or self.config.assistant.wake_phrase),
            )
            return res.get("envelope")

        if msg_type == "ai.audio.end":
            return await self._handle_audio_end(active_sess, data)

        if msg_type == "ai.task.start":
            return await self._handle_task_start(active_sess, data)

        if msg_type == "ai.task.steer":
            return await self._handle_task_steer(active_sess, data)

        if msg_type == "ai.task.resume":
            return await self._handle_task_resume(active_sess, data)

        # Phone -> Hub node protocol events (Phase 4)
        node = self.nodes.get(active_sess.device_id) or self._first_node_of_platform("android")
        if node is not None:
            if msg_type == "node.hello" and hasattr(node, "on_node_hello"):
                node.on_node_hello(data)
                return None
            if msg_type == "node.elements" and hasattr(node, "on_node_elements"):
                node.on_node_elements(data)
                return None
            if msg_type == "node.frame.meta" and hasattr(node, "on_node_frame_meta"):
                node.on_node_frame_meta(data)
                return None
            if msg_type == "node.result" and hasattr(node, "on_node_result"):
                node.on_node_result(data)
                return None
            if msg_type == "node.state" and hasattr(node, "on_node_state"):
                node.on_node_state(data)
                return None
            if msg_type == "node.nack" and hasattr(node, "on_node_nack"):
                node.on_node_nack(data)
                return None

        return None

    def _read_whitelisted_setting(self, key: str) -> Any:
        mapping = {
            "enabled": self.is_master_enabled(),
            "master_switch": self.master_switch_state(),
            "language": self.config.assistant.language,
            "wake_phrase": self.config.assistant.wake_phrase,
            "wake_sensitivity": self.config.assistant.wake_sensitivity,
            "speak_replies": self.config.assistant.speak_replies,
            "default_mode": self.config.assistant.default_mode,
            "scope": self.config.privacy.scope,
            "daily_request_budget": self.config.gemini.daily_request_budget,
        }
        if key == "all":
            return mapping
        return mapping.get(key)

    async def _handle_task_resume(
        self,
        sess: ClientSession,
        data: dict[str, Any],
    ) -> dict[str, Any] | None:
        perms = self._get_permissions(sess.device_id, is_remote=sess.is_remote)
        if sess.is_remote and not perms.get("ai_control", False):
            return await self._send_permission_refusal(
                sess,
                code="ai_control_not_granted",
                fix="grant_ai_control",
                permission="ai_control",
                legacy_code="permission_denied",
                message="This PC hasn't allowed AI control for this phone. Open PC → Devices & Security to allow.",
                audit_event="task_resume_rejected",
                speak_reply=True,
            )
        tid = str(data.get("task_id") or "").strip()
        approve = bool(data.get("approve_consequential", False))
        tm = getattr(self, "task_manager", None)
        if tm is None or tm.get(tid) is None:
            return await self._send_error(sess, "task_not_found", f"Task {tid} not found.")
        rec = tm.prepare_resume(tid, approve_consequential=approve)
        env = make_envelope(
            "ai.task.updated",
            f"tu-{uuid.uuid4().hex[:10]}",
            {
                "task_id": tid,
                "state": "waiting_for_approval" if rec.state == TaskState.WAITING_FOR_APPROVAL else "planning",
                "title": rec.goal_text[:120],
                "steps": [s.action for s in rec.steps[:40]],
                "summary": rec.pause_reason or "Resuming from re-observe.",
            },
            session=sess.session_id,
            ts=float(self._clock()),
        )
        await self._safe_send(sess, env)
        self._notify_ui_listeners("task_updated", env["data"])
        return env

    async def _handle_task_steer(
        self,
        sess: ClientSession,
        data: dict[str, Any],
        *,
        await_completion: bool = False,
    ) -> dict[str, Any]:
        """Steer an active task or start a corrected follow-up task using ContextMemory."""
        from assistant.instant import format_user_correction

        perms = self._get_permissions(sess.device_id, is_remote=sess.is_remote)
        if sess.is_remote and not perms.get("ai_control", False):
            return await self._send_permission_refusal(
                sess,
                code="ai_control_not_granted",
                fix="grant_ai_control",
                permission="ai_control",
                legacy_code="permission_denied",
                message="This PC hasn't allowed AI control for this phone. Open PC → Devices & Security to allow.",
                audit_event="task_steer_rejected",
                speak_reply=True,
            )

        raw_text = str(data.get("text") or "").strip()
        origin = str(data.get("origin") or "voice")
        req_tid = str(data.get("task_id") or "").strip()
        lang = str(data.get("lang") or self.config.assistant.language or "auto")
        if not raw_text:
            return await self._send_error(sess, "empty_steer", "Steering correction text cannot be empty.")

        conv = sess.ensure_conversation(self.config.assistant.follow_up_window_s)
        prev_tid = req_tid or conv.active_task_id or self.brain.memory.active_task_id or ""
        prev_rec = self._tasks.get(prev_tid) if prev_tid else None
        kept_steps: list[str] = []
        correction_of: str | None = None
        target = ""
        mode = sess.mode or self.config.assistant.default_mode

        if prev_rec is not None:
            target = prev_rec.target
            mode = prev_rec.mode or mode
            if prev_rec.state in ("planning", "running", "waiting_confirm"):
                kept_steps = list(prev_rec.steps)
                correction_of = prev_rec.task_id
                self.set_paused(False)
                if prev_rec.asyncio_task and not prev_rec.asyncio_task.done():
                    prev_rec.asyncio_task.cancel()
                steer_node = self.nodes.get(target) if target else None
                if steer_node is not None:
                    try:
                        await steer_node.stop(scope="steer")
                    except Exception:
                        pass
                prev_rec.state = "stopped"
                prev_rec.summary = f"Steered: {raw_text[:120]}"
                self.audit.log(
                    "task_steered",
                    task_id=prev_rec.task_id,
                    device_id=sess.device_id,
                    target=target,
                    decision="allow",
                    summary=f"User correction ({origin}): {raw_text[:160]}",
                )
            else:
                correction_of = prev_rec.task_id

        corr_text = format_user_correction(raw_text)
        return await self._handle_task_start(
            sess,
            {"text": corr_text, "origin": origin, "target": target, "mode": mode, "lang": lang},
            await_completion=await_completion,
            correction_of=correction_of,
            completed_steps=kept_steps,
        )

    async def _handle_task_start(
        self,
        sess: ClientSession,
        data: dict[str, Any],
        *,
        tools_only: bool = False,
        await_completion: bool = False,
        correction_of: str | None = None,
        completed_steps: list[str] | None = None,
    ) -> dict[str, Any]:
        text = str(data.get("text") or "").strip()
        origin = str(data.get("origin") or "text")
        req_target = str(data.get("target") or "")
        req_mode = str(data.get("mode") or sess.mode or self.config.assistant.default_mode)
        lang = str(data.get("lang") or self.config.assistant.language or "auto")

        perms = self._get_permissions(sess.device_id, is_remote=sess.is_remote)
        if sess.is_remote and not perms.get("ai_control", False):
            return await self._send_permission_refusal(
                sess,
                code="ai_control_not_granted",
                fix="grant_ai_control",
                permission="ai_control",
                legacy_code="permission_denied",
                message="This PC hasn't allowed AI control for this phone. Open PC → Devices & Security to allow.",
                audit_event="task_rejected",
                speak_reply=True,
            )

        if req_mode == "drive" and not self._is_drive_allowed(sess.device_id, is_remote=sess.is_remote):
            return await self._send_permission_refusal(
                sess,
                code="drive_mode_not_granted",
                fix="grant_drive_mode",
                permission="ai_drive",
                legacy_code="drive_not_enabled",
                message="Drive mode is not allowed for this phone. Open PC → Devices & Security to allow Drive mode.",
                audit_event="task_rejected",
                speak_reply=True,
            )

        # Rate limit: max 6 tasks per minute per device (Section 9.7)
        now = float(self._clock())
        bucket = self._task_rate.setdefault(sess.device_id, deque())
        while bucket and (now - bucket[0]) > 60.0:
            bucket.popleft()
        if len(bucket) >= MAX_TASKS_PER_MINUTE:
            return await self._send_error(
                sess,
                "rate_limited",
                f"Rate limit reached: max {MAX_TASKS_PER_MINUTE} tasks per minute per device.",
            )
        bucket.append(now)

        target_node = self.resolve_target_node(req_target, text, sess.device_id)
        if target_node is None:
            return await self._send_error(sess, "no_target_node", "Target device is not connected.")

        # Section 9.2 + Scenario 21: tasks touching PC require master switch ON
        if (sess.is_remote or target_node.platform == "windows") and not self.is_master_enabled():
            self.audit.log(
                "task_rejected",
                device_id=sess.device_id,
                target=target_node.device_id,
                decision="deny",
                risk="R1",
                summary="Rejected task because PC assistant master switch is OFF",
            )
            return await self._send_error(
                sess,
                "assistant_disabled",
                "PC assistant is turned off. Enable AI Control on the PC first.",
            )

        # Stop phrases immediately cancel running tasks (Scenario 14)
        from assistant.instant import is_stop_phrase

        if is_stop_phrase(text):
            await self.stop_all(reason="voice_stop_phrase")
            tid = f"task-{uuid.uuid4().hex[:10]}"
            stopped_env = make_envelope(
                "ai.task.updated",
                f"tu-{uuid.uuid4().hex[:10]}",
                {
                    "task_id": tid,
                    "state": "stopped",
                    "title": text[:120],
                    "steps": ["Stopped active tasks"],
                    "summary": "Stopped.",
                },
                session=sess.session_id,
                ts=now,
            )
            await self._safe_send(sess, stopped_env)
            self._notify_ui_listeners("task_updated", stopped_env["data"])
            return stopped_env

        tid = f"task-{uuid.uuid4().hex[:10]}"
        rec = TaskRecord(
            task_id=tid,
            session_id=sess.session_id,
            device_id=sess.device_id,
            target=target_node.device_id,
            mode=req_mode,
            title=text[:120],
            origin=origin,
        )
        self._tasks[tid] = rec
        # Phase 17.1: register explicit lifecycle record & persist initial checkpoint
        self.task_manager.create_task(task_id=tid, origin_device=sess.device_id, goal_text=text)
        self.task_manager.transition(tid, TaskState.PLAN, reason="task_started")
        conv = sess.ensure_conversation(self.config.assistant.follow_up_window_s)
        conv.set_active_task(tid, origin=origin)
        self.brain.memory.set_active_task(tid)
        # Phase 17.4: show small non-blocking Stop pill while PC task runs (master switch is guaranteed ON here)
        active_overlay = self._ensure_overlay()
        if active_overlay is not None and target_node.platform == "windows":
            try:
                loop_ref = asyncio.get_running_loop()
                active_overlay.show_stop_pill(
                    on_stop=lambda: loop_ref.call_soon_threadsafe(
                        lambda: asyncio.create_task(self.stop_all(reason="stop_pill"))
                    )
                )
            except Exception:
                pass
        self.audit.log(
            "task_start",
            task_id=tid,
            device_id=sess.device_id,
            target=target_node.device_id,
            decision="allow",
            summary=f"[{origin}->{target_node.device_id}/{req_mode}] {text[:160]}",
        )

        async def _on_update(state: str, steps: list[str], summary: str) -> None:
            rec.state = state
            rec.steps = list(steps)
            rec.summary = summary
            if state in ("done", "stopped", "error"):
                conv.clear_active_task(tid)
                self.brain.memory.clear_active_task(tid)
                conv.open_follow_up(now=float(self._clock()))
            elif origin in ("voice", "wake", "follow_up") and steps:
                prog = conv.should_speak_progress(steps[-1], now=float(self._clock()))
                if prog and self.config.assistant.speak_replies != "off":
                    p_env = make_envelope(
                        "ai.say",
                        f"pg-{uuid.uuid4().hex[:10]}",
                        {"text": prog[:240], "speak": True, "lang": lang or "auto"},
                        session=sess.session_id,
                        ts=float(self._clock()),
                    )
                    await self._safe_send(sess, p_env)
                    self._notify_ui_listeners("say", p_env["data"])
            env = make_envelope(
                "ai.task.updated",
                f"tu-{uuid.uuid4().hex[:10]}",
                {
                    "task_id": tid,
                    "state": state,
                    "title": rec.title,
                    "steps": [s[:500] for s in steps[:40]],
                    "summary": summary[:3900],
                },
                session=sess.session_id,
                ts=float(self._clock()),
            )
            await self._safe_send(sess, env)
            self._notify_ui_listeners("task_updated", env["data"])

        said_last: list[str] = [""]

        async def _on_say(say_txt: str) -> None:
            if self.config.privacy.redact_otp:
                say_txt = redact_otp(say_txt)
            said_last[0] = say_txt
            speak_pref = self.config.assistant.speak_replies
            speak = False
            if speak_pref == "always":
                speak = True
            elif speak_pref == "voice_only":
                speak = origin in ("voice", "wake", "follow_up")

            streamed_voice_out = False
            if (
                speak
                and sess.is_remote
                and sess.send_binary_fn is not None
                and self.voice_out_synthesizer is not None
                and say_txt.strip()
            ):
                try:
                    pcm = await asyncio.to_thread(self.voice_out_synthesizer, say_txt, lang or "auto")
                    if pcm:
                        frame = encode_binary_frame(KIND_VOICE_OUT, float(self._clock()), 0, pcm)
                        await sess.send_binary_fn(frame)
                        streamed_voice_out = True
                except Exception:
                    streamed_voice_out = False

            env = make_envelope(
                "ai.say",
                f"sy-{uuid.uuid4().hex[:10]}",
                {"text": say_txt[:3900], "speak": bool(speak and not streamed_voice_out), "lang": lang or "auto"},
                session=sess.session_id,
                ts=float(self._clock()),
            )
            await self._safe_send(sess, env)
            self._notify_ui_listeners("say", env["data"])

        v_timing = self._voice_timings.pop(sess.session_id, None) if origin in ("voice", "wake") else None

        async def _runner() -> TaskOutcome:
            try:
                outcome = await self.brain.run_task(
                    task_id=tid,
                    text=text,
                    origin=origin,
                    lang=lang,
                    mode=req_mode,
                    scope=sess.scope,
                    target_node=target_node,
                    initiating_device_id=sess.device_id,
                    device_permissions=perms,
                    allow_terminal_setting=bool(self.config.assistant.allow_terminal_tool and perms.get("terminal", False)),
                    tool_env=self.tool_env,
                    phone_link=self.phone_link,
                    android_dispatcher=self.android_dispatcher,
                    tools_only=tools_only,
                    correction_of=correction_of,
                    completed_steps=completed_steps,
                    on_update=_on_update,
                    on_say=_on_say,
                    request_confirm=lambda s, r, nid: self._request_confirmation(sess, tid, s, r, nid),
                    master_enabled=self.is_master_enabled(),
                    task_manager=self.task_manager,
                    overlay=active_overlay,
                )
                # Finalize lifecycle record truthfully (never turn completed tasks into Stopped!)
                try:
                    trec = self.task_manager.get(tid)
                    if trec is not None and trec.state not in (TaskState.COMPLETE, TaskState.FAILED, TaskState.CANCELLED):
                        if outcome.state == "done":
                            if trec.state == TaskState.PLAN:
                                self.task_manager.transition(tid, TaskState.COMPLETE, reason="completed")
                            elif trec.state == TaskState.OBSERVE:
                                self.task_manager.transition(tid, TaskState.VERIFY, reason="verified")
                                self.task_manager.transition(tid, TaskState.COMPLETE, reason="completed")
                            elif trec.state == TaskState.ACT:
                                self.task_manager.transition(tid, TaskState.VERIFY, reason="verified")
                                self.task_manager.transition(tid, TaskState.COMPLETE, reason="completed")
                            elif trec.state == TaskState.VERIFY:
                                self.task_manager.transition(tid, TaskState.COMPLETE, reason="completed")
                            else:
                                self.task_manager.transition(tid, TaskState.REPLAN, reason="finalize")
                                self.task_manager.transition(tid, TaskState.PLAN, reason="finalize")
                                self.task_manager.transition(tid, TaskState.COMPLETE, reason="completed")
                        elif outcome.state == "stopped":
                            self.task_manager.transition(tid, TaskState.CANCELLED, reason=outcome.error_code or "stopped")
                        else:
                            self.task_manager.transition(tid, TaskState.FAILED, reason=outcome.error_code or "error")
                    cp_rec = self.task_manager.get(tid)
                    cp_env = make_envelope(
                        "ai.task.checkpoint",
                        f"cp-{uuid.uuid4().hex[:10]}",
                        {
                            "task_id": tid,
                            "checkpoint_seq": len(cp_rec.transitions) if cp_rec is not None else 1,
                            "state": cp_rec.state.value if cp_rec is not None else outcome.state,
                            "completed_steps": [str(s)[:200] for s in outcome.steps[:20]],
                            "current_step_index": max(0, len(outcome.steps) - 1),
                            "summary": str(outcome.summary or "Checkpoint saved")[:300],
                        },
                        session=sess.session_id,
                        ts=float(self._clock()),
                    )
                    await self._safe_send(sess, cp_env)
                except Exception:
                    pass
                if active_overlay is not None:
                    try:
                        active_overlay.hide_stop_pill()
                        if outcome.state != "done" or req_mode != "guide":
                            active_overlay.clear()
                    except Exception:
                        pass
                done_ts = float(self._clock())
                speak_pref = self.config.assistant.speak_replies
                should_speak_done = (speak_pref == "always") or (speak_pref == "voice_only" and origin in ("voice", "wake", "follow_up"))
                if should_speak_done and outcome.state == "done" and outcome.summary and outcome.summary != said_last[0]:
                    await _on_say(outcome.summary)
                sample = LatencySample(
                    task_id=tid,
                    tier=outcome.tier_used or "tier2",
                    task_start_ts=now,
                    done_ts=done_ts,
                    speech_end_ts=v_timing[0] if v_timing else None,
                    transcript_ready_ts=v_timing[1] if v_timing else None,
                    first_action_ts=outcome.first_action_ts or done_ts,
                    wake_to_capture_ms=(v_timing[2] if (v_timing and len(v_timing) > 2) else None),
                )
                self.metrics.record(sample)
                self.audit.log(
                    f"task_{outcome.state}",
                    task_id=tid,
                    device_id=sess.device_id,
                    target=target_node.device_id,
                    decision="allow" if outcome.state == "done" else "deny",
                    summary=outcome.summary[:240],
                    detail={
                        "error_code": outcome.error_code,
                        "tier": outcome.tier_used,
                        "first_action_ms": sample.first_action_ms,
                        "total_ms": sample.total_ms,
                        "stt_ms": sample.stt_ms,
                    },
                )
                return outcome
            except Exception as exc:
                self.audit.log(
                    "task_error",
                    task_id=tid,
                    device_id=sess.device_id,
                    target=target_node.device_id,
                    decision="error",
                    summary=str(exc)[:240],
                )
                await _on_update("error", rec.steps + [str(exc)], str(exc))
                return TaskOutcome(task_id=tid, state="error", summary=str(exc), steps=rec.steps)

        if await_completion:
            outcome = await _runner()
            return make_envelope(
                "ai.task.updated",
                f"tu-{uuid.uuid4().hex[:10]}",
                {
                    "task_id": tid,
                    "state": outcome.state,
                    "title": rec.title,
                    "steps": outcome.steps,
                    "summary": outcome.summary,
                },
                session=sess.session_id,
                ts=float(self._clock()),
            )

        task_handle = asyncio.create_task(_runner())
        rec.asyncio_task = task_handle
        initial = make_envelope(
            "ai.task.updated",
            f"tu-{uuid.uuid4().hex[:10]}",
            {
                "task_id": tid,
                "state": "planning",
                "title": rec.title,
                "steps": [],
                "summary": "",
            },
            session=sess.session_id,
            ts=now,
        )
        await self._safe_send(sess, initial)
        self._notify_ui_listeners("task_updated", initial["data"])
        return initial

    async def start_task_and_wait(
        self,
        session: ClientSession,
        *,
        text: str,
        origin: str = "text",
        target: str = "",
        mode: str = "",
        lang: str = "auto",
        tools_only: bool = False,
    ) -> dict[str, Any]:
        """Helper for tests and legacy `assistant_query` synchronous calls."""
        return await self._handle_task_start(
            session,
            {
                "text": text,
                "origin": origin,
                "target": target or session.device_id,
                "mode": mode or session.mode,
                "lang": lang,
            },
            tools_only=tools_only,
            await_completion=True,
        )

    async def wait_for_task(self, task_id: str, timeout: float = 10.0) -> TaskOutcome | None:
        rec = self._tasks.get(task_id)
        if rec is None or rec.asyncio_task is None:
            return None
        return await asyncio.wait_for(rec.asyncio_task, timeout=timeout)

    async def stop_all(self, *, reason: str = "user_stop", scope: str = "all") -> dict[str, list[str]]:
        self.set_paused(False)
        released_by_node: dict[str, list[str]] = {}
        for pc in list(self._pending_confirms.values()):
            if not pc.future.done():
                pc.future.set_result(False)
        for rec in list(self._tasks.values()):
            if rec.asyncio_task is not None and not rec.asyncio_task.done():
                rec.asyncio_task.cancel()
        for node in self.nodes.list_nodes():
            try:
                rel = await node.stop(scope="escape")
                released_by_node[node.device_id] = list(rel)
            except Exception:
                pass
        if self.overlay is not None:
            try:
                self.overlay.clear()
                self.overlay.hide_stop_pill()
            except Exception:
                pass
        for tid_k, trec in list(self.task_manager.records.items()):
            if trec.state not in (TaskState.COMPLETE, TaskState.FAILED, TaskState.CANCELLED):
                try:
                    self.task_manager.transition(tid_k, TaskState.CANCELLED, reason=reason)
                except Exception:
                    pass
        try:
            self.remote_authority.stop_task(reason=reason)
        except Exception:
            pass
        self.audit.log("ai_stop", decision="allow", summary=f"Stopped tasks ({scope}): {reason}")
        self._notify_ui_listeners("stopped", {"reason": reason, "released": released_by_node})
        return released_by_node
