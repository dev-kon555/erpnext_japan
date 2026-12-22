# SPDX-License-Identifier: GPL-3.0-only
"""v0.1 の最初のツール（読み取りだけ）。"""

from __future__ import annotations

from typing import Any

from .client import ERPNextClient
from .registry import Permission, ToolSpec


def build_tool_specs(client: ERPNextClient) -> list[ToolSpec]:
    def ping() -> dict[str, Any]:
        """ERPNext に接続できるかを確かめ、認証したユーザ名を返す。"""
        return {"ok": True, "user": client.logged_user()}

    def get_company_info() -> dict[str, Any]:
        """ERPNext に登録された会社の基本情報（会社名、略称、国、通貨、登録番号）を返す。"""
        return {"companies": client.list_companies()}

    return [
        ToolSpec(
            name="ping",
            description="ERPNext への疎通確認。認証したユーザ名を返す（読み取りのみ）。",
            fn=ping,
            permissions=(),
        ),
        ToolSpec(
            name="get_company_info",
            description="会社の基本情報（会社名、略称、国、通貨、登録番号）を返す（読み取りのみ）。",
            fn=get_company_info,
            permissions=(Permission("Company", "read"),),
        ),
    ]
