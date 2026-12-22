"""Zero-SDK thin HTTP streaming adapter for OpenAI, OpenRouter, DeepSeek, Ollama, LM Studio & vLLM."""
from __future__ import annotations

import base64
from collections.abc import AsyncIterator
import json
import os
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
from assistant.providers.gemini import pcm16_to_wav

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "ollama": "http://127.0.0.1:11434/v1",
    "lmstudio": "http://127.0.0.1:1234/v1",
    "vllm": "http://127.0.0.1:8000/v1",
    "openai-compat": "http://127.0.0.1:11434/v1",
}

DEFAULT_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "openrouter": "openai/gpt-4o-mini",
    "deepseek": "deepseek-chat",
    "ollama": "qwen2.5vl:latest",
    "lmstudio": "local-model",
    "vllm": "default",
    "openai-compat": "gpt-4o-mini",
}


class OpenAICompatProvider(AssistantProvider):
    """Thin HTTP streaming adapter for any OpenAI-compatible Chat Completions endpoint."""

    def __init__(
        self,
        config: AssistantConfig,
        *,
        vendor: str = "openai",
        default_model: str = "",
        base_url: str = "",
        api_key: str | None = None,
        timeout_s: float = 45.0,
        decider_timeout_s: float = 6.0,
        transport: Any = None,
    ) -> None:
        self.config = config
        self.vendor = (vendor or "openai").strip().lower()
        self.default_model = (default_model or "").strip() or DEFAULT_MODELS.get(self.vendor, "gpt-4o-mini")
        self.base_url = self._resolve_base_url(base_url).rstrip("/")
        self._explicit_key = api_key
        self.timeout_s = timeout_s
        self.decider_timeout_s = decider_timeout_s
        self._transport = transport

    def _resolve_base_url(self, explicit: str) -> str:
        if explicit.strip():
            return explicit.strip()
        ff = getattr(self.config, "freefall", None)
        if self.vendor == "ollama":
            return (os.environ.get("OLLAMA_HOST") or getattr(ff, "ollama_url", "") or DEFAULT_BASE_URLS["ollama"])
        if self.vendor == "lmstudio":
            return (getattr(ff, "lmstudio_url", "") or DEFAULT_BASE_URLS["lmstudio"])
        if self.vendor == "openai-compat":
            return (
                os.environ.get("FREEFALL_OPENAI_BASE_URL")
                or os.environ.get("OPENAI_BASE_URL")
                or getattr(ff, "openai_base_url", "")
                or DEFAULT_BASE_URLS["openai-compat"]
            )
        if self.vendor == "openai" and getattr(ff, "openai_base_url", ""):
            return str(ff.openai_base_url)
        return DEFAULT_BASE_URLS.get(self.vendor, DEFAULT_BASE_URLS["openai"])

    def _api_key(self) -> str:
        if self._explicit_key is not None:
            return self._explicit_key.strip()
        key = load_provider_api_key(self.vendor, self.config) or ""
        if not key and self.vendor in ("openai", "openrouter", "deepseek"):
            raise ProviderError(
                f"Missing API key for {self.vendor}. Set the environment variable or save it in Assistant Engine settings.",
                code="missing_api_key",
                retryable=False,
            )
        return key

    def _headers(self, key: str) -> dict[str, str]:
        hdrs = {"Content-Type": "application/json"}
        if key:
            hdrs["Authorization"] = f"Bearer {key}"
        if self.vendor == "openrouter":
            hdrs["HTTP-Referer"] = "https://github.com/walidboulanouar/freefall"
            hdrs["X-Title"] = "PC Helper Freefall Assistant"
        return hdrs

    def _client(self, timeout_s: float) -> Any:
        kwargs: dict[str, Any] = {"base_url": self.base_url, "timeout": timeout_s}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        if httpx is None:
            raise ProviderError('httpx is required for HTTP providers (`pip install httpx`).', code='missing_dependency')
        return httpx.AsyncClient(**kwargs)

    def _build_messages(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        frames: list[bytes] | None,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if system_prompt:
            out.append({"role": "system", "content": system_prompt})
        for idx, m in enumerate(messages):
            role = "assistant" if m.get("role") in ("model", "assistant") else "user"
            text_parts: list[str] = []
            if m.get("text"):
                text_parts.append(str(m["text"]))
            for tc in m.get("tool_calls", ()):
                text_parts.append(f"[Called {tc.get('name')}({json.dumps(tc.get('args', {}), ensure_ascii=False)})]")
            for tr in m.get("tool_results", ()):
                text_parts.append(f"[Result {tr.get('name')}: {json.dumps(tr.get('result', {}), ensure_ascii=False)}]")
            joined = "\n".join(text_parts).strip()
            if frames and role == "user" and idx == len(messages) - 1:
                content_blocks: list[dict[str, Any]] = []
                if joined:
                    content_blocks.append({"type": "text", "text": joined})
                for jpg in frames:
                    b64 = base64.b64encode(jpg).decode("ascii")
                    content_blocks.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "auto"},
                    })
                out.append({"role": role, "content": content_blocks})
            elif joined:
                out.append({"role": role, "content": joined})
        return out

    @staticmethod
    def _build_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("parameters", {"type": "object", "properties": {}}),
                },
            }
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
        use_model = (model or "").strip() or self.default_model
        body: dict[str, Any] = {
            "model": use_model,
            "messages": self._build_messages(system_prompt, messages, frames),
            "temperature": 0.2,
            "stream": True,
        }
        if tools:
            body["tools"] = self._build_openai_tools(tools)

        full_text_chunks: list[str] = []
        line_buf = ""
        tool_accum: dict[int, dict[str, str]] = {}
        usage: dict[str, int] = {}

        try:
            async with self._client(self.timeout_s) as client:
                async with client.stream("POST", "/chat/completions", headers=self._headers(key), json=body) as resp:
                    if resp.status_code >= 400:
                        raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                        safe = redact_secret(raw_err[:400], key)
                        code = "quota_exhausted" if resp.status_code == 429 else ("auth_error" if resp.status_code in (401, 403) else "provider_error")
                        raise ProviderError(f"{self.vendor} HTTP {resp.status_code}: {safe}", code=code, retryable=resp.status_code in (429, 500, 502, 503, 504))
                    async for raw_line in resp.aiter_lines():
                        if not raw_line or not raw_line.startswith("data:"):
                            continue
                        payload_s = raw_line[5:].strip()
                        if not payload_s or payload_s == "[DONE]":
                            continue
                        try:
                            chunk = json.loads(payload_s)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(chunk.get("usage"), dict):
                            u = chunk["usage"]
                            usage = {
                                "prompt_tokens": int(u.get("prompt_tokens", 0) or 0),
                                "candidates_tokens": int(u.get("completion_tokens", 0) or 0),
                                "total_tokens": int(u.get("total_tokens", 0) or 0),
                            }
                        for ch in chunk.get("choices", ()):
                            delta = ch.get("delta") or {}
                            txt = delta.get("content")
                            if isinstance(txt, str) and txt:
                                full_text_chunks.append(txt)
                                line_buf += txt
                                while "\n" in line_buf:
                                    completed, line_buf = line_buf.split("\n", 1)
                                    if completed.strip():
                                        yield StreamEvent(kind="line", line=completed.strip())
                            for tc in delta.get("tool_calls") or ():
                                idx = int(tc.get("index", 0))
                                slot = tool_accum.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                                if tc.get("id"):
                                    slot["id"] = str(tc["id"])
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["name"] += str(fn["name"])
                                if fn.get("arguments"):
                                    slot["arguments"] += str(fn["arguments"])
        except ProviderError:
            raise
        except (httpx.TimeoutException if httpx is not None else TimeoutError) as exc:
            raise ProviderError(redact_secret(f"{self.vendor} request timed out: {exc}", key), code="timeout", retryable=True) from exc
        except (httpx.HTTPError if httpx is not None else OSError) as exc:
            raise ProviderError(redact_secret(f"{self.vendor} unreachable: {exc}", key), code="unreachable", retryable=True) from exc

        if line_buf.strip():
            yield StreamEvent(kind="line", line=line_buf.strip())

        parsed_calls: list[ToolCall] = []
        say_text = ""
        done_text: str | None = None
        for idx in sorted(tool_accum):
            slot = tool_accum[idx]
            name = slot["name"].strip()
            if not name:
                continue
            try:
                args = json.loads(slot["arguments"]) if slot["arguments"].strip() else {}
            except json.JSONDecodeError:
                args = {}
            if name == "say":
                say_text = str(args.get("text") or say_text)
            elif name == "done":
                done_text = str(args.get("summary") or "")
            else:
                parsed_calls.append(ToolCall(name=name, args=args if isinstance(args, dict) else {}, call_id=slot["id"] or f"oa-{idx}"))

        full_text = "".join(full_text_chunks).strip()
        if done_text is None and not parsed_calls and full_text:
            done_text = full_text
            if not say_text:
                say_text = full_text

        yield StreamEvent(
            kind="turn_done",
            turn=PlannerTurn(tool_calls=parsed_calls, say=say_text, done=done_text, text=full_text, usage=usage),
        )

    async def plan_step(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        frames: list[bytes] | None = None,
        model: str = "",
    ) -> PlannerTurn:
        final_turn: PlannerTurn | None = None
        async for ev in self.plan_stream(
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            frames=frames,
            model=model,
        ):
            if ev.kind == "turn_done" and ev.turn is not None:
                final_turn = ev.turn
        return final_turn or PlannerTurn()

    async def decide(
        self,
        *,
        prompt: str,
        context: dict[str, Any] | None = None,
        model: str = "",
    ) -> DecisionResult:
        key = self._api_key()
        use_model = (model or "").strip() or self.default_model
        ctx_str = json.dumps(context or {}, ensure_ascii=False)
        body = {
            "model": use_model,
            "temperature": 0.0,
            "max_tokens": 120,
            "messages": [
                {"role": "system", "content": "Return ONLY valid JSON with keys: is_for_me (bool), risk (int 0..3), step_done (bool), plan_stale (bool), reason (string)."},
                {"role": "user", "content": f"{prompt}\nContext: {ctx_str}"},
            ],
        }
        try:
            async with self._client(self.decider_timeout_s) as client:
                resp = await client.post("/chat/completions", headers=self._headers(key), json=body)
                if resp.status_code >= 400:
                    raise ProviderError(f"{self.vendor} decider HTTP {resp.status_code}", code="provider_error")
                data = resp.json()
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(redact_secret(f"{self.vendor} decider failed: {exc}", key), code="unreachable") from exc

        raw = ""
        try:
            raw = str(data["choices"][0]["message"]["content"] or "").strip()
        except Exception:
            raw = ""
        s, e = raw.find("{"), raw.rfind("}")
        if s >= 0 and e > s:
            raw = raw[s : e + 1]
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"Invalid decider JSON from {self.vendor}", code="bad_response") from exc
        return DecisionResult(
            is_for_me=bool(parsed.get("is_for_me", True)),
            risk=max(0, min(4, int(parsed.get("risk", 1)))),
            step_done=bool(parsed.get("step_done", False)),
            plan_stale=bool(parsed.get("plan_stale", False)),
            reason=str(parsed.get("reason", "")),
        )

    async def transcribe(
        self,
        *,
        audio_pcm16: bytes,
        sample_rate: int = 16000,
        language_hint: str = "auto",
        model: str = "",
    ) -> TranscriptionResult:
        key = self._api_key()
        wav_bytes = pcm16_to_wav(audio_pcm16, sample_rate=sample_rate, channels=1)
        stt_model = (model or "").strip() or "whisper-1"
        hdrs = {"Authorization": f"Bearer {key}"} if key else {}
        files = {"file": ("speech.wav", wav_bytes, "audio/wav")}
        form: dict[str, str] = {"model": stt_model}
        if language_hint and language_hint not in ("auto", "hinglish"):
            form["language"] = language_hint
        try:
            async with self._client(self.timeout_s) as client:
                resp = await client.post("/audio/transcriptions", headers=hdrs, data=form, files=files)
                if resp.status_code >= 400:
                    raise ProviderError(f"{self.vendor} STT HTTP {resp.status_code}", code="stt_error")
                data = resp.json()
                return TranscriptionResult(
                    text=str(data.get("text") or "").strip(),
                    language=str(data.get("language") or language_hint or "en").strip().lower(),
                )
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(redact_secret(f"{self.vendor} STT failed: {exc}", key), code="stt_error") from exc

    async def list_models(self) -> list[ModelInfo]:
        try:
            key = self._api_key()
        except ProviderError:
            return []
        try:
            async with self._client(8.0) as client:
                resp = await client.get("/models", headers=self._headers(key))
                if resp.status_code >= 400:
                    return []
                data = resp.json()
        except Exception:
            return []
        return [
            ModelInfo(name=f"{self.vendor}:{item['id']}", supported_methods=("generateContent",), display_name=str(item["id"]))
            for item in data.get("data", ())
            if isinstance(item, dict) and item.get("id")
        ]
