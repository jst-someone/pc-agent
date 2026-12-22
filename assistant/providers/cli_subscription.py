"""Signed-in CLI subscription adapter (inspired by Freefall Codex CLI & Open-Skydive claudecode:/chatgpt:).

Invokes a user's already signed-in `claude` or `codex` CLI binary as a subprocess without
reading raw OAuth tokens or requiring separate API billing. Streams stdout line-by-line!
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import shutil
from typing import Any

from assistant.providers.base import (
    AssistantProvider,
    DecisionResult,
    ModelInfo,
    PlannerTurn,
    ProviderError,
    StreamEvent,
    TranscriptionResult,
)
from assistant.providers.local_decider import LocalDecider


class CLISubscriptionProvider(AssistantProvider):
    """Bridges signed-in `claudecode:` or `codex:` CLI tools as a streaming line-DSL planner."""

    def __init__(self, backend: str = "claudecode", *, model: str = "", timeout_s: float = 60.0) -> None:
        self.backend = (backend or "claudecode").strip().lower()
        self.model = (model or "").strip()
        self.timeout_s = float(timeout_s)
        self._local_decider = LocalDecider()

    def _resolve_command(self, prompt_text: str) -> list[str]:
        if self.backend in ("claudecode", "claude"):
            exe = shutil.which("claude")
            if not exe:
                raise ProviderError("Claude Code CLI (`claude`) not found in PATH.", code="cli_not_found")
            cmd = [exe, "-p", prompt_text]
            if self.model:
                cmd.extend(["--model", self.model])
            return cmd
        if self.backend in ("codex", "chatgpt"):
            exe = shutil.which("codex")
            if not exe:
                raise ProviderError("Codex CLI (`codex`) not found in PATH.", code="cli_not_found")
            cmd = [exe, "exec", prompt_text]
            if self.model:
                cmd.extend(["--model", self.model])
            return cmd
        raise ProviderError(f"Unsupported CLI backend: {self.backend}", code="invalid_provider")

    async def plan_stream(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        frames: list[bytes] | None = None,
        model: str = "",
    ) -> AsyncIterator[StreamEvent]:
        _ = (tools, frames, model)
        user_lines = [str(m.get("text") or "") for m in messages if m.get("text")]
        combined = f"{system_prompt}\n\nEmit one command line per step or concise final answer.\n\n" + "\n".join(user_lines[-4:])
        cmd = self._resolve_command(combined)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdout is not None
        lines_out: list[str] = []
        try:
            while True:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=self.timeout_s)
                if not raw:
                    break
                ln = raw.decode("utf-8", errors="replace").strip()
                if ln:
                    lines_out.append(ln)
                    yield StreamEvent(kind="line", line=ln)
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except asyncio.TimeoutError as exc:
            proc.kill()
            raise ProviderError(f"{self.backend} CLI timed out", code="timeout", retryable=True) from exc

        full_text = "\n".join(lines_out).strip()
        yield StreamEvent(
            kind="turn_done",
            turn=PlannerTurn(say=full_text[:300], done=full_text or "Done.", text=full_text),
        )

    async def plan_step(self, *, system_prompt: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], frames: list[bytes] | None = None, model: str = "") -> PlannerTurn:
        final_turn: PlannerTurn | None = None
        async for ev in self.plan_stream(system_prompt=system_prompt, messages=messages, tools=tools, frames=frames, model=model):
            if ev.kind == "turn_done" and ev.turn is not None:
                final_turn = ev.turn
        return final_turn or PlannerTurn()

    async def decide(self, *, prompt: str, context: dict[str, Any] | None = None, model: str = "") -> DecisionResult:
        return await self._local_decider.decide(prompt=prompt, context=context, model=model)

    async def transcribe(self, *, audio_pcm16: bytes, sample_rate: int = 16000, language_hint: str = "auto", model: str = "") -> TranscriptionResult:
        raise ProviderError(f"{self.backend} CLI does not support STT; use whisper-local or Gemini.", code="stt_unsupported")

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo(name=f"{self.backend}:default", supported_methods=("generateContent",), display_name=f"{self.backend} CLI session")]
