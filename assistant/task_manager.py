"""Phase 7 Task Manager: explicit lifecycle state machine, checkpoint persistence, error recovery, and resume."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Callable

from assistant.audit import redact_otp

log = logging.getLogger("assistant.task_manager")

_SECRET_KV_RE = re.compile(
    r"\b(?:token|api[_-]?key|secret|password|pin|auth|bearer)\s*[:=]\s*[^\s,;]+",
    re.IGNORECASE,
)
_DESTRUCTIVE_VERBS_RE = re.compile(
    r"\b(?:delete|remove|rm|erase|wipe|format|send|email|sms|text|pay|purchase|buy|transfer|power|shutdown|reboot|restart|kill|terminate|terminal|shell|exec|uninstall)\b",
    re.IGNORECASE,
)
_STRIPPED_BINARY_KEYS = frozenset({"frame", "frames", "audio", "image", "images", "screenshot", "pcm", "pcm16", "raw_audio", "raw_frame"})


def redact_task_text(text: str, limit: int = 500) -> str:
    cleaned = redact_otp(str(text or "").strip())
    cleaned = _SECRET_KV_RE.sub("[REDACTED]", cleaned)
    return cleaned[:limit]


class TaskState(str, Enum):
    UNDERSTAND = "understand"
    PLAN = "plan"
    OBSERVE = "observe"
    ACT = "act"
    VERIFY = "verify"
    REPLAN = "replan"
    COMPLETE = "complete"
    PAUSED = "paused"
    WAITING_FOR_USER = "waiting_for_user"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATES: frozenset[TaskState] = frozenset({
    TaskState.COMPLETE,
    TaskState.FAILED,
    TaskState.CANCELLED,
})

ACTIVE_STATES: frozenset[TaskState] = frozenset({
    TaskState.UNDERSTAND,
    TaskState.PLAN,
    TaskState.OBSERVE,
    TaskState.ACT,
    TaskState.VERIFY,
    TaskState.REPLAN,
    TaskState.PAUSED,
    TaskState.WAITING_FOR_USER,
    TaskState.WAITING_FOR_APPROVAL,
})

SIDE_STATES: frozenset[TaskState] = frozenset({
    TaskState.PAUSED,
    TaskState.WAITING_FOR_USER,
    TaskState.WAITING_FOR_APPROVAL,
    TaskState.FAILED,
    TaskState.CANCELLED,
})

# Explicit state transition graph — no code path may jump straight to ACT without OBSERVE,
# and COMPLETE requires passing through VERIFY (or PLAN for zero-action read-only answers).
ALLOWED_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.UNDERSTAND: frozenset({TaskState.PLAN, TaskState.WAITING_FOR_USER, *SIDE_STATES}),
    TaskState.PLAN: frozenset({TaskState.OBSERVE, TaskState.COMPLETE, *SIDE_STATES}),
    TaskState.OBSERVE: frozenset({TaskState.ACT, TaskState.REPLAN, TaskState.VERIFY, *SIDE_STATES}),
    TaskState.ACT: frozenset({TaskState.VERIFY, TaskState.REPLAN, *SIDE_STATES}),
    TaskState.VERIFY: frozenset({TaskState.OBSERVE, TaskState.REPLAN, TaskState.COMPLETE, *SIDE_STATES}),
    TaskState.REPLAN: frozenset({TaskState.PLAN, TaskState.OBSERVE, *SIDE_STATES}),
    TaskState.PAUSED: frozenset({TaskState.OBSERVE, TaskState.WAITING_FOR_APPROVAL, TaskState.CANCELLED, TaskState.FAILED}),
    TaskState.WAITING_FOR_USER: frozenset({TaskState.OBSERVE, TaskState.REPLAN, TaskState.CANCELLED, TaskState.FAILED}),
    TaskState.WAITING_FOR_APPROVAL: frozenset({TaskState.OBSERVE, TaskState.ACT, TaskState.CANCELLED, TaskState.FAILED}),
    TaskState.COMPLETE: frozenset(),
    TaskState.FAILED: frozenset(),
    TaskState.CANCELLED: frozenset(),
}


class IllegalTransitionError(ValueError):
    """Raised when attempting an invalid lifecycle state transition."""


class ErrorClass(str, Enum):
    TRANSIENT = "transient"
    ELEMENT_NOT_FOUND = "element_not_found"
    UNEXPECTED_SCREEN = "unexpected_screen"
    PERMISSION_DENIED = "permission_denied"
    USER_TAKEOVER = "user_takeover"
    PROVIDER_QUOTA = "provider_quota"
    CONNECTION_LOSS = "connection_loss"
    DESTRUCTIVE_FAILURE = "destructive_failure"


DEFAULT_RETRY_LIMITS: dict[ErrorClass, int] = {
    ErrorClass.TRANSIENT: 3,
    ErrorClass.ELEMENT_NOT_FOUND: 3,
    ErrorClass.UNEXPECTED_SCREEN: 2,
    ErrorClass.PERMISSION_DENIED: 0,
    ErrorClass.USER_TAKEOVER: 0,
    ErrorClass.PROVIDER_QUOTA: 1,
    ErrorClass.CONNECTION_LOSS: 0,
    ErrorClass.DESTRUCTIVE_FAILURE: 0,
}


def is_destructive_or_non_idempotent(action: str, *, risk_tier: str = "R1", idempotent: bool = True) -> bool:
    if not idempotent:
        return True
    if str(risk_tier or "").upper() in ("R2", "R3"):
        return True
    return _DESTRUCTIVE_VERBS_RE.search(action or "") is not None


def classify_error(
    error_text: str,
    *,
    action: str = "",
    risk_tier: str = "R1",
    idempotent: bool = True,
) -> ErrorClass:
    low = (error_text or "").lower()
    if any(k in low for k in ("permission", "ai_control_not_granted", "drive_mode_not_granted", "access denied", "not allowed", "forbidden")):
        return ErrorClass.PERMISSION_DENIED
    if any(k in low for k in ("takeover", "user moved mouse", "user_input", "mouse takeover")):
        return ErrorClass.USER_TAKEOVER
    if any(k in low for k in ("disconnect", "connection lost", "websocket closed", "broken pipe", "offline", "unreachable")):
        return ErrorClass.CONNECTION_LOSS
    if any(k in low for k in ("quota", "rate limit", "429", "providererror", "provider_error", "resource_exhausted")):
        return ErrorClass.PROVIDER_QUOTA
    if is_destructive_or_non_idempotent(action, risk_tier=risk_tier, idempotent=idempotent):
        return ErrorClass.DESTRUCTIVE_FAILURE
    if any(k in low for k in ("element not found", "no such element", "selector", "not visible", "missing button")):
        return ErrorClass.ELEMENT_NOT_FOUND
    if any(k in low for k in ("unexpected screen", "unexpected dialog", "popup", "modal", "focus lost", "wrong window")):
        return ErrorClass.UNEXPECTED_SCREEN
    return ErrorClass.TRANSIENT


@dataclass
class RecoveryDecision:
    error_class: ErrorClass
    action: str  # "retry" | "replan" | "pause" | "ask_user" | "stop"
    target_state: TaskState
    backoff_s: float = 0.0
    reason: str = ""
    steps_hint: tuple[str, ...] = ()


@dataclass
class StepRecord:
    step_index: int
    action: str
    expected_outcome: str = ""
    status: str = "pending"  # "pending" | "done" | "failed" | "skipped"
    verification_result: str = ""
    attempts: int = 0
    risk_tier: str = "R1"
    idempotent: bool = True
    started_ts: float = 0.0
    completed_ts: float = 0.0
    error_class: str = ""
    error_detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["action"] = redact_task_text(d["action"], 300)
        d["expected_outcome"] = redact_task_text(d["expected_outcome"], 240)
        d["verification_result"] = redact_task_text(d["verification_result"], 240)
        d["error_detail"] = redact_task_text(d["error_detail"], 240)
        return d


@dataclass
class TaskLifecycleRecord:
    task_id: str
    origin_device: str
    goal_text: str
    state: TaskState = TaskState.UNDERSTAND
    steps: list[StepRecord] = field(default_factory=list)
    transitions: list[dict[str, Any]] = field(default_factory=list)
    created_ts: float = 0.0
    updated_ts: float = 0.0
    interrupted: bool = False
    pause_reason: str = ""
    summary: str = ""
    checkpoint_seq: int = 0

    def current_step_index(self) -> int:
        for s in self.steps:
            if s.status in ("pending", "failed"):
                return s.step_index
        return len(self.steps)

    def completed_step_actions(self) -> list[str]:
        return [s.action for s in self.steps if s.status == "done"]

    def build_report(self) -> str:
        done = [s for s in self.steps if s.status == "done"]
        failed = [s for s in self.steps if s.status == "failed"]
        skipped = [s for s in self.steps if s.status == "skipped"]
        pending = [s for s in self.steps if s.status == "pending"]
        parts = [f"Task {self.state.value}: {len(done)} done"]
        if failed:
            parts.append(f"{len(failed)} failed")
        if skipped:
            parts.append(f"{len(skipped)} skipped")
        if pending:
            parts.append(f"{len(pending)} pending")
        return ", ".join(parts) + (f" — {redact_task_text(self.summary, 200)}" if self.summary else "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "origin_device": self.origin_device,
            "goal_text": redact_task_text(self.goal_text, 400),
            "state": self.state.value,
            "steps": [s.to_dict() for s in self.steps],
            "transitions": list(self.transitions[-60:]),
            "created_ts": self.created_ts,
            "updated_ts": self.updated_ts,
            "interrupted": self.interrupted,
            "pause_reason": redact_task_text(self.pause_reason, 200),
            "summary": redact_task_text(self.summary, 400),
            "checkpoint_seq": self.checkpoint_seq,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "TaskLifecycleRecord":
        clean_raw = {k: v for k, v in raw.items() if k.lower() not in _STRIPPED_BINARY_KEYS}
        steps = [
            StepRecord(
                step_index=int(s.get("step_index", i)),
                action=redact_task_text(str(s.get("action") or ""), 300),
                expected_outcome=redact_task_text(str(s.get("expected_outcome") or ""), 240),
                status=str(s.get("status") or "pending"),
                verification_result=redact_task_text(str(s.get("verification_result") or ""), 240),
                attempts=int(s.get("attempts", 0)),
                risk_tier=str(s.get("risk_tier") or "R1"),
                idempotent=bool(s.get("idempotent", True)),
                started_ts=float(s.get("started_ts", 0.0)),
                completed_ts=float(s.get("completed_ts", 0.0)),
                error_class=str(s.get("error_class") or ""),
                error_detail=redact_task_text(str(s.get("error_detail") or ""), 240),
            )
            for i, s in enumerate(clean_raw.get("steps") or [])
            if isinstance(s, dict)
        ]
        state_val = str(clean_raw.get("state") or TaskState.UNDERSTAND.value)
        try:
            state = TaskState(state_val)
        except ValueError:
            state = TaskState.FAILED
        return cls(
            task_id=str(clean_raw.get("task_id") or ""),
            origin_device=str(clean_raw.get("origin_device") or ""),
            goal_text=redact_task_text(str(clean_raw.get("goal_text") or ""), 400),
            state=state,
            steps=steps,
            transitions=list(clean_raw.get("transitions") or []),
            created_ts=float(clean_raw.get("created_ts", 0.0)),
            updated_ts=float(clean_raw.get("updated_ts", 0.0)),
            interrupted=bool(clean_raw.get("interrupted", False)),
            pause_reason=redact_task_text(str(clean_raw.get("pause_reason") or ""), 200),
            summary=redact_task_text(str(clean_raw.get("summary") or ""), 400),
            checkpoint_seq=int(clean_raw.get("checkpoint_seq", 0)),
        )


def _strip_forbidden(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: _strip_forbidden(v)
            for k, v in obj.items()
            if k.lower() not in _STRIPPED_BINARY_KEYS and not isinstance(v, (bytes, bytearray))
        }
    if isinstance(obj, list):
        return [_strip_forbidden(v) for v in obj if not isinstance(v, (bytes, bytearray))]
    return obj


class TaskCheckpointStore:
    """Persists redacted task checkpoints (zero secrets, OTPs, raw frames, or audio) to local JSON."""

    def __init__(self, path: str | Path, *, max_records: int = 100) -> None:
        self.path = Path(path)
        self.max_records = max(10, int(max_records))

    def load_all(self) -> dict[str, TaskLifecycleRecord]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("Failed to load task checkpoints from %s: %s", self.path, exc)
            return {}
        records: dict[str, TaskLifecycleRecord] = {}
        for item in raw.get("tasks", []) if isinstance(raw, dict) else []:
            if isinstance(item, dict) and item.get("task_id"):
                rec = TaskLifecycleRecord.from_dict(item)
                records[rec.task_id] = rec
        return records

    def save_all(self, records: dict[str, TaskLifecycleRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ordered = sorted(records.values(), key=lambda r: r.updated_ts, reverse=True)[: self.max_records]
        payload = _strip_forbidden({"version": 1, "tasks": [r.to_dict() for r in ordered]})
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)


class TaskManager:
    """Manages explicit lifecycle transitions, checkpoints, recovery, pause/resume, and steering."""

    def __init__(
        self,
        store: TaskCheckpointStore | None = None,
        *,
        clock: Callable[[], float] | None = None,
        retry_limits: dict[ErrorClass, int] | None = None,
    ) -> None:
        self.store = store
        self._clock = clock or time.time
        self.retry_limits = dict(DEFAULT_RETRY_LIMITS)
        if retry_limits:
            self.retry_limits.update(retry_limits)
        self.records: dict[str, TaskLifecycleRecord] = {}
        self._error_counts: dict[tuple[str, ErrorClass], int] = {}
        if self.store is not None:
            self._load_and_mark_interrupted()

    def _load_and_mark_interrupted(self) -> None:
        assert self.store is not None
        loaded = self.store.load_all()
        changed = False
        for rec in loaded.values():
            if rec.state in ACTIVE_STATES and not rec.interrupted:
                rec.interrupted = True
                rec.pause_reason = rec.pause_reason or "Interrupted — resume / discard"
                rec.state = TaskState.PAUSED
                rec.updated_ts = float(self._clock())
                changed = True
            self.records[rec.task_id] = rec
        if changed:
            self.store.save_all(self.records)

    def create_task(
        self,
        *,
        task_id: str,
        origin_device: str,
        goal_text: str,
        steps: list[StepRecord] | None = None,
    ) -> TaskLifecycleRecord:
        now = float(self._clock())
        rec = TaskLifecycleRecord(
            task_id=task_id,
            origin_device=origin_device,
            goal_text=redact_task_text(goal_text, 400),
            state=TaskState.UNDERSTAND,
            steps=list(steps) if steps else [],
            transitions=[{"from": None, "to": TaskState.UNDERSTAND.value, "ts": now, "reason": "created"}],
            created_ts=now,
            updated_ts=now,
        )
        self.records[task_id] = rec
        self._persist()
        return rec

    def get(self, task_id: str) -> TaskLifecycleRecord | None:
        return self.records.get(task_id)

    def interrupted_tasks(self) -> list[TaskLifecycleRecord]:
        return [r for r in self.records.values() if r.interrupted and r.state == TaskState.PAUSED]

    def history(self, limit: int = 40) -> list[dict[str, Any]]:
        ordered = sorted(self.records.values(), key=lambda r: r.updated_ts, reverse=True)[:limit]
        return [r.to_dict() for r in ordered]

    def transition(self, task_id: str, to_state: TaskState, *, reason: str = "") -> TaskLifecycleRecord:
        rec = self._require(task_id)
        allowed = ALLOWED_TRANSITIONS.get(rec.state, frozenset())
        if to_state not in allowed:
            raise IllegalTransitionError(f"Illegal transition {rec.state.value} -> {to_state.value} for {task_id}")
        now = float(self._clock())
        prev = rec.state
        rec.state = to_state
        rec.updated_ts = now
        if to_state in TERMINAL_STATES:
            rec.interrupted = False
        rec.transitions.append({
            "from": prev.value,
            "to": to_state.value,
            "ts": now,
            "reason": redact_task_text(reason, 160),
        })
        log.info("task %s: %s -> %s (%s)", task_id, prev.value, to_state.value, reason)
        self._persist()
        return rec

    def checkpoint_step(
        self,
        task_id: str,
        step_index: int,
        *,
        status: str,
        verification_result: str = "",
        error_class: str = "",
        error_detail: str = "",
    ) -> TaskLifecycleRecord:
        rec = self._require(task_id)
        now = float(self._clock())
        step = self._get_or_create_step(rec, step_index)
        step.status = status
        if status == "done":
            step.completed_ts = now
        if verification_result:
            step.verification_result = redact_task_text(verification_result, 240)
        if error_class:
            step.error_class = error_class
        if error_detail:
            step.error_detail = redact_task_text(error_detail, 240)
        rec.checkpoint_seq += 1
        rec.updated_ts = now
        self._persist()
        return rec

    def pause(self, task_id: str, *, reason: str) -> TaskLifecycleRecord:
        rec = self._require(task_id)
        rec.pause_reason = redact_task_text(reason, 200)
        if rec.state != TaskState.PAUSED:
            return self.transition(task_id, TaskState.PAUSED, reason=reason)
        rec.updated_ts = float(self._clock())
        self._persist()
        return rec

    def prepare_resume(self, task_id: str, *, approve_consequential: bool = False) -> TaskLifecycleRecord:
        """Resume always re-observes first and never auto-resumes R2/R3 or non-idempotent steps."""
        rec = self._require(task_id)
        next_idx = rec.current_step_index()
        next_step = rec.steps[next_idx] if next_idx < len(rec.steps) else None
        needs_approval = (
            next_step is not None
            and not approve_consequential
            and is_destructive_or_non_idempotent(
                next_step.action, risk_tier=next_step.risk_tier, idempotent=next_step.idempotent
            )
        )
        if needs_approval:
            rec.pause_reason = "Consequential or non-idempotent step requires approval before resuming."
            return self.transition(task_id, TaskState.WAITING_FOR_APPROVAL, reason="resume_needs_approval")
        rec.interrupted = False
        rec.pause_reason = ""
        return self.transition(task_id, TaskState.OBSERVE, reason="resume_reobserve_first")

    def cancel(self, task_id: str, *, reason: str = "cancelled") -> TaskLifecycleRecord:
        rec = self._require(task_id)
        if rec.state in TERMINAL_STATES:
            return rec
        rec.summary = rec.summary or redact_task_text(reason, 200)
        return self.transition(task_id, TaskState.CANCELLED, reason=reason)

    def discard(self, task_id: str) -> bool:
        rec = self.records.get(task_id)
        if rec is None:
            return False
        if rec.state not in TERMINAL_STATES:
            self.cancel(task_id, reason="discarded")
        return True

    def steer(self, task_id: str, correction_text: str) -> TaskLifecycleRecord:
        """Re-plan from current state keeping completed steps."""
        rec = self._require(task_id)
        rec.goal_text = redact_task_text(f"{rec.goal_text} | User correction: {correction_text}", 400)
        # Skip remaining pending steps so planner replaces only unfinished work while keeping done steps
        for s in rec.steps:
            if s.status in ("pending", "failed"):
                s.status = "skipped"
        if rec.state not in TERMINAL_STATES and rec.state != TaskState.REPLAN:
            return self.transition(task_id, TaskState.REPLAN, reason="user_steering")
        rec.updated_ts = float(self._clock())
        self._persist()
        return rec

    def record_error_and_decide_recovery(
        self,
        task_id: str,
        step_index: int,
        error_text: str,
    ) -> RecoveryDecision:
        rec = self._require(task_id)
        step = self._get_or_create_step(rec, step_index)
        step.attempts += 1
        err_cls = classify_error(
            error_text,
            action=step.action,
            risk_tier=step.risk_tier,
            idempotent=step.idempotent,
        )
        key = (task_id, err_cls)
        count = self._error_counts.get(key, 0) + 1
        self._error_counts[key] = count
        limit = self.retry_limits.get(err_cls, 0)
        step.error_class = err_cls.value
        step.error_detail = redact_task_text(error_text, 240)
        self._persist()

        if err_cls == ErrorClass.DESTRUCTIVE_FAILURE:
            self.transition(task_id, TaskState.WAITING_FOR_USER, reason="destructive_step_no_retry")
            return RecoveryDecision(err_cls, "ask_user", TaskState.WAITING_FOR_USER, reason="Never auto-retry destructive/non-idempotent action")
        if err_cls == ErrorClass.PERMISSION_DENIED:
            step.status = "failed"
            self.transition(task_id, TaskState.FAILED, reason="permission_denied")
            return RecoveryDecision(err_cls, "stop", TaskState.FAILED, reason="Permission denied — surface per Phase 2")
        if err_cls == ErrorClass.USER_TAKEOVER:
            self.pause(task_id, reason="User takeover detected — resume when ready")
            return RecoveryDecision(err_cls, "pause", TaskState.PAUSED, reason="User takeover")
        if err_cls == ErrorClass.CONNECTION_LOSS:
            self.pause(task_id, reason="Connection lost — waiting for reconnect")
            return RecoveryDecision(err_cls, "pause", TaskState.PAUSED, reason="Connection lost")
        if err_cls == ErrorClass.PROVIDER_QUOTA:
            if count <= limit:
                backoff = min(4.0, 0.5 * (2 ** (count - 1)))
                self.transition(task_id, TaskState.REPLAN, reason="provider_quota_retry")
                return RecoveryDecision(err_cls, "retry", TaskState.REPLAN, backoff_s=backoff, reason="Provider quota retry")
            step.status = "failed"
            self.transition(task_id, TaskState.FAILED, reason="provider_quota_exhausted")
            return RecoveryDecision(err_cls, "stop", TaskState.FAILED, reason="Provider quota exhausted")
        if err_cls == ErrorClass.ELEMENT_NOT_FOUND:
            if count <= limit:
                self.transition(task_id, TaskState.REPLAN, reason="element_not_found")
                return RecoveryDecision(
                    err_cls,
                    "replan",
                    TaskState.REPLAN,
                    reason="Element missing — re-observe, scroll, alt locator, replan",
                    steps_hint=("re_observe", "scroll", "alt_locator", "replan"),
                )
            step.status = "failed"
            self.transition(task_id, TaskState.FAILED, reason="element_not_found_limit")
            return RecoveryDecision(err_cls, "stop", TaskState.FAILED, reason="Element not found retry limit reached")
        if err_cls == ErrorClass.UNEXPECTED_SCREEN:
            if count <= limit:
                self.transition(task_id, TaskState.REPLAN, reason="unexpected_screen")
                return RecoveryDecision(err_cls, "replan", TaskState.REPLAN, reason="Unexpected screen/dialog")
            self.transition(task_id, TaskState.WAITING_FOR_USER, reason="unexpected_screen_ask_user")
            return RecoveryDecision(err_cls, "ask_user", TaskState.WAITING_FOR_USER, reason="Unexpected screen persists — ask user")
        # TRANSIENT
        if count <= limit:
            backoff = min(4.0, 0.25 * (2 ** (count - 1)))
            self.transition(task_id, TaskState.REPLAN, reason="transient_retry")
            return RecoveryDecision(err_cls, "retry", TaskState.REPLAN, backoff_s=backoff, reason="Transient error retry")
        step.status = "failed"
        self.transition(task_id, TaskState.FAILED, reason="transient_retry_limit")
        return RecoveryDecision(err_cls, "stop", TaskState.FAILED, reason="Transient retry limit reached")

    def _require(self, task_id: str) -> TaskLifecycleRecord:
        rec = self.records.get(task_id)
        if rec is None:
            raise KeyError(f"Unknown task_id: {task_id}")
        return rec

    def _get_or_create_step(self, rec: TaskLifecycleRecord, step_index: int) -> StepRecord:
        for s in rec.steps:
            if s.step_index == step_index:
                return s
        s = StepRecord(step_index=step_index, action=f"step_{step_index}")
        rec.steps.append(s)
        return s

    def _persist(self) -> None:
        if self.store is not None:
            self.store.save_all(self.records)
