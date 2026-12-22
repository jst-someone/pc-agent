"""Phase 10.2 & 10.3: Planner `annotate(...)` tool, tagged cursor move, and 'where is X' resolver."""
from __future__ import annotations

import re
from typing import Any, Sequence

from assistant.pc.kill_switch import AGENT_INJECTED_TAG
from assistant.pc.locator import ElementLocator, ElementQuery, LocatedTarget
from assistant.pc.observation import Observation
from assistant.pc.overlay import AssistantOverlayBase

_WHERE_IS_RE = re.compile(
    r"(?i)^\s*(?:show\s+me\s+where(?:\s+to|\s+is)?|where\s+is|point\s+(?:to|at)|highlight)\s+(?:the\s+)?(.+?)(?:\s+button|\s+control|\s+option|\s+menu)?\s*\??\s*$"
)


def parse_where_is_intent(text: str) -> str | None:
    """Extracts the target phrase from 'where is X' / 'show me where to ...' queries."""
    m = _WHERE_IS_RE.match((text or "").strip())
    if not m:
        return None
    target = m.group(1).strip(" .?!\"'")
    return target or None


def resolve_where_is_target(obs: Observation, target_query: str) -> LocatedTarget:
    """Locates the requested control using UIA first, then OCR, never over password fields."""
    locator = ElementLocator()
    return locator.locate(obs, ElementQuery(name=target_query, ocr_text=target_query))


def make_tagged_cursor_event(x: int, y: int) -> dict[str, int]:
    """Returns a simulated/SendInput payload tagged so TakeoverFilter ignores agent moves."""
    return {
        "msg": 0x0200,  # WM_MOUSEMOVE
        "x": int(x),
        "y": int(y),
        "injected": 1,
        "extra_info": AGENT_INJECTED_TAG,
    }


def annotate(
    overlay: AssistantOverlayBase,
    kind: str,
    *,
    x: int = 0,
    y: int = 0,
    x2: int = 0,
    y2: int = 0,
    w: int = 0,
    h: int = 0,
    radius: int = 24,
    number: int = 1,
    points: Sequence[tuple[int, int]] = (),
    label: str = "",
    color: str = "#38BDF8",
    mode: str = "guide",
) -> dict[str, Any]:
    """Planner `annotate(...)` helper for guide/dry-run modes."""
    if mode not in ("guide", "dry-run"):
        return {"ok": False, "error": "annotate_requires_guide_mode"}
    k = (kind or "").strip().lower()
    if k == "point":
        overlay.point(x, y, label)
    elif k == "circle":
        overlay.circle(x, y, radius, label)
    elif k == "arrow":
        overlay.arrow(x, y, x2, y2, label)
    elif k == "highlight":
        overlay.highlight(x, y, w, h, label)
    elif k == "underline":
        overlay.underline(x, y, w, label)
    elif k == "text_bubble":
        overlay.text_bubble(x, y, label, color=color)
    elif k == "badge":
        overlay.badge(x, y, number, label)
    elif k == "path":
        overlay.path(points, label)
    elif k == "cursor":
        overlay.cursor(x, y, label)
    elif k == "clear":
        overlay.clear()
    else:
        return {"ok": False, "error": f"unknown_annotation_kind:{k}"}
    return {"ok": True, "kind": k, "label": label}


def highlight_target_for_query(
    overlay: AssistantOverlayBase,
    obs: Observation,
    query_text: str,
    *,
    mode: str = "guide",
) -> dict[str, Any]:
    """Resolves a 'show me where ...' query and draws a highlight rectangle on the overlay."""
    phrase = parse_where_is_intent(query_text) or query_text.strip()
    located = resolve_where_is_target(obs, phrase)
    if not located.found or located.rect is None:
        return {"ok": False, "found": False, "query": phrase, "detail": located.detail}
    l, t, r, b = located.rect
    annotate(
        overlay,
        "highlight",
        x=l,
        y=t,
        w=max(6, r - l),
        h=max(6, b - t),
        label=located.label or phrase,
        mode=mode,
    )
    return {
        "ok": True,
        "found": True,
        "query": phrase,
        "strategy": located.strategy,
        "rect": (l, t, r, b),
        "label": located.label,
    }
