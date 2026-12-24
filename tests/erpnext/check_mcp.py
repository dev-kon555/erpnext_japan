# SPDX-License-Identifier: GPL-3.0-only
"""MCP の道具の端から端までの確認（D20）。deploy/dev/app-check.sh が check_closing.py の後に実行する。

MCP サーバの接続・登録・道具のコード（mcp-server/src/erpnext_japan_mcp）を、Web サーバ経由で本物の ERPNext に
つなぐ。会計の管理者と会計の担当者の API キーを作り、見える道具・計画・確定を確かめる。
Web サーバから見えるよう、作ったデータは commit する（一時的なサイトなので問題ない）。会社・取引先はすべて架空。
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

import frappe
import requests

sys.path.insert(0, os.path.abspath("../apps/erpnext_japan/mcp-server/src"))
from erpnext_japan_mcp import registry  # noqa: E402
from erpnext_japan_mcp.audit import AuditLog  # noqa: E402
from erpnext_japan_mcp.client import ERPNextClient, ERPNextConfig  # noqa: E402
from erpnext_japan_mcp.tools import build_tool_specs  # noqa: E402

from erpnext_japan.accounting import chart  # noqa: E402
from erpnext_japan.tax import closing  # noqa: E402

BASE = "http://frontend:8080"
COMPANY = "確認用MCP株式会社"
FY, FY_START, FY_END = "2025-2026", date(2025, 4, 1), date(2026, 3, 31)

frappe.init(site="frontend", sites_path=".")
frappe.connect()
frappe.set_user("Administrator")


def check(label, actual, expected):
    if actual != expected:
        raise SystemExit(f"NG {label}\n  実際: {actual!r}\n  期待: {expected!r}")
    print(f"OK {label}")


def keys_for(email, roles):
    """API キーは Web サーバに作らせる（Web サーバの暗号の鍵で暗号化させるため）。"""
    if not frappe.db.exists("User", email):
        user = frappe.get_doc(doctype="User", email=email, first_name="MCP確認", send_welcome_email=0).insert()
        user.add_roles(*roles)
        frappe.db.commit()
    session = requests.Session()
    session.post(f"{BASE}/api/method/login", data={"usr": "Administrator", "pwd": os.environ["ADMIN_PASSWORD"]}, timeout=30)
    response = session.post(f"{BASE}/api/method/frappe.core.doctype.user.user.generate_keys", data={"user": email}, timeout=30)
    response.raise_for_status()
    secret = response.json()["message"]["api_secret"]
    frappe.db.rollback()
    return frappe.db.get_value("User", email, "api_key"), secret


def tools_for(api_key, api_secret):
    client = ERPNextClient(ERPNextConfig(url=BASE, api_key=api_key, api_secret=api_secret, timeout=180))
    allowed, _ = registry.select_tools(client, build_tool_specs(client))
    return client, {spec.name: spec for spec in allowed}


# ---- 準備：過去の事業年度に請求書を入れる -------------------------------------------------------
if not frappe.db.exists("Fiscal Year", FY):
    frappe.get_doc(doctype="Fiscal Year", year=FY, year_start_date=FY_START, year_end_date=FY_END).insert()
if not frappe.db.exists("Company", COMPANY):
    frappe.get_doc(doctype="Company", company_name=COMPANY, abbr="KMC", default_currency="JPY", country="Japan",
                   chart_of_accounts=chart.CHART_NAME).insert()
customer = frappe.db.get_value("Customer", {"customer_name": "架空得意先（MCP）"}) or frappe.get_doc(
    doctype="Customer", customer_name="架空得意先（MCP）").insert().name
item = frappe.db.get_value("Item", "JP-MCP-STD") or frappe.get_doc(
    doctype="Item", item_code="JP-MCP-STD", item_name="JP-MCP-STD", is_stock_item=0, stock_uom="Nos",
    item_group=frappe.db.get_value("Item Group", {"is_group": 0}), jp_item_kind="標準").insert().name
for posting, rate in (("2025-06-10", 100000), ("2025-12-10", 250000), ("2026-03-10", 55555)):
    doc = frappe.get_doc(doctype="Sales Invoice", company=COMPANY, customer=customer, posting_date=posting, set_posting_time=1,
                         due_date=posting, currency="JPY",
                         taxes_and_charges=frappe.db.get_value("Sales Taxes and Charges Template",
                                                               {"company": COMPANY, "title": "消費税・売上（外税）"}))
    doc.append("items", {"item_code": item, "qty": 1, "rate": rate, "jp_delivery_date": posting})
    doc.insert()
    doc.submit()
manager_key = keys_for("mcp-manager@example.com", ("Accounts Manager", "Accounts User"))
user_key = keys_for("mcp-user@example.com", ("Accounts User",))
frappe.db.commit()  # Web サーバから見えるように

# ---- 1. 見える道具（権限の窓口、失敗したときは閉じる） ------------------------------------------------
client, tools = tools_for(*manager_key)
check("会計の管理者には 4 つの道具が見える", sorted(tools), sorted(["ping", "get_company_info", "get_monthly_tax_check", "close_consumption_tax"]))
_, user_tools = tools_for(*user_key)
check("会計の担当者には期末振替の道具が見えない", sorted(user_tools), sorted(["ping", "get_company_info", "get_monthly_tax_check"]))
try:
    tools_for("wrong-key", "wrong-secret")
except Exception as error:  # 認証できなければ、道具を一つも出さずに起動を止める（失敗したときに開かない）
    check("認証できないときは起動を止める（道具を出さない）", "401" in str(error), True)
else:
    raise SystemExit("NG 認証できないのに道具を出した")

# ---- 2. 月次の確認（読み取り） ---------------------------------------------------------------------
monthly = tools["get_monthly_tax_check"].fn(company=COMPANY, period_end="2026-03-31")
check("月次の確認の道具が結果を返す", (monthly["company"], monthly["sales"]["by_rate"]["10"]["tax"] if "10" in monthly["sales"]["by_rate"] else monthly["sales"]["by_rate"].get(10, {}).get("tax")), (COMPANY, 5555))

# ---- 3. 期末振替：計画 → 番号なし・違う番号の確定は断る → 番号つきで確定 --------------------------------
audit_path = Path(tempfile.mkdtemp()) / "audit.jsonl"
spec = tools["close_consumption_tax"]
tool = registry.with_dry_run_and_audit(spec, AuditLog(audit_path), client.logged_user)
annual_tax = 40_000
plan = tool(company=COMPANY, fiscal_year=FY, annual_tax=annual_tax)
check("既定は計画だけ（書き込まない）", (plan["dry_run"], closing.closing_entries(COMPANY, FY)), (True, []))
summary = plan["plan"]
check("計画に警告・概算・差額・未払/未収・行・計画の番号がある",
      all(k in summary for k in ("warning", "estimate", "difference", "payable", "receivable", "lines", "plan_id", "judgement")), True)
check("計画の値（仮受 40,555 − 年税額 40,000 ＝ 差額 555 は雑収入）",
      (summary["difference"], summary["difference_side"], summary["payable"], summary["receivable"]), (555, "雑収入", 40_000, 0))
refused = tool(company=COMPANY, fiscal_year=FY, annual_tax=annual_tax, execute=True)
check("計画の番号が無ければ確定しない", (refused["executed"], "plan_id" in refused["error"]), (False, True))
wrong = tool(company=COMPANY, fiscal_year=FY, annual_tax=annual_tax, plan_id="0000000000000000", execute=True)
check("違う計画の番号はサーバが断る", (wrong["executed"], "計画の番号" in wrong["error"]), (False, True))
frappe.db.rollback()
check("断った確定では何も作らない", closing.closing_entries(COMPANY, FY), [])
# 同じ計画の確定を 2 つ同時に送る（backend は 2 プロセス × 4 スレッドなので、本当に並んで動く）
import threading  # noqa: E402

barrier, results = threading.Barrier(2), [None, None]


def confirm(slot):
    own_client, own_tools = tools_for(*manager_key)
    own_tool = registry.with_dry_run_and_audit(own_tools["close_consumption_tax"], AuditLog(audit_path), own_client.logged_user)
    barrier.wait()
    results[slot] = own_tool(company=COMPANY, fiscal_year=FY, annual_tax=annual_tax, plan_id=summary["plan_id"], execute=True)


threads = [threading.Thread(target=confirm, args=(n,)) for n in range(2)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
executed = sorted(bool(r["executed"]) for r in results)
check("同時に 2 つ確定しても、確定するのは 1 つだけ", executed, [False, True])
done = next(r for r in results if r["executed"])
loser = next(r for r in results if not r["executed"])
print(f"   （断られた側の理由：{loser['error'][:160]}）")
check("もう一方は、確定済み、または同時の確定として断られる",
      "確定済み" in loser["error"] or "同時に別の確定" in loser["error"], True)
frappe.db.rollback()  # Web サーバが commit した内容を読み直す
check("確定した仕訳は 1 本だけ", closing.closing_entries(COMPANY, FY), [done["result"]["journal_entry"]])
events = [__import__("json").loads(e)["event"] for e in audit_path.read_text(encoding="utf-8").splitlines()]
check("監査ログに確定の前後（と断った確定）が残る",
      (events[:4], sorted(events[4:])), (["execute.start", "execute.error", "execute.start", "execute.error"],
                                         sorted(["execute.start", "execute.start", "execute.done", "execute.error"])))
again = tool(company=COMPANY, fiscal_year=FY, annual_tax=annual_tax, plan_id=summary["plan_id"], execute=True)
check("確定済みの事業年度は、同じ番号でも 2 本目を作らない", again["executed"], False)
print("すべて OK")
