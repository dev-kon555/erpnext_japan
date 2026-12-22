# SPDX-License-Identifier: GPL-3.0-only
"""読み取りツールの応答。"""

from __future__ import annotations

from erpnext_japan_mcp.audit import AuditLog
from erpnext_japan_mcp.server import build_server


def structured(result):
    return result.structured_content or {}


async def test_ping_returns_user(full_client, tmp_path):
    client, _ = full_client
    server = build_server(client, audit=AuditLog(tmp_path / "a.jsonl"))
    result = await server.call_tool("ping", {})
    assert structured(result) == {"ok": True, "user": "test-user@example.com"}


async def test_company_info_returns_only_basic_fields(full_client, tmp_path):
    client, _ = full_client
    server = build_server(client, audit=AuditLog(tmp_path / "a.jsonl"))
    result = await server.call_tool("get_company_info", {})
    companies = structured(result)["companies"]
    assert companies[0]["default_currency"] == "JPY"
    assert set(companies[0]) == {"name", "company_name", "abbr", "country", "default_currency", "tax_id"}
