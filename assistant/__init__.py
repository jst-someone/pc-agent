"""AI Voice & Screen Assistant package for pc-agent (headlessly runnable)."""

from assistant.config import AssistantConfig, load_config, save_config
from assistant.nodes import FakeNode, NodeRegistry

__all__ = [
    "AssistantConfig",
    "FakeNode",
    "NodeRegistry",
    "load_config",
    "save_config",
]
