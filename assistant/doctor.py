"""Assistant Doctor: validates Gemini API access, configured models, and optional deps.

Usage:
  python -m assistant.doctor
  python -m assistant.doctor --pick
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Callable

from assistant.config import DEFAULT_CONFIG_PATH, AssistantConfig, load_api_key, load_config, save_config
from assistant.providers.base import AssistantProvider, ModelInfo, ProviderError
from assistant.providers.gemini import GeminiProvider, _normalize_model_path, pick_best_models, rank_models_for_role


ROLE_METHODS = {
    "planner": "generateContent",
    "decider": "generateContent",
    "stt": "generateContent",
    "live": "bidiGenerateContent",
}


@dataclass
class DoctorCheck:
    name: str
    ok: bool
    detail: str
    fix: str = ""


@dataclass
class DoctorReport:
    checks: list[DoctorCheck] = field(default_factory=list)
    recommended: dict[str, str] = field(default_factory=dict)
    picked_saved: bool = False

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks if c.name in ("api_key", "models_list", "planner_model"))

    def format_text(self) -> str:
        lines = ["Assistant Doctor Report", "=" * 24]
        for c in self.checks:
            tag = "OK  " if c.ok else "WARN"
            lines.append(f"[{tag}] {c.name}: {c.detail}")
            if not c.ok and c.fix:
                lines.append(f"       Fix: {c.fix}")
        if self.recommended:
            lines.append("")
            lines.append("Recommended models:")
            for role, mid in self.recommended.items():
                lines.append(f"  {role}_model = \"{mid}\"")
        if self.picked_saved:
            lines.append("Saved picked models to assistant config.")
        return "\n".join(lines)


async def _probe_live_pick(prov: GeminiProvider, models: list[ModelInfo], picked: dict[str, str]) -> dict[str, str]:
    """Probes top generateContent candidates with a quick 5s timeout so --pick skips 404/503 models."""
    out = dict(picked)
    fast_prov = GeminiProvider(
        prov.config,
        api_key=prov._explicit_key,
        base_url=prov.base_url,
        transport=prov._transport,
        timeout_s=5.0,
        max_retries=1,
    )
    for role in ("planner", "decider", "stt"):
        ranked = rank_models_for_role(role, models)[:6]
        for cand in ranked:
            short = cand.name.removeprefix("models/")
            try:
                await fast_prov.plan_step(
                    system_prompt="Reply OK.",
                    messages=[{"role": "user", "text": "OK"}],
                    tools=[],
                    model=short,
                )
                out[role] = short
                break
            except ProviderError:
                continue
    return out


async def run_doctor(
    config: AssistantConfig | None = None,
    *,
    config_path: Path | None = None,
    provider: AssistantProvider | None = None,
    pick: bool = False,
    probe: bool | None = None,
) -> DoctorReport:
    cfg_path = config_path or DEFAULT_CONFIG_PATH
    cfg = config or load_config(cfg_path)
    report = DoctorReport()

    key = load_api_key(cfg)
    if key:
        report.checks.append(DoctorCheck("api_key", True, f"Configured via {cfg.gemini.key_source}"))
    else:
        report.checks.append(
            DoctorCheck(
                "api_key",
                False,
                "No Gemini API key found",
                "Set GEMINI_API_KEY in your environment or store it in Windows Credential Manager via keyring.",
            )
        )

    prov = provider or GeminiProvider(cfg)
    models: list[ModelInfo] = []
    if key or provider is not None:
        try:
            models = await prov.list_models()
            report.checks.append(DoctorCheck("models_list", True, f"Fetched {len(models)} Gemini model(s)"))
        except ProviderError as exc:
            report.checks.append(
                DoctorCheck(
                    "models_list",
                    False,
                    str(exc),
                    "Verify GEMINI_API_KEY is valid and your PC can reach generativelanguage.googleapis.com.",
                )
            )
    else:
        report.checks.append(
            DoctorCheck(
                "models_list",
                False,
                "Skipped models check because API key is missing",
                "Configure GEMINI_API_KEY and re-run `python -m assistant.doctor --pick`.",
            )
        )

    if models:
        report.recommended = pick_best_models(models)
        should_probe = bool(probe) if probe is not None else (pick and isinstance(prov, GeminiProvider) and prov._transport is None)
        if should_probe and isinstance(prov, GeminiProvider):
            report.recommended = await _probe_live_pick(prov, models, report.recommended)
        by_name = {_normalize_model_path(m.name): m for m in models}
        if pick:
            for role, mid in report.recommended.items():
                setattr(cfg.gemini, f"{role}_model", mid)
            save_config(cfg, cfg_path)
            report.picked_saved = True

        for role, needed_method in ROLE_METHODS.items():
            configured = str(getattr(cfg.gemini, f"{role}_model", "") or "").strip()
            if not configured:
                rec = report.recommended.get(role, "")
                report.checks.append(
                    DoctorCheck(
                        f"{role}_model",
                        role in ("decider", "live", "stt"),  # planner is critical; others can auto-resolve or are optional
                        f"Not set (auto-resolves to {rec or 'none'})",
                        f"Run `python -m assistant.doctor --pick` to pin {role}_model = {rec!r}.",
                    )
                )
                continue
            norm = _normalize_model_path(configured)
            info = by_name.get(norm)
            if info is None:
                rec = report.recommended.get(role, "")
                report.checks.append(
                    DoctorCheck(
                        f"{role}_model",
                        False,
                        f"Configured model '{configured}' was not found in Gemini models list",
                        f"Run `python -m assistant.doctor --pick` (suggested: {rec})." if rec else "Choose a valid model ID.",
                    )
                )
            elif needed_method not in info.supported_methods:
                rec = report.recommended.get(role, "")
                report.checks.append(
                    DoctorCheck(
                        f"{role}_model",
                        False,
                        f"Model '{configured}' does not support {needed_method}",
                        f"Switch to {rec!r} via `python -m assistant.doctor --pick`." if rec else f"Pick a model supporting {needed_method}.",
                    )
                )
            else:
                report.checks.append(DoctorCheck(f"{role}_model", True, f"'{configured}' supports {needed_method}"))

    # Optional dependency checks (plain install instructions)
    opt_deps = [
        ("keyring", "Windows Credential Manager API key storage", "pip install -r requirements-assistant.txt"),
        ("sounddevice", "PC microphone capture (Phase 2)", "pip install -r requirements-assistant.txt"),
        ("openwakeword", "Optional ONNX wake engine (built-in SAPI 'Hey Onyx' always available)", "pip install -r requirements-assistant.txt"),
        ("webrtcvad", "Hardware VAD (Phase 2)", "pip install -r requirements-assistant.txt"),
        ("pyttsx3", "Offline SAPI PC speech synthesis fallback (Phase 2)", "pip install -r requirements-assistant.txt"),
        ("uiautomation", "Windows UI Automation element control (Phase 3)", "pip install -r requirements-assistant.txt"),
    ]
    for mod_name, purpose, cmd in opt_deps:
        present = importlib.util.find_spec(mod_name) is not None
        report.checks.append(
            DoctorCheck(
                f"dep_{mod_name}",
                present,
                f"Installed ({purpose})" if present else f"Missing ({purpose})",
                "" if present else f"Install optional package: {cmd}",
            )
        )

    try:
        from adb_bridge import find_adb

        adb_path = find_adb()
    except Exception:
        adb_path = shutil.which("adb")
    adb_found = bool(adb_path)
    report.checks.append(
        DoctorCheck(
            "dep_adb",
            adb_found,
            f"adb available ({adb_path})" if adb_found else "adb not found in PATH or Android SDK",
            "" if adb_found else "Install Android SDK platform-tools if using ADB fallback node.",
        )
    )

    from assistant.voice.tts import discover_kokoro_python

    kokoro_py = discover_kokoro_python(cfg.assistant.tts_python)
    report.checks.append(
        DoctorCheck(
            "tts_engine",
            True,
            f"Kokoro-82M ({cfg.assistant.tts_voice} / {cfg.assistant.tts_hindi_voice}) via {kokoro_py}"
            if (cfg.assistant.tts_engine != "sapi" and kokoro_py)
            else "Windows SAPI fallback (pyttsx3 / System.Speech)",
        )
    )
    report.checks.extend(check_wake_diagnostics(cfg))
    report.checks.extend(check_takeover_diagnostics())
    report.checks.extend(check_platform_capabilities())
    return report


def check_platform_capabilities() -> list[DoctorCheck]:
    """Reports the Phase 16 platform capability summary table."""
    from assistant.platform import get_platform_bundle

    bundle = get_platform_bundle()
    avail = sum(1 for c in bundle.capability_report() if c.available)
    total = len(bundle.capability_report())
    return [
        DoctorCheck(
            "platform_capabilities",
            avail > 0,
            f"{bundle.platform_name}: {avail}/{total} capabilities available",
        )
    ]


def check_takeover_diagnostics() -> list[DoctorCheck]:
    """Verifies TakeoverFilter + AGENT_INJECTED_TAG filtering is functional (Phase 13.3)."""
    try:
        from assistant.pc.kill_switch import AGENT_INJECTED_TAG, EscapeSequenceDetector, TakeoverFilter

        tf = TakeoverFilter()
        tf.set_task_active(True)
        ignores_agent = not tf.is_human_mouse(msg=0x0200, x=100, y=100, injected=True, extra_info=AGENT_INJECTED_TAG)
        catches_human = tf.is_human_key(vk=0x41, injected=False, extra_info=0)
        det = EscapeSequenceDetector(window_s=1.0)
        esc_ok = (not det.on_escape_key(1.0)) and det.on_escape_key(1.2)
        ok = bool(ignores_agent and catches_human and esc_ok)
        return [
            DoctorCheck(
                "takeover_filter",
                ok,
                "TakeoverFilter ignores AGENT_INJECTED_TAG, detects human input, and Esc×2 kill switch ready"
                if ok
                else "TakeoverFilter self-check failed",
            )
        ]
    except Exception as exc:
        return [DoctorCheck("takeover_filter", False, f"TakeoverFilter unavailable: {exc}")]


def _probe_windows_mic_privacy() -> tuple[bool, str]:
    if sys.platform != "win32":
        return True, "Non-Windows microphone privacy check skipped"
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for sub in (
                r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone",
                r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone\NonPackaged",
            ):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        val, _ = winreg.QueryValueEx(k, "Value")
                        if str(val).strip().lower() == "deny":
                            return False, f"Windows microphone privacy access is Deny ({sub})"
                except OSError:
                    continue
        return True, "Windows microphone privacy permission allows desktop apps"
    except Exception as exc:
        return True, f"Mic privacy check inconclusive ({exc})"


def _probe_sapi_recognizers() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "System.Speech requires Windows"
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Add-Type -AssemblyName System.Speech; "
                "$r = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers(); "
                "if ($r.Count -gt 0) { ($r | ForEach-Object { $_.Culture.Name }) -join ',' } else { '' }",
            ],
            capture_output=True,
            text=True,
            timeout=6.0,
            creationflags=flags,
        )
        cultures = (res.stdout or "").strip()
        if res.returncode == 0 and cultures:
            return True, f"Windows Speech recognizers installed ({cultures})"
        return False, "No Windows Speech recognizer installed"
    except Exception as exc:
        return False, f"Windows Speech probe failed ({exc})"


def check_wake_diagnostics(
    cfg: AssistantConfig,
    *,
    recognizer_probe: Callable[[], tuple[bool, str]] | None = None,
    input_devices_probe: Callable[[], list[dict]] | None = None,
    mic_privacy_probe: Callable[[], tuple[bool, str]] | None = None,
    model_exists_probe: Callable[[str], bool] | None = None,
) -> list[DoctorCheck]:
    """Checks recognizer installation, input device availability, mic privacy permission, and wake model file."""
    checks: list[DoctorCheck] = []
    eng = str(getattr(cfg.assistant, "wake_engine", "openwakeword") or "openwakeword").strip().lower()
    phrase = str(getattr(cfg.assistant, "wake_phrase", "hey onyx") or "hey onyx").strip()

    # 1. Recognizer installed
    if eng == "openwakeword":
        oww_ok = importlib.util.find_spec("openwakeword") is not None and importlib.util.find_spec("onnxruntime") is not None
        checks.append(
            DoctorCheck(
                "wake_recognizer",
                oww_ok,
                "openWakeWord + onnxruntime installed" if oww_ok else "openWakeWord or onnxruntime not installed",
                "" if oww_ok else "Install extras via `pip install -r requirements-assistant.txt` or switch wake_engine='sapi'.",
            )
        )
    else:
        rec_ok, rec_msg = (recognizer_probe or _probe_sapi_recognizers)()
        checks.append(
            DoctorCheck(
                "wake_recognizer",
                rec_ok,
                rec_msg,
                "" if rec_ok else "Enable a Windows Speech Recognition language pack in Settings -> Time & language -> Speech.",
            )
        )

    # 2. Input device available
    if input_devices_probe is not None:
        mics = input_devices_probe()
    else:
        from assistant.voice.audio import list_input_devices

        mics = list_input_devices()
    wanted_mic = str(getattr(cfg.assistant, "input_device", "") or "").strip()
    if not mics:
        checks.append(
            DoctorCheck(
                "wake_input_device",
                False,
                "No active microphone input device detected",
                "Connect a microphone or install `sounddevice` and grant mic access.",
            )
        )
    elif wanted_mic:
        matched = any(wanted_mic.lower() in str(m.get("name", "")).lower() or str(m.get("index")) == wanted_mic for m in mics)
        checks.append(
            DoctorCheck(
                "wake_input_device",
                matched,
                f"Configured microphone ready ({wanted_mic})" if matched else f"Configured microphone {wanted_mic!r} not found",
                "" if matched else "Pick an available microphone in Assistant -> Hands-Free Setup.",
            )
        )
    else:
        default_name = next((m["name"] for m in mics if m.get("default")), mics[0]["name"])
        checks.append(DoctorCheck("wake_input_device", True, f"{len(mics)} input device(s) available (default: {default_name})"))

    # 3. Mic privacy permission
    priv_ok, priv_msg = (mic_privacy_probe or _probe_windows_mic_privacy)()
    checks.append(
        DoctorCheck(
            "wake_mic_privacy",
            priv_ok,
            priv_msg,
            "" if priv_ok else "Enable 'Allow desktop apps to access your microphone' in Windows Settings -> Privacy -> Microphone.",
        )
    )

    # 4. Wake model file / grammar
    slug = phrase.lower().replace(" ", "_")
    custom_dir = Path.home() / ".remote_pc_wake_models"
    if model_exists_probe is not None:
        has_model = bool(model_exists_probe(phrase))
    elif eng == "sapi":
        has_model = True  # Dynamic SAPI phrase grammar compiled at start()
    else:
        bundled = Path(__file__).resolve().parent / "voice" / "models" / f"{slug}.onnx"
        has_model = bundled.exists() or any((custom_dir / f"{n}.onnx").exists() for n in (slug, phrase))
        if not has_model:
            try:
                import openwakeword  # type: ignore

                has_model = slug in (getattr(openwakeword, "MODELS", {}) or {})
            except Exception:
                has_model = False

    if eng == "sapi":
        checks.append(DoctorCheck("wake_model_file", True, f"Dynamic SAPI grammar ready for {phrase!r}"))
    else:
        checks.append(
            DoctorCheck(
                "wake_model_file",
                has_model,
                f"ONNX wake model ready for {phrase!r}" if has_model else f"No ONNX model for {phrase!r} — using push-to-talk",
                "" if has_model else f"Bundled model missing; reinstall or place custom model at {custom_dir / (slug + '.onnx')}.",
            )
        )
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="assistant.doctor", description="Verify Gemini models and assistant dependencies.")
    parser.add_argument("--pick", action="store_true", help="Auto-pick available Gemini models and save to config.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to assistant TOML config.")
    args = parser.parse_args(argv)
    report = asyncio.run(run_doctor(config_path=args.config, pick=args.pick))
    print(report.format_text())
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
