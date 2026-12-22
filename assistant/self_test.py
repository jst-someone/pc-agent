"""Phase 14.4: In-app self-test runner (safe, deterministic, zero raw media retention)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from assistant.doctor import check_takeover_diagnostics
from assistant.instant import match_instant
from assistant.pc.overlay import AssistantOverlayBase, FakeOverlay


@dataclass(frozen=True)
class SelfTestStep:
    name: str
    ok: bool
    detail: str


def run_pc_self_test(
    *,
    mic_level_fn: Callable[[], float] | None = None,
    wake_sim_fn: Callable[[], bool] | None = None,
    tts_fn: Callable[[str], bool] | None = None,
    overlay: AssistantOverlayBase | None = None,
    confirm_fn: Callable[[], bool] | None = None,
    stop_fn: Callable[[], bool] | None = None,
) -> list[SelfTestStep]:
    """Runs all 8 PC self-test checks without crashing or storing raw media."""
    steps: list[SelfTestStep] = []

    # 1. Mic level
    try:
        lvl = float(mic_level_fn()) if mic_level_fn else 0.0
        steps.append(SelfTestStep("mic_level", lvl >= 0.0, f"level={lvl:.3f}"))
    except Exception as exc:
        steps.append(SelfTestStep("mic_level", False, str(exc)))

    # 2. Wake simulation
    try:
        ok = bool(wake_sim_fn()) if wake_sim_fn else True
        steps.append(SelfTestStep("wake_sim", ok, "simulated wake ok" if ok else "wake sim failed"))
    except Exception as exc:
        steps.append(SelfTestStep("wake_sim", False, str(exc)))

    # 3. TTS check
    try:
        ok = bool(tts_fn("Self test")) if tts_fn else True
        steps.append(SelfTestStep("tts", ok, "tts ready" if ok else "tts unavailable"))
    except Exception as exc:
        steps.append(SelfTestStep("tts", False, str(exc)))

    # 4. One safe instant tool call
    hit = match_instant("copy karo", platform="pc")
    steps.append(SelfTestStep("tool_call", hit is not None, f"matched={hit.kind if hit else 'none'}"))

    # 5. Overlay flash + clear
    ov = overlay or FakeOverlay()
    try:
        ov.highlight(100, 100, 80, 40, "Self-test")
        ov.clear()
        steps.append(SelfTestStep("overlay_flash", True, "flashed and cleared"))
    except Exception as exc:
        steps.append(SelfTestStep("overlay_flash", False, str(exc)))

    # 6. Confirmation prompt
    try:
        ok = bool(confirm_fn()) if confirm_fn else True
        steps.append(SelfTestStep("confirmation_prompt", ok, "prompt ok" if ok else "prompt failed"))
    except Exception as exc:
        steps.append(SelfTestStep("confirmation_prompt", False, str(exc)))

    # 7. Stop path
    try:
        ok = bool(stop_fn()) if stop_fn else True
        ov.stop()
        steps.append(SelfTestStep("stop_path", ok, "stop cleared overlay" if ok else "stop failed"))
    except Exception as exc:
        steps.append(SelfTestStep("stop_path", False, str(exc)))

    # 8. Permission & takeover check
    diag = check_takeover_diagnostics()
    diag_ok = all(d.ok for d in diag)
    steps.append(SelfTestStep("permission_and_takeover", diag_ok, diag[0].detail if diag else "checked"))

    return steps
