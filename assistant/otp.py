"""Shared OTP / verification-code masking & redaction (PC + Phone Link + Assistant).

Implements docs/OTP_MASKING.md so message previews, notifications, thread views,
activity logs, planner context, and TTS use one consistent implementation.
"""
from __future__ import annotations

import re

_OTP_CTX_RE = re.compile(
    r"(?:(?:\b(?:otp|one[\s-]*time(?:\s+(?:password|passcode|code))?|verification(?:\s+code)?|"
    r"verify|verified|security\s+code|auth(?:entication)?\s+code|passcode|login(?:\s+code)?|"
    r"log\s+in|sign[\s-]*in|2fa|mfa|pin|cvv|code|kod|satyapan)\b)"
    r"|(?:ओटीपी|कोड|पिन|पासकोड|सत्यापन|वेरिफिकेशन|वेरिफाई|लॉगिन|प्रमाणीकरण))",
    re.IGNORECASE,
)

_OTP_PREFIXED_RE = re.compile(r"\b([A-Za-z]-)(\d{4,8})\b")

_OTP_CANDIDATE_RE = re.compile(r"\b(?:\d{3}[\s-]\d{3}|\d{4,8})\b")

_PROTECTED_PATTERNS = (
    # Currency / bank amounts
    re.compile(
        r"(?:rs\.?|inr|usd|eur|gbp|mrp|₹|\$|€|£|"
        r"\b(?:amount|amt|bal(?:ance)?|paid|debited|credited|spent|bill|total)\b)"
        r"\s*[-:]?\s*\d[\d,]*(?:\.\d+)?",
        re.IGNORECASE,
    ),
    # Comma-formatted or decimal numbers
    re.compile(r"\b\d{1,3}(?:,\d{2,3})+(?:\.\d+)?\b|\b\d+\.\d+\b"),
    # Order, tracking, reference, invoice, account/card IDs
    re.compile(
        r"(?:\b(?:order(?:\s*(?:id|no\.?|#))?|ref(?:erence)?(?:\s*(?:id|no\.?))?|"
        r"txn(?:\s*(?:id|no\.?))?|utr|awb|tracking|invoice|ticket|case|a/c|account|card)\b"
        r"\s*[:#-]?\s*(?:xx+)?\d[\d-]*)|(?:#\s*\d{4,10}\b)|(?:\bxx\d{4,8}\b)",
        re.IGNORECASE,
    ),
    # Dates, times, and 4-digit years
    re.compile(
        r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b|\b\d{1,2}[-/]\d{1,2}[-/]\d{2,4}\b|"
        r"\b\d{1,2}:\d{2}(?::\d{2})?\b|\b(?:19|20)\d{2}\b|"
        r"\b\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+(?:19|20)?\d{2,4}\b",
        re.IGNORECASE,
    ),
    # Phone numbers (9+ digits with optional country/area separators or explicit phone prefix)
    re.compile(
        r"(?:\+\d{1,3}[\s-]?)?\(?\d{2,5}\)?[\s-]\d{3,5}[\s-]?\d{4,8}\b|"
        r"\b\d{9,14}\b|"
        r"\b(?:call|tel|mob|mobile|phone|ph|helpline|toll\s*free|contact)\b[\s:+-]*[\d\s()-]{6,18}",
        re.IGNORECASE,
    ),
    # Hardware / time / metric units
    re.compile(r"\b\d{1,8}\s*(?:mb|gb|kb|tb|hz|mhz|ghz|ms|px|dp|mah|km|kg|mins?|hrs?|sec)\b", re.IGNORECASE),
)


def _overlaps_any(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(start < se and end > ss for ss, se in spans)


def _has_nearby_context(text: str, start: int, end: int, window: int = 44) -> bool:
    left = max(0, start - window)
    right = min(len(text), end + window)
    return bool(_OTP_CTX_RE.search(text[left:right]))


def mask_otp_text(
    text: str,
    *,
    context_required: bool = False,
    fixed_token: str | None = None,
) -> str:
    """Masks OTP / verification codes per docs/OTP_MASKING.md.

    Args:
        text: Input string.
        context_required: When False (default for previews/notifications/SMS),
            standalone verification-code patterns are masked even without a
            context word, while protected entities (currency, dates, phones,
            order/ref IDs, units) are preserved. When True (planner/telemetry),
            numeric codes require a nearby OTP context keyword.
        fixed_token: Replacement token (e.g. '[REDACTED_OTP]') or None for bullets.
    """
    raw = str(text or "")
    if not raw:
        return ""

    protected: list[tuple[int, int]] = []
    for pat in _PROTECTED_PATTERNS:
        for m in pat.finditer(raw):
            protected.append((m.start(), m.end()))

    replacements: list[tuple[int, int, str]] = []

    # 1. Prefixed codes like G-123456
    for m in _OTP_PREFIXED_RE.finditer(raw):
        d_start, d_end = m.start(2), m.end(2)
        if _overlaps_any(d_start, d_end, protected):
            continue
        rep = fixed_token if fixed_token is not None else ("•" * (d_end - d_start))
        replacements.append((d_start, d_end, rep))

    # 2. Numeric / spaced candidates (4-8 digits or 3+3 spaced/hyphenated)
    for m in _OTP_CANDIDATE_RE.finditer(raw):
        c_start, c_end = m.start(), m.end()
        if _overlaps_any(c_start, c_end, protected):
            continue
        if _overlaps_any(c_start, c_end, [(s, e) for s, e, _ in replacements]):
            continue
        if context_required and not _has_nearby_context(raw, c_start, c_end):
            continue
        rep = fixed_token if fixed_token is not None else ("•" * (c_end - c_start))
        replacements.append((c_start, c_end, rep))

    if not replacements:
        return raw

    replacements.sort(key=lambda item: item[0])
    out: list[str] = []
    cursor = 0
    for s, e, rep in replacements:
        if s < cursor:
            continue
        out.append(raw[cursor:s])
        out.append(rep)
        cursor = e
    out.append(raw[cursor:])
    return "".join(out)
