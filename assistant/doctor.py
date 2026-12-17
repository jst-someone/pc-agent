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
from typing import Any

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
    return report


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
