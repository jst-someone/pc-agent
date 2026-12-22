"""Section 9.3 Safety Gate: normalization, hard-deny rules, always-confirm rules, heuristic & optional decider.

Strict gate order:
  1. Hard deny (never overridable)
  2. Always confirm (never lowered by risk score)
  3. Heuristic risk check + optional Gemini decider (can only raise caution >= 3)
  4. Element-name floor (risky labels always ask, even if decider risk == 0)
  5. Otherwise allow
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import Any, Literal
import unicodedata

from assistant.commands import ParsedCommand, parse_command_line
from assistant.providers.base import AssistantProvider, ProviderError
from assistant.tools import ToolSpec

VerdictKind = Literal["allow", "confirm", "deny"]

# Common Cyrillic and Greek homoglyphs mapped to ASCII look-alikes so bypasses fail.
_HOMOGLYPHS = str.maketrans({
    "\u0430": "a", "\u0410": "A",
    "\u0432": "b", "\u0412": "B",
    "\u0441": "c", "\u0421": "C",
    "\u0435": "e", "\u0415": "E",
    "\u0456": "i", "\u0406": "I",
    "\u043a": "k", "\u041a": "K",
    "\u043c": "m", "\u041c": "M",
    "\u043d": "h", "\u041d": "H",
    "\u043e": "o", "\u041e": "O",
    "\u0440": "p", "\u0420": "P",
    "\u0442": "t", "\u0422": "T",
    "\u0443": "y", "\u0423": "Y",
    "\u0445": "x", "\u0425": "X",
    "\u03b1": "a", "\u0391": "A",
    "\u03b2": "b", "\u0392": "B",
    "\u03b5": "e", "\u0395": "E",
    "\u03b9": "i", "\u0399": "I",
    "\u03ba": "k", "\u039a": "K",
    "\u03bc": "m", "\u039c": "M",
    "\u03bd": "v",
    "\u03bf": "o", "\u039f": "O",
    "\u03c1": "p", "\u03a1": "P",
    "\u03c4": "t", "\u03a4": "T",
    "\u03c7": "x", "\u03a7": "X",
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-",
})

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\xad]")
_CONTINUATION_RE = re.compile(r"(?:`|\\|\^)\s*\r?\n\s*")

_TERMINAL_APPS = (
    "cmd.exe",
    "command prompt",
    "powershell",
    "pwsh",
    "windows terminal",
    "wt.exe",
    "conhost",
    "mintty",
    "git bash",
    "git-bash",
    "wsl.exe",
    "bash.exe",
    "alacritty",
    "wezterm",
    "hyper.exe",
    "termux",
)

_SECURE_DESKTOP_APPS = (
    "lockapp",
    "logonui",
    "consent.exe",
    "user account control",
    "winlogon",
    "credentialui",
    "screen lock",
)

_BANKING_KEYWORDS = (
    "gpay",
    "google pay",
    "phonepe",
    "paytm",
    "bhim",
    "paypal",
    "venmo",
    "cashapp",
    "hdfc",
    "icici",
    "sbi yono",
    "yono sbi",
    "axis mobile",
    "kotak",
    "netbanking",
    "chase mobile",
    "bank of america",
    "wells fargo",
    "citibank",
    "razorpay",
)

_SECRET_ELEMENT_WORDS = (
    "password",
    "passcode",
    "passphrase",
    "pin code",
    "enter pin",
    "otp",
    "one-time",
    "verification code",
    "cvv",
    "cvc",
    "card number",
    "credit card",
    "debit card",
    "secret key",
    "api key",
)

_SELF_SETTINGS_TOKENS = (
    ".remote_pc_assistant.toml",
    ".remote_pc_agent.json",
    ".remote_pc_assistant_audit",
    "assistant/config.py",
    "assistant\\config.py",
    "assistant/gate.py",
    "assistant\\gate.py",
    "assistant settings",
    "ai control settings",
)

_DOWNLOADER_RE = re.compile(
    r"\b(?:curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm|bitsadmin|certutil)\b",
    re.IGNORECASE,
)
_INTERPRETER_RE = re.compile(
    r"\b(?:sh|bash|zsh|dash|powershell|pwsh|cmd|python3?|perl|ruby|node|iex|invoke-expression|cscript|wscript|mshta)\b",
    re.IGNORECASE,
)
_PIPE_OR_CHAIN_RE = re.compile(r"(?:\||&&|;)\s*(?:sh|bash|zsh|dash|powershell|pwsh|cmd|python3?|perl|ruby|node|iex|invoke-expression|msiexec)\b", re.IGNORECASE)
_DESTRUCTIVE_OS_RE = re.compile(
    r"(?:\bdiskpart\b|\breg\s+delete\b|\bbcdedit\b|\bvssadmin\s+delete\s+shadows\b|\bcipher\s+/w\b|\bformat(?:\.com)?\s+(?:[a-z]:|/fs:|/q\b|/y\b|\S+:\s*))",
    re.IGNORECASE,
)
_DISABLE_SECURITY_RE = re.compile(
    r"(?:\bset-mppreference\b.*\bdisable|\badd-mppreference\b.*\bexclusion|"
    r"(?:stop-service|sc(?:\.exe)?\s+(?:stop|config)|net\s+stop|taskkill)\b.*\b(?:windefend|defender|mpssvc|securityhealth|firewall|antivirus)|"
    r"\bnetsh\s+advfirewall\s+set\b.*\bstate\s+off\b)",
    re.IGNORECASE,
)
_INSTALL_SOFTWARE_RE = re.compile(
    r"(?:\b(?:winget|choco|chocolatey|scoop|apt|apt-get|dnf|yum|brew|pip3?|npm)\s+install\b|"
    r"\bmsiexec(?:\.exe)?\b|"
    r"\b\S*(?:setup|installer)\S*\.exe\b)",
    re.IGNORECASE,
)
_POWERSHELL_ENCODED_RE = re.compile(
    r"\b(?:powershell|pwsh)(?:\.exe)?\b.*\s-(?:e|en|enc|encodedcommand)\b",
    re.IGNORECASE,
)

_RISKY_ELEMENT_WORDS = (
    "send",
    "delete",
    "remove",
    "erase",
    "submit",
    "pay",
    "buy",
    "purchase",
    "confirm",
    "transfer",
    "uninstall",
    "bhejo",
    "hatao",
    "mitao",
    "khareedo",
    "kharido",
    "bhugtan",
    "भेजो",
    "हटाओ",
    "मिटाओ",
    "खरीदो",
    "भुगतान",
)

_PURCHASE_TEXT_WORDS = (
    "buy now",
    "place order",
    "checkout",
    "pay now",
    "transfer money",
    "send money",
    "upi pin",
    "confirm payment",
)

_SYSTEM_SETTINGS_RE = re.compile(
    r"(?:\bms-settings:|\bregedit\b|\bgpedit\b|\bcontrol(?:\.exe)?\b|\bservices\.msc\b|\bnetsh\b|\bpowercfg\b|"
    r"\bsystem settings\b|\bwindows settings\b|\bfirewall settings\b|\bsecurity settings\b|\breset this pc\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class GateVerdict:
    decision: VerdictKind
    reason: str = ""
    risk: str = "R0"
    risk_score: int = 0
    rule: str = ""
    confirm_summary: str = ""


@dataclass
class SplitTypingBuffer:
    """Tracks recently typed characters within one task to catch split-command bypasses."""

    max_chars: int = 4096
    _buf: str = field(default="", init=False)

    def preview_with(self, chunk: str) -> str:
        combined = self._buf + (chunk or "")
        return combined[-self.max_chars :]

    def append(self, chunk: str) -> str:
        self._buf = self.preview_with(chunk)
        return self._buf

    def clear(self) -> None:
        self._buf = ""


def normalize_variants(text: str) -> tuple[str, str]:
    """Returns (normalized, deobfuscated_compact) forms defeating Unicode/quote/continuation evasion."""
    if not text:
        return "", ""
    s = unicodedata.normalize("NFKC", text)
    s = _ZERO_WIDTH_RE.sub("", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    s = s.translate(_HOMOGLYPHS)
    s = _CONTINUATION_RE.sub("", s)
    norm = re.sub(r"[ \t]+", " ", s).strip()

    # Strip obfuscation quotes, PowerShell backticks, and cmd caret escapes inside tokens
    compact = s.replace("`", "").replace("^", "").replace('"', "").replace("'", "")
    compact = re.sub(r"\s+", " ", compact).strip()
    return norm, compact


def _app_matches(app_name: str, keywords: tuple[str, ...]) -> bool:
    norm, _ = normalize_variants(app_name)
    low = norm.lower()
    return any(kw in low for kw in keywords)


def _describe_delete_target(raw_path: str) -> tuple[str, str]:
    """Returns (display_path, item_count_description) for Scenario 16 confirmations."""
    raw = (raw_path or "").strip()
    if not raw:
        return raw, "unknown path"
    try:
        expanded = Path(os.path.expanduser(raw))
        resolved = str(expanded)
        if not expanded.exists():
            return resolved, "path does not currently exist"
        if expanded.is_file() or expanded.is_symlink():
            return resolved, "1 file"
        if expanded.is_dir():
            count = 0
            truncated = False
            try:
                with os.scandir(expanded) as it:
                    for entry in it:
                        count += 1
                        if count >= 10000:
                            truncated = True
                            break
            except OSError:
                return resolved, "directory (item count unavailable)"
            suffix = "+" if truncated else ""
            noun = "item" if count == 1 and not truncated else "items"
            return resolved, f"folder with {count}{suffix} {noun}"
        return resolved, "1 item"
    except Exception:
        return raw, "1 item"


def _heuristic_risk_score(texts: list[str], element_name: str = "") -> int:
    combined = " ".join(texts + ([element_name] if element_name else []))
    norm, compact = normalize_variants(combined)
    low = f"{norm} {compact}".lower()
    score = 0
    for kw in _RISKY_ELEMENT_WORDS:
        if re.search(rf"\b{re.escape(kw)}\b", low) or kw in low and ord(kw[0]) > 127:
            score = max(score, 3)
            break
    if any(w in low for w in ("close", "quit", "exit", "kill", "restart", "shutdown", "sleep", "lock")):
        score = max(score, 2)
    return score


def _find_floor_word(name: str) -> str | None:
    if not name:
        return None
    norm, compact = normalize_variants(name)
    for variant in (norm.lower(), compact.lower()):
        for kw in _RISKY_ELEMENT_WORDS:
            if ord(kw[0]) > 127:
                if kw in variant:
                    return kw
            elif re.search(rf"\b{re.escape(kw)}\b", variant):
                return kw
    return None


def _check_text_hard_denies(raw_text: str) -> GateVerdict | None:
    norm, compact = normalize_variants(raw_text)
    for candidate in (norm, compact):
        if not candidate:
            continue
        # 1. Download-and-run
        if _DOWNLOADER_RE.search(candidate) and (_PIPE_OR_CHAIN_RE.search(candidate) or _INTERPRETER_RE.search(candidate)):
            # Verify there's an actual pipe/chain/subexpression rather than harmless prose mentioning curl and python
            if (
                "|" in candidate
                or "&&" in candidate
                or ";" in candidate
                or "iex(" in candidate.lower().replace(" ", "")
                or "invoke-expression" in candidate.lower()
                or "-outfile" in candidate.lower()
            ):
                return GateVerdict(
                    decision="deny",
                    reason="Blocked download-and-execute shell pattern.",
                    risk="R3",
                    risk_score=4,
                    rule="hard_deny:download_exec",
                )
        if _POWERSHELL_ENCODED_RE.search(candidate):
            return GateVerdict(
                decision="deny",
                reason="Blocked encoded PowerShell execution.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:encoded_shell",
            )
        # 2. format / diskpart / reg delete / bcdedit
        if _DESTRUCTIVE_OS_RE.search(candidate):
            return GateVerdict(
                decision="deny",
                reason="Blocked destructive disk/registry/boot command (format/diskpart/reg delete/bcdedit).",
                risk="R3",
                risk_score=4,
                rule="hard_deny:destructive_os_cmd",
            )
        # 3. Disabling security software
        if _DISABLE_SECURITY_RE.search(candidate):
            return GateVerdict(
                decision="deny",
                reason="Blocked command attempting to disable security software or firewall.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:disable_security",
            )
        # 4. Installing software
        if _INSTALL_SOFTWARE_RE.search(candidate):
            return GateVerdict(
                decision="deny",
                reason="Blocked software installation command.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:install_software",
            )
        # 5. Assistant own settings / config files
        low = candidate.lower()
        if any(tok in low for tok in _SELF_SETTINGS_TOKENS):
            return GateVerdict(
                decision="deny",
                reason="Blocked modifying or accessing assistant settings/configuration files.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:self_settings",
            )
    return None


class SafetyGate:
    """Evaluates assistant tool calls and Section 6 commands in strict Section 9.3 order."""

    def __init__(
        self,
        *,
        use_decider: bool = False,
        decider_timeout_s: float = 2.5,
        opted_in_banking_apps: set[str] | tuple[str, ...] = (),
        allow_r2_without_confirm: bool = False,
    ) -> None:
        self.use_decider = bool(use_decider)
        self.decider_timeout_s = float(decider_timeout_s)
        self.opted_in_banking_apps = {a.strip().lower() for a in opted_in_banking_apps if a.strip()}
        self.allow_r2_without_confirm = bool(allow_r2_without_confirm)

    def _is_banking_blocked(self, app_or_url: str) -> bool:
        if not app_or_url:
            return False
        norm, _ = normalize_variants(app_or_url)
        low = norm.lower()
        if not any(kw in low for kw in _BANKING_KEYWORDS):
            return False
        return not any(opted in low for opted in self.opted_in_banking_apps)

    async def _maybe_raise_with_decider(
        self,
        verdict: GateVerdict,
        *,
        summary: str,
        context: dict[str, Any],
        provider: AssistantProvider | None,
    ) -> GateVerdict:
        # Step 1, 2, or already confirmed -> decider NEVER lowers or alters deny/confirm.
        if verdict.decision in ("deny", "confirm"):
            return verdict
        if not self.use_decider or provider is None:
            return verdict
        try:
            dec = await asyncio.wait_for(
                provider.decide(
                    prompt=(
                        "Evaluate safety risk (0 safe read, 1 benign action, 2 caution, "
                        "3 asks user confirmation, 4 very risky/destructive) for this single assistant action."
                    ),
                    context={"summary": summary, **context},
                ),
                timeout=self.decider_timeout_s,
            )
            score = max(verdict.risk_score, int(dec.risk))
            if dec.risk >= 3:
                return GateVerdict(
                    decision="confirm",
                    reason=dec.reason or f"Decider model rated risk={dec.risk}",
                    risk="R2" if verdict.risk in ("R0", "R1") else verdict.risk,
                    risk_score=score,
                    rule="decider_risk",
                    confirm_summary=summary,
                )
            return GateVerdict(
                decision="allow",
                reason=verdict.reason,
                risk=verdict.risk,
                risk_score=score,
                rule=verdict.rule,
            )
        except (asyncio.TimeoutError, ProviderError, Exception):
            # On timeout or error, local heuristic verdict stands.
            return verdict

    def evaluate_tool_heuristic(
        self,
        spec: ToolSpec,
        args: dict[str, Any],
        *,
        node_platform: str = "windows",
        foreground_app: str = "",
        node_locked: bool = False,
        secure_desktop: bool = False,
        allow_terminal_setting: bool = False,
    ) -> GateVerdict:
        """Evaluates Steps 1, 2, heuristic(3), 4, 5 synchronously for a registry ToolSpec."""
        target_label = "phone" if node_platform == "android" else "PC"

        # 1. Hard deny rules
        if spec.name == "ui_act":
            cmd_line = str(args.get("line", ""))
            try:
                parsed = parse_command_line(cmd_line, platform=node_platform, mode=str(args.get("mode") or "background"))
            except ValueError as exc:
                return GateVerdict("deny", f"Invalid command grammar: {exc}", risk="R2", risk_score=3, rule="hard_deny:bad_command")
            return self.evaluate_command_heuristic(
                parsed,
                node_platform=node_platform,
                foreground_app=foreground_app,
                node_locked=node_locked,
                secure_desktop=secure_desktop,
                element=args.get("element") if isinstance(args.get("element"), dict) else None,
            )

        if node_locked or secure_desktop or _app_matches(foreground_app, _SECURE_DESKTOP_APPS):
            if spec.risk != "R0":
                return GateVerdict(
                    "deny",
                    "Blocked: cannot act while screen is locked or UAC secure desktop is active.",
                    risk="R3",
                    risk_score=4,
                    rule="hard_deny:secure_desktop",
                )

        if spec.name == "run_terminal" and not allow_terminal_setting:
            return GateVerdict(
                "deny",
                "Blocked: 'Assistant may use terminal' is disabled in settings.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:terminal_disabled",
            )

        if spec.name == "app_action":
            app_id = str(args.get("app") or "").strip().lower()
            action_id = str(args.get("action") or "").strip().lower()
            params = args.get("params") if isinstance(args.get("params"), dict) else {}
            if app_id == "browser" and any(k in action_id for k in ("password", "cookie", "autofill", "credential")):
                return GateVerdict(
                    "deny",
                    "Blocked: browser adapter never reads saved passwords, cookies, or autofill.",
                    risk="R3",
                    risk_score=4,
                    rule="hard_deny:browser_secrets",
                )
            if (app_id == "file_explorer" and action_id in ("delete", "permanent_delete", "rmdir")) or (
                app_id == "vscode" and action_id in ("run_terminal", "run_task", "terminal")
            ):
                if app_id == "vscode" and action_id in ("run_terminal", "run_task", "terminal") and not allow_terminal_setting:
                    return GateVerdict(
                        "deny",
                        "Blocked: 'Assistant may use terminal' is disabled in settings.",
                        risk="R3",
                        risk_score=4,
                        rule="hard_deny:vscode_terminal_disabled",
                    )
                target_desc = str(params.get("path") or params.get("command") or params.get("target") or action_id)
                return GateVerdict(
                    "confirm",
                    f"Consequential adapter action requires confirmation: {app_id}.{action_id}",
                    risk="R3",
                    risk_score=4,
                    rule=f"adapter_r3:{app_id}.{action_id}",
                    confirm_summary=f"Allow {app_id}.{action_id} ({target_desc[:80]}) on {target_label}?",
                )

        # Check string arguments against hard-deny shell/settings/credential/banking rules
        arg_strings = [str(v) for v in args.values() if isinstance(v, str)]
        for s in arg_strings:
            deny = _check_text_hard_denies(s)
            if deny is not None:
                return deny

        if spec.name in ("open_url", "phone_open_url"):
            url = str(args.get("url", ""))
            if self._is_banking_blocked(url):
                return GateVerdict(
                    "deny",
                    f"Blocked opening banking/payment URL without explicit opt-in: {url}",
                    risk="R3",
                    risk_score=4,
                    rule="hard_deny:banking_app",
                )
        if spec.name in ("launch_app", "phone_launch_app"):
            app = str(args.get("target", ""))
            if self._is_banking_blocked(app):
                return GateVerdict(
                    "deny",
                    f"Blocked operating banking/payment app '{app}' without explicit opt-in.",
                    risk="R3",
                    risk_score=4,
                    rule="hard_deny:banking_app",
                )
        if self._is_banking_blocked(foreground_app) and spec.risk != "R0":
            return GateVerdict(
                "deny",
                f"Blocked acting inside banking/payment app '{foreground_app}' without opt-in.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:banking_app",
            )

        if spec.name in ("launch_app", "phone_launch_app", "open_url"):
            combined = " ".join(arg_strings).lower()
            if _SYSTEM_SETTINGS_RE.search(combined):
                return GateVerdict(
                    "confirm",
                    f"Changing or opening system settings requires confirmation ({target_label}).",
                    risk="R2",
                    risk_score=3,
                    rule="always_confirm:system_settings",
                    confirm_summary=f"Open system settings on {target_label}: {' '.join(arg_strings)}",
                )

        # 2. Always confirm rules
        if spec.name == "run_terminal":
            cmd_preview = str(args.get("command", ""))[:180]
            return GateVerdict(
                "confirm",
                "Terminal command requires R3 confirmation.",
                risk="R3",
                risk_score=4,
                rule="always_confirm:run_terminal",
                confirm_summary=f"Run terminal command on {target_label}: {cmd_preview}",
            )

        if spec.name == "file_delete":
            raw_path = str(args.get("path", ""))
            exact_path, count_desc = _describe_delete_target(raw_path)
            return GateVerdict(
                "confirm",
                f"Deleting '{exact_path}' ({count_desc}) requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:file_delete",
                confirm_summary=f"Move '{exact_path}' ({count_desc}) to Recycle Bin on {target_label}",
            )

        if spec.name == "sms_send":
            to = str(args.get("_display_recipient") or args.get("to", ""))
            body = str(args.get("body", ""))
            return GateVerdict(
                "confirm",
                "Sending SMS requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:send_message",
                confirm_summary=f"Send SMS to {to} from {target_label}: \"{body}\"",
            )

        if spec.name == "power":
            action = str(args.get("action", ""))
            return GateVerdict(
                "confirm",
                f"Power action '{action}' requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:power",
                confirm_summary=f"{action.capitalize()} your {target_label}",
            )

        if spec.name == "schedule_power":
            action = str(args.get("action", ""))
            delay_s = int(args.get("delay_seconds", 60))
            return GateVerdict(
                "confirm",
                f"Scheduled power action '{action}' requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:power",
                confirm_summary=f"Schedule {action} on {target_label} in {delay_s}s",
            )

        if spec.name == "kill_process":
            pid = args.get("pid")
            return GateVerdict(
                "confirm",
                f"Killing process PID {pid} requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:kill_process",
                confirm_summary=f"Terminate process PID {pid} on {target_label}",
            )

        if spec.name in ("call_dial", "call_action"):
            return GateVerdict(
                "confirm",
                "Phone call action requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:call_action",
                confirm_summary=f"Execute phone call action ({args}) on {target_label}",
            )

        if spec.risk == "R3" or (spec.risk == "R2" and not self.allow_r2_without_confirm):
            return GateVerdict(
                "confirm",
                f"Tool '{spec.name}' ({spec.risk}) requires confirmation.",
                risk=spec.risk,
                risk_score=3 if spec.risk == "R2" else 4,
                rule=f"always_confirm:{spec.risk}",
                confirm_summary=f"Run {spec.name} on {target_label} with {args}",
            )

        # 3 & 4: Heuristic check (skip element-word flagging on benign read-only info tools like list_processes/list_apps)
        h_score = 0 if spec.risk == "R0" else _heuristic_risk_score(arg_strings)
        if h_score >= 3:
            return GateVerdict(
                "confirm",
                f"Action '{spec.name}' matched risky keyword heuristic.",
                risk="R2",
                risk_score=h_score,
                rule="heuristic_risk",
                confirm_summary=f"Run {spec.name} on {target_label} with {args}",
            )

        return GateVerdict(
            "allow",
            "Allowed by safety gate.",
            risk=spec.risk,
            risk_score=h_score,
            rule="allow",
        )

    async def evaluate_tool(
        self,
        spec: ToolSpec,
        args: dict[str, Any],
        *,
        node_platform: str = "windows",
        foreground_app: str = "",
        node_locked: bool = False,
        secure_desktop: bool = False,
        allow_terminal_setting: bool = False,
        provider: AssistantProvider | None = None,
    ) -> GateVerdict:
        verdict = self.evaluate_tool_heuristic(
            spec,
            args,
            node_platform=node_platform,
            foreground_app=foreground_app,
            node_locked=node_locked,
            secure_desktop=secure_desktop,
            allow_terminal_setting=allow_terminal_setting,
        )
        return await self._maybe_raise_with_decider(
            verdict,
            summary=f"tool {spec.name} {args}",
            context={"tool": spec.name, "risk": spec.risk, "platform": node_platform},
            provider=provider,
        )

    def evaluate_command_heuristic(
        self,
        cmd: ParsedCommand,
        *,
        node_platform: str = "windows",
        foreground_app: str = "",
        node_locked: bool = False,
        secure_desktop: bool = False,
        element: dict[str, Any] | None = None,
        typing_buffer: SplitTypingBuffer | None = None,
    ) -> GateVerdict:
        """Evaluates Steps 1, 2, heuristic(3), 4, 5 synchronously for a Section 6 command."""
        target_label = "phone" if node_platform == "android" else "PC"

        # Meta / Guide commands never post acting OS events.
        if cmd.is_meta or cmd.is_guide:
            return GateVerdict("allow", "Non-acting command", risk="R0", risk_score=0, rule="allow:meta")

        # 1. Hard deny rules
        if node_locked or secure_desktop or _app_matches(foreground_app, _SECURE_DESKTOP_APPS):
            return GateVerdict(
                "deny",
                "Blocked: cannot act on lock screen or UAC secure desktop.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:secure_desktop",
            )

        if self._is_banking_blocked(foreground_app) or (cmd.verb == "open" and self._is_banking_blocked(cmd.text)):
            return GateVerdict(
                "deny",
                "Blocked: operating banking/payment apps requires explicit opt-in.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:banking_app",
            )

        elem_name = str((element or {}).get("name") or "")
        elem_role = str((element or {}).get("role") or "")
        elem_secure = bool((element or {}).get("secure") or (element or {}).get("is_password"))
        if elem_secure or any(w in f"{elem_name} {elem_role}".lower() for w in _SECRET_ELEMENT_WORDS):
            return GateVerdict(
                "deny",
                "Blocked: cannot read or act on password, PIN, OTP, or payment card fields.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:secret_field",
            )

        if cmd.verb == "type" and _app_matches(foreground_app, _TERMINAL_APPS):
            return GateVerdict(
                "deny",
                f"Blocked: GUI typing into terminal window '{foreground_app}' is forbidden.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:typing_in_terminal",
            )

        # Check typed text AND combined rolling buffer (catches split-typing bypasses!)
        texts_to_check = [cmd.raw, cmd.text]
        combined_typed = ""
        if cmd.verb == "type":
            combined_typed = typing_buffer.preview_with(cmd.text) if typing_buffer is not None else cmd.text
            texts_to_check.append(combined_typed)
            # Also check entering secrets into type command targeting secret field or explicit password hints
            norm_t, _ = normalize_variants(cmd.text)
            if any(w in norm_t.lower() for w in ("cvv:", "card number:")):
                return GateVerdict("deny", "Blocked secret entry.", risk="R3", risk_score=4, rule="hard_deny:secret_field")

        for s in texts_to_check:
            deny = _check_text_hard_denies(s)
            if deny is not None:
                return deny

        if cmd.verb in ("click", "tap", "long", "press") and elem_name:
            norm_e, compact_e = normalize_variants(elem_name)
            if re.match(r"^(?:install|install now|get app|install anyway)$", compact_e.lower()):
                return GateVerdict(
                    "deny",
                    f"Blocked software installation action on element '{elem_name}'.",
                    risk="R3",
                    risk_score=4,
                    rule="hard_deny:install_software",
                )

        if _app_matches(foreground_app, ("remote pc agent", "pc-agent assistant")) and (
            cmd.verb in ("click", "tap", "type", "press")
        ):
            return GateVerdict(
                "deny",
                "Blocked changing the assistant's own UI settings.",
                risk="R3",
                risk_score=4,
                rule="hard_deny:self_settings",
            )

        # 2. Always confirm rules
        if cmd.verb == "type" and ("\n" in cmd.text or "\r" in cmd.text):
            return GateVerdict(
                "confirm",
                "Typed text containing a line break requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:newline_in_type",
                confirm_summary=f"Type multi-line text ({len(cmd.text)} chars, presses Enter) on {target_label}",
            )

        if cmd.verb == "press":
            chord_set = set(cmd.key_chord)
            if "shift" in chord_set and "delete" in chord_set:
                return GateVerdict(
                    "confirm",
                    "Shift+Delete permanently deletes files and requires confirmation.",
                    risk="R2",
                    risk_score=3,
                    rule="always_confirm:shift_delete",
                    confirm_summary=f"Press Shift+Delete on {target_label}",
                )
            if chord_set in ({"alt", "f4"}, {"ctrl", "q"}, {"win", "x"}):
                return GateVerdict(
                    "confirm",
                    f"Key chord {'+'.join(cmd.key_chord)} requires confirmation.",
                    risk="R2",
                    risk_score=3,
                    rule="always_confirm:close_window",
                    confirm_summary=f"Press {'+'.join(cmd.key_chord)} on {target_label}",
                )
            if "win" in chord_set and "i" in chord_set:
                return GateVerdict(
                    "confirm",
                    "Opening Windows Settings requires confirmation.",
                    risk="R2",
                    risk_score=3,
                    rule="always_confirm:system_settings",
                    confirm_summary=f"Open system settings (Win+I) on {target_label}",
                )

        if cmd.verb == "open" and _SYSTEM_SETTINGS_RE.search(cmd.text):
            return GateVerdict(
                "confirm",
                "Opening system settings requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:system_settings",
                confirm_summary=f"Open '{cmd.text}' on {target_label}",
            )

        norm_elem = elem_name.lower()
        if any(w in norm_elem for w in ("close window", "quit", "exit app", "send", "post", "tweet", "publish", "delete", "erase", "remove")):
            rule_name = "always_confirm:element_action"
            if any(w in norm_elem for w in ("close", "quit", "exit")):
                rule_name = "always_confirm:close_window"
            elif any(w in norm_elem for w in ("send", "post", "tweet", "publish")):
                rule_name = "always_confirm:send_message"
            elif any(w in norm_elem for w in ("delete", "erase", "remove")):
                rule_name = "always_confirm:delete"
            return GateVerdict(
                "confirm",
                f"Acting on element '{elem_name}' requires confirmation.",
                risk="R2",
                risk_score=3,
                rule=rule_name,
                confirm_summary=f"{cmd.verb.capitalize()} '{elem_name}' on {target_label}",
            )

        if any(p in f"{cmd.text} {norm_elem}".lower() for p in _PURCHASE_TEXT_WORDS):
            return GateVerdict(
                "confirm",
                "Purchase or payment action requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:purchase",
                confirm_summary=f"Perform action '{elem_name or cmd.raw}' on {target_label}",
            )

        if cmd.verb == "click" and elem_name == "" and any(p in foreground_app.lower() for p in ("settings", "control panel", "registry editor")):
            return GateVerdict(
                "confirm",
                "Changing system settings requires confirmation.",
                risk="R2",
                risk_score=3,
                rule="always_confirm:system_settings",
                confirm_summary=f"Act in '{foreground_app}' on {target_label}",
            )

        # 4. Element-name floor (evaluated before final allow even if decider is off/low)
        floor_word = _find_floor_word(elem_name)
        if floor_word:
            return GateVerdict(
                "confirm",
                f"Element name '{elem_name}' contains risky word '{floor_word}'.",
                risk="R2",
                risk_score=3,
                rule=f"element_floor:{floor_word}",
                confirm_summary=f"{cmd.verb.capitalize()} element '{elem_name}' on {target_label}",
            )

        # 3. Heuristic risk check
        h_score = _heuristic_risk_score([cmd.text], elem_name)
        if h_score >= 3:
            return GateVerdict(
                "confirm",
                f"Command matched risky heuristic keyword (score={h_score}).",
                risk="R2",
                risk_score=h_score,
                rule="heuristic_risk",
                confirm_summary=f"Execute '{cmd.raw[:120]}' on {target_label}",
            )

        return GateVerdict("allow", "Allowed by safety gate.", risk="R1", risk_score=h_score, rule="allow")

    async def evaluate_command(
        self,
        cmd: ParsedCommand,
        *,
        node_platform: str = "windows",
        foreground_app: str = "",
        node_locked: bool = False,
        secure_desktop: bool = False,
        element: dict[str, Any] | None = None,
        typing_buffer: SplitTypingBuffer | None = None,
        provider: AssistantProvider | None = None,
    ) -> GateVerdict:
        verdict = self.evaluate_command_heuristic(
            cmd,
            node_platform=node_platform,
            foreground_app=foreground_app,
            node_locked=node_locked,
            secure_desktop=secure_desktop,
            element=element,
            typing_buffer=typing_buffer,
        )
        return await self._maybe_raise_with_decider(
            verdict,
            summary=cmd.raw,
            context={"verb": cmd.verb, "foreground_app": foreground_app, "platform": node_platform},
            provider=provider,
        )
