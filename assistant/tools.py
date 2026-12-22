"""Tool registry (section 7) and legacy WebSocket command router (section 10.1).

Keeps existing WebSocket message semantics and permission checks 100% intact
while wrapping PC and Android capabilities with schemas, risk levels, and
permission metadata for the AI assistant.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import logging
import re
import subprocess
import sys
from typing import Any, Awaitable, Callable, Literal, Protocol

import jsonschema

from files import (
    copy_path,
    delete_path,
    get_path_meta,
    list_directory,
    mkdir_path,
    move_path,
    read_text_file,
    rename_path,
    resolve_upload_directory,
    search_files,
)

log = logging.getLogger("assistant.tools")

RiskLevel = Literal["R0", "R1", "R2", "R3"]
MAX_TOOL_OUTPUT_CHARS = 3500

_ROLE_TAG_SPOOF_RE = re.compile(
    r"(<\|[^|]{1,32}\|>|</?(?:system|assistant|user|tool|tool_output_untrusted|function_call|function_response)\b[^>]*>|```)",
    re.IGNORECASE,
)


def sanitize_untrusted_text(text: str, max_chars: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    """Neutralizes role-tag spoofing tokens and truncates untrusted output."""
    cleaned = _ROLE_TAG_SPOOF_RE.sub("[filtered]", str(text or ""))
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 15] + "\n...[truncated]"
    return cleaned


def wrap_untrusted_result(payload: Any, max_chars: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    """Formats tool output wrapped as untrusted data for Gemini (<= 3500 chars)."""
    if isinstance(payload, str):
        raw = payload
    else:
        raw = json.dumps(payload, ensure_ascii=False, default=str)
    overhead = len("<tool_output_untrusted>\n\n</tool_output_untrusted>")
    body = sanitize_untrusted_text(raw, max_chars=max(64, max_chars - overhead))
    return f"<tool_output_untrusted>\n{body}\n</tool_output_untrusted>"


def _unit(val: Any) -> float:
    f = float(val)
    if f != f:
        raise ValueError("NaN")
    return min(1.0, max(0.0, f))


def _button(val: Any) -> str:
    return val if val in ("left", "right", "middle") else "left"


class LegacyCommandEnv(Protocol):
    """Runtime dependencies supplied by agent.py (or tests) to legacy command handlers."""

    pairing: Any
    capture: Any
    input_ctrl: Any
    pc_monitor: Any
    activity: Any
    laser: Any
    phone_link_hub: Any
    tray: Any
    input_cmds: set[str]
    winlogon_forwarded: set[str]
    power_commands: dict[str, list[str]]
    saved_snippets: list[dict[str, str]]

    async def run_input(self, fn: Callable[..., Any], *args: Any) -> Any: ...
    def run_power_cmd(self, action: str) -> None: ...
    def read_tail_logs(self, max_lines: int = 100) -> str: ...
    def get_downloads_dir(self) -> Any: ...
    def show_desktop_notification(self, title: str, body: str, category: str | None = None) -> None: ...
    def notify_ui_event(self, event: str) -> None: ...
    def on_transfer_event(self, kind: str) -> None: ...
    async def stream_shell_command(self, ws: Any, command: str, shell: str = "powershell", device_id: str = "") -> None: ...
    def get_volume_state(self) -> dict[str, Any]: ...
    def set_volume_percent(self, percent: int) -> dict[str, Any]: ...
    def set_volume_mute(self, muted: bool | None = None) -> dict[str, Any]: ...
    def get_clipboard_text(self) -> str | None: ...
    def set_clipboard_text(self, text: str) -> bool: ...
    def get_clipboard_seq(self) -> int: ...
    async def push_files_to_connected_device(self, paths: list[str]) -> dict[str, Any]: ...


@dataclass
class LegacyContext:
    ws: Any
    receiver: Any
    held_buttons: set[str]
    held_keys: set[str]
    clip_state: dict[str, Any] | None = None
    stream_gate: asyncio.Event | None = None
    bridge: Any = None
    device_id: str | None = None
    audio_ctrl: dict[str, Callable[..., Awaitable[Any]]] | None = None


LegacyHandler = Callable[[LegacyCommandEnv, LegacyContext, dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class LegacyCommandEntry:
    msg_type: str
    handler: LegacyHandler
    permission: str | None = None


class LegacyCommandRegistry:
    """Replaces the handle_command() if/elif chain while preserving exact legacy behavior."""

    def __init__(self) -> None:
        self._entries: dict[str, LegacyCommandEntry] = {}

    def register(self, msg_type: str, handler: LegacyHandler, *, permission: str | None = None) -> None:
        self._entries[msg_type] = LegacyCommandEntry(msg_type=msg_type, handler=handler, permission=permission)

    def registered_types(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    def get(self, msg_type: str) -> LegacyCommandEntry | None:
        return self._entries.get(msg_type)

    async def dispatch(self, env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
        t = data.get("type")
        perms = env.pairing.get_device_permissions(ctx.device_id)

        async def _deny(perm_name: str) -> None:
            await ctx.ws.send(json.dumps({"type": "permission_denied", "permission": perm_name, "command": t}))

        if t in env.input_cmds and not perms.get("input", True):
            await _deny("input")
            return

        if isinstance(t, str) and t.startswith("link_"):
            env.phone_link_hub.handle_message(data)
            return

        if t == "send_sas":
            if ctx.bridge is not None:
                await ctx.bridge.send_sas()
            return

        if ctx.bridge is not None and ctx.bridge.is_active and t in env.winlogon_forwarded:
            await ctx.bridge.forward(data)
            return

        entry = self._entries.get(t) if isinstance(t, str) else None
        if entry is None:
            return

        if entry.permission and not perms.get(entry.permission, entry.permission != "terminal"):
            await _deny(entry.permission)
            return

        await entry.handler(env, ctx, data)


async def _send_json(ws: Any, payload: dict[str, Any]) -> None:
    await ws.send(json.dumps(payload))


# ---- Legacy handlers (1:1 parity with agent.py) ----

async def _leg_mouse_move(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    await env.run_input(
        env.input_ctrl.move,
        _unit(data["x"]),
        _unit(data["y"]),
        env.capture.width,
        env.capture.height,
        env.capture.left,
        env.capture.top,
    )


async def _leg_mouse_rel(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    dx = max(-500, min(500, int(round(float(data.get("dx", 0))))))
    dy = max(-500, min(500, int(round(float(data.get("dy", 0))))))
    if dx or dy:
        await env.run_input(env.input_ctrl.move_rel, dx, dy)


async def _leg_click(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    b = _button(data.get("button"))
    if b in ctx.held_buttons:
        ctx.held_buttons.discard(b)
        await env.run_input(env.input_ctrl.mouse_up, b)
    await env.run_input(env.input_ctrl.click, b)


async def _leg_double_click(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    if "left" in ctx.held_buttons:
        ctx.held_buttons.discard("left")
        await env.run_input(env.input_ctrl.mouse_up, "left")
    await env.run_input(env.input_ctrl.double_click)


async def _leg_drag_start(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    b = _button(data.get("button"))
    ctx.held_buttons.add(b)
    await env.run_input(env.input_ctrl.mouse_down, b)


async def _leg_drag_end(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    b = _button(data.get("button"))
    ctx.held_buttons.discard(b)
    await env.run_input(env.input_ctrl.mouse_up, b)


async def _leg_scroll(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    amount = max(-30, min(30, int(data.get("amount", 0))))
    if amount:
        await env.run_input(env.input_ctrl.scroll, amount)
    h_amount = max(-30, min(30, int(data.get("h_amount", 0))))
    if h_amount:
        await env.run_input(env.input_ctrl.hscroll, h_amount)


async def _leg_key_text(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    text = data.get("text")
    if isinstance(text, str) and text:
        await env.run_input(env.input_ctrl.type_text, text[:2000])


async def _leg_key_special(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    await env.run_input(env.input_ctrl.press_key, data.get("key"))


async def _leg_key_down(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    key = data.get("key")
    await env.run_input(env.input_ctrl.key_down, key)
    ctx.held_keys.add(key)


async def _leg_key_up(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    key = data.get("key")
    ctx.held_keys.discard(key)
    await env.run_input(env.input_ctrl.key_up, key)


async def _leg_hotkey(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    await env.run_input(env.input_ctrl.hotkey, data.get("keys"))


async def _leg_power(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    action = data.get("action", "")
    if action in ("lock", "sleep") or action in env.power_commands:
        log.info("Power command: %s", action)
        env.activity.record("power", f"Power action: {action}", ctx.device_id or "")
        await env.run_input(env.run_power_cmd, action)


async def _leg_ping(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    await _send_json(ctx.ws, {"type": "pong", "id": data.get("id")})


async def _leg_set_quality(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    env.capture.set_quality(data.get("fps"), data.get("jpeg_quality"), data.get("scale"))


async def _leg_set_stream(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    perms = env.pairing.get_device_permissions(ctx.device_id)
    enabled = bool(data.get("enabled", True)) and perms.get("view_screen", True)
    if ctx.stream_gate is not None:
        if enabled:
            ctx.stream_gate.set()
        else:
            ctx.stream_gate.clear()
    await _send_json(ctx.ws, {"type": "stream_state", "enabled": enabled})


async def _leg_set_monitor(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    if env.capture.set_monitor(data.get("index")):
        await _send_json(
            ctx.ws,
            {
                "type": "monitor_changed",
                "index": env.capture.monitor_index,
                "screen_w": env.capture.width,
                "screen_h": env.capture.height,
            },
        )


async def _leg_set_crop(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    if env.capture.set_crop(data.get("x", 0.0), data.get("y", 0.0), data.get("w", 1.0), data.get("h", 1.0)):
        await _send_json(
            ctx.ws,
            {
                "type": "crop_changed",
                "cropped": env.capture.is_cropped,
                "screen_w": env.capture.width,
                "screen_h": env.capture.height,
            },
        )


async def _leg_ls(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    res = await asyncio.to_thread(list_directory, data.get("path"), 400, env.pairing.allowed_folders)
    await _send_json(ctx.ws, res)


async def _leg_file_meta(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    if env.pairing.file_read_only:
        await _send_json(ctx.ws, {"type": "file_error", "reason": "Read-only file access is enabled on PC"})
        return
    dl_dir = env.get_downloads_dir()
    ctx.receiver.directory = resolve_upload_directory(dl_dir, env.pairing.allowed_folders)
    meta_res = ctx.receiver.start(data)
    if meta_res.get("type") in ("file_ready", "file_done"):
        env.activity.record("file_upload", f"Receiving file {data.get('name', '')}", ctx.device_id or "")
        if meta_res.get("type") == "file_ready":
            env.on_transfer_event("ready")
            env.notify_ui_event("transfers")
        else:
            env.on_transfer_event("done")
            env.show_desktop_notification(
                "File Received",
                f"Saved {data.get('name', 'file')} to {dl_dir}",
                category="file_received",
            )
            env.notify_ui_event("transfers")
    await _send_json(ctx.ws, meta_res)


async def _leg_file_delete(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    ok, msg = await asyncio.to_thread(
        delete_path, data.get("path", ""), env.pairing.allowed_folders, env.pairing.file_read_only
    )
    if ok:
        env.activity.record("file_delete", msg, ctx.device_id or "")
    await _send_json(ctx.ws, {"type": "file_op_result", "action": "delete", "ok": ok, "message": msg})


async def _leg_file_rename(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    ok, msg = await asyncio.to_thread(
        rename_path, data.get("path", ""), data.get("new_name", ""), env.pairing.allowed_folders, env.pairing.file_read_only
    )
    if ok:
        env.activity.record("file_rename", msg, ctx.device_id or "")
    await _send_json(ctx.ws, {"type": "file_op_result", "action": "rename", "ok": ok, "message": msg})


async def _leg_file_mkdir(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    ok, msg = await asyncio.to_thread(
        mkdir_path, data.get("path", ""), data.get("name", ""), env.pairing.allowed_folders, env.pairing.file_read_only
    )
    if ok:
        env.activity.record("file_mkdir", msg, ctx.device_id or "")
    await _send_json(ctx.ws, {"type": "file_op_result", "action": "mkdir", "ok": ok, "message": msg})


async def _leg_set_clipboard(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    text = data.get("text")
    if isinstance(text, str) and text:
        clipped = text[:32768]
        ok = await asyncio.to_thread(env.set_clipboard_text, clipped)
        if ctx.clip_state is not None:
            ctx.clip_state["last_text"] = clipped
            ctx.clip_state["last_seq"] = env.get_clipboard_seq()
        await _send_json(ctx.ws, {"type": "clipboard_set", "ok": bool(ok)})


async def _leg_get_logs(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    text = env.read_tail_logs(data.get("lines", 100))
    await _send_json(ctx.ws, {"type": "logs", "text": text})


async def _leg_get_stats(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    stats = await asyncio.to_thread(env.pc_monitor.get_stats, bool(data.get("include_sensors", True)))
    await _send_json(ctx.ws, {"type": "stats_update", "stats": stats})


async def _leg_list_processes(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    procs = await asyncio.to_thread(env.pc_monitor.list_processes, int(data.get("limit", 75)))
    await _send_json(ctx.ws, {"type": "process_list", "processes": procs})


async def _leg_kill_process(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    ok, msg = await asyncio.to_thread(env.pc_monitor.kill_process, data.get("pid"), ctx.device_id or "")
    await _send_json(ctx.ws, {"type": "action_result", "action": "kill_process", "ok": ok, "message": msg})


async def _leg_list_apps(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    apps = await asyncio.to_thread(env.pc_monitor.list_installed_apps, bool(data.get("force", False)))
    await _send_json(ctx.ws, {"type": "app_list", "apps": apps})


async def _leg_launch_app(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    ok, msg = await asyncio.to_thread(env.pc_monitor.launch_app, data.get("target", ""), ctx.device_id or "")
    await _send_json(ctx.ws, {"type": "action_result", "action": "launch_app", "ok": ok, "message": msg})


async def _leg_list_startup(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    items = await asyncio.to_thread(env.pc_monitor.list_startup_apps)
    await _send_json(ctx.ws, {"type": "startup_list", "items": items})


async def _leg_set_keep_awake(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    enabled = await asyncio.to_thread(env.pc_monitor.set_keep_awake, bool(data.get("enabled", True)), ctx.device_id or "")
    if env.tray:
        env.tray.update_menu()
    await _send_json(ctx.ws, {"type": "keep_awake_state", "enabled": enabled})


async def _leg_get_activity(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    items = env.activity.recent(int(data.get("limit", 80)))
    await _send_json(ctx.ws, {"type": "activity_list", "items": items})


async def _leg_schedule_power(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    ok, msg = env.pc_monitor.schedule_power(
        data.get("action", "shutdown"),
        int(data.get("delay_seconds", 60)),
        env.run_power_cmd,
        device=ctx.device_id or "",
    )
    await _send_json(ctx.ws, {"type": "action_result", "action": "schedule_power", "ok": ok, "message": msg})


async def _leg_cancel_scheduled_power(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    env.pc_monitor.cancel_scheduled_power()
    await _send_json(
        ctx.ws,
        {"type": "action_result", "action": "cancel_scheduled_power", "ok": True, "message": "Cancelled scheduled power action"},
    )


async def _leg_assistant_or_exec(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    t = data.get("type")
    perms = env.pairing.get_device_permissions(ctx.device_id)
    q = data.get("query") if t == "assistant_query" else data.get("command", "")
    allow_shell = bool(perms.get("terminal", False))
    if t == "exec_command" and not allow_shell:
        await _send_json(ctx.ws, {"type": "permission_denied", "permission": "terminal", "command": t})
        return
    reply_text = await asyncio.to_thread(env.pc_monitor.run_assistant_query, str(q or ""), allow_shell, ctx.device_id or "")
    await _send_json(ctx.ws, {"type": "assistant_reply", "query": str(q or ""), "text": reply_text})


async def _leg_exec_stream(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    cmd = str(data.get("command", "")).strip()
    shell = str(data.get("shell", "powershell")).lower()
    if cmd:
        asyncio.create_task(env.stream_shell_command(ctx.ws, cmd, shell, ctx.device_id or ""))


async def _leg_get_snippets(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    await _send_json(ctx.ws, {"type": "snippets_list", "snippets": env.saved_snippets})


async def _leg_open_url(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    ok, msg = await asyncio.to_thread(env.pc_monitor.open_url_on_pc, str(data.get("url", "")), ctx.device_id or "")
    await _send_json(ctx.ws, {"type": "action_result", "action": "open_url", "ok": ok, "message": msg})


async def _leg_get_volume(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    st = await asyncio.to_thread(env.get_volume_state)
    await _send_json(ctx.ws, {"type": "volume_state", **st})


async def _leg_set_volume(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    st = await asyncio.to_thread(env.set_volume_percent, int(data.get("percent", 50)))
    await _send_json(ctx.ws, {"type": "volume_state", **st})


async def _leg_toggle_mute(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    st = await asyncio.to_thread(env.set_volume_mute, None)
    await _send_json(ctx.ws, {"type": "volume_state", **st})


async def _leg_media_key(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    mk = str(data.get("key", ""))
    if mk in ("playpause", "nexttrack", "prevtrack", "volumemute", "volumeup", "volumedown"):
        await env.run_input(env.input_ctrl.press_key, mk)
        if mk in ("volumemute", "volumeup", "volumedown"):
            st = await asyncio.to_thread(env.get_volume_state)
            await _send_json(ctx.ws, {"type": "volume_state", **st})


async def _leg_laser_move(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    env.laser.move(_unit(data["x"]), _unit(data["y"]), env.capture.width, env.capture.height, env.capture.left, env.capture.top)


async def _leg_laser_off(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    env.laser.hide()


async def _leg_audio_start(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    if ctx.audio_ctrl is not None:
        info = await ctx.audio_ctrl["start"]()
        await _send_json(ctx.ws, {"type": "audio_state", **info})


async def _leg_audio_stop(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    if ctx.audio_ctrl is not None:
        await ctx.audio_ctrl["stop"]()
        await _send_json(ctx.ws, {"type": "audio_state", "enabled": False})


async def _leg_mobile_notification(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    title = str(data.get("title", "Mobile"))
    body = str(data.get("text", ""))
    pkg = str(data.get("app", ""))
    env.activity.record("mobile_notification", pkg or title or "Mobile notification", ctx.device_id or "")
    env.show_desktop_notification(title, body)


async def _leg_get_permissions(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    perms = env.pairing.get_device_permissions(ctx.device_id)
    await _send_json(
        ctx.ws,
        {
            "type": "permissions_info",
            "permissions": perms,
            "file_read_only": env.pairing.file_read_only,
            "allowed_folders": env.pairing.allowed_folders,
        },
    )


async def _leg_rotate_token(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    if not ctx.device_id:
        return
    new_tok = env.pairing.rotate_token(ctx.device_id)
    if new_tok:
        env.activity.record("token_rotate", "Rotated device token", ctx.device_id)
        await _send_json(ctx.ws, {"type": "token_rotated", "token": new_tok})


async def _leg_get_location(env: LegacyCommandEnv, ctx: LegacyContext, data: dict[str, Any]) -> None:
    loc = await asyncio.to_thread(env.pc_monitor.get_location, bool(data.get("force", True)), True)
    await _send_json(
        ctx.ws,
        {
            "type": "location_update",
            "location": loc,
            "error": "" if loc is not None else "Location unavailable",
        },
    )


def build_legacy_command_registry() -> LegacyCommandRegistry:
    reg = LegacyCommandRegistry()
    # Input commands (permission checked upfront via _INPUT_CMDS, then individual handlers)
    reg.register("mouse_move", _leg_mouse_move, permission="input")
    reg.register("mouse_rel", _leg_mouse_rel, permission="input")
    reg.register("click", _leg_click, permission="input")
    reg.register("double_click", _leg_double_click, permission="input")
    reg.register("drag_start", _leg_drag_start, permission="input")
    reg.register("drag_end", _leg_drag_end, permission="input")
    reg.register("scroll", _leg_scroll, permission="input")
    reg.register("key_text", _leg_key_text, permission="input")
    reg.register("key_special", _leg_key_special, permission="input")
    reg.register("key_down", _leg_key_down, permission="input")
    reg.register("key_up", _leg_key_up, permission="input")
    reg.register("hotkey", _leg_hotkey, permission="input")

    reg.register("power", _leg_power, permission="power")
    reg.register("ping", _leg_ping)
    reg.register("set_quality", _leg_set_quality)
    reg.register("set_stream", _leg_set_stream)
    reg.register("set_monitor", _leg_set_monitor)
    reg.register("set_crop", _leg_set_crop)
    reg.register("ls", _leg_ls, permission="files")
    reg.register("file_meta", _leg_file_meta, permission="files")
    reg.register("file_delete", _leg_file_delete, permission="files")
    reg.register("file_rename", _leg_file_rename, permission="files")
    reg.register("file_mkdir", _leg_file_mkdir, permission="files")
    reg.register("set_clipboard", _leg_set_clipboard, permission="clipboard")
    reg.register("get_logs", _leg_get_logs)
    reg.register("get_stats", _leg_get_stats, permission="system_info")
    reg.register("list_processes", _leg_list_processes, permission="system_info")
    reg.register("kill_process", _leg_kill_process, permission="power")
    reg.register("list_apps", _leg_list_apps, permission="system_info")
    reg.register("launch_app", _leg_launch_app, permission="input")
    reg.register("list_startup", _leg_list_startup, permission="system_info")
    reg.register("set_keep_awake", _leg_set_keep_awake, permission="power")
    reg.register("get_activity", _leg_get_activity, permission="system_info")
    reg.register("schedule_power", _leg_schedule_power, permission="power")
    reg.register("cancel_scheduled_power", _leg_cancel_scheduled_power, permission="power")
    reg.register("assistant_query", _leg_assistant_or_exec, permission="system_info")
    reg.register("exec_command", _leg_assistant_or_exec, permission="system_info")
    reg.register("exec_stream", _leg_exec_stream, permission="terminal")
    reg.register("get_snippets", _leg_get_snippets)
    reg.register("open_url", _leg_open_url, permission="input")
    reg.register("get_volume", _leg_get_volume)
    reg.register("set_volume", _leg_set_volume, permission="input")
    reg.register("toggle_mute", _leg_toggle_mute, permission="input")
    reg.register("media_key", _leg_media_key, permission="input")
    reg.register("laser_move", _leg_laser_move, permission="input")
    reg.register("laser_off", _leg_laser_off)
    reg.register("audio_start", _leg_audio_start, permission="audio")
    reg.register("audio_stop", _leg_audio_stop)
    reg.register("mobile_notification", _leg_mobile_notification)
    reg.register("get_permissions", _leg_get_permissions)
    reg.register("rotate_token", _leg_rotate_token)
    reg.register("get_location", _leg_get_location, permission="system_info")
    return reg


# ---- Assistant Tool Registry (Section 7) ----

@dataclass
class ToolResult:
    ok: bool
    data: Any = None
    message: str = ""
    error: str = ""
    untrusted: bool = True

    def to_model_text(self, max_chars: int = MAX_TOOL_OUTPUT_CHARS) -> str:
        payload = {
            "ok": self.ok,
            "message": self.message,
            "error": self.error,
            "data": self.data,
        }
        return wrap_untrusted_result(payload, max_chars=max_chars)


@dataclass
class ToolContext:
    env: LegacyCommandEnv | None = None
    device_id: str = ""
    permissions: dict[str, bool] = field(default_factory=dict)
    node_type: str = "pc"
    node: Any = None
    phone_link: Any = None
    android_dispatcher: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None
    allow_terminal_setting: bool = False
    dry_run: bool = False
    master_enabled: bool = True
    adapter_registry: Any = None


ToolExecutor = Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    permission: str
    risk: RiskLevel
    nodes: tuple[str, ...]
    executor: ToolExecutor
    wraps: str = ""
    hidden_by_default: bool = False
    risk_decided_by_gate: bool = False
    expected_outcome: Any = None
    idempotent: bool = True

    def to_gemini_declaration(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


def _schema_obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": list(required or ()),
        "additionalProperties": False,
    }


class ToolRegistry:
    """Metadata-driven registry of structured tools for Gemini and the Hub."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def list_all(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def is_tool_allowed(
        self,
        spec: ToolSpec,
        node_type: str,
        permissions: dict[str, bool],
        *,
        allow_terminal_setting: bool = False,
    ) -> bool:
        if node_type not in spec.nodes:
            return False
        if spec.hidden_by_default:
            if not allow_terminal_setting or not permissions.get("terminal", False):
                return False
        return bool(permissions.get(spec.permission, False))

    def list_for_gemini(
        self,
        node_type: str,
        permissions: dict[str, bool],
        *,
        allow_terminal_setting: bool = False,
    ) -> list[dict[str, Any]]:
        return [
            spec.to_gemini_declaration()
            for spec in self._tools.values()
            if self.is_tool_allowed(spec, node_type, permissions, allow_terminal_setting=allow_terminal_setting)
        ]

    async def invoke(self, name: str, args: dict[str, Any] | None, ctx: ToolContext) -> ToolResult:
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(ok=False, error="unknown_tool", message=f"Unknown tool: {name}", untrusted=False)
        if not self.is_tool_allowed(
            spec,
            ctx.node_type,
            ctx.permissions,
            allow_terminal_setting=ctx.allow_terminal_setting,
        ):
            return ToolResult(
                ok=False,
                error="permission_denied",
                message=f"Tool {name!r} is not allowed on {ctx.node_type} (requires {spec.permission})",
                untrusted=False,
            )

        clean_args = dict(args or {})
        try:
            jsonschema.validate(instance=clean_args, schema=spec.parameters)
        except jsonschema.ValidationError as exc:
            return ToolResult(ok=False, error="bad_args", message=f"Invalid arguments: {exc.message}", untrusted=False)

        if ctx.dry_run and spec.risk in ("R1", "R2", "R3"):
            return ToolResult(
                ok=True,
                data={"dry_run": True, "tool": name, "args": clean_args},
                message=f"[dry-run] Would invoke {name}",
                untrusted=False,
            )

        return await spec.executor(ctx, clean_args)


# ---- Structured tool executors ----

def _require_env(ctx: ToolContext) -> LegacyCommandEnv:
    if ctx.env is None:
        raise RuntimeError("PC environment is not attached")
    return ctx.env


def _require_link(ctx: ToolContext):
    link = ctx.phone_link or (ctx.env.phone_link_hub if ctx.env is not None else None)
    if link is None:
        raise RuntimeError("Phone Link hub is unavailable")
    return link


async def _tool_get_stats(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    stats = await asyncio.to_thread(env.pc_monitor.get_stats, bool(args.get("include_sensors", True)))
    return ToolResult(ok=True, data=stats, message="PC telemetry retrieved")


async def _tool_list_processes(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    limit = int(args.get("limit", 25))
    procs = await asyncio.to_thread(env.pc_monitor.list_processes, limit)
    return ToolResult(ok=True, data={"processes": procs}, message=f"Listed {len(procs)} processes")


async def _tool_disk_info(ctx: ToolContext, _args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    disks = await asyncio.to_thread(env.pc_monitor._disk_list)
    return ToolResult(ok=True, data={"disks": disks}, message=f"Found {len(disks)} disk(s)")


async def _tool_battery(ctx: ToolContext, _args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    stats = await asyncio.to_thread(env.pc_monitor.get_stats, True)
    return ToolResult(ok=True, data={"battery": stats.get("battery", {})}, message="Battery telemetry retrieved")


async def _tool_list_apps(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    apps = await asyncio.to_thread(env.pc_monitor.list_installed_apps, bool(args.get("force", False)))
    return ToolResult(ok=True, data={"apps": apps}, message=f"Found {len(apps)} installed apps")


async def _tool_launch_app(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, msg = await asyncio.to_thread(env.pc_monitor.launch_app, args["target"], ctx.device_id)
    return ToolResult(ok=ok, data={"target": args["target"]}, message=msg, error="" if ok else "launch_failed")


async def _tool_open_url(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, msg = await asyncio.to_thread(env.pc_monitor.open_url_on_pc, args["url"], ctx.device_id)
    return ToolResult(ok=ok, data={"url": args["url"]}, message=msg, error="" if ok else "open_url_failed")


async def _tool_list_dir(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    res = await asyncio.to_thread(
        list_directory,
        args.get("path"),
        int(args.get("max_entries", 200)),
        env.pairing.allowed_folders,
    )
    ok = res.get("type") == "dir_list"
    return ToolResult(ok=ok, data=res, message=res.get("reason", f"Listed {res.get('path', '')}"), error="" if ok else "dir_error")


async def _tool_file_meta(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, info = await asyncio.to_thread(get_path_meta, args["path"], env.pairing.allowed_folders)
    return ToolResult(ok=ok, data=info if ok else None, message="OK" if ok else str(info), error="" if ok else "file_meta_failed")


async def _tool_search_files(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, hits = await asyncio.to_thread(
        search_files,
        args["query"],
        args.get("root_path"),
        env.pairing.allowed_folders,
        int(args.get("max_results", 40)),
    )
    return ToolResult(ok=ok, data={"matches": hits} if ok else None, message=f"Found {len(hits)} match(es)" if ok else str(hits), error="" if ok else "search_failed")


async def _tool_file_read_text(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, content = await asyncio.to_thread(
        read_text_file,
        args["path"],
        env.pairing.allowed_folders,
        int(args.get("max_chars", MAX_TOOL_OUTPUT_CHARS)),
    )
    return ToolResult(ok=ok, data={"content": content} if ok else None, message="Read text file" if ok else content, error="" if ok else "read_failed")


async def _tool_file_move(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, msg = await asyncio.to_thread(move_path, args["src"], args["dst"], env.pairing.allowed_folders, env.pairing.file_read_only)
    if ok:
        env.activity.record("file_move", msg, ctx.device_id)
    return ToolResult(ok=ok, message=msg, error="" if ok else "file_move_failed")


async def _tool_file_copy(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, msg = await asyncio.to_thread(copy_path, args["src"], args["dst"], env.pairing.allowed_folders, env.pairing.file_read_only)
    if ok:
        env.activity.record("file_copy", msg, ctx.device_id)
    return ToolResult(ok=ok, message=msg, error="" if ok else "file_copy_failed")


async def _tool_file_rename(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, msg = await asyncio.to_thread(rename_path, args["path"], args["new_name"], env.pairing.allowed_folders, env.pairing.file_read_only)
    if ok:
        env.activity.record("file_rename", msg, ctx.device_id)
    return ToolResult(ok=ok, message=msg, error="" if ok else "file_rename_failed")


async def _tool_mkdir(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, msg = await asyncio.to_thread(mkdir_path, args.get("path", ""), args["name"], env.pairing.allowed_folders, env.pairing.file_read_only)
    if ok:
        env.activity.record("file_mkdir", msg, ctx.device_id)
    return ToolResult(ok=ok, message=msg, error="" if ok else "mkdir_failed")


async def _tool_file_delete(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, msg = await asyncio.to_thread(delete_path, args["path"], env.pairing.allowed_folders, env.pairing.file_read_only)
    if ok:
        env.activity.record("file_delete", msg, ctx.device_id)
    return ToolResult(ok=ok, message=msg, error="" if ok else "file_delete_failed")


async def _tool_send_file_to_device(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    resp = await env.push_files_to_connected_device(list(args["paths"]))
    ok = bool(resp.get("ok"))
    return ToolResult(ok=ok, data=resp, message=str(resp.get("message") or ("Transfer started" if ok else "Transfer failed")), error="" if ok else "transfer_failed")


async def _tool_clipboard_get(ctx: ToolContext, _args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    text = await asyncio.to_thread(env.get_clipboard_text)
    return ToolResult(ok=True, data={"text": text or ""}, message="Clipboard retrieved")


async def _tool_clipboard_set(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    clipped = str(args["text"])[:32768]
    ok = await asyncio.to_thread(env.set_clipboard_text, clipped)
    return ToolResult(ok=bool(ok), message="Clipboard updated" if ok else "Failed to set clipboard", error="" if ok else "clipboard_failed")


async def _tool_volume_get(ctx: ToolContext, _args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    st = await asyncio.to_thread(env.get_volume_state)
    return ToolResult(ok=bool(st.get("supported", True)), data=st, message="Volume state retrieved")


async def _tool_volume_set(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    st = await asyncio.to_thread(env.set_volume_percent, int(args["percent"]))
    return ToolResult(ok=bool(st.get("supported", True)), data=st, message=f"Volume set to {st.get('percent')}%")


async def _tool_mute(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    muted = args.get("muted")
    st = await asyncio.to_thread(env.set_volume_mute, None if muted is None else bool(muted))
    return ToolResult(ok=bool(st.get("supported", True)), data=st, message=f"Muted={st.get('muted')}")


async def _tool_media_key(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    key = args["key"]
    await env.run_input(env.input_ctrl.press_key, key)
    return ToolResult(ok=True, data={"key": key}, message=f"Pressed media key {key}")


async def _tool_screenshot(ctx: ToolContext, _args: dict[str, Any]) -> ToolResult:
    if ctx.node is not None:
        obs = await ctx.node.observe(want="frame", scope="full")
        if obs.frame_jpeg is None:
            return ToolResult(ok=False, error="capture_unavailable", message="Node frame capture unavailable")
        return ToolResult(
            ok=True,
            data={"seq": obs.seq, "bytes": len(obs.frame_jpeg), "secure_ok": obs.secure_ok},
            message=f"Captured frame seq={obs.seq}",
            untrusted=False,
        )
    env = _require_env(ctx)
    return ToolResult(
        ok=True,
        data={"width": env.capture.width, "height": env.capture.height},
        message=f"Screen geometry {env.capture.width}x{env.capture.height}",
        untrusted=False,
    )


async def _tool_power(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    action = args["action"]
    env.activity.record("power", f"Assistant power action: {action}", ctx.device_id)
    await env.run_input(env.run_power_cmd, action)
    return ToolResult(ok=True, data={"action": action}, message=f"Executed power action: {action}", untrusted=False)


async def _tool_schedule_power(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, msg = env.pc_monitor.schedule_power(
        args["action"],
        int(args.get("delay_seconds", 60)),
        env.run_power_cmd,
        device=ctx.device_id,
    )
    return ToolResult(ok=ok, message=msg, error="" if ok else "schedule_power_failed", untrusted=False)


async def _tool_kill_process(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    ok, msg = await asyncio.to_thread(env.pc_monitor.kill_process, int(args["pid"]), ctx.device_id)
    return ToolResult(ok=ok, message=msg, error="" if ok else "kill_process_failed", untrusted=False)


async def _tool_run_terminal(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    env = _require_env(ctx)
    if sys.platform != "win32":
        return ToolResult(ok=False, error="unsupported_platform", message="Remote shell is only supported on Windows.")
    cmd = str(args["command"]).strip()
    shell = str(args.get("shell", "powershell")).lower()
    env.activity.record("terminal", f"assistant {shell}: {cmd[:120]}", ctx.device_id)
    argv = env.pc_monitor.build_shell_argv(cmd, shell)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        stdout_b, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
    except asyncio.TimeoutError:
        proc.kill()
        return ToolResult(ok=False, error="timeout", message="Command timed out after 15s")
    out = (stdout_b or b"").decode("utf-8", errors="replace").strip()
    return ToolResult(ok=(proc.returncode == 0), data={"exit_code": proc.returncode, "output": out[:3200]}, message=out[:200] or f"Exit {proc.returncode}")


# ---- Android Phone Link / Phone Node tools ----

async def _tool_sms_threads(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from assistant.otp import mask_otp_text

    link = _require_link(ctx)
    limit = int(args.get("limit", 20))
    sent = link.load_sms_threads(limit=limit)
    safe_threads = [
        dict(t, snippet=mask_otp_text(str(t.get("snippet", "")), context_required=False))
        for t in list(link.threads)[:limit]
    ]
    return ToolResult(
        ok=bool(sent or link.threads),
        data={"requested": sent, "threads": safe_threads},
        message=f"Loaded {len(link.threads)} SMS thread(s)",
        error="" if (sent or link.threads) else "phone_disconnected",
    )


async def _tool_sms_thread(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from assistant.otp import mask_otp_text

    link = _require_link(ctx)
    addr = args["address"]
    limit = int(args.get("limit", 30))
    sent = link.load_sms_thread(addr, limit=limit)
    raw_msgs = list(link.messages.get(addr, []))[-limit:]
    msgs = [
        dict(m, body=mask_otp_text(str(m.get("body", "")), context_required=False))
        for m in raw_msgs
    ]
    return ToolResult(
        ok=bool(sent or msgs),
        data={"address": addr, "requested": sent, "messages": msgs},
        message=f"Loaded {len(msgs)} message(s) for {addr}",
        error="" if (sent or msgs) else "phone_disconnected",
    )


def resolve_phone_contact(link: Any, raw_target: str) -> tuple[str, str]:
    """Resolves a friendly contact name like 'Mom' against cached SMS threads/calls/contacts.

    Returns `(resolved_number, display_label)`. If `raw_target` already looks like a phone
    number, returns `(raw_target, raw_target)`.
    """
    raw = (raw_target or "").strip()
    if not raw:
        return "", ""
    # Phone number or short code
    if any(ch.isdigit() for ch in raw) and all(ch.isdigit() or ch in "+- ()*#" for ch in raw):
        return raw, raw
    q = raw.lower()
    candidates: list[tuple[str, str]] = []
    for t in getattr(link, "threads", ()) or ():
        if isinstance(t, dict) and t.get("address"):
            candidates.append((str(t["address"]), str(t.get("name") or "")))
    for c in getattr(link, "calls", ()) or ():
        if isinstance(c, dict) and c.get("number"):
            candidates.append((str(c["number"]), str(c.get("name") or "")))
    for ct in getattr(link, "contacts", ()) or ():
        if isinstance(ct, dict) and ct.get("number"):
            candidates.append((str(ct["number"]), str(ct.get("name") or "")))

    for addr, name in candidates:
        if name.strip().lower() == q:
            return addr, f"{name.strip()} ({addr})"
    for addr, name in candidates:
        if q and q in name.strip().lower():
            return addr, f"{name.strip()} ({addr})"
    return raw, raw


async def _tool_sms_send(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    link = _require_link(ctx)
    resolved_to, label = resolve_phone_contact(link, args["to"])
    ok = link.send_sms(resolved_to, args["body"])
    return ToolResult(
        ok=ok,
        data={"to": resolved_to, "recipient_label": label},
        message=f"SMS queued to {label}" if ok else "Could not send SMS",
        error="" if ok else "sms_send_failed",
    )


async def _tool_call_dial(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    link = _require_link(ctx)
    resolved_num, label = resolve_phone_contact(link, args["number"])
    ok = link.call_action("dial", resolved_num)
    return ToolResult(
        ok=ok,
        data={"number": resolved_num, "recipient_label": label},
        message=f"Dial sent for {label}" if ok else "Could not dial",
        error="" if ok else "call_dial_failed",
    )


async def _tool_call_action(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    link = _require_link(ctx)
    ok = link.call_action(args["action"], args.get("number", ""))
    return ToolResult(ok=ok, data=args, message="Call action sent" if ok else "Call action failed", error="" if ok else "call_action_failed")


async def _tool_photos_recent(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    link = _require_link(ctx)
    limit = int(args.get("limit", 20))
    sent = link.load_photos(limit=limit)
    return ToolResult(
        ok=bool(sent or link.photos),
        data={"requested": sent, "photos": list(link.photos)[:limit]},
        message=f"Loaded {len(link.photos)} recent photo(s)",
        error="" if (sent or link.photos) else "phone_disconnected",
    )


async def _tool_photo_send(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    link = _require_link(ctx)
    ok = link.send_photo_to_pc(int(args["photo_id"]))
    return ToolResult(ok=ok, data={"photo_id": int(args["photo_id"])}, message="Requested photo transfer to PC" if ok else "Photo send failed", error="" if ok else "photo_send_failed")


async def _tool_find_phone(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    link = _require_link(ctx)
    on = bool(args.get("on", True))
    ok = link.find_phone(on=on)
    return ToolResult(ok=ok, data={"on": on}, message=f"Find phone {'started' if on else 'stopped'}" if ok else "Find phone failed", error="" if ok else "find_phone_failed")


async def _tool_set_dnd(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    link = _require_link(ctx)
    on = bool(args["on"])
    ok = link.set_dnd(on=on)
    return ToolResult(ok=ok, data={"on": on}, message=f"Phone DND {'enabled' if on else 'disabled'}" if ok else "Set DND failed", error="" if ok else "set_dnd_failed")


async def _dispatch_android_tool(ctx: ToolContext, tool_name: str, args: dict[str, Any]) -> ToolResult:
    if ctx.android_dispatcher is not None:
        resp = await ctx.android_dispatcher(tool_name, args)
        ok = bool(resp.get("ok", True))
        return ToolResult(
            ok=ok,
            data=resp,
            message=str(resp.get("message") or ("OK" if ok else "Android tool failed")),
            error="" if ok else str(resp.get("error") or "android_tool_failed"),
        )
    return ToolResult(
        ok=False,
        error="android_handler_unavailable",
        message=f"Android handler for {tool_name} is not connected (implemented in Phase 4)",
    )


async def _tool_phone_status(ctx: ToolContext, _args: dict[str, Any]) -> ToolResult:
    link = _require_link(ctx)
    if not link.connected:
        return ToolResult(ok=False, error="phone_disconnected", message="Phone is not connected.")
    st = dict(link.status or {})
    if st.get("battery") is None and hasattr(link, "refresh_status"):
        try:
            link.refresh_status()
            for _ in range(10):
                await asyncio.sleep(0.15)
                if (link.status or {}).get("battery") is not None:
                    st = dict(link.status or {})
                    break
        except Exception:
            pass
    bat = st.get("battery")
    if bat is None:
        return ToolResult(ok=False, error="phone_status_unavailable", message="Phone status not yet reported; open PC Helper on your phone and wait 1 second.")
    chg_txt = " (charging)" if st.get("charging") else " (on battery)"
    summary = f"{st.get('model') or 'Android phone'}: battery {bat}%{chg_txt}, network {st.get('network') or 'unknown'}, DND {'on' if st.get('dnd') else 'off'}."
    return ToolResult(ok=True, data=st, message=summary)


async def _tool_phone_launch_app(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    app_name = str(args.get("target") or args.get("app") or args.get("name") or args.get("package") or "").strip()
    if not app_name:
        return ToolResult(ok=False, error="invalid_args", message="Missing app name.")
    payload = dict(args)
    payload["target"] = app_name
    payload["app"] = app_name
    return await _dispatch_android_tool(ctx, "phone_launch_app", payload)


async def _tool_phone_open_url(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    return await _dispatch_android_tool(ctx, "phone_open_url", args)


async def _tool_phone_set_volume(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    return await _dispatch_android_tool(ctx, "phone_set_volume", args)


async def _tool_phone_notifications_read(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    return await _dispatch_android_tool(ctx, "phone_notifications_read", args)


async def _tool_set_alarm_or_timer(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    return await _dispatch_android_tool(ctx, "set_alarm_or_timer", args)


async def _tool_create_calendar_event(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    return await _dispatch_android_tool(ctx, "create_calendar_event", args)


async def _tool_ui_act(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.node is None:
        return ToolResult(ok=False, error="no_node", message="Target device node is not attached")
    res = await ctx.node.act(
        cmd_id=str(args.get("cmd_id", "ui-1")),
        line=str(args["line"]),
        mode=str(args.get("mode", "dry-run")),
        element=args.get("element"),
        expect_frame_seq=args.get("expect_frame_seq"),
    )
    return ToolResult(
        ok=res.ok,
        data={"observed_via": res.observed_via, "error": res.error, "detail": res.detail},
        message=res.detail or ("OK" if res.ok else (res.error or "Failed")),
        error="" if res.ok else (res.error or "ui_act_failed"),
    )


def build_default_tool_registry() -> ToolRegistry:
    reg = ToolRegistry()
    specs = [
        ToolSpec(
            name="get_stats",
            description="Get Windows PC CPU, RAM, battery, disks, Wi-Fi, and sensor stats.",
            parameters=_schema_obj({"include_sensors": {"type": "boolean"}}),
            permission="system_info",
            risk="R0",
            nodes=("pc",),
            executor=_tool_get_stats,
            wraps="pc_monitor.get_stats",
        ),
        ToolSpec(
            name="list_processes",
            description="List top running Windows processes sorted by RAM usage.",
            parameters=_schema_obj({"limit": {"type": "integer", "minimum": 1, "maximum": 150}}),
            permission="system_info",
            risk="R0",
            nodes=("pc",),
            executor=_tool_list_processes,
            wraps="pc_monitor.list_processes",
        ),
        ToolSpec(
            name="disk_info",
            description="Get free and total storage for mounted drives on the Windows PC.",
            parameters=_schema_obj({}),
            permission="system_info",
            risk="R0",
            nodes=("pc",),
            executor=_tool_disk_info,
            wraps="pc_monitor._disk_list",
        ),
        ToolSpec(
            name="battery",
            description="Get Windows laptop battery percentage, charging status, and health.",
            parameters=_schema_obj({}),
            permission="system_info",
            risk="R0",
            nodes=("pc",),
            executor=_tool_battery,
            wraps="pc_monitor.get_stats",
        ),
        ToolSpec(
            name="list_apps",
            description="List installed applications available to launch on the Windows PC.",
            parameters=_schema_obj({"force": {"type": "boolean"}}),
            permission="input",
            risk="R1",
            nodes=("pc",),
            executor=_tool_list_apps,
            wraps="pc_monitor.list_installed_apps",
        ),
        ToolSpec(
            name="launch_app",
            description="Launch an installed Windows application by name or alias.",
            parameters=_schema_obj({"target": {"type": "string", "minLength": 1}}, required=["target"]),
            permission="input",
            risk="R1",
            nodes=("pc",),
            executor=_tool_launch_app,
            wraps="pc_monitor.launch_app",
        ),
        ToolSpec(
            name="open_url",
            description="Open an http:// or https:// URL in the Windows PC default browser.",
            parameters=_schema_obj({"url": {"type": "string", "pattern": "^https?://"}}, required=["url"]),
            permission="input",
            risk="R1",
            nodes=("pc",),
            executor=_tool_open_url,
            wraps="pc_monitor.open_url_on_pc",
        ),
        ToolSpec(
            name="list_dir",
            description="List files and subdirectories in a directory on the Windows PC.",
            parameters=_schema_obj({
                "path": {"type": "string"},
                "max_entries": {"type": "integer", "minimum": 1, "maximum": 400},
            }),
            permission="files",
            risk="R0",
            nodes=("pc",),
            executor=_tool_list_dir,
            wraps="files.list_directory",
        ),
        ToolSpec(
            name="file_meta",
            description="Get size, type, and modified timestamp for a PC file or folder.",
            parameters=_schema_obj({"path": {"type": "string", "minLength": 1}}, required=["path"]),
            permission="files",
            risk="R0",
            nodes=("pc",),
            executor=_tool_file_meta,
            wraps="files.get_path_meta",
        ),
        ToolSpec(
            name="search_files",
            description="Search for files or folders by name under allowed PC directories.",
            parameters=_schema_obj(
                {
                    "query": {"type": "string", "minLength": 1},
                    "root_path": {"type": "string"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 200},
                },
                required=["query"],
            ),
            permission="files",
            risk="R0",
            nodes=("pc",),
            executor=_tool_search_files,
            wraps="files.search_files",
        ),
        ToolSpec(
            name="file_read_text",
            description="Read the first part of a UTF-8 text file on the Windows PC.",
            parameters=_schema_obj(
                {
                    "path": {"type": "string", "minLength": 1},
                    "max_chars": {"type": "integer", "minimum": 1, "maximum": 3500},
                },
                required=["path"],
            ),
            permission="files",
            risk="R0",
            nodes=("pc",),
            executor=_tool_file_read_text,
            wraps="files.read_text_file",
        ),
        ToolSpec(
            name="file_move",
            description="Move a file or directory on the Windows PC within allowed folders.",
            parameters=_schema_obj(
                {"src": {"type": "string", "minLength": 1}, "dst": {"type": "string", "minLength": 1}},
                required=["src", "dst"],
            ),
            permission="files",
            risk="R1",
            nodes=("pc",),
            executor=_tool_file_move,
            wraps="files.move_path",
        ),
        ToolSpec(
            name="file_copy",
            description="Copy a file or directory on the Windows PC within allowed folders.",
            parameters=_schema_obj(
                {"src": {"type": "string", "minLength": 1}, "dst": {"type": "string", "minLength": 1}},
                required=["src", "dst"],
            ),
            permission="files",
            risk="R1",
            nodes=("pc",),
            executor=_tool_file_copy,
            wraps="files.copy_path",
        ),
        ToolSpec(
            name="file_rename",
            description="Rename a file or directory on the Windows PC.",
            parameters=_schema_obj(
                {"path": {"type": "string", "minLength": 1}, "new_name": {"type": "string", "minLength": 1}},
                required=["path", "new_name"],
            ),
            permission="files",
            risk="R1",
            nodes=("pc",),
            executor=_tool_file_rename,
            wraps="files.rename_path",
        ),
        ToolSpec(
            name="mkdir",
            description="Create a new directory on the Windows PC.",
            parameters=_schema_obj(
                {"path": {"type": "string"}, "name": {"type": "string", "minLength": 1}},
                required=["name"],
            ),
            permission="files",
            risk="R1",
            nodes=("pc",),
            executor=_tool_mkdir,
            wraps="files.mkdir_path",
        ),
        ToolSpec(
            name="file_delete",
            description="Move a file or directory on the Windows PC to the Recycle Bin.",
            parameters=_schema_obj({"path": {"type": "string", "minLength": 1}}, required=["path"]),
            permission="files",
            risk="R2",
            nodes=("pc",),
            executor=_tool_file_delete,
            wraps="files.delete_path",
        ),
        ToolSpec(
            name="send_file_to_device",
            description="Push one or more PC files to the connected paired mobile device.",
            parameters=_schema_obj(
                {"paths": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}},
                required=["paths"],
            ),
            permission="files",
            risk="R1",
            nodes=("pc", "android"),
            executor=_tool_send_file_to_device,
            wraps="_push_files_to_connected_device",
        ),
        ToolSpec(
            name="clipboard_get",
            description="Read the current text contents of the Windows PC clipboard.",
            parameters=_schema_obj({}),
            permission="clipboard",
            risk="R1",
            nodes=("pc",),
            executor=_tool_clipboard_get,
            wraps="win_helpers.get_clipboard_text",
        ),
        ToolSpec(
            name="clipboard_set",
            description="Set the Windows PC clipboard text.",
            parameters=_schema_obj({"text": {"type": "string", "maxLength": 32768}}, required=["text"]),
            permission="clipboard",
            risk="R1",
            nodes=("pc",),
            executor=_tool_clipboard_set,
            wraps="win_helpers.set_clipboard_text",
        ),
        ToolSpec(
            name="volume_get",
            description="Get current Windows PC speaker volume percent and mute state.",
            parameters=_schema_obj({}),
            permission="audio",
            risk="R1",
            nodes=("pc",),
            executor=_tool_volume_get,
            wraps="win_helpers.get_volume_state",
        ),
        ToolSpec(
            name="volume_set",
            description="Set the Windows PC master volume percentage (0-100).",
            parameters=_schema_obj({"percent": {"type": "integer", "minimum": 0, "maximum": 100}}, required=["percent"]),
            permission="audio",
            risk="R1",
            nodes=("pc",),
            executor=_tool_volume_set,
            wraps="win_helpers.set_volume_percent",
        ),
        ToolSpec(
            name="mute",
            description="Mute, unmute, or toggle mute on the Windows PC.",
            parameters=_schema_obj({"muted": {"type": ["boolean", "null"]}}),
            permission="audio",
            risk="R1",
            nodes=("pc",),
            executor=_tool_mute,
            wraps="win_helpers.set_volume_mute",
        ),
        ToolSpec(
            name="media_key",
            description="Press a media playback or volume key on the Windows PC.",
            parameters=_schema_obj(
                {
                    "key": {
                        "type": "string",
                        "enum": ["playpause", "nexttrack", "prevtrack", "volumemute", "volumeup", "volumedown"],
                    }
                },
                required=["key"],
            ),
            permission="audio",
            risk="R1",
            nodes=("pc",),
            executor=_tool_media_key,
            wraps="input_control.InputController.press_key",
        ),
        ToolSpec(
            name="screenshot",
            description="Capture a screenshot or inspect active screen geometry of the target node.",
            parameters=_schema_obj({}),
            permission="view_screen",
            risk="R0",
            nodes=("pc", "android"),
            executor=_tool_screenshot,
            wraps="capture.ScreenCapture",
        ),
        ToolSpec(
            name="power",
            description="Execute a Windows power action (lock, sleep, restart, shutdown).",
            parameters=_schema_obj(
                {"action": {"type": "string", "enum": ["lock", "sleep", "restart", "shutdown"]}},
                required=["action"],
            ),
            permission="power",
            risk="R2",
            nodes=("pc",),
            executor=_tool_power,
            wraps="agent._run_power_cmd",
        ),
        ToolSpec(
            name="schedule_power",
            description="Schedule a delayed Windows power action (lock, sleep, restart, shutdown).",
            parameters=_schema_obj(
                {
                    "action": {"type": "string", "enum": ["lock", "sleep", "restart", "shutdown"]},
                    "delay_seconds": {"type": "integer", "minimum": 5, "maximum": 86400},
                },
                required=["action"],
            ),
            permission="power",
            risk="R2",
            nodes=("pc",),
            executor=_tool_schedule_power,
            wraps="pc_monitor.schedule_power",
        ),
        ToolSpec(
            name="kill_process",
            description="Terminate a running Windows process by PID.",
            parameters=_schema_obj({"pid": {"type": "integer", "minimum": 5}}, required=["pid"]),
            permission="power",
            risk="R2",
            nodes=("pc",),
            executor=_tool_kill_process,
            wraps="pc_monitor.kill_process",
        ),
        ToolSpec(
            name="run_terminal",
            description="Execute a shell command on the Windows PC (off by default, always R3 confirmation).",
            parameters=_schema_obj(
                {
                    "command": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "shell": {"type": "string", "enum": ["powershell", "cmd"]},
                },
                required=["command"],
            ),
            permission="terminal",
            risk="R3",
            nodes=("pc",),
            executor=_tool_run_terminal,
            wraps="agent.exec_command",
            hidden_by_default=True,
        ),
        ToolSpec(
            name="sms_threads",
            description="Read recent SMS conversation threads from the connected Android phone.",
            parameters=_schema_obj({"limit": {"type": "integer", "minimum": 1, "maximum": 100}}),
            permission="system_info",
            risk="R0",
            nodes=("android",),
            executor=_tool_sms_threads,
            wraps="PhoneLinkHub.load_sms_threads",
        ),
        ToolSpec(
            name="sms_thread",
            description="Read messages in a specific SMS conversation thread on the Android phone.",
            parameters=_schema_obj(
                {"address": {"type": "string", "minLength": 1}, "limit": {"type": "integer", "minimum": 1, "maximum": 200}},
                required=["address"],
            ),
            permission="system_info",
            risk="R0",
            nodes=("android",),
            executor=_tool_sms_thread,
            wraps="PhoneLinkHub.load_sms_thread",
        ),
        ToolSpec(
            name="sms_send",
            description="Send an SMS text message through the connected Android phone.",
            parameters=_schema_obj(
                {"to": {"type": "string", "minLength": 1}, "body": {"type": "string", "minLength": 1, "maxLength": 1600}},
                required=["to", "body"],
            ),
            permission="input",
            risk="R2",
            nodes=("android",),
            executor=_tool_sms_send,
            wraps="PhoneLinkHub.send_sms",
        ),
        ToolSpec(
            name="call_dial",
            description="Dial a phone number on the connected Android phone.",
            parameters=_schema_obj({"number": {"type": "string", "minLength": 1}}, required=["number"]),
            permission="input",
            risk="R2",
            nodes=("android",),
            executor=_tool_call_dial,
            wraps="PhoneLinkHub.call_action",
        ),
        ToolSpec(
            name="call_action",
            description="Answer, reject, end, or dial a phone call on the Android phone.",
            parameters=_schema_obj(
                {
                    "action": {"type": "string", "enum": ["answer", "reject", "end", "dial"]},
                    "number": {"type": "string"},
                },
                required=["action"],
            ),
            permission="input",
            risk="R2",
            nodes=("android",),
            executor=_tool_call_action,
            wraps="PhoneLinkHub.call_action",
        ),
        ToolSpec(
            name="photos_recent",
            description="List recent photos on the connected Android phone.",
            parameters=_schema_obj({"limit": {"type": "integer", "minimum": 1, "maximum": 100}}),
            permission="files",
            risk="R1",
            nodes=("android",),
            executor=_tool_photos_recent,
            wraps="PhoneLinkHub.load_photos",
        ),
        ToolSpec(
            name="photo_send",
            description="Send a photo from the Android phone to the PC Downloads folder.",
            parameters=_schema_obj({"photo_id": {"type": "integer", "minimum": 0}}, required=["photo_id"]),
            permission="files",
            risk="R1",
            nodes=("android",),
            executor=_tool_photo_send,
            wraps="PhoneLinkHub.send_photo_to_pc",
        ),
        ToolSpec(
            name="find_phone",
            description="Ring or stop ringing the connected Android phone at full volume.",
            parameters=_schema_obj({"on": {"type": "boolean"}}),
            permission="input",
            risk="R1",
            nodes=("android",),
            executor=_tool_find_phone,
            wraps="PhoneLinkHub.find_phone",
        ),
        ToolSpec(
            name="set_dnd",
            description="Enable or disable Do Not Disturb on the Android phone.",
            parameters=_schema_obj({"on": {"type": "boolean"}}, required=["on"]),
            permission="input",
            risk="R1",
            nodes=("android",),
            executor=_tool_set_dnd,
            wraps="PhoneLinkHub.set_dnd",
        ),
        ToolSpec(
            name="phone_status",
            description="Get connected Android phone battery percentage, charging status, network, ringer, and DND state.",
            parameters=_schema_obj({}),
            permission="system_info",
            risk="R0",
            nodes=("pc", "android"),
            executor=_tool_phone_status,
            wraps="PhoneLinkHub.refresh_status",
        ),
        ToolSpec(
            name="phone_launch_app",
            description="Launch an app on the Android phone by name or package.",
            parameters=_schema_obj({"target": {"type": "string", "minLength": 1}}, required=["target"]),
            permission="input",
            risk="R1",
            nodes=("android",),
            executor=_tool_phone_launch_app,
            wraps="android.phone_launch_app",
        ),
        ToolSpec(
            name="phone_open_url",
            description="Open an http:// or https:// URL on the Android phone.",
            parameters=_schema_obj({"url": {"type": "string", "pattern": "^https?://"}}, required=["url"]),
            permission="input",
            risk="R1",
            nodes=("android",),
            executor=_tool_phone_open_url,
            wraps="android.phone_open_url",
        ),
        ToolSpec(
            name="phone_set_volume",
            description="Set or adjust media/ring volume on the Android phone.",
            parameters=_schema_obj(
                {
                    "percent": {"type": "integer", "minimum": 0, "maximum": 100},
                    "stream": {"type": "string", "enum": ["media", "ring", "alarm"]},
                },
                required=["percent"],
            ),
            permission="input",
            risk="R1",
            nodes=("android",),
            executor=_tool_phone_set_volume,
            wraps="android.phone_set_volume",
        ),
        ToolSpec(
            name="phone_notifications_read",
            description="Read active Android notifications via the opt-in notification listener.",
            parameters=_schema_obj({"limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
            permission="system_info",
            risk="R0",
            nodes=("android",),
            executor=_tool_phone_notifications_read,
            wraps="android.phone_notifications_read",
        ),
        ToolSpec(
            name="set_alarm_or_timer",
            description="Set an alarm or countdown timer on the Android phone.",
            parameters=_schema_obj(
                {
                    "kind": {"type": "string", "enum": ["alarm", "timer"]},
                    "hour": {"type": "integer", "minimum": 0, "maximum": 23},
                    "minute": {"type": "integer", "minimum": 0, "maximum": 59},
                    "seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
                    "label": {"type": "string", "maxLength": 120},
                },
                required=["kind"],
            ),
            permission="input",
            risk="R1",
            nodes=("android",),
            executor=_tool_set_alarm_or_timer,
            wraps="android.set_alarm_or_timer",
        ),
        ToolSpec(
            name="create_calendar_event",
            description="Open a pre-filled calendar event intent on the Android phone.",
            parameters=_schema_obj(
                {
                    "title": {"type": "string", "minLength": 1, "maxLength": 200},
                    "start_epoch_ms": {"type": "integer", "minimum": 0},
                    "end_epoch_ms": {"type": "integer", "minimum": 0},
                    "location": {"type": "string", "maxLength": 200},
                },
                required=["title"],
            ),
            permission="input",
            risk="R1",
            nodes=("android",),
            executor=_tool_create_calendar_event,
            wraps="android.create_calendar_event",
        ),
        ToolSpec(
            name="ui_act",
            description="Execute a GUI accessibility or coordinate command line on a node (tiers 3 and 4).",
            parameters=_schema_obj(
                {
                    "cmd_id": {"type": "string", "minLength": 1},
                    "line": {"type": "string", "minLength": 1, "maxLength": 2200},
                    "mode": {"type": "string", "enum": ["dry-run", "background", "drive", "guide"]},
                    "element": {"type": ["object", "null"]},
                    "expect_frame_seq": {"type": ["integer", "null"], "minimum": 0},
                },
                required=["line"],
            ),
            permission="input",
            risk="R1",
            nodes=("pc", "android"),
            executor=_tool_ui_act,
            wraps="assistant.nodes.BaseNode.act",
            risk_decided_by_gate=True,
        ),
        ToolSpec(
            name="app_list",
            description="List registered PC application adapters, capabilities, and discovered installed apps.",
            parameters=_schema_obj({"include_installed": {"type": "boolean"}}),
            permission="system_info",
            risk="R0",
            nodes=("pc",),
            executor=_tool_app_list,
            wraps="assistant.pc.adapters.build_default_adapter_registry",
        ),
        ToolSpec(
            name="app_action",
            description=(
                "Run a structured app adapter action (notepad, file_explorer, windows_settings, vscode, browser). "
                "Tries L1 native/CLI/URI -> L2 UIA -> L3 vision fallback and logs the serving layer."
            ),
            parameters=_schema_obj(
                {
                    "app": {"type": "string", "minLength": 1, "maxLength": 64},
                    "action": {"type": "string", "minLength": 1, "maxLength": 64},
                    "params": {"type": "object"},
                },
                required=["app", "action"],
            ),
            permission="input",
            risk="R1",
            nodes=("pc",),
            executor=_tool_app_action,
            wraps="assistant.pc.adapters.AppAdapterRegistry",
            risk_decided_by_gate=True,
            idempotent=False,
        ),
    ]
    for s in specs:
        reg.register(s)
    return reg


_DEFAULT_ADAPTER_REGISTRY: Any = None


def _get_adapter_registry(ctx: ToolContext) -> Any:
    global _DEFAULT_ADAPTER_REGISTRY
    if ctx.adapter_registry is not None:
        return ctx.adapter_registry
    if _DEFAULT_ADAPTER_REGISTRY is None:
        from assistant.pc.adapters import build_default_adapter_registry

        _DEFAULT_ADAPTER_REGISTRY = build_default_adapter_registry()
    return _DEFAULT_ADAPTER_REGISTRY


async def _tool_app_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if not ctx.master_enabled:
        return ToolResult(ok=False, error="assistant_disabled", message="Assistant master switch is OFF.", untrusted=False)
    areg = _get_adapter_registry(ctx)
    adapters = [
        {
            "id": a.adapter_id,
            "name": a.display_name,
            "actions": [
                {"name": c.name, "risk": c.risk, "layers": list(c.layers), "description": c.description}
                for c in a.capabilities()
            ],
        }
        for a in areg.list_adapters()
    ]
    installed: list[dict[str, str]] = []
    if bool(args.get("include_installed", False)):
        try:
            installed = [
                {"name": d.name, "path": d.path, "source": d.source}
                for d in areg.discover_installed()[:40]
            ]
        except Exception:
            installed = []
    return ToolResult(
        ok=True,
        data={"adapters": adapters, "installed": installed},
        message=f"{len(adapters)} app adapters ready",
    )


async def _tool_app_action(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if not ctx.master_enabled:
        return ToolResult(ok=False, error="assistant_disabled", message="Assistant master switch is OFF.", untrusted=False)
    app_id = str(args.get("app") or "").strip().lower()
    action = str(args.get("action") or "").strip().lower()
    params = dict(args.get("params") or {})
    areg = _get_adapter_registry(ctx)
    adapter = areg.get(app_id)
    if adapter is None:
        return ToolResult(ok=False, error="unknown_adapter", message=f"No adapter registered for {app_id!r}", untrusted=False)

    if ctx.dry_run:
        return ToolResult(
            ok=True,
            data={"dry_run": True, "app": app_id, "action": action, "params": params},
            message=f"Dry-run: would run {app_id}.{action} (no action performed).",
            untrusted=False,
        )

    # Idempotent typing guard for Notepad when reading/writing live buffers
    if app_id == "notepad" and action == "write_text" and not params.get("path") and ctx.node is not None:
        read_fn = getattr(ctx.node, "read_focused_text", None)
        if callable(read_fn):
            from assistant.pc.typing_guard import plan_idempotent_type

            existing = str(read_fn() or "")
            desired = str(params.get("text") or "")
            intent = str(params.get("intent") or "append")
            plan = plan_idempotent_type(
                existing_text=existing,
                desired_text=desired,
                intent=intent if intent in ("new_tab", "append", "replace") else "append",
                is_retry=bool(params.get("is_retry", False)),
            )
            if not plan.should_type:
                return ToolResult(
                    ok=True,
                    data={"layer": "L2", "verified": True, "skipped_duplicate": True, "reason": plan.reason},
                    message=f"Text already present in Notepad ({plan.reason}); skipped duplicate typing.",
                )

    res = await asyncio.to_thread(
        adapter.execute,
        action,
        params,
        enabled_layers=tuple(n for n,k in (("L1","_allow_l1"),("L2","_allow_l2"),("L3","_allow_l3")) if bool(params.pop(k, True))) or ("L1","L2","L3"),
        master_switch_on=ctx.master_enabled,
        confirm_granted=True,
    )
    return ToolResult(
        ok=bool(res.ok),
        data={
            "adapter": res.adapter_id,
            "action": res.action,
            "layer": str(getattr(res, "layer_used", "") or ""),
            "verified": res.verified,
            "verify_detail": getattr(res, "detail", ""),
            "attempts": [str(x) for x in getattr(res, "attempted_layers", ())],
            "raw": res.data,
        },
        message=f"[{getattr(res, 'layer_used', '')}] {res.adapter_id}.{res.action}: {res.detail} (verified={res.verified})",
        error="" if res.ok else (res.detail or "adapter_failed"),
    )
