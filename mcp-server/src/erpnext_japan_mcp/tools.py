# SPDX-License-Identifier: GPL-3.0-only
"""v0.1 の道具。月次締めでの確認（読み取り）と、消費税の期末振替（既定は計画、確定は明示のときだけ）。"""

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

    def get_monthly_tax_check(company: str, period_end: str) -> dict[str, Any]:
        """月次締めでの消費税の確認（読み取りだけ）。period_end は締めの日（YYYY-MM-DD）。

        締めの月の税率ごとの対価・税額、仮受・仮払消費税の仕訳との突き合わせ、期首からの課税売上割合・
        12 か月換算・経過措置の上限額の判定と警告を返す。警告は締めを止めない。
        """
        return client.monthly_tax_check(company, period_end)

    def close_consumption_tax(company: str, fiscal_year: str, annual_tax: int, plan_id: str = "", execute: bool = False) -> dict[str, Any]:
        """消費税の期末振替。既定（execute=False）は計画だけを返し、何も書き込まない。

        annual_tax は税理士・申告ソフトで確定した年税額（国税＋地方消費税、中間納付を含む。還付は負、円の整数）。
        確定（execute=True）には、計画の結果の plan_id が要る。ERPNext は確定のときに計画を計算し直し、番号が
        合わなければ断る。会計の管理者だけが使える。
        """
        if isinstance(annual_tax, bool) or not isinstance(annual_tax, int):
            raise ValueError("annual_tax は円の整数で渡す")
        if execute and not plan_id:
            raise ValueError("確定には、計画の結果の plan_id が要る。先に execute=False で計画を作って確かめる")
        result = client.tax_closing(company, fiscal_year, annual_tax, execute, plan_id or None)
        return _closing_summary(result)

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
        ToolSpec(
            name="get_monthly_tax_check",
            description="月次締めでの消費税の確認（読み取りのみ）。税率ごとの対価・税額、仕訳との突き合わせ、"
            "課税売上割合・12 か月換算・経過措置の上限額の判定と警告を返す。",
            fn=get_monthly_tax_check,
            permissions=(Permission("GL Entry", "read"), Permission("Company", "read")),
            capability="get_monthly_tax_check",
        ),
        ToolSpec(
            name="close_consumption_tax",
            description="消費税の期末振替。既定は計画だけ（書き込まない）。確定は execute=True と、計画の plan_id が必要。"
            "戻り値に警告・概算・差額・未払/未収の内訳と仕訳の行を含む。会計の管理者だけ。",
            fn=close_consumption_tax,
            permissions=(Permission("Journal Entry", "submit"),),
            writes=True,
            capability="close_consumption_tax",
        ),
    ]


SUMMARY_KEYS = ("executed", "journal_entry", "plan_id", "company", "fiscal_year", "posting_date", "annual_tax",
                "warning", "estimate", "tolerance", "difference", "payable", "receivable")


def _closing_summary(result: dict[str, Any]) -> dict[str, Any]:
    """戻り値を、判断に要る項目（警告・概算・差額・未払/未収の内訳、仕訳の行、判定）にそろえる。"""
    summary = {key: result.get(key) for key in SUMMARY_KEYS if key in result}
    summary["lines"] = [
        {"account": line.get("account"), "account_name": line.get("account_name"), "debit": line.get("debit"),
         "credit": line.get("credit")}
        for line in result.get("lines", [])
    ]
    judgement = result.get("judgement") or {}
    summary["judgement"] = {key: judgement.get(key) for key in ("ratio_at_least_95", "over_500m", "annualized_taxable_sales")}
    summary["difference_side"] = "雑収入" if (result.get("difference") or 0) > 0 else ("雑損失" if result.get("difference") else "なし")
    return summary
