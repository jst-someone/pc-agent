"""Assistant audit log skeleton (JSONL rotation implemented in Phase 1)."""
from __future__ import annotations

from pathlib import Path

DEFAULT_AUDIT_PATH = Path.home() / ".remote_pc_assistant_audit.jsonl"
