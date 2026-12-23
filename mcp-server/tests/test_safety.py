# SPDX-License-Identifier: GPL-3.0-only
"""安全設計のテスト。

1. 権限のない操作はツールとして見えない
2. 書き込みは既定で dry-run、実行時は監査ログ必須
3. 汎用 CRUD・任意メソッド実行・SQL はツールとして登録できない
"""

from __future__ import annotations

import json

import pytest

from erpnext_japan_mcp import registry
from erpnext_japan_mcp.audit import AuditLog
from erpnext_japan_mcp.registry import (
    Permission,
    ToolRegistrationError,
    ToolSpec,
    select_tools,
    validate_spec,
    with_dry_run_and_audit,
)
from erpnext_japan_mcp.server import build_server


async def tool_names(server) -> set[str]:
    return {t.name for t in await server.list_tools()}


# --- 1. 権限 ---------------------------------------------------------------


async def test_company_tool_hidden_without_read_permission(no_perm_client, tmp_path):
    client, _ = no_perm_client
    server = build_server(client, audit=AuditLog(tmp_path / "audit.jsonl"))
    assert await tool_names(server) == {"ping"}


async def test_company_tool_visible_with_read_permission(full_client, tmp_path):
    client, _ = full_client
    server = build_server(client, audit=AuditLog(tmp_path / "audit.jsonl"))
    assert await tool_names(server) == {"ping", "get_company_info"}


async def test_read_tools_are_marked_read_only(manager_client, tmp_path):
    client, _, _ = manager_client
    server = build_server(client, audit=AuditLog(tmp_path / "audit.jsonl"))
    for tool in await server.list_tools():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is (tool.name != "close_consumption_tax")


def test_write_tool_must_be_checked_by_capability(full_client, monkeypatch):
    """書き込みの道具は、窓口で自分の名前の可否を確かめるものだけ登録できる（D20）。"""
    client, _ = full_client
    monkeypatch.setattr(registry, "ALLOWED_TOOL_NAMES", frozenset({"update_something"}))

    def update_something(execute: bool = False) -> str:
        return "plan"

    spec = ToolSpec("update_something", "test", update_something, (Permission("Company", "write"),), writes=True)
    with pytest.raises(ToolRegistrationError):
        select_tools(client, [spec])


@pytest.mark.parametrize(
    "answer",
    [registry_answer for registry_answer in (
        None,                                     # 窓口が無い（404）
        RuntimeError("接続できない"),              # 窓口の呼び出しが失敗した
        {"close_consumption_tax": False, "get_monthly_tax_check": False},
        {"close_consumption_tax": "yes", "get_monthly_tax_check": 1},  # 真偽でない答え
        {},                                       # 答えが無い
        ["close_consumption_tax"],                # dict でない
    )],
)
async def test_capability_tools_are_hidden_unless_explicitly_true(answer, tmp_path):
    """窓口が使えない・答えが無い・真でないときは、窓口で確かめる道具を登録しない（失敗したときに開かない）。"""
    from conftest import UNSET, make_client

    client, _ = make_client({"Company", "GL Entry", "Journal Entry"}, capabilities=UNSET if answer is None else answer)
    server = build_server(client, audit=AuditLog(tmp_path / "audit.jsonl"))
    assert await tool_names(server) == {"ping", "get_company_info"}


async def test_manager_sees_both_tax_tools(manager_client, tmp_path):
    client, _, _ = manager_client
    server = build_server(client, audit=AuditLog(tmp_path / "audit.jsonl"))
    assert await tool_names(server) == {"ping", "get_company_info", "get_monthly_tax_check", "close_consumption_tax"}


async def test_accounts_user_sees_only_monthly_check(tmp_path):
    from conftest import make_client

    client, _ = make_client({"Company", "GL Entry"}, capabilities={"get_monthly_tax_check": True, "close_consumption_tax": False})
    server = build_server(client, audit=AuditLog(tmp_path / "audit.jsonl"))
    assert await tool_names(server) == {"ping", "get_company_info", "get_monthly_tax_check"}


def test_tool_count_limit(monkeypatch, full_client):
    from erpnext_japan_mcp.tools import build_tool_specs

    client, _ = full_client
    assert len(build_tool_specs(client)) <= registry.MAX_TOOLS
    monkeypatch.setattr(registry, "ALLOWED_TOOL_NAMES", frozenset({f"tool_{n}" for n in range(21)}))
    with pytest.raises(ToolRegistrationError):
        select_tools(client, [ToolSpec(f"tool_{n}", "t", lambda: None) for n in range(21)])


async def test_client_only_issues_get_requests(full_client, tmp_path):
    """読み取りツールの呼び出しで ERPNext に送るのは GET だけ。"""
    client, calls = full_client
    server = build_server(client, audit=AuditLog(tmp_path / "audit.jsonl"))
    await server.call_tool("ping", {})
    await server.call_tool("get_company_info", {})
    assert calls and all(c.startswith("GET ") for c in calls)


# --- 2. dry-run と監査ログ ---------------------------------------------------


@pytest.fixture
def write_spec(monkeypatch):
    """テスト専用の書き込みツール。changes に実行の記録を残す。"""
    monkeypatch.setattr(registry, "ALLOWED_TOOL_NAMES", frozenset({"rename_test"}))
    changes: list[str] = []

    def rename_test(new_name: str, execute: bool = False) -> str:
        if not execute:
            return f"{new_name} に変更する予定"
        changes.append(new_name)
        return f"{new_name} に変更した"

    spec = ToolSpec("rename_test", "test", rename_test, (Permission("Company", "write"),), writes=True)
    return spec, changes


def test_write_is_dry_run_by_default(write_spec, tmp_path):
    spec, changes = write_spec
    log_path = tmp_path / "audit.jsonl"
    tool = with_dry_run_and_audit(spec, AuditLog(log_path), lambda: "u@example.com")
    result = tool(new_name="架空")
    assert result == {"dry_run": True, "plan": "架空 に変更する予定"}
    assert changes == []
    assert not log_path.exists()


def test_execute_writes_audit_log_before_and_after(write_spec, tmp_path):
    spec, changes = write_spec
    log_path = tmp_path / "audit.jsonl"
    tool = with_dry_run_and_audit(spec, AuditLog(log_path), lambda: "u@example.com")
    result = tool(new_name="架空", execute=True)
    assert result["executed"] is True and changes == ["架空"]
    events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [e["event"] for e in events] == ["execute.start", "execute.done"]
    assert all(e["tool"] == "rename_test" and e["user"] == "u@example.com" for e in events)
    assert events[0]["arguments"] == {"new_name": "架空"}


def test_execute_is_refused_when_audit_log_unwritable(write_spec, tmp_path):
    spec, changes = write_spec
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    tool = with_dry_run_and_audit(spec, AuditLog(blocker / "audit.jsonl"), lambda: "u@example.com")
    result = tool(new_name="架空", execute=True)
    assert result["executed"] is False and "監査ログ" in result["error"]
    assert changes == []


def test_wrapped_tool_schema_keeps_execute_default_false(write_spec, tmp_path):
    import inspect

    spec, _ = write_spec
    tool = with_dry_run_and_audit(spec, AuditLog(tmp_path / "a.jsonl"), lambda: None)
    assert inspect.signature(tool).parameters["execute"].default is False


def test_write_tool_without_execute_flag_is_rejected(monkeypatch):
    monkeypatch.setattr(registry, "ALLOWED_TOOL_NAMES", frozenset({"bad_write"}))

    def bad_write(new_name: str) -> str:
        return new_name

    with pytest.raises(ToolRegistrationError):
        validate_spec(ToolSpec("bad_write", "t", bad_write, (Permission("Company", "write"),), writes=True))


def test_write_tool_with_execute_default_true_is_rejected(monkeypatch):
    monkeypatch.setattr(registry, "ALLOWED_TOOL_NAMES", frozenset({"bad_write"}))

    def bad_write(execute: bool = True) -> str:
        return "x"

    with pytest.raises(ToolRegistrationError):
        validate_spec(ToolSpec("bad_write", "t", bad_write, (Permission("Company", "write"),), writes=True))


# --- 3. 汎用の入口を作らない ------------------------------------------------


@pytest.mark.parametrize("name", ["run_sql", "execute_query", "run_method", "call_method", "get_doc", "set_value", "generic_crud"])
def test_generic_entry_points_are_rejected(name, monkeypatch):
    monkeypatch.setattr(registry, "ALLOWED_TOOL_NAMES", frozenset({name}))
    with pytest.raises(ToolRegistrationError):
        validate_spec(ToolSpec(name, "t", lambda: None))


def test_tool_not_in_allowlist_is_rejected():
    with pytest.raises(ToolRegistrationError):
        validate_spec(ToolSpec("list_everything", "t", lambda: None))


def test_client_has_no_generic_entry_point():
    """ERPNextClient に、任意の DocType・メソッドを受け付ける公開メソッドが無い。"""
    from erpnext_japan_mcp.client import ERPNextClient

    public = {m for m in dir(ERPNextClient) if not m.startswith("_")}
    assert public == {"close", "logged_user", "can_read", "list_companies", "capabilities", "monthly_tax_check", "tax_closing"}
