"""Abstract model provider interface for planner, decider, STT, and doctor checks."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class ProviderError(RuntimeError):
    """Typed provider failure for retry, quota, and offline fallback handling."""

    def __init__(self, message: str, *, code: str = "provider_error", retryable: bool = False):
        super().__init__(message)
        self.message = str(message)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    call_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class PlannerTurn:
    tool_calls: list[ToolCall] = field(default_factory=list)
    say: str = ""
    done: str | None = None
    text: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    model_parts: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class DecisionResult:
    is_for_me: bool = True
    risk: int = 1
    step_done: bool = False
    plan_stale: bool = False
    reason: str = ""


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    language: str = "en"


@dataclass(frozen=True)
class ModelInfo:
    name: str
    supported_methods: tuple[str, ...] = ()
    display_name: str = ""


class AssistantProvider(ABC):
    """Interface implemented by GeminiProvider (Phase 1) and FakeProvider (tests)."""

    @abstractmethod
    async def plan_step(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        frames: list[bytes] | None = None,
        model: str = "",
    ) -> PlannerTurn:
        """Runs one multimodal/function-calling planning step."""

    @abstractmethod
    async def decide(
        self,
        *,
        prompt: str,
        context: dict[str, Any] | None = None,
        model: str = "",
    ) -> DecisionResult:
        """Runs a small structured JSON judgment."""

    @abstractmethod
    async def transcribe(
        self,
        *,
        audio_pcm16: bytes,
        sample_rate: int = 16000,
        language_hint: str = "auto",
        model: str = "",
    ) -> TranscriptionResult:
        """Transcribes 16 kHz mono PCM16 audio into text + detected language."""

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]:
        """Lists available models and their supported methods for `assistant doctor`."""
