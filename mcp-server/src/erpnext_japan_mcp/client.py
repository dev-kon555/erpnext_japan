# SPDX-License-Identifier: GPL-3.0-only
"""ERPNext への接続。

安全設計（CLAUDE.md「MCP サーバの安全設計」）:
- 認証は ERPNext のユーザに発行した API キーで行う。ERPNext 側でそのユーザのロール権限が効く。
- このクラスは、ツールが必要とする操作だけを個別のメソッドとして持つ。
  任意の DocType・任意のメソッド・SQL を受け付ける汎用の入口は作らない。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

import httpx


class ERPNextError(RuntimeError):
    """ERPNext の呼び出しに失敗した。"""


class PermissionDenied(ERPNextError):
    """ERPNext が権限エラー（HTTP 403）を返した。"""


class OutcomeUnknown(ERPNextError):
    """書き込みの要求の結果が分からない（時間切れ・接続が切れた）。ERPNext 側では確定していることがある。"""

    outcome_unknown = True


@dataclass(frozen=True)
class ERPNextConfig:
    url: str
    api_key: str
    api_secret: str
    timeout: float = 15.0

    @classmethod
    def from_env(cls) -> ERPNextConfig:
        missing = [k for k in ("ERPNEXT_URL", "ERPNEXT_API_KEY", "ERPNEXT_API_SECRET") if not os.environ.get(k)]
        if missing:
            raise ERPNextError(f"環境変数が足りない: {', '.join(missing)}")
        return cls(
            url=os.environ["ERPNEXT_URL"].rstrip("/"),
            api_key=os.environ["ERPNEXT_API_KEY"],
            api_secret=os.environ["ERPNEXT_API_SECRET"],
        )


# 会社情報として返す項目。秘密情報や内部設定は含めない。
COMPANY_FIELDS = ("name", "company_name", "abbr", "country", "default_currency", "tax_id")


class ERPNextClient:
    def __init__(self, config: ERPNextConfig, transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(
            base_url=config.url,
            headers={"Authorization": f"token {config.api_key}:{config.api_secret}", "Accept": "application/json"},
            timeout=config.timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._call("GET", path, params=params)

    def _post(self, path: str, data: dict[str, Any], timeout: float | None = None) -> Any:
        return self._call("POST", path, data=data, timeout=timeout)

    def _call(self, verb: str, path: str, params: dict[str, Any] | None = None, data: dict[str, Any] | None = None,
              timeout: float | None = None) -> Any:
        try:
            resp = self._http.request(verb, path, params=params, data=data,
                                      **({"timeout": timeout} if timeout is not None else {}))
        except (httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
            if verb == "POST":
                raise OutcomeUnknown(f"ERPNext の応答が無いまま終わった（結果不明。確定していることがある）: {exc}") from exc
            raise ERPNextError(f"ERPNext に接続できない: {exc}") from exc
        except httpx.ConnectError as exc:  # 送る前の失敗は、書き込みも行われていない
            raise ERPNextError(f"ERPNext に接続できない: {exc}") from exc
        except httpx.HTTPError as exc:
            if verb == "POST":
                raise OutcomeUnknown(f"ERPNext との通信が途中で失敗した（結果不明）: {exc}") from exc
            raise ERPNextError(f"ERPNext に接続できない: {exc}") from exc
        if resp.status_code == 403:
            raise PermissionDenied(f"権限がない: {path}")
        if resp.status_code != 200:
            raise ERPNextError(f"ERPNext がエラーを返した: HTTP {resp.status_code} {path}: {_server_message(resp)}")
        body = resp.json()
        return body.get("message", body.get("data"))

    # --- ツールが使う操作（読み取りだけ） ---

    def logged_user(self) -> str:
        """認証したユーザ名（疎通確認に使う）。"""
        return self._get("/api/method/frappe.auth.get_logged_user")

    def can_read(self, doctype: str) -> bool:
        """そのユーザが DocType を読めるか。ERPNext の権限判定をそのまま使う（403 なら読めない）。"""
        try:
            self._get("/api/method/frappe.client.get_count", {"doctype": doctype})
        except PermissionDenied:
            return False
        return True

    def capabilities(self) -> dict[str, bool]:
        """道具ごとに、この利用者が使えるか（真偽だけ）。erpnext_japan.mcp_api.capabilities（D20）。"""
        return self._get("/api/method/erpnext_japan.mcp_api.capabilities")

    def monthly_tax_check(self, company: str, period_end: str) -> dict[str, Any]:
        """月次締めでの消費税の確認（読み取りだけ）。erpnext_japan.tax.monthly.get_monthly_check（D18）。"""
        return self._get("/api/method/erpnext_japan.tax.monthly.get_monthly_check",
                         {"company": company, "period_end": period_end})

    def tax_closing(self, company: str, fiscal_year: str, annual_tax: int, execute: bool, plan_id: str | None) -> dict[str, Any]:
        """消費税の期末振替の計画（execute が偽）と確定（真）。erpnext_japan.tax.closing.make_tax_closing（D19・D20）。"""
        data: dict[str, Any] = {"company": company, "fiscal_year": fiscal_year, "annual_tax": str(annual_tax),
                                "execute": "1" if execute else "0"}
        if plan_id:
            data["plan_id"] = plan_id
        # 確定は仕訳の作成と確定を含むので、既定より長く待つ
        return self._post("/api/method/erpnext_japan.tax.closing.make_tax_closing", data, timeout=120.0)

    def list_companies(self) -> list[dict[str, Any]]:
        """会社の一覧（COMPANY_FIELDS の項目だけ）。"""
        return self._get(
            "/api/resource/Company",
            {"fields": json.dumps(list(COMPANY_FIELDS)), "limit_page_length": 100},
        )


def _server_message(resp: httpx.Response) -> str:
    """ERPNext が返した利用者向けの文言（_server_messages）だけを取り出す。内部の例外の詳細は返さない。"""
    try:
        messages = json.loads(resp.json().get("_server_messages", "[]"))
        return " / ".join(json.loads(m).get("message", "") for m in messages)[:500]
    except (ValueError, AttributeError, TypeError):
        return ""
