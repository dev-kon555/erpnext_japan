# SPDX-License-Identifier: GPL-3.0-only
"""適格請求書の印刷書式に渡す値（税ロジック：適格請求書の税額表示）。

規則：docs/design/tax-categories.md §5.4、決定記録 D14。印刷書式「JP Qualified Invoice」が使う。
税額は計算し直さず、請求書の税行（erpnext_japan/tax/sales_invoice.py が税率ごとに 1 回で計算したもの）を
税率ごとに合算して示す。
"""

import re

import frappe
from frappe.utils import formatdate, getdate

from erpnext_japan.accounting import chart as chart_definition
from erpnext_japan.tax import core

REGISTRATION = re.compile(r"^T\d{13}$")
REDUCED = ("S08R", "S08N", "S08T", "S01F")  # 「※」を付ける税区分（§5.4 の ③）
UNTAXED_LABELS = {"SEX": "免税（輸出等）", "SNT": "非課税", "SOUT": "不課税"}
RATE_LABELS = {10: "10%対象", 8: "8%対象（軽減税率）", 1: "1%対象（飲食料品）"}


def _yen(value):
    return f"{int(round(value)):,}円"


def _qty(value):
    return f"{int(value):,}" if float(value).is_integer() else f"{value:,}"


def qualified_invoice(doc):
    """印刷に使う値をまとめて返す。返品（Credit Note）は返還インボイスとして、金額を正の値で示す。"""
    sign = -1 if doc.get("is_return") else 1
    company = frappe.db.get_value("Company", doc.company, ["company_name", "tax_id", "chart_of_accounts"], as_dict=True)
    registration = (company.tax_id or "").strip()
    applies = company.chart_of_accounts == chart_definition.CHART_NAME
    valid = bool(REGISTRATION.match(registration)) and applies and doc.docstatus == 1

    templates = {item.item_tax_template for item in doc.items if item.item_tax_template}
    categories = dict(
        frappe.get_all(
            "Item Tax Template", filters={"name": ("in", list(templates))}, fields=["name", "jp_tax_category"], as_list=True
        )
    ) if templates else {}
    inclusive = any(int(tax.included_in_print_rate or 0) for tax in doc.taxes)

    lines, amounts, untaxed, dates = [], {}, {}, []
    for item in doc.items:
        # 確定時の税区分を使う（D15）。記録の無いもの（下書き、記録の前に確定したもの）だけテンプレートから引く
        category = item.get("jp_tax_category") or categories.get(item.item_tax_template)
        amount = sign * (item.amount if inclusive else item.net_amount)
        day = item.get("jp_delivery_date")
        if day:
            dates.append(getdate(day))
        lines.append(
            {
                "name": item.item_name or item.item_code,
                "mark": "※" if category in REDUCED else "",
                "date": formatdate(day, "yyyy/MM/dd") if day else "",
                "qty": _qty(sign * item.qty),
                "uom": item.uom or "",
                "rate": _yen(item.rate),
                "amount": _yen(amount),
                "category": category,
            }
        )
        rate = core.SALES_RATES.get(category)
        if rate:
            amounts[rate] = amounts.get(rate, 0) + amount
        elif category in UNTAXED_LABELS:
            untaxed[category] = untaxed.get(category, 0) + amount

    taxes = {}
    by_number = {number: category for category, number in core.SALES_ACCOUNTS.items()}
    for tax in doc.taxes:
        number = frappe.db.get_value("Account", tax.account_head, "account_number", cache=True)
        rate = core.SALES_RATES.get(by_number.get(number))
        if rate:
            taxes[rate] = taxes.get(rate, 0) + sign * tax.tax_amount

    summary = [
        {"label": RATE_LABELS[rate], "amount": _yen(amounts[rate]), "tax": _yen(taxes.get(rate, 0)),
         "amount_value": int(round(amounts[rate])), "tax_value": int(round(taxes.get(rate, 0)))}
        for rate in (10, 8, 1)
        if rate in amounts
    ]
    others = [{"label": UNTAXED_LABELS[c], "amount": _yen(v)} for c, v in untaxed.items()]
    consistent = sum(row["tax_value"] for row in summary) == int(round(sign * doc.total_taxes_and_charges))

    if not applies:
        title, notice = "請求書", "この会社は日本向けの科目表を使っていないため、適格請求書の記載事項を満たさない"
    elif not REGISTRATION.match(registration):
        title, notice = "請求書", "会社に登録番号（T＋13 桁）が無いため、適格請求書ではない"
    elif doc.docstatus == 2:
        title, notice = "請求書（取消済み）", "取り消した請求書のため、適格請求書として交付しない"
    elif doc.docstatus != 1:
        title, notice = "請求書（下書き）", "確定前の請求書のため、適格請求書として交付しない"
    elif not consistent:
        title, notice = "請求書", "税率ごとの税額の合計が請求書の税額と合わないため、適格請求書として交付しない"
        valid = False
    else:
        title, notice = ("適格返還請求書" if doc.get("is_return") else "適格請求書"), ""

    period = ""
    if len(set(dates)) > 1:
        period = f"{formatdate(min(dates), 'yyyy/MM/dd')}〜{formatdate(max(dates), 'yyyy/MM/dd')}"
    return {
        "valid": valid,
        "title": title,
        "notice": notice,
        "issuer": company.company_name,
        "registration": registration if REGISTRATION.match(registration) else "",
        "customer": doc.customer_name or doc.customer,
        "date": formatdate(doc.posting_date, "yyyy/MM/dd"),
        "is_return": bool(doc.get("is_return")),
        "return_against": doc.get("return_against") or "",
        "period": period,
        "basis": "税込" if inclusive else "税抜",
        "lines": lines,
        "has_reduced": any(line["mark"] for line in lines),
        "summary": summary,
        "others": others,
        "total": _yen(sign * doc.grand_total),
        "total_tax": _yen(sign * doc.total_taxes_and_charges),
    }
