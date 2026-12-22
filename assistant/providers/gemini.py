"""Google Gemini REST/SSE provider behind AssistantProvider.

Uses x-goog-api-key headers (never query-string keys) and redacts any key material
from logs and exceptions. Model IDs come from AssistantConfig or dynamic discovery.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any, Callable
import wave

try:
    import httpx
except ImportError:  # pragma: no cover - optional when running offline/local/CLI
    httpx = None  # type: ignore[assignment]

from assistant.config import AssistantConfig, load_api_key, redact_secret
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

log = logging.getLogger("assistant.gemini")

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"

_EXCLUDED_MODEL_TOKENS = (
    "embedding",
    "aqa",
    "imagen",
    "veo",
    "tts",
    "image",
    "nano-banana",
    "robotics",
    "customtools",
    "computer-use",
    "decision-",
)


def _version_key(name: str) -> tuple[int, int]:
    low = name.lower()
    if low.endswith("-latest"):
        return (999, 0)
    m = re.search(r"gemini-(\d+)(?:\.(\d+))?", low)
    if m:
        return (int(m.group(1)), int(m.group(2) or 0))
    return (0, 0)


def rank_models_for_role(role: str, models: list[ModelInfo]) -> list[ModelInfo]:
    """Ranks candidate Gemini models for a role, preferring active stable versions."""
    needed_method = "bidiGenerateContent" if role == "live" else "generateContent"
    candidates = [
        m
        for m in models
        if needed_method in m.supported_methods
        and "gemini" in m.name.lower()
        and not any(bad in m.name.lower() for bad in _EXCLUDED_MODEL_TOKENS)
    ]

    def _score(m: ModelInfo) -> tuple[Any, ...]:
        low = m.name.lower()
        maj, min_v = _version_key(low)
        is_preview = 1 if ("exp" in low or "preview" in low) else 0
        if role == "decider":
            tier = 0 if "lite" in low else (1 if "flash" in low else 2)
            return (tier, is_preview, -maj, -min_v, low)
        if role == "live":
            tier = 0 if ("live" in low or "native-audio" in low or "flash" in low) else 1
            return (tier, is_preview, -maj, -min_v, low)
        if role == "stt":
            tier = 0 if ("flash" in low and "lite" not in low and "omni" not in low) else (1 if ("flash" in low or "transcribe" in low) else 2)
            return (tier, is_preview, -maj, -min_v, low)
        tier = 0 if ("flash" in low and "lite" not in low and "omni" not in low) else (1 if "flash" in low else 2)
        return (tier, is_preview, -maj, -min_v, low)

    return sorted(candidates, key=_score)


def pick_best_models(models: list[ModelInfo]) -> dict[str, str]:
    picked: dict[str, str] = {}
    for role in ("planner", "decider", "stt", "live"):
        ranked = rank_models_for_role(role, models)
        if ranked:
            picked[role] = ranked[0].name.removeprefix("models/")
    return picked

DECIDER_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "required": ["is_for_me", "risk", "step_done", "plan_stale"],
    "properties": {
        "is_for_me": {"type": "BOOLEAN"},
        "risk": {"type": "INTEGER"},
        "step_done": {"type": "BOOLEAN"},
        "plan_stale": {"type": "BOOLEAN"},
        "reason": {"type": "STRING"},
    },
}

STT_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "required": ["text", "language"],
    "properties": {
        "text": {"type": "STRING"},
        "language": {"type": "STRING"},
    },
}


def pcm16_to_wav(pcm16: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)
    return buf.getvalue()


def _normalize_model_path(model: str) -> str:
    clean = (model or "").strip()
    if not clean:
        return ""
    return clean if clean.startswith("models/") else f"models/{clean}"


def _convert_schema_for_gemini(schema: Any) -> Any:
    """Normalizes JSON Schema dicts for Gemini functionDeclaration parameters."""
    if isinstance(schema, list):
        return [_convert_schema_for_gemini(x) for x in schema]
    if not isinstance(schema, dict):
        return schema

    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in ("additionalProperties", "$schema", "$id"):
            continue
        if k == "type":
            if isinstance(v, list):
                non_null = [t for t in v if t != "null"]
                out["type"] = (non_null[0] if non_null else "string").upper()
                if "null" in v:
                    out["nullable"] = True
            elif isinstance(v, str):
                out["type"] = v.upper()
            continue
        out[k] = _convert_schema_for_gemini(v)
    return out


class GeminiProvider(AssistantProvider):
    """Streaming SSE & structured JSON Gemini client behind AssistantProvider."""

    def __init__(
        self,
        config: AssistantConfig | None = None,
        *,
        api_key: str | None = None,
        base_url: str = GEMINI_API_BASE,
        transport: Any = None,
        timeout_s: float = 30.0,
        decider_timeout_s: float = 2.5,
        max_retries: int = 3,
        backoff_base_s: float = 0.6,
        sleep_fn: Callable[[float], Any] | None = None,
    ) -> None:
        self.config = config or AssistantConfig()
        self._explicit_key = api_key
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self.timeout_s = timeout_s
        self.decider_timeout_s = decider_timeout_s
        self.max_retries = max(1, int(max_retries))
        self.backoff_base_s = max(0.0, float(backoff_base_s))
        self._sleep = sleep_fn or asyncio.sleep
        self._models_cache: list[ModelInfo] | None = None
        self._unhealthy_models: set[str] = set()

    def _get_api_key(self) -> str:
        key = (self._explicit_key if self._explicit_key is not None else load_api_key(self.config)) or ""
        key = key.strip()
        if not key:
            raise ProviderError(
                "Gemini API key is not configured (set GEMINI_API_KEY or store it in Windows Credential Manager).",
                code="missing_api_key",
                retryable=False,
            )
        return key

    def _client(self, timeout: float) -> Any:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout),
            transport=self._transport,
        )

    def _safe_err(self, msg: str, key: str | None = None) -> str:
        return redact_secret(msg, key)

    async def _request_with_backoff(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout_s: float | None = None,
        stream_sse: bool = False,
    ) -> dict[str, Any] | list[dict[str, Any]]:
        key = self._get_api_key()
        headers = {
            "x-goog-api-key": key,
            "Content-Type": "application/json",
        }
        timeout = self.timeout_s if timeout_s is None else timeout_s
        last_err: ProviderError | None = None

        for attempt in range(self.max_retries):
            try:
                async with self._client(timeout) as client:
                    if stream_sse:
                        chunks: list[dict[str, Any]] = []
                        async with client.stream(method, path, headers=headers, json=json_body) as resp:
                            if resp.status_code >= 400:
                                raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                                raise self._classify_http_error(resp.status_code, raw_err, key)
                            async for line in resp.aiter_lines():
                                if not line or not line.startswith("data:"):
                                    continue
                                payload = line[5:].strip()
                                if not payload or payload == "[DONE]":
                                    continue
                                try:
                                    chunks.append(json.loads(payload))
                                except json.JSONDecodeError:
                                    continue
                        return chunks
                    resp = await client.request(method, path, headers=headers, json=json_body)
                    if resp.status_code >= 400:
                        raise self._classify_http_error(resp.status_code, resp.text, key)
                    return resp.json()
            except asyncio.CancelledError:
                raise
            except ProviderError as err:
                last_err = err
                if not err.retryable or attempt + 1 >= self.max_retries:
                    if err.code in ("rate_limit", "quota_exhausted") and attempt + 1 >= self.max_retries:
                        raise ProviderError(
                            "Gemini quota finished for now — instant commands still work.",
                            code="quota_exhausted",
                            retryable=False,
                        ) from err
                    raise
            except (httpx.TimeoutException if httpx is not None else TimeoutError) as exc:
                last_err = ProviderError(
                    self._safe_err(f"Gemini request timed out: {exc}", key),
                    code="timeout",
                    retryable=True,
                )
            except (httpx.HTTPError if httpx is not None else OSError) as exc:
                last_err = ProviderError(
                    self._safe_err(f"Gemini unreachable: {exc}", key),
                    code="unreachable",
                    retryable=True,
                )

            if attempt + 1 < self.max_retries and self.backoff_base_s > 0:
                await self._sleep(self.backoff_base_s * (2 ** attempt))

        assert last_err is not None
        raise last_err

    def _classify_http_error(self, status: int, body_text: str, key: str) -> ProviderError:
        safe = self._safe_err(body_text[:400], key)
        low = safe.lower()
        if status == 429:
            if "quota" in low or "resource_exhausted" in low or "exceeded your current quota" in low:
                return ProviderError(
                    "Gemini quota finished for now — instant commands still work.",
                    code="quota_exhausted",
                    retryable=True,  # allow short backoff once/twice; converted to quota_exhausted if persistent
                )
            return ProviderError(f"Gemini rate limited (429): {safe}", code="rate_limit", retryable=True)
        if status >= 500:
            return ProviderError(f"Gemini server error ({status}): {safe}", code="server_error", retryable=True)
        if status in (401, 403):
            return ProviderError(f"Gemini authentication failed ({status})", code="auth_error", retryable=False)
        return ProviderError(f"Gemini HTTP {status}: {safe}", code="bad_request", retryable=False)

    async def list_models(self, *, use_cache: bool = False) -> list[ModelInfo]:
        if use_cache and self._models_cache is not None:
            return list(self._models_cache)
        models: list[ModelInfo] = []
        page_token: str | None = None
        while True:
            path = "/models"
            if page_token:
                path = f"/models?pageToken={page_token}"
            data = await self._request_with_backoff("GET", path)
            assert isinstance(data, dict)
            for item in data.get("models", []):
                if not isinstance(item, dict) or not item.get("name"):
                    continue
                models.append(
                    ModelInfo(
                        name=str(item["name"]),
                        supported_methods=tuple(str(m) for m in item.get("supportedGenerationMethods", ())),
                        display_name=str(item.get("displayName") or ""),
                    )
                )
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        self._models_cache = models
        return list(models)

    async def resolve_model(self, role: str, explicit_model: str = "") -> str:
        """Resolves model from arg -> config -> dynamic list_models() discovery (never hardcoded)."""
        if explicit_model.strip():
            return _normalize_model_path(explicit_model)
        cfg_val = getattr(self.config.gemini, f"{role}_model", "") if role in ("planner", "decider", "stt", "live") else ""
        if isinstance(cfg_val, str) and cfg_val.strip():
            return _normalize_model_path(cfg_val)

        models = await self.list_models(use_cache=True)
        ranked = rank_models_for_role(role, models)
        healthy = [m for m in ranked if _normalize_model_path(m.name) not in self._unhealthy_models]
        candidates = healthy or ranked
        if not candidates:
            needed_method = "bidiGenerateContent" if role == "live" else "generateContent"
            raise ProviderError(
                f"No available Gemini model supports {needed_method}. Run `python -m assistant.doctor`.",
                code="model_not_found",
                retryable=False,
            )
        return _normalize_model_path(candidates[0].name)

    def _build_contents(self, messages: list[dict[str, Any]], frames: list[bytes] | None) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        for idx, msg in enumerate(messages):
            role = "model" if msg.get("role") in ("model", "assistant") else "user"
            if role == "model" and msg.get("raw_parts"):
                raw_parts = [dict(p) for p in msg["raw_parts"] if isinstance(p, dict) and p]
                if raw_parts:
                    contents.append({"role": role, "parts": raw_parts})
                    continue
            parts: list[dict[str, Any]] = []
            if msg.get("text"):
                parts.append({"text": str(msg["text"])})
            for tc in msg.get("tool_calls", ()):
                fc_part: dict[str, Any] = {"functionCall": {"name": tc["name"], "args": tc.get("args", {})}}
                if tc.get("thoughtSignature"):
                    fc_part["thoughtSignature"] = tc["thoughtSignature"]
                elif tc.get("thought_signature"):
                    fc_part["thoughtSignature"] = tc["thought_signature"]
                parts.append(fc_part)
            for tr in msg.get("tool_results", ()):
                parts.append({
                    "functionResponse": {
                        "name": tr["name"],
                        "response": {"result": tr["result"]},
                    }
                })
            if frames and role == "user" and idx == len(messages) - 1:
                for jpg in frames:
                    parts.append({
                        "inlineData": {
                            "mimeType": "image/jpeg",
                            "data": base64.b64encode(jpg).decode("ascii"),
                        }
                    })
            if parts:
                contents.append({"role": role, "parts": parts})
        if frames and not contents:
            contents.append({
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpg).decode("ascii")}}
                    for jpg in frames
                ],
            })
        return contents

    @staticmethod
    def _parse_planner_chunks(chunks: list[dict[str, Any]]) -> PlannerTurn:
        tool_calls: list[ToolCall] = []
        text_parts: list[str] = []
        model_parts: list[dict[str, Any]] = []
        usage: dict[str, int] = {}

        for idx, chunk in enumerate(chunks):
            um = chunk.get("usageMetadata")
            if isinstance(um, dict):
                usage = {
                    "prompt_tokens": int(um.get("promptTokenCount", 0) or 0),
                    "candidates_tokens": int(um.get("candidatesTokenCount", 0) or 0),
                    "total_tokens": int(um.get("totalTokenCount", 0) or 0),
                }
            for cand in chunk.get("candidates", ()):
                content = cand.get("content") or {}
                for p_idx, part in enumerate(content.get("parts", ())):
                    if not isinstance(part, dict):
                        continue
                    model_parts.append(dict(part))
                    if "text" in part and part["text"] and not part.get("thought"):
                        text_parts.append(str(part["text"]))
                    fc = part.get("functionCall")
                    if isinstance(fc, dict) and fc.get("name"):
                        extra: dict[str, Any] = {}
                        sig = part.get("thoughtSignature") or part.get("thought_signature")
                        if sig:
                            extra["thoughtSignature"] = sig
                        tool_calls.append(
                            ToolCall(
                                name=str(fc["name"]),
                                args=dict(fc.get("args") or {}),
                                call_id=f"fc-{idx}-{p_idx}",
                                extra=extra,
                            )
                        )

        full_text = "".join(text_parts).strip()
        say_text = ""
        done_text: str | None = None
        remaining_calls: list[ToolCall] = []
        for tc in tool_calls:
            if tc.name == "say":
                say_text = str(tc.args.get("text") or say_text)
            elif tc.name == "done":
                done_text = str(tc.args.get("summary") or "")
            else:
                remaining_calls.append(tc)

        if done_text is None and not tool_calls and full_text:
            done_text = full_text
            if not say_text:
                say_text = full_text

        return PlannerTurn(
            tool_calls=remaining_calls,
            say=say_text,
            done=done_text,
            text=full_text,
            usage=usage,
            model_parts=model_parts,
        )


    async def plan_stream(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        frames: list[bytes] | None = None,
        model: str = "",
    ) -> AsyncIterator[StreamEvent]:
        key = self._get_api_key()
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": self._build_contents(messages, frames),
            "generationConfig": {"temperature": 0.2},
        }
        if tools:
            body["tools"] = [{
                "functionDeclarations": [
                    {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": _convert_schema_for_gemini(t.get("parameters", {"type": "object", "properties": {}})),
                    }
                    for t in tools
                ]
            }]
        model_path = await self.resolve_model("planner", model)
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        chunks: list[dict[str, Any]] = []
        line_buf = ""
        try:
            async with self._client(self.timeout_s) as client:
                async with client.stream("POST", f"/{model_path}:streamGenerateContent?alt=sse", headers=headers, json=body) as resp:
                    if resp.status_code >= 400:
                        raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                        raise self._classify_http_error(resp.status_code, raw_err, key)
                    async for raw_line in resp.aiter_lines():
                        if not raw_line or not raw_line.startswith("data:"):
                            continue
                        payload = raw_line[5:].strip()
                        if not payload or payload == "[DONE]":
                            continue
                        try:
                            chunk = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        chunks.append(chunk)
                        for cand in chunk.get("candidates", ()):
                            for part in (cand.get("content") or {}).get("parts", ()):
                                if isinstance(part, dict) and part.get("text") and not tools:
                                    line_buf += str(part["text"])
                                    while "\n" in line_buf:
                                        completed, line_buf = line_buf.split("\n", 1)
                                        if completed.strip():
                                            yield StreamEvent(kind="line", line=completed.strip())
        except ProviderError:
            raise
        except (httpx.TimeoutException if httpx is not None else TimeoutError) as exc:
            raise ProviderError(self._safe_err(f"Gemini request timed out: {exc}", key), code="timeout", retryable=True) from exc
        except (httpx.HTTPError if httpx is not None else OSError) as exc:
            raise ProviderError(self._safe_err(f"Gemini unreachable: {exc}", key), code="unreachable", retryable=True) from exc
        if line_buf.strip() and not tools:
            yield StreamEvent(kind="line", line=line_buf.strip())
        yield StreamEvent(kind="turn_done", turn=self._parse_planner_chunks(chunks))

    async def plan_step(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        frames: list[bytes] | None = None,
        model: str = "",
    ) -> PlannerTurn:
        is_dynamic = not (model.strip() or (self.config.gemini.planner_model or "").strip())
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": self._build_contents(messages, frames),
            "generationConfig": {"temperature": 0.2},
        }
        if tools:
            decls = [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": _convert_schema_for_gemini(t.get("parameters", {"type": "object", "properties": {}})),
                }
                for t in tools
            ]
            body["tools"] = [{"functionDeclarations": decls}]

        attempts_budget = 4 if is_dynamic else 1
        last_err: ProviderError | None = None
        for _ in range(attempts_budget):
            model_path = await self.resolve_model("planner", model)
            try:
                chunks = await self._request_with_backoff(
                    "POST",
                    f"/{model_path}:streamGenerateContent?alt=sse",
                    json_body=body,
                    stream_sse=True,
                )
                assert isinstance(chunks, list)
                return self._parse_planner_chunks(chunks)
            except ProviderError as exc:
                last_err = exc
                if not is_dynamic or exc.code not in ("bad_request", "server_error", "timeout"):
                    raise
                self._unhealthy_models.add(model_path)
        assert last_err is not None
        raise last_err

    async def decide(
        self,
        *,
        prompt: str,
        context: dict[str, Any] | None = None,
        model: str = "",
    ) -> DecisionResult:
        model_path = await self.resolve_model("decider", model)
        ctx_str = json.dumps(context or {}, ensure_ascii=False)
        body = {
            "contents": [{"role": "user", "parts": [{"text": f"{prompt}\nContext: {ctx_str}"}]}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
                "responseSchema": DECIDER_SCHEMA,
            },
        }
        resp = await self._request_with_backoff(
            "POST",
            f"/{model_path}:generateContent",
            json_body=body,
            timeout_s=self.decider_timeout_s,
            stream_sse=False,
        )
        assert isinstance(resp, dict)
        raw_txt = self._extract_text(resp)
        try:
            parsed = json.loads(raw_txt)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"Invalid decider JSON: {raw_txt[:200]}", code="bad_response", retryable=False) from exc
        risk = max(0, min(4, int(parsed.get("risk", 1))))
        return DecisionResult(
            is_for_me=bool(parsed.get("is_for_me", True)),
            risk=risk,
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
        model_path = await self.resolve_model("stt", model)
        wav_bytes = pcm16_to_wav(audio_pcm16, sample_rate=sample_rate, channels=1)
        prompt = (
            "Transcribe this spoken user command verbatim (English, Hindi, or Hinglish). "
            f"Language hint: {language_hint}. Return JSON with 'text' and detected 'language' (en, hi, or hinglish)."
        )
        body = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": prompt},
                        {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav_bytes).decode("ascii")}},
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
                "responseSchema": STT_SCHEMA,
            },
        }
        resp = await self._request_with_backoff(
            "POST",
            f"/{model_path}:generateContent",
            json_body=body,
            stream_sse=False,
        )
        assert isinstance(resp, dict)
        raw_txt = self._extract_text(resp)
        try:
            parsed = json.loads(raw_txt)
            return TranscriptionResult(
                text=str(parsed.get("text", "")).strip(),
                language=str(parsed.get("language", "en")).strip().lower() or "en",
            )
        except json.JSONDecodeError:
            return TranscriptionResult(text=raw_txt.strip(), language="en")

    @staticmethod
    def _extract_text(resp: dict[str, Any]) -> str:
        parts_txt: list[str] = []
        for cand in resp.get("candidates", ()):
            for part in (cand.get("content") or {}).get("parts", ()):
                if isinstance(part, dict) and part.get("text"):
                    parts_txt.append(str(part["text"]))
        return "".join(parts_txt).strip()
