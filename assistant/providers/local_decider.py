"""Sub-millisecond local heuristic decider & verifier (Freefall + DeskDive zero-CUDA role).

Answers bounded typed checks (`is_for_me`, `risk` 0..3, `step_done`, `plan_stale`)
immediately on-device and acts as fail-closed fallback on remote decider timeout.
"""
from __future__ import annotations

import re
from typing import Any

from assistant.providers.base import DecisionResult

_HIGH_RISK_RE = re.compile(
    r"\b(?:delete|remove|rm\s+-rf|format|wipe|sudo|shutdown|reboot|restart|"
    r"send|transfer|pay|payment|purchase|checkout|submit|password|credential|"
    r"bank|upi|otp|credit\s+card|uninstall|regedit|powershell|cmd\.exe)\b",
    re.IGNORECASE,
)
_MED_RISK_RE = re.compile(
    r"\b(?:close|quit|kill|rename|move|overwrite|replace|install|toggle|disable|grant)\b",
    re.IGNORECASE,
)
_READ_ONLY_RE = re.compile(
    r"\b(?:read|list|show|check|status|battery|cpu|ram|memory|look|find|observe|scroll|point|highlight|circle|arrow)\b",
    re.IGNORECASE,
)
_NOT_FOR_ME_RE = re.compile(
    r"^(?:uh+|um+|hmm+|okay\s+so|yeah\s+yeah|haha|lol|\s*)$",
    re.IGNORECASE,
)


class LocalDecider:
    """Deterministic local decision + verification engine."""

    async def decide(
        self,
        *,
        prompt: str,
        context: dict[str, Any] | None = None,
        model: str = "",
    ) -> DecisionResult:
        _ = model
        ctx = context or {}
        blob = f"{prompt} {ctx}".strip()
        low = blob.lower()

        utterance = str(ctx.get("transcript") or ctx.get("utterance") or "").strip()
        is_for_me = not bool(utterance and _NOT_FOR_ME_RE.match(utterance))

        if _HIGH_RISK_RE.search(low):
            risk, reason = 3, "local_decider: high-risk keyword detected"
        elif _MED_RISK_RE.search(low):
            risk, reason = 2, "local_decider: state-mutating keyword detected"
        elif _READ_ONLY_RE.search(low):
            risk, reason = 0, "local_decider: read-only/observe action"
        else:
            risk, reason = 1, "local_decider: routine action"

        step_done = bool(ctx.get("action_succeeded")) and not bool(ctx.get("has_remaining_steps"))
        prev_app = str(ctx.get("expected_app") or "").strip().lower()
        curr_app = str(ctx.get("foreground_app") or "").strip().lower()
        plan_stale = bool(prev_app and curr_app and prev_app not in curr_app and curr_app not in prev_app)

        return DecisionResult(
            is_for_me=is_for_me,
            risk=risk,
            step_done=step_done,
            plan_stale=plan_stale,
            reason=reason,
        )
