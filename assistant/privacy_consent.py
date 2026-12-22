"""Freefall v0.3.0-style Pre-Frame Privacy Consent & Hosted Service Disclosure ledger.

Before capturing or transmitting the first screen frame, builds an exact human-readable
inventory of every hosted cloud service that will receive screen, text, or audio data
(or confirms 100% local / offline execution when using Ollama, LM Studio, whisper-local,
or fake:demo). Changing to a new cloud vendor invalidates the old consent digest so the
user is always informed before data leaves the machine.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any

from assistant.config import AssistantConfig
from assistant.providers.router import detect_default_provider_spec, parse_provider_spec

_LOCAL_VENDORS = frozenset({"local", "fake", "ollama", "lmstudio", "vllm", "whisper-local", "off", ""})

_VENDOR_DISPLAY: dict[str, tuple[str, str]] = {
    "gemini": ("Google Gemini API", "generativelanguage.googleapis.com"),
    "google": ("Google Gemini API", "generativelanguage.googleapis.com"),
    "openai": ("OpenAI API", "api.openai.com"),
    "anthropic": ("Anthropic Messages API", "api.anthropic.com"),
    "openrouter": ("OpenRouter API", "openrouter.ai"),
    "deepseek": ("DeepSeek API", "api.deepseek.com"),
    "claudecode": ("Claude Code CLI (signed-in session)", "anthropic.com"),
    "codex": ("OpenAI Codex CLI (signed-in session)", "openai.com"),
    "chatgpt": ("ChatGPT CLI (signed-in session)", "openai.com"),
}


@dataclass(frozen=True)
class HostedServiceEntry:
    role: str  # "planner" | "decider" | "stt" | "pointer"
    vendor: str
    display_name: str
    endpoint_hint: str
    data_types: tuple[str, ...]


@dataclass(frozen=True)
class ConsentDisclosure:
    services: tuple[HostedServiceEntry, ...]
    digest: str
    all_local: bool
    summary_text: str


def build_consent_disclosure(config: AssistantConfig) -> ConsentDisclosure:
    """Computes the exact list of external services receiving screen/text/audio for `config`."""
    ff = getattr(config, "freefall", None)
    raw_prov = getattr(ff, "provider", "auto") if ff else "auto"
    resolved_prov = detect_default_provider_spec(config) if raw_prov.lower() == "auto" else raw_prov
    p_vendor, _ = parse_provider_spec(resolved_prov)
    d_vendor, _ = parse_provider_spec(getattr(ff, "decider", "local") if ff else "local")
    stt_mode = (getattr(ff, "stt_backend", "auto") if ff else "auto").strip().lower()
    a11y_first = bool(getattr(ff, "accessibility_first", False)) if ff else False

    entries: list[HostedServiceEntry] = []

    if p_vendor not in _LOCAL_VENDORS:
        name, host = _VENDOR_DISPLAY.get(p_vendor, (f"{p_vendor} API", p_vendor))
        data_sent = ("accessibility tree", "text") if a11y_first else ("screen frames", "accessibility tree", "text")
        entries.append(HostedServiceEntry("planner", p_vendor, name, host, data_sent))

    if d_vendor not in _LOCAL_VENDORS and d_vendor != p_vendor:
        name, host = _VENDOR_DISPLAY.get(d_vendor, (f"{d_vendor} API", d_vendor))
        entries.append(HostedServiceEntry("decider", d_vendor, name, host, ("text", "action metadata")))

    if stt_mode != "whisper-local" and p_vendor in ("gemini", "google", "openai", "openrouter"):
        name, host = _VENDOR_DISPLAY.get(p_vendor, (f"{p_vendor} STT", p_vendor))
        entries.append(HostedServiceEntry("stt", p_vendor, name, host, ("voice clips after wake/PTT",)))

    dex_url = (getattr(ff, "dexter_url", "") if ff else "").strip()
    if dex_url and not any(h in dex_url for h in ("127.0.0.1", "localhost", "::1")):
        entries.append(HostedServiceEntry("pointer", "dexter", "Remote Dexter Pointer Server", dex_url, ("app window frames",)))

    sig_src = "|".join(f"{e.role}:{e.vendor}:{','.join(e.data_types)}" for e in entries) or "local-only"
    digest = hashlib.sha256(sig_src.encode("utf-8")).hexdigest()[:16]
    all_local = len(entries) == 0

    if all_local:
        summary = "100% on-device / local execution — zero screen frames, text, or audio leave your machine."
    else:
        bullets = [f"• {e.display_name} ({e.endpoint_hint}) — receives {', '.join(e.data_types)}" for e in entries]
        summary = (
            "Before capturing your first screen frame, confirm which external services receive data:\n"
            + "\n".join(bullets)
            + "\n• Password fields, OTP codes, and excluded apps are redacted/blocked locally."
        )
    return ConsentDisclosure(services=tuple(entries), digest=digest, all_local=all_local, summary_text=summary)


def requires_first_frame_consent(config: AssistantConfig) -> bool:
    """True when cloud services are active and current service-set digest hasn't been consented."""
    disc = build_consent_disclosure(config)
    if disc.all_local:
        return False
    accepted = bool(getattr(config.privacy, "disclosure_accepted", False))
    saved_digest = str(getattr(config.privacy, "consented_services_hash", "") or "")
    if not accepted:
        return True
    if saved_digest and saved_digest != disc.digest:
        return True
    return False
