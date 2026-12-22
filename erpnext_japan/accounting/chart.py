# SPDX-License-Identifier: GPL-3.0-only
"""勘定科目表と税テンプレートの定義（Frappe に依存しない）。

設計：docs/design/chart-of-accounts.md §2、docs/design/tax-categories.md §2・§3・§5。
"""

import csv
from pathlib import Path

from erpnext_japan.tax import core

CHART_NAME = "日本（erpnext_japan）"

ROOT_TYPES = {
    "1000": "Asset",
    "2000": "Liability",
    "3000": "Equity",
    "4000": "Income",
    "5000": "Expense",
    "6000": "Expense",
    "7000": "Income",
    "7400": "Expense",
    "8000": "Income",
    "8400": "Expense",
    "9000": "Expense",
}

# 会社の既定の科目。固定資産の売却（disposal_account）は、標準の処理が設計（§2.7）と合わないので設定しない。
COMPANY_DEFAULTS = {
    "default_receivable_account": "1131",
    "default_payable_account": "2111",
    "default_cash_account": "1110",
    "default_bank_account": "1121",
    "default_income_account": "4100",
    "default_expense_account": "5110",
    "round_off_account": "7540",
    "accumulated_depreciation_account": "1518",
    "depreciation_expense_account": "6170",
    "capital_work_in_progress_account": "1517",
}

SALES_CATEGORIES = {
    "S10": "課税売上（標準）",
    "S08R": "課税売上（軽減・飲食料品）",
    "S01F": "課税売上（飲食料品・引下げ）",
    "S08N": "課税売上（軽減・新聞）",
    "S08T": "課税売上（飲食料品・経過措置）",
    "SEX": "免税売上（輸出）",
    "SNT": "非課税売上",
    "SOUT": "不課税（対象外）",
}
PURCHASE_CATEGORIES = {
    "P10": "課税仕入（標準）",
    "P08R": "課税仕入（軽減・飲食料品）",
    "P01F": "課税仕入（飲食料品・引下げ）",
    "P08N": "課税仕入（軽減・新聞）",
    "PNT": "非課税仕入",
    "POUT": "不課税（対象外）",
    "PIMP": "輸入（課税貨物）",
    "PRC": "特定課税仕入れ",
}
# 科目の既定値だけに使う。元の売上・仕入の税区分を引き継ぐ（返品・値引き・貸倒れ）。
ORIGINAL_CATEGORIES = ("S-ORIG", "P-ORIG")

SALES_TAX_ACCOUNTS = tuple(sorted(core.SALES_ACCOUNTS.values()))
PURCHASE_TAX_ACCOUNTS = tuple(
    sorted({*core.PURCHASE_ACCOUNTS.values(), *core.TRANSITIONAL_ACCOUNTS.values()})
)


def accounts():
    """科目を親が先になる順（コード順）で返す。"""
    with (Path(__file__).parent / "chart_of_accounts.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    parents = {row["parent"] for row in rows}
    for row in rows:
        row["is_group"] = int(row["code"] in parents)
        row["root_type"] = ROOT_TYPES.get(row["code"], "")
    return rows


def item_tax_templates():
    """税区分ごとの明細の税テンプレート。{税区分: (題名, {科目コード: 税率})}

    税行の税率に頼らないよう、同じ側の税の科目をすべて載せ、当たらない科目は 0% にする。
    """
    result = {}
    for categories, tax_accounts, rates, own in (
        (SALES_CATEGORIES, SALES_TAX_ACCOUNTS, core.SALES_RATES, core.SALES_ACCOUNTS),
        (PURCHASE_CATEGORIES, PURCHASE_TAX_ACCOUNTS, core.PURCHASE_RATES, core.PURCHASE_ACCOUNTS),
    ):
        for category, label in categories.items():
            row = dict.fromkeys(tax_accounts, 0)
            if category in rates:
                row[own[category]] = rates[category]
            result[category] = (f"{category} {label}", row)
    return result


def tax_charge_templates():
    """請求書の税行のひな型。税行の税率はすべて 0%（tax-categories.md §5.6）。"""
    return [
        {"doctype": doctype, "title": title, "inclusive": inclusive, "accounts": tax_accounts}
        for doctype, side, tax_accounts in (
            ("Sales Taxes and Charges Template", "売上", SALES_TAX_ACCOUNTS),
            ("Purchase Taxes and Charges Template", "仕入", PURCHASE_TAX_ACCOUNTS),
        )
        for title, inclusive in ((f"消費税・{side}（外税）", 0), (f"消費税・{side}（内税）", 1))
    ]
