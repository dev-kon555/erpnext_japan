# SPDX-License-Identifier: GPL-3.0-only
"""テスト用の偽 ERPNext（httpx.MockTransport）。実データは使わない。"""

from __future__ import annotations

import httpx
import pytest

from erpnext_japan_mcp.client import ERPNextClient, ERPNextConfig

COMPANIES = [
    {
        "name": "検証用架空商事株式会社",
        "company_name": "検証用架空商事株式会社",
        "abbr": "KSK",
        "country": "Japan",
        "default_currency": "JPY",
        "tax_id": None,
    }
]


PLAN = {
    "executed": False, "plan_id": "abc123def4567890", "company": "検証用架空商事株式会社", "fiscal_year": "2025-2026",
    "posting_date": "2026-03-31", "annual_tax": 70500, "warning": False, "estimate": 70000, "tolerance": 10000,
    "difference": 500, "payable": 50500, "receivable": 0,
    "lines": [{"account": "2150", "account_name": "2150 - 仮受消費税（10%） - KSK", "debit": 100000, "credit": 0},
              {"account": "1170", "account_name": "1170 - 仮払消費税（10%） - KSK", "debit": 0, "credit": 29500},
              {"account": "1178", "account_name": "1178 - 仮払消費税等（中間納付） - KSK", "debit": 0, "credit": 20000},
              {"account": "2133", "account_name": "2133 - 未払消費税等 - KSK", "debit": 0, "credit": 50500},
              {"account": "7140", "account_name": "7140 - 雑収入 - KSK", "debit": 0, "credit": 500}],
    "judgement": {"ratio_at_least_95": True, "over_500m": False, "annualized_taxable_sales": 1000000, "warnings": []},
}
UNSET = object()


def make_client(readable: set[str], user: str = "test-user@example.com", capabilities=UNSET,
                posts: list | None = None) -> tuple[ERPNextClient, list[str]]:
    """readable に含まれる DocType だけ読めるユーザを偽装する。呼ばれたパスを記録する。

    capabilities：窓口（erpnext_japan.mcp_api.capabilities）の答え。UNSET なら窓口が無い（404）。
    posts：期末振替の POST の中身を記録するリスト。
    """
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        path = request.url.path
        if request.method == "POST" and path == "/api/method/erpnext_japan.tax.closing.make_tax_closing":
            form = dict(httpx.QueryParams(request.content.decode()))
            if posts is not None:
                posts.append(form)
            if form.get("execute") == "1":
                if form.get("plan_id") != PLAN["plan_id"]:
                    return httpx.Response(417, json={"_server_messages": '["{\\"message\\": \\"計画の番号が合わない\\"}"]'})
                return httpx.Response(200, json={"message": {**PLAN, "executed": True, "journal_entry": "ACC-JV-2026-00001"}})
            return httpx.Response(200, json={"message": PLAN})
        if request.method != "GET":
            return httpx.Response(405)
        if path == "/api/method/erpnext_japan.mcp_api.capabilities":
            if capabilities is UNSET:
                return httpx.Response(404)
            if isinstance(capabilities, Exception):
                raise capabilities
            return httpx.Response(200, json={"message": capabilities})
        if path == "/api/method/erpnext_japan.tax.monthly.get_monthly_check":
            return httpx.Response(200, json={"message": {"company": request.url.params.get("company"), "warnings": []}})
        if path == "/api/method/frappe.auth.get_logged_user":
            return httpx.Response(200, json={"message": user})
        if path == "/api/method/frappe.client.get_count":
            doctype = request.url.params.get("doctype")
            if doctype in readable:
                return httpx.Response(200, json={"message": 1})
            return httpx.Response(403, json={"exc_type": "PermissionError"})
        if path == "/api/resource/Company":
            if "Company" in readable:
                return httpx.Response(200, json={"data": COMPANIES})
            return httpx.Response(403, json={"exc_type": "PermissionError"})
        return httpx.Response(404)

    config = ERPNextConfig(url="http://erpnext.test", api_key="k", api_secret="s")
    return ERPNextClient(config, transport=httpx.MockTransport(handler)), calls


@pytest.fixture
def full_client():
    return make_client({"Company"})


@pytest.fixture
def no_perm_client():
    return make_client(set())


@pytest.fixture
def manager_client():
    """会計の管理者：両方の道具が使える。"""
    posts: list = []
    client, calls = make_client({"Company", "GL Entry"}, user="manager@example.com",
                                capabilities={"get_monthly_tax_check": True, "close_consumption_tax": True}, posts=posts)
    return client, calls, posts
