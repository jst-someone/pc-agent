"""Zero-SDK thin HTTP streaming adapter for Anthropic Messages API."""
from __future__ import annotations

import base64
from collections.abc import AsyncIterator
import json
from typing import Any

try:
    import httpx
except ImportError:  # pragma: no cover - optional when running offline/local/CLI
    httpx = None  # type: ignore[assignment]

from assistant.config import AssistantConfig, load_provider_api_key, redact_secret
from assistant.providers.base import (
    AssistantProvider,
    DecisionResult,
    ModelInfo,
    PlannerTurn,
    ProviderError,
    StreamEvent,
    ToolCall,
    TranscriptionResult,
)

ANTHROPIC_API_BASE = "https://api.anthropic.com/v1"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-5"


class AnthropicProvider(AssistantProvider):
    def __init__(
        self,
        config: AssistantConfig,
        *,
        default_model: str = DEFAULT_ANTHROPIC_MODEL,
        api_key: str | None = None,
        timeout_s: float = 45.0,
        decider_timeout_s: float = 6.0,
        transport: Any = None,
    ) -> None:
        self.config = config
        self.default_model = (default_model or DEFAULT_ANTHROPIC_MODEL).strip()
        self._explicit_key = api_key
        self.timeout_s = timeout_s
        self.decider_timeout_s = decider_timeout_s
        self._transport = transport

    def _api_key(self) -> str:
        key = (self._explicit_key if self._explicit_key is not None else (load_provider_api_key("anthropic", self.config) or "")).strip()
        if not key:
            raise ProviderError("Missing ANTHROPIC_API_KEY.", code="missing_api_key", retryable=False)
        return key

    def _headers(self, key: str) -> dict[str, str]:
        return {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}

    def _client(self, timeout_s: float) -> Any:
        kwargs: dict[str, Any] = {"base_url": ANTHROPIC_API_BASE, "timeout": timeout_s}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        if httpx is None:
            raise ProviderError('httpx is required for HTTP providers (`pip install httpx`).', code='missing_dependency')
        return httpx.AsyncClient(**kwargs)

    def _build_messages(self, messages: list[dict[str, Any]], frames: list[bytes] | None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for idx, m in enumerate(messages):
            role = "assistant" if m.get("role") in ("model", "assistant") else "user"
            parts: list[str] = []
            if m.get("text"):
                parts.append(str(m["text"]))
            for tc in m.get("tool_calls", ()):
                parts.append(f"[Called {tc.get('name')}({json.dumps(tc.get('args', {}), ensure_ascii=False)})]")
            for tr in m.get("tool_results", ()):
                parts.append(f"[Result {tr.get('name')}: {json.dumps(tr.get('result', {}), ensure_ascii=False)}]")
            joined = "\n".join(parts).strip()
            blocks: list[dict[str, Any]] = []
            if frames and role == "user" and idx == len(messages) - 1:
                for jpg in frames:
                    blocks.append({
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpg).decode("ascii")},
                    })
            if joined:
                blocks.append({"type": "text", "text": joined})
            if blocks:
                out.append({"role": role, "content": blocks})
        return out or [{"role": "user", "content": "Continue."}]

    @staticmethod
    def _build_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {"name": t["name"], "description": t.get("description", ""), "input_schema": t.get("parameters", {"type": "object", "properties": {}})}
            for t in tools
        ]

    async def plan_stream(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        frames: list[bytes] | None = None,
        model: str = "",
    ) -> AsyncIterator[StreamEvent]:
        key = self._api_key()
        body: dict[str, Any] = {
            "model": (model or "").strip() or self.default_model,
            "max_tokens": 1024,
            "temperature": 0.2,
            "stream": True,
            "system": system_prompt,
            "messages": self._build_messages(messages, frames),
        }
        if tools:
            body["tools"] = self._build_tools(tools)

        text_chunks: list[str] = []
        line_buf = ""
        tool_blocks: dict[int, dict[str, str]] = {}
        usage: dict[str, int] = {}

        try:
            async with self._client(self.timeout_s) as client:
                async with client.stream("POST", "/messages", headers=self._headers(key), json=body) as resp:
                    if resp.status_code >= 400:
                        raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                        safe = redact_secret(raw_err[:400], key)
                        code = "quota_exhausted" if resp.status_code == 429 else ("auth_error" if resp.status_code in (401, 403) else "provider_error")
                        raise ProviderError(f"anthropic HTTP {resp.status_code}: {safe}", code=code, retryable=resp.status_code in (429, 500, 502, 503, 529))
                    async for raw_line in resp.aiter_lines():
                        if not raw_line or not raw_line.startswith("data:"):
                            continue
                        payload_s = raw_line[5:].strip()
                        if not payload_s:
                            continue
                        try:
                            ev = json.loads(payload_s)
                        except json.JSONDecodeError:
                            continue
                        etype = ev.get("type")
                        if etype == "content_block_start":
                            cb = ev.get("content_block") or {}
                            if cb.get("type") == "tool_use":
                                idx = int(ev.get("index", 0))
                                tool_blocks[idx] = {"id": str(cb.get("id") or f"anth-{idx}"), "name": str(cb.get("name") or ""), "json": ""}
                        elif etype == "content_block_delta":
                            delta = ev.get("delta") or {}
                            dtype = delta.get("type")
                            if dtype == "text_delta":
                                txt = str(delta.get("text") or "")
                                if txt:
                                    text_chunks.append(txt)
                                    line_buf += txt
                                    while "\n" in line_buf:
                                        completed, line_buf = line_buf.split("\n", 1)
                                        if completed.strip():
                                            yield StreamEvent(kind="line", line=completed.strip())
                            elif dtype == "input_json_delta":
                                idx = int(ev.get("index", 0))
                                if idx in tool_blocks:
                                    tool_blocks[idx]["json"] += str(delta.get("partial_json") or "")
                        elif etype == "message_delta":
                            u = ev.get("usage") or {}
                            if u:
                                usage["candidates_tokens"] = int(u.get("output_tokens", 0) or 0)
                        elif etype == "message_start":
                            u = ((ev.get("message") or {}).get("usage") or {})
                            if u:
                                usage["prompt_tokens"] = int(u.get("input_tokens", 0) or 0)
        except ProviderError:
            raise
        except (httpx.TimeoutException if httpx is not None else TimeoutError) as exc:
            raise ProviderError(redact_secret(f"anthropic request timed out: {exc}", key), code="timeout", retryable=True) from exc
        except (httpx.HTTPError if httpx is not None else OSError) as exc:
            raise ProviderError(redact_secret(f"anthropic unreachable: {exc}", key), code="unreachable", retryable=True) from exc

        if line_buf.strip():
            yield StreamEvent(kind="line", line=line_buf.strip())

        parsed_calls: list[ToolCall] = []
        say_text = ""
        done_text: str | None = None
        for idx in sorted(tool_blocks):
            tb = tool_blocks[idx]
            name = tb["name"].strip()
            if not name:
                continue
            try:
                args = json.loads(tb["json"]) if tb["json"].strip() else {}
            except json.JSONDecodeError:
                args = {}
            if name == "say":
                say_text = str(args.get("text") or say_text)
            elif name == "done":
                done_text = str(args.get("summary") or "")
            else:
                parsed_calls.append(ToolCall(name=name, args=args if isinstance(args, dict) else {}, call_id=tb["id"]))

        full_text = "".join(text_chunks).strip()
        if done_text is None and not parsed_calls and full_text:
            done_text = full_text
            if not say_text:
                say_text = full_text

        yield StreamEvent(kind="turn_done", turn=PlannerTurn(tool_calls=parsed_calls, say=say_text, done=done_text, text=full_text, usage=usage))

    async def plan_step(self, *, system_prompt: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], frames: list[bytes] | None = None, model: str = "") -> PlannerTurn:
        final_turn: PlannerTurn | None = None
        async for ev in self.plan_stream(system_prompt=system_prompt, messages=messages, tools=tools, frames=frames, model=model):
            if ev.kind == "turn_done" and ev.turn is not None:
                final_turn = ev.turn
        return final_turn or PlannerTurn()

    async def decide(self, *, prompt: str, context: dict[str, Any] | None = None, model: str = "") -> DecisionResult:
        key = self._api_key()
        body = {
            "model": (model or "").strip() or self.default_model,
            "max_tokens": 120,
            "temperature": 0.0,
            "system": "Return ONLY valid JSON with keys: is_for_me (bool), risk (int 0..3), step_done (bool), plan_stale (bool), reason (string).",
            "messages": [{"role": "user", "content": f"{prompt}\nContext: {json.dumps(context or {}, ensure_ascii=False)}"}],
        }
        try:
            async with self._client(self.decider_timeout_s) as client:
                resp = await client.post("/messages", headers=self._headers(key), json=body)
                if resp.status_code >= 400:
                    raise ProviderError(f"anthropic decider HTTP {resp.status_code}", code="provider_error")
                data = resp.json()
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(redact_secret(f"anthropic decider failed: {exc}", key), code="unreachable") from exc

        raw = "".join(str(b.get("text") or "") for b in data.get("content", ()) if isinstance(b, dict)).strip()
        s, e = raw.find("{"), raw.rfind("}")
        if s >= 0 and e > s:
            raw = raw[s : e + 1]
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError("Invalid decider JSON from anthropic", code="bad_response") from exc
        return DecisionResult(
            is_for_me=bool(parsed.get("is_for_me", True)),
            risk=max(0, min(4, int(parsed.get("risk", 1)))),
            step_done=bool(parsed.get("step_done", False)),
            plan_stale=bool(parsed.get("plan_stale", False)),
            reason=str(parsed.get("reason", "")),
        )

    async def transcribe(self, *, audio_pcm16: bytes, sample_rate: int = 16000, language_hint: str = "auto", model: str = "") -> TranscriptionResult:
        raise ProviderError("Anthropic does not provide STT; configure whisper-local, Gemini, or OpenAI.", code="stt_unsupported")

    async def list_models(self) -> list[ModelInfo]:
        return [
            ModelInfo(name="anthropic:claude-sonnet-4-5", supported_methods=("generateContent",), display_name="Claude Sonnet 4.5"),
            ModelInfo(name="anthropic:claude-haiku-4-5", supported_methods=("generateContent",), display_name="Claude Haiku 4.5"),
        ]
