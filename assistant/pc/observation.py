"""Phase 8.1: Unified Observation object with password/OTP redaction and cheap fingerprinting."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import time
from typing import Any, Sequence

from assistant.audit import redact_otp
from assistant.pc.uia import UIAElementRecord

_PASSWORD_ROLE_TOKENS = ("password", "pin", "secret")
_PASSWORD_NAME_TOKENS = ("password", "passcode", "passphrase", "cvv", "secret key", "api key")


def is_sensitive_element(el: UIAElementRecord) -> bool:
    """Returns True if an element is a password/secure field that must be excluded."""
    if el.secure:
        return True
    role_low = (el.role or "").lower()
    if any(tok in role_low for tok in _PASSWORD_ROLE_TOKENS):
        return True
    name_low = (el.name or "").lower()
    if "edit" in role_low or "text" in role_low or "input" in role_low:
        if any(tok in name_low for tok in _PASSWORD_NAME_TOKENS):
            return True
    return False


def _redact_text(text: str) -> str:
    if not text:
        return ""
    return redact_otp(text)


@dataclass(frozen=True)
class OcrBlock:
    """Single recognized OCR text line or block with screen/frame bounding rect."""

    text: str
    rect: tuple[int, int, int, int]  # (left, top, right, bottom)
    confidence: float = 1.0
    language: str = ""

    def redacted(self) -> "OcrBlock":
        return OcrBlock(
            text=_redact_text(self.text),
            rect=self.rect,
            confidence=self.confidence,
            language=self.language,
        )

    def to_dict(self) -> dict[str, Any]:
        l, t, r, b = self.rect
        return {
            "text": self.text,
            "rect": {"x": l, "y": t, "w": max(0, r - l), "h": max(0, b - t)},
            "confidence": round(float(self.confidence), 3),
            "language": self.language,
        }


@dataclass(frozen=True)
class ScreenMetrics:
    """Monitor geometry and DPI scaling at the time of observation."""

    monitor_id: str = "primary"
    origin_x: int = 0
    origin_y: int = 0
    width: int = 1920
    height: int = 1080
    dpi: int = 96
    scale: float = 1.0
    window_rect: tuple[int, int, int, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "monitor_id": self.monitor_id,
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
            "width": self.width,
            "height": self.height,
            "dpi": self.dpi,
            "scale": round(float(self.scale), 3),
            "window_rect": list(self.window_rect) if self.window_rect else None,
        }


@dataclass(frozen=True)
class UiaElementView:
    """Redacted view of a UIA element safe for model prompts, logs, and overlays."""

    n: int
    role: str
    name: str
    rect: tuple[int, int, int, int]
    enabled: bool = True
    secure: bool = False
    hwnd: int = 0
    patterns: tuple[str, ...] = ()
    automation_id: str = ""
    value: str = ""

    @property
    def center(self) -> tuple[int, int]:
        l, t, r, b = self.rect
        return ((l + r) // 2, (t + b) // 2)

    def to_dict(self) -> dict[str, Any]:
        l, t, r, b = self.rect
        return {
            "n": self.n,
            "role": self.role,
            "name": self.name,
            "rect": {"x": l, "y": t, "w": max(0, r - l), "h": max(0, b - t)},
            "enabled": self.enabled,
            "secure": self.secure,
            "automation_id": self.automation_id,
            "value": self.value,
        }


@dataclass(frozen=True)
class ObservationFingerprint:
    """Cheap hash pair for detecting whether UI state changed between observations."""

    uia_hash: str
    frame_thumb_hash: str = ""

    def combined(self) -> str:
        return f"{self.uia_hash}:{self.frame_thumb_hash}"


@dataclass(frozen=True)
class Observation:
    """Unified snapshot returned by the visual agent's observe step."""

    window_title: str
    process_name: str
    hwnd: int
    focused_element: UiaElementView | None
    elements: tuple[UiaElementView, ...]
    ocr_blocks: tuple[OcrBlock, ...]
    frame_bytes: bytes | None
    frame_size: tuple[int, int] | None
    metrics: ScreenMetrics
    timestamp: float
    fingerprint: ObservationFingerprint
    url_or_tab_title: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def summary_dict(self) -> dict[str, Any]:
        """Serializable summary without raw frame bytes (safe for logs/model)."""
        return {
            "window_title": self.window_title,
            "process_name": self.process_name,
            "hwnd": self.hwnd,
            "url_or_tab_title": self.url_or_tab_title,
            "focused_element": self.focused_element.to_dict() if self.focused_element else None,
            "elements": [el.to_dict() for el in self.elements],
            "ocr_blocks": [blk.to_dict() for blk in self.ocr_blocks],
            "frame_size": list(self.frame_size) if self.frame_size else None,
            "metrics": self.metrics.to_dict(),
            "timestamp": round(self.timestamp, 3),
            "fingerprint": {
                "uia_hash": self.fingerprint.uia_hash,
                "frame_thumb_hash": self.fingerprint.frame_thumb_hash,
            },
        }


def compute_uia_hash(
    window_title: str,
    process_name: str,
    elements: Sequence[UiaElementView],
    focused: UiaElementView | None = None,
) -> str:
    """Computes a deterministic SHA-256 prefix over redacted window + UIA structure."""
    payload = {
        "title": window_title,
        "process": process_name,
        "focused": focused.n if focused else None,
        "elements": [
            (e.n, e.role, e.name, e.rect, e.enabled, e.secure, e.automation_id, e.value)
            for e in elements
        ],
    }
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def compute_frame_thumb_hash(frame_bytes: bytes | None, *, sample_stride: int = 16) -> str:
    """Computes a cheap thumbnail/content hash of a downscaled frame without image deps."""
    if not frame_bytes:
        return ""
    step = max(1, sample_stride)
    # Sample evenly spaced slices plus header/length for fast change detection
    sampled = frame_bytes[::step]
    h = hashlib.sha256()
    h.update(len(frame_bytes).to_bytes(8, "big", signed=False))
    h.update(sampled[:4096])
    return h.hexdigest()[:16]


def sanitize_uia_element(
    record: UIAElementRecord,
    *,
    value: str = "",
    exclude_secure: bool = True,
) -> UiaElementView | None:
    """Converts a UIAElementRecord to a safe UiaElementView, masking OTPs & secure fields."""
    if is_sensitive_element(record):
        if exclude_secure:
            return None
        return UiaElementView(
            n=record.n,
            role=record.role,
            name="[PASSWORD_FIELD]",
            rect=record.rect,
            enabled=record.enabled,
            secure=True,
            hwnd=record.hwnd,
            patterns=(),
            automation_id=record.automation_id,
            value="",
        )
    return UiaElementView(
        n=record.n,
        role=record.role,
        name=_redact_text(record.name),
        rect=record.rect,
        enabled=record.enabled,
        secure=False,
        hwnd=record.hwnd,
        patterns=record.patterns,
        automation_id=record.automation_id,
        value=_redact_text(value),
    )


def build_observation(
    *,
    window_title: str,
    process_name: str = "",
    hwnd: int = 0,
    elements: Sequence[UIAElementRecord] = (),
    element_values: dict[int, str] | None = None,
    focused_n: int | None = None,
    ocr_blocks: Sequence[OcrBlock] = (),
    frame_bytes: bytes | None = None,
    frame_size: tuple[int, int] | None = None,
    metrics: ScreenMetrics | None = None,
    timestamp: float | None = None,
    url_or_tab_title: str = "",
    exclude_secure: bool = True,
    metadata: dict[str, Any] | None = None,
) -> Observation:
    """Builds a redacted, fingerprinted Observation snapshot.

    Password fields are excluded by default (`exclude_secure=True`) and OTP text
    is redacted across titles, element names/values, and OCR blocks.
    """
    vals = element_values or {}
    safe_title = _redact_text(window_title)
    safe_url = _redact_text(url_or_tab_title)

    safe_elements: list[UiaElementView] = []
    focused_view: UiaElementView | None = None
    for rec in elements:
        view = sanitize_uia_element(
            rec,
            value=vals.get(rec.n, ""),
            exclude_secure=exclude_secure,
        )
        if view is None:
            continue
        safe_elements.append(view)
        if focused_n is not None and rec.n == focused_n:
            focused_view = view

    safe_ocr = tuple(blk.redacted() for blk in ocr_blocks)
    el_tuple = tuple(safe_elements)
    uia_hash = compute_uia_hash(safe_title, process_name, el_tuple, focused_view)
    frame_hash = compute_frame_thumb_hash(frame_bytes)
    ts = time.time() if timestamp is None else float(timestamp)

    return Observation(
        window_title=safe_title,
        process_name=process_name,
        hwnd=hwnd,
        focused_element=focused_view,
        elements=el_tuple,
        ocr_blocks=safe_ocr,
        frame_bytes=frame_bytes,
        frame_size=frame_size,
        metrics=metrics or ScreenMetrics(),
        timestamp=ts,
        fingerprint=ObservationFingerprint(uia_hash=uia_hash, frame_thumb_hash=frame_hash),
        url_or_tab_title=safe_url,
        metadata=dict(metadata or {}),
    )


def did_change(before: Observation | None, after: Observation | None) -> bool:
    """Returns True if either the UIA hash or frame thumbnail hash changed."""
    if before is None or after is None:
        return True
    if before.fingerprint.uia_hash != after.fingerprint.uia_hash:
        return True
    if before.fingerprint.frame_thumb_hash and after.fingerprint.frame_thumb_hash:
        return before.fingerprint.frame_thumb_hash != after.fingerprint.frame_thumb_hash
    return bool(before.fingerprint.frame_thumb_hash) != bool(after.fingerprint.frame_thumb_hash)
