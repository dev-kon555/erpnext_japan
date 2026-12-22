# SPDX-License-Identifier: GPL-3.0-only
"""会社に、日本向けの勘定科目表と税テンプレートを登録する。

会社を作るときに勘定科目表「日本（erpnext_japan）」を選ぶと動く。何度実行しても同じ結果になり、
既にある科目・テンプレートは書き換えず、定義との違いを返す。
"""

import frappe
from erpnext.accounts.doctype.account.chart_of_accounts import chart_of_accounts as standard_charts
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from erpnext_japan.accounting import chart

FIELD = "jp_tax_category"


def create_fields():
    codes = [*chart.SALES_CATEGORIES, *chart.PURCHASE_CATEGORIES]
    field = {
        "fieldname": FIELD,
        "fieldtype": "Select",
        "module": "ERPNext Japan",
    }
    create_custom_fields(
        {
            "Account": [
                {
                    **field,
                    "label": "税区分の既定値",
                    "options": "\n".join(["", *codes, *chart.ORIGINAL_CATEGORIES]),
                    "insert_after": "account_type",
                    "description": "手入力の仕訳の初期値。S-ORIG・P-ORIG は元の売上・仕入の税区分を引き継ぐ",
                }
            ],
            "Item Tax Template": [
                {
                    **field,
                    "label": "税区分",
                    "options": "\n".join(["", *codes]),
                    "insert_after": "company",
                }
            ],
        }
    )


@frappe.whitelist()
def get_charts_for_country(country: str, with_standard: bool = False):
    charts = standard_charts.get_charts_for_country(country, with_standard)
    return [chart.CHART_NAME, *charts] if country == "Japan" else charts


def _uses_chart(company):
    return company.chart_of_accounts == chart.CHART_NAME


def before_company_insert(company, method=None):
    # 前に途中で失敗した会社の印が残っていれば消す
    if frappe.local.flags.pop("erpnext_japan_chart", None):
        frappe.local.flags.ignore_chart_of_accounts = False
    if not _uses_chart(company):
        return
    if company.parent_company or company.existing_company:
        frappe.throw("勘定科目表「日本（erpnext_japan）」は、親会社や既存の会社からの複製には対応していない")
    _check_currency(company)
    company.enable_perpetual_inventory = 0  # 期首・期末の棚卸高で売上原価を出す科目表のため
    # 標準の科目表と「Japan Tax」（税行に税率が入る）を作らせず、on_company_update で登録する
    frappe.local.flags.erpnext_japan_chart = True
    frappe.local.flags.ignore_chart_of_accounts = True


def on_company_update(company, method=None):
    if not frappe.local.flags.pop("erpnext_japan_chart", None):
        return
    frappe.local.flags.ignore_chart_of_accounts = False
    setup_company(company.name)
    company.reload()


def _check_currency(company):
    if company.default_currency != "JPY":
        frappe.throw("勘定科目表「日本（erpnext_japan）」は、通貨が JPY の会社だけで使える")


def setup_company(company):
    """科目・税テンプレート・会社の既定の科目を登録する。

    戻り値：{"created": 作った数, "differences": [定義と違う既存のもの]}
    """
    doc = frappe.get_doc("Company", company)
    _check_currency(doc)
    existing = frappe.get_all("Account", filters={"company": company}, pluck="account_number")
    if existing and not set(chart.ROOT_TYPES) <= set(existing):
        frappe.throw(f"{company} には別の勘定科目表が入っているので、登録しない")

    result = {"created": 0, "differences": []}
    names = _create_accounts(company, result)
    _create_item_tax_templates(company, names, result)
    _create_tax_charge_templates(company, names, result)
    for field, code in chart.COMPANY_DEFAULTS.items():
        if not doc.get(field):
            doc.db_set(field, names[code])
    if not existing:
        doc.create_default_warehouses()
        doc.set_mode_of_payment_account()
    return result


def _create_accounts(company, result):
    names = {}
    for row in chart.accounts():
        values = {
            "account_name": row["name"],
            "parent_account": names.get(row["parent"]),
            "is_group": row["is_group"],
            "account_type": row["account_type"],
            FIELD: row["tax_category"],
        }
        found = frappe.db.get_value(
            "Account",
            {"company": company, "account_number": row["code"]},
            ["name", "tax_rate", *values],
            as_dict=True,
        )
        if found:
            names[row["code"]] = found.name
            # 税の科目に税率があると、ERPNext のひな型の処理が 0% の税行をその税率に置き換える
            for field, expected in {**values, "tax_rate": 0}.items():
                if (found[field] or None) != (expected or None):
                    result["differences"].append(f"{found.name}: {field} = {found[field]!r}")
            continue
        doc = frappe.new_doc("Account")
        doc.update({**values, "company": company, "account_number": row["code"], "account_currency": "JPY"})
        if not row["parent"]:
            doc.root_type = row["root_type"]
            doc.flags.ignore_mandatory = True  # 最上位の科目には親が無い
        doc.insert(ignore_permissions=True)
        names[row["code"]] = doc.name
        result["created"] += 1
    return names


def _create_item_tax_templates(company, names, result):
    for category, (title, rates) in chart.item_tax_templates().items():
        expected = {names[code]: float(rate) for code, rate in rates.items()}
        found = frappe.get_all("Item Tax Template", filters={"company": company, FIELD: category}, pluck="name")
        if found:
            for name in found:
                rows = frappe.get_doc("Item Tax Template", name).taxes
                if {row.tax_type: row.tax_rate for row in rows} != expected:
                    result["differences"].append(f"{name}: 税率")
            continue
        doc = frappe.new_doc("Item Tax Template")
        doc.update({"title": title, "company": company, FIELD: category})
        for account, rate in expected.items():
            doc.append("taxes", {"tax_type": account, "tax_rate": rate})
        doc.insert(ignore_permissions=True)
        result["created"] += 1


def _create_tax_charge_templates(company, names, result):
    for template in chart.tax_charge_templates():
        accounts = [names[code] for code in template["accounts"]]
        name = frappe.db.get_value(template["doctype"], {"company": company, "title": template["title"]})
        if name:
            rows = frappe.get_doc(template["doctype"], name).taxes
            actual = [(row.account_head, row.rate, row.included_in_print_rate) for row in rows]
            if actual != [(account, 0, template["inclusive"]) for account in accounts]:
                result["differences"].append(f"{name}: 税行")
            continue
        doc = frappe.new_doc(template["doctype"])
        doc.update(
            {
                "title": template["title"],
                "company": company,
                "is_default": int(not template["inclusive"]),
            }
        )
        for account in accounts:
            row = {
                "charge_type": "On Net Total",
                "account_head": account,
                "rate": 0,
                "description": account.split(" - ")[1],
                "included_in_print_rate": template["inclusive"],
            }
            if template["doctype"].startswith("Purchase"):
                row |= {"category": "Total", "add_deduct_tax": "Add"}
            doc.append("taxes", row)
        doc.insert(ignore_permissions=True)
        result["created"] += 1
