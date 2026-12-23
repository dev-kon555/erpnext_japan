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
check("選択肢に科目表が出る", setup.get_charts_for_country("Japan")[0], chart.CHART_NAME)
check("ほかの国の選択肢は変わらない", chart.CHART_NAME in setup.get_charts_for_country("Germany"), False)
check("科目表の表示（最上位）", len(setup.get_coa("Account", "All Accounts", chart=chart.CHART_NAME)), 11)
check("科目表の表示（流動資産）", setup.get_coa("Account", "1100 - 流動資産")[0]["value"], "1110 - 現金")
check("標準の科目表の表示", bool(setup.get_coa("Account", "All Accounts", chart="Standard")), True)
check("標準の財務諸表のひな型がある", frappe.db.count("Financial Report Template") > 0, True)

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
frappe.db.savepoint("japan_tax")
frappe.get_doc("Company", COMPANY).create_default_tax_template()
check("標準のひな型が既定になったら知らせる",
      [d for d in setup.setup_company(COMPANY)["differences"] if "既定" in d and "Japan Tax 10%" in d] != [], True)
frappe.db.rollback(save_point="japan_tax")

# 5. 請求書：非課税の明細に税が付かず、税区分ごとの科目に分かれる
item = frappe.get_doc(
    doctype="Item", item_code="CHECK-ITEM", item_group=frappe.db.get_value("Item Group", {"is_group": 0}),
    stock_uom=frappe.db.get_value("UOM", {}), is_stock_item=0,
).insert().name
customer = frappe.get_doc(doctype="Customer", customer_name="架空得意先").insert().name
# 売上は品目の区分と引渡し日で税区分を検証する（erpnext_japan/tax/sales_invoice.py）。税区分に合う品目と日付を使う
kinds = {}
for number, kind in enumerate(("標準", "飲食料品", "新聞（定期購読）")):
    kinds[kind] = frappe.get_doc(
        doctype="Item", item_code=f"CHECK-KIND-{number}", jp_item_kind=kind,
        item_group=frappe.db.get_value("Item Group", {"is_group": 0}), stock_uom=frappe.db.get_value("UOM", {}),
        is_stock_item=0,
    ).insert().name
BUY_LINE = {
    "P10": ("標準", "2026-12-01"), "P08R": ("飲食料品", "2026-12-01"), "P08N": ("新聞（定期購読）", "2026-12-01"),
    "P01F": ("飲食料品", "2027-04-10"), "PNT": ("標準", None), "POUT": ("標準", None), "PRC": ("標準", None),
}
SALE_LINE = {
    "S10": ("標準", "2026-12-01"), "S08R": ("飲食料品", "2026-12-01"), "S08N": ("新聞（定期購読）", "2026-12-01"),
    "S08T": ("飲食料品", "2027-04-10"), "S01F": ("飲食料品", "2027-04-10"),
    "SEX": ("標準", "2026-12-01"), "SNT": ("標準", "2026-12-01"), "SOUT": ("標準", "2026-12-01"),
}
supplier = frappe.get_doc(doctype="Supplier", supplier_name="架空仕入先", tax_id="T1234567890123").insert().name


def invoice(doctype, lines, title, stated=None):
    doc = frappe.new_doc(doctype)
    doc.company = COMPANY
    doc.update({"customer": customer} if doctype == "Sales Invoice" else {"supplier": supplier, "bill_no": title})
    for category, amount in lines:
        template = frappe.db.get_value("Item Tax Template", {"company": COMPANY, setup.FIELD: category})
        row = {"item_code": item, "qty": 1, "rate": amount, "item_tax_template": template}
        if doctype == "Sales Invoice":
            kind, day = SALE_LINE[category]
            row |= {"item_code": kinds[kind], "jp_delivery_date": day}
        else:
            kind, day = BUY_LINE[category]
            row |= {"item_code": kinds[kind], "jp_purchase_date": day}
        doc.append("items", row)
    if doctype == "Purchase Invoice" and stated:
        for rate, tax in stated.items():
            doc.append("jp_stated_taxes", {"rate": str(rate), "tax": tax})
    doc.taxes_and_charges = frappe.db.get_value(
        doctype.replace("Invoice", "Taxes and Charges Template"), {"company": COMPANY, "title": title}
    )
    doc.set_missing_values()
    if not doc.taxes:
        doc.set_taxes()
    doc.insert()
    doc.submit()
    return doc, {t.account_head.split(" - ")[0]: t.tax_amount for t in doc.taxes if t.tax_amount}


# 税区分ごとに金額を変え、科目の取り違えに気づけるようにする
sales = [("S10", 1000), ("S08R", 2000), ("S08N", 3000), ("S08T", 4000), ("S01F", 5000), ("SEX", 1000),
         ("SNT", 1000), ("SOUT", 1000)]
doc, taxes = invoice("Sales Invoice", sales, "消費税・売上（外税）")
check("売上（外税）", (taxes, doc.grand_total),
      ({"2150": 100, "2151": 160, "2152": 240, "2153": 320, "2154": 50}, 18870))
check("売掛金と売上高に計上", (doc.debit_to, doc.items[0].income_account), (account("1131"), account("4100")))
doc, taxes = invoice("Sales Invoice", [("S10", 1100), ("S08R", 1080), ("S01F", 1010), ("SNT", 500)], "消費税・売上（内税）")
check("売上（内税）", (taxes, doc.grand_total), ({"2150": 100, "2151": 80, "2154": 10}, 3690))
# 税抜の仕入請求書は「適格」で記載された税額があるものだけ（D10）。PIMP は仕入請求書では扱わない（D13）
purchases = [("P10", 1000), ("P08R", 2000), ("P08N", 3000), ("P01F", 4000), ("PNT", 1000), ("POUT", 1000), ("PRC", 1000)]
doc, taxes = invoice("Purchase Invoice", purchases, "消費税・仕入（外税）", stated={10: 100, 8: 400, 1: 40})
check("仕入（外税）", (taxes, doc.grand_total), ({"1170": 100, "1171": 160, "1172": 240, "1173": 40}, 13540))
check("買掛金と仕入高に計上", (doc.credit_to, doc.items[0].expense_account), (account("2111"), account("5110")))

# 6. 使えない場面と、ほかの科目表への影響
standard = make_company("確認用標準科目表株式会社", "KHS", chart_of_accounts="Standard")
check("標準の科目表の会社は今までどおり",
      (bool(frappe.db.exists("Account", {"company": standard.name, "account_type": "Receivable"})),
       bool(account("1000", standard.name))), (True, False))
frappe.db.set_value("Company", COMPANY, "is_group", 1)
copy = {"create_chart_of_accounts_based_on": "Existing Company", "existing_company": COMPANY, "chart_of_accounts": None}
for label, values in (
    ("JPY 以外", {"default_currency": "USD"}),
    ("親会社あり", {"parent_company": COMPANY}),
    ("この科目表の会社の子会社（標準の科目表）", {"parent_company": COMPANY, "chart_of_accounts": "Standard"}),
    ("この科目表の会社からの複製", copy),
):
    try:
        make_company(f"確認用{label}", "KNG", **values)
    except frappe.ValidationError as error:
        check(f"{label}の会社は断る", chart.CHART_NAME in str(error), True)
    else:
        raise SystemExit(f"NG {label}の会社を作れてしまう")
try:
    setup.setup_company(standard.name)
except frappe.ValidationError:
    print("OK 別の科目表の会社には登録しない")
else:
    raise SystemExit("NG 別の科目表の会社に登録した")
# 作成が失敗した後、同じ処理の中で別の会社を保存・作成しても影響しない
for label, attempt in (
    ("保存", lambda: frappe.get_doc("Company", standard.name).save()),
    ("作成", lambda: make_company("確認用標準二社目株式会社", "KH2", chart_of_accounts="Standard")),
):
    for abbr, stage in (("KKS", "検証"), ("KFX", "登録")):
        original = setup.setup_company
        if stage == "登録":
            setup.setup_company = lambda name: frappe.throw("わざと失敗させる")
        frappe.db.savepoint("failure")
        try:
            make_company("確認用失敗株式会社", abbr)
        except frappe.ValidationError:
            frappe.db.rollback(save_point="failure")
        else:
            raise SystemExit("NG 失敗するはずの会社を作れた")
        finally:
            setup.setup_company = original
        saved = attempt()
        check(f"{stage}で失敗した後の{label}", bool(frappe.db.count("Account", {"company": saved.name})), True)
        check("印は残らない", bool(frappe.local.flags.ignore_chart_of_accounts), False)
        if label == "作成":
            frappe.db.rollback(save_point="failure")
after = make_company("確認用二社目株式会社", "KNS")
check("二社目も作れる", frappe.db.count("Account", {"company": after.name}), len(definition))
frappe.db.rollback()
print("すべて OK")
