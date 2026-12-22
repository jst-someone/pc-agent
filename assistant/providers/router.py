"""Fused 5-role multi-provider router (Freefall + DeskDive + Open-Skydive).

Roles routed independently:
1. Planner (`provider`: gemini / openai / anthropic / openrouter / deepseek / ollama / lmstudio / vllm / claudecode / codex / fake:demo)
2. Fast Decider (`decider`: local or any vendor:model; fail-closed fallback to LocalDecider)
3. Verifier (`verifier`: local or vendor:model for post-action reflection)
4. Voice STT (`stt_backend`: auto / whisper-local loopback / provider)
5. Pointer Lane (`pointer_backend`: off / dexter)
"""
from __future__ import annotations

from collections.abc import AsyncIterator
import os
from typing import Any

from assistant.config import AssistantConfig, load_api_key, load_provider_api_key
from assistant.providers.anthropic import AnthropicProvider
from assistant.providers.base import (
    AssistantProvider,
    DecisionResult,
    ModelInfo,
    PlannerTurn,
    ProviderError,
    StreamEvent,
    TranscriptionResult,
)
from assistant.providers.cli_subscription import CLISubscriptionProvider
from assistant.providers.fake import FakeProvider
from assistant.providers.gemini import GeminiProvider
from assistant.providers.local_decider import LocalDecider
from assistant.providers.openai_compat import OpenAICompatProvider
from assistant.voice.stt_local import LocalWhisperSTT


def parse_provider_spec(spec: str) -> tuple[str, str]:
    raw = (spec or "auto").strip()
    if not raw or raw.lower() == "auto":
        return ("auto", "")
    if ":" in raw:
        vendor, model = raw.split(":", 1)
        return (vendor.strip().lower(), model.strip())
    low = raw.lower()
    if low in ("local", "fake", "gemini", "openai", "anthropic", "openrouter", "deepseek", "ollama", "lmstudio", "vllm", "openai-compat", "claudecode", "codex", "chatgpt"):
        return (low, "")
    if low.startswith("gemini"):
        return ("gemini", raw)
    if low.startswith("claude"):
        return ("anthropic", raw)
    if low.startswith("deepseek"):
        return ("deepseek", raw)
    if low.startswith(("gpt-", "o1", "o3", "o4")):
        return ("openai", raw)
    return ("gemini", raw)


# Freefall v0.3.0-style safety-vetted ranked model defaults (explicit user choice always wins)
SAFETY_VETTED_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("gemini", "gemini-2.5-flash"),
    ("anthropic", "claude-sonnet-4-5"),
    ("openai", "gpt-4o-mini"),
    ("openrouter", "openai/gpt-4o-mini"),
    ("deepseek", "deepseek-chat"),
)


def detect_default_provider_spec(config: AssistantConfig) -> str:
    """Picks the highest-ranked safety-vetted working provider; explicit user choice always wins."""
    env_override = os.environ.get("FREEFALL_PROVIDER", "").strip()
    if env_override:
        return env_override
    ff = getattr(config, "freefall", None)
    cfg_spec = (getattr(ff, "provider", "") or "").strip()
    if cfg_spec and cfg_spec.lower() != "auto":
        return cfg_spec
    for vendor, default_model in SAFETY_VETTED_DEFAULTS:
        if vendor == "gemini" and load_api_key(config):
            m = (config.gemini.planner_model or "").strip()
            return f"gemini:{m}" if m else f"gemini:{default_model}"
        if vendor != "gemini" and load_provider_api_key(vendor, config):
            return f"{vendor}:{default_model}"
    import shutil
    if shutil.which("claude"):
        return "claudecode:"
    if shutil.which("codex"):
        return "codex:"
    if os.environ.get("OLLAMA_HOST", "").strip():
        return "ollama:qwen2.5vl:latest"
    return "gemini:"


def build_single_provider(spec: str, config: AssistantConfig) -> tuple[AssistantProvider, str]:
    vendor, model = parse_provider_spec(spec)
    if vendor == "auto":
        vendor, model = parse_provider_spec(detect_default_provider_spec(config))
    if vendor == "fake":
        return FakeProvider(), (model or "demo")
    if vendor in ("gemini", "google"):
        return GeminiProvider(config), model
    if vendor == "anthropic":
        return AnthropicProvider(config, default_model=model or "claude-sonnet-4-5"), model
    if vendor in ("claudecode", "codex", "chatgpt"):
        return CLISubscriptionProvider(vendor, model=model), model
    if vendor in ("openai", "openrouter", "deepseek", "ollama", "lmstudio", "vllm", "openai-compat"):
        return OpenAICompatProvider(config, vendor=vendor, default_model=model), model
    raise ProviderError(f"Unsupported provider vendor: {vendor!r}", code="invalid_provider")


class RouterProvider(AssistantProvider):
    def __init__(
        self,
        config: AssistantConfig,
        *,
        provider_spec: str = "",
        decider_spec: str = "",
        stt_backend: str = "",
    ) -> None:
        self.config = config
        ff = getattr(config, "freefall", None)
        self.provider_spec = (provider_spec or getattr(ff, "provider", "auto") or "auto").strip()
        self.decider_spec = (decider_spec or getattr(ff, "decider", "local") or "local").strip()
        self.stt_backend = (stt_backend or getattr(ff, "stt_backend", "auto") or "auto").strip().lower()
        self._local_decider = LocalDecider()
        self._planner, self._planner_model = build_single_provider(self.provider_spec, config)
        self._decider: AssistantProvider | None = None
        self._decider_model = ""
        if self.decider_spec.lower() not in ("", "local"):
            try:
                self._decider, self._decider_model = build_single_provider(self.decider_spec, config)
            except Exception:
                self._decider = None

    @property
    def active_provider_label(self) -> str:
        return detect_default_provider_spec(self.config) if self.provider_spec.lower() == "auto" else self.provider_spec

    def reconfigure(self, *, provider_spec: str | None = None, decider_spec: str | None = None, stt_backend: str | None = None) -> None:
        if provider_spec is not None:
            self.provider_spec = provider_spec.strip() or "auto"
            self._planner, self._planner_model = build_single_provider(self.provider_spec, self.config)
        if decider_spec is not None:
            self.decider_spec = decider_spec.strip() or "local"
            if self.decider_spec.lower() in ("", "local"):
                self._decider, self._decider_model = None, ""
            else:
                self._decider, self._decider_model = build_single_provider(self.decider_spec, self.config)
        if stt_backend is not None:
            self.stt_backend = stt_backend.strip().lower() or "auto"

    async def plan_stream(self, *, system_prompt: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], frames: list[bytes] | None = None, model: str = "") -> AsyncIterator[StreamEvent]:
        async for ev in self._planner.plan_stream(
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            frames=frames,
            model=model or self._planner_model,
        ):
            yield ev

    async def plan_step(self, *, system_prompt: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], frames: list[bytes] | None = None, model: str = "") -> PlannerTurn:
        return await self._planner.plan_step(
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            frames=frames,
            model=model or self._planner_model,
        )

    async def decide(self, *, prompt: str, context: dict[str, Any] | None = None, model: str = "") -> DecisionResult:
        if self._decider is not None:
            try:
                return await self._decider.decide(prompt=prompt, context=context, model=model or self._decider_model)
            except Exception:
                pass
        return await self._local_decider.decide(prompt=prompt, context=context, model=model)

    async def transcribe(self, *, audio_pcm16: bytes, sample_rate: int = 16000, language_hint: str = "auto", model: str = "") -> TranscriptionResult:
        ff = getattr(self.config, "freefall", None)
        whisper_url = getattr(ff, "whisper_local_url", "http://127.0.0.1:8178/inference")
        if self.stt_backend == "whisper-local":
            return await LocalWhisperSTT(whisper_url).transcribe(audio_pcm16=audio_pcm16, sample_rate=sample_rate, language_hint=language_hint)
        if self.stt_backend == "auto":
            try:
                return await self._planner.transcribe(audio_pcm16=audio_pcm16, sample_rate=sample_rate, language_hint=language_hint, model=model)
            except ProviderError as exc:
                if exc.code in ("stt_unsupported", "missing_api_key", "unreachable", "quota_exhausted", "auth_error", "timeout"):
                    if exc.code in ("stt_unsupported", "missing_api_key") and load_api_key(self.config):
                        try:
                            return await GeminiProvider(self.config).transcribe(audio_pcm16=audio_pcm16, sample_rate=sample_rate, language_hint=language_hint, model=model)
                        except ProviderError:
                            pass
                    # Freefall v0.3.0 "Push to talk always hears you": fall back to local loopback whisper
                    return await LocalWhisperSTT(whisper_url).transcribe(audio_pcm16=audio_pcm16, sample_rate=sample_rate, language_hint=language_hint)
                raise
        return await self._planner.transcribe(audio_pcm16=audio_pcm16, sample_rate=sample_rate, language_hint=language_hint, model=model)

    async def list_models(self) -> list[ModelInfo]:
        return await self._planner.list_models()
