"""Protocol ai.v1 validator, replay guard, and 13-byte binary frame codecs."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import struct
import time
from typing import Any, Callable

import jsonschema

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "protocol" / "assistant-protocol.v1.json"

BINARY_HEADER_FORMAT = ">BdI"
BINARY_HEADER_SIZE = struct.calcsize(BINARY_HEADER_FORMAT)  # 13 bytes
KIND_SCREEN_FRAME = 1
KIND_AUDIO_IN = 2
KIND_VOICE_OUT = 3
VALID_BINARY_KINDS = {KIND_SCREEN_FRAME, KIND_AUDIO_IN, KIND_VOICE_OUT}

MAX_TASK_TEXT_CHARS = 4000
MAX_FRAME_LONG_EDGE_PX = 1280
HUB_FRAME_RING_SIZE = 8
MAX_AUDIO_CLIP_SECONDS = 30
MAX_AUDIO_IN_BYTES = 16000 * 2 * MAX_AUDIO_CLIP_SECONDS  # 960,000 bytes PCM16 16kHz mono
MAX_MSGS_PER_SECOND = 10
REMOTE_TASK_MAX_SKEW_S = 30.0


class ProtocolError(ValueError):
    """Raised when an ai.v1 JSON envelope or binary frame fails validation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def load_protocol_schema(path: Path = SCHEMA_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


_SCHEMA_CACHE: dict[str, Any] | None = None
_VALIDATOR_CACHE: jsonschema.Draft202012Validator | None = None


def get_validator() -> jsonschema.Draft202012Validator:
    global _SCHEMA_CACHE, _VALIDATOR_CACHE
    if _VALIDATOR_CACHE is None:
        _SCHEMA_CACHE = load_protocol_schema()
        jsonschema.Draft202012Validator.check_schema(_SCHEMA_CACHE)
        _VALIDATOR_CACHE = jsonschema.Draft202012Validator(_SCHEMA_CACHE)
    return _VALIDATOR_CACHE


def is_assistant_message_type(msg_type: Any) -> bool:
    return isinstance(msg_type, str) and (msg_type.startswith("ai.") or msg_type.startswith("node."))


class ReplayGuard:
    """Tracks message ids and enforces 30-second clock skew on remote task starts."""

    def __init__(
        self,
        *,
        max_skew_s: float = REMOTE_TASK_MAX_SKEW_S,
        ttl_s: float = 300.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.max_skew_s = max_skew_s
        self.ttl_s = ttl_s
        self._clock = clock or time.time
        self._seen: dict[str, float] = {}

    def check(self, envelope: dict[str, Any], *, is_remote: bool = False) -> None:
        msg_id = str(envelope.get("id", ""))
        now = float(self._clock())

        if len(self._seen) > 2048:
            cutoff = now - self.ttl_s
            self._seen = {k: ts for k, ts in self._seen.items() if ts >= cutoff}

        prev = self._seen.get(msg_id)
        if prev is not None and (now - prev) <= self.ttl_s:
            raise ProtocolError("replay_rejected", f"Duplicate message id {msg_id!r}")

        if is_remote and envelope.get("type") == "ai.task.start":
            msg_ts = float(envelope.get("ts", 0.0))
            if abs(now - msg_ts) > self.max_skew_s:
                raise ProtocolError(
                    "stale_timestamp",
                    f"Remote ai.task.start timestamp skew exceeds {self.max_skew_s:.0f}s",
                )

        self._seen[msg_id] = now


def validate_envelope(
    envelope: dict[str, Any],
    *,
    replay_guard: ReplayGuard | None = None,
    is_remote: bool = False,
) -> dict[str, Any]:
    """Validates an ai.v1 envelope against assistant-protocol.v1.json and optional replay rules."""
    if not isinstance(envelope, dict):
        raise ProtocolError("bad_schema", "Message must be a JSON object")
    validator = get_validator()
    errors = sorted(validator.iter_errors(envelope), key=lambda e: list(e.path))
    if errors:
        err = errors[0]
        path = ".".join(str(p) for p in err.path) or "<root>"
        raise ProtocolError("bad_schema", f"Schema validation failed at {path}: {err.message}")
    if replay_guard is not None:
        replay_guard.check(envelope, is_remote=is_remote)
    return envelope


def make_envelope(
    msg_type: str,
    msg_id: str,
    data: dict[str, Any],
    *,
    session: str = "",
    ts: float | None = None,
    validate: bool = True,
) -> dict[str, Any]:
    env = {
        "type": msg_type,
        "id": msg_id,
        "session": session,
        "ts": float(time.time() if ts is None else ts),
        "data": dict(data),
    }
    if validate:
        validate_envelope(env)
    return env


@dataclass(frozen=True)
class BinaryFrame:
    kind: int
    ts: float
    seq: int
    payload: bytes


def encode_binary_frame(kind: int, ts: float, seq: int, payload: bytes) -> bytes:
    if kind not in VALID_BINARY_KINDS:
        raise ProtocolError("bad_binary_kind", f"Unknown binary frame kind {kind!r}")
    if seq < 0 or seq > 0xFFFFFFFF:
        raise ProtocolError("bad_binary_seq", f"Sequence out of uint32 range: {seq}")
    if ts < 0:
        raise ProtocolError("bad_binary_ts", f"Negative timestamp: {ts}")
    raw = bytes(payload)
    if kind == KIND_AUDIO_IN and len(raw) > MAX_AUDIO_IN_BYTES:
        raise ProtocolError("audio_too_large", "Audio clip exceeds 30s PCM16 16kHz limit")
    header = struct.pack(BINARY_HEADER_FORMAT, kind, float(ts), int(seq))
    return header + raw


def decode_binary_frame(raw: bytes | bytearray) -> BinaryFrame:
    data = bytes(raw)
    if len(data) < BINARY_HEADER_SIZE:
        raise ProtocolError("bad_binary_frame", "Binary frame shorter than 13-byte header")
    kind, ts, seq = struct.unpack(BINARY_HEADER_FORMAT, data[:BINARY_HEADER_SIZE])
    if kind not in VALID_BINARY_KINDS:
        raise ProtocolError("bad_binary_kind", f"Unknown binary frame kind {kind!r}")
    payload = data[BINARY_HEADER_SIZE:]
    if kind == KIND_AUDIO_IN and len(payload) > MAX_AUDIO_IN_BYTES:
        raise ProtocolError("audio_too_large", "Audio clip exceeds 30s PCM16 16kHz limit")
    return BinaryFrame(kind=kind, ts=ts, seq=seq, payload=payload)
