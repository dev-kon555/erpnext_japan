# SPDX-License-Identifier: GPL-3.0-only
"""ツールの登録。安全設計の中心。

- 各ツールは、必要な権限（DocType と操作）を宣言する。起動時に ERPNext で確かめ、
  権限が足りないツールは MCP に登録しない（一覧にも出ない）。
- 書き込みツールには `execute` 引数を必ず付け、既定は False（dry-run）。
  dry-run では計画だけを返し、ERPNext を変更しない。
  execute=True のときは、実行の前と後に監査ログを書く。前のログが書けなければ実行しない。
- 登録できるツール名は ALLOWED_TOOL_NAMES に限る。汎用 CRUD・任意メソッド実行・SQL を
  ツールとして足せないようにするため。
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from .audit import AuditLog, AuditLogError
from .client import ERPNextClient

Operation = Literal["read", "write", "create", "submit", "cancel", "delete"]

# v0.1 で公開してよいツール名の一覧。ここに無い名前は登録を拒否する。
# 名前を足すときは、業務単位であること（汎用 CRUD でないこと）をレビューで確かめる。
ALLOWED_TOOL_NAMES: frozenset[str] = frozenset({
    "ping",
    "get_company_info",
    "get_monthly_tax_check",
    "close_consumption_tax",
})

# 道具の総数の上限（v0.1、2026-12-23 うみ）。
MAX_TOOLS = 20

# 名前に含まれていたら登録を拒否する語（汎用の入口を防ぐための二重の守り）。
FORBIDDEN_NAME_PARTS: tuple[str, ...] = ("sql", "query", "run_method", "call_method", "get_doc", "set_value", "crud", "exec")


class ToolRegistrationError(ValueError):
    """登録してはいけないツールを登録しようとした。"""


@dataclass(frozen=True)
class Permission:
    doctype: str
    operation: Operation = "read"


@dataclass
class ToolSpec:
    name: str
    description: str
    fn: Callable[..., Any]
    permissions: tuple[Permission, ...] = ()
    writes: bool = False
    # ERPNext の窓口（erpnext_japan.mcp_api.capabilities）で「使えるか」を確かめる道具の名前。
    # DocType の権限では表せない条件（会計の管理者など）を確かめる。書き込みの道具には必須（D20）。
    capability: str | None = None
    read_only_hint: bool = field(init=False)

    def __post_init__(self) -> None:
        self.read_only_hint = not self.writes


def validate_spec(spec: ToolSpec) -> None:
    if spec.name not in ALLOWED_TOOL_NAMES:
        raise ToolRegistrationError(f"許可一覧に無いツール名: {spec.name}")
    lowered = spec.name.lower()
    for part in FORBIDDEN_NAME_PARTS:
        if part in lowered:
            raise ToolRegistrationError(f"汎用の入口に当たる名前は使えない: {spec.name}")
    if spec.writes:
        params = inspect.signature(spec.fn).parameters
        if "execute" not in params or params["execute"].default is not False:
            raise ToolRegistrationError(f"書き込みツールには既定 False の execute 引数が要る: {spec.name}")
        if not any(p.operation != "read" for p in spec.permissions):
            raise ToolRegistrationError(f"書き込みツールは書き込み系の権限を宣言する: {spec.name}")
        if spec.capability != spec.name:
            raise ToolRegistrationError(f"書き込みツールは、窓口で自分の名前の可否を確かめる: {spec.name}")


def is_permitted(client: ERPNextClient, spec: ToolSpec, capabilities: dict[str, bool] | None = None) -> bool:
    """宣言した権限をすべて持っているか（D20）。

    - 読み取りの権限は、ERPNext の権限判定（読めるか）で確かめる。
    - 書き込み系の権限と、DocType で表せない条件は、窓口（capabilities）の真偽で確かめる。
      窓口が使えない・答えが無い・真でないときは「使えない」とする（失敗したときに開かない）。
    """
    for perm in spec.permissions:
        if perm.operation == "read":
            if not client.can_read(perm.doctype):
                return False
        elif spec.capability is None:
            return False
    if spec.capability is not None:
        return bool(capabilities) and capabilities.get(spec.capability) is True
    return True


def with_dry_run_and_audit(spec: ToolSpec, audit: AuditLog, user: Callable[[], str | None]) -> Callable[..., Any]:
    """書き込みツールを包む。execute=False なら計画だけ返し、True なら監査ログを前後に書く。

    包まれる関数は `execute` を受け取り、False のときは計画（変更内容の説明）を返し、
    ERPNext を変更してはいけない。この約束はテストで確かめる。
    """
    fn = spec.fn

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        execute = kwargs.get("execute", False)
        if not execute:
            try:
                plan = fn(*args, **{**kwargs, "execute": False})
            except Exception as exc:  # 理由を返す（MCP の既定では例外の文言が呼び出し側に届かない）
                return {"dry_run": True, "error": str(exc)}
            return {"dry_run": True, "plan": plan}
        arguments = {k: v for k, v in kwargs.items() if k != "execute"}
        who = user()
        try:
            audit.write("execute.start", spec.name, who, arguments)
        except AuditLogError as exc:
            return {"dry_run": False, "executed": False, "error": str(exc)}
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            if getattr(exc, "outcome_unknown", False):
                # 時間切れなどで結果が分からない。「確定していない」とは言わない（D20）
                audit.write("execute.unknown", spec.name, who, arguments, repr(exc))
                return {"dry_run": False, "executed": None, "outcome": "unknown",
                        "error": f"{exc}。計画を作り直して、確定済みかどうかを確かめる"}
            audit.write("execute.error", spec.name, who, arguments, repr(exc))
            return {"dry_run": False, "executed": False, "error": str(exc)}
        audit.write("execute.done", spec.name, who, arguments, result)
        return {"dry_run": False, "executed": True, "result": result}

    return wrapper


def select_tools(client: ERPNextClient, specs: list[ToolSpec]) -> tuple[list[ToolSpec], list[ToolSpec]]:
    """検証を通し、権限のあるツールと無いツールに分ける。"""
    if len(specs) > MAX_TOOLS:
        raise ToolRegistrationError(f"道具が多すぎる（{len(specs)} 個、上限 {MAX_TOOLS}）")
    for spec in specs:
        validate_spec(spec)
    capabilities: dict[str, bool] | None = None
    if any(spec.capability for spec in specs):
        try:
            answer = client.capabilities()
            capabilities = answer if isinstance(answer, dict) else None
        except Exception:  # 窓口が使えないときは、窓口で確かめる道具をすべて使えないとする
            capabilities = None
    allowed, denied = [], []
    for spec in specs:
        (allowed if is_permitted(client, spec, capabilities) else denied).append(spec)
    return allowed, denied
