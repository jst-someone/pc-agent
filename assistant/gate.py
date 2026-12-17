"""Safety gate skeleton (full policy & heuristic checks implemented in Phase 1)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

VerdictKind = Literal["allow", "confirm", "deny"]


@dataclass(frozen=True)
class GateVerdict:
    decision: VerdictKind
    reason: str = ""
    risk: str = "R0"
