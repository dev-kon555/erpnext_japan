# SPDX-License-Identifier: GPL-3.0-only
"""月次締めでの消費税の確認（税ロジック：申告用の集計）。読み取りだけで、何も書き換えない。

規則：docs/design/tax-categories.md §5.5・§3.1、docs/design/tax-core-api.md §2.8、決定記録 D18。

1. 締めの月の、税率ごと（売上は税区分、仕入は税区分と控除区分）の対価・税額の集計と、
   仮受・仮払消費税の科目の仕訳の動きの突き合わせ
2. 期首からの課税売上割合と、課税売上高の 12 か月換算（core.monthly_tax_check）
3. 経過措置の仕入れの、仕入先ごとの事業年度の累計と上限額（core.monthly_tax_check）
"""

from datetime import date

import frappe
from erpnext.accounts.utils import get_fiscal_year
from frappe.utils import getdate

from erpnext_japan.accounting import chart as chart_definition
from erpnext_japan.tax import core

SALES_ACCOUNTS = {number: category for category, number in core.SALES_ACCOUNTS.items()}
PURCHASE_ACCOUNTS = sorted(chart_definition.PURCHASE_TAX_ACCOUNTS)


def _yen(value):
    return int(round(value or 0))


def _months(start, end):
    """期首の日から締めの日までの月数。期首の日から 1 か月ごとに数え、途中の月も 1 か月とする（12 が上限）。

    例：期首 2026-04-01 なら 2026-06-30 は 3。期首 2026-04-21 なら 2026-05-20 は 1、2026-05-31 は 2、2027-04-20 は 12。
    """
    months = (end.year - start.year) * 12 + end.month - start.month + (1 if end.day >= start.day else 0)
    return max(1, min(12, months))


def _accounts(company, numbers):
    rows = frappe.get_all("Account", filters={"company": company, "account_number": ("in", list(numbers))},
                          fields=["name", "account_number"])
    return {row.name: row.account_number for row in rows}


def _sales_totals(company, start, end):
    """期首から締めの日までの、売上の税区分ごとの税抜の対価（確定時の税区分で集計。返品は負で入る）。"""
    rows = frappe.db.sql(
        """
        select item.jp_tax_category, sum(item.base_net_amount)
        from `tabSales Invoice Item` item join `tabSales Invoice` invoice on invoice.name = item.parent
        where invoice.docstatus = 1 and invoice.company = %s and invoice.posting_date between %s and %s
        group by item.jp_tax_category
        """,
        (company, start, end),
    )
    return {category: _yen(amount) for category, amount in rows}


def _transitional_totals(company, start, end):
    """期首から締めの日までの、経過措置の課税仕入れの税込の支払対価（仕入先ごと。返品は負で入る）。

    上限額は課税仕入れを行った日の属する事業年度で判定するので、請求書の日付ではなく明細の仕入日で振り分ける。
    """
    rows = frappe.db.sql(
        """
        select invoice.supplier, sum(item.base_amount)
        from `tabPurchase Invoice Item` item join `tabPurchase Invoice` invoice on invoice.name = item.parent
        where invoice.docstatus = 1 and invoice.company = %s and item.jp_purchase_date between %s and %s
          and item.jp_credit = '経過措置' and item.jp_tax_category in %s
        group by invoice.supplier
        """,
        (company, start, end, tuple(core.PURCHASE_RATES)),
    )
    return {supplier: _yen(amount) for supplier, amount in rows}


def _month_sales(company, start, end, accounts):
    amounts = frappe.db.sql(
        """
        select item.jp_tax_category, sum(item.base_net_amount)
        from `tabSales Invoice Item` item join `tabSales Invoice` invoice on invoice.name = item.parent
        where invoice.docstatus = 1 and invoice.company = %s and invoice.posting_date between %s and %s
        group by item.jp_tax_category
        """,
        (company, start, end),
    )
    taxes = frappe.db.sql(
        """
        select tax.account_head, sum(tax.base_tax_amount_after_discount_amount)
        from `tabSales Taxes and Charges` tax join `tabSales Invoice` invoice on invoice.name = tax.parent
        where tax.parenttype = 'Sales Invoice' and invoice.docstatus = 1 and invoice.company = %s
          and invoice.posting_date between %s and %s
        group by tax.account_head
        """,
        (company, start, end),
    )
    by_category = {category: {"amount": _yen(amount), "tax": 0} for category, amount in amounts}
    for account, tax in taxes:
        category = SALES_ACCOUNTS.get(accounts.get(account))
        if category and _yen(tax):  # 税額 0円の税行（ひな型の全科目の行）だけでは税区分を出さない
            by_category.setdefault(category, {"amount": 0, "tax": 0})["tax"] += _yen(tax)
    by_rate = {}
    for category, values in by_category.items():
        rate = core.SALES_RATES.get(category)
        if rate:
            entry = by_rate.setdefault(rate, {"amount": 0, "tax": 0})
            entry["amount"] += values["amount"]
            entry["tax"] += values["tax"]
    invoice_tax = {accounts[a]: _yen(t) for a, t in taxes if a in accounts}
    return {"by_category": by_category, "by_rate": by_rate}, invoice_tax


def _month_purchases(company, start, end, accounts):
    amounts = frappe.db.sql(
        """
        select item.jp_tax_category, ifnull(item.jp_credit, ''), sum(item.base_net_amount)
        from `tabPurchase Invoice Item` item join `tabPurchase Invoice` invoice on invoice.name = item.parent
        where invoice.docstatus = 1 and invoice.company = %s and invoice.posting_date between %s and %s
        group by item.jp_tax_category, ifnull(item.jp_credit, '')
        """,
        (company, start, end),
    )
    taxes = frappe.db.sql(
        """
        select tax.account_head, sum(tax.base_tax_amount_after_discount_amount)
        from `tabPurchase Taxes and Charges` tax join `tabPurchase Invoice` invoice on invoice.name = tax.parent
        where tax.parenttype = 'Purchase Invoice' and invoice.docstatus = 1 and invoice.company = %s
          and invoice.posting_date between %s and %s
        group by tax.account_head
        """,
        (company, start, end),
    )
    lines = [{"category": category, "credit": credit or None, "amount": _yen(amount)} for category, credit, amount in amounts]
    invoice_tax = {accounts[a]: _yen(t) for a, t in taxes if a in accounts}
    return {"lines": lines, "tax_by_account": invoice_tax}, invoice_tax


CLOSING_LABEL = "消費税の期末振替"


def _gl_movement(company, start, end, accounts, sign):
    rows = frappe.db.sql(
        """
        select gle.account, gle.voucher_type, sum(gle.debit - gle.credit),
               max(ifnull(je.jp_tax_closing, '')) != '' as is_closing
        from `tabGL Entry` gle
        left join `tabJournal Entry` je on gle.voucher_type = 'Journal Entry' and je.name = gle.voucher_no
        where gle.company = %s and gle.is_cancelled = 0 and gle.posting_date between %s and %s and gle.account in %s
        group by gle.account, gle.voucher_type, ifnull(je.jp_tax_closing, '') != ''
        """,
        (company, start, end, tuple(accounts) or ("",)),
    )
    total, others, closing = {}, {}, {}
    for account, voucher_type, amount, is_closing in rows:
        number = accounts[account]
        value = sign * _yen(amount)
        total[number] = total.get(number, 0) + value
        if is_closing:  # 印の付いた期末振替は、差にしないで分けて示す（D19）
            closing[number] = closing.get(number, 0) + value
        elif voucher_type not in ("Sales Invoice", "Purchase Invoice"):
            others.setdefault(number, {})[voucher_type] = others.get(number, {}).get(voucher_type, 0) + value
    return total, others, closing


def _reconcile(invoice_tax, gl_total, others, closing, label):
    rows = []
    for number in sorted(set(invoice_tax) | set(gl_total)):
        invoices, ledger, closed = invoice_tax.get(number, 0), gl_total.get(number, 0), closing.get(number, 0)
        rows.append({"account": number, "side": label, "invoices": invoices, "ledger": ledger,
                     CLOSING_LABEL: closed, "difference": ledger - closed - invoices,
                     "other_vouchers": others.get(number, {})})
    return rows


def monthly_check(company, period_end):
    """締めの月（period_end を含む月）の確認の結果を返す。書き換えはしない。"""
    period_end = getdate(period_end)
    if frappe.db.get_value("Company", company, "chart_of_accounts") != chart_definition.CHART_NAME:
        frappe.throw(f"{company} は日本向けの科目表の会社ではない", title="消費税")
    fiscal_year, fiscal_start, _ = get_fiscal_year(period_end, company=company)
    fiscal_start = getdate(fiscal_start)
    month_start = date(period_end.year, period_end.month, 1)
    months = _months(fiscal_start, period_end)

    sales_accounts = _accounts(company, core.SALES_ACCOUNTS.values())
    purchase_accounts = _accounts(company, PURCHASE_ACCOUNTS)
    sales, sales_invoice_tax = _month_sales(company, month_start, period_end, sales_accounts)
    purchases, purchase_invoice_tax = _month_purchases(company, month_start, period_end, purchase_accounts)
    gl_sales, other_sales, closing_sales = _gl_movement(company, month_start, period_end, sales_accounts, -1)  # 仮受は貸方が増加
    gl_purchases, other_purchases, closing_purchases = _gl_movement(company, month_start, period_end, purchase_accounts, 1)
    reconciliation = _reconcile(sales_invoice_tax, gl_sales, other_sales, closing_sales, "仮受消費税") + _reconcile(
        purchase_invoice_tax, gl_purchases, other_purchases, closing_purchases, "仮払消費税"
    )

    totals = _sales_totals(company, fiscal_start, period_end)
    unrecorded = totals.pop(None, 0)
    check = core.monthly_tax_check(totals, months, fiscal_start, _transitional_totals(company, fiscal_start, period_end))

    warnings = list(check["warnings"])
    for row in reconciliation:
        if row["difference"]:
            warnings.append(
                f"{row['side']} {row['account']}：仕訳の動き {row['ledger']:,}円と請求書の税額 {row['invoices']:,}円が"
                f" {row['difference']:,}円違う（請求書以外の仕訳：{row['other_vouchers'] or 'なし'}）"
            )
    if unrecorded:
        warnings.append(f"確定時の税区分が記録されていない売上の明細がある（対価 {unrecorded:,}円）。移行の処理を確かめる")
    return {
        "company": company,
        "fiscal_year": fiscal_year,
        "period": [str(month_start), str(period_end)],
        "months": months,
        "sales": sales,
        "purchases": purchases,
        "reconciliation": reconciliation,
        "check": check,
        "notes": [
            "課税売上割合は、有価証券等の譲渡の 5%、支払手段、自己の使用のための輸出などを調整していない（D18 の C）",
            "警告を返すだけで、締めは止めない（期末の判定で止める処理は消費税の締めの手順で入れる。D18 の B）",
        ],
        "warnings": warnings,
    }


@frappe.whitelist()
def get_monthly_check(company, period_end):
    """会計の読み取りの権限（GL Entry と、その会社）がある利用者だけが使える。"""
    frappe.has_permission("Company", "read", company, throw=True)
    frappe.has_permission("GL Entry", "read", throw=True)
    return monthly_check(company, period_end)
