# SPDX-License-Identifier: GPL-3.0-only
"""適格請求書の印刷書式の実機確認。deploy/dev/app-check.sh が check_purchase.py の後に実行する。

会社・取引先・品目はすべて架空。最後に rollback する。
印刷する税率ごとの対価と税額を、参照実装（tests/reference、仕様だけから書いたもの）の結果と照合する。
"""

import importlib.util
import os
import random
import re
from datetime import date

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from frappe.utils.pdf import get_pdf

from erpnext_japan.tax.invoice_print import qualified_invoice

_spec = importlib.util.spec_from_file_location("tax_reference", "../apps/erpnext_japan/tests/reference/tax_reference.py")
reference = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reference)

COMPANY = "確認用架空商店株式会社"
POSTING = "2026-12-15"
FORMAT = "JP Qualified Invoice"
CASES = int(os.environ.get("PRINT_CHECK_CASES", "60"))

frappe.init(site="frontend", sites_path=".")
frappe.connect()
frappe.set_user("Administrator")


def check(label, actual, expected):
    if actual != expected:
        raise SystemExit(f"NG {label}\n  実際: {actual!r}\n  期待: {expected!r}")
    print(f"OK {label}")


def template(category):
    return frappe.get_all("Item Tax Template", filters={"company": COMPANY, "jp_tax_category": category}, pluck="name")[0]


def tax_template(inclusive):
    title = "消費税・売上（内税）" if inclusive else "消費税・売上（外税）"
    return frappe.db.get_value("Sales Taxes and Charges Template", {"company": COMPANY, "title": title})


def make_item(code, kind, name=None):
    if not frappe.db.exists("Item", code):
        frappe.get_doc(
            doctype="Item", item_code=code, item_name=name or code, is_stock_item=0, stock_uom="Nos",
            item_group=frappe.db.get_value("Item Group", {"is_group": 0}), jp_item_kind=kind,
        ).insert()
    return code


def invoice(rows, inclusive=False, posting=POSTING, submit=True):
    doc = frappe.get_doc(doctype="Sales Invoice", company=COMPANY, customer=CUSTOMER, posting_date=posting,
                         set_posting_time=1, due_date=posting, currency="JPY", taxes_and_charges=tax_template(inclusive))
    for item, qty, rate, day, *rest in rows:
        row = {"item_code": item, "qty": qty, "rate": rate, "jp_delivery_date": day}
        if rest:
            row["item_tax_template"] = template(rest[0])
        doc.append("items", row)
    doc.insert()
    if submit:
        doc.submit()
    return doc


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


def html(doc):
    return frappe.get_print("Sales Invoice", doc.name, FORMAT, doc=doc)


def table(q):
    return [(row["label"], row["amount_value"], row["tax_value"]) for row in q["summary"]]


# ---- 準備 -----------------------------------------------------------------------
check("印刷書式が入っている", frappe.db.get_value("Print Format", FORMAT, ["doc_type", "standard", "module"]),
      ("Sales Invoice", "Yes", "ERPNext Japan"))
if not frappe.db.exists("Fiscal Year", "2027-2028"):
    frappe.get_doc(doctype="Fiscal Year", year="2027-2028", year_start_date="2027-04-01", year_end_date="2028-03-31").insert()
CUSTOMER = frappe.get_doc(doctype="Customer", customer_name="架空得意先（印刷）").insert().name
STD = make_item("JP-Q-STD", "標準", "事務用品")
FOOD = make_item("JP-Q-FOOD", "飲食料品", "菓子")
NEWS = make_item("JP-Q-NEWS", "新聞（定期購読）", "日刊紙")
D = "2026-12-01"

# ---- 1. 登録番号が無い会社は、適格請求書として示さない ----------------------------------------
frappe.db.set_value("Company", COMPANY, "tax_id", None)
doc = invoice([(FOOD, 3, 98, D), (FOOD, 1, 77, D), (STD, 7, 123, D), (STD, 1, 45, "2026-12-05")])
q = qualified_invoice(doc)
check("登録番号なし：適格請求書と書かない", (q["title"], q["valid"], "登録番号" in q["notice"]), ("請求書", False, True))
frappe.db.set_value("Company", COMPANY, "tax_id", "T9876543210987")
q = qualified_invoice(doc)

# ---- 2. 記載事項 ①〜⑥（§5.4、§6.1 の例） ---------------------------------------------
check("① 発行者と登録番号", (q["title"], q["valid"], q["issuer"], q["registration"]),
      ("適格請求書", True, COMPANY, "T9876543210987"))
check("② 取引年月日（明細ごと）と対象期間", ([line["date"] for line in q["lines"]], q["period"]),
      (["2026/12/01"] * 3 + ["2026/12/05"], "2026/12/01〜2026/12/05"))
check("③ 軽減税率の「※」", [line["mark"] for line in q["lines"]], ["※", "※", "", ""])
check("④⑤ 税率ごとの対価と税額（切り捨て）", table(q), [("10%対象", 906, 90), ("8%対象（軽減税率）", 371, 29)])
check("⑥ 宛名", q["customer"], "架空得意先（印刷）")
page = html(doc)
for words in ("適格請求書", "登録番号：T9876543210987", "架空得意先（印刷） 御中", "菓子※", "※は軽減税率対象",
              "10%対象", "8%対象（軽減税率）", "906円", "90円", "371円", "29円", "1,396円", "2026/12/05"):
    check(f"印刷に「{words}」", words in page, True)
# 確認用の環境には Web サーバが無く、ページが参照する外部の CSS・画像を読めない。参照を外して PDF にする
offline = re.sub(r"<link[^>]*>|<script[^>]*src=[^>]*></script>", "", page)
offline = re.sub(r"""(src|href)=["']https?://[^"']*["']""", "", offline)
pdf = get_pdf(offline)
check("PDF を作れる", pdf[:4], b"%PDF")

# ---- 3. 同じ税率の税区分の合算、1%、非課税 -------------------------------------------
doc = invoice([(FOOD, 1, 160, "2027-04-10", "S08T"), (NEWS, 1, 199, "2027-04-10"), (FOOD, 1, 40000, "2027-04-10"),
               (STD, 1, 10000, "2027-04-10"), (STD, 1, 5000, "2027-04-10", "SNT")], posting="2027-04-15")
q = qualified_invoice(doc)
check("8% は税区分をまとめて 1 行（S08T と S08N）", table(q), [("10%対象", 10000, 1000), ("8%対象（軽減税率）", 359, 28),
                                                          ("1%対象（飲食料品）", 40000, 400)])
check("新聞・経過措置・1% の食品に「※」", [line["mark"] for line in q["lines"]], ["※", "※", "※", "", ""])
check("非課税は別の行", q["others"], [{"label": "非課税", "amount": "5,000円"}])

# ---- 4. 内税 --------------------------------------------------------------------
q = qualified_invoice(invoice([(STD, 1, 60000, D), (FOOD, 1, 40000, D)], inclusive=True))
check("内税：税込の対価と税額（§6.2）", (q["basis"], table(q)), ("税込", [("10%対象", 60000, 5454), ("8%対象（軽減税率）", 40000, 2962)]))

# ---- 5. 返還インボイスと下書き -------------------------------------------------------------
orig = invoice([(FOOD, 3, 98, D), (STD, 7, 123, D)])
ret = make_return_doc("Sales Invoice", orig.name)
ret.posting_date, ret.set_posting_time = "2026-12-20", 1
ret.insert()
ret.submit()
q = qualified_invoice(ret)
check("返還インボイス：題名と元の請求書", (q["title"], q["return_against"], q["date"]), ("適格返還請求書", orig.name, "2026/12/20"))
check("返還インボイス：元の取引年月日と正の金額", ([line["date"] for line in q["lines"]], table(q)),
      (["2026/12/01", "2026/12/01"], [("10%対象", 861, 86), ("8%対象（軽減税率）", 294, 23)]))
check("印刷に「元の取引年月日」", "元の取引年月日" in html(ret), True)
cancelled = invoice([(STD, 1, 100, D)])
cancelled.cancel()
check("取消済みは適格請求書として示さない", (qualified_invoice(cancelled)["title"], qualified_invoice(cancelled)["valid"]), ("請求書（取消済み）", False))
odd = make_item("JP-Q-ODD", "標準", "A&B <株> 用品")
check("名前の記号はエスケープする", "A&amp;B &lt;株&gt; 用品" in html(invoice([(odd, 1, 100, D)])), True)
q = qualified_invoice(invoice([(STD, 1, 100, D, "SEX"), (STD, 1, 200, D, "SOUT")]))
check("免税・不課税の表示名", q["others"], [{"label": "免税（輸出等）", "amount": "100円"}, {"label": "不課税", "amount": "200円"}])
broken = invoice([(STD, 1, 1000, D)])
broken.taxes[0].tax_amount = 99  # 保存しない。税額の合計が合わない場合の表示だけを確かめる
check("税額の合計が合わなければ適格請求書と書かない", (qualified_invoice(broken)["title"], qualified_invoice(broken)["valid"]), ("請求書", False))
draft = invoice([(STD, 1, 100, D)], submit=False)
check("下書きは適格請求書として示さない", (qualified_invoice(draft)["title"], qualified_invoice(draft)["valid"]), ("請求書（下書き）", False))

# ---- 確定時の税区分（D15）：確定後にテンプレートが変わっても、印刷値は変わらない ----------------------------
from erpnext_japan.accounting import setup as japan_setup  # noqa: E402

fixed = invoice([(FOOD, 3, 98, D), (NEWS, 1, 199, D), (STD, 7, 123, D)])
check("確定時の税区分を明細に記録", [d.jp_tax_category for d in fixed.items], ["S08R", "S08N", "S10"])
before = qualified_invoice(frappe.get_doc("Sales Invoice", fixed.name))
before_html = html(frappe.get_doc("Sales Invoice", fixed.name))
T08R, T08N = template("S08R"), template("S08N")
frappe.db.set_value("Item Tax Template", T08R, "jp_tax_category", "S10")  # 税率まで変わる誤った変更
frappe.db.set_value("Item Tax Template", T08N, "jp_tax_category", "S08R")  # 同じ税率の中の変更
after = qualified_invoice(frappe.get_doc("Sales Invoice", fixed.name))
check("テンプレートを変えても印刷値は同じ", (after["summary"], [l["mark"] for l in after["lines"]], after["valid"]),
      (before["summary"], [l["mark"] for l in before["lines"]], True))
check("テンプレートを変えても印刷の HTML は同じ", html(frappe.get_doc("Sales Invoice", fixed.name)) == before_html, True)
ret = make_return_doc("Sales Invoice", fixed.name)
ret.posting_date, ret.set_posting_time = "2026-12-20", 1
ret.insert()
check("変更の後の返品は元の税区分を引き継ぐ", [d.jp_tax_category for d in ret.items], ["S08R", "S08N", "S10"])
check("変更の後の返品の税額は元の区分で計算", sorted((t.account_head.split(" - ")[0], int(t.tax_amount)) for t in ret.taxes if t.tax_amount),
      [("2150", -86), ("2151", -23), ("2152", -16)])  # 8%：493×8%=39.44→39 を 23.52・15.92 から割り振る
frappe.db.set_value("Item Tax Template", T08R, "jp_tax_category", "S08R")
frappe.db.set_value("Item Tax Template", T08N, "jp_tax_category", "S08N")
check("テンプレートを元に戻した", (template("S08R").startswith("S08R"), template("S08N").startswith("S08N")), (True, True))



def other_template_return(target):
    ret = make_return_doc("Sales Invoice", fixed.name)
    ret.posting_date, ret.set_posting_time = "2026-12-20", 1
    ret.items[0].item_tax_template = target  # 元は S08R の食品
    ret.insert()
    return ret


fails("返品で別のテンプレートに変えて区分が違う", lambda: other_template_return(template("S10")), "元の明細と同じ")
frappe.db.savepoint("same_category")
twin = frappe.copy_doc(frappe.get_doc("Item Tax Template", template("S08R")))
twin.title = "S08R 複製（確認用）"
twin.insert()
check("返品で別のテンプレートでも区分が同じなら通す", [d.jp_tax_category for d in other_template_return(twin.name).items][0], "S08R")
frappe.db.rollback(save_point="same_category")

draft = invoice([(FOOD, 1, 1000, D)], submit=False)
T08 = template("S08R")
frappe.db.set_value("Item Tax Template", T08, "jp_tax_category", "S10")
q = qualified_invoice(frappe.get_doc("Sales Invoice", draft.name))
check("下書きの印刷は最後に保存した記録を使う", (table(q), q["lines"][0]["mark"]), ([("8%対象（軽減税率）", 1000, 80)], "※"))
frappe.db.set_value("Item Tax Template", T08, "jp_tax_category", "S08R")

gone = invoice([(FOOD, 1, 100, D)])
gone.cancel()
frappe.db.sql("update `tabSales Invoice Item` set jp_tax_category = null where parent = %s", gone.name)
japan_setup.record_existing_tax_categories()
check("取消済みの記録の無い明細も埋める", frappe.db.get_value("Sales Invoice Item", {"parent": gone.name}, "jp_tax_category"), "S08R")

# 記録の項目より前に確定した請求書（記録が空）は、移行のときに一度だけ今のテンプレートから埋める
old = invoice([(FOOD, 1, 100, D), (STD, 1, 100, D)])
frappe.db.sql("update `tabSales Invoice Item` set jp_tax_category = null where parent = %s", old.name)
japan_setup.record_existing_tax_categories()
check("記録の無い確定済みの明細を埋める", frappe.get_all("Sales Invoice Item", filters={"parent": old.name},
      pluck="jp_tax_category", order_by="idx"), ["S08R", "S10"])

# ---- 6. 無作為の請求書：印刷する税率ごとの値を参照実装と照合 ----------------------------------------
rng = random.Random(20261225)
items = {"standard": STD, "food": FOOD, "newspaper": NEWS}
days = [date(2026, 12, 1), date(2027, 3, 31), date(2027, 4, 1)]
labels = {10: "10%対象", 8: "8%対象（軽減税率）", 1: "1%対象（飲食料品）"}
printed = []
for case in range(CASES):
    inclusive = rng.random() < 0.5
    rows, lines = [], []
    for _ in range(rng.randint(1, 7)):
        kind, day = rng.choice(list(items)), rng.choice(days)
        qty, rate = rng.randint(1, 5), rng.choice([rng.randint(1, 300), rng.randint(1, 100000)])
        manual = rng.choice(["SNT", "SOUT", "SEX"]) if rng.random() < 0.15 else None
        category = manual or reference.sales_category("taxable", kind, day, False)
        rows.append((items[kind], qty, rate, day, *([manual] if manual else [])))
        lines.append({"category": category, "amount": qty * rate})
    doc = invoice(rows, inclusive=inclusive, posting="2027-04-15")
    expected = reference.sales_tax(lines, inclusive, "down")
    want = [(labels[rate], v["amount"], v["tax"]) for rate, v in sorted(expected["by_rate"].items(), reverse=True)]
    q = qualified_invoice(doc)
    got = table(q)
    others = {"SEX": "免税（輸出等）", "SNT": "非課税", "SOUT": "不課税"}
    want_others = sorted((others[c], f"{v['amount']:,}円") for c, v in expected["by_category"].items() if c in others)
    if sorted((row["label"], row["amount"]) for row in q["others"]) != want_others:
        raise SystemExit(f"NG 照合 {case}（免税・非課税・不課税）: {lines}\n  印刷: {q['others']}\n  参照: {want_others}")
    if got != want:
        raise SystemExit(f"NG 照合 {case}: {lines} {inclusive}\n  印刷: {got}\n  参照: {want}")
    printed.append((doc.name, got, sorted((row["label"], row["amount"]) for row in q["others"]),
                    [line["mark"] for line in q["lines"]]))
print(f"OK 無作為の請求書 {CASES} 件の印刷する税率ごとの値が参照実装と一致")
# 確定後にテンプレートの区分を入れ替えても、どの請求書の印刷値も変わらない（D15 の受け入れ条件）
names = {c: template(c) for c in ("S10", "S08R", "S08N", "S01F", "SNT")}
for source, target in (("S10", "S08R"), ("S08R", "S01F"), ("S08N", "S10"), ("S01F", "SNT"), ("SNT", "S10")):
    frappe.db.set_value("Item Tax Template", names[source], "jp_tax_category", target)
for name, got, others, marks in printed:
    q = qualified_invoice(frappe.get_doc("Sales Invoice", name))
    now = (table(q), sorted((row["label"], row["amount"]) for row in q["others"]), [line["mark"] for line in q["lines"]])
    if now != (got, others, marks) or not q["valid"]:
        raise SystemExit(f"NG テンプレートの変更で印刷値が変わった {name}\n  前: {(got, others, marks)}\n  後: {now} {q['valid']}")
print(f"OK テンプレートの区分を入れ替えても、{len(printed)} 件の印刷値は変わらない")

frappe.db.rollback()
print("すべて OK")
