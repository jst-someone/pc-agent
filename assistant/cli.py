"""Fused Freefall + DeskDive CLI entrypoint: `python -m assistant.cli <run|doctor|mcp|replay>`."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from assistant.config import load_config
from assistant.doctor import run_doctor
from assistant.hub import AssistantHub
from assistant.mcp_server import FreefallMCPServer, format_mcp_client_config, serve_loopback_http, serve_stdio
from assistant.nodes import FakeNode
from assistant.providers.router import RouterProvider


async def _cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.provider:
        cfg.freefall.provider = args.provider
    if args.decider:
        cfg.freefall.decider = args.decider
    provider = RouterProvider(cfg, provider_spec=cfg.freefall.provider, decider_spec=cfg.freefall.decider)
    hub = AssistantHub(config=cfg, provider=provider)
    hub.set_master_switch(True, None, persist=False)
    hub.register_node(FakeNode(device_id="pc-local", platform="windows"), aliases=("pc", "laptop"))
    sess, _ = await hub.create_session(client="pc_ui", device_id="cli", platform="windows", capabilities=(), mode=args.mode, scope="private", is_remote=False)
    res = await hub._handle_task_start(sess, {"text": args.text, "origin": "text", "target": "pc", "mode": args.mode, "lang": "auto"})
    for rec in hub._tasks.values():
        if rec.asyncio_task is not None:
            await rec.asyncio_task
    print(json.dumps({"ok": res.get("type") != "ai.error", "mode": args.mode, "provider": provider.active_provider_label, "tasks": [{"state": r.state, "summary": r.summary, "steps": r.steps} for r in hub._tasks.values()]}, indent=2))
    return 0


async def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.provider:
        cfg.freefall.provider = args.provider
    prov = RouterProvider(cfg)
    rep = await run_doctor(cfg, provider=prov, pick=args.pick)
    if args.json:
        print(json.dumps({"ok": getattr(rep, "ok", True), "provider": prov.active_provider_label, "report": rep.format_text()}, indent=2))
    else:
        print(rep.format_text())
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    runs_dir = Path(args.runs_dir)
    if not runs_dir.exists():
        print(f"No runs directory found at {runs_dir}")
        return 0
    files = sorted(runs_dir.glob("*.jsonl"))
    rows = []
    for fp in files[-3:]:
        for ln in fp.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    rows.append(json.loads(ln))
                except Exception:
                    pass
    print(f"Loaded {len(rows)} run records from {len(files)} file(s).")
    for r in rows[-10:]:
        print(f"  {r.get('task_id')} [{r.get('tier')}] first={r.get('first_action_ms')}ms total={r.get('total_ms')}ms inf={r.get('inference_ms')}ms")
    return 0


async def _cmd_mcp(args: argparse.Namespace) -> int:
    if args.print_config:
        print(json.dumps(format_mcp_client_config(cwd=str(Path.cwd())), indent=2))
        return 0
    cfg = load_config()
    if args.provider:
        cfg.freefall.provider = args.provider
    hub = AssistantHub(config=cfg, provider=RouterProvider(cfg))
    hub.set_master_switch(True, None, persist=False)
    hub.register_node(FakeNode(device_id="pc-local", platform="windows"), aliases=("pc",))
    srv = FreefallMCPServer(hub, default_mode=args.mode)
    if args.http:
        serve_loopback_http(srv, asyncio.get_running_loop(), port=args.port)
        print(f"Freefall MCP listening on http://127.0.0.1:{args.port}/mcp", flush=True)
        await asyncio.Event().wait()
        return 0
    await serve_stdio(srv)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="assistant.cli", description="PC Helper Freefall+DeskDive Assistant CLI")
    sub = p.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run", help="Run a one-shot task (e.g. --provider fake:demo --decider local)")
    p_run.add_argument("--text", required=True)
    p_run.add_argument("--provider", default="")
    p_run.add_argument("--decider", default="local")
    p_run.add_argument("--mode", default="dry-run", choices=("dry-run", "background", "drive", "guide"))

    p_doc = sub.add_parser("doctor", help="Check provider keys, permissions, and health")
    p_doc.add_argument("--provider", default="")
    p_doc.add_argument("--pick", action="store_true")
    p_doc.add_argument("--json", action="store_true")

    p_mcp = sub.add_parser("mcp", help="Start Freefall 9-tool MCP server (or --print-config)")
    p_mcp.add_argument("--provider", default="")
    p_mcp.add_argument("--mode", default="dry-run", choices=("dry-run", "background", "drive", "guide"))
    p_mcp.add_argument("--http", action="store_true")
    p_mcp.add_argument("--port", type=int, default=8766)
    p_mcp.add_argument("--print-config", action="store_true")

    p_rep = sub.add_parser("replay", help="Print Six-Clocks latency table from runs/*.jsonl")
    p_rep.add_argument("--runs-dir", default="runs")

    ns = p.parse_args(argv)
    if ns.cmd == "run":
        return asyncio.run(_cmd_run(ns))
    if ns.cmd == "doctor":
        return asyncio.run(_cmd_doctor(ns))
    if ns.cmd == "mcp":
        return asyncio.run(_cmd_mcp(ns))
    if ns.cmd == "replay":
        return _cmd_replay(ns)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
