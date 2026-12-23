# SPDX-License-Identifier: GPL-3.0-only
"""売上請求書の消費税の実機確認。deploy/dev/app-check.sh が check_setup.py の後に実行する。

会社・取引先・品目はすべて架空。最後に rollback する。
無作為の請求書を ERPNext で計算し、参照実装（tests/reference、仕様だけから書いたもの）の結果と照合する。
"""

import importlib.util
import os
import random
from datetime import date

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc

# 「tests」という名前のほかのパッケージと取り違えないよう、ファイルの場所から読み込む
_spec = importlib.util.spec_from_file_location("tax_reference", "../apps/erpnext_japan/tests/reference/tax_reference.py")
reference = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reference)

COMPANY = "確認用架空商店株式会社"
POSTING = "2026-12-15"
CASES = int(os.environ.get("SALES_CHECK_CASES", "60"))

frappe.init(site="frontend", sites_path=".")
frappe.connect()
frappe.set_user("Administrator")


def check(label, actual, expected):
    if actual != expected:
        raise SystemExit(f"NG {label}\n  実際: {actual!r}\n  期待: {expected!r}")
    print(f"OK {label}")


def fails(label, attempt, words):
    frappe.db.savepoint("fails")
    try:
        attempt()
    except frappe.ValidationError as error:
        frappe.db.rollback(save_point="fails")
        message = str(error)
        if words not in message:
            raise SystemExit(f"NG {label}：別の理由で失敗した\n  {message}") from None
        print(f"OK {label}")
        return
    raise SystemExit(f"NG {label}：失敗しなかった")


def account(number, company=COMPANY):
    return frappe.db.get_value("Account", {"company": company, "account_number": number})


def template(category, company=COMPANY):
    return frappe.get_all("Item Tax Template", filters={"company": company, "jp_tax_category": category}, pluck="name")[0]


def tax_template(inclusive):
    title = "消費税・売上（内税）" if inclusive else "消費税・売上（外税）"
    return frappe.db.get_value("Sales Taxes and Charges Template", {"company": COMPANY, "title": title})


def make_item(code, kind):
    if not frappe.db.exists("Item", code):
        frappe.get_doc(
            doctype="Item", item_code=code, item_name=code, is_stock_item=0, stock_uom="Nos",
            item_group=frappe.db.get_value("Item Group", {"is_group": 0}), jp_item_kind=kind,
        ).insert()
    return code


def invoice(rows, inclusive=False, posting=POSTING, submit=True, taxes=True, direct=False, **values):
    doc = frappe.get_doc(
        doctype="Sales Invoice", company=COMPANY, customer=CUSTOMER, posting_date=posting,
        set_posting_time=1, due_date=posting, **{"currency": "JPY", **values},
    )
    if taxes:
        doc.taxes_and_charges = tax_template(inclusive)  # 税行は空のまま。ひな型の税行を使うのを確かめる
    for item, qty, rate, day, *rest in rows:
        row = {"item_code": item, "qty": qty, "rate": rate, "jp_delivery_date": day}
        if rest:
            row["item_tax_template"] = rest[0]
        doc.append("items", row)
    if direct:  # 保存せずにいきなり提出する（検証が 1 回だけの経路）
        doc.submit()
        return doc
    doc.insert()
    if submit:
        doc.submit()
    return doc


def tax_by_number(doc):
    numbers = {name: frappe.db.get_value("Account", name, "account_number") for name in {t.account_head for t in doc.taxes}}
    result = {}
    for tax in doc.taxes:
        if tax.tax_amount:
            result[numbers[tax.account_head]] = result.get(numbers[tax.account_head], 0) + int(tax.tax_amount)
    return result


def gl_tax(doc):
    rows = frappe.get_all(
        "GL Entry",
        filters={"voucher_no": doc.name, "is_cancelled": 0},
        fields=["account", "credit", "debit"],
    )
    result = {}
    for row in rows:
        number = frappe.db.get_value("Account", row.account, "account_number")
        amount = int(row.credit - row.debit)
        if number and number.startswith("215") and amount:
            result[number] = result.get(number, 0) + amount
    return result


# ---- 準備 -----------------------------------------------------------------------
check("売上請求書の制御クラス", type(frappe.new_doc("Sales Invoice")).__name__, "JapanSalesInvoice")
for field in (("Item", "jp_item_kind"), ("Sales Invoice Item", "jp_delivery_date"), ("Company", "jp_tax_rounding")):
    check(f"独自項目 {field[0]}.{field[1]}", bool(frappe.get_meta(field[0]).get_field(field[1])), True)
check("端数処理の既定は切り捨て", frappe.db.get_value("Company", COMPANY, "jp_tax_rounding"), "切り捨て")
if not frappe.db.exists("Fiscal Year", "2027-2028"):
    frappe.get_doc(doctype="Fiscal Year", year="2027-2028", year_start_date="2027-04-01", year_end_date="2028-03-31").insert()
CUSTOMER = frappe.get_doc(doctype="Customer", customer_name="架空得意先（消費税）").insert().name
STD, FOOD, NEWS = make_item("JP-STD", "標準"), make_item("JP-FOOD", "飲食料品"), make_item("JP-NEWS", "新聞（定期購読）")
NOKIND = make_item("JP-NOKIND", None)
D = "2026-12-01"

# ---- 1. 外税・税率ごとに 1 回の切り捨て（tax-categories.md §6.1） -------------------
doc = invoice([(FOOD, 3, 98, D), (FOOD, 1, 77, D), (STD, 7, 123, D), (STD, 1, 45, D)])
check("税区分を自動で設定（食品）", doc.items[0].item_tax_template, template("S08R"))
check("税区分を自動で設定（標準）", doc.items[2].item_tax_template, template("S10"))
check("§6.1 切り捨て：税行", tax_by_number(doc), {"2151": 29, "2150": 90})
check("§6.1 切り捨て：合計", (doc.total_taxes_and_charges, doc.grand_total), (119, 1396))
check("§6.1 仕訳の仮受消費税", gl_tax(doc), {"2151": 29, "2150": 90})
details = frappe.get_all("Item Wise Tax Detail", filters={"parent": doc.name, "amount": ("!=", 0)}, fields=["amount", "rate"])
check("明細ごとの税額の内訳が税行と合う", sum(d.amount for d in details), 119)
check("明細ごとの内訳の税率は税区分の税率", sorted({d.rate for d in details}), [8, 10])
FIRST = doc

frappe.db.set_value("Company", COMPANY, "jp_tax_rounding", "四捨五入")
doc = invoice([(FOOD, 3, 98, D), (FOOD, 1, 77, D), (STD, 7, 123, D), (STD, 1, 45, D)])
check("§6.1 四捨五入", (tax_by_number(doc), doc.grand_total), ({"2151": 30, "2150": 91}, 1398))
frappe.db.set_value("Company", COMPANY, "jp_tax_rounding", "切り捨て")

# ---- 2. 内税（§6.2） --------------------------------------------------------------
doc = invoice([(STD, 1, 60000, D), (FOOD, 1, 40000, D)], inclusive=True)
check("§6.2 内税：税行", tax_by_number(doc), {"2150": 5454, "2151": 2962})
check("§6.2 内税：請求額は税込の合計", (doc.grand_total, doc.net_total), (100000, 100000 - 8416))
check("§6.2 内税：明細の本体額", [d.net_amount for d in doc.items], [54546, 37038])

# ---- 3. 引下げ期間（§6.3 問2-2）：引渡し日で税率が決まる -------------------------------
doc = invoice(
    [(FOOD, 1, 20000, "2027-04-10"), (FOOD, 1, 40000, "2027-03-20"), (STD, 1, 20000, "2027-03-20"), (STD, 1, 30000, "2027-04-10")],
    posting="2027-04-15",
)
check("§6.3 4月引渡しの食品は 1%", doc.items[0].item_tax_template, template("S01F"))
check("§6.3 3月引渡しの食品は 8%", doc.items[1].item_tax_template, template("S08R"))
check("§6.3 税額", (tax_by_number(doc), doc.total_taxes_and_charges), ({"2154": 200, "2151": 3200, "2150": 5000}, 8400))

# ---- 4. 同じ税率の税区分の混在（§6.4） -----------------------------------------------
doc = invoice([(FOOD, 1, 160, "2027-04-10", template("S08T")), (NEWS, 1, 199, "2027-04-10")], posting="2027-04-15")
check("§6.4 8% は合計から 1 回、科目へ割り振り", tax_by_number(doc), {"2153": 12, "2152": 16})

# ---- 5. 入力の誤りを止める ------------------------------------------------------------
fails("引渡し日が無い", lambda: invoice([(STD, 1, 100, None)]), "引渡し日")
fails("品目の区分が無い", lambda: invoice([(NOKIND, 1, 100, D)]), "品目の区分")
fails("仕入の税区分", lambda: invoice([(STD, 1, 100, D, template("P10"))]), "仕入の税区分")
fails("取り違え（食品に標準）", lambda: invoice([(FOOD, 1, 100, D, template("S10"))]), "と違う")
fails("経過措置を期間外に", lambda: invoice([(FOOD, 1, 100, D, template("S08T"))]), "経過措置")
fails("2019-10-01 より前", lambda: invoice([(STD, 1, 100, "2019-09-30")]), "2019-10-01")
fails("請求書全体の値引き", lambda: invoice([(STD, 1, 100, D)], discount_amount=10), "値引き")
other = frappe.get_all("Item Tax Template", filters={"company": ("!=", COMPANY)}, pluck="name")
if other:
    fails("ほかの会社の税テンプレート", lambda: invoice([(STD, 1, 100, D, other[0])]), "税区分付きのものではない")


def mixed():
    doc = frappe.get_doc(doctype="Sales Invoice", company=COMPANY, customer=CUSTOMER, posting_date=POSTING,
                         set_posting_time=1, due_date=POSTING, taxes_and_charges=tax_template(False))
    doc.append_taxes_from_master()
    doc.taxes[1].included_in_print_rate = 1
    doc.append("items", {"item_code": STD, "qty": 1, "rate": 100, "jp_delivery_date": D})
    doc.insert()


fails("内税と外税の混在", mixed, "混ぜない")


def actual_row():
    doc = frappe.get_doc(doctype="Sales Invoice", company=COMPANY, customer=CUSTOMER, posting_date=POSTING,
                         set_posting_time=1, due_date=POSTING)
    doc.append("items", {"item_code": STD, "qty": 1, "rate": 100, "jp_delivery_date": D})
    doc.append("taxes", {"charge_type": "Actual", "account_head": account("2150"), "tax_amount": 5, "description": "x"})
    doc.insert()


fails("Actual の税行", actual_row, "On Net Total")



def wrong_master():
    doc = frappe.get_doc(doctype="Sales Invoice", company=COMPANY, customer=CUSTOMER, posting_date=POSTING,
                         set_posting_time=1, due_date=POSTING, taxes_and_charges=tax_template(True))
    doc.append("items", {"item_code": STD, "qty": 1, "rate": 100, "jp_delivery_date": D})
    for row in frappe.get_doc("Sales Taxes and Charges Template", tax_template(False)).taxes:
        doc.append("taxes", {k: row.get(k) for k in ("charge_type", "account_head", "rate", "description", "included_in_print_rate")})
    doc.insert()


fails("内税のひな型に外税の税行", wrong_master, "ひな型")

fails("JPY 以外の通貨", lambda: invoice([(STD, 1, 100, D)], currency="USD", conversion_rate=150), "JPY")
row = frappe.get_doc(doctype="Sales Invoice Item", item_code=STD, qty=1, rate=100, jp_delivery_date=D,
                     mapped_additional_discount_amount=10)


def mapped_discount():
    doc = frappe.get_doc(doctype="Sales Invoice", company=COMPANY, customer=CUSTOMER, posting_date=POSTING,
                         set_posting_time=1, due_date=POSTING, taxes_and_charges=tax_template(False))
    doc.append("items", row.as_dict())
    doc.submit()


fails("受注から引き継いだ値引き（いきなり提出）", mapped_discount, "値引き")

# 品目に税テンプレートの一覧（請求書の日付で切り替わる）があっても、引渡し日で決める（§5.1）
LISTED = make_item("JP-FOOD-LISTED", "飲食料品")
listed = frappe.get_doc("Item", LISTED)
listed.append("taxes", {"item_tax_template": template("S08R")})
listed.append("taxes", {"item_tax_template": template("S01F"), "valid_from": "2027-04-01"})
listed.save()
doc = invoice([(LISTED, 1, 1000, "2027-03-31")], posting="2027-04-30", direct=True)
check("品目の一覧があっても差し替えない（いきなり提出）", (doc.items[0].item_tax_template, tax_by_number(doc)), (template("S08R"), {"2151": 80}))
doc = invoice([(LISTED, 1, 1000, "2027-03-31")], posting="2027-04-30")
check("品目の一覧があっても差し替えない（保存してから提出）", tax_by_number(doc), {"2151": 80})

# ---- 6. 税行を指定しない請求書（API）--------------------------------------------------
doc = invoice([(STD, 3, 333, D), (FOOD, 1, 99, D)], taxes=False)
check("税行なしでも税率ごとに計算", (tax_by_number(doc), doc.grand_total), ({"2150": 99, "2151": 7}, 999 + 99 + 106))
check("税行の税率は 0%", {t.rate for t in doc.taxes}, {0})

# ---- 7. 返品 ---------------------------------------------------------------------
ret = make_return_doc("Sales Invoice", FIRST.name)
ret.posting_date = "2027-04-15"  # 引下げ期間に入っても、元の税区分を引き継ぐ
ret.set_posting_time = 1
ret.insert()
ret.submit()
check("全部の返品：税区分を引き継ぐ", [d.item_tax_template for d in ret.items], [d.item_tax_template for d in FIRST.items])
check("全部の返品：税額は元と逆符号", tax_by_number(ret), {"2151": -29, "2150": -90})
check("元と返品の仮受消費税の合計は 0", {k: v + gl_tax(FIRST)[k] for k, v in gl_tax(ret).items()}, {"2151": 0, "2150": 0})
def changed_return():
    ret = make_return_doc("Sales Invoice", part.name)
    ret.items[0].item_tax_template = template("S10")  # 元は S08R の食品
    ret.posting_date, ret.set_posting_time = POSTING, 1
    ret.insert()


def moved_return():
    ret = make_return_doc("Sales Invoice", part.name)
    ret.items[0].jp_delivery_date = "2027-04-10"
    ret.posting_date, ret.set_posting_time = POSTING, 1
    ret.insert()


old = invoice([(FOOD, 1, 500, D)])
frappe.db.set_value("Item Tax Template", template("S08R"), "disabled", 1)
ret = make_return_doc("Sales Invoice", old.name)
ret.posting_date, ret.set_posting_time = POSTING, 1
ret.insert()
check("無効にした税テンプレートでも、紐づく返品は作れる", tax_by_number(ret), {"2151": -40})
frappe.db.set_value("Item Tax Template", template("S08R"), "disabled", 0)

part = invoice([(FOOD, 3, 98, D), (STD, 7, 123, D)])
fails("返品で税区分を変える", changed_return, "元の明細と同じ")
fails("返品で引渡し日を変える", moved_return, "元の明細の引渡し日")
fails("紐づかない返品で税区分なし", lambda: invoice([(STD, -1, 100, D)], is_return=1), "明示")
doc = invoice([(STD, -1, 100, D, template("S10"))], is_return=1)
check("紐づかない返品で税区分を明示", tax_by_number(doc), {"2150": -10})

ret = make_return_doc("Sales Invoice", part.name)
ret.items = [ret.items[1]]
ret.items[0].qty = -2
ret.posting_date, ret.set_posting_time = POSTING, 1
ret.insert()
check("一部の返品（標準 123円×2）", tax_by_number(ret), {"2150": -24})

# ---- 納品書から作った請求書は、納品書の日付を引き継ぐ ----------------------------------------
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice  # noqa: E402

dn = frappe.get_doc(doctype="Delivery Note", company=COMPANY, customer=CUSTOMER, posting_date="2027-04-02",
                    set_posting_time=1, currency="JPY")
dn.append("items", {"item_code": FOOD, "qty": 2, "rate": 500})
dn.insert()
dn.submit()
si = make_sales_invoice(dn.name)
si.posting_date, si.set_posting_time, si.due_date = "2027-04-30", 1, "2027-04-30"
si.taxes_and_charges = tax_template(False)
si.taxes = []
si.insert()
check("納品書の日付を引き継ぐ", str(si.items[0].jp_delivery_date), "2027-04-02")
check("納品書の日付で税率が決まる（4月の食品は 1%）", tax_by_number(si), {"2154": 10})

# ---- ほかの科目表の会社には触れない ----------------------------------------------------
std_company = frappe.get_doc(doctype="Company", company_name="確認用標準商店株式会社", abbr="KHT",
                             default_currency="JPY", country="Japan", chart_of_accounts="Standard").insert()
std = frappe.get_doc(doctype="Sales Invoice", company=std_company.name, customer=CUSTOMER, posting_date=POSTING,
                     set_posting_time=1, due_date=POSTING, currency="JPY",
                     debit_to=frappe.db.get_value("Account", {"company": std_company.name, "account_type": "Receivable"}))
std.append("items", {"item_code": STD, "qty": 1, "rate": 1000,
                     "income_account": frappe.db.get_value("Account", {"company": std_company.name, "root_type": "Income", "is_group": 0}),
                     "cost_center": std_company.cost_center})
std.insert()
check("標準の科目表の会社は引渡し日なしで保存でき、税も付けない", (std.items[0].jp_delivery_date, std.total_taxes_and_charges), (None, 0))

# ---- 8. 無作為の請求書を参照実装と照合 ----------------------------------------------------
rng = random.Random(20261223)
kinds = [(STD, "standard"), (FOOD, "food"), (NEWS, "newspaper")]
days = [date(2026, 12, 1), date(2027, 3, 31), date(2027, 4, 1), date(2027, 5, 10)]
numbers = {"S10": "2150", "S08R": "2151", "S08N": "2152", "S08T": "2153", "S01F": "2154"}
roundings = {"切り捨て": "down", "四捨五入": "half_up", "切り上げ": "up"}
for case in range(CASES):
    inclusive = rng.random() < 0.5
    label = rng.choice(list(roundings))
    frappe.db.set_value("Company", COMPANY, "jp_tax_rounding", label)
    rows, lines = [], []
    for _ in range(rng.randint(1, 8)):
        (item, kind), day = rng.choice(kinds), rng.choice(days)
        qty, rate = rng.randint(1, 5), rng.choice([rng.randint(1, 300), rng.randint(1, 200000)])
        manual = None
        if rng.random() < 0.15:
            manual = rng.choice(["SEX", "SNT", "SOUT"])
        elif kind == "food" and day >= date(2027, 4, 1) and rng.random() < 0.3:
            manual = "S08T"
        category = manual or reference.sales_category("taxable", kind, day, False)
        rows.append((item, qty, rate, day, *( [template(manual)] if manual else [])))
        lines.append({"category": category, "amount": qty * rate})
    doc = invoice(rows, inclusive=inclusive, posting="2027-05-15", submit=False)
    expected = reference.sales_tax(lines, inclusive, roundings[label])
    want = {numbers[c]: v["tax"] for c, v in expected["by_category"].items() if c in numbers and v["tax"]}
    got = tax_by_number(doc)
    if got != want or int(doc.grand_total) != expected["grand_total"]:
        raise SystemExit(f"NG 照合 {case}: {lines} {inclusive} {label}\n  ERPNext: {got} {doc.grand_total}\n  参照: {want} {expected['grand_total']}")
    if inclusive:
        nets = [int(d.net_amount) for d in doc.items]
        if nets != [line["amount"] - share["tax"] for line, share in zip(lines, expected["lines"], strict=True)]:
            raise SystemExit(f"NG 照合 {case}（内税の本体額）: {lines}\n  ERPNext: {nets}\n  参照: {expected['lines']}")
print(f"OK 無作為の請求書 {CASES} 件が参照実装と一致")
frappe.db.set_value("Company", COMPANY, "jp_tax_rounding", "切り捨て")

frappe.db.rollback()
print("すべて OK")
