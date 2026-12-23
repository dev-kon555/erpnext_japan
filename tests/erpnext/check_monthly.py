# SPDX-License-Identifier: GPL-3.0-only
"""月次締めでの消費税の確認の実機確認。deploy/dev/app-check.sh が check_preview.py の後に実行する。

前の確認の請求書が残らないよう、新しい会社で行う。会社・取引先・品目はすべて架空。最後に rollback する。
無作為の請求書から、参照実装（tests/reference、仕様だけから書いたもの）で期待値を作り、確認の結果と照合する。
"""

import importlib.util
import os
import random
from datetime import date

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc

from erpnext_japan.accounting import chart
from erpnext_japan.tax import monthly

_spec = importlib.util.spec_from_file_location("tax_reference", "../apps/erpnext_japan/tests/reference/tax_reference.py")
reference = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reference)

CASES = int(os.environ.get("MONTHLY_CHECK_CASES", "60"))
COMPANY = "確認用月次締め株式会社"

frappe.init(site="frontend", sites_path=".")
frappe.connect()
frappe.set_user("Administrator")


def check(label, actual, expected):
    if actual != expected:
        raise SystemExit(f"NG {label}\n  実際: {actual!r}\n  期待: {expected!r}")
    print(f"OK {label}")


def template(category):
    return frappe.get_all("Item Tax Template", filters={"company": COMPANY, "jp_tax_category": category}, pluck="name")[0]


def tax_template(doctype, inclusive):
    side = "売上" if doctype == "Sales" else "仕入"
    return frappe.db.get_value(f"{doctype} Taxes and Charges Template",
                               {"company": COMPANY, "title": f"消費税・{side}（{'内税' if inclusive else '外税'}）"})


def make_item(code, kind):
    if not frappe.db.exists("Item", code):
        frappe.get_doc(doctype="Item", item_code=code, item_name=code, is_stock_item=0, stock_uom="Nos",
                       item_group=frappe.db.get_value("Item Group", {"is_group": 0}), jp_item_kind=kind).insert()
    return code


def party(doctype, name, **values):
    field = "customer_name" if doctype == "Customer" else "supplier_name"
    return frappe.db.get_value(doctype, {field: name}) or frappe.get_doc(doctype=doctype, **{field: name}, **values).insert().name


def sale(rows, posting, inclusive=False):
    doc = frappe.get_doc(doctype="Sales Invoice", company=COMPANY, customer=CUSTOMER, posting_date=posting, set_posting_time=1,
                         due_date=posting, currency="JPY", taxes_and_charges=tax_template("Sales", inclusive))
    for item, qty, rate, day, *rest in rows:
        row = {"item_code": item, "qty": qty, "rate": rate, "jp_delivery_date": day}
        if rest:
            row["item_tax_template"] = template(rest[0])
        doc.append("items", row)
    doc.insert()
    doc.submit()
    return doc


SEQ = iter(range(1, 10**6))


def purchase(supplier, rows, posting):
    doc = frappe.get_doc(doctype="Purchase Invoice", company=COMPANY, supplier=supplier, posting_date=posting, set_posting_time=1,
                         bill_no=f"架空-月次-{next(SEQ)}", due_date=posting, currency="JPY",
                         taxes_and_charges=tax_template("Purchase", True))
    for item, qty, rate, day in rows:
        doc.append("items", {"item_code": item, "qty": qty, "rate": rate, "jp_purchase_date": day})
    doc.insert()
    doc.submit()
    return doc


def net_by_category(lines, inclusive):
    """参照実装で、税区分ごとの税抜の対価と税額を出す。"""
    result = reference.sales_tax(lines, inclusive, "down")
    return {c: (v["amount"] - v["tax"] if inclusive else v["amount"], v["tax"]) for c, v in result["by_category"].items()}


# ---- 準備：新しい会社 --------------------------------------------------------------
if not frappe.db.exists("Company", COMPANY):
    frappe.get_doc(doctype="Company", company_name=COMPANY, abbr="KGJ", default_currency="JPY", country="Japan",
                   chart_of_accounts=chart.CHART_NAME).insert()
CUSTOMER = party("Customer", "架空得意先（月次）")
REG = party("Supplier", "架空適格（月次）", tax_id="T1234567890123")
UNREG = [party("Supplier", f"架空免税（月次）{n}") for n in range(3)]
STD, FOOD, NEWS = make_item("JP-M-STD", "標準"), make_item("JP-M-FOOD", "飲食料品"), make_item("JP-M-NEWS", "新聞（定期購読）")
FY_START = date(2026, 4, 1)
RATES = {"S10": 10, "S08R": 8, "S08N": 8, "S08T": 8, "S01F": 1}

# ---- 1. 無作為の請求書（2026-04〜2026-12）と、参照実装による期待値 ----------------------------------------
rng = random.Random(20261228)
months = [date(2026, m, 15) for m in range(4, 13)]
expected_totals, expected_month = {}, {}
for case in range(CASES):
    posting = rng.choice(months)
    inclusive = rng.random() < 0.5
    rows, lines = [], []
    for _ in range(rng.randint(1, 5)):
        kind, item = rng.choice([("standard", STD), ("food", FOOD), ("newspaper", NEWS)])
        manual = rng.choice(["SNT", "SEX", "SOUT"]) if rng.random() < 0.2 else None
        category = manual or reference.sales_category("taxable", kind, posting, False)
        qty, rate = rng.randint(1, 4), rng.choice([rng.randint(1, 500), rng.randint(1, 300000)])
        rows.append((item, qty, rate, str(posting), *([manual] if manual else [])))
        lines.append({"category": category, "amount": qty * rate})
    doc = sale(rows, str(posting), inclusive)
    sign = 1
    if rng.random() < 0.1:  # 返品（同じ月に全部）
        ret = make_return_doc("Sales Invoice", doc.name)
        ret.posting_date, ret.set_posting_time = str(posting), 1
        ret.insert()
        ret.submit()
        sign = 0
    for category, (net, tax) in net_by_category(lines, inclusive).items():
        expected_totals[category] = expected_totals.get(category, 0) + sign * net
        month = expected_month.setdefault(posting.month, {})
        entry = month.setdefault(category, [0, 0])
        entry[0] += sign * net
        entry[1] += sign * tax
transitional_by_month = {}
for case in range(CASES // 3):
    posting = rng.choice(months)
    supplier = rng.choice(UNREG)
    amount = rng.randint(1, 500000)
    doc = purchase(supplier, [(STD, 1, amount, str(posting))], str(posting))
    if rng.random() < 0.2:  # 仕入の返品（同じ月に全部）は累計から差し引く
        ret = make_return_doc("Purchase Invoice", doc.name)
        ret.posting_date, ret.set_posting_time, ret.bill_no = str(posting), 1, f"架空-月次返品-{next(SEQ)}"
        ret.insert()
        ret.submit()
        continue
    by_supplier = transitional_by_month.setdefault(posting.month, {})
    by_supplier[supplier] = by_supplier.get(supplier, 0) + amount

# ---- 2. 期首からの集計と判定を、参照実装と照合する（締めの月ごと） ----------------------------------------
for month_end in (date(2026, 6, 30), date(2026, 9, 30), date(2026, 12, 31)):
    result = monthly.monthly_check(COMPANY, month_end)
    months_elapsed = month_end.month - 3
    totals = {}
    for month, categories in expected_month.items():
        if month <= month_end.month:
            for category, (net, _) in categories.items():
                totals[category] = totals.get(category, 0) + net
    suppliers = {}  # 自分で数えた、返品を差し引いた後の累計
    for month, by_supplier in transitional_by_month.items():
        if month <= month_end.month:
            for supplier, amount in by_supplier.items():
                suppliers[supplier] = suppliers.get(supplier, 0) + amount
    want = reference.monthly_tax_check(totals, months_elapsed, FY_START, suppliers)
    got = result["check"]
    if {**got, "warnings": len(got["warnings"])} != {**want, "warnings": len(want["warnings"])}:
        raise SystemExit(f"NG 期首からの集計 {month_end}\n  確認: {got}\n  参照: {want}")
    check(f"{month_end}：期首から {months_elapsed} か月の課税売上割合・12 か月換算・上限額が参照実装と一致", True, True)

    # 締めの月の税率ごとの対価・税額
    month = expected_month.get(month_end.month, {})
    want_rate = {}
    for category, (net, tax) in month.items():
        rate = RATES.get(category)
        if rate:
            entry = want_rate.setdefault(rate, {"amount": 0, "tax": 0})
            entry["amount"] += net
            entry["tax"] += tax
    check(f"{month_end}：締めの月の税率ごとの対価・税額が参照実装と一致", result["sales"]["by_rate"], want_rate)
    check(f"{month_end}：仮受・仮払消費税の仕訳の動きと請求書の税額が一致", [r for r in result["reconciliation"] if r["difference"]], [])

# ---- 月数（期首が月の途中の会社を含む） ------------------------------------------------------------
for start, end, want in ((date(2026, 4, 1), date(2026, 6, 30), 3), (date(2026, 4, 1), date(2027, 3, 31), 12),
                         (date(2026, 4, 21), date(2026, 5, 20), 1), (date(2026, 4, 21), date(2026, 5, 31), 2),
                         (date(2026, 4, 21), date(2027, 4, 20), 12), (date(2026, 4, 21), date(2026, 4, 30), 1)):
    check(f"月数：期首 {start}・締め {end} は {want}", monthly._months(start, end), want)

# ---- 3. 請求書以外の仕訳は、差として示す ---------------------------------------------------------------
accounts = {n: frappe.db.get_value("Account", {"company": COMPANY, "account_number": n}) for n in ("2150", "1110")}
je = frappe.get_doc(doctype="Journal Entry", company=COMPANY, posting_date="2026-12-20", voucher_type="Journal Entry",
                    accounts=[{"account": accounts["1110"], "debit_in_account_currency": 1000},
                              {"account": accounts["2150"], "credit_in_account_currency": 1000}])
je.insert()
je.submit()
result = monthly.monthly_check(COMPANY, "2026-12-31")
diff = [r for r in result["reconciliation"] if r["difference"]]
check("手入力の仕訳が仮受消費税の差として出る", [(r["account"], r["difference"], r["other_vouchers"]) for r in diff],
      [("2150", 1000, {"Journal Entry": 1000})])
check("差は警告にも出る", any("2150" in w for w in result["warnings"]), True)

# ---- 4. 警告の境界 -----------------------------------------------------------------------------------
big = sale([(STD, 1, 10**9, "2026-12-10", "SNT")], "2026-12-10")
check("非課税売上が多いと課税売上割合 95% 未満の警告", monthly.monthly_check(COMPANY, "2026-12-31")["check"]["ratio_at_least_95"], False)
sale([(STD, 1, 4 * 10**8, "2026-12-11")], "2026-12-11")  # 4億×12÷9 は、ほかの売上によらず 5億円を超える
result = monthly.monthly_check(COMPANY, "2026-12-31")
check("課税売上高の 12 か月換算が 5億円を超えると警告", (result["check"]["over_500m"], any("5億円" in w for w in result["warnings"])),
      (True, True))
purchase(UNREG[0], [(STD, 1, 10**9 + 1, "2026-12-12")], "2026-12-12")  # ほかの仕入れによらず 10億円を超える
result = monthly.monthly_check(COMPANY, "2026-12-31")
check("事業年度が 2026-10-01 より前に始まると上限 10億円、超えた仕入先を示す",
      (result["check"]["transitional_cap"], result["check"]["suppliers_over_cap"]), (10**9, [UNREG[0]]))
purchase(UNREG[1], [(STD, 1, 10**8 + 1, "2027-05-12")], "2027-05-12")
result = monthly.monthly_check(COMPANY, "2027-05-31")
check("2026-10-01 以後に始まる事業年度は上限 1億円", (result["check"]["transitional_cap"], result["check"]["suppliers_over_cap"],
                                                   result["months"]), (10**8, [UNREG[1]], 2))
check("調整していない点を結果に明記", any("調整していない" in n for n in result["notes"]), True)

# ---- 5. 権限 -------------------------------------------------------------------------------------------
if not frappe.db.exists("User", "monthly-noperm@example.com"):
    frappe.get_doc(doctype="User", email="monthly-noperm@example.com", first_name="権限なし", send_welcome_email=0).insert()
frappe.set_user("monthly-noperm@example.com")
try:
    monthly.get_monthly_check(COMPANY, "2026-12-31")
except frappe.PermissionError:
    print("OK 会計の権限の無い利用者は使えない")
else:
    raise SystemExit("NG 権限の無い利用者が使えた")
finally:
    frappe.set_user("Administrator")

frappe.db.rollback()
print("すべて OK")
