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


# --- 消費税の道具（D20） ---

import json  # noqa: E402

from erpnext_japan_mcp.audit import AuditLog as _AuditLog  # noqa: E402
from erpnext_japan_mcp.server import build_server as _build  # noqa: E402


async def test_monthly_check_is_read_only_get(manager_client, tmp_path):
    client, calls, posts = manager_client
    server = _build(client, audit=_AuditLog(tmp_path / "audit.jsonl"))
    result = structured(await server.call_tool("get_monthly_tax_check", {"company": "検証用架空商事株式会社", "period_end": "2026-03-31"}))
    assert result["company"] == "検証用架空商事株式会社"
    assert posts == [] and "GET /api/method/erpnext_japan.tax.monthly.get_monthly_check" in calls


async def test_closing_defaults_to_plan_and_writes_nothing(manager_client, tmp_path):
    client, _, posts = manager_client
    log = tmp_path / "audit.jsonl"
    server = _build(client, audit=_AuditLog(log))
    result = structured(await server.call_tool("close_consumption_tax", {"company": "検証用架空商事株式会社", "fiscal_year": "2025-2026", "annual_tax": 70500}))
    assert result["dry_run"] is True
    plan = result["plan"]
    for key in ("warning", "estimate", "difference", "payable", "receivable", "plan_id", "lines", "judgement"):
        assert key in plan
    assert plan["difference_side"] == "雑収入" and plan["payable"] == 50500 and plan["receivable"] == 0
    assert [p["execute"] for p in posts] == ["0"]
    assert not log.exists()


async def test_closing_execute_needs_plan_id(manager_client, tmp_path):
    client, _, posts = manager_client
    log = tmp_path / "audit.jsonl"
    server = _build(client, audit=_AuditLog(log))
    result = structured(await server.call_tool("close_consumption_tax", {"company": "検証用架空商事株式会社", "fiscal_year": "2025-2026", "annual_tax": 70500, "execute": True}))
    assert result["executed"] is False and "plan_id" in result["error"]
    assert all(p["execute"] != "1" for p in posts)
    events = [json.loads(line)["event"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert events == ["execute.start", "execute.error"]


async def test_closing_execute_with_plan_id_writes_audit(manager_client, tmp_path):
    client, _, posts = manager_client
    log = tmp_path / "audit.jsonl"
    server = _build(client, audit=_AuditLog(log))
    result = structured(await server.call_tool("close_consumption_tax", {
        "company": "検証用架空商事株式会社", "fiscal_year": "2025-2026", "annual_tax": 70500,
        "plan_id": "abc123def4567890", "execute": True}))
    assert result["executed"] is True and result["result"]["journal_entry"] == "ACC-JV-2026-00001"
    assert posts[-1]["execute"] == "1" and posts[-1]["plan_id"] == "abc123def4567890"
    events = [json.loads(line)["event"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert events == ["execute.start", "execute.done"]


async def test_closing_wrong_plan_id_is_refused_by_server(manager_client, tmp_path):
    client, _, _ = manager_client
    server = _build(client, audit=_AuditLog(tmp_path / "audit.jsonl"))
    result = structured(await server.call_tool("close_consumption_tax", {
        "company": "検証用架空商事株式会社", "fiscal_year": "2025-2026", "annual_tax": 70500,
        "plan_id": "0000000000000000", "execute": True}))
    assert result["executed"] is False and "計画の番号" in result["error"]


async def test_closing_timeout_reports_unknown_not_failure(tmp_path):
    """確定の要求が時間切れになったら「結果不明」と返し、「確定していない」とは言わない。"""
    import httpx

    from erpnext_japan_mcp.client import ERPNextClient, ERPNextConfig

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/method/erpnext_japan.tax.closing.make_tax_closing":
            raise httpx.ReadTimeout("応答が無い", request=request)
        if path == "/api/method/erpnext_japan.mcp_api.capabilities":
            return httpx.Response(200, json={"message": {"close_consumption_tax": True, "get_monthly_tax_check": False}})
        if path == "/api/method/frappe.auth.get_logged_user":
            return httpx.Response(200, json={"message": "manager@example.com"})
        return httpx.Response(200, json={"message": 1})

    client = ERPNextClient(ERPNextConfig(url="http://erpnext.test", api_key="k", api_secret="s"), transport=httpx.MockTransport(handler))
    log = tmp_path / "audit.jsonl"
    server = _build(client, audit=_AuditLog(log))
    result = structured(await server.call_tool("close_consumption_tax", {
        "company": "検証用架空商事株式会社", "fiscal_year": "2025-2026", "annual_tax": 70500,
        "plan_id": "abc123def4567890", "execute": True}))
    assert result["executed"] is None and result["outcome"] == "unknown" and "結果不明" in result["error"]
    events = [json.loads(line)["event"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert events == ["execute.start", "execute.unknown"]
