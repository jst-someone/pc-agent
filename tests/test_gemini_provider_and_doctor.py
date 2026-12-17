"""Unit tests for GeminiProvider (mocked httpx transport) and assistant.doctor."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from assistant.config import AssistantConfig, GeminiSettings, load_config
from assistant.doctor import run_doctor
from assistant.providers.base import ProviderError
from assistant.providers.gemini import GeminiProvider, _convert_schema_for_gemini, pcm16_to_wav


def _sse_body(chunks: list[dict]) -> bytes:
    lines: list[str] = []
    for ch in chunks:
        lines.append(f"data: {json.dumps(ch)}\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


class GeminiProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.secret = "AIzaTestFakeSecretKey9876543210"
        self.sleeps: list[float] = []

    async def _fake_sleep(self, delay: float) -> None:
        self.sleeps.append(delay)

    async def test_list_models_pagination_and_dynamic_resolve(self) -> None:
        seen_headers: list[tuple[str, str | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append((str(request.url), request.headers.get("x-goog-api-key")))
            self.assertNotIn(self.secret, str(request.url))
            self.assertEqual(request.headers.get("x-goog-api-key"), self.secret)
            if "pageToken=page2" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "models": [
                            {
                                "name": "models/gemini-2.5-flash-live-preview",
                                "supportedGenerationMethods": ["bidiGenerateContent"],
                            },
                            {
                                "name": "models/text-embedding-004",
                                "supportedGenerationMethods": ["embedContent"],
                            },
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "models/gemini-2.5-flash",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/gemini-2.5-flash-lite",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                    ],
                    "nextPageToken": "page2",
                },
            )

        prov = GeminiProvider(
            AssistantConfig(),
            api_key=self.secret,
            transport=httpx.MockTransport(handler),
            sleep_fn=self._fake_sleep,
        )
        models = await prov.list_models()
        self.assertEqual(len(models), 4)
        self.assertEqual(len(seen_headers), 2)

        # Config has blank model fields -> resolve dynamically from listed models
        planner = await prov.resolve_model("planner")
        decider = await prov.resolve_model("decider")
        live = await prov.resolve_model("live")
        self.assertEqual(planner, "models/gemini-2.5-flash")
        self.assertEqual(decider, "models/gemini-2.5-flash-lite")
        self.assertEqual(live, "models/gemini-2.5-flash-live-preview")

    async def test_plan_step_sse_streaming_tool_calls_frames_and_usage(self) -> None:
        captured_body: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertIn("streamGenerateContent", str(request.url))
            self.assertIn("alt=sse", str(request.url))
            if request.content:
                captured_body.update(json.loads(request.content.decode("utf-8")))
            chunks = [
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": "Checking volume. "},
                                    {"functionCall": {"name": "say", "args": {"text": "Setting volume to 50"}}},
                                ]
                            }
                        }
                    ]
                },
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"functionCall": {"name": "audio_set", "args": {"level": 50}}},
                                    {"functionCall": {"name": "done", "args": {"summary": "Volume set to 50%"}}},
                                ]
                            }
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 120,
                        "candidatesTokenCount": 35,
                        "totalTokenCount": 155,
                    },
                },
            ]
            return httpx.Response(
                200,
                content=_sse_body(chunks),
                headers={"Content-Type": "text/event-stream"},
            )

        cfg = AssistantConfig(gemini=GeminiSettings(planner_model="gemini-custom-flash"))
        prov = GeminiProvider(
            cfg,
            api_key=self.secret,
            transport=httpx.MockTransport(handler),
            sleep_fn=self._fake_sleep,
        )
        turn = await prov.plan_step(
            system_prompt="You are helpful.",
            messages=[{"role": "user", "text": "Set volume to 50%"}],
            tools=[
                {
                    "name": "audio_set",
                    "description": "Set volume",
                    "parameters": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "level": {"type": ["integer", "null"]},
                        },
                    },
                }
            ],
            frames=[b"\xff\xd8\xff\xe0fakejpg"],
        )

        self.assertEqual(turn.say, "Setting volume to 50")
        self.assertEqual(turn.done, "Volume set to 50%")
        self.assertEqual([c.name for c in turn.tool_calls], ["audio_set"])
        self.assertEqual(turn.tool_calls[0].args, {"level": 50})
        self.assertEqual(turn.usage["total_tokens"], 155)

        # Verify attached frame & normalized Gemini tool schema
        parts = captured_body["contents"][0]["parts"]
        inline_parts = [p for p in parts if "inlineData" in p]
        self.assertEqual(len(inline_parts), 1)
        self.assertEqual(base64.b64decode(inline_parts[0]["inlineData"]["data"]), b"\xff\xd8\xff\xe0fakejpg")
        decls = captured_body["tools"][0]["functionDeclarations"]
        self.assertNotIn("additionalProperties", decls[0]["parameters"])
        self.assertEqual(decls[0]["parameters"]["properties"]["level"]["type"], "INTEGER")
        self.assertTrue(decls[0]["parameters"]["properties"]["level"]["nullable"])

    async def test_retry_backoff_on_429_and_503_then_success(self) -> None:
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, text="rate limited temporarily")
            if attempts == 2:
                return httpx.Response(503, text="backend busy")
            return httpx.Response(
                200,
                content=_sse_body(
                    [{"candidates": [{"content": {"parts": [{"text": "All done."}]}}]}]
                ),
            )

        cfg = AssistantConfig(gemini=GeminiSettings(planner_model="gemini-flash"))
        prov = GeminiProvider(
            cfg,
            api_key=self.secret,
            transport=httpx.MockTransport(handler),
            max_retries=4,
            backoff_base_s=0.5,
            sleep_fn=self._fake_sleep,
        )
        turn = await prov.plan_step(
            system_prompt="sys",
            messages=[{"role": "user", "text": "hi"}],
            tools=[],
        )
        self.assertEqual(attempts, 3)
        self.assertEqual(self.sleeps, [0.5, 1.0])
        self.assertEqual(turn.done, "All done.")

    async def test_persistent_quota_exhausted_and_secret_redaction(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, text=f"RESOURCE_EXHAUSTED quota exceeded for {self.secret}")

        cfg = AssistantConfig(gemini=GeminiSettings(planner_model="gemini-flash"))
        prov = GeminiProvider(
            cfg,
            api_key=self.secret,
            transport=httpx.MockTransport(handler),
            max_retries=2,
            backoff_base_s=0.1,
            sleep_fn=self._fake_sleep,
        )
        with self.assertRaises(ProviderError) as ctx:
            await prov.plan_step(system_prompt="sys", messages=[{"role": "user", "text": "hi"}], tools=[])
        self.assertEqual(ctx.exception.code, "quota_exhausted")
        self.assertFalse(ctx.exception.retryable)
        self.assertNotIn(self.secret, str(ctx.exception))

    async def test_network_error_redacts_key_and_maps_to_unreachable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"failed with {self.secret}", request=request)

        cfg = AssistantConfig(gemini=GeminiSettings(planner_model="gemini-flash"))
        prov = GeminiProvider(
            cfg,
            api_key=self.secret,
            transport=httpx.MockTransport(handler),
            max_retries=2,
            backoff_base_s=0.05,
            sleep_fn=self._fake_sleep,
        )
        with self.assertRaises(ProviderError) as ctx:
            await prov.plan_step(system_prompt="sys", messages=[{"role": "user", "text": "hi"}], tools=[])
        self.assertEqual(ctx.exception.code, "unreachable")
        self.assertNotIn(self.secret, str(ctx.exception))

    async def test_cancellation_propagates_without_retry(self) -> None:
        calls = 0

        async def async_handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            raise asyncio.CancelledError()

        cfg = AssistantConfig(gemini=GeminiSettings(planner_model="gemini-flash"))
        prov = GeminiProvider(
            cfg,
            api_key=self.secret,
            transport=httpx.MockTransport(async_handler),
            max_retries=3,
            sleep_fn=self._fake_sleep,
        )
        with self.assertRaises(asyncio.CancelledError):
            await prov.list_models()
        self.assertEqual(calls, 1)
        self.assertEqual(self.sleeps, [])

    async def test_decide_and_transcribe_structured_json(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            schema = body["generationConfig"]["responseSchema"]
            if "is_for_me" in schema["properties"]:
                payload = {"is_for_me": True, "risk": 99, "step_done": False, "plan_stale": True, "reason": "risky"}
            else:
                payload = {"text": "notepad kholo", "language": "hinglish"}
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]},
            )

        cfg = AssistantConfig(
            gemini=GeminiSettings(decider_model="gemini-lite", stt_model="gemini-flash")
        )
        prov = GeminiProvider(
            cfg,
            api_key=self.secret,
            transport=httpx.MockTransport(handler),
        )
        dec = await prov.decide(prompt="Assess deleting C:\\Windows", context={"tool": "delete_path"})
        self.assertTrue(dec.is_for_me)
        self.assertEqual(dec.risk, 4)  # clamped to [0, 4]
        self.assertTrue(dec.plan_stale)

        stt = await prov.transcribe(audio_pcm16=b"\x01\x00" * 320, sample_rate=16000, language_hint="hi")
        self.assertEqual(stt.text, "notepad kholo")
        self.assertEqual(stt.language, "hinglish")

        wav_bytes = pcm16_to_wav(b"\x00\x00" * 100)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))

    def test_convert_schema_strips_additional_properties(self) -> None:
        out = _convert_schema_for_gemini(
            {"$schema": "x", "additionalProperties": False, "type": "object", "properties": {"a": {"type": "string"}}}
        )
        self.assertNotIn("$schema", out)
        self.assertNotIn("additionalProperties", out)
        self.assertEqual(out["type"], "OBJECT")
        self.assertEqual(out["properties"]["a"]["type"], "STRING")

    async def test_thought_signature_preserved_across_tool_turns_and_aq_key_redacted(self) -> None:
        seen_bodies: list[dict] = []
        aq_secret = "AQ.Ab8FakeSecretKey1234567890"

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen_bodies.append(body)
            if len(seen_bodies) == 1:
                chunks = [
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {"thought": True, "text": "internal thought"},
                                        {
                                            "functionCall": {"name": "battery", "args": {}},
                                            "thoughtSignature": "sig-abc-123",
                                        },
                                    ]
                                }
                            }
                        ]
                    }
                ]
            else:
                chunks = [{"candidates": [{"content": {"parts": [{"text": "Battery 100%."}]}}]}]
            return httpx.Response(200, content=_sse_body(chunks), headers={"Content-Type": "text/event-stream"})

        cfg = AssistantConfig(gemini=GeminiSettings(planner_model="gemini-3.5-flash-lite"))
        prov = GeminiProvider(cfg, api_key=aq_secret, transport=httpx.MockTransport(handler))
        t1 = await prov.plan_step(system_prompt="sys", messages=[{"role": "user", "text": "battery?"}], tools=[])
        self.assertEqual(t1.text, "")  # thought=True not leaked as user reply
        self.assertEqual(t1.tool_calls[0].extra.get("thoughtSignature"), "sig-abc-123")

        await prov.plan_step(
            system_prompt="sys",
            messages=[
                {"role": "user", "text": "battery?"},
                {
                    "role": "model",
                    "raw_parts": t1.model_parts,
                    "tool_calls": [{"name": "battery", "args": {}, "thoughtSignature": "sig-abc-123"}],
                },
                {"role": "user", "tool_results": [{"name": "battery", "result": {"ok": True}}]},
            ],
            tools=[],
        )
        model_parts_sent = seen_bodies[1]["contents"][1]["parts"]
        self.assertEqual(model_parts_sent[-1]["thoughtSignature"], "sig-abc-123")

        from assistant.config import redact_secret
        self.assertNotIn(aq_secret, redact_secret(f"error {aq_secret}"))


class AssistantDoctorTests(unittest.IsolatedAsyncioTestCase):
    async def test_doctor_pick_writes_models_without_secret(self) -> None:
        fake_key = "AIzaFakeDoctorSecretKey112233"

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "models/gemini-2.5-flash",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/gemini-2.5-flash-lite",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/gemini-2.5-flash-live-preview",
                            "supportedGenerationMethods": ["bidiGenerateContent"],
                        },
                    ]
                },
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "assistant.toml"
            cfg = AssistantConfig()
            with patch.dict(os.environ, {"GEMINI_API_KEY": fake_key}):
                prov = GeminiProvider(
                    cfg,
                    api_key=fake_key,
                    transport=httpx.MockTransport(handler),
                )
                report = await run_doctor(cfg, config_path=cfg_path, provider=prov, pick=True)

            self.assertTrue(report.ok)
            self.assertTrue(report.picked_saved)
            self.assertEqual(report.recommended["planner"], "gemini-2.5-flash")
            self.assertEqual(report.recommended["decider"], "gemini-2.5-flash-lite")
            self.assertEqual(report.recommended["live"], "gemini-2.5-flash-live-preview")

            raw = cfg_path.read_text(encoding="utf-8")
            self.assertNotIn(fake_key, raw)
            reloaded = load_config(cfg_path)
            self.assertEqual(reloaded.gemini.planner_model, "gemini-2.5-flash")
            self.assertEqual(reloaded.gemini.decider_model, "gemini-2.5-flash-lite")

            # Now run without --pick against the saved config -> all configured role checks pass
            with patch.dict(os.environ, {"GEMINI_API_KEY": fake_key}):
                report2 = await run_doctor(reloaded, config_path=cfg_path, provider=prov, pick=False)
            self.assertTrue(report2.ok)
            txt = report2.format_text()
            self.assertIn("[OK  ] planner_model", txt)
            self.assertNotIn(fake_key, txt)


if __name__ == "__main__":
    unittest.main()
