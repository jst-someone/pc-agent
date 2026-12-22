"""Cognitive Brain v4 primitives: Blackboard, Reflection/Loop-Breaker, Trajectory Compaction, Set-of-Mark & Zoom.

Synthesizes proven 2025-2026 open-source desktop-agent patterns:
- Microsoft UFO2/UFO3: Shared TaskBlackboard + Set-of-Mark (#N) visual grounding overlay on frame copies.
- Simular Agent-S3: Post-action ReflectionEngine detecting stagnation/no-op/loops & TrajectoryCompactor.
- Anthropic Computer Use (2026): High-res region `zoom` inspection & batch halt-on-first-failure.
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
    r"what\s+is\s+on|look\s+at|check\s+the\s+screen|see\s+on)\b"
)


def should_auto_observe_first(text: str, *, mode: str, tools_only: bool) -> bool:
    """True when the brain should proactively observe the screen BEFORE Turn 1 inference."""
    if tools_only:
        return False
    if (mode or "").strip().lower() == "guide":
        return True
    return _VISUAL_INTENT_RE.search(text or "") is not None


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
    """UFO2-style shared task state tracking goal, screen state, typed text ledger, and history."""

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
    stagnant_turns: int = 0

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

    def note_action(self, sig: str, *, step_idx: int, ok: bool, summary: str, obs_before: str = "", obs_after: str = "") -> int:
        count = self.action_counts.get(sig, 0) + 1
        self.action_counts[sig] = count
        self.steps.append(StepRecord(step_idx=step_idx, action=sig, ok=ok, summary=summary[:180], obs_hash_before=obs_before, obs_hash_after=obs_after))
        if ok and summary:
            self.facts.append(summary[:160])
        return count

    def digest_block(self) -> str:
        lines = [
            f"[BLACKBOARD] Goal: {self.goal[:200]} | Target: {self.target_device} ({self.platform}) | Mode: {self.mode}",
        ]
        if self.foreground_app:
            lines.append(f"Active foreground app: {self.foreground_app} (elements={self.last_element_count})")
        if self.typed_texts:
            lines.append(f"Already typed in this task (DO NOT re-type): {sorted(self.typed_texts)[:4]}")
        if self.facts:
            lines.append("Verified facts so far: " + " ; ".join(self.facts[-4:]))
        return "\n".join(lines)


@dataclass(frozen=True)
class ReflectionVerdict:
    status: str  # "continue" | "nudge" | "force_done" | "abort_loop"
    note: str = ""


class ReflectionEngine:
    """Agent-S3 / Loop-Breaker reflection pass inspecting action progress, stagnation, and loops."""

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
            if repeats >= self.max_same_action:
                return ReflectionVerdict(
                    status="nudge",
                    note=(
                        f"[REFLECTION] Action `{action_sig}` failed {repeats} times ({last_message[:120]}). "
                        'Do NOT repeat the exact same call. Either call `look(want="both")` to inspect the screen, '
                        "pick a different tool/parameter, or call `done`/`ask_user` explaining what blocked you."
                    ),
                )
            return ReflectionVerdict(status="continue")

        if repeats >= self.max_same_action:
            if action_sig.startswith(("act:type", "tool:adapter.notepad", "tool:launch_app", "tool:app_action")):
                return ReflectionVerdict(
                    status="force_done",
                    note=f"Completed: {last_message or 'Requested action already succeeded.'}",
                )
            return ReflectionVerdict(
                status="nudge",
                note=(
                    f"[REFLECTION] You already ran `{action_sig}` {repeats} times successfully. "
                    "If the user's goal is satisfied, call `done(summary=...)` immediately instead of looping."
                ),
            )

        if obs_before and obs_after and obs_before == obs_after:
            board.stagnant_turns += 1
            if board.stagnant_turns >= self.max_stagnant_turns:
                return ReflectionVerdict(
                    status="nudge",
                    note=(
                        "[REFLECTION] The screen did not change across recent actions. "
                        'Call `look(want="both")` or `zoom(...)` to verify the exact target coordinates/state, '
                        "or call `done`/`ask_user` if the task is already finished or blocked."
                    ),
                )
        else:
            board.stagnant_turns = 0

        return ReflectionVerdict(status="continue")


class TrajectoryCompactor:
    """Agent-S3 / Anthropic-style trajectory window compactor keeping recent turns crisp."""

    def __init__(self, *, max_messages: int = 12) -> None:
        self.max_messages = max(6, int(max_messages))

    def compact(self, messages: list[dict[str, Any]], board: TaskBlackboard) -> list[dict[str, Any]]:
        if len(messages) <= self.max_messages:
            return messages
        head = messages[:1]
        tail = messages[-(self.max_messages - 2) :]
        summary_msg = {
            "role": "user",
            "text": board.digest_block() + "\n(Earlier intermediate turns compacted to keep focus on current screen state.)",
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
    """UFO2 / OmniParser Set-of-Mark: draws crisp `#N` labels on a copy of the screenshot JPEG."""
    if not frame_jpeg or not elements:
        return frame_jpeg
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return frame_jpeg

    try:
        im = Image.open(io.BytesIO(frame_jpeg)).convert("RGB")
        draw = ImageDraw.Draw(im)
        sx = max(0.01, float(scale_x))
        sy = max(0.01, float(scale_y))
        tagged = 0
        for el in elements:
            if tagged >= max_tags:
                break
            if not isinstance(el, dict) or el.get("secure"):
                continue
            r = el.get("rect")
            if not isinstance(r, dict):
                continue
            n = el.get("n")
            if n is None:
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
            tw = 8 * len(tag) + 6
            th = 14
            tx1 = x1
            ty1 = max(0, y1 - th)
            draw.rectangle((tx1, ty1, min(im.width - 1, tx1 + tw), min(im.height - 1, ty1 + th)), fill=(15, 23, 42))
            draw.text((tx1 + 3, ty1 + 1), tag, fill=(255, 255, 255))
            tagged += 1
        if tagged == 0:
            return frame_jpeg
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=70, optimize=False)
        return buf.getvalue()
    except Exception:
        return frame_jpeg


def crop_zoom_region(frame_jpeg: bytes, x: int, y: int, w: int, h: int, *, upscale: float = 2.0) -> bytes | None:
    """Anthropic 2026 Computer-Use Zoom action: crops & upscales a dense UI region for exact inspection."""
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
