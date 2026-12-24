# SPDX-License-Identifier: GPL-3.0-only
"""消費税の期末締めの実機確認。deploy/dev/app-check.sh が check_monthly.py の後に実行する。

新しい会社で、過去の事業年度（2025-04-01〜2026-03-31）に無作為の請求書を入れる。期待値は、生成した請求書から
参照実装（tests/reference、仕様だけから書いたもの）で作る。会社・取引先・品目はすべて架空。最後に rollback する。
"""

import importlib.util
import os
import random
from datetime import date

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc

from erpnext_japan.accounting import chart
from erpnext_japan.tax import closing, monthly

_spec = importlib.util.spec_from_file_location("tax_reference", "../apps/erpnext_japan/tests/reference/tax_reference.py")
reference = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reference)

CASES = int(os.environ.get("CLOSING_CHECK_CASES", "60"))
FY, FY_START, FY_END = "2025-2026", date(2025, 4, 1), date(2026, 3, 31)
SALES_ACCOUNT = {"S10": "2150", "S08R": "2151", "S08N": "2152", "S08T": "2153", "S01F": "2154"}
RATES = {"S10": 10, "S08R": 8, "S08N": 8, "S08T": 8, "S01F": 1}

frappe.init(site="frontend", sites_path=".")
frappe.connect()
frappe.set_user("Administrator")


def check(label, actual, expected):
    if actual != expected:
        raise SystemExit(f"NG {label}\n  実際: {actual!r}\n  期待: {expected!r}")
    print(f"OK {label}")


def fails(label, attempt, words, error=frappe.ValidationError):
    frappe.db.savepoint("fails")
    try:
        attempt()
    except error as caught:
        frappe.db.rollback(save_point="fails")
        if words not in str(caught):
            raise SystemExit(f"NG {label}：別の理由で失敗した\n  {caught}") from None
        print(f"OK {label}")
        return
    raise SystemExit(f"NG {label}：失敗しなかった")


if not frappe.db.exists("Fiscal Year", FY):
    frappe.get_doc(doctype="Fiscal Year", year=FY, year_start_date=FY_START, year_end_date=FY_END).insert()


def make_company(name, abbr):
    if not frappe.db.exists("Company", name):
        frappe.get_doc(doctype="Company", company_name=name, abbr=abbr, default_currency="JPY", country="Japan",
                       chart_of_accounts=chart.CHART_NAME).insert()
    return name


def account(company, number):
    return frappe.db.get_value("Account", {"company": company, "account_number": number})


def template(company, category):
    return frappe.get_all("Item Tax Template", filters={"company": company, "jp_tax_category": category}, pluck="name")[0]


def tax_template(company, doctype, inclusive):
    side = "売上" if doctype == "Sales" else "仕入"
    return frappe.db.get_value(f"{doctype} Taxes and Charges Template",
                               {"company": company, "title": f"消費税・{side}（{'内税' if inclusive else '外税'}）"})


def make_item(code, kind):
    if not frappe.db.exists("Item", code):
        frappe.get_doc(doctype="Item", item_code=code, item_name=code, is_stock_item=0, stock_uom="Nos",
                       item_group=frappe.db.get_value("Item Group", {"is_group": 0}), jp_item_kind=kind).insert()
    return code


def party(doctype, name, **values):
    field = "customer_name" if doctype == "Customer" else "supplier_name"
    return frappe.db.get_value(doctype, {field: name}) or frappe.get_doc(doctype=doctype, **{field: name}, **values).insert().name


SEQ = iter(range(1, 10**6))


def sale(company, rows, posting, inclusive=False):
    doc = frappe.get_doc(doctype="Sales Invoice", company=company, customer=CUSTOMER, posting_date=posting, set_posting_time=1,
                         due_date=posting, currency="JPY", taxes_and_charges=tax_template(company, "Sales", inclusive))
    for item, qty, rate, day, *rest in rows:
        row = {"item_code": item, "qty": qty, "rate": rate, "jp_delivery_date": day}
        if rest:
            row["item_tax_template"] = template(company, rest[0])
        doc.append("items", row)
    doc.insert()
    doc.submit()
    return doc


def purchase(company, supplier, rows, posting, stated=None):
    doc = frappe.get_doc(doctype="Purchase Invoice", company=company, supplier=supplier, posting_date=posting, set_posting_time=1,
                         bill_no=f"架空-期末-{next(SEQ)}", due_date=posting, currency="JPY",
                         taxes_and_charges=tax_template(company, "Purchase", True))
    for item, qty, rate, day in rows:
        doc.append("items", {"item_code": item, "qty": qty, "rate": rate, "jp_purchase_date": day})
    for rate, tax in (stated or {}).items():
        doc.append("jp_stated_taxes", {"rate": str(rate), "tax": tax})
    doc.insert()
    doc.submit()
    return doc


def journal(company, posting, rows, **values):
    doc = frappe.get_doc(doctype="Journal Entry", company=company, posting_date=posting, voucher_type="Journal Entry", **values)
    for number, debit, credit in rows:
        doc.append("accounts", {"account": account(company, number), "debit_in_account_currency": debit,
                                "credit_in_account_currency": credit})
    doc.insert()
    doc.submit()
    return doc


def period_closing(company, start, end, submit=True, **values):
    equity = frappe.db.get_value("Account", {"company": company, "root_type": "Equity", "is_group": 0})
    doc = frappe.get_doc(doctype="Period Closing Voucher", company=company, fiscal_year=FY, transaction_date=end,
                         period_start_date=start, period_end_date=end, closing_account_head=equity,
                         remarks=f"確認用の締め {start}〜{end}", **values)
    doc.insert()
    if submit:
        doc.submit()
    return doc


# ---- 準備 -----------------------------------------------------------------------
COMPANY = make_company("確認用期末締め株式会社", "KKJ")
CUSTOMER = party("Customer", "架空得意先（期末）")
REG = party("Supplier", "架空適格（期末）", tax_id="T1234567890123")
UNREG = party("Supplier", "架空免税（期末）")
STD, FOOD, NEWS = make_item("JP-C-STD", "標準"), make_item("JP-C-FOOD", "飲食料品"), make_item("JP-C-NEWS", "新聞（定期購読）")
check("足した科目（未収消費税等・中間納付）がある", (bool(account(COMPANY, "1166")), bool(account(COMPANY, "1178"))), (True, True))
check("足した科目は科目の種類「Tax」ではない",
      [frappe.db.get_value("Account", account(COMPANY, n), "account_type") or "" for n in ("1166", "1178")], ["", ""])

# ---- 1. 1 年分の無作為の請求書と、参照実装による期待値 ---------------------------------------------
rng = random.Random(20261230)
months = [date(2025, m, 10) for m in range(4, 13)] + [date(2026, m, 10) for m in range(1, 4)]
sales_balances, purchase_balances, sales_by_rate = {}, {}, {}
for case in range(CASES):
    posting = rng.choice(months)
    inclusive = rng.random() < 0.5
    rows, lines = [], []
    for _ in range(rng.randint(1, 5)):
        kind, item = rng.choice([("standard", STD), ("food", FOOD), ("newspaper", NEWS)])
        manual = rng.choice(["SNT", "SEX"]) if rng.random() < 0.1 else None
        category = manual or reference.sales_category("taxable", kind, posting, False)
        qty, rate = rng.randint(1, 4), rng.choice([rng.randint(1, 500), rng.randint(1, 300000)])
        rows.append((item, qty, rate, str(posting), *([manual] if manual else [])))
        lines.append({"category": category, "amount": qty * rate})
    doc = sale(COMPANY, rows, str(posting), inclusive)
    sign = 1
    if rng.random() < 0.08:
        ret = make_return_doc("Sales Invoice", doc.name)
        ret.posting_date, ret.set_posting_time = str(posting), 1
        ret.insert()
        ret.submit()
        sign = 0
    for category, values in reference.sales_tax(lines, inclusive, "down")["by_category"].items():
        if category in SALES_ACCOUNT:
            number = SALES_ACCOUNT[category]
            sales_balances[number] = sales_balances.get(number, 0) + sign * values["tax"]
            net = values["amount"] - values["tax"] if inclusive else values["amount"]
            sales_by_rate[RATES[category]] = sales_by_rate.get(RATES[category], 0) + sign * net
for case in range(CASES // 2):
    posting = rng.choice(months)
    kind, item = rng.choice([("standard", STD), ("food", FOOD)])
    amount = rng.randint(1, 400000)
    category = reference.purchase_category(kind, reference.expected_purchase_rate(kind, posting))
    supplier, credit = rng.choice([(REG, "invoice"), (UNREG, "transitional")])
    purchase(COMPANY, supplier, [(item, 1, amount, str(posting))], str(posting))
    result = reference.purchase_tax([{"category": category, "amount": amount, "credit": credit, "purchase_date": posting}], True)
    number = reference.tax_account(category, credit)
    purchase_balances[number] = purchase_balances.get(number, 0) + result["lines"][0]["tax"]
INTERIM = 123_400
journal(COMPANY, "2025-11-30", [("1178", INTERIM, 0), ("1110", 0, INTERIM)])  # 中間納付

# ---- 2. 振替の前は、期末の Period Closing Voucher を確定できない ---------------------------------------
fails("振替の前は期末の締めを確定できない", lambda: period_closing(COMPANY, FY_START, FY_END), "期末振替の仕訳が確定していない")
draft = period_closing(COMPANY, FY_START, FY_END, submit=False)
check("下書きの保存は止めない", draft.docstatus, 0)
frappe.delete_doc("Period Closing Voucher", draft.name)

# ---- 3. 計画（書き込まない）を参照実装と照合 -------------------------------------------------------------
annual_tax = sum(sales_balances.values()) - sum(purchase_balances.values()) - 1_234  # 差額 1,234円（雑収入）
want = reference.tax_closing(sales_balances, purchase_balances, INTERIM, annual_tax, sales_by_rate)
plan = closing.make_tax_closing(COMPANY, FY, annual_tax)
check("計画は書き込まない", (plan["executed"], closing.closing_entries(COMPANY, FY)), (False, []))
check("振替の行が参照実装と一致", [{k: l[k] for k in ("account", "debit", "credit")} for l in plan["lines"]], want["lines"])
check("差額・未払・概算・警告が参照実装と一致", {k: plan[k] for k in ("difference", "payable", "receivable", "estimate", "tolerance", "warning")},
      {k: want[k] for k in ("difference", "payable", "receivable", "estimate", "tolerance", "warning")})
check("差額は雑収入（1,234円）", [l for l in plan["lines"] if l["account"] == "7140"][0]["credit"], 1_234)
wrong = int(annual_tax * 0.78)  # 国税だけを入力した誤り
check("国税だけを入力すると概算との差の警告が出る", (closing.make_tax_closing(COMPANY, FY, wrong)["warning"],
      reference.tax_closing(sales_balances, purchase_balances, INTERIM, wrong, sales_by_rate)["warning"]), (True, True))

fails("年税額に小数は受け付けない", lambda: closing.make_tax_closing(COMPANY, FY, 1000.5), "円の整数")


def renamed_account():
    frappe.db.set_value("Account", account(COMPANY, "1166"), "account_name", "敷金（確認用）")
    closing.make_tax_closing(COMPANY, FY, annual_tax)


fails("番号が同じでも名前が定義と違う科目は使わない", renamed_account, "定義と違う")
fails("印の付いた仕訳は事業年度の末日だけ", lambda: journal(COMPANY, "2025-07-31", [("1110", 1, 0), ("2150", 0, 1)], jp_tax_closing=FY), "末日")

# ---- 4. 権限：会計の管理者でなければ確定できない ------------------------------------------------------------
if not frappe.db.exists("User", "closing-user@example.com"):
    user = frappe.get_doc(doctype="User", email="closing-user@example.com", first_name="会計担当", send_welcome_email=0).insert()
    user.add_roles("Accounts User")
frappe.set_user("closing-user@example.com")
try:
    closing.make_tax_closing(COMPANY, FY, annual_tax, execute=1, plan_id=plan["plan_id"])
except frappe.PermissionError:
    print("OK 会計の管理者でない利用者は振替を確定できない")
else:
    raise SystemExit("NG 会計の管理者でない利用者が振替を確定できた")
finally:
    frappe.set_user("Administrator")

# ---- 5. 確定 → 残高 0 → 取り消すと再び止まる → 作り直す → 期末の締め ---------------------------------------------
fails("計画の番号が無ければ確定しない", lambda: closing.make_tax_closing(COMPANY, FY, annual_tax, execute=1), "計画の番号")
late = sale(COMPANY, [(STD, 1, 5000, "2026-03-25")], "2026-03-25")  # 計画の後に請求書が増える
fails("計画の後に内容が変わると、古い計画の番号では確定しない",
      lambda: closing.make_tax_closing(COMPANY, FY, annual_tax, execute=1, plan_id=plan["plan_id"]), "合わない")
late.cancel()
check("内容が戻れば計画の番号も同じ", closing.make_tax_closing(COMPANY, FY, annual_tax)["plan_id"], plan["plan_id"])
done = closing.make_tax_closing(COMPANY, FY, annual_tax, execute=1, plan_id=plan["plan_id"])
names = {n: account(COMPANY, n) for n in (*closing.CLEARED, "2133")}
left = {n: v for n, v in closing._balances(COMPANY, names, FY_END).items() if v and n != "2133"}
check("確定すると仮受・仮払・中間納付の残高が 0", left, {})
check("未払消費税等は年税額 − 中間納付", closing._balances(COMPANY, {"2133": names["2133"]}, FY_END)["2133"], -(annual_tax - INTERIM))
fails("確定済みの事業年度は作り直せない（取り消すまで）", lambda: closing.make_tax_closing(COMPANY, FY, annual_tax), "確定済み")
frappe.get_doc("Journal Entry", done["journal_entry"]).cancel()
fails("振替を取り消すと期末の締めは再び止まる", lambda: period_closing(COMPANY, FY_START, FY_END), "期末振替の仕訳が確定していない")
replan = closing.make_tax_closing(COMPANY, FY, annual_tax)
done = closing.make_tax_closing(COMPANY, FY, annual_tax, execute=1, plan_id=replan["plan_id"])
march = monthly.monthly_check(COMPANY, FY_END)
check("月次の確認では、振替を差にしないで分けて示す",
      ([r for r in march["reconciliation"] if r["difference"]], any(r[monthly.CLOSING_LABEL] for r in march["reconciliation"])), ([], True))
fails("確定済みの事業年度に 2 本目の印の付いた仕訳は確定できない",
      lambda: journal(COMPANY, str(FY_END), [("1110", 1, 0), ("2150", 0, 1)], jp_tax_closing=FY), "確定済み")
mid = period_closing(COMPANY, FY_START, date(2025, 9, 30))
check("事業年度の途中の Period Closing Voucher は止めない", mid.docstatus, 1)
extra = sale(COMPANY, [(STD, 1, 1000, "2026-03-20")], "2026-03-20")  # 振替の後に請求書を足す
fails("振替の後に請求書を足すと、残高 0 の条件で期末の締めが止まる", lambda: period_closing(COMPANY, date(2025, 10, 1), FY_END), "残高が 0 でない")
extra.cancel()
year_end = period_closing(COMPANY, date(2025, 10, 1), FY_END)
check("振替の後は期末の締めを確定できる", year_end.docstatus, 1)

# ---- 6. 期末の判定を外れた会社：自動の振替は使えず、手の振替と理由で、判定だけを免除する --------------------------------
OUT = make_company("確認用対象外株式会社", "KTG")
sale(OUT, [(STD, 1, 1_000_000, "2025-06-10")], "2025-06-10")
sale(OUT, [(STD, 1, 9_000_000, "2025-06-11", "SNT")], "2025-06-11")  # 課税売上割合 10%
fails("期末の判定を外れた会社は自動の振替を使えない", lambda: closing.make_tax_closing(OUT, FY, 100_000), "期末の判定を外れた")
journal(OUT, str(FY_END), [("2150", 100_000, 0), ("2133", 0, 100_000)], jp_tax_closing=FY)  # 手の振替（印を付ける）
fails("理由が無ければ期末の締めを確定できない", lambda: period_closing(OUT, FY_START, FY_END), "理由を書けば")
done_out = period_closing(OUT, FY_START, FY_END, jp_tax_exception_reason="課税売上割合 95% 未満。個別対応方式で別に計算した（確認用）")
check("会計の管理者が理由を書けば、期末の判定だけを免除して確定できる", done_out.docstatus, 1)

# ---- 7. MCP の窓口（D20）：使えるかどうかだけを返す --------------------------------------------------------
from erpnext_japan import mcp_api  # noqa: E402

check("会計の管理者は両方使える", mcp_api.capabilities(), {"get_monthly_tax_check": True, "close_consumption_tax": True})
frappe.set_user("closing-user@example.com")
check("会計の担当者（管理者でない）は月次の確認だけ", mcp_api.capabilities(), {"get_monthly_tax_check": True, "close_consumption_tax": False})
frappe.set_user("Administrator")

frappe.db.rollback()
print("すべて OK")
