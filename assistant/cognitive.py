"""Cognitive Brain v5: Long-Horizon Sub-Task Planner, Completion Judge, 3-Tier Loop Breaker, Blackboard, SoM & Zoom.

Synthesizes 2026 long-horizon desktop-agent research & repositories:
- AgentProg / OSWorld 2.0: Completeness-aware SubtaskPlan with observable success criteria & working-memory variables.
- GUI-Pro / GADE CUA Evolve: Dedicated CompletionVerifier (judge before Done) + Three-Tier Loop Breaker.
- Microsoft UFO2/UFO3: Shared TaskBlackboard + optional Set-of-Mark (#N) visual grounding.
- Simular Agent-S3 & Anthropic 2026 Computer Use: Trajectory compaction, clean screenshots + zoom(), halt-on-first-failure.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import io
import re
from typing import Any

_VISUAL_INTENT_RE = re.compile(
    r"(?i)\b(?:screen|button|click|tap|highlight|where\s+is|show\s+me|point\s+(?:to|at)|"
    r"window|dialog|menu|option|options|tab|field|box|input|notepad|scroll|find\s+on|"
    r"what\s+is\s+on|look\s+at|check\s+the\s+screen|see\s+on|drag|hover|double\s+click|right\s+click)\b"
)

_MULTI_STEP_RE = re.compile(
    r"(?i)(?:\band\s+then\b|\bthen\b|\bafter\s+that\b|\bnext\b|\bfirst\b.*\bthen\b|"
    r"\bcompare\b|\bsummarize\b.*\b(?:save|write|paste|send|type)\b|\bcopy\b.*\bto\b)"
)


def should_auto_observe_first(text: str, *, mode: str, tools_only: bool) -> bool:
    """True when the brain should proactively observe the screen BEFORE Turn 1 inference."""
    if tools_only:
        return False
    m = (mode or "").strip().lower()
    if m == "guide":
        return True
    if m == "drive" and (_VISUAL_INTENT_RE.search(text or "") or _MULTI_STEP_RE.search(text or "")):
        return True
    return _VISUAL_INTENT_RE.search(text or "") is not None


def is_complex_multi_step_prompt(text: str) -> bool:
    """True when a prompt spans multiple actions/apps and must NOT be intercepted by single-action regexes."""
    t = (text or "").strip()
    if len(t.split()) >= 9:
        return True
    if _MULTI_STEP_RE.search(t):
        return True
    return any(sep in t for sep in (";", "\n"))


@dataclass
class SubtaskItem:
    index: int
    description: str
    success_criteria: str = ""
    status: str = "pending"  # "pending" | "in_progress" | "done" | "skipped" | "blocked"
    evidence: str = ""


@dataclass
class SubtaskPlan:
    """Completeness-aware sub-task checklist with observable success criteria & variables."""

    items: list[SubtaskItem] = field(default_factory=list)
    variables: dict[str, str] = field(default_factory=dict)

    def set_steps(self, raw_steps: list[Any]) -> None:
        new_items: list[SubtaskItem] = []
        for idx, raw in enumerate(raw_steps[:15], 1):
            if isinstance(raw, dict):
                desc = str(raw.get("description") or raw.get("step") or "").strip()
                crit = str(raw.get("success_criteria") or raw.get("criteria") or "").strip()
                st = str(raw.get("status") or "pending").strip().lower()
                ev = str(raw.get("evidence") or "").strip()
            else:
                desc, crit, st, ev = str(raw).strip(), "", "pending", ""
            if not desc:
                continue
            if st not in ("pending", "in_progress", "done", "skipped", "blocked"):
                st = "pending"
            new_items.append(SubtaskItem(index=idx, description=desc[:180], success_criteria=crit[:140], status=st, evidence=ev[:140]))
        if new_items:
            self.items = new_items

    def update_step(self, index: int, *, status: str, evidence: str = "") -> bool:
        st = (status or "").strip().lower()
        if st not in ("pending", "in_progress", "done", "skipped", "blocked"):
            return False
        for it in self.items:
            if it.index == int(index):
                it.status = st
                if evidence:
                    it.evidence = evidence.strip()[:140]
                return True
        return False

    def set_variables(self, kv: dict[str, Any]) -> None:
        for k, v in (kv or {}).items():
            key = str(k).strip()[:40]
            if key and len(self.variables) < 20:
                self.variables[key] = str(v)[:240]

    def incomplete_items(self) -> list[SubtaskItem]:
        return [it for it in self.items if it.status in ("pending", "in_progress")]

    def format_block(self) -> str:
        if not self.items and not self.variables:
            return ""
        lines: list[str] = []
        if self.items:
            lines.append("Sub-task checklist:")
            for it in self.items:
                crit = f" (verify: {it.success_criteria})" if it.success_criteria else ""
                ev = f" -> {it.evidence}" if it.evidence else ""
                lines.append(f"  {it.index}. [{it.status}] {it.description}{crit}{ev}")
        if self.variables:
            pairs = ", ".join(f"{k}={v!r}" for k, v in list(self.variables.items())[:8])
            lines.append(f"Working memory variables: {pairs}")
        return "\n".join(lines)


@dataclass
class StepRecord:
    step_idx: int
    action: str
    ok: bool
    summary: str
    obs_hash_before: str = ""
    obs_hash_after: str = ""


@dataclass
class TaskBlackboard:
    """Shared long-horizon working memory: goal, sub-task plan, variables, foreground state, and dedup ledger."""

    task_id: str
    goal: str
    target_device: str
    platform: str
    mode: str
    foreground_app: str = ""
    last_obs_hash: str = ""
    last_element_count: int = 0
    typed_texts: set[str] = field(default_factory=set)
    action_counts: dict[str, int] = field(default_factory=dict)
    steps: list[StepRecord] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    plan: SubtaskPlan = field(default_factory=SubtaskPlan)
    stagnant_turns: int = 0
    state_changing_actions: int = 0

    def record_observation(self, *, foreground_app: str, elements: list[dict[str, Any]], frame_jpeg: bytes | None) -> str:
        self.foreground_app = (foreground_app or self.foreground_app).strip()
        self.last_element_count = len(elements)
        h = hashlib.sha256()
        h.update(self.foreground_app.encode("utf-8", errors="ignore"))
        for el in elements[:40]:
            h.update(f"|{el.get('n')}:{el.get('role')}:{el.get('name')}".encode("utf-8", errors="ignore"))
        if frame_jpeg:
            h.update(len(frame_jpeg).to_bytes(8, "big", signed=False))
            h.update(frame_jpeg[::64][:512])
        digest = h.hexdigest()[:16]
        self.last_obs_hash = digest
        return digest

    def record_typed(self, text: str) -> None:
        norm = (text or "").strip().lower()
        if norm:
            self.typed_texts.add(norm)

    def has_typed(self, text: str) -> bool:
        norm = (text or "").strip().lower()
        return bool(norm and norm in self.typed_texts)

    def note_action(
        self,
        sig: str,
        *,
        step_idx: int,
        ok: bool,
        summary: str,
        obs_before: str = "",
        obs_after: str = "",
        mutating: bool = True,
    ) -> int:
        count = self.action_counts.get(sig, 0) + 1
        self.action_counts[sig] = count
        if ok and mutating:
            self.state_changing_actions += 1
        self.steps.append(StepRecord(step_idx=step_idx, action=sig, ok=ok, summary=summary[:180], obs_hash_before=obs_before, obs_hash_after=obs_after))
        if ok and summary:
            self.facts.append(summary[:160])
        return count

    def digest_block(self) -> str:
        lines = [
            f"[BLACKBOARD] Goal: {self.goal[:240]} | Target: {self.target_device} ({self.platform}) | Mode: {self.mode}",
        ]
        if self.foreground_app:
            lines.append(f"Active foreground app: {self.foreground_app} (elements={self.last_element_count})")
        plan_txt = self.plan.format_block()
        if plan_txt:
            lines.append(plan_txt)
        if self.typed_texts:
            lines.append(f"Already typed in this task (DO NOT re-type): {sorted(self.typed_texts)[:5]}")
        if self.facts:
            lines.append("Verified facts so far: " + " ; ".join(self.facts[-5:]))
        return "\n".join(lines)


@dataclass(frozen=True)
class ReflectionVerdict:
    status: str  # "continue" | "nudge" | "shift_strategy" | "force_done" | "abort_loop"
    tier: int = 0  # 0=none, 1=tactical nudge, 2=strategy shift, 3=escalate/stop
    note: str = ""


class ReflectionEngine:
    """GUI-Pro / Agent-S3 Three-Tier Loop Breaker inspecting repeats and screen stagnation."""

    def __init__(self, *, max_same_action: int = 2, max_stagnant_turns: int = 3) -> None:
        self.max_same_action = max(2, int(max_same_action))
        self.max_stagnant_turns = max(2, int(max_stagnant_turns))

    def reflect(
        self,
        board: TaskBlackboard,
        *,
        action_sig: str,
        action_ok: bool,
        obs_before: str = "",
        obs_after: str = "",
        last_message: str = "",
    ) -> ReflectionVerdict:
        repeats = board.action_counts.get(action_sig, 0)

        if not action_ok:
            if repeats >= self.max_same_action + 2:
                return ReflectionVerdict(
                    status="abort_loop",
                    tier=3,
                    note=f"Stopped repeated failing loop on `{action_sig}` ({repeats}x): {last_message[:140]}",
                )
            if repeats >= self.max_same_action + 1:
                return ReflectionVerdict(
                    status="shift_strategy",
                    tier=2,
                    note=(
                        f"[LOOP-BREAKER TIER 2] `{action_sig}` failed {repeats} times. "
                        "SWITCH STRATEGY NOW: if UIA `#N` failed, call `look(want=\"both\")` + `zoom(...)` and use direct "
                        "mouse/keyboard (`click X Y`, `double X Y`, `press ...`); if a tool failed, try an AppAdapter or keyboard shortcut."
                    ),
                )
            if repeats >= self.max_same_action:
                return ReflectionVerdict(
                    status="nudge",
                    tier=1,
                    note=(
                        f"[LOOP-BREAKER TIER 1] Action `{action_sig}` failed {repeats} times ({last_message[:120]}). "
                        'Do NOT repeat the exact same call. Call `look(want="both")` to inspect the screen or adjust parameters.'
                    ),
                )
            return ReflectionVerdict(status="continue", tier=0)

        # Action succeeded — prevent repeating already-completed mutating actions
        if repeats >= self.max_same_action:
            if action_sig.startswith(("act:type", "tool:adapter.notepad", "tool:launch_app", "tool:app_action")) and not board.plan.incomplete_items():
                return ReflectionVerdict(
                    status="force_done",
                    tier=3,
                    note=f"Completed: {last_message or 'Requested action already succeeded.'}",
                )
            return ReflectionVerdict(
                status="shift_strategy",
                tier=2,
                note=(
                    f"[LOOP-BREAKER TIER 2] You already ran `{action_sig}` {repeats} times successfully. "
                    "Advance to the next unfinished sub-task, or call `done(summary=...)` immediately if the goal is complete."
                ),
            )

        if obs_before and obs_after and obs_before == obs_after:
            board.stagnant_turns += 1
            if board.stagnant_turns >= self.max_stagnant_turns + 2:
                return ReflectionVerdict(
                    status="abort_loop",
                    tier=3,
                    note="Stopped: screen state stayed unchanged for 5 consecutive turns; ask user or inspect manually.",
                )
            if board.stagnant_turns >= self.max_stagnant_turns:
                return ReflectionVerdict(
                    status="shift_strategy",
                    tier=2,
                    note=(
                        "[LOOP-BREAKER TIER 2] Screen did not change across recent actions. "
                        'Call `look(want="both")` + `zoom(...)`, click the target window to focus it, or switch to keyboard shortcuts / structured tools.'
                    ),
                )
        else:
            board.stagnant_turns = 0

        return ReflectionVerdict(status="continue", tier=0)


@dataclass(frozen=True)
class VerificationVerdict:
    approved: bool
    reason: str = ""
    feedback_prompt: str = ""


class CompletionVerifier:
    """GUI-Pro / GADE-ARM Completion Judge: checks sub-task checklist & verifier model before Done."""

    async def verify_before_done(
        self,
        *,
        board: TaskBlackboard,
        proposed_summary: str,
        provider: Any = None,
        use_model_judge: bool = False,
    ) -> VerificationVerdict:
        # 1. Deterministic sub-task checklist completeness gate
        remaining = board.plan.incomplete_items()
        if remaining:
            rem_lines = "; ".join(f"{it.index}. {it.description}" for it in remaining[:4])
            return VerificationVerdict(
                approved=False,
                reason=f"{len(remaining)} planned sub-task(s) still incomplete",
                feedback_prompt=(
                    f"[VERIFIER] Cannot finish yet — {len(remaining)} sub-task(s) are still pending/in_progress: {rem_lines}. "
                    "Complete them (or mark them done/skipped via `plan(...)` with verified evidence) before calling `done()`."
                ),
            )

        # 2. Optional model-based verifier pass (runs only when explicitly enabled on multi-step state-changing tasks)
        if use_model_judge and provider is not None and board.state_changing_actions >= 2 and hasattr(provider, "decide"):
            try:
                dec = await provider.decide(
                    prompt=(
                        f"Verify task completion. Goal: {board.goal}. "
                        f"Proposed done summary: {proposed_summary}. "
                        "Set step_done=true ONLY if the recorded facts show the goal was satisfied."
                    ),
                    context={
                        "foreground_app": board.foreground_app,
                        "action_succeeded": True,
                        "has_remaining_steps": bool(remaining),
                        "facts": board.facts[-6:],
                        "variables": board.plan.variables,
                    },
                )
                if not bool(getattr(dec, "step_done", True)):
                    why = str(getattr(dec, "reason", "") or "Verifier indicates goal may be incomplete.")
                    return VerificationVerdict(
                        approved=False,
                        reason=why,
                        feedback_prompt=(
                            f"[VERIFIER] Completion check flagged a possible gap ({why}). "
                            'Verify the screen with `look(want="both")` or finish any missing constraint, then call `done()`.'
                        ),
                    )
            except Exception:
                pass

        return VerificationVerdict(approved=True, reason="verified")


class TrajectoryCompactor:
    """Agent-S3 / Anthropic-style trajectory window compactor preserving recent turns + blackboard."""

    def __init__(self, *, max_messages: int = 14) -> None:
        self.max_messages = max(6, int(max_messages))

    def compact(self, messages: list[dict[str, Any]], board: TaskBlackboard) -> list[dict[str, Any]]:
        if len(messages) <= self.max_messages:
            return messages
        head = messages[:1]
        tail = messages[-(self.max_messages - 2) :]
        summary_msg = {
            "role": "user",
            "text": board.digest_block() + "\n(Earlier intermediate turns compacted; continue from the current screen & sub-task checklist.)",
        }
        return head + [summary_msg] + tail


def annotate_set_of_mark(
    frame_jpeg: bytes,
    elements: list[dict[str, Any]],
    *,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    origin_x: int = 0,
    origin_y: int = 0,
    max_tags: int = 40,
) -> bytes:
    """UFO2 Set-of-Mark: draws `#N` labels on a screenshot copy (used in guide/background; skipped in clean drive mode)."""
    if not frame_jpeg or not elements:
        return frame_jpeg
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return frame_jpeg
    try:
        im = Image.open(io.BytesIO(frame_jpeg)).convert("RGB")
        draw = ImageDraw.Draw(im)
        sx, sy = max(0.01, float(scale_x)), max(0.01, float(scale_y))
        tagged = 0
        for el in elements:
            if tagged >= max_tags:
                break
            if not isinstance(el, dict) or el.get("secure"):
                continue
            r = el.get("rect")
            n = el.get("n")
            if not isinstance(r, dict) or n is None:
                continue
            x = int(round((int(r.get("x", 0)) - origin_x) / sx))
            y = int(round((int(r.get("y", 0)) - origin_y) / sy))
            w = max(4, int(round(int(r.get("w", 0)) / sx)))
            h = max(4, int(round(int(r.get("h", 0)) / sy)))
            if x >= im.width or y >= im.height or (x + w) <= 0 or (y + h) <= 0:
                continue
            x1, y1 = max(0, x), max(0, y)
            x2, y2 = min(im.width - 1, x + w), min(im.height - 1, y + h)
            draw.rectangle((x1, y1, x2, y2), outline=(56, 189, 248), width=2)
            tag = f"#{n}"
            tw, th = 8 * len(tag) + 6, 14
            ty1 = max(0, y1 - th)
            draw.rectangle((x1, ty1, min(im.width - 1, x1 + tw), min(im.height - 1, ty1 + th)), fill=(15, 23, 42))
            draw.text((x1 + 3, ty1 + 1), tag, fill=(255, 255, 255))
            tagged += 1
        if tagged == 0:
            return frame_jpeg
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=70, optimize=False)
        return buf.getvalue()
    except Exception:
        return frame_jpeg


def crop_zoom_region(frame_jpeg: bytes, x: int, y: int, w: int, h: int, *, upscale: float = 2.0) -> bytes | None:
    """Anthropic 2026 Computer-Use Zoom action: crops & upscales a dense UI region for pinpoint mouse control."""
    if not frame_jpeg:
        return None
    try:
        from PIL import Image
    except Exception:
        return None
    try:
        im = Image.open(io.BytesIO(frame_jpeg)).convert("RGB")
        x1 = max(0, min(im.width - 1, int(x)))
        y1 = max(0, min(im.height - 1, int(y)))
        x2 = max(x1 + 16, min(im.width, x1 + max(16, int(w))))
        y2 = max(y1 + 16, min(im.height, y1 + max(16, int(h))))
        cropped = im.crop((x1, y1, x2, y2))
        factor = max(1.0, min(3.0, float(upscale)))
        out_w = min(1280, max(64, int(round(cropped.width * factor))))
        out_h = min(1280, max(64, int(round(cropped.height * factor))))
        zoomed = cropped.resize((out_w, out_h), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        zoomed.save(buf, format="JPEG", quality=80, optimize=False)
        return buf.getvalue()
    except Exception:
        return None
