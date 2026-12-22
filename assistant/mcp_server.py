"""Freefall 9-tool + DeskDive physical-only MCP server (stdio & loopback HTTP)."""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
import threading
from typing import Any

from assistant.commands import parse_command_lines
from assistant.hub import ALL_MODES, AssistantHub
from assistant.providers.dexter import DexterPointerClient

MCP_TOOLS: list[dict[str, Any]] = [
    {"name": "freefall_observe", "description": "Return screen state, snapshot refs, active mode, provider, and tasks.", "inputSchema": {"type": "object", "properties": {"target": {"type": "string"}}}},
    {"name": "freefall_run_task", "description": "Start an asynchronous assistant task routed through SafetyGate.", "inputSchema": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}, "mode": {"type": "string", "enum": list(ALL_MODES)}, "target": {"type": "string"}}}},
    {"name": "freefall_task_status", "description": "Poll the status and step log of a task by task_id.", "inputSchema": {"type": "object", "required": ["task_id"], "properties": {"task_id": {"type": "string"}}}},
    {"name": "freefall_tasks", "description": "List all recent and active assistant tasks.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "freefall_act", "description": "Validate/execute Freefall command lines through SafetyGate (cannot bypass physical confirm).", "inputSchema": {"type": "object", "required": ["lines"], "properties": {"lines": {"type": "array", "items": {"type": "string"}}, "mode": {"type": "string", "enum": list(ALL_MODES)}}}},
    {"name": "freefall_decide", "description": "Query the fast decision model with typed risk/completion questions.", "inputSchema": {"type": "object", "required": ["prompt"], "properties": {"prompt": {"type": "string"}, "context": {"type": "object"}}}},
    {"name": "freefall_point", "description": "Delegate a semantic pointer grounding request to the optional Dexter-1 VLA lane.", "inputSchema": {"type": "object", "required": ["instruction"], "properties": {"instruction": {"type": "string"}}}},
    {"name": "freefall_stop", "description": "Immediately halt the active planner and cancel pending commands.", "inputSchema": {"type": "object", "properties": {"reason": {"type": "string"}}}},
    {"name": "freefall_set_mode", "description": "Switch execution mode between dry-run, background, drive, and guide while idle.", "inputSchema": {"type": "object", "required": ["mode"], "properties": {"mode": {"type": "string", "enum": list(ALL_MODES)}}}},
]


def format_mcp_client_config(python_exe: str | None = None, cwd: str | None = None) -> dict[str, Any]:
    """DeskDive-style `mcp --print-config` snippet for Claude Code, Codex, Cursor, and OpenCode."""
    exe = python_exe or sys.executable
    entry: dict[str, Any] = {
        "command": exe,
        "args": ["-m", "assistant.cli", "mcp", "--mode", "background"],
    }
    if cwd:
        entry["cwd"] = cwd
    return {"mcpServers": {"pc-helper-freefall": entry}}


class FreefallMCPServer:
    """JSON-RPC 2.0 MCP handler with DeskDive unbypassable physical-only confirmation invariant."""

    def __init__(self, hub: AssistantHub, *, default_mode: str = "dry-run") -> None:
        self.hub = hub
        self.mode = default_mode if default_mode in ALL_MODES else "dry-run"
        self._session_id: str | None = None

    async def _ensure_session(self):
        if self._session_id and self._session_id in self.hub._sessions:
            sess = self.hub._sessions[self._session_id]
            sess.mode = self.mode
            return sess

        async def _sink(_env: dict[str, Any]) -> None:
            return None

        sess, _ = await self.hub.create_session(
            client="pc_ui",
            device_id="mcp_client",
            platform="windows",
            capabilities=(),
            mode=self.mode,
            scope="private",
            is_remote=False,
            send_fn=_sink,
        )
        self._session_id = sess.session_id
        return sess

    async def call_tool(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        a = dict(args or {})
        if name == "freefall_observe":
            snap = getattr(self.hub.brain, "snapshot_refs", None)
            cur_snap = snap.current if snap is not None else None
            return {
                "ok": True,
                "mode": self.mode,
                "master_enabled": self.hub.is_master_enabled(),
                "snapshot_id": cur_snap.snapshot_id if cur_snap else None,
                "freefall": self.hub.get_freefall_settings(),
                "tasks": [{"task_id": tid, "state": r.state, "title": r.title, "summary": r.summary} for tid, r in list(self.hub._tasks.items())[-10:]],
                "six_clocks": self.hub.metrics.format_six_clocks_table(),
            }
        if name == "freefall_tasks":
            return {"ok": True, "tasks": [{"task_id": tid, "state": r.state, "title": r.title, "summary": r.summary, "steps": list(r.steps)} for tid, r in self.hub._tasks.items()]}
        if name == "freefall_task_status":
            tid = str(a.get("task_id") or "")
            rec = self.hub._tasks.get(tid)
            if rec is None:
                return {"ok": False, "error": "task_not_found", "task_id": tid}
            return {"ok": True, "task_id": tid, "state": rec.state, "title": rec.title, "summary": rec.summary, "steps": list(rec.steps)}
        if name == "freefall_set_mode":
            new_mode = str(a.get("mode") or "").strip().lower()
            if new_mode not in ALL_MODES:
                return {"ok": False, "error": "invalid_mode", "allowed": list(ALL_MODES)}
            if any(r.state in ("planning", "running", "waiting_confirm") for r in self.hub._tasks.values()):
                return {"ok": False, "error": "busy", "message": "Cannot switch mode while a task is running."}
            self.mode = new_mode
            return {"ok": True, "mode": self.mode}
        if name == "freefall_stop":
            await self.hub.stop_all(reason=str(a.get("reason") or "mcp_stop"))
            return {"ok": True, "stopped": True}
        if name == "freefall_decide":
            res = await self.hub.provider.decide(prompt=str(a.get("prompt") or "").strip(), context=a.get("context") if isinstance(a.get("context"), dict) else {})
            return {"ok": True, "is_for_me": res.is_for_me, "risk": res.risk, "step_done": res.step_done, "plan_stale": res.plan_stale, "reason": res.reason}
        if name == "freefall_point":
            instruction = str(a.get("instruction") or "").strip()
            dex_url = getattr(getattr(self.hub.config, "freefall", None), "dexter_url", "")
            if not dex_url:
                return {"ok": False, "error": "dexter_not_configured", "message": "Set freefall.dexter_url to enable pointer lane."}
            pc_node = self.hub._first_node_of_platform("windows")
            if pc_node is None:
                return {"ok": False, "error": "no_pc_node"}
            obs = await pc_node.observe(want="frame", scope="private")
            if not obs.frame_jpeg:
                return {"ok": False, "error": "no_frame_available"}
            pt = await DexterPointerClient(dex_url).point(instruction, obs.frame_jpeg)
            return {"ok": pt.ok, "x": pt.x, "y": pt.y, "confidence": pt.confidence, "reason": pt.reason}
        if name == "freefall_act":
            raw_lines = a.get("lines") or []
            if isinstance(raw_lines, str):
                raw_lines = [raw_lines]
            use_mode = str(a.get("mode") or self.mode).strip().lower()
            if use_mode not in ALL_MODES:
                use_mode = "dry-run"
            try:
                parsed = parse_command_lines(raw_lines, platform="windows", mode=use_mode)
            except Exception as exc:
                return {"ok": False, "error": "bad_command", "message": str(exc)}
            verdicts = []
            for pcmd in parsed:
                v = await self.hub.gate.evaluate_command(pcmd, node_platform="windows", foreground_app="", node_locked=False, secure_desktop=False, provider=self.hub.provider)
                verdicts.append({"line": pcmd.raw, "decision": v.decision, "risk": v.risk, "rule": v.rule, "reason": v.reason})
                if v.decision in ("deny", "confirm"):
                    return {
                        "ok": False,
                        "error": f"gate_{v.decision}",
                        "message": f"Physical-only gate: MCP cannot bypass {v.decision} ({v.reason}).",
                        "verdicts": verdicts,
                    }
            return {"ok": True, "mode": use_mode, "validated": verdicts}
        if name == "freefall_run_task":
            text = str(a.get("text") or "").strip()
            if not text:
                return {"ok": False, "error": "empty_text"}
            use_mode = str(a.get("mode") or self.mode).strip().lower()
            if use_mode not in ALL_MODES:
                use_mode = self.mode
            sess = await self._ensure_session()
            env = await self.hub._handle_task_start(sess, {"text": text, "origin": "text", "target": str(a.get("target") or "pc"), "mode": use_mode, "lang": "auto"})
            return {"ok": env.get("type") != "ai.error", "response": env}
        return {"ok": False, "error": "unknown_tool", "name": name}

    async def handle_rpc(self, msg: dict[str, Any]) -> dict[str, Any]:
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": "2024-11-05", "serverInfo": {"name": "pc-helper-freefall-mcp", "version": "1.1.0"}, "capabilities": {"tools": {}}}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}
        if method == "tools/call":
            res = await self.call_tool(str(params.get("name") or ""), params.get("arguments") if isinstance(params.get("arguments"), dict) else {})
            return {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "isError": not bool(res.get("ok", True))}}
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method: {method}"}}


async def serve_stdio(server: FreefallMCPServer) -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)
    while True:
        raw = await reader.readline()
        if not raw:
            break
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = await server.handle_rpc(req)
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def serve_loopback_http(server: FreefallMCPServer, loop: asyncio.AbstractEventLoop, *, port: int = 8766, token: str | None = None) -> ThreadingHTTPServer:
    auth_token = (token if token is not None else os.environ.get("FREEFALL_MCP_TOKEN", "")).strip()
    if not auth_token:
        raise RuntimeError("Set FREEFALL_MCP_TOKEN before starting HTTP MCP server (loopback auth required).")

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def do_POST(self) -> None:
            if self.path != "/mcp":
                self.send_response(404)
                self.end_headers()
                return
            if (self.headers.get("Authorization") or "").strip() != f"Bearer {auth_token}":
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"error":"unauthorized"}')
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                req = json.loads(self.rfile.read(min(length, 1024 * 1024)).decode("utf-8"))
            except Exception:
                self.send_response(400)
                self.end_headers()
                return
            resp = asyncio.run_coroutine_threadsafe(server.handle_rpc(req), loop).result(timeout=30.0)
            out = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    httpd = ThreadingHTTPServer(("127.0.0.1", int(port)), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True, name="freefall-mcp-http").start()
    return httpd
