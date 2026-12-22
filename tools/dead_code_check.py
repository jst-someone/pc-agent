"""AST-based wiring checker enforcing docs/WIRING_MANIFEST.md.

Verifies every manifest symbol has at least one non-test caller outside its
own defining file. Fails with exit code 1 if any symbol is unwired.

Usage:
    python tools/dead_code_check.py --part A
    python tools/dead_code_check.py --part all
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "docs" / "WIRING_MANIFEST.md"
ANDROID_MAIN = ROOT.parent.parent / "android-controller-app-fixed" / "android-app" / "app" / "src" / "main" / "java"

_ENTRY_RE = re.compile(r"^- `(pc|android):([A-Za-z0-9_]+)` \| `([^`]+)` \| (.+)$")


def parse_manifest(path: Path, part: str = "A") -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    current_part = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## Part A"):
            current_part = "A"
            continue
        if line.startswith("## Part B"):
            current_part = "B"
            continue
        m = _ENTRY_RE.match(line.strip())
        if not m:
            continue
        if part.upper() == "A" and current_part != "A":
            continue
        platform, symbol, def_rel, _desc = m.groups()
        entries.append((platform, symbol, def_rel.replace("\\", "/")))
    return entries


def _collect_pc_refs() -> dict[str, set[str]]:
    """Maps identifier -> set of relative file paths referencing it (AST-based)."""
    refs: dict[str, set[str]] = {}
    py_files: list[Path] = []
    agent_py = ROOT / "agent.py"
    if agent_py.exists():
        py_files.append(agent_py)
    for folder in ("assistant", "ui"):
        base = ROOT / folder
        if base.exists():
            py_files.extend(sorted(base.rglob("*.py")))
    for pf in py_files:
        rel = pf.relative_to(ROOT).as_posix()
        try:
            tree = ast.parse(pf.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError:
            continue
        seen_here: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                seen_here.add(node.id)
            elif isinstance(node, ast.Attribute):
                seen_here.add(node.attr)
            elif isinstance(node, ast.alias):
                seen_here.add((node.name or "").split(".")[-1])
        for sym in seen_here:
            refs.setdefault(sym, set()).add(rel)
    return refs


def _collect_android_refs() -> dict[str, set[str]]:
    refs: dict[str, set[str]] = {}
    if not ANDROID_MAIN.exists():
        return refs
    ident_re = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")
    for kf in sorted(ANDROID_MAIN.rglob("*.kt")):
        rel = kf.relative_to(ANDROID_MAIN.parents[3]).as_posix()
        text = kf.read_text(encoding="utf-8", errors="replace")
        # Strip line comments and block comments crudely so comments don't count as callers
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        text = re.sub(r"//.*", "", text)
        for tok in set(ident_re.findall(text)):
            refs.setdefault(tok, set()).add(rel)
    return refs


def check_wiring(part: str = "A", *, verbose: bool = True) -> tuple[bool, list[str]]:
    entries = parse_manifest(MANIFEST_PATH, part=part)
    pc_refs = _collect_pc_refs()
    android_refs = _collect_android_refs() if part.lower() == "all" else {}

    missing: list[str] = []
    for platform, symbol, def_rel in entries:
        table = pc_refs if platform == "pc" else android_refs
        # Exclude the symbol's own defining file (and package __init__ re-exports for adapters check!)
        callers = {r for r in table.get(symbol, set()) if r != def_rel}
        if platform == "pc" and def_rel.startswith("assistant/pc/adapters/"):
            # Adapter classes must be registered inside adapters/__init__.py AND build_default_adapter_registry
            # must be called outside assistant/pc/adapters/.
            if symbol != "build_default_adapter_registry":
                if "assistant/pc/adapters/__init__.py" not in callers:
                    callers.clear()
        elif platform == "pc" and def_rel.startswith("assistant/pc/"):
            # Ignore pure __init__.py re-exports unless a real module uses it
            callers = {r for r in callers if not r.endswith("/__init__.py")}
        if symbol == "cursor_speed":
            # Config field must be referenced inside a real execution module (not only snapshot/config)
            callers = {r for r in callers if r != "assistant/config.py"}
        if not callers:
            missing.append(f"{platform}:{symbol} (defined in {def_rel})")
            if verbose:
                print(f"[MISSING] {platform}:{symbol} (defined in {def_rel})")
        elif verbose:
            sample = ", ".join(sorted(callers)[:3])
            print(f"[OK]      {platform}:{symbol} <- {sample}")
    return (len(missing) == 0), missing


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Enforce docs/WIRING_MANIFEST.md non-test callers.")
    ap.add_argument("--part", choices=("A", "all"), default="A")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    ok, missing = check_wiring(part=args.part, verbose=not args.quiet)
    if not ok:
        print(f"\ndead_code_check FAILED: {len(missing)} unwired symbol(s).")
        return 1
    print(f"\ndead_code_check PASSED (part={args.part}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
