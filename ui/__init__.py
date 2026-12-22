"""Modular Windows 11 Fluent UI package for PC Agent."""
from __future__ import annotations

from ui.theme import px, sync_tk_scaling, theme_mgr
from ui.threading_utils import UiStallWatchdog, assert_ui_thread, is_ui_thread, register_ui_root, run_bg, ui_call

__all__ = [
    "UiStallWatchdog",
    "assert_ui_thread",
    "is_ui_thread",
    "px",
    "register_ui_root",
    "run_bg",
    "sync_tk_scaling",
    "theme_mgr",
    "ui_call",
]
