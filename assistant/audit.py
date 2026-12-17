"""Assistant audit log (rotated JSONL + ActivityRecorder) and OTP/prompt-injection sanitization."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
from typing import Any

from assistant.config import redact_secret

DEFAULT_AUDIT_PATH = Path.home() / ".remote_pc_assistant_audit.jsonl"

_OTP_NEARBY_RE = re.compile(
    r"(?i)(?:(?:\b(?:otp|one[- ]?time(?: password| passcode| code)?|verification(?: code)?|security code|auth(?:entication)? code|passcode|login code|pin)\b[^\d\n]{0,36}?)(?P<code1>\b\d{4,8}\b))"
    r"|(?:(?P<code2>\b\d{4,8}\b)(?:[^\w\n]{0,36}?\b(?:is your )?(?:otp|one[- ]?time(?: password| passcode| code)?|verification(?: code)?|security code|passcode)\b))",
)

_ROLE_TAG_RE = re.compile(
    r"(?i)(?:<\|/?(?:im_start|im_end|system|user|assistant|tool|endoftext)\|>"
    r"|</?tool_output_untrusted>"
    r"|</?untrusted_data[^>]*>"
    r"|</?(?:system|assistant|developer|instructions)>"
    r"|\[/?INST\]"
    r"|^\s*#{1,4}\s*(?:system|instruction|assistant|developer)\s*:)"
    r"|```",
    re.MULTILINE,
)

_BINARY_KEYS = frozenset({"frame_jpeg", "frame", "frames", "audio_pcm16", "pcm16", "wav_bytes", "bytes", "raw_typed_secret"})


def redact_otp(text: str) -> str:
    """Redacts 4-to-8 digit verification/OTP codes near OTP keywords."""
    if not text:
        return ""

    def _sub(match: re.Match[str]) -> str:
        whole = match.group(0)
        code = match.group("code1") or match.group("code2")
        if not code:
            return whole
        return whole.replace(code, "[REDACTED_OTP]")

    return _OTP_NEARBY_RE.sub(_sub, text)


def strip_role_imitation(text: str) -> str:
    """Removes sequences that imitate prompt role tags, tool delimiters, or fenced blocks."""
    if not text:
        return ""
    return _ROLE_TAG_RE.sub("[filtered]", text)


def sanitize_untrusted_text(
    text: str,
    *,
    source: str = "screen",
    max_chars: int = 3500,
    redact_otp_codes: bool = True,
    api_key: str | None = None,
) -> str:
    """Sanitizes untrusted screen/SMS/notification/tool text before feeding it to Gemini."""
    cleaned = redact_secret(str(text or ""), api_key)
    if redact_otp_codes:
        cleaned = redact_otp(cleaned)
    cleaned = strip_role_imitation(cleaned)
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars] + f"\n...[truncated {len(cleaned) - max_chars} chars]"
    safe_source = re.sub(r"[^a-zA-Z0-9_.-]", "_", source or "untrusted")
    return f'<untrusted_data source="{safe_source}">\n{cleaned}\n</untrusted_data>'


def _sanitize_audit_value(val: Any, *, key_name: str = "", api_key: str | None = None, redact_otp_codes: bool = True) -> Any:
    k_low = key_name.lower()
    if k_low in _BINARY_KEYS:
        if isinstance(val, (bytes, bytearray)):
            return f"<{len(val)} bytes omitted>"
        return "<omitted>"
    if k_low in ("password", "pin", "secret", "token", "api_key", "key", "cvv", "typed_text"):
        return "<redacted>"
    if isinstance(val, (bytes, bytearray)):
        return f"<{len(val)} bytes omitted>"
    if isinstance(val, str):
        s = redact_secret(val, api_key)
        if redact_otp_codes:
            s = redact_otp(s)
        return s[:600] + ("..." if len(s) > 600 else "")
    if isinstance(val, dict):
        return {
            str(k): _sanitize_audit_value(v, key_name=str(k), api_key=api_key, redact_otp_codes=redact_otp_codes)
            for k, v in val.items()
        }
    if isinstance(val, (list, tuple)):
        return [
            _sanitize_audit_value(item, key_name=key_name, api_key=api_key, redact_otp_codes=redact_otp_codes)
            for item in val[:30]
        ]
    return val


class AuditLogger:
    """Thread-safe rotated JSONL audit logger with ActivityRecorder forwarding."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        activity_recorder: Any | None = None,
        max_bytes: int = 2 * 1024 * 1024,
        backup_count: int = 5,
        redact_otp_codes: bool = True,
        api_key: str | None = None,
    ) -> None:
        self.path = path or DEFAULT_AUDIT_PATH
        self.activity = activity_recorder
        self.max_bytes = max(4096, int(max_bytes))
        self.backup_count = max(1, int(backup_count))
        self.redact_otp_codes = bool(redact_otp_codes)
        self._api_key = api_key
        self._lock = threading.Lock()

    def _rotate_if_needed(self) -> None:
        if not self.path.exists():
            return
        try:
            if self.path.stat().st_size < self.max_bytes:
                return
        except OSError:
            return
        for idx in range(self.backup_count, 0, -1):
            src = self.path if idx == 1 else self.path.with_name(f"{self.path.name}.{idx - 1}")
            dst = self.path.with_name(f"{self.path.name}.{idx}")
            if src.exists():
                try:
                    if dst.exists():
                        dst.unlink()
                    src.replace(dst)
                except OSError:
                    pass

    def log(
        self,
        event: str,
        *,
        task_id: str = "",
        device_id: str = "",
        target: str = "",
        decision: str = "",
        risk: str = "",
        summary: str = "",
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        safe_summary = _sanitize_audit_value(
            summary,
            key_name="summary",
            api_key=self._api_key,
            redact_otp_codes=self.redact_otp_codes,
        )
        safe_detail = _sanitize_audit_value(
            detail or {},
            api_key=self._api_key,
            redact_otp_codes=self.redact_otp_codes,
        )
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": str(event),
            "task_id": str(task_id),
            "device_id": str(device_id),
            "target": str(target),
            "decision": str(decision),
            "risk": str(risk),
            "summary": safe_summary,
            "detail": safe_detail,
        }
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed()
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

        if self.activity is not None and safe_summary:
            try:
                self.activity.record("assistant", f"[{event}] {safe_summary}"[:220], device_id or "local")
            except Exception:
                pass
        return record

    def read_recent(self, limit: int = 100) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self._lock:
            try:
                lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                return []
        out: list[dict[str, Any]] = []
        for raw in lines[-max(1, int(limit)) :]:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    out.append(obj)
            except json.JSONDecodeError:
                continue
        return out
