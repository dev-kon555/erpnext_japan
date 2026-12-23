# SPDX-License-Identifier: GPL-3.0-only
"""仕入請求書の消費税の実機確認。deploy/dev/app-check.sh が check_sales.py の後に実行する。

会社・取引先・品目はすべて架空。最後に rollback する。
無作為の請求書を ERPNext で計算し、参照実装（tests/reference、仕様だけから書いたもの）の結果と照合する。
"""

import importlib.util
import os
import random
from datetime import date

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc

_spec = importlib.util.spec_from_file_location("tax_reference", "../apps/erpnext_japan/tests/reference/tax_reference.py")
reference = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reference)

COMPANY = "確認用架空商店株式会社"
POSTING = "2026-12-15"
CASES = int(os.environ.get("PURCHASE_CHECK_CASES", "60"))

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
        if words not in str(error):
            raise SystemExit(f"NG {label}：別の理由で失敗した\n  {error}") from None
        print(f"OK {label}")
        return
    raise SystemExit(f"NG {label}：失敗しなかった")


def template(category):
    return frappe.get_all("Item Tax Template", filters={"company": COMPANY, "jp_tax_category": category}, pluck="name")[0]


def tax_template(inclusive):
    title = "消費税・仕入（内税）" if inclusive else "消費税・仕入（外税）"
    return frappe.db.get_value("Purchase Taxes and Charges Template", {"company": COMPANY, "title": title})


def make_item(code, kind):
    if not frappe.db.exists("Item", code):
        frappe.get_doc(
            doctype="Item", item_code=code, item_name=code, is_stock_item=0, stock_uom="Nos",
            item_group=frappe.db.get_value("Item Group", {"is_group": 0}), jp_item_kind=kind,
        ).insert()
    return code


def supplier(name, registration=None, overseas=0):
    return frappe.get_doc(doctype="Supplier", supplier_name=name, tax_id=registration, jp_overseas=overseas).insert().name


SEQ = iter(range(1, 10**6))


def invoice(party, rows, inclusive=True, stated=None, posting=POSTING, submit=True, taxes=True, direct=False, **values):
    doc = frappe.get_doc(
        doctype="Purchase Invoice", company=COMPANY, supplier=party, posting_date=posting, set_posting_time=1,
        bill_no=f"架空-{next(SEQ)}", bill_date=posting, due_date=posting, **{"currency": "JPY", **values},
    )
    if taxes:
        doc.taxes_and_charges = tax_template(inclusive)
    for item, qty, rate, day, *rest in rows:
        row = {"item_code": item, "qty": qty, "rate": rate, "jp_purchase_date": day}
        if rest and rest[0]:
            row["item_tax_template"] = template(rest[0])
        if len(rest) > 1 and rest[1]:
            row["jp_credit"] = rest[1]
        doc.append("items", row)
    for rate, tax in (stated or {}).items():
        doc.append("jp_stated_taxes", {"rate": str(rate), "tax": tax})
    if direct:
        doc.submit()
        return doc
    doc.insert()
    if submit:
        doc.submit()
    return doc


def tax_by_number(doc):
    result = {}
    for tax in doc.taxes:
        if tax.tax_amount:
            number = frappe.db.get_value("Account", tax.account_head, "account_number")
            result[number] = result.get(number, 0) + int(tax.tax_amount)
    return result


def gl_tax(doc):
    result = {}
    for row in frappe.get_all("GL Entry", filters={"voucher_no": doc.name, "is_cancelled": 0}, fields=["account", "debit", "credit"]):
        number = frappe.db.get_value("Account", row.account, "account_number")
        amount = int(row.debit - row.credit)
        if number and number.startswith("117") and amount:
            result[number] = result.get(number, 0) + amount
    return result


# ---- 準備 -----------------------------------------------------------------------
check("仕入請求書の制御クラス", type(frappe.new_doc("Purchase Invoice")).__name__, "JapanPurchaseInvoice")
for doctype, field in (("Supplier", "jp_overseas"), ("Purchase Invoice Item", "jp_purchase_date"),
                       ("Purchase Invoice Item", "jp_credit"), ("Purchase Invoice", "jp_stated_taxes")):
    check(f"独自項目 {doctype}.{field}", bool(frappe.get_meta(doctype).get_field(field)), True)
if not frappe.db.exists("Fiscal Year", "2027-2028"):
    frappe.get_doc(doctype="Fiscal Year", year="2027-2028", year_start_date="2027-04-01", year_end_date="2028-03-31").insert()
REG = supplier("架空適格商事", "T1234567890123")
UNREG = supplier("架空免税個人")
ABROAD = supplier("Fictional Overseas Ltd", overseas=1)
STD, FOOD, NEWS = make_item("JP-P-STD", "標準"), make_item("JP-P-FOOD", "飲食料品"), make_item("JP-P-NEWS", "新聞（定期購読）")
D = "2026-12-01"

# ---- 1. 適格：記載された税額を使う ----------------------------------------------------
doc = invoice(REG, [(STD, 1, 1000, D), (FOOD, 1, 1080, D)], stated={10: 90, 8: 80})
check("既定の控除区分は「適格」", [d.jp_credit for d in doc.items], ["適格", "適格"])
check("税区分を自動で設定", [d.item_tax_template for d in doc.items], [template("P10"), template("P08R")])
check("記載された税額を仮払消費税にする", tax_by_number(doc), {"1170": 90, "1171": 80})
check("本体は税込額 − 仮払消費税", [d.net_amount for d in doc.items], [910, 1000])
check("仕訳の仮払消費税", gl_tax(doc), {"1170": 90, "1171": 80})
doc = invoice(REG, [(STD, 1, 1100, D)])
check("記載の無い簡易インボイスは計算して切り捨て", tax_by_number(doc), {"1170": 100})
doc = invoice(REG, [(STD, 1, 1000, D)], inclusive=False, stated={10: 100})
check("税抜の適格請求書", (tax_by_number(doc), doc.grand_total), ({"1170": 100}, 1100))
fails("税抜で記載税額なし（D10）", lambda: invoice(REG, [(STD, 1, 1000, D)], inclusive=False), "計算できない")
fails("税抜で経過措置（D10）", lambda: invoice(UNREG, [(STD, 1, 1000, D)], inclusive=False, stated={10: 100}), "計算できない")

# ---- 2. 経過措置（§6.5）：割合の分だけを仮払消費税、残りは本体 --------------------------------
doc = invoice(UNREG, [(STD, 1, 110000, D)])
check("既定の控除区分は「経過措置」", doc.items[0].jp_credit, "経過措置")
check("§6.5 2026-12 の経費 70%", (tax_by_number(doc), doc.items[0].net_amount, doc.grand_total), ({"1175": 7000}, 103000, 110000))
check("摘要に「70%控除対象」", doc.items[0].jp_credit_note, "70%控除対象")
doc = invoice(UNREG, [(FOOD, 1, 10100, "2027-05-10")], posting="2027-05-15")
check("§6.5 2027-05 の食品 1% の 70%", (tax_by_number(doc), doc.items[0].net_amount), ({"1177": 70}, 10030))
doc = invoice(UNREG, [(STD, 1, 110000, "2026-09-30")])
check("割合は仕入日で決まる（2026-09-30 は 80%）", (tax_by_number(doc), doc.items[0].jp_credit_note), ({"1175": 8000}, "80%控除対象"))

# ---- 3. 帳簿のみ・控除不可 --------------------------------------------------------------
doc = invoice(UNREG, [(STD, 1, 1100, D, None, "帳簿のみ")])
check("帳簿のみは全額", tax_by_number(doc), {"1170": 100})
doc = invoice(UNREG, [(STD, 1, 1100, D, None, "控除不可")])
check("控除不可は 0円で全額を本体へ", (tax_by_number(doc), doc.items[0].net_amount), ({}, 1100))

# ---- 4. 売り手の税率と警告 --------------------------------------------------------------
frappe.message_log = []
doc = invoice(REG, [(FOOD, 1, 1080, "2027-05-10", "P08R")], posting="2027-05-15", stated={8: 80})
check("売り手の 8% を優先して受け付ける", tax_by_number(doc), {"1171": 80})
check("仕入日の税率（1%）と違うと警告", any("売り手の税率" in str(m) for m in frappe.message_log), True)
frappe.message_log = []
doc = invoice(REG, [(STD, 1, 11000, D)], stated={10: 1003})
check("記載税額と計算値の差が 1円を超えたら警告", (tax_by_number(doc), any("1円を超えて" in str(m) for m in frappe.message_log)), ({"1170": 1003}, True))

# ---- 5. 入力の誤りを止める ------------------------------------------------------------
fails("仕入日が無い", lambda: invoice(REG, [(STD, 1, 100, None)]), "仕入日")
fails("品目と合わない税区分", lambda: invoice(REG, [(STD, 1, 100, D, "P08R")]), "組合せ")
fails("売上の税区分", lambda: invoice(REG, [(STD, 1, 100, D, "S10")]), "売上の税区分")
fails("輸入消費税（PIMP）", lambda: invoice(REG, [(STD, 1, 100, D, "PIMP")]), "PIMP")
fails("非課税に控除区分", lambda: invoice(REG, [(STD, 1, 100, D, "PNT", "適格")]), "控除区分は付けない")
fails("国外の仕入先で控除区分なし", lambda: invoice(ABROAD, [(STD, 1, 100, D)]), "国外")
fails("2023-10-01 より前の経過措置", lambda: invoice(UNREG, [(STD, 1, 100, "2023-09-30")]), "2023-10-01")


def duplicated_rate():
    doc = frappe.get_doc(doctype="Purchase Invoice", company=COMPANY, supplier=REG, posting_date=POSTING,
                         set_posting_time=1, bill_no="架空-重複", due_date=POSTING, taxes_and_charges=tax_template(True))
    doc.append("items", {"item_code": STD, "qty": 1, "rate": 1100, "jp_purchase_date": D})
    doc.append("jp_stated_taxes", {"rate": "10", "tax": 100})
    doc.append("jp_stated_taxes", {"rate": "10", "tax": 100})
    doc.insert()


fails("記載税額の税率が重複", duplicated_rate, "2 行")
doc = invoice(ABROAD, [(STD, 1, 5000, D, "PRC")])
check("特定課税仕入れ（PRC）は税なし", (tax_by_number(doc), doc.grand_total), ({}, 5000))
fails("請求書全体の値引き", lambda: invoice(REG, [(STD, 1, 1100, D)], discount_amount=10), "値引き")

# 品目に税テンプレートの一覧（請求書の日付で切り替わる）があっても差し替えない。保存せずに提出する経路
LISTED = make_item("JP-P-FOOD-LISTED", "飲食料品")
listed = frappe.get_doc("Item", LISTED)
listed.append("taxes", {"item_tax_template": template("P08R")})
listed.append("taxes", {"item_tax_template": template("P01F"), "valid_from": "2027-04-01"})
listed.save()
doc = invoice(REG, [(LISTED, 1, 1080, "2027-03-31")], posting="2027-04-30", stated={8: 80}, direct=True)
check("品目の一覧があっても差し替えない（いきなり提出）", (doc.items[0].item_tax_template, tax_by_number(doc)), (template("P08R"), {"1171": 80}))


def mapped_discount():
    doc = frappe.get_doc(doctype="Purchase Invoice", company=COMPANY, supplier=REG, posting_date=POSTING,
                         set_posting_time=1, bill_no="架空-値引", due_date=POSTING, taxes_and_charges=tax_template(True))
    doc.append("items", {"item_code": STD, "qty": 1, "rate": 1100, "jp_purchase_date": D, "mapped_additional_discount_amount": 10})
    doc.submit()


fails("発注から引き継いだ値引き（いきなり提出）", mapped_discount, "値引き")
fails("JPY 以外の通貨", lambda: invoice(REG, [(STD, 1, 100, D)], currency="USD", conversion_rate=150), "JPY")

# 受領書から作った請求書は、受領書の日付を引き継ぐ
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice  # noqa: E402

stock_item = frappe.get_doc(doctype="Item", item_code="JP-P-STOCK", item_name="JP-P-STOCK", is_stock_item=1, stock_uom="Nos",
                            item_group=frappe.db.get_value("Item Group", {"is_group": 0}), jp_item_kind="飲食料品").insert().name
pr = frappe.get_doc(doctype="Purchase Receipt", company=COMPANY, supplier=REG, posting_date="2026-12-10", set_posting_time=1,
                    currency="JPY")
pr.append("items", {"item_code": stock_item, "qty": 2, "rate": 505,
                    "warehouse": frappe.db.get_value("Warehouse", {"company": COMPANY, "is_group": 0})})
pr.insert()
pr.submit()
pi = make_purchase_invoice(pr.name)
pi.posting_date, pi.set_posting_time, pi.due_date, pi.bill_no = "2026-12-20", 1, "2026-12-20", "架空-受領"
pi.taxes_and_charges, pi.taxes = tax_template(True), []
pi.insert()
check("受領書の日付を引き継ぐ", str(pi.items[0].jp_purchase_date), "2026-12-10")
check("受領書から作った請求書の税額（食品 8%、1,010×8/108）", tax_by_number(pi), {"1171": 74})


def receipt_invoice(party):
    pr = frappe.get_doc(doctype="Purchase Receipt", company=COMPANY, supplier=party, posting_date="2026-12-10",
                        set_posting_time=1, currency="JPY")
    pr.append("items", {"item_code": stock_item, "qty": 1, "rate": 1010,
                        "warehouse": frappe.db.get_value("Warehouse", {"company": COMPANY, "is_group": 0})})
    pr.insert()
    pr.submit()
    pi = make_purchase_invoice(pr.name)
    pi.posting_date, pi.set_posting_time, pi.due_date, pi.bill_no = "2026-12-20", 1, "2026-12-20", f"架空-受領-{next(SEQ)}"
    pi.taxes_and_charges, pi.taxes = tax_template(True), []
    pi.insert()
    return pi


fails("受領書からの在庫品で控除できない分がある（経過措置）", lambda: receipt_invoice(UNREG), "取得価額")
frappe.db.set_single_value("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate", 1)
pi = receipt_invoice(UNREG)
pi.submit()
check("購買設定を有効にすれば受け付ける", tax_by_number(pi), {"1176": 52})
pr_name = pi.items[0].purchase_receipt
check("受領書の明細に請求書との差額", int(frappe.db.get_value("Purchase Receipt Item", pi.items[0].pr_detail,
                                                       "amount_difference_with_purchase_invoice")), -52)
# 評価額の付け直しは ERPNext の裏の処理（Repost Item Valuation）で行う。確認ではその場で実行する。
# repost_entries はここまでの変更を commit する（一時的なサイトなので問題ない。同じサイトで再実行はできない）
from erpnext.stock.doctype.repost_item_valuation.repost_item_valuation import repost_entries  # noqa: E402

repost_entries()
value = frappe.db.sql("select sum(stock_value_difference) from `tabStock Ledger Entry` where voucher_no=%s and is_cancelled=0", pr_name)[0][0]
check("控除できない分が在庫の評価額に入る（1,010 − 52）", int(value), 958)
# この科目表の会社は継続記録法を使わない（期末の棚卸高で売上原価を出す）。請求書の仕入高に本体額が入る
expense = frappe.db.sql("select sum(debit - credit) from `tabGL Entry` where voucher_no=%s and account=%s and is_cancelled=0",
                        (pi.name, pi.items[0].expense_account))[0][0]
check("仕入高は本体額（控除できない分を含む）", int(expense), 958)
frappe.db.set_single_value("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate", 0)


def invoice_first():
    # 受領書の無い在庫品を、在庫を更新しない請求書で先に計上する経路
    doc = frappe.get_doc(doctype="Purchase Invoice", company=COMPANY, supplier=UNREG, posting_date=POSTING,
                         set_posting_time=1, bill_no=f"架空-先請求-{next(SEQ)}", due_date=POSTING, taxes_and_charges=tax_template(True))
    doc.append("items", {"item_code": stock_item, "qty": 1, "rate": 1010, "jp_purchase_date": D})
    doc.insert()


fails("受領書より先の請求書の在庫品で控除できない分がある", invoice_first, "取得価額")
fails("合計 0円の税率に記載税額", lambda: invoice(REG, [(STD, 1, 1100, D), (STD, 1, -1100, D)], stated={10: 5}), "0円")
fails("税抜で経過措置なら内税のひな型を案内", lambda: invoice(UNREG, [(STD, 1, 1000, D)], inclusive=False), "内税")

# ---- 6. 返品 ---------------------------------------------------------------------
orig = invoice(UNREG, [(STD, 1, 110000, D), (FOOD, 1, 10800, D)])
ret = make_return_doc("Purchase Invoice", orig.name)
ret.posting_date, ret.set_posting_time, ret.bill_no = "2027-04-15", 1, "架空-返品"
ret.insert()
ret.submit()
check("返品：税区分・控除区分を引き継ぐ", [(d.item_tax_template, d.jp_credit) for d in ret.items],
      [(d.item_tax_template, d.jp_credit) for d in orig.items])
check("返品：元と逆符号", tax_by_number(ret), {k: -v for k, v in tax_by_number(orig).items()})

# 適格で記載税額のある請求書の返品：記載税額は写さない（正の値のまま使うと仮払消費税が逆符号になる）
reg_orig = invoice(REG, [(STD, 1, 1000, D), (FOOD, 1, 1080, D)], stated={10: 90, 8: 80})


def reg_return(stated=None):
    ret = make_return_doc("Purchase Invoice", reg_orig.name)
    ret.posting_date, ret.set_posting_time, ret.bill_no = POSTING, 1, f"架空-返品-{next(SEQ)}"
    for rate, tax in (stated or {}).items():
        ret.append("jp_stated_taxes", {"rate": str(rate), "tax": tax})
    ret.insert()
    return ret


ret = reg_return()
check("返品に記載税額は写らない", len(ret.jp_stated_taxes), 0)
check("記載税額の無い返品は計算した税額（負）", tax_by_number(ret), {"1170": -90, "1171": -80})
fails("返品の記載税額が正（符号が逆）", lambda: reg_return({10: 90}), "符号")
ret = reg_return({10: -91, 8: -80})
check("返品の記載税額（負）を使う", tax_by_number(ret), {"1170": -91, "1171": -80})
fails("通常の請求書で記載税額が負（符号が逆）", lambda: invoice(REG, [(STD, 1, 1100, D)], stated={10: -100}), "符号")

# 確定時の税区分（D15）：確定後にテンプレートが変わっても、返品は元の記録で計算する
orig3 = invoice(UNREG, [(STD, 1, 110000, D), (FOOD, 1, 10800, D)])
check("仕入の明細に確定時の税区分を記録", [d.jp_tax_category for d in orig3.items], ["P10", "P08R"])
P08R = template("P08R")
frappe.db.set_value("Item Tax Template", P08R, "jp_tax_category", "P10")
ret2 = make_return_doc("Purchase Invoice", orig3.name)
ret2.posting_date, ret2.set_posting_time, ret2.bill_no = POSTING, 1, "架空-返品-記録"
ret2.insert()
check("変更の後の仕入の返品は元の区分を引き継ぐ", [d.jp_tax_category for d in ret2.items], ["P10", "P08R"])
check("変更の後の仕入の返品の税額は元の区分で計算（8% 経過措置 1176）", tax_by_number(ret2), {"1175": -7000, "1176": -560})
frappe.db.set_value("Item Tax Template", P08R, "jp_tax_category", "P08R")
# 課税→非課税等への変更：返品は元の課税の区分で計算し、控除した税額を戻す（#37 のレビューの指摘）
orig4 = invoice(UNREG, [(STD, 1, 110000, D)])
P10 = template("P10")
frappe.db.set_value("Item Tax Template", P10, "jp_tax_category", "PNT")
ret3 = make_return_doc("Purchase Invoice", orig4.name)
ret3.posting_date, ret3.set_posting_time, ret3.bill_no = POSTING, 1, "架空-返品-非課税へ"
ret3.insert()
check("テンプレートを非課税に変えても返品は元の課税の区分で控除を戻す", ([d.jp_tax_category for d in ret3.items], tax_by_number(ret3)),
      (["P10"], {"1175": -7000}))
frappe.db.set_value("Item Tax Template", P10, "jp_tax_category", "P10")
# 非課税等→課税への変更：返品は元の非課税等の区分のまま（税 0円）
orig5 = invoice(UNREG, [(STD, 1, 5000, D, "PNT")])
PNT = template("PNT")
frappe.db.set_value("Item Tax Template", PNT, "jp_tax_category", "P10")
ret4 = make_return_doc("Purchase Invoice", orig5.name)
ret4.posting_date, ret4.set_posting_time, ret4.bill_no = POSTING, 1, "架空-返品-課税へ"
ret4.insert()
check("テンプレートを課税に変えても返品は元の非課税の区分のまま", ([d.jp_tax_category for d in ret4.items], tax_by_number(ret4)), (["PNT"], {}))
frappe.db.set_value("Item Tax Template", PNT, "jp_tax_category", "PNT")


def changed_return():
    ret = make_return_doc("Purchase Invoice", orig2.name)
    ret.items[0].jp_credit = "適格"
    ret.bill_no = "架空-返品2"
    ret.insert()


orig2 = invoice(UNREG, [(STD, 1, 1100, D)])
fails("返品で控除区分を変える", changed_return, "元の明細と同じ")

# ---- 7. ほかの科目表の会社には触れない ----------------------------------------------------
std_company = frappe.get_doc(doctype="Company", company_name="確認用標準仕入株式会社", abbr="KHP",
                             default_currency="JPY", country="Japan", chart_of_accounts="Standard").insert()
std = frappe.get_doc(doctype="Purchase Invoice", company=std_company.name, supplier=REG, posting_date=POSTING,
                     set_posting_time=1, due_date=POSTING, currency="JPY",
                     credit_to=frappe.db.get_value("Account", {"company": std_company.name, "account_type": "Payable"}))
std.append("items", {"item_code": STD, "qty": 1, "rate": 1000, "cost_center": std_company.cost_center,
                     "expense_account": frappe.db.get_value("Account", {"company": std_company.name, "root_type": "Expense", "is_group": 0})})
std.insert()
check("標準の科目表の会社は仕入日なしで保存でき、税も付けない", (std.items[0].jp_purchase_date, std.total_taxes_and_charges), (None, 0))

# ---- 8. 無作為の請求書を参照実装と照合 ----------------------------------------------------
rng = random.Random(20261224)
items = {"standard": STD, "food": FOOD, "newspaper": NEWS}
days = [date(2026, 9, 30), date(2026, 12, 1), date(2027, 4, 1), date(2027, 5, 10)]
parties = {"invoice": REG, "transitional": UNREG}
RATES = {"P10": 10, "P08R": 8, "P08N": 8, "P01F": 1}
compared = 0
for case in range(CASES):
    inclusive = rng.random() < 0.7
    credit_default = "invoice" if not inclusive else rng.choice(["invoice", "transitional"])
    party = parties[credit_default]
    rows, lines = [], []
    for _ in range(rng.randint(1, 6)):
        kind, day = rng.choice(list(items)), rng.choice(days)
        rate = reference.expected_purchase_rate(kind, day)
        if kind == "food" and rng.random() < 0.2:
            rate = 8 if rate == 1 else rate  # 売り手が 8% のまま（問1-4）
        category = reference.purchase_category(kind, rate)
        credit = credit_default
        untaxed = None
        if inclusive and rng.random() < 0.2:
            credit = rng.choice(["books", "none", "transitional", "invoice"])
        if rng.random() < 0.1:
            untaxed = rng.choice(["PNT", "POUT"])
        qty, price = rng.randint(1, 4), rng.choice([rng.randint(1, 500), rng.randint(1, 300000)])
        labels = {"invoice": "適格", "transitional": "経過措置", "books": "帳簿のみ", "none": "控除不可"}
        if untaxed:
            rows.append((items[kind], qty, price, day, untaxed))
            lines.append({"category": untaxed, "amount": qty * price})
        else:
            rows.append((items[kind], qty, price, day, category, labels[credit]))
            lines.append({"category": category, "amount": qty * price, "credit": credit, "purchase_date": day})
    stated = None
    invoice_rates = sorted({RATES[line["category"]] for line in lines if line.get("credit") == "invoice"})
    if invoice_rates and (not inclusive or rng.random() < 0.5):
        base = {r: sum(line["amount"] for line in lines if line.get("credit") == "invoice" and RATES[line["category"]] == r)
                for r in invoice_rates}
        # 記載税額は計算値から ±1円ずらす。金額が正なのに負の税額を書いた請求書は無いので 0 で止める
        stated = {r: max(0, (amount * r // (100 + r) if inclusive else amount * r // 100) + rng.choice([0, 0, 1, -1]))
                  for r, amount in base.items()}
    if not inclusive and (not stated or any(line.get("credit") not in (None, "invoice") for line in lines)):
        continue
    try:
        expected = reference.purchase_tax(lines, inclusive, stated)
    except ValueError:
        continue
    compared += 1
    doc = invoice(party, rows, inclusive=inclusive, stated=stated, posting="2027-05-15", submit=False)
    want = {}
    for line, share in zip(lines, expected["lines"], strict=True):
        if line.get("credit") and share["tax"]:
            number = reference.tax_account(line["category"], line["credit"])
            want[number] = want.get(number, 0) + share["tax"]
    want = {k: v for k, v in want.items() if v}
    got = tax_by_number(doc)
    nets = [int(d.net_amount) for d in doc.items]
    if got != want or int(doc.grand_total) != expected["grand_total"] or (inclusive and nets != [s["cost"] for s in expected["lines"]]):
        raise SystemExit(f"NG 照合 {case}: {lines} {inclusive} {stated}\n  ERPNext: {got} {doc.grand_total} {nets}\n"
                         f"  参照: {want} {expected['grand_total']} {[s['cost'] for s in expected['lines']]}")
check("照合した件数が十分", compared >= CASES // 2, True)
print(f"OK 無作為の仕入請求書 {compared} 件が参照実装と一致")

# ---- 9. 確定後にテンプレートの区分を変えても、確定済みの仕入請求書の税額と記録は変わらず、返品は元の区分で戻す（D15） ----
rng = random.Random(20261227)
submitted = []
for case in range(CASES):
    rows = []
    for _ in range(rng.randint(1, 4)):
        kind, day = rng.choice(list(items)), rng.choice(days)
        category = reference.purchase_category(kind, reference.expected_purchase_rate(kind, day))
        rows.append((items[kind], rng.randint(1, 3), rng.choice([rng.randint(1, 500), rng.randint(1, 200000)]), day, category,
                     rng.choice(["適格", "経過措置", "帳簿のみ", "控除不可"])))
    doc = invoice(rng.choice([REG, UNREG]), rows, posting="2027-05-15")
    submitted.append((doc.name, tax_by_number(doc), [int(d.net_amount) for d in doc.items], [d.jp_tax_category for d in doc.items]))
swap = {c: template(c) for c in ("P10", "P08R", "P08N", "P01F")}
for source, target in (("P10", "PNT"), ("P08R", "P10"), ("P08N", "P01F"), ("P01F", "P08R")):
    frappe.db.set_value("Item Tax Template", swap[source], "jp_tax_category", target)
for index, (name, taxes, nets, recorded) in enumerate(submitted):
    doc = frappe.get_doc("Purchase Invoice", name)
    now = (tax_by_number(doc), [int(d.net_amount) for d in doc.items], [d.jp_tax_category for d in doc.items])
    if now != (taxes, nets, recorded):
        raise SystemExit(f"NG テンプレートの変更で確定済みの仕入請求書が変わった {name}\n  前: {(taxes, nets, recorded)}\n  後: {now}")
    if index < 60:  # 返品は元の確定時の区分で計算し、元の税額をちょうど戻す
        ret = make_return_doc("Purchase Invoice", name)
        ret.posting_date, ret.set_posting_time, ret.bill_no = "2027-05-20", 1, f"架空-返品-{next(SEQ)}"
        ret.insert()
        if tax_by_number(ret) != {k: -v for k, v in taxes.items()} or [d.jp_tax_category for d in ret.items] != recorded:
            raise SystemExit(f"NG テンプレートの変更の後の返品 {name}\n  元: {taxes} {recorded}\n  返品: {tax_by_number(ret)} {[d.jp_tax_category for d in ret.items]}")
for source in swap:
    frappe.db.set_value("Item Tax Template", swap[source], "jp_tax_category", source)
print(f"OK テンプレートの区分を入れ替えても、確定済みの仕入請求書 {len(submitted)} 件の税額・本体額・記録は変わらず、"
      f"返品 {min(60, len(submitted))} 件は元の区分で税額をちょうど戻す")

frappe.db.rollback()
print("すべて OK")
