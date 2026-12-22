"""Configuration loader and credential-store helpers for the assistant.

Settings are stored in TOML under the user's profile (never in the repository)
and never contain API keys or tokens.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import logging
import os
from pathlib import Path
import re
import tomllib
from typing import Any

log = logging.getLogger("assistant.config")

DEFAULT_CONFIG_PATH = Path.home() / ".remote_pc_assistant.toml"
DEFAULT_WAKE_PHRASE = "hey onyx"
KEYRING_SERVICE = "pc-agent-assistant"
KEYRING_USERNAME = "gemini_api_key"

VALID_LANGUAGES = {"auto", "en", "hi", "hinglish"}
VALID_SPEAK_REPLIES = {"off", "voice_only", "always"}
VALID_TTS_ENGINES = {"kokoro", "sapi", "auto"}
VALID_MODES = {"dry-run", "background", "drive", "guide"}
VALID_SCOPES = {"private", "full"}
FORBIDDEN_SECRET_KEYS = {"api_key", "gemini_api_key", "secret", "token", "password"}

_GEMINI_KEY_PATTERN = re.compile(r"(?:AIza[0-9A-Za-z_\-]{16,}|AQ\.[0-9A-Za-z_\-]{16,})")


class ConfigError(ValueError):
    """Raised when strict assistant configuration loading encounters invalid data."""


@dataclass
class AssistantSettings:
    enabled: bool = False
    wake_enabled: bool = False
    language: str = "auto"
    wake_phrase: str = DEFAULT_WAKE_PHRASE
    wake_engine: str = "openwakeword"  # Single supported runtime engine: bundled hey_onyx v3 ONNX
    wake_sensitivity: float = 0.5
    wake_threshold: float = 0.6  # v3 operating point: th0.6 k3, 0 FA/10min TV soak, 5/5 detection
    wake_consecutive_frames: int = 3
    wake_profile: str = "strict"  # strict | legacy | commands (see assistant/voice/wake_tuning.py)
    wake_voiceprint_mode: str = ""  # "" = preset default (strict: off) | off | veto | bypass
    input_device: str = ""
    hotkey: str = "ctrl+space"
    speak_replies: str = "voice_only"
    follow_up_window_s: float = 8.0
    tts_engine: str = "kokoro"
    tts_voice: str = "af_heart"
    tts_hindi_voice: str = "hf_alpha"
    tts_speed: float = 1.0
    tts_python: str = ""
    default_mode: str = "dry-run"
    cursor_speed: float = 1.0  # 0.25 (slow) .. 3.0 (fast) for assistant cursor glide
    confirm_countdown_s: int = 30
    max_task_steps: int = 25
    max_task_duration_s: float = 300.0
    allow_terminal_tool: bool = False
    master_switch_default_minutes: int = 60


@dataclass
class GeminiSettings:
    key_source: str = "keyring"
    planner_model: str = ""
    decider_model: str = ""
    stt_model: str = ""
    live_model: str = ""
    use_live: bool = False  # Phase 11.3: stays OFF unless spike passes acceptance
    use_decider_model: bool = False
    max_frame_px: int = 1280
    jpeg_quality: int = 60
    daily_request_budget: int = 500


@dataclass
class PrivacySettings:
    scope: str = "private"
    store_debug_frames: bool = False
    redact_otp: bool = True
    disclosure_accepted: bool = False


@dataclass
class AssistantConfig:
    assistant: AssistantSettings = field(default_factory=AssistantSettings)
    gemini: GeminiSettings = field(default_factory=GeminiSettings)
    privacy: PrivacySettings = field(default_factory=PrivacySettings)
    devices: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "assistant": asdict(self.assistant),
            "gemini": asdict(self.gemini),
            "privacy": asdict(self.privacy),
            "devices": dict(self.devices),
        }

    def to_toml(self) -> str:
        lines: list[str] = []
        sections: list[tuple[str, dict[str, Any]]] = [
            ("assistant", asdict(self.assistant)),
            ("gemini", asdict(self.gemini)),
            ("privacy", asdict(self.privacy)),
            ("devices", dict(self.devices)),
        ]
        for idx, (sec_name, mapping) in enumerate(sections):
            if idx:
                lines.append("")
            lines.append(f"[{sec_name}]")
            for k, v in mapping.items():
                if k.lower() in FORBIDDEN_SECRET_KEYS:
                    continue
                lines.append(f"{_format_toml_key(k)} = {_format_toml_value(v)}")
        return "\n".join(lines) + "\n"


def _format_toml_key(key: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return key
    escaped = key.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _format_toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return f"{val:.4g}" if abs(val) < 1e6 else str(val)
    escaped = str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN
        return default
    return max(lo, min(hi, num))


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


def _as_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        norm = val.strip().lower()
        if norm in ("1", "true", "yes", "on"):
            return True
        if norm in ("0", "false", "no", "off", ""):
            return False
        return default
    return default


def _check_no_secrets(raw: dict[str, Any]) -> None:
    for sec_val in raw.values():
        if isinstance(sec_val, dict):
            for k in sec_val:
                if str(k).lower() in FORBIDDEN_SECRET_KEYS:
                    raise ConfigError(
                        f"Secret field {k!r} must not be stored in config; use keyring or GEMINI_API_KEY env."
                    )


def config_from_dict(raw: dict[str, Any]) -> AssistantConfig:
    if not isinstance(raw, dict):
        raise ConfigError("Root TOML document must be a table")
    _check_no_secrets(raw)

    a_raw = raw.get("assistant") if isinstance(raw.get("assistant"), dict) else {}
    g_raw = raw.get("gemini") if isinstance(raw.get("gemini"), dict) else {}
    p_raw = raw.get("privacy") if isinstance(raw.get("privacy"), dict) else {}
    d_raw = raw.get("devices") if isinstance(raw.get("devices"), dict) else {}

    lang = str(a_raw.get("language", "auto")).strip().lower()
    if lang not in VALID_LANGUAGES:
        lang = "auto"
    speak = str(a_raw.get("speak_replies", "voice_only")).strip().lower()
    if speak not in VALID_SPEAK_REPLIES:
        speak = "voice_only"
    tts_engine = str(a_raw.get("tts_engine", "kokoro")).strip().lower()
    if tts_engine not in VALID_TTS_ENGINES:
        tts_engine = "kokoro"
    mode = str(a_raw.get("default_mode", "dry-run")).strip().lower()
    if mode not in VALID_MODES:
        mode = "dry-run"
    scope = str(p_raw.get("scope", "private")).strip().lower()
    if scope not in VALID_SCOPES:
        scope = "private"

    assistant_cfg = AssistantSettings(
        enabled=_as_bool(a_raw.get("enabled", False), False),
        wake_enabled=_as_bool(a_raw.get("wake_enabled", False), False),
        language=lang,
        wake_phrase=str(a_raw.get("wake_phrase", DEFAULT_WAKE_PHRASE)).strip() or DEFAULT_WAKE_PHRASE,
        wake_engine=str(a_raw.get("wake_engine", "openwakeword")).strip() or "openwakeword",
        wake_threshold=_clamp_float(a_raw.get("wake_threshold", 0.6), 0.6, 0.05, 0.99),
        wake_consecutive_frames=_clamp_int(a_raw.get("wake_consecutive_frames", 3), 3, 1, 10),
        wake_sensitivity=_clamp_float(a_raw.get("wake_sensitivity", 0.5), 0.5, 0.05, 0.99),
        wake_profile=(str(a_raw.get("wake_profile", "strict")).strip().lower() if str(a_raw.get("wake_profile", "strict")).strip().lower() in ("strict", "legacy", "commands") else "strict"),
        wake_voiceprint_mode=(str(a_raw.get("wake_voiceprint_mode", "")).strip().lower() if str(a_raw.get("wake_voiceprint_mode", "")).strip().lower() in ("off", "veto", "bypass") else ""),
        input_device=str(a_raw.get("input_device", "")).strip(),
        hotkey=str(a_raw.get("hotkey", "ctrl+space")).strip() or "ctrl+space",
        speak_replies=speak,
        follow_up_window_s=max(0.0, float(a_raw.get("follow_up_window_s", 8.0))),
        tts_engine=tts_engine,
        tts_voice=str(a_raw.get("tts_voice", "af_heart")).strip() or "af_heart",
        tts_hindi_voice=str(a_raw.get("tts_hindi_voice", "hf_alpha")).strip() or "hf_alpha",
        tts_speed=_clamp_float(a_raw.get("tts_speed", 1.0), 1.0, 0.5, 2.0),
        tts_python=str(a_raw.get("tts_python", "")).strip(),
        default_mode=mode,
        confirm_countdown_s=_clamp_int(a_raw.get("confirm_countdown_s", 30), 30, 5, 300),
        allow_terminal_tool=_as_bool(a_raw.get("allow_terminal_tool", False), False),
        master_switch_default_minutes=_clamp_int(a_raw.get("master_switch_default_minutes", 60), 60, 1, 1440),
    )

    key_source = str(g_raw.get("key_source", "keyring")).strip() or "keyring"
    if key_source != "keyring" and not key_source.startswith("env:"):
        key_source = "keyring"

    gemini_cfg = GeminiSettings(
        key_source=key_source,
        planner_model=str(g_raw.get("planner_model", "")).strip(),
        decider_model=str(g_raw.get("decider_model", "")).strip(),
        stt_model=str(g_raw.get("stt_model", "")).strip(),
        live_model=str(g_raw.get("live_model", "")).strip(),
        use_decider_model=_as_bool(g_raw.get("use_decider_model", False), False),
        max_frame_px=_clamp_int(g_raw.get("max_frame_px", 1280), 1280, 320, 1920),
        jpeg_quality=_clamp_int(g_raw.get("jpeg_quality", 60), 60, 20, 95),
        daily_request_budget=_clamp_int(g_raw.get("daily_request_budget", 500), 500, 0, 100000),
    )

    privacy_cfg = PrivacySettings(
        scope=scope,
        store_debug_frames=_as_bool(p_raw.get("store_debug_frames", False), False),
        redact_otp=_as_bool(p_raw.get("redact_otp", True), True),
        disclosure_accepted=_as_bool(p_raw.get("disclosure_accepted", False), False),
    )

    devices_cfg = {
        str(k).strip().lower(): str(v).strip()
        for k, v in d_raw.items()
        if str(k).strip() and str(v).strip()
    }

    return AssistantConfig(
        assistant=assistant_cfg,
        gemini=gemini_cfg,
        privacy=privacy_cfg,
        devices=devices_cfg,
    )


def load_config(path: Path | str | None = None, *, strict: bool = False) -> AssistantConfig:
    cfg_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not cfg_path.exists():
        return AssistantConfig()
    try:
        raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        return config_from_dict(raw)
    except (OSError, tomllib.TOMLDecodeError, ConfigError) as exc:
        if strict:
            raise ConfigError(str(exc)) from exc
        log.warning("Invalid assistant config at %s (%s); using defaults", cfg_path, exc)
        return AssistantConfig()


def save_config(cfg: AssistantConfig, path: Path | str | None = None) -> Path:
    cfg_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".toml.tmp")
    tmp.write_text(cfg.to_toml(), encoding="utf-8")
    os.replace(tmp, cfg_path)
    return cfg_path


def load_api_key(cfg: AssistantConfig | None = None) -> str | None:
    """Reads the Gemini API key from OS keyring or an environment variable."""
    source = (cfg.gemini.key_source if cfg else "keyring").strip()
    if source.startswith("env:"):
        env_name = source[4:].strip() or "GEMINI_API_KEY"
        val = os.environ.get(env_name, "").strip()
        return val or None

    try:
        import keyring  # type: ignore

        stored = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
        if stored and stored.strip():
            return stored.strip()
    except Exception:
        pass

    fallback = os.environ.get("GEMINI_API_KEY", "").strip()
    return fallback or None


def store_api_key(api_key: str) -> bool:
    """Stores the Gemini API key in the OS credential store via keyring."""
    clean = (api_key or "").strip()
    if not clean:
        raise ValueError("API key must not be empty")
    try:
        import keyring  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "The 'keyring' package is not installed. Set GEMINI_API_KEY in your environment or install keyring."
        ) from exc
    keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, clean)
    return True


def redact_secret(text: str, secret: str | None = None) -> str:
    """Masks known API key patterns and an explicit secret in logs/errors."""
    out = str(text or "")
    if secret and len(secret.strip()) >= 6:
        out = out.replace(secret.strip(), "[REDACTED]")
    out = _GEMINI_KEY_PATTERN.sub("[REDACTED]", out)
    return out
