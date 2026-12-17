"""Scripted fake provider for offline, deterministic assistant testing."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from assistant.providers.base import (
    AssistantProvider,
    DecisionResult,
    ModelInfo,
    PlannerTurn,
    ProviderError,
    ToolCall,
    TranscriptionResult,
)


@dataclass
class RecordedCall:
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)


class FakeProvider(AssistantProvider):
    """Deterministic scripted provider returning queued responses or sensible defaults."""

    def __init__(self) -> None:
        self._plans: deque[PlannerTurn | Exception] = deque()
        self._decisions: deque[DecisionResult | Exception] = deque()
        self._transcriptions: deque[TranscriptionResult | Exception] = deque()
        self._models: list[ModelInfo] = [
            ModelInfo(
                name="models/gemini-fake-flash",
                supported_methods=("generateContent", "streamGenerateContent"),
                display_name="Gemini Fake Flash",
            ),
            ModelInfo(
                name="models/gemini-fake-lite",
                supported_methods=("generateContent",),
                display_name="Gemini Fake Lite",
            ),
        ]
        self.calls: list[RecordedCall] = []

    def queue_plan(self, turn: PlannerTurn | Exception) -> None:
        self._plans.append(turn)

    def queue_tool_call(self, name: str, args: dict[str, Any] | None = None, *, call_id: str = "c1") -> None:
        self._plans.append(PlannerTurn(tool_calls=[ToolCall(name=name, args=dict(args or {}), call_id=call_id)]))

    def queue_done(self, summary: str, *, say: str = "") -> None:
        self._plans.append(PlannerTurn(say=say, done=summary))

    def queue_decision(self, decision: DecisionResult | Exception) -> None:
        self._decisions.append(decision)

    def queue_transcription(self, result: TranscriptionResult | Exception) -> None:
        self._transcriptions.append(result)

    def set_models(self, models: list[ModelInfo]) -> None:
        self._models = list(models)

    async def plan_step(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        frames: list[bytes] | None = None,
        model: str = "",
    ) -> PlannerTurn:
        self.calls.append(
            RecordedCall(
                kind="plan_step",
                payload={
                    "system_prompt": system_prompt,
                    "messages": list(messages),
                    "tool_names": [t.get("name") for t in tools],
                    "frame_count": len(frames or ()),
                    "model": model,
                },
            )
        )
        if self._plans:
            nxt = self._plans.popleft()
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return PlannerTurn(done="No scripted action remaining.")

    async def decide(
        self,
        *,
        prompt: str,
        context: dict[str, Any] | None = None,
        model: str = "",
    ) -> DecisionResult:
        self.calls.append(
            RecordedCall(
                kind="decide",
                payload={"prompt": prompt, "context": dict(context or {}), "model": model},
            )
        )
        if self._decisions:
            nxt = self._decisions.popleft()
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return DecisionResult(is_for_me=True, risk=1, step_done=False, plan_stale=False, reason="fake default")

    async def transcribe(
        self,
        *,
        audio_pcm16: bytes,
        sample_rate: int = 16000,
        language_hint: str = "auto",
        model: str = "",
    ) -> TranscriptionResult:
        self.calls.append(
            RecordedCall(
                kind="transcribe",
                payload={
                    "num_bytes": len(audio_pcm16),
                    "sample_rate": sample_rate,
                    "language_hint": language_hint,
                    "model": model,
                },
            )
        )
        if self._transcriptions:
            nxt = self._transcriptions.popleft()
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return TranscriptionResult(text="", language="en")

    async def list_models(self) -> list[ModelInfo]:
        self.calls.append(RecordedCall(kind="list_models", payload={}))
        return list(self._models)


def make_quota_error(message: str = "Resource exhausted (429)") -> ProviderError:
    return ProviderError(message, code="quota_exhausted", retryable=False)
