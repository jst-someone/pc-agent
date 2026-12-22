"""Section 6 assistant command-language parser and validator.

Keeps Brain/Hub free of Tkinter or Windows-only imports.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any, Iterable

MAX_COMMANDS_PER_TURN = 6
MAX_TYPED_CHARS = 2000
MAX_WAIT_MS = 60_000

COMMON_VERBS = frozenset({
    "say",
    "note",
    "wait",
    "done",
    "open",
    "type",
    "press",
    "click",
    "scroll",
    "look",
    "tool",
})
WINDOWS_VERBS = frozenset({"double", "triple", "rightclick", "middleclick", "drag", "hold", "release", "move", "mousedown", "mouseup"})
ANDROID_VERBS = frozenset({"tap", "long", "swipe", "notifications", "quicksettings"})
GUIDE_VERBS = frozenset({"point", "circle", "arrow", "highlight", "clear"})
ALL_VERBS = COMMON_VERBS | WINDOWS_VERBS | ANDROID_VERBS | GUIDE_VERBS

META_VERBS = frozenset({"say", "note", "wait", "done", "look", "clear"})

_COMMON_KEYS = frozenset(
    list("abcdefghijklmnopqrstuvwxyz0123456789")
    + [f"f{i}" for i in range(1, 13)]
    + [
        "enter",
        "return",
        "tab",
        "escape",
        "esc",
        "space",
        "backspace",
        "delete",
        "del",
        "insert",
        "home",
        "end",
        "pageup",
        "pagedown",
        "up",
        "down",
        "left",
        "right",
        "ctrl",
        "control",
        "alt",
        "shift",
        "plus",
        "equal",
        "minus",
        "comma",
        "period",
        "slash",
        "backslash",
        "capslock",
        "printscreen",
        "playpause",
        "nexttrack",
        "prevtrack",
        "volumemute",
        "volumeup",
        "volumedown",
    ]
)
_WINDOWS_KEYS = frozenset({"win"})
_ANDROID_KEYS = frozenset({"back", "recents"})
VALID_KEY_NAMES = _COMMON_KEYS | _WINDOWS_KEYS | _ANDROID_KEYS

_KEY_ALIASES = {
    "control": "ctrl",
    "return": "enter",
    "esc": "escape",
    "del": "delete",
    "windows": "win",
    "equals": "equal",
}


class CommandParseError(ValueError):
    """Raised when a command line violates the Section 6 grammar or limits."""


@dataclass(frozen=True)
class ParsedCommand:
    raw: str
    verb: str
    args: tuple[Any, ...] = ()
    element: int | None = None
    coords: tuple[int, ...] = ()
    text: str = ""
    key_chord: tuple[str, ...] = ()
    tool_name: str = ""
    tool_args: dict[str, Any] = field(default_factory=dict)
    button: str = "left"
    is_guide: bool = False
    is_meta: bool = False


def escape_quoted(text: str) -> str:
    """Escapes text safely into double quotes while keeping Section 6 newlines visible."""
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _tokenize(line: str) -> list[tuple[str, bool]]:
    """Splits a command line into (token, was_quoted) pairs without breaking Windows paths."""
    tokens: list[tuple[str, bool]] = []
    i = 0
    n = len(line)
    while i < n:
        while i < n and line[i].isspace():
            i += 1
        if i >= n:
            break
        ch = line[i]
        if ch in ('"', "'"):
            quote = ch
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                c = line[i]
                if c == "\\":
                    if i + 1 < n:
                        nxt = line[i + 1]
                        if nxt == "n":
                            buf.append("\n")
                            i += 2
                            continue
                        if nxt == "r":
                            buf.append("\r")
                            i += 2
                            continue
                        if nxt == "t":
                            buf.append("\t")
                            i += 2
                            continue
                        if nxt in ("\\", quote):
                            buf.append(nxt)
                            i += 2
                            continue
                    buf.append("\\")
                    i += 1
                    continue
                if c == quote:
                    closed = True
                    i += 1
                    break
                buf.append(c)
                i += 1
            if not closed:
                raise CommandParseError(f"Unterminated quote in command: {line!r}")
            tokens.append(("".join(buf), True))
        else:
            start = i
            while i < n and not line[i].isspace():
                i += 1
            tokens.append((line[start:i], False))
    return tokens


def _parse_element_ref(tok: str) -> int:
    if not tok.startswith("#") or len(tok) < 2 or not tok[1:].isdigit():
        raise CommandParseError(f"Invalid element reference {tok!r}; expected #N")
    idx = int(tok[1:])
    if idx < 1:
        raise CommandParseError(f"Element reference must be >= 1, got {tok!r}")
    return idx


def _parse_int(tok: str, name: str, *, min_val: int | None = None, max_val: int | None = None) -> int:
    try:
        val = int(tok)
    except ValueError as exc:
        raise CommandParseError(f"Expected integer for {name}, got {tok!r}") from exc
    if min_val is not None and val < min_val:
        raise CommandParseError(f"{name} must be >= {min_val}, got {val}")
    if max_val is not None and val > max_val:
        raise CommandParseError(f"{name} must be <= {max_val}, got {val}")
    return val


def _parse_target_ref(tokens: list[tuple[str, bool]], offset: int) -> tuple[int | None, tuple[int, ...], int]:
    """Parses either `#N` (returns 1 consumed token) or `X Y` (returns 2 consumed tokens)."""
    if offset >= len(tokens):
        raise CommandParseError("Missing target (#N or X Y)")
    first, quoted = tokens[offset]
    if not quoted and first.startswith("#"):
        return _parse_element_ref(first), (), offset + 1
    if offset + 1 >= len(tokens):
        raise CommandParseError("Expected X Y coordinates or #N element reference")
    x = _parse_int(first, "X", min_val=0)
    y = _parse_int(tokens[offset + 1][0], "Y", min_val=0)
    return None, (x, y), offset + 2


def parse_command_line(
    line: str,
    *,
    platform: str = "windows",
    mode: str = "dry-run",
) -> ParsedCommand:
    """Parses and validates a single Section 6 command line."""
    raw = (line or "").strip()
    if not raw:
        raise CommandParseError("Empty command line")

    plat = (platform or "windows").strip().lower()
    if plat == "pc":
        plat = "windows"
    m = (mode or "dry-run").strip().lower()

    # Special handling for `tool NAME {json args}` so JSON is preserved verbatim.
    parts_head = raw.split(None, 2)
    verb_raw = parts_head[0].lower()
    if verb_raw == "tool":
        if len(parts_head) < 2 or not parts_head[1].strip():
            raise CommandParseError("tool command requires tool name")
        tool_name = parts_head[1].strip()
        if not all(ch.isalnum() or ch in ("_", ".") for ch in tool_name):
            raise CommandParseError(f"Invalid tool name: {tool_name!r}")
        tool_args: dict[str, Any] = {}
        if len(parts_head) == 3 and parts_head[2].strip():
            try:
                loaded = json.loads(parts_head[2].strip())
            except json.JSONDecodeError as exc:
                raise CommandParseError(f"Invalid JSON args for tool {tool_name}: {exc}") from exc
            if not isinstance(loaded, dict):
                raise CommandParseError(f"Tool args must be a JSON object for {tool_name}")
            tool_args = loaded
        return ParsedCommand(
            raw=raw,
            verb="tool",
            args=(tool_name, tool_args),
            tool_name=tool_name,
            tool_args=tool_args,
        )

    tokens = _tokenize(raw)
    if not tokens:
        raise CommandParseError("Empty command line")
    verb = tokens[0][0].lower()
    if verb not in ALL_VERBS:
        raise CommandParseError(f"Unknown command verb: {verb!r}")

    if verb in WINDOWS_VERBS and plat != "windows":
        raise CommandParseError(f"Windows-only verb {verb!r} is not valid on platform {plat!r}")
    if verb in ANDROID_VERBS and plat != "android":
        raise CommandParseError(f"Android-only verb {verb!r} is not valid on platform {plat!r}")
    is_guide = verb in GUIDE_VERBS
    if is_guide and m != "guide":
        raise CommandParseError(f"Guide verb {verb!r} is only valid in guide mode")

    rest = tokens[1:]

    if verb in ("say", "note", "done", "open"):
        if len(rest) != 1:
            raise CommandParseError(f"{verb} requires exactly 1 text argument")
        txt = rest[0][0]
        if verb == "open" and not txt.strip():
            raise CommandParseError("open target cannot be empty")
        return ParsedCommand(
            raw=raw,
            verb=verb,
            args=(txt,),
            text=txt,
            is_meta=verb in META_VERBS,
        )

    if verb == "wait":
        if len(rest) != 1:
            raise CommandParseError("wait requires 1 integer millisecond argument")
        ms = _parse_int(rest[0][0], "ms", min_val=0, max_val=MAX_WAIT_MS)
        return ParsedCommand(raw=raw, verb=verb, args=(ms,), is_meta=True)

    if verb in ("look", "clear", "notifications", "quicksettings"):
        if rest:
            raise CommandParseError(f"{verb} takes no arguments")
        return ParsedCommand(raw=raw, verb=verb, is_guide=is_guide, is_meta=verb in META_VERBS)

    if verb == "type":
        if len(rest) == 1:
            elem = None
            txt = rest[0][0]
        elif len(rest) == 2 and not rest[0][1] and rest[0][0].startswith("#"):
            elem = _parse_element_ref(rest[0][0])
            txt = rest[1][0]
        else:
            raise CommandParseError('type requires "text" or #N "text"')
        if len(txt) > MAX_TYPED_CHARS:
            raise CommandParseError(f"Typed text exceeds {MAX_TYPED_CHARS} characters")
        return ParsedCommand(raw=raw, verb=verb, args=(elem, txt) if elem else (txt,), element=elem, text=txt)

    if verb in ("press", "hold", "release"):
        if len(rest) != 1 or not rest[0][0]:
            raise CommandParseError(f"{verb} requires a key or KEY+KEY chord")
        parts = [p.strip().lower() for p in rest[0][0].split("+")]
        if not parts or any(not p for p in parts):
            raise CommandParseError(f"Invalid key chord: {rest[0][0]!r}")
        normalized: list[str] = []
        for p in parts:
            key = _KEY_ALIASES.get(p, p)
            if key not in VALID_KEY_NAMES:
                raise CommandParseError(f"Unknown key {p!r} in {rest[0][0]!r}")
            if key in _WINDOWS_KEYS and plat != "windows":
                raise CommandParseError(f"Key {key!r} is only supported on Windows")
            if key in _ANDROID_KEYS and plat != "android":
                raise CommandParseError(f"Key {key!r} is only supported on Android")
            normalized.append(key)
        if verb in ("hold", "release") and len(normalized) != 1:
            raise CommandParseError(f"{verb} takes a single key, got {rest[0][0]!r}")
        return ParsedCommand(raw=raw, verb=verb, args=("+".join(normalized),), key_chord=tuple(normalized))

    if verb == "click":
        elem, coords, idx = _parse_target_ref(rest, 0)
        button = "left"
        if idx < len(rest):
            btn_tok = rest[idx][0].lower()
            if idx == len(rest) - 1 and btn_tok in ("left", "right", "middle"):
                if btn_tok != "left" and plat != "windows":
                    raise CommandParseError(f"click ... {btn_tok} is only valid on Windows")
                button = btn_tok
            else:
                raise CommandParseError(f"Unexpected trailing arguments for click: {raw!r}")
        return ParsedCommand(raw=raw, verb=verb, args=(elem or coords[0],), element=elem, coords=coords, button=button)

    if verb in ("rightclick", "middleclick"):
        elem, coords, idx = _parse_target_ref(rest, 0)
        if idx != len(rest):
            raise CommandParseError(f"Unexpected extra arguments for {verb}: {raw!r}")
        btn = "right" if verb == "rightclick" else "middle"
        return ParsedCommand(raw=raw, verb="click", args=(elem or coords[0],), element=elem, coords=coords, button=btn)

    if verb in ("mousedown", "mouseup"):
        btn = rest[0][0].lower() if rest else "left"
        if len(rest) > 1 or btn not in ("left", "right", "middle"):
            raise CommandParseError(f"{verb} takes optional left|right|middle button")
        return ParsedCommand(raw=raw, verb=verb, args=(btn,), button=btn)

    if verb == "scroll":
        elem, coords, idx = _parse_target_ref(rest, 0)
        if len(rest) - idx != 2:
            raise CommandParseError("scroll requires #N DX DY or X Y DX DY")
        dx = _parse_int(rest[idx][0], "DX", min_val=-5000, max_val=5000)
        dy = _parse_int(rest[idx + 1][0], "DY", min_val=-5000, max_val=5000)
        return ParsedCommand(raw=raw, verb=verb, args=(dx, dy), element=elem, coords=coords + (dx, dy))

    if verb in ("double", "triple", "move"):
        elem, coords, idx = _parse_target_ref(rest, 0)
        if idx != len(rest):
            raise CommandParseError(f"{verb} requires #N or X Y")
        return ParsedCommand(raw=raw, verb=verb, args=(elem,) if elem is not None else coords, element=elem, coords=coords)

    if verb == "drag":
        if len(rest) not in (4, 5):
            raise CommandParseError("drag requires X1 Y1 X2 Y2 [left|right]")
        c = tuple(_parse_int(rest[i][0], f"coord{i}", min_val=0) for i in range(4))
        btn = rest[4][0].lower() if len(rest) == 5 else "left"
        if btn not in ("left", "right"):
            raise CommandParseError(f"Unsupported drag button: {btn!r}")
        return ParsedCommand(raw=raw, verb=verb, args=c, coords=c, button=btn)

    if verb in ("tap", "long"):
        elem, coords, idx = _parse_target_ref(rest, 0)
        if idx != len(rest):
            raise CommandParseError(f"Unexpected extra arguments for {verb}")
        return ParsedCommand(raw=raw, verb=verb, element=elem, coords=coords)

    if verb == "swipe":
        if len(rest) not in (4, 5):
            raise CommandParseError("swipe requires X1 Y1 X2 Y2 [MS]")
        c = tuple(_parse_int(rest[i][0], f"coord{i}", min_val=0) for i in range(4))
        ms = _parse_int(rest[4][0], "MS", min_val=50, max_val=10000) if len(rest) == 5 else 300
        return ParsedCommand(raw=raw, verb=verb, args=(ms,), coords=c)

    if verb == "point":
        elem, coords, idx = _parse_target_ref(rest, 0)
        if len(rest) - idx != 1:
            raise CommandParseError("point requires #N|X Y 'label'")
        label = rest[idx][0]
        return ParsedCommand(raw=raw, verb=verb, args=(label,), element=elem, coords=coords, text=label, is_guide=True)

    if verb == "circle":
        if len(rest) not in (3, 4):
            raise CommandParseError("circle requires X Y R [label]")
        c = tuple(_parse_int(rest[i][0], f"arg{i}", min_val=0) for i in range(3))
        lbl = rest[3][0] if len(rest) == 4 else ""
        return ParsedCommand(raw=raw, verb=verb, args=c, coords=c, text=lbl, is_guide=True)

    if verb in ("arrow", "highlight"):
        if len(rest) not in (4, 5):
            raise CommandParseError(f"{verb} requires 4 integer arguments [optional label]")
        c = tuple(_parse_int(rest[i][0], f"arg{i}", min_val=0) for i in range(4))
        lbl = rest[4][0] if len(rest) == 5 else ""
        return ParsedCommand(raw=raw, verb=verb, args=c, coords=c, text=lbl, is_guide=True)

    raise CommandParseError(f"Unhandled verb: {verb!r}")


def parse_command_lines(
    source: str | Iterable[str],
    *,
    platform: str = "windows",
    mode: str = "dry-run",
    max_commands: int = MAX_COMMANDS_PER_TURN,
) -> list[ParsedCommand]:
    """Parses a multi-line turn block, enforcing max_commands (Section 6: 6)."""
    if isinstance(source, str):
        raw_lines = [ln.strip() for ln in source.splitlines() if ln.strip()]
    else:
        raw_lines = [str(ln).strip() for ln in source if str(ln).strip()]
    if len(raw_lines) > max_commands:
        raise CommandParseError(f"Too many commands in one turn ({len(raw_lines)} > {max_commands})")
    return [parse_command_line(ln, platform=platform, mode=mode) for ln in raw_lines]
