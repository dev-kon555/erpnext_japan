# SPDX-License-Identifier: GPL-3.0-only
"""監査ログ。書き込みを実行するときは必須（CLAUDE.md「書き込みは既定で dry-run。実行時は監査ログを必須とする」）。

1 行 1 件の JSON（JSON Lines）で追記する。書けなければ例外を出し、呼び出し側は実行を中止する。
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class AuditLogError(RuntimeError):
    """監査ログを書けない。"""


def default_audit_path() -> Path:
    env = os.environ.get("ERPNEXT_MCP_AUDIT_LOG")
    if env:
        return Path(env)
    return Path.home() / ".local" / "state" / "erpnext-japan-mcp" / "audit.jsonl"


class AuditLog:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_audit_path()

    def write(self, event: str, tool: str, user: str | None, arguments: dict[str, Any], result: Any = None) -> None:
        record = {
            "time": datetime.now(UTC).isoformat(),
            "event": event,
            "tool": tool,
            "user": user,
            "arguments": arguments,
            "result": result,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        except OSError as exc:
            raise AuditLogError(f"監査ログを書けない: {self.path}: {exc}") from exc
