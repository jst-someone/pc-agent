"""Assistant Hub skeleton (full task lifecycle implemented in Phase 1)."""
from __future__ import annotations

from assistant.config import AssistantConfig, load_config
from assistant.nodes import NodeRegistry


class AssistantHub:
    """Headless asyncio hub coordinating sessions, brain, safety gate, and nodes."""

    def __init__(self, config: AssistantConfig | None = None, nodes: NodeRegistry | None = None) -> None:
        self.config = config or load_config()
        self.nodes = nodes or NodeRegistry(aliases=self.config.devices)
        self.running = False

    async def start(self) -> None:
        self.running = True

    async def stop(self) -> None:
        self.running = False
