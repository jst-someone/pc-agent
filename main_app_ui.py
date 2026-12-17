"""
Main PC Agent Windows Desktop Application entrypoint.

Wraps the modular Windows 11 Fluent desktop UI (ui.app_shell.AppShell) and
native window state manager (ui.window_manager.WindowManager) while keeping
thread-safe IPC hooks for tray clicks, backend events, and clean shutdown.
"""
from __future__ import annotations

import logging
import threading

from ui.app_shell import AppShell

log = logging.getLogger("main_app_ui")

_lock = threading.Lock()
_thread_started = False
_open_requested = threading.Event()
_quit_requested = threading.Event()
_pending_view: str | None = None
_active_controller = None
_dirty_events: set[str] = set()
_dirty_lock = threading.Lock()


def open_window(controller, target_view: str | None = None) -> bool:
    """Opens or restores the main PC Agent Windows app cleanly without duplicating instances."""
    global _thread_started, _active_controller, _pending_view
    try:
        import tkinter  # noqa: F401
    except Exception:
        log.warning("tkinter unavailable; cannot open PC Agent window")
        return False

    with _lock:
        _active_controller = controller
        _pending_view = target_view
        _open_requested.set()
        if _thread_started:
            return True
        _thread_started = True

    threading.Thread(
        target=_run_ui_thread,
        args=(controller, target_view, False),
        daemon=True,
        name="pc-agent-app-ui",
    ).start()
    return True


def open_quick_command(controller) -> bool:
    """Opens the floating Ctrl+Space command & voice prompt bar (without forcing main window open)."""
    global _thread_started, _active_controller
    try:
        import tkinter  # noqa: F401
    except Exception:
        log.warning("tkinter unavailable; cannot open quick command bar")
        return False

    notify_event("open_quick_bar")
    with _lock:
        _active_controller = controller
        if _thread_started:
            return True
        _thread_started = True

    threading.Thread(
        target=_run_ui_thread,
        args=(controller, "assistant", True),
        daemon=True,
        name="pc-agent-app-ui",
    ).start()
    return True


def notify_event(event: str):
    """Notifies the open app window to refresh relevant state."""
    with _dirty_lock:
        _dirty_events.add(event)


def close_window():
    """Requests clean shutdown of the UI thread when quitting the agent."""
    _quit_requested.set()


def _drain_poll_state() -> tuple[bool, str | None, list[str], bool]:
    global _pending_view
    quit_now = _quit_requested.is_set()
    open_req = False
    view_target = None
    if _open_requested.is_set():
        _open_requested.clear()
        open_req = True
        with _lock:
            view_target = _pending_view
            _pending_view = None
    with _dirty_lock:
        events = list(_dirty_events)
        _dirty_events.clear()
    return quit_now, view_target, events, open_req


def _run_ui_thread(controller, initial_view: str | None, start_hidden: bool = False):
    global _thread_started
    try:
        RemotePCAppWindow(controller, initial_view=initial_view, start_hidden=start_hidden).run()
    except Exception:
        log.exception("Main PC Agent window crashed")
    finally:
        with _lock:
            _thread_started = False


class RemotePCAppWindow(AppShell):
    """Public UI window class wrapping AppShell & subscribing PhoneLinkHub events."""

    def __init__(self, controller, initial_view: str | None = None, start_hidden: bool = False):
        super().__init__(
            controller,
            initial_view=initial_view,
            poll_events_cb=_drain_poll_state,
            start_hidden=start_hidden,
        )

    def _on_hub_event(self, event: str):
        notify_event(f"hub:{event}")

    def _switch_view(self, key: str):
        self.switch_view(key)

    def _apply_responsive_shell(self, width: int, height: int):
        super()._apply_responsive_shell(width, height)

    def _on_deduplicate_devices(self):
        self.devices_page._on_deduplicate()
