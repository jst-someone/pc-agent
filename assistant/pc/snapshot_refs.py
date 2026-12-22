"""Snapshot-pinned element refs (`vercel-labs/agent-desktop`) + Pre-action human staleness guard (`OpenDive`).

Prevents clicking the wrong button after UI shifts or user window switches:
- Every observation mints a short snapshot_id (`s<hex6>`) and pins refs as `@s<hex6>:e<n>` to the foreground app.
- Resolving a ref from an outdated snapshot or mismatched app raises `StaleRefError("STALE_REF")`.
- `HumanActivityGuard` rejects planned actions if the human moved the mouse, typed, or switched apps
  after the model started planning (`PLAN_STALE_HUMAN_ACTIVITY`).
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Any
import uuid

_SCOPED_REF_RE = re.compile(r"^@(s[0-9a-f]{6,12}):e(\d+)$", re.IGNORECASE)


class StaleRefError(ValueError):
    def __init__(self, message: str, *, code: str = "STALE_REF") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SnapshotContext:
    snapshot_id: str
    created_ts: float
    foreground_app: str
    elements: dict[int, dict[str, Any]]

    def ref_for(self, n: int) -> str:
        return f"@{self.snapshot_id}:e{int(n)}"


class SnapshotRefRegistry:
    """Tracks the active accessibility snapshot and validates `@s<id>:e<n>` element refs."""

    def __init__(self, *, max_age_s: float = 15.0) -> None:
        self.max_age_s = max(1.0, float(max_age_s))
        self.current: SnapshotContext | None = None

    def register(self, elements: list[dict[str, Any]], *, foreground_app: str = "", now: float | None = None) -> SnapshotContext:
        sid = f"s{uuid.uuid4().hex[:8]}"
        ts = time.monotonic() if now is None else float(now)
        mapping: dict[int, dict[str, Any]] = {}
        for el in elements:
            if "n" in el:
                n = int(el["n"])
                copied = dict(el)
                copied["ref_id"] = f"@{sid}:e{n}"
                mapping[n] = copied
        ctx = SnapshotContext(snapshot_id=sid, created_ts=ts, foreground_app=(foreground_app or "").strip(), elements=mapping)
        self.current = ctx
        return ctx

    def resolve(self, ref_token: str, *, current_app: str = "", now: float | None = None) -> dict[str, Any]:
        m = _SCOPED_REF_RE.match((ref_token or "").strip())
        if not m:
            raise StaleRefError(f"Ref {ref_token!r} must be snapshot-scoped (@s<id>:e<n>).", code="INVALID_ARGS")
        sid, elem_idx = m.group(1).lower(), int(m.group(2))
        cur = self.current
        if cur is None or cur.snapshot_id.lower() != sid:
            raise StaleRefError(f"Snapshot {sid} is stale; take a fresh observation.", code="STALE_REF")
        ts = time.monotonic() if now is None else float(now)
        if (ts - cur.created_ts) > self.max_age_s:
            raise StaleRefError(f"Snapshot {sid} expired after {self.max_age_s:.0f}s.", code="STALE_REF")
        if cur.foreground_app and current_app and cur.foreground_app.lower() != current_app.strip().lower():
            raise StaleRefError(
                f"Foreground app changed from {cur.foreground_app!r} to {current_app!r}; snapshot invalidated.",
                code="STALE_REF",
            )
        el = cur.elements.get(elem_idx)
        if el is None:
            raise StaleRefError(f"Element e{elem_idx} not found in snapshot {sid}.", code="STALE_REF")
        return el


class HumanActivityGuard:
    """OpenDive-style guard: rejects a planned action if physical human input occurred after plan_started_ts."""

    def __init__(self) -> None:
        self.last_human_input_ts: float = 0.0
        self.last_app_switch_ts: float = 0.0
        self.last_reason: str = ""

    def note_human_input(self, reason: str = "mouse_or_keyboard", *, now: float | None = None) -> None:
        self.last_human_input_ts = time.monotonic() if now is None else float(now)
        self.last_reason = reason

    def note_app_switch(self, *, now: float | None = None) -> None:
        self.last_app_switch_ts = time.monotonic() if now is None else float(now)
        self.last_reason = "app_switch"

    def check_plan_fresh(self, plan_started_ts: float) -> tuple[bool, str]:
        if self.last_human_input_ts > plan_started_ts:
            return False, f"Aborted stale action: human input ({self.last_reason}) occurred while planning."
        if self.last_app_switch_ts > plan_started_ts:
            return False, "Aborted stale action: active window switched while planning."
        return True, ""
