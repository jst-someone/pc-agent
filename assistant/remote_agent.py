"""Phase 12: PC-authoritative remote agent state, one-time approvals, preview policy, and resync."""
from __future__ import annotations

from dataclasses import dataclass, field
import secrets
import time
from typing import Any, Literal

PcRemoteState = Literal["connected", "idle", "busy", "locked", "asleep", "offline"]


@dataclass(frozen=True)
class PcStatusSnapshot:
    state: PcRemoteState
    reason: str = ""
    fix_action: str = ""  # e.g. "wake_on_lan" | "unlock_pc" | "reconnect" | ""
    active_task_id: str = ""
    seq: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "reason": self.reason,
            "fix_action": self.fix_action,
            "active_task_id": self.active_task_id,
            "seq": self.seq,
        }


@dataclass
class ApprovalRequest:
    approval_id: str
    task_id: str
    step_id: str
    what: str
    where: str
    risk: str
    device_id: str
    created_at: float
    expires_at: float
    used: bool = False
    decision: str = ""  # "" | "approved" | "denied" | "timeout" | "cancelled"

    def remaining_s(self, now: float | None = None) -> float:
        cur = time.monotonic() if now is None else float(now)
        return max(0.0, self.expires_at - cur)

    def to_dict(self, now: float | None = None) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "task_id": self.task_id,
            "step_id": self.step_id,
            "what": self.what,
            "where": self.where,
            "risk": self.risk,
            "remaining_s": round(self.remaining_s(now), 2),
        }


@dataclass
class PreviewPolicy:
    """Optional redacted thumbnail preview policy — strictly OFF by default per device."""

    enabled_per_device: dict[str, bool] = field(default_factory=dict)

    def is_allowed(self, device_id: str) -> bool:
        return bool(self.enabled_per_device.get(device_id, False))

    def set_allowed(self, device_id: str, enabled: bool) -> None:
        self.enabled_per_device[device_id] = bool(enabled)

    def build_preview_envelope(self, device_id: str, redacted_thumb: bytes | None) -> dict[str, Any]:
        if not self.is_allowed(device_id):
            return {"ok": False, "error": "preview_disabled", "flag_secure": True, "persist": False}
        if not redacted_thumb:
            return {"ok": False, "error": "no_frame", "flag_secure": True, "persist": False}
        return {
            "ok": True,
            "size_bytes": len(redacted_thumb),
            "redacted": True,
            "flag_secure": True,
            "persist": False,
        }


class RemoteTaskAuthority:
    """Authoritative PC controller for remote phone <-> PC agent tasks.

    Rules:
    - PC owns task state; phone mirrors checkpoints.
    - At most ONE active task per PC; a second request is rejected (`pc_busy_active_task`).
    - Approvals are one-time, bound to `(task_id, step_id, device_id)`, with timeout.
    - Only paired devices with `ai_control=True` may start, steer, pause/resume, stop, or approve.
    """

    def __init__(self, *, clock_fn=time.monotonic) -> None:
        self._clock = clock_fn
        self.pc_state: PcRemoteState = "idle"
        self.state_reason: str = ""
        self.fix_action: str = ""
        self.active_task_id: str = ""
        self.current_step_id: str = ""
        self.paused: bool = False
        self.cancelled: bool = False
        self.steps: list[dict[str, Any]] = []
        self.seq: int = 0
        self.seen_msg_ids: set[str] = set()
        self.approvals: dict[str, ApprovalRequest] = {}
        self.preview_policy = PreviewPolicy()
        self.audit_log: list[str] = []

    def _next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def _check_dedupe(self, msg_id: str) -> bool:
        if not msg_id:
            return True
        if msg_id in self.seen_msg_ids:
            return False
        self.seen_msg_ids.add(msg_id)
        return True

    def status_snapshot(self) -> PcStatusSnapshot:
        return PcStatusSnapshot(
            state=self.pc_state,
            reason=self.state_reason,
            fix_action=self.fix_action,
            active_task_id=self.active_task_id,
            seq=self.seq,
        )

    def start_task(
        self,
        task_id: str,
        goal: str,
        *,
        device_id: str,
        has_ai_control: bool,
        msg_id: str = "",
        initial_steps: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not has_ai_control:
            return {"ok": False, "error": "ai_control_not_granted", "fix": "grant_ai_control"}
        if not self._check_dedupe(msg_id):
            return {"ok": False, "error": "duplicate_message"}
        if self.active_task_id and not self.cancelled:
            return {
                "ok": False,
                "error": "pc_busy_active_task",
                "active_task_id": self.active_task_id,
                "message": "Another task is already running on this PC. Stop it first or wait.",
            }
        self.active_task_id = task_id
        self.pc_state = "busy"
        self.state_reason = goal[:80]
        self.fix_action = ""
        self.paused = False
        self.cancelled = False
        self.steps = list(initial_steps or [])
        self.current_step_id = self.steps[0]["id"] if self.steps else ""
        seq = self._next_seq()
        self.audit_log.append(f"start:{task_id}:{device_id}")
        return {"ok": True, "task_id": task_id, "seq": seq, "state": self.pc_state}

    def request_approval(
        self,
        *,
        task_id: str,
        step_id: str,
        what: str,
        where: str,
        risk: str,
        device_id: str,
        timeout_s: float = 30.0,
    ) -> ApprovalRequest:
        now = self._clock()
        token = f"apr-{secrets.token_hex(8)}"
        req = ApprovalRequest(
            approval_id=token,
            task_id=task_id,
            step_id=step_id,
            what=what,
            where=where,
            risk=risk,
            device_id=device_id,
            created_at=now,
            expires_at=now + max(1.0, float(timeout_s)),
        )
        self.approvals[token] = req
        self.current_step_id = step_id
        self._next_seq()
        self.audit_log.append(f"approval_requested:{token}:{step_id}")
        return req

    def submit_approval(
        self,
        *,
        approval_id: str,
        task_id: str,
        step_id: str,
        approved: bool,
        device_id: str,
        has_ai_control: bool,
    ) -> dict[str, Any]:
        if not has_ai_control:
            return {"ok": False, "error": "ai_control_not_granted", "fix": "grant_ai_control"}
        req = self.approvals.get(approval_id)
        if req is None:
            return {"ok": False, "error": "approval_not_found"}
        if req.used:
            return {"ok": False, "error": "approval_replayed"}
        if req.task_id != task_id or req.step_id != step_id or req.step_id != self.current_step_id:
            return {"ok": False, "error": "approval_stale_step"}
        if req.device_id != device_id:
            return {"ok": False, "error": "approval_wrong_device"}
        if self._clock() >= req.expires_at:
            req.used = True
            req.decision = "timeout"
            self.stop_task(reason="approval_timeout", has_ai_control=True)
            return {"ok": False, "error": "approval_timeout"}

        req.used = True
        if not approved:
            req.decision = "denied"
            self._next_seq()
            self.audit_log.append(f"approval_denied:{approval_id}")
            return {"ok": True, "decision": "denied", "step_cancelled": True}

        req.decision = "approved"
        self._next_seq()
        self.audit_log.append(f"approval_granted:{approval_id}")
        return {"ok": True, "decision": "approved"}

    def pause_task(self, *, has_ai_control: bool) -> dict[str, Any]:
        if not has_ai_control:
            return {"ok": False, "error": "ai_control_not_granted"}
        if not self.active_task_id:
            return {"ok": False, "error": "no_active_task"}
        self.paused = True
        self._next_seq()
        return {"ok": True, "paused": True, "seq": self.seq}

    def resume_task(self, *, has_ai_control: bool) -> dict[str, Any]:
        if not has_ai_control:
            return {"ok": False, "error": "ai_control_not_granted"}
        if not self.active_task_id:
            return {"ok": False, "error": "no_active_task"}
        self.paused = False
        self._next_seq()
        return {"ok": True, "paused": False, "seq": self.seq}

    def steer_task(self, text: str, *, has_ai_control: bool, msg_id: str = "") -> dict[str, Any]:
        if not has_ai_control:
            return {"ok": False, "error": "ai_control_not_granted"}
        if not self._check_dedupe(msg_id):
            return {"ok": False, "error": "duplicate_message"}
        if not self.active_task_id:
            return {"ok": False, "error": "no_active_task"}
        self._next_seq()
        self.audit_log.append(f"steer:{self.active_task_id}:{text[:60]}")
        return {"ok": True, "task_id": self.active_task_id, "steering": text, "seq": self.seq}

    def stop_task(self, *, reason: str = "user_stop", has_ai_control: bool = True) -> dict[str, Any]:
        if not has_ai_control:
            return {"ok": False, "error": "ai_control_not_granted"}
        t0 = self._clock()
        self.cancelled = True
        self.paused = False
        prev = self.active_task_id
        self.active_task_id = ""
        self.current_step_id = ""
        self.pc_state = "idle"
        self.state_reason = reason
        for req in self.approvals.values():
            if not req.used:
                req.used = True
                req.decision = "cancelled"
        self._next_seq()
        elapsed_ms = (self._clock() - t0) * 1000.0
        self.audit_log.append(f"stop:{prev}:{reason}")
        return {"ok": True, "stopped_task_id": prev, "reason": reason, "stop_ms": round(elapsed_ms, 3)}

    def build_resync_snapshot(self) -> dict[str, Any]:
        now = self._clock()
        pending = [r.to_dict(now) for r in self.approvals.values() if not r.used and r.remaining_s(now) > 0]
        return {
            "status": self.status_snapshot().to_dict(),
            "active_task_id": self.active_task_id,
            "current_step_id": self.current_step_id,
            "paused": self.paused,
            "steps": list(self.steps),
            "pending_approvals": pending,
            "seq": self.seq,
        }
