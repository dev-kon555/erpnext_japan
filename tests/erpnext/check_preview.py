# SPDX-License-Identifier: GPL-3.0-only
"""画面の印刷プレビューの実機確認。deploy/dev/app-check.sh が check_print.py の後に実行する。

利用者がブラウザで開くのと同じ経路（Web サーバの /printview と、PDF のボタンの download_pdf）で印刷を取り出し、
税率ごとの対価・税額、「※」が、印刷書式に渡す値（qualified_invoice）と一致するかを確かめる。
Web サーバ（別のプロセス）から見えるよう、作った請求書は commit する（一時的なサイトなので問題ない）。
会社・取引先・品目はすべて架空。
"""

import io
import os
import random
import re
import unicodedata
from datetime import date

import frappe
import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

from erpnext_japan.tax.invoice_print import qualified_invoice

COMPANY = "確認用架空商店株式会社"
FORMAT = "JP Qualified Invoice"
BASE = "http://frontend:8080"
CASES = int(os.environ.get("PREVIEW_CHECK_CASES", "60"))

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


def make_item(code, kind, name):
    if not frappe.db.exists("Item", code):
        frappe.get_doc(doctype="Item", item_code=code, item_name=name, is_stock_item=0, stock_uom="Nos",
                       item_group=frappe.db.get_value("Item Group", {"is_group": 0}), jp_item_kind=kind).insert()
    return code


def invoice(rows, inclusive=False, posting="2027-04-15"):
    doc = frappe.get_doc(doctype="Sales Invoice", company=COMPANY, customer=CUSTOMER, posting_date=posting,
                         set_posting_time=1, due_date=posting, currency="JPY", taxes_and_charges=tax_template(inclusive))
    for item, qty, rate, day, *rest in rows:
        row = {"item_code": item, "qty": qty, "rate": rate, "jp_delivery_date": day}
        if rest:
            row["item_tax_template"] = template(rest[0])
        doc.append("items", row)
    doc.insert()
    doc.submit()
    return doc


def expected(doc):
    """印刷書式に渡す値から、画面に出るはずのもの。"""
    q = qualified_invoice(frappe.get_doc("Sales Invoice", doc.name))
    return {
        "title": q["title"],
        "summary": [(row["label"], row["amount"], row["tax"]) for row in q["summary"]]
        + [(row["label"], row["amount"], "—") for row in q["others"]],
        "marks": [line["mark"] for line in q["lines"]],
    }


def preview(session, name):
    """画面の印刷プレビュー（/printview）から、題名・税率ごとの表・「※」を読む。"""
    response = session.get(f"{BASE}/printview", params={"doctype": "Sales Invoice", "name": name, "format": FORMAT,
                                                       "no_letterhead": 1, "_lang": "ja"}, timeout=60)
    response.raise_for_status()
    page = BeautifulSoup(response.text, "html.parser")
    body = page.select_one("div.jp-qi")
    if body is None:
        raise SystemExit(f"NG 印刷プレビューに書式が出ていない {name}\n{response.text[:500]}")
    tables = body.find_all("table")
    items, summary = tables[1], tables[2]
    marks = ["※" if cells[1].get_text(strip=True).endswith("※") else ""
             for cells in (row.find_all("td") for row in items.select("tbody tr"))]
    rows = []
    for row in summary.select("tbody tr"):
        cells = [cell.get_text(strip=True) for cell in row.find_all("td")]
        if cells[0] in ("消費税額の合計", "請求金額（税込）"):
            continue
        rows.append(tuple(cells))
    return {"title": body.find("h1").get_text(strip=True), "summary": rows, "marks": marks}, response.text


def pdf_text(session, name):
    params = {"doctype": "Sales Invoice", "name": name, "format": FORMAT, "no_letterhead": 1}
    url = f"{BASE}/api/method/frappe.utils.print_format.download_pdf"
    response = session.get(url, params=params, timeout=180)
    # やり直さない。空のサイトで最初の PDF の要求が 1 回目から成功することを確かめる（D17 の受け入れ条件）
    if response.status_code != 200:
        raise SystemExit(f"NG 最初の PDF の要求が失敗した（{response.status_code}）：{response.text[:300]}")
    check("PDF のボタンで PDF が返る", (response.headers.get("Content-Type", "").split(";")[0], response.content[:4]),
          ("application/pdf", b"%PDF"))
    text = "".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(response.content)).pages)
    # PDF の文字の対応表で、一部の漢字が康熙部首（例：「⾷」U+2FB7）として取り出される。見た目は同じなので NFKC でそろえる
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


# ---- 準備 -----------------------------------------------------------------------
frappe.db.set_value("Company", COMPANY, "tax_id", "T9876543210987")
if not frappe.db.exists("Fiscal Year", "2027-2028"):
    frappe.get_doc(doctype="Fiscal Year", year="2027-2028", year_start_date="2027-04-01", year_end_date="2028-03-31").insert()
CUSTOMER = frappe.db.get_value("Customer", {"customer_name": "架空得意先（画面）"}) or frappe.get_doc(
    doctype="Customer", customer_name="架空得意先（画面）").insert().name
STD = make_item("JP-V-STD", "標準", "事務用品")
FOOD = make_item("JP-V-FOOD", "飲食料品", "菓子")
NEWS = make_item("JP-V-NEWS", "新聞（定期購読）", "日刊紙")
sample = invoice([(FOOD, 3, 98, "2027-03-20"), (NEWS, 1, 199, "2027-04-10"), (FOOD, 2, 1000, "2027-04-10"),
                  (STD, 7, 123, "2027-04-10"), (STD, 1, 5000, "2027-04-10", "SNT")])
frappe.db.commit()  # Web サーバから見えるように

session = requests.Session()
login = session.post(f"{BASE}/api/method/login", data={"usr": "Administrator", "pwd": os.environ["ADMIN_PASSWORD"]}, timeout=30)
check("Web サーバにログインできる", login.status_code, 200)

# ---- 0. PDF 用の Chromium（D17） ------------------------------------------------------------
from erpnext_japan.printing import ensure_chromium  # noqa: E402

executable = ensure_chromium()
check("アプリの導入の処理で、実行できる Chromium が用意されている", (bool(executable), bool(executable) and os.access(executable, os.X_OK)),
      (True, True))

# ---- 1. 見本の請求書：画面と PDF（この PDF が、このサイトで最初の PDF の要求） ----------------------------
shown, page_html = preview(session, sample.name)
check("画面の印刷プレビューは印刷書式の値と同じ", shown, expected(sample))
check("画面の題名・税率ごとの表（8% と 1% と非課税）", (shown["title"], [row[0] for row in shown["summary"]]),
      ("適格請求書", ["10%対象", "8%対象（軽減税率）", "1%対象（飲食料品）", "非課税"]))
check("画面に登録番号と注記", ("登録番号：T9876543210987" in page_html, "※は軽減税率対象" in page_html), (True, True))
text = pdf_text(session, sample.name)
for words in ("適格請求書", "登録番号：T9876543210987", "10%対象", "8%対象（軽減税率）", "1%対象（飲食料品）", "※は軽減税率対象"):
    check(f"PDF に「{words}」", unicodedata.normalize("NFKC", words) in text, True)
for label, amount, tax in shown["summary"]:
    found = [unicodedata.normalize("NFKC", value) in text for value in (amount, tax) if value != "—"]
    check(f"PDF に {label} の対価と税額", all(found), True)

# ---- 2. 無作為の請求書：画面の値を印刷書式の値と照合し、テンプレートを変えても画面が変わらないことを確かめる ----
rng = random.Random(20261226)
kinds = {"standard": STD, "food": FOOD, "newspaper": NEWS}
days = [date(2026, 12, 1), date(2027, 3, 31), date(2027, 4, 1)]
names = []
for case in range(CASES):
    rows = []
    for _ in range(rng.randint(1, 6)):
        kind, day = rng.choice(list(kinds)), rng.choice(days)
        manual = rng.choice(["SNT", "SOUT", "SEX"]) if rng.random() < 0.15 else None
        if not manual and kind == "food" and day >= date(2027, 4, 1) and rng.random() < 0.2:
            manual = "S08T"
        rows.append((kinds[kind], rng.randint(1, 5), rng.choice([rng.randint(1, 300), rng.randint(1, 100000)]), day,
                     *([manual] if manual else [])))
    names.append(invoice(rows, inclusive=rng.random() < 0.5).name)
frappe.db.commit()
before = {}
for name in names:
    shown, _ = preview(session, name)
    want = expected(frappe._dict(name=name))
    if shown != want:
        raise SystemExit(f"NG 画面と印刷書式の値が違う {name}\n  画面: {shown}\n  書式: {want}")
    before[name] = shown
print(f"OK 無作為の請求書 {len(names)} 件で、画面の印刷プレビューが印刷書式の値と一致")

swap = {c: template(c) for c in ("S10", "S08R", "S08N", "S01F", "SNT")}
for source, target in (("S10", "S08R"), ("S08R", "S01F"), ("S08N", "S10"), ("S01F", "SNT"), ("SNT", "S10")):
    frappe.db.set_value("Item Tax Template", swap[source], "jp_tax_category", target)
frappe.db.commit()
frappe.clear_cache()
for name in names:
    shown, _ = preview(session, name)
    if shown != before[name]:
        raise SystemExit(f"NG テンプレートの変更で画面が変わった {name}\n  前: {before[name]}\n  後: {shown}")
print(f"OK テンプレートの区分を入れ替えても、{len(names)} 件の画面の印刷プレビューは変わらない")
for source in swap:
    frappe.db.set_value("Item Tax Template", swap[source], "jp_tax_category", source)
frappe.db.commit()
print("すべて OK")
