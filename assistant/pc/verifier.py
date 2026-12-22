"""Phase 8.4: Expected outcomes, change detection, and post-action verification ladder."""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Callable, Literal

from assistant.pc.observation import Observation, did_change

OutcomeKind = Literal[
    "window_title",
    "element_exists",
    "element_enabled",
    "field_text",
    "file_exists",
    "process_running",
    "url_or_tab_title",
    "screen_changed",
]

VerifierSource = Literal["uia", "structured_tool", "ocr", "model", "none"]


@dataclass(frozen=True)
class ExpectedOutcome:
    """Declares what must be true after an action for the Verify phase to pass."""

    kind: OutcomeKind
    target: str = ""
    expected_text: str = ""
    timeout_s: float = 3.0
    poll_interval_s: float = 0.25


@dataclass(frozen=True)
class VerificationResult:
    """Result fed into Phase 7's `Verify` task lifecycle state."""

    ok: bool
    source: VerifierSource
    detail: str
    changed: bool
    attempts: int
    elapsed_s: float
    outcome: ExpectedOutcome
    evidence: dict[str, str] = field(default_factory=dict)


def _check_via_uia(obs: Observation, outcome: ExpectedOutcome) -> tuple[bool, str] | None:
    target_low = outcome.target.strip().lower()
    expected_low = outcome.expected_text.strip().lower()
    if outcome.kind == "window_title":
        title_low = (obs.window_title or "").lower()
        if target_low and target_low in title_low:
            return True, f"window_title matched '{obs.window_title}'"
        return False, f"window_title '{obs.window_title}' did not match '{outcome.target}'"
    if outcome.kind == "url_or_tab_title":
        hay = f"{obs.url_or_tab_title} {obs.window_title}".lower()
        if target_low and target_low in hay:
            return True, f"tab/url matched '{obs.url_or_tab_title or obs.window_title}'"
        return False, f"tab/url did not match '{outcome.target}'"
    if outcome.kind == "element_exists":
        for el in obs.elements:
            if target_low in el.name.lower() or (el.automation_id and target_low == el.automation_id.lower()):
                return True, f"element #{el.n} '{el.name}' exists"
        return False, f"element '{outcome.target}' not found in UIA"
    if outcome.kind == "element_enabled":
        for el in obs.elements:
            if target_low in el.name.lower() or (el.automation_id and target_low == el.automation_id.lower()):
                if el.enabled:
                    return True, f"element #{el.n} '{el.name}' is enabled"
                return False, f"element #{el.n} '{el.name}' is disabled"
        return False, f"element '{outcome.target}' not found in UIA"
    if outcome.kind == "field_text":
        for el in obs.elements:
            if not target_low or target_low in el.name.lower() or target_low == el.automation_id.lower():
                if expected_low in (el.value or "").lower() or expected_low in (el.name or "").lower():
                    return True, f"field '{el.name}' contains expected text"
        return False, f"field '{outcome.target}' missing expected text '{outcome.expected_text}'"
    return None


def _check_via_ocr(obs: Observation, outcome: ExpectedOutcome) -> tuple[bool, str] | None:
    if not obs.ocr_blocks:
        return None
    needle = (outcome.expected_text if outcome.kind == "field_text" else outcome.target).strip().lower()
    if not needle:
        return None
    if outcome.kind in ("window_title", "element_exists", "field_text", "url_or_tab_title"):
        for blk in obs.ocr_blocks:
            if needle in blk.text.lower():
                return True, f"OCR matched '{blk.text[:80]}'"
        return False, f"OCR did not contain '{needle}'"
    return None


class ActionVerifier:
    """Verifies action outcomes using ladder: UIA → structured tools → OCR → optional model."""

    def __init__(
        self,
        observe_fn: Callable[[], Observation],
        *,
        file_exists_fn: Callable[[str], bool] | None = None,
        process_running_fn: Callable[[str], bool] | None = None,
        model_verify_fn: Callable[[Observation, ExpectedOutcome], tuple[bool, str]] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._observe_fn = observe_fn
        self._file_exists_fn = file_exists_fn
        self._process_running_fn = process_running_fn
        self._model_verify_fn = model_verify_fn
        self._sleep_fn = sleep_fn
        self._clock_fn = clock_fn

    def _evaluate_once(
        self,
        before: Observation | None,
        after: Observation,
        outcome: ExpectedOutcome,
    ) -> tuple[bool, VerifierSource, str, bool]:
        changed = did_change(before, after)
        if outcome.kind == "screen_changed":
            return (
                changed,
                "uia",
                "screen fingerprint changed" if changed else "screen fingerprint unchanged",
                changed,
            )

        # 1. UIA check
        uia_res = _check_via_uia(after, outcome)
        if uia_res is not None and uia_res[0]:
            return True, "uia", uia_res[1], changed

        # 2. Structured tools
        if outcome.kind == "file_exists" and self._file_exists_fn is not None:
            if self._file_exists_fn(outcome.target):
                return True, "structured_tool", f"file exists: {outcome.target}", changed
            return False, "structured_tool", f"file missing: {outcome.target}", changed

        if outcome.kind == "process_running" and self._process_running_fn is not None:
            if self._process_running_fn(outcome.target):
                return True, "structured_tool", f"process running: {outcome.target}", changed
            return False, "structured_tool", f"process not running: {outcome.target}", changed

        # 3. OCR fallback
        ocr_res = _check_via_ocr(after, outcome)
        if ocr_res is not None and ocr_res[0]:
            return True, "ocr", ocr_res[1], changed

        # 4. Last-resort model verification
        if self._model_verify_fn is not None:
            ok, detail = self._model_verify_fn(after, outcome)
            if ok:
                return True, "model", detail, changed
            return False, "model", detail, changed

        if uia_res is not None:
            return False, "uia", uia_res[1], changed
        if ocr_res is not None:
            return False, "ocr", ocr_res[1], changed
        return False, "none", f"no verifier satisfied outcome {outcome.kind}", changed

    def verify(self, outcome: ExpectedOutcome, *, before: Observation | None = None) -> VerificationResult:
        """Polls observation until outcome passes or timeout expires."""
        start = self._clock_fn()
        deadline = start + max(0.0, float(outcome.timeout_s))
        attempts = 0
        last_source: VerifierSource = "none"
        last_detail = "unverified"
        last_changed = False

        while True:
            attempts += 1
            after = self._observe_fn()
            ok, source, detail, changed = self._evaluate_once(before, after, outcome)
            last_source, last_detail, last_changed = source, detail, changed
            elapsed = self._clock_fn() - start
            if ok:
                return VerificationResult(
                    ok=True,
                    source=source,
                    detail=detail,
                    changed=changed,
                    attempts=attempts,
                    elapsed_s=round(elapsed, 4),
                    outcome=outcome,
                )
            if self._clock_fn() >= deadline:
                return VerificationResult(
                    ok=False,
                    source=last_source,
                    detail=last_detail,
                    changed=last_changed,
                    attempts=attempts,
                    elapsed_s=round(elapsed, 4),
                    outcome=outcome,
                )
            remaining = deadline - self._clock_fn()
            if remaining <= 0:
                continue
            self._sleep_fn(min(max(0.0, float(outcome.poll_interval_s)), remaining))
