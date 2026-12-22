"""Continuous conversation session state, follow-up window, and spoken-progress throttling."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Callable

from assistant.audit import redact_otp

DEFAULT_FOLLOW_UP_WINDOW_S = 8.0
DEFAULT_PROGRESS_INTERVAL_S = 5.0

_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_TASK_ID_RE = re.compile(r"\b(?:task|sess|req|cfm|err)-[0-9a-z_-]{4,}\b", re.IGNORECASE)
_SECRET_KV_RE = re.compile(
    r"\b(?:token|api[_-]?key|secret|password|pin|auth|bearer)\s*[:=]\s*[^\s,;]+",
    re.IGNORECASE,
)


def sanitize_spoken_progress(text: str) -> str:
    """Removes OTPs, UUIDs, internal task/session IDs, and secret values before speaking progress."""
    cleaned = redact_otp(str(text or "").strip())
    cleaned = _SECRET_KV_RE.sub("", cleaned)
    cleaned = _UUID_RE.sub("", cleaned)
    cleaned = _TASK_ID_RE.sub("", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" .:-,;")
    return cleaned


@dataclass
class ConversationSession:
    """Tracks one continuous voice <-> text <-> phone session and its follow-up listening window."""

    session_id: str
    follow_up_window_s: float = DEFAULT_FOLLOW_UP_WINDOW_S
    progress_interval_s: float = DEFAULT_PROGRESS_INTERVAL_S
    active_task_id: str | None = None
    last_origin: str = "text"
    follow_up_until: float = 0.0
    last_reply_ts: float = 0.0
    last_progress_speak_ts: float = 0.0
    turn_count: int = 0
    _clock: Callable[[], float] = time.monotonic

    def _now(self, now: float | None) -> float:
        return float(self._clock()) if now is None else float(now)

    def set_active_task(self, task_id: str | None, *, origin: str | None = None) -> None:
        self.active_task_id = task_id or None
        if origin:
            self.last_origin = origin
        self.turn_count += 1

    def clear_active_task(self, task_id: str | None = None) -> None:
        if task_id is None or self.active_task_id == task_id:
            self.active_task_id = None

    def open_follow_up(self, *, now: float | None = None) -> bool:
        """Open follow-up listening window after a reply. Returns False when disabled (0)."""
        cur = self._now(now)
        self.last_reply_ts = cur
        win = max(0.0, float(self.follow_up_window_s))
        if win <= 0.0:
            self.follow_up_until = 0.0
            return False
        self.follow_up_until = cur + win
        return True

    def in_follow_up(self, *, now: float | None = None) -> bool:
        if self.follow_up_until <= 0.0 or float(self.follow_up_window_s) <= 0.0:
            return False
        cur = self._now(now)
        if cur >= self.follow_up_until:
            self.follow_up_until = 0.0
            return False
        return True

    def close_follow_up(self) -> None:
        self.follow_up_until = 0.0

    def remaining_follow_up_s(self, *, now: float | None = None) -> float:
        if not self.in_follow_up(now=now):
            return 0.0
        return max(0.0, self.follow_up_until - self._now(now))

    def should_speak_progress(self, text: str, *, now: float | None = None) -> str | None:
        """Return sanitized text if >= progress_interval_s elapsed since last spoken progress."""
        sanitized = sanitize_spoken_progress(text)
        if not sanitized:
            return None
        cur = self._now(now)
        if self.last_progress_speak_ts > 0.0 and (cur - self.last_progress_speak_ts) < max(0.5, float(self.progress_interval_s)):
            return None
        self.last_progress_speak_ts = cur
        return sanitized
