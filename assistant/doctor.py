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
from assistant.providers.gemini import GeminiProvider, _normalize_model_path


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


def _pick_best_models(models: list[ModelInfo]) -> dict[str, str]:
    usable = [
        m for m in models
        if "gemini" in m.name.lower()
        and not any(bad in m.name.lower() for bad in ("embedding", "aqa", "imagen", "veo", "tts"))
    ]
    picked: dict[str, str] = {}
    for role, needed_method in ROLE_METHODS.items():
        cands = [m for m in usable if needed_method in m.supported_methods]
        if not cands:
            continue

        def _score(m: ModelInfo) -> tuple[int, str]:
            low = m.name.lower()
            if role == "decider":
                tier = 0 if "lite" in low else (1 if "flash" in low else 2)
            elif role == "live":
                tier = 0 if ("live" in low or "native-audio" in low or "flash" in low) else 1
            else:
                tier = 0 if ("flash" in low and "lite" not in low) else (1 if "flash" in low else 2)
            preview_penalty = 1 if ("exp" in low or "preview" in low) else 0
            return (tier * 2 + preview_penalty, low)

        picked[role] = min(cands, key=_score).name.removeprefix("models/")
    return picked


async def run_doctor(
    config: AssistantConfig | None = None,
    *,
    config_path: Path | None = None,
    provider: AssistantProvider | None = None,
    pick: bool = False,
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
        report.recommended = _pick_best_models(models)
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
        ("keyring", "Windows Credential Manager API key storage", "pip install keyring"),
        ("sounddevice", "PC microphone capture (Phase 2)", "pip install sounddevice"),
        ("openwakeword", "On-device 'Hey Agent' wake phrase (Phase 2)", "pip install openwakeword"),
        ("uiautomation", "Windows UI Automation element control (Phase 3)", "pip install uiautomation"),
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

    adb_found = bool(shutil.which("adb"))
    report.checks.append(
        DoctorCheck(
            "dep_adb",
            adb_found,
            "adb available in PATH" if adb_found else "adb not in PATH (adb_bridge checks SDK platform-tools)",
            "" if adb_found else "Install Android SDK platform-tools if using ADB fallback node.",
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
