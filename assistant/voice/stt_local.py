"""Freefall-style `--stt whisper-local` client with strict loopback-only policy."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

try:
    import httpx
except ImportError:  # pragma: no cover - optional when running offline/local/CLI
    httpx = None  # type: ignore[assignment]

from assistant.providers.base import ProviderError, TranscriptionResult
from assistant.providers.gemini import pcm16_to_wav


class WhisperLoopbackPolicyError(ValueError):
    """Raised if a whisper-local URL attempts to leave loopback."""


def validate_loopback_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean:
        raise WhisperLoopbackPolicyError("whisper-local URL is empty.")
    parsed = urlparse(clean)
    if (parsed.scheme or "").lower() != "http":
        raise WhisperLoopbackPolicyError(f"whisper-local requires http:// loopback URL (got {parsed.scheme!r}).")
    host = (parsed.hostname or "").strip()
    if host not in ("127.0.0.1", "::1"):
        raise WhisperLoopbackPolicyError(f"whisper-local only allows literal 127.0.0.1 or ::1 (refused host {host!r}).")
    return clean


class LocalWhisperSTT:
    def __init__(
        self,
        url: str = "http://127.0.0.1:8178/inference",
        *,
        timeout_s: float = 20.0,
        transport: Any = None,
    ) -> None:
        self.url = validate_loopback_url(url)
        self.timeout_s = float(timeout_s)
        self._transport = transport

    async def transcribe(
        self,
        *,
        audio_pcm16: bytes,
        sample_rate: int = 16000,
        language_hint: str = "auto",
    ) -> TranscriptionResult:
        validated = validate_loopback_url(self.url)
        if httpx is None:
            raise ProviderError("httpx is required for whisper-local (`pip install httpx`).", code="missing_dependency")
        wav_bytes = pcm16_to_wav(audio_pcm16, sample_rate=sample_rate, channels=1)
        files = {"file": ("audio.wav", wav_bytes, "audio/wav")}
        data = {"response_format": "json"}
        if language_hint and language_hint not in ("auto", "hinglish"):
            data["language"] = language_hint
        kwargs: dict[str, Any] = {"timeout": self.timeout_s, "follow_redirects": False, "trust_env": False}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        try:
            async with httpx.AsyncClient(**kwargs) as client:
                resp = await client.post(validated, data=data, files=files)
                if 300 <= resp.status_code < 400:
                    raise ProviderError("whisper-local refused HTTP redirect for privacy.", code="stt_redirect_blocked")
                if resp.status_code >= 400:
                    raise ProviderError(f"whisper-local HTTP {resp.status_code}", code="stt_error")
                ct = (resp.headers.get("content-type") or "").lower()
                if "json" in ct:
                    parsed = resp.json()
                    return TranscriptionResult(
                        text=str(parsed.get("text") or "").strip(),
                        language=str(parsed.get("language") or language_hint or "en").strip().lower() or "en",
                    )
                return TranscriptionResult(text=resp.text.strip(), language=language_hint if language_hint != "auto" else "en")
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"whisper-local unreachable at {validated}: {exc}", code="stt_unreachable", retryable=True) from exc
