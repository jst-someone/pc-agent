"""Section 10.4 Instant Grammar (Tier 1) and local stop-phrase matcher.

Matches simple, deterministic user commands with zero Gemini calls and translates them
into validated Section 6 command lines so they still flow through mode + SafetyGate.
Anything ambiguous returns None and falls through to the model.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import unicodedata

from assistant.commands import MAX_COMMANDS_PER_TURN, VALID_KEY_NAMES, escape_quoted, parse_command_line

STOP_PHRASES = frozenset({
    "stop",
    "cancel",
    "abort",
    "halt",
    "stop it",
    "stop now",
    "ruko",
    "ruk jao",
    "band karo",
    "rok do",
    "bas karo",
    "रुको",
    "रुक जाओ",
    "बंद करो",
    "रोक दो",
})

END_SESSION_PHRASES = frozenset({
    "that's all",
    "thats all",
    "nothing else",
    "never mind",
    "nevermind",
    "all done",
    "no thanks",
    "no thank you",
    "bas",
    "bas itna hi",
    "kuch nahi",
    "ho gaya",
    "rehne do",
    "bas thank you",
    "बस",
    "बस इतना ही",
    "कुछ नहीं",
    "हो गया",
    "रहने दो",
})

_STEERING_PREFIX_RE = re.compile(
    r"^(?:"
    r"actually|instead|no\s+wait|wait\s+no|no(?=\s*,)|wait|sorry|"
    r"change\s+(?:it|that)\s+to|make\s+it|i\s+meant|"
    r"nahi|nahin|ruko|ruk|isse\s+nahi|iske\s+badle|balki|asal\s+mein|galat|"
    r"नहीं|रुको|बल्कि|इसके\s+बदले|असल\s+में"
    r")[\s,:-]+",
    re.IGNORECASE,
)


def is_end_session_phrase(text: str) -> bool:
    """True if utterance closes the active follow-up listening window (English + Hindi/Hinglish)."""
    norm = re.sub(r"[.!?,।]+", " ", (text or "").strip().lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    return norm in END_SESSION_PHRASES


def is_steering_phrase(text: str) -> bool:
    """True if utterance looks like a live correction/steering instruction (English + Hindi/Hinglish)."""
    raw = (text or "").strip()
    if not raw or is_stop_phrase(raw) or is_end_session_phrase(raw):
        return False
    return _STEERING_PREFIX_RE.match(raw) is not None


def format_user_correction(text: str) -> str:
    return f"User correction: {(text or '').strip()}"


_VOICE_ORIGINS = frozenset({"voice", "wake", "follow_up"})

_REPLY_IN_TEXT_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:reply|answer|respond|tell\s+me|say(?:\s+it)?|write(?:\s+it)?)\s+(?:in|with|by)\s+text\b"
    r"|\bin\s+text(?:\s+only|\s+please)?\s*[.!?।]*$"
    r"|\btext\s+only\b|\bonly\s+text\b|\bwritten\s+only\b|\btype\s+only\b"
    r"|\b(?:don'?t|do\s+not)\s+speak\b|\bwithout\s+speaking\b|\bno\s+voice\b|\bnot\s+in\s+voice\b"
    r"|\b(?:reply|answer|respond)\s+(?:silently|quietly)\b"
    r"|\b(?:text\s+me(?:in)?\s+(?:batao|likho|jawab)|likh\s*kar\s*(?:batao|do|jawab)?|bolna\s+mat|mat\s+bolna|sirf\s+text|chupchap)\b"
    r"|टेक्स्ट\s*में|लिख\s*कर|बोलना\s*मत|सिर्फ\s*टेक्स्ट"
    r")"
)

_REPLY_IN_VOICE_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:reply|answer|respond|tell\s+me)\s+(?:in|with|by)\s+(?:voice|audio|speech)\b"
    r"|\bin\s+(?:voice|audio)(?:\s+only|\s+please)?\s*[.!?।]*$"
    r"|\bvoice\s+only\b|\bonly\s+voice\b"
    r"|\b(?:speak\s+it|speak\s+the\s+answer|speak\s+out|speak\s+back|say\s+it\s+(?:aloud|out\s+loud)|read\s+(?:it\s+)?(?:aloud|out\s+loud)|tell\s+me\s+(?:aloud|out\s+loud)|(?:reply|answer|respond)\s+aloud|out\s+loud)\b"
    r"|\b(?:awaaz\s+me(?:in)?\s*(?:batao|bolo|jawab)?|bol\s*kar\s*(?:batao|sunao|jawab)?|bolke\s*(?:batao|sunao|jawab)?|bol\s*ke\s*(?:batao|sunao|jawab)?|sirf\s+voice)\b"
    r"|बोलकर|बोल\s*कर|आवा[ज़ज]\s*में|सिर्फ\s*वॉइस"
    r")"
)


def detect_reply_modality(text: str) -> str | None:
    """Returns 'voice', 'text', or None when the user explicitly requests how to answer."""
    raw = (text or "").strip()
    if not raw:
        return None
    want_voice = _REPLY_IN_VOICE_RE.search(raw) is not None
    want_text = _REPLY_IN_TEXT_RE.search(raw) is not None
    if want_voice:
        return "voice"
    if want_text:
        return "text"
    return None


def should_speak_reply(text: str, origin: str, speak_replies: str = "voice_only") -> bool:
    """Decides whether a task reply should be spoken (global 'off' always mutes)."""
    pref_cfg = (speak_replies or "voice_only").strip().lower()
    if pref_cfg == "off":
        return False
    explicit = detect_reply_modality(text)
    if explicit == "text":
        return False
    if explicit == "voice":
        return True
    if pref_cfg == "always":
        return True
    return (origin or "").strip().lower() in _VOICE_ORIGINS

_KNOWN_FOLDER_TARGETS = frozenset({
    "downloads",
    "documents",
    "desktop",
    "pictures",
    "music",
    "videos",
    "home",
})

_KEY_ALIASES = {
    "control": "ctrl",
    "return": "enter",
    "esc": "escape",
    "del": "delete",
    "windows": "win",
    "equals": "equal",
    "spacebar": "space",
    "pagedown": "pagedown",
    "page down": "pagedown",
    "pageup": "pageup",
    "page up": "pageup",
}

_CLAUSE_BREAK_RE = re.compile(
    r"\b(?:and|then|after|before|because|so|or|aur|phir|fir|while|if|when)\b",
    re.IGNORECASE,
)

_TARGET_SUFFIX_RE = re.compile(
    r"(?:\s+(?:on|in)\s+(?:the\s+|my\s+)?(?P<tgt>phone|mobile|laptop|pc|computer)"
    r"|\s+(?:mere|apne)\s+(?P<htgt>phone|mobile|laptop|pc)\s+(?:mein|me|pe|par))\s*$",
    re.IGNORECASE,
)
_TARGET_PREFIX_RE = re.compile(
    r"^(?:on|in)\s+(?:the\s+|my\s+)?(?P<tgt>phone|mobile|laptop|pc|computer)\s*[:,]?\s+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class InstantMatch:
    kind: str
    lines: list[str]
    summary: str


def normalize_utterance(text: str) -> str:
    clean = unicodedata.normalize("NFKC", text or "").strip()
    clean = re.sub(r"[ \t]+", " ", clean)
    if clean.endswith((".", "!")):
        clean = clean[:-1].rstrip()
    return clean


def strip_wake_prefix(text: str, wake_phrase: str = "hey onyx") -> str:
    clean = normalize_utterance(text)
    if not clean or not wake_phrase:
        return clean
    wp = wake_phrase.strip()
    candidates = [wp]
    if wp.lower().startswith("hey ") and len(wp) > 4:
        bare = wp[4:].strip()
        if bare and bare.lower() not in ("agent", "pc"):
            candidates.append(bare)
    for cand in candidates:
        escaped = re.escape(cand)
        m = re.match(rf"^{escaped}(?:\s*[,:.!?-]+\s*|\s+|$)(.*)$", clean, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return clean


def extract_target_override(text: str) -> tuple[str | None, str]:
    """Extracts trailing/leading device overrides like 'on my phone' without mangling phrases like 'find my phone'."""
    clean = normalize_utterance(text)
    m = _TARGET_SUFFIX_RE.search(clean)
    if m:
        raw_tgt = (m.group("tgt") or m.group("htgt") or "").lower()
        remainder = clean[: m.start()].strip()
        if remainder:
            alias = "phone" if raw_tgt in ("phone", "mobile") else "laptop"
            return alias, remainder
    m2 = _TARGET_PREFIX_RE.match(clean)
    if m2:
        raw_tgt = (m2.group("tgt") or "").lower()
        remainder = clean[m2.end() :].strip()
        if remainder:
            alias = "phone" if raw_tgt in ("phone", "mobile") else "laptop"
            return alias, remainder
    return None, clean


def is_stop_phrase(text: str) -> bool:
    clean = normalize_utterance(text).lower().strip(".,!? ")
    return clean in STOP_PHRASES


def _looks_like_url(target: str) -> bool:
    t = target.strip()
    if " " in t:
        return False
    low = t.lower()
    if low.startswith(("http://", "https://")):
        return len(low) > 8 and "." in low
    if low.startswith("www.") and "." in low[4:]:
        return True
    if re.match(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?$", low):
        tld = low.split("/")[0].rsplit(".", 1)[-1]
        if tld in ("com", "org", "net", "in", "io", "dev", "ai", "edu", "gov", "co"):
            return True
    return False


def _looks_like_path_or_folder(target: str) -> bool:
    t = target.strip().strip('"').strip("'")
    low = t.lower().rstrip("/\\")
    if low in _KNOWN_FOLDER_TARGETS or low in ("downloads folder", "documents folder", "desktop folder"):
        return True
    if re.match(r"^[a-zA-Z]:[/\\]", t) or t.startswith(("\\\\", "~/")):
        return True
    return False


def _validate_lines(lines: list[str], platform: str) -> list[str] | None:
    if not lines or len(lines) > MAX_COMMANDS_PER_TURN:
        return None
    try:
        for ln in lines:
            parse_command_line(ln, platform=platform, mode="background")
    except ValueError:
        return None
    return lines


def _match_open(text: str, platform: str) -> InstantMatch | None:
    m = re.match(r"^(?:open|launch|start)\s+(.+)$", text, re.IGNORECASE)
    hindi = None
    if not m:
        hindi = re.match(r"^(.+?)\s+(?:kholo|khol\s+do|chalu\s+karo|खोलो)$", text, re.IGNORECASE)
        if not hindi:
            return None
        target = hindi.group(1).strip()
    else:
        target = m.group(1).strip()

    if not target:
        return None
    m_exp = re.match(
        r"^(?:(?:file\s+)?explorer\s*(?:and\s+(?:go\s+to|open|show|navigate\s+to)|to|>|->|:|-|\s)\s*(?:the\s+)?|"
        r"(?:go\s+to|navigate\s+to|show)\s+(?:the\s+)?)(" + "|".join(sorted(_KNOWN_FOLDER_TARGETS)) + r")(?:\s+folder)?(?:\s+in\s+(?:file\s+)?explorer)?$",
        target.strip().strip('"').strip("'"),
        re.IGNORECASE,
    )
    if m_exp:
        folder_lbl = m_exp.group(1).strip().capitalize()
        line = f"open {escape_quoted(folder_lbl)}"
        return InstantMatch("open_folder", [line], f"Open {folder_lbl}")
    # Strip optional leading quotes if user wrapped target
    unquoted = target[1:-1].strip() if (
        len(target) >= 2 and target[0] == target[-1] and target[0] in ('"', "'")
    ) else target

    # Guard against near-misses: multi-step prose, questions, articles + clauses.
    if "?" in unquoted or "," in unquoted or ";" in unquoted or "\n" in unquoted:
        return None
    if _CLAUSE_BREAK_RE.search(unquoted) and not _looks_like_path_or_folder(unquoted):
        return None
    words = unquoted.split()
    if len(words) > 4 and not _looks_like_path_or_folder(unquoted) and not _looks_like_url(unquoted):
        return None
    if words and words[0].lower() in ("the", "a", "an") and not _looks_like_path_or_folder(unquoted):
        # Allow nothing vague like "open the settings and ..."; reject articles except explicit path/URL
        if len(words) > 2:
            return None
        unquoted = " ".join(words[1:])

    if not unquoted:
        return None

    plat = "android" if platform == "android" else "pc"
    if _looks_like_url(unquoted):
        url = unquoted if unquoted.lower().startswith(("http://", "https://")) else f"https://{unquoted}"
        tool_name = "phone_open_url" if plat == "android" else "open_url"
        line = f"tool {tool_name} {json.dumps({'url': url})}"
        return InstantMatch("open_url", [line], f"Open URL {url}")

    if _looks_like_path_or_folder(unquoted):
        clean_folder = re.sub(r"\s+folder$", "", unquoted, flags=re.IGNORECASE).strip()
        line = f"open {escape_quoted(clean_folder)}"
        return InstantMatch("open_folder", [line], f"Open {clean_folder}")

    if re.search(r"\b(?:to|for|with|from|into|about|where|what|how)\b", unquoted, re.IGNORECASE):
        return None

    tool_name = "phone_launch_app" if plat == "android" else "launch_app"
    line = f"tool {tool_name} {json.dumps({'target': unquoted})}"
    return InstantMatch("open_app", [line], f"Open {unquoted}")


def _match_type(text: str) -> InstantMatch | None:
    m = re.match(r"^type\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    body = m.group(1)
    if not body:
        return None
    # Unwrap matching outer quotes only if user literally typed: type "hello"
    was_quoted = len(body) >= 2 and body[0] == body[-1] and body[0] in ('"', "'")
    if was_quoted:
        body = body[1:-1]
    elif body.endswith("?") or re.match(r"^(?:something|some text|a message|an email|reply)\b", body, re.IGNORECASE):
        return None
    if not body or len(body) > 2000:
        return None
    return InstantMatch("type", [f"type {escape_quoted(body)}"], f"Type {len(body)} characters")


def _match_press(text: str, platform: str) -> InstantMatch | None:
    m = re.match(r"^(?:press|hit)\s+([a-zA-Z0-9+\s_-]+)$", text, re.IGNORECASE)
    if not m:
        return None
    raw_keys = m.group(1).strip().lower()
    if not raw_keys:
        return None
    raw_keys = raw_keys.replace("page down", "pagedown").replace("page up", "pageup")
    tokens = [t for t in re.split(r"[\s+]+", raw_keys) if t]
    if not tokens or len(tokens) > 4:
        return None
    mapped: list[str] = []
    for tok in tokens:
        k = _KEY_ALIASES.get(tok, tok)
        if k not in VALID_KEY_NAMES:
            return None
        mapped.append(k)
    line = f"press {'+'.join(mapped)}"
    if not _validate_lines([line], platform):
        return None
    return InstantMatch("press", [line], f"Press {'+'.join(mapped)}")


def _match_scroll(text: str, platform: str) -> InstantMatch | None:
    m = re.match(r"^scroll\s+(up|down|left|right)(?:\s+(\d{1,4}))?$", text, re.IGNORECASE)
    direction = ""
    amount_raw: str | None = None
    if m:
        direction = m.group(1).lower()
        amount_raw = m.group(2)
    else:
        mh = re.match(
            r"^(?:(?:upar|uppar|niche|neeche)\s+scroll(?:\s+karo)?|"
            r"scroll\s+(upar|uppar|niche|neeche)(?:\s+karo)?|"
            r"thoda\s+(upar|uppar|niche|neeche)(?:\s+karo)?)$",
            text,
            re.IGNORECASE,
        )
        if not mh:
            # Explicit match on leading word when group above wasn't captured
            if re.match(r"^(?:upar|uppar)\s+scroll(?:\s+karo)?$", text, re.IGNORECASE):
                direction = "up"
            elif re.match(r"^(?:niche|neeche)\s+scroll(?:\s+karo)?$", text, re.IGNORECASE):
                direction = "down"
            else:
                return None
        else:
            word = next((g for g in mh.groups() if g), "").lower()
            direction = "up" if word in ("upar", "uppar") else "down"

    n = int(amount_raw) if amount_raw else 3
    if n <= 0:
        return None
    px = min(2000, n * 120 if n <= 20 else n)
    dx = -px if direction == "left" else (px if direction == "right" else 0)
    dy = -px if direction == "up" else (px if direction == "down" else 0)
    line = f"scroll 0 0 {dx} {dy}"
    if not _validate_lines([line], platform):
        return None
    return InstantMatch("scroll", [line], f"Scroll {direction}")


def _match_volume(text: str, platform: str) -> InstantMatch | None:
    low = text.lower()
    plat = "android" if platform == "android" else "pc"

    m_up = re.match(
        r"^(?:(?:volume\s+up|increase\s+volume|turn\s+volume\s+up)(?:\s+(\d{1,2}))?|"
        r"(?:volume|awaz|awaaz)\s+badhao)$",
        low,
    )
    if m_up:
        count = max(1, min(5, int(m_up.group(1) or 1))) if m_up.lastindex else 1
        unit = "press volumeup" if plat == "android" else f"tool media_key {json.dumps({'key': 'volumeup'})}"
        return InstantMatch("volume", [unit] * count, "Volume up")

    m_down = re.match(
        r"^(?:(?:volume\s+down|decrease\s+volume|lower\s+volume|turn\s+volume\s+down)(?:\s+(\d{1,2}))?|"
        r"(?:volume|awaz|awaaz)\s+kam\s+karo)$",
        low,
    )
    if m_down:
        count = max(1, min(5, int(m_down.group(1) or 1))) if m_down.lastindex else 1
        unit = "press volumedown" if plat == "android" else f"tool media_key {json.dumps({'key': 'volumedown'})}"
        return InstantMatch("volume", [unit] * count, "Volume down")

    if low in ("mute", "mute volume", "volume mute", "awaz band karo", "awaaz band karo", "mute karo"):
        line = (
            f"tool phone_set_volume {json.dumps({'percent': 0, 'stream': 'media'})}"
            if plat == "android"
            else f"tool mute {json.dumps({'muted': True})}"
        )
        return InstantMatch("volume", [line], "Mute audio")

    if low in ("unmute", "unmute volume", "awaz chalu karo", "awaaz chalu karo", "unmute karo"):
        line = (
            f"tool phone_set_volume {json.dumps({'percent': 50, 'stream': 'media'})}"
            if plat == "android"
            else f"tool mute {json.dumps({'muted': False})}"
        )
        return InstantMatch("volume", [line], "Unmute audio")

    return None


def match_instant(
    text: str,
    *,
    platform: str = "windows",
    last_lines: list[str] | None = None,
) -> InstantMatch | None:
    """Matches Section 10.4 instant grammar phrases and returns Section 6 command lines."""
    clean = normalize_utterance(text)
    if not clean or is_stop_phrase(clean):
        return None

    # Allow multiline literal text only for `type ...`
    typed = _match_type(clean)
    if typed is not None:
        return typed

    if "\n" in clean or ";" in clean or "?" in clean or len(clean) > 200:
        return None

    plat = "android" if (platform or "").lower() == "android" else "windows"
    low = clean.lower()

    # Exact short commands (Section 10.4)
    if low in ("page down", "agla page"):
        return InstantMatch("page", ["press pagedown"], "Page down")
    if low in ("page up", "pichla page"):
        return InstantMatch("page", ["press pageup"], "Page up")
    if low in ("next tab", "agla tab"):
        return InstantMatch("tab", ["press ctrl+tab"], "Next tab")
    if low in ("previous tab", "prev tab", "pichla tab"):
        return InstantMatch("tab", ["press ctrl+shift+tab"], "Previous tab")
    if low in ("zoom in", "zoom in karo", "bada karo"):
        return InstantMatch("zoom", ["press ctrl+equal"], "Zoom in")
    if low in ("zoom out", "zoom out karo", "chota karo"):
        return InstantMatch("zoom", ["press ctrl+minus"], "Zoom out")
    if low in ("go back", "back", "piche jao", "peeche jao", "wapas jao"):
        line = "press back" if plat == "android" else "press alt+left"
        return InstantMatch("nav", [line], "Go back")
    if low in ("go forward", "forward", "aage jao"):
        return InstantMatch("nav", ["press alt+right"], "Go forward")
    if low in ("reload", "refresh", "reload page", "refresh page", "reload karo", "refresh karo"):
        return InstantMatch("reload", ["press ctrl+r"], "Reload")
    if low in ("new tab", "open new tab", "naya tab", "naya tab kholo"):
        return InstantMatch("tab", ["press ctrl+t"], "New tab")
    if low in ("undo", "undo that", "undo karo"):
        return InstantMatch("undo", ["press ctrl+z"], "Undo")
    # Phase 11.2 expanded instant grammar (EN / HI / Hinglish, zero LLM calls)
    if low in ("redo", "redo that", "redo karo"):
        return InstantMatch("redo", ["press ctrl+y"], "Redo")
    if low in ("copy", "copy that", "copy karo", "कॉपी करो"):
        return InstantMatch("copy", ["press ctrl+c"], "Copy")
    if low in ("paste", "paste it", "paste karo", "पेस्ट करो"):
        return InstantMatch("paste", ["press ctrl+v"], "Paste")
    if low in ("cut", "cut that", "cut karo"):
        return InstantMatch("cut", ["press ctrl+x"], "Cut")
    if low in ("select all", "sab select karo", "select all karo"):
        return InstantMatch("select_all", ["press ctrl+a"], "Select all")
    if low in ("save", "save file", "save karo", "सेव करो"):
        return InstantMatch("save", ["press ctrl+s"], "Save")
    if low in ("find", "search page", "find karo", "dhundo"):
        return InstantMatch("find", ["press ctrl+f"], "Find")
    if low in ("close tab", "tab band karo", "close this tab"):
        return InstantMatch("tab", ["press ctrl+w"], "Close tab")
    if low in ("switch window", "next window", "window badlo", "doosri window"):
        return InstantMatch("window", ["press alt+tab"], "Switch window")
    if low in ("fullscreen", "full screen", "full screen karo", "bada screen"):
        return InstantMatch("fullscreen", ["press f11"], "Toggle fullscreen")

    if low in ("again", "repeat", "do it again", "repeat that", "a little more", "little more", "thoda aur", "dobara", "ek baar aur"):
        if not last_lines:
            return None
        lines = _validate_lines(list(last_lines[:MAX_COMMANDS_PER_TURN]), plat)
        if not lines:
            return None
        return InstantMatch("repeat", lines, "Repeat previous action")

    vol = _match_volume(clean, plat)
    if vol is not None:
        return vol

    scr = _match_scroll(clean, plat)
    if scr is not None:
        return scr

    prs = _match_press(clean, plat)
    if prs is not None:
        return prs

    op = _match_open(clean, plat)
    if op is not None:
        return op

    return None
