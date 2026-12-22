"""Configuration loader and credential-store helpers for the assistant.

Settings are stored in TOML under the user's profile (never in the repository)
and never contain API keys or tokens. Fuses Freefall (`vendor:model`, per-app notes,
whisper-local, Dexter pointer) and DeskDive (5-role routing, HUD exclusion) settings.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import logging
import os
from pathlib import Path
import re
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        class _MiniTomlDecodeError(ValueError):
            pass

        def _parse_mini_toml(text: str) -> dict[str, Any]:
            root: dict[str, Any] = {}
            cur: dict[str, Any] = root
            for raw_line in text.splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    sec = line[1:-1].strip().strip('"').strip("'")
                    if not sec:
                        raise _MiniTomlDecodeError("Empty section header")
                    cur = root.setdefault(sec, {})
                    if not isinstance(cur, dict):
                        raise _MiniTomlDecodeError(f"Duplicate section {sec}")
                    continue
                if "=" not in line:
                    raise _MiniTomlDecodeError(f"Invalid TOML line: {line}")
                k, v = line.split("=", 1)
                key = k.strip().strip('"').strip("'")
                val_s = v.strip()
                in_q = False
                esc = False
                cleaned = []
                for ch in val_s:
                    if esc:
                        cleaned.append(ch)
                        esc = False
                        continue
                    if ch == "\\" and in_q:
                        cleaned.append(ch)
                        esc = True
                        continue
                    if ch == '"':
                        in_q = not in_q
                        cleaned.append(ch)
                        continue
                    if ch == "#" and not in_q:
                        break
                    cleaned.append(ch)
                val_s = "".join(cleaned).strip()
                if val_s == "true":
                    val: Any = True
                elif val_s == "false":
                    val = False
                elif val_s.startswith("[") and val_s.endswith("]"):
                    inner = val_s[1:-1].strip()
                    if not inner:
                        val = []
                    else:
                        items = []
                        for part in re.findall(r'"(?:\\.|[^"\\])*"|[^,]+', inner):
                            p = part.strip()
                            if not p:
                                continue
                            if p.startswith('"') and p.endswith('"'):
                                items.append(bytes(p[1:-1], "utf-8").decode("unicode_escape"))
                            else:
                                items.append(p)
                        val = items
                elif val_s.startswith('"') and val_s.endswith('"'):
                    val = bytes(val_s[1:-1], "utf-8").decode("unicode_escape")
                elif re.fullmatch(r"-?\d+", val_s):
                    val = int(val_s)
                elif re.fullmatch(r"-?\d+\.\d+(?:[eE][+-]?\d+)?", val_s):
                    val = float(val_s)
                else:
                    raise _MiniTomlDecodeError(f"Unsupported TOML value: {val_s}")
                cur[key] = val
            return root

        class _MiniTomllib:
            TOMLDecodeError = _MiniTomlDecodeError
            loads = staticmethod(_parse_mini_toml)

        tomllib = _MiniTomllib()  # type: ignore[assignment]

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
VALID_STT_BACKENDS = {"auto", "whisper-local", "provider"}
VALID_POINTER_BACKENDS = {"off", "dexter"}
FORBIDDEN_SECRET_KEYS = {
    "api_key",
    "gemini_api_key",
    "openai_api_key",
    "anthropic_api_key",
    "openrouter_api_key",
    "deepseek_api_key",
    "secret",
    "token",
    "password",
}

DEFAULT_EXCLUDED_APPS = (
    "1password",
    "bitwarden",
    "keepass",
    "keepassxc",
    "dashlane",
    "lastpass",
    "protonpass",
)

MAX_APP_NOTE_APPS = 10
MAX_NOTES_PER_APP = 5

_SECRET_PATTERN = re.compile(
    r"(?:AIza[0-9A-Za-z_\-]{16,}|AQ\.[0-9A-Za-z_\-]{16,}|sk-(?:ant-|or-v1-|proj-)?[0-9A-Za-z_\-]{16,})"
)

VENDOR_ENV_VARS: dict[str, tuple[str, ...]] = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY",),
    "deepseek": ("DEEPSEEK_API_KEY",),
    "openai-compat": ("FREEFALL_OPENAI_API_KEY", "OPENAI_API_KEY"),
    "ollama": ("OLLAMA_API_KEY",),
    "lmstudio": ("LMSTUDIO_API_KEY",),
    "vllm": ("VLLM_API_KEY", "OPENAI_API_KEY"),
    "dexter": ("FREEFALL_DEXTER_KEY", "DEXTER_SERVER_KEY"),
}


class ConfigError(ValueError):
    """Raised when strict assistant configuration loading encounters invalid data."""


@dataclass
class AssistantSettings:
    enabled: bool = False
    wake_enabled: bool = False
    language: str = "auto"
    wake_phrase: str = DEFAULT_WAKE_PHRASE
    wake_engine: str = "openwakeword"
    wake_sensitivity: float = 0.5
    wake_threshold: float = 0.6
    wake_consecutive_frames: int = 3
    wake_profile: str = "strict"
    wake_voiceprint_mode: str = ""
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
    cursor_speed: float = 1.0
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
    use_live: bool = False
    use_decider_model: bool = False
    max_frame_px: int = 1280
    jpeg_quality: int = 60
    daily_request_budget: int = 500


@dataclass
class FreefallSettings:
    """Fused Freefall + DeskDive + Opensky + OpenDive + agent-desktop configuration."""

    provider: str = "auto"  # auto | gemini:... | openai:... | anthropic:... | openrouter:... | deepseek:... | ollama:... | lmstudio:... | vllm:... | claudecode: | codex: | fake:demo
    decider: str = "local"  # local | vendor:model
    verifier: str = "local"  # local | vendor:model (DeskDive 5th role: post-action verification)
    stt_backend: str = "auto"  # auto | whisper-local | provider
    whisper_local_url: str = "http://127.0.0.1:8178/inference"
    openai_base_url: str = ""
    ollama_url: str = "http://127.0.0.1:11434/v1"
    lmstudio_url: str = "http://127.0.0.1:1234/v1"
    pointer_backend: str = "off"  # off | dexter
    dexter_url: str = ""
    streaming_lines: bool = True
    strict_snapshot_refs: bool = True  # vercel-labs/agent-desktop @s<id>:e<n> stale-ref rejection
    reject_on_human_activity: bool = True  # OpenDive pre-action human takeover staleness guard
    exclude_hud_from_capture: bool = True  # DeskDive automatic HUD exclusion
    accessibility_first: bool = False  # Fazm/Sai mode: UIA tree only unless vision fallback explicitly needed
    long_horizon_mode: bool = True  # Brain v5: sub-task checklist + 50-step / 600s autonomous multi-app budget
    long_horizon_max_steps: int = 50
    long_horizon_max_duration_s: float = 600.0
    verify_before_done: bool = True  # Brain v5: checklist & verifier judge before accepting done()
    clean_vision_in_drive: bool = True  # Brain v5: clean screenshot + zoom() in Drive mode (no SoM box clutter)
    assistive_pointer_tolerance: bool = False
    runs_dir: str = "runs"
    log_runs: bool = True
    excluded_apps: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDED_APPS))


@dataclass
class PrivacySettings:
    scope: str = "private"
    store_debug_frames: bool = False
    redact_otp: bool = True
    disclosure_accepted: bool = False
    consented_services_hash: str = ""


@dataclass
class AssistantConfig:
    assistant: AssistantSettings = field(default_factory=AssistantSettings)
    gemini: GeminiSettings = field(default_factory=GeminiSettings)
    privacy: PrivacySettings = field(default_factory=PrivacySettings)
    devices: dict[str, str] = field(default_factory=dict)
    freefall: FreefallSettings = field(default_factory=FreefallSettings)
    app_notes: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "assistant": asdict(self.assistant),
            "gemini": asdict(self.gemini),
            "privacy": asdict(self.privacy),
            "devices": dict(self.devices),
            "freefall": asdict(self.freefall),
            "app_notes": {k: list(v) for k, v in self.app_notes.items()},
        }

    def to_toml(self) -> str:
        lines: list[str] = []
        sections: list[tuple[str, dict[str, Any]]] = [
            ("assistant", asdict(self.assistant)),
            ("gemini", asdict(self.gemini)),
            ("privacy", asdict(self.privacy)),
            ("freefall", asdict(self.freefall)),
            ("devices", dict(self.devices)),
            ("app_notes", {k: list(v) for k, v in self.app_notes.items()}),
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
    if isinstance(val, (list, tuple)):
        return "[" + ", ".join(_format_toml_value(x) for x in val) + "]"
    escaped = str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if num != num:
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
                        f"Secret field {k!r} must not be stored in config; use keyring or provider API key env."
                    )


def _normalize_app_notes(raw_notes: Any) -> dict[str, list[str]]:
    if not isinstance(raw_notes, dict):
        return {}
    out: dict[str, list[str]] = {}
    for app, notes in raw_notes.items():
        if len(out) >= MAX_APP_NOTE_APPS:
            break
        key = str(app).strip().lower()
        if not key:
            continue
        if isinstance(notes, str):
            items = [notes.strip()] if notes.strip() else []
        elif isinstance(notes, (list, tuple)):
            items = [str(x).strip()[:200] for x in notes if str(x).strip()]
        else:
            items = []
        if items:
            out[key] = items[:MAX_NOTES_PER_APP]
    return out


def config_from_dict(raw: dict[str, Any]) -> AssistantConfig:
    if not isinstance(raw, dict):
        raise ConfigError("Root TOML document must be a table")
    _check_no_secrets(raw)

    a_raw = raw.get("assistant") if isinstance(raw.get("assistant"), dict) else {}
    g_raw = raw.get("gemini") if isinstance(raw.get("gemini"), dict) else {}
    p_raw = raw.get("privacy") if isinstance(raw.get("privacy"), dict) else {}
    d_raw = raw.get("devices") if isinstance(raw.get("devices"), dict) else {}
    f_raw = raw.get("freefall") if isinstance(raw.get("freefall"), dict) else {}
    n_raw = raw.get("app_notes") if isinstance(raw.get("app_notes"), dict) else {}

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
        cursor_speed=_clamp_float(a_raw.get("cursor_speed", 1.0), 1.0, 0.25, 3.0),
        confirm_countdown_s=_clamp_int(a_raw.get("confirm_countdown_s", 30), 30, 5, 300),
        max_task_steps=_clamp_int(a_raw.get("max_task_steps", 25), 25, 1, 50),
        max_task_duration_s=_clamp_float(a_raw.get("max_task_duration_s", 300.0), 300.0, 10.0, 600.0),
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
        use_live=_as_bool(g_raw.get("use_live", False), False),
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
        consented_services_hash=str(p_raw.get("consented_services_hash", "")).strip(),
    )

    stt_backend = str(f_raw.get("stt_backend", "auto")).strip().lower()
    if stt_backend not in VALID_STT_BACKENDS:
        stt_backend = "auto"
    pointer_backend = str(f_raw.get("pointer_backend", "off")).strip().lower()
    if pointer_backend not in VALID_POINTER_BACKENDS:
        pointer_backend = "off"
    raw_excl = f_raw.get("excluded_apps", list(DEFAULT_EXCLUDED_APPS))
    if isinstance(raw_excl, str):
        excl_apps = [x.strip().lower() for x in raw_excl.split(",") if x.strip()]
    elif isinstance(raw_excl, (list, tuple)):
        excl_apps = [str(x).strip().lower() for x in raw_excl if str(x).strip()]
    else:
        excl_apps = list(DEFAULT_EXCLUDED_APPS)

    freefall_cfg = FreefallSettings(
        provider=str(f_raw.get("provider", "auto")).strip() or "auto",
        decider=str(f_raw.get("decider", "local")).strip() or "local",
        verifier=str(f_raw.get("verifier", "local")).strip() or "local",
        stt_backend=stt_backend,
        whisper_local_url=str(f_raw.get("whisper_local_url", "http://127.0.0.1:8178/inference")).strip()
        or "http://127.0.0.1:8178/inference",
        openai_base_url=str(f_raw.get("openai_base_url", "")).strip(),
        ollama_url=str(f_raw.get("ollama_url", "http://127.0.0.1:11434/v1")).strip()
        or "http://127.0.0.1:11434/v1",
        lmstudio_url=str(f_raw.get("lmstudio_url", "http://127.0.0.1:1234/v1")).strip()
        or "http://127.0.0.1:1234/v1",
        pointer_backend=pointer_backend,
        dexter_url=str(f_raw.get("dexter_url", "")).strip(),
        streaming_lines=_as_bool(f_raw.get("streaming_lines", True), True),
        strict_snapshot_refs=_as_bool(f_raw.get("strict_snapshot_refs", True), True),
        reject_on_human_activity=_as_bool(f_raw.get("reject_on_human_activity", True), True),
        exclude_hud_from_capture=_as_bool(f_raw.get("exclude_hud_from_capture", True), True),
        accessibility_first=_as_bool(f_raw.get("accessibility_first", False), False),
        long_horizon_mode=_as_bool(f_raw.get("long_horizon_mode", True), True),
        long_horizon_max_steps=_clamp_int(f_raw.get("long_horizon_max_steps", 50), 50, 10, 100),
        long_horizon_max_duration_s=_clamp_float(f_raw.get("long_horizon_max_duration_s", 600.0), 600.0, 60.0, 1200.0),
        verify_before_done=_as_bool(f_raw.get("verify_before_done", True), True),
        clean_vision_in_drive=_as_bool(f_raw.get("clean_vision_in_drive", True), True),
        assistive_pointer_tolerance=_as_bool(f_raw.get("assistive_pointer_tolerance", False), False),
        runs_dir=str(f_raw.get("runs_dir", "runs")).strip() or "runs",
        log_runs=_as_bool(f_raw.get("log_runs", True), True),
        excluded_apps=excl_apps,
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
        freefall=freefall_cfg,
        app_notes=_normalize_app_notes(n_raw),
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


def load_provider_api_key(vendor: str, cfg: AssistantConfig | None = None) -> str | None:
    v = (vendor or "").strip().lower()
    if v in ("gemini", "google"):
        return load_api_key(cfg)
    try:
        import keyring  # type: ignore

        stored = keyring.get_password(KEYRING_SERVICE, f"{v}_api_key")
        if stored and stored.strip():
            return stored.strip()
    except Exception:
        pass
    for env_name in VENDOR_ENV_VARS.get(v, ()):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    return None


def store_provider_api_key(vendor: str, api_key: str) -> bool:
    v = (vendor or "gemini").strip().lower()
    if v in ("gemini", "google"):
        return store_api_key(api_key)
    clean = (api_key or "").strip()
    if not clean:
        raise ValueError("API key must not be empty")
    try:
        import keyring  # type: ignore
    except ImportError as exc:
        env_hint = (VENDOR_ENV_VARS.get(v) or ("API_KEY",))[0]
        raise RuntimeError(
            f"The 'keyring' package is not installed. Set {env_hint} in your environment or install keyring."
        ) from exc
    keyring.set_password(KEYRING_SERVICE, f"{v}_api_key", clean)
    return True


def store_api_key(api_key: str) -> bool:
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
    out = str(text or "")
    if secret and len(secret.strip()) >= 6:
        out = out.replace(secret.strip(), "[REDACTED]")
    out = _SECRET_PATTERN.sub("[REDACTED]", out)
    return out
