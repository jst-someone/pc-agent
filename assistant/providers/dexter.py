"""Freefall optional Pointer Lane client for Dexter-1 (0.8B VLA pixel grounding)."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import os
from urllib.parse import urlparse


class DexterSecurityError(ValueError):
    """Raised when a remote Dexter URL violates TLS or shared-key policy."""


@dataclass(frozen=True)
class PointResult:
    ok: bool
    x: int = 0
    y: int = 0
    confidence: float = 0.0
    reason: str = ""


def validate_dexter_url(url: str, *, shared_key: str = "") -> tuple[str, dict[str, str]]:
    clean = (url or "").strip()
    if not clean:
        raise DexterSecurityError("Dexter pointer URL is not configured.")
    parsed = urlparse(clean)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("ws", "wss"):
        raise DexterSecurityError(f"Dexter URL must use ws:// or wss:// (got {scheme!r}).")
    is_loopback = host in ("127.0.0.1", "localhost", "::1")
    allow_clear = os.environ.get("FREEFALL_DEXTER_ALLOW_CLEARTEXT", "").strip() == "1"
    if not is_loopback:
        if scheme != "wss" and not allow_clear:
            raise DexterSecurityError("Remote Dexter pointer requires wss:// (set FREEFALL_DEXTER_ALLOW_CLEARTEXT=1 to override).")
        if not (shared_key or "").strip():
            raise DexterSecurityError("Remote Dexter pointer requires FREEFALL_DEXTER_KEY / DEXTER_SERVER_KEY.")
    headers: dict[str, str] = {}
    if (shared_key or "").strip():
        headers["Authorization"] = f"Bearer {shared_key.strip()}"
        headers["X-Dexter-Key"] = shared_key.strip()
    return clean, headers


class DexterPointerClient:
    def __init__(self, url: str, *, shared_key: str = "", timeout_s: float = 10.0) -> None:
        self.url = (url or "").strip()
        self.shared_key = (shared_key or os.environ.get("FREEFALL_DEXTER_KEY") or os.environ.get("DEXTER_SERVER_KEY") or "").strip()
        self.timeout_s = float(timeout_s)

    async def point(self, instruction: str, frame_jpeg: bytes, *, width: int = 0, height: int = 0) -> PointResult:
        try:
            validated_url, headers = validate_dexter_url(self.url, shared_key=self.shared_key)
        except DexterSecurityError as exc:
            return PointResult(ok=False, reason=str(exc))
        try:
            import websockets  # type: ignore
        except ImportError:
            return PointResult(ok=False, reason="websockets package unavailable for Dexter pointer lane.")
        payload = {
            "type": "point",
            "instruction": str(instruction or "").strip(),
            "image_jpeg_b64": base64.b64encode(frame_jpeg).decode("ascii"),
            "width": int(width),
            "height": int(height),
        }
        try:
            async with websockets.connect(validated_url, additional_headers=headers or None, open_timeout=self.timeout_s) as ws:
                await ws.send(json.dumps(payload))
                data = json.loads(await ws.recv())
                if not isinstance(data, dict) or data.get("ok") is False:
                    return PointResult(ok=False, reason=str((data or {}).get("error") or "Dexter returned no point"))
                return PointResult(
                    ok=True,
                    x=int(round(float(data.get("x", 0)))),
                    y=int(round(float(data.get("y", 0)))),
                    confidence=float(data.get("confidence", 1.0)),
                    reason="dexter_vla",
                )
        except Exception as exc:
            return PointResult(ok=False, reason=f"Dexter pointer error: {exc}")
