"""Phase 9: Application integration adapters (L1 native/CLI/URI -> L2 UIA -> L3 vision)."""
from assistant.pc.adapters.base import (
    ALL_LAYERS,
    AdapterActionSpec,
    AdapterResult,
    AppAdapter,
    AppAdapterRegistry,
    AppDiscoveryEntry,
    FakeAppAdapter,
    GenericUiaAdapter,
    GenericVisionAdapter,
    Layer,
)
from assistant.pc.adapters.browser import BrowserAdapter
from assistant.pc.adapters.notepad_explorer import FileExplorerAdapter, NotepadAdapter
from assistant.pc.adapters.settings import SETTINGS_URIS, WindowsSettingsAdapter
from assistant.pc.adapters.vscode import VSCodeAdapter


def build_default_adapter_registry() -> AppAdapterRegistry:
    """Creates an AppAdapterRegistry populated with all built-in PC adapters."""
    reg = AppAdapterRegistry()
    reg.register(NotepadAdapter())
    reg.register(FileExplorerAdapter())
    reg.register(WindowsSettingsAdapter())
    reg.register(VSCodeAdapter())
    reg.register(BrowserAdapter())
    reg.register(GenericUiaAdapter())
    reg.register(GenericVisionAdapter())
    return reg


__all__ = [
    "ALL_LAYERS",
    "SETTINGS_URIS",
    "AdapterActionSpec",
    "AdapterResult",
    "AppAdapter",
    "AppAdapterRegistry",
    "AppDiscoveryEntry",
    "BrowserAdapter",
    "FakeAppAdapter",
    "FileExplorerAdapter",
    "GenericUiaAdapter",
    "GenericVisionAdapter",
    "Layer",
    "NotepadAdapter",
    "VSCodeAdapter",
    "WindowsSettingsAdapter",
    "build_default_adapter_registry",
]
