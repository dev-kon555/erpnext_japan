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


def make_client(readable: set[str], user: str = "test-user@example.com") -> tuple[ERPNextClient, list[str]]:
    """readable に含まれる DocType だけ読めるユーザを偽装する。呼ばれたパスを記録する。"""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.method != "GET":
            return httpx.Response(405)
        path = request.url.path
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
