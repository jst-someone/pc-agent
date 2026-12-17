"""Windows PC GUI control package (frame ring, UIA backend, overlay, kill switch, PC node)."""
from assistant.pc.frames import (
    CapturedFrame,
    FakeFrameGrabber,
    FrameGrabber,
    FrameRingBuffer,
    GrabbedScreen,
    MssFrameGrabber,
    ProcessBinding,
    ScreenObserver,
    query_window_process_info,
)
from assistant.pc.kill_switch import (
    AGENT_INJECTED_TAG,
    EscapeSequenceDetector,
    FakeKillSwitchMonitor,
    TakeoverFilter,
    Win32KillSwitchMonitor,
)
from assistant.pc.overlay import (
    AssistantOverlayBase,
    FakeOverlay,
    OverlayShape,
    WindowsOverlay,
    create_default_overlay,
)
from assistant.pc.pc_node import WindowsPCNode
from assistant.pc.uia import FakeUIABackend, UIABackend, UIAElementRecord, WindowsUIABackend

__all__ = [
    "AGENT_INJECTED_TAG",
    "AssistantOverlayBase",
    "CapturedFrame",
    "EscapeSequenceDetector",
    "FakeFrameGrabber",
    "FakeKillSwitchMonitor",
    "FakeOverlay",
    "FakeUIABackend",
    "FrameGrabber",
    "FrameRingBuffer",
    "GrabbedScreen",
    "MssFrameGrabber",
    "OverlayShape",
    "ProcessBinding",
    "ScreenObserver",
    "TakeoverFilter",
    "UIABackend",
    "UIAElementRecord",
    "Win32KillSwitchMonitor",
    "WindowsOverlay",
    "WindowsPCNode",
    "WindowsUIABackend",
    "create_default_overlay",
    "query_window_process_info",
]
