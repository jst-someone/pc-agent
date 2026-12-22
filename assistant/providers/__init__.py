"""Fused multi-provider abstractions (Freefall + DeskDive + Open-Skydive) and test fakes."""

from assistant.providers.anthropic import AnthropicProvider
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
from assistant.providers.cli_subscription import CLISubscriptionProvider
from assistant.providers.dexter import DexterPointerClient, DexterSecurityError, PointResult, validate_dexter_url
from assistant.providers.fake import FakeProvider
from assistant.providers.local_decider import LocalDecider
from assistant.providers.openai_compat import OpenAICompatProvider
from assistant.providers.router import RouterProvider, build_single_provider, detect_default_provider_spec, parse_provider_spec

__all__ = [
    "AnthropicProvider",
    "AssistantProvider",
    "CLISubscriptionProvider",
    "DecisionResult",
    "DexterPointerClient",
    "DexterSecurityError",
    "FakeProvider",
    "LocalDecider",
    "ModelInfo",
    "OpenAICompatProvider",
    "PlannerTurn",
    "PointResult",
    "ProviderError",
    "RouterProvider",
    "StreamEvent",
    "ToolCall",
    "TranscriptionResult",
    "build_single_provider",
    "detect_default_provider_spec",
    "parse_provider_spec",
    "validate_dexter_url",
]
