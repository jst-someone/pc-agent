"""Phase 17.2: Idempotent typing guard to prevent duplicate text on retry/replan/steer."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

TypingIntent = Literal["new_tab", "append", "replace"]


@dataclass(frozen=True)
class TypingPlan:
    should_type: bool
    reason: str
    already_present: bool
    expected_final: str
    mode: TypingIntent


def plan_idempotent_type(
    *,
    existing_text: str,
    desired_text: str,
    intent: TypingIntent = "append",
    is_retry: bool = False,
) -> TypingPlan:
    """Decides whether typing is needed so retries/steers never emit 'hello onyxhello onyx'."""
    existing = existing_text or ""
    desired = desired_text or ""
    if not desired:
        return TypingPlan(False, "empty_text", True, existing, intent)

    if intent == "replace":
        if existing == desired:
            return TypingPlan(False, "exact_text_already_present", True, desired, intent)
        return TypingPlan(True, "replace_existing_text", False, desired, intent)

    if intent == "new_tab":
        if existing == desired:
            return TypingPlan(False, "exact_text_already_present", True, desired, intent)
        if is_retry and desired in existing:
            return TypingPlan(False, "retry_text_already_present", True, existing, intent)
        return TypingPlan(True, "type_into_new_tab", False, desired, intent)

    # append (default): never duplicate if desired already ends/appears on retry
    if desired in existing and (is_retry or existing.strip() == desired.strip()):
        return TypingPlan(False, "already_present_no_duplicate", True, existing, intent)
    if existing.endswith(desired):
        return TypingPlan(False, "already_suffixed_no_duplicate", True, existing, intent)
    return TypingPlan(True, "append_once", False, existing + desired, intent)


def verify_exact_typed_text(
    *,
    observed_text: str,
    desired_text: str,
    intent: TypingIntent = "append",
    baseline_text: str = "",
) -> tuple[bool, str]:
    """Verifies desired_text appears exactly once (no double typing, no silent loss)."""
    obs = observed_text or ""
    des = desired_text or ""
    if not des:
        return True, "empty text ok"
    base_count = (baseline_text or "").count(des)
    obs_count = obs.count(des)
    if intent == "replace":
        ok = obs == des and obs_count == 1
        return ok, f"exact replace match={ok} (count={obs_count})"
    if intent == "new_tab":
        ok = obs == des and obs_count == 1
        return ok, f"exact new_tab match={ok} (count={obs_count})"
    # append
    ok = obs_count == base_count + 1
    if obs_count > base_count + 1:
        return False, f"DUPLICATE detected: '{des}' appeared {obs_count}x (expected {base_count + 1}x)"
    if obs_count == base_count and base_count > 0:
        return True, f"already present once (count={obs_count})"
    return ok, f"append verified (count={obs_count}, expected={base_count + 1})"
