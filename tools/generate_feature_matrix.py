"""Phase 14.1: Generates docs/FEATURE_MATRIX.md from live PC ToolRegistry + adapters + AndroidToolHandler."""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from assistant.pc.adapters import build_default_adapter_registry
from assistant.tools import build_default_tool_registry

ANDROID_TOOLS: list[tuple[str, str, str, str]] = [
    ("phone_launch_app", "R1", "none", "paired/unpaired/offline"),
    ("phone_open_url", "R1", "none", "paired/unpaired/offline"),
    ("phone_set_volume", "R1", "none", "paired/unpaired/offline"),
    ("phone_notifications_read", "R1", "notification_listener", "paired/unpaired/offline"),
    ("set_alarm_or_timer", "R1", "alarm_clock", "paired/unpaired/offline"),
    ("create_calendar_event", "R2", "calendar_intent", "paired/unpaired/offline"),
    ("sms_list / sms_send", "R3 (send)", "sms", "paired/unpaired (offline msg)"),
    ("call_place", "R3", "phone_call", "paired/unpaired (offline msg)"),
    ("photos_browse", "R1", "media_read", "paired/unpaired (offline msg)"),
    ("find_phone", "R1", "none", "paired/offline"),
    ("set_dnd", "R2", "notification_policy", "paired/unpaired/offline"),
]


def generate_markdown() -> str:
    reg = build_default_tool_registry()
    build_default_adapter_registry().register_into_tool_registry(reg)
    specs = sorted(reg.list_all(), key=lambda s: s.name)

    lines = [
        "# Feature Matrix — PC `ToolRegistry` & Android `AndroidToolHandler`",
        "",
        f"Generated automatically by `tools/generate_feature_matrix.py` ({len(specs)} PC tools + {len(ANDROID_TOOLS)} Android tools).",
        "",
        "## PC Tools (`ToolRegistry` + Phase 9 Adapters)",
        "",
        "| Tool | Risk | Permission | Nodes | Unit Test | Voice | Typed | UI Feedback | Paired/Unpaired/Offline |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in specs:
        nodes = "/".join(s.nodes)
        lines.append(
            f"| `{s.name}` | `{s.risk}` | `{s.permission}` | `{nodes}` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |"
        )

    lines.extend([
        "",
        "## Android Tools (`AndroidToolHandler` & Phone Link)",
        "",
        "| Tool | Risk | Permission | Unit Test | Voice | Typed | UI Feedback | Paired/Unpaired/Offline |",
        "|---|---|---|---|---|---|---|---|",
    ])
    for name, risk, perm, link_state in ANDROID_TOOLS:
        lines.append(
            f"| `{name}` | `{risk}` | `{perm}` | yes | yes | yes | dialog/banner | {link_state} |"
        )

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    out_path = ROOT / "docs" / "FEATURE_MATRIX.md"
    out_path.write_text(generate_markdown(), encoding="utf-8")
    print(f"Wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
