# SPDX-License-Identifier: GPL-3.0-only
"""実機の確認。deploy/dev/app-check.sh が一時的なサイトで実行する。会社・取引先はすべて架空。"""

import frappe
from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

from erpnext_japan.accounting import chart, setup

COMPANY = "確認用架空商店株式会社"

frappe.init(site="frontend", sites_path=".")
frappe.connect()
frappe.set_user("Administrator")


def check(label, actual, expected):
    if actual != expected:
        raise SystemExit(f"NG {label}\n  実際: {actual!r}\n  期待: {expected!r}")
    print(f"OK {label}")


def account(code, company=COMPANY):
    return frappe.db.get_value("Account", {"company": company, "account_number": code})


def make_company(name, abbr, **values):
    values = {"default_currency": "JPY", "country": "Japan", "chart_of_accounts": chart.CHART_NAME, **values}
    return frappe.get_doc({"doctype": "Company", "company_name": name, "abbr": abbr, **values}).insert()


# 1. 画面と同じ経路（セットアップウィザード）で会社を作る
setup_complete(
    {
        "language": "ja",
        "country": "Japan",
        "timezone": "Asia/Tokyo",
        "currency": "JPY",
        "full_name": "確認 花子",
        "email": "check-owner@example.com",
        "password": frappe.generate_hash(length=24),
        "company_name": COMPANY,
        "company_abbr": "KKS",
        "chart_of_accounts": chart.CHART_NAME,
        "fy_start_date": "2026-04-01",
        "fy_end_date": "2027-03-31",
    }
)
frappe.set_user("Administrator")
check(
    "選択肢に科目表が出る",
    frappe.call("erpnext_japan.accounting.setup.get_charts_for_country", country="Japan")[0],
    chart.CHART_NAME,
)

# 2. 科目表
rows = frappe.get_all(
    "Account",
    filters={"company": COMPANY},
    fields=["account_number", "account_name", "is_group", "root_type", "account_type", "tax_rate", "account_currency",
            "parent_account", setup.FIELD],
    order_by="lft",
)
definition = chart.accounts()
root_of = {}
for row in definition:
    root_of[row["code"]] = row["root_type"] or root_of[row["parent"]]
check("科目の並びと数", [r.account_number for r in rows], [r["code"] for r in definition])
check(
    "科目の内容",
    [(r.account_name, r.is_group, r.root_type, r.account_type or "", r[setup.FIELD] or "",
      (r.parent_account or "").split(" - ")[0]) for r in rows],
    [(r["name"], r["is_group"], root_of[r["code"]], r["account_type"], r["tax_category"], r["parent"])
     for r in definition],
)
check("税率が入った科目は無い", [r.account_number for r in rows if r.tax_rate], [])
check("通貨は JPY", {r.account_currency for r in rows}, {"JPY"})
company = frappe.get_doc("Company", COMPANY)
check("会社の既定の科目", {f: company.get(f) for f in chart.COMPANY_DEFAULTS},
      {f: account(c) for f, c in chart.COMPANY_DEFAULTS.items()})
check("継続記録法は使わない", company.enable_perpetual_inventory, 0)
check("倉庫とコストセンターがある", (bool(company.default_warehouse), bool(company.cost_center)), (True, True))

# 3. 税テンプレート
check(
    "明細のテンプレート",
    sorted(frappe.get_all("Item Tax Template", filters={"company": COMPANY}, pluck=setup.FIELD)),
    sorted([*chart.SALES_CATEGORIES, *chart.PURCHASE_CATEGORIES]),
)
for doctype in ("Sales Taxes and Charges", "Purchase Taxes and Charges"):
    check(f"{doctype} の税行はすべて 0%", set(frappe.get_all(doctype, pluck="rate")), {0.0})
    check(f"{doctype} のひな型は 2 つ", frappe.db.count(f"{doctype} Template", {"company": COMPANY}), 2)

# 4. もう一度実行しても変わらない。違いは書き換えずに知らせる
check("2 回目は何も作らない", setup.setup_company(COMPANY), {"created": 0, "differences": []})
frappe.db.set_value("Account", account("2150"), "tax_rate", 10)
result = setup.setup_company(COMPANY)
check("違いを知らせる", (result["created"], len(result["differences"])), (0, 1))
frappe.db.set_value("Account", account("2150"), "tax_rate", 0)

# 5. 請求書：非課税の明細に税が付かず、税区分ごとの科目に分かれる
item = frappe.get_doc(
    doctype="Item", item_code="CHECK-ITEM", item_group=frappe.db.get_value("Item Group", {"is_group": 0}),
    stock_uom=frappe.db.get_value("UOM", {}), is_stock_item=0,
).insert().name
customer = frappe.get_doc(doctype="Customer", customer_name="架空得意先").insert().name
supplier = frappe.get_doc(doctype="Supplier", supplier_name="架空仕入先").insert().name


def invoice(doctype, lines, title):
    doc = frappe.new_doc(doctype)
    doc.company = COMPANY
    doc.update({"customer": customer} if doctype == "Sales Invoice" else {"supplier": supplier, "bill_no": title})
    for category, amount in lines:
        template = frappe.db.get_value("Item Tax Template", {"company": COMPANY, setup.FIELD: category})
        doc.append("items", {"item_code": item, "qty": 1, "rate": amount, "item_tax_template": template})
    doc.taxes_and_charges = frappe.db.get_value(
        doctype.replace("Invoice", "Taxes and Charges Template"), {"company": COMPANY, "title": title}
    )
    doc.set_missing_values()
    if not doc.taxes:
        doc.set_taxes()
    doc.insert()
    doc.submit()
    return doc, {t.account_head.split(" - ")[0]: t.tax_amount for t in doc.taxes if t.tax_amount}


sales = [("S10", 1000), ("S08R", 1000), ("S08N", 1000), ("S08T", 1000), ("S01F", 1000), ("SEX", 1000),
         ("SNT", 1000), ("SOUT", 1000)]
doc, taxes = invoice("Sales Invoice", sales, "消費税・売上（外税）")
check("売上（外税）", (taxes, doc.grand_total),
      ({"2150": 100, "2151": 80, "2152": 80, "2153": 80, "2154": 10}, 8350))
check("売掛金と売上高に計上", (doc.debit_to, doc.items[0].income_account), (account("1131"), account("4100")))
doc, taxes = invoice("Sales Invoice", [("S10", 1100), ("S08R", 1080), ("S01F", 1010), ("SNT", 500)], "消費税・売上（内税）")
check("売上（内税）", (taxes, doc.grand_total), ({"2150": 100, "2151": 80, "2154": 10}, 3690))
purchases = [("P10", 1000), ("P08R", 1000), ("P08N", 1000), ("P01F", 1000), ("PNT", 1000), ("POUT", 1000),
             ("PIMP", 1000), ("PRC", 1000)]
doc, taxes = invoice("Purchase Invoice", purchases, "消費税・仕入（外税）")
check("仕入（外税）", (taxes, doc.grand_total), ({"1170": 100, "1171": 80, "1172": 80, "1173": 10}, 8270))
check("買掛金と仕入高に計上", (doc.credit_to, doc.items[0].expense_account), (account("2111"), account("5110")))

# 6. 使えない場面と、ほかの科目表への影響
standard = make_company("確認用標準科目表株式会社", "KHS", chart_of_accounts="Standard")
check("標準の科目表の会社は今までどおり",
      (bool(frappe.db.exists("Account", {"company": standard.name, "account_type": "Receivable"})),
       bool(account("1000", standard.name))), (True, False))
for label, values in (("JPY 以外", {"default_currency": "USD"}), ("親会社あり", {"parent_company": COMPANY})):
    try:
        make_company(f"確認用{label}", "KNG", **values)
    except frappe.ValidationError:
        print(f"OK {label}の会社は断る")
    else:
        raise SystemExit(f"NG {label}の会社を作れてしまう")
try:
    setup.setup_company(standard.name)
except frappe.ValidationError:
    print("OK 別の科目表の会社には登録しない")
else:
    raise SystemExit("NG 別の科目表の会社に登録した")
after = make_company("確認用二社目株式会社", "KNS")
check("二社目も作れる", frappe.db.count("Account", {"company": after.name}), len(definition))
frappe.db.rollback()
print("すべて OK")
