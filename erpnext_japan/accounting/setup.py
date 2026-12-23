# SPDX-License-Identifier: GPL-3.0-only
"""会社に、日本向けの勘定科目表と税テンプレートを登録する。

会社を作るときに勘定科目表「日本（erpnext_japan）」を選ぶと動く。何度実行しても同じ結果になり、
既にある科目・テンプレートは書き換えず、定義との違いを返す。
"""

import click
import frappe
from erpnext.accounts import utils as accounts_utils
from erpnext.accounts.doctype.account.chart_of_accounts import chart_of_accounts as standard_charts
from erpnext.accounts.doctype.financial_report_template.financial_report_template import (
    sync_financial_report_templates,
)
from frappe import _
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from erpnext_japan.accounting import chart as chart_definition

FIELD = "jp_tax_category"
MARKER = "erpnext_japan_chart"


def create_fields():
    codes = [*chart_definition.SALES_CATEGORIES, *chart_definition.PURCHASE_CATEGORIES]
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
                    "options": "\n".join(["", *codes, *chart_definition.ORIGINAL_CATEGORIES]),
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
            # 以下は売上請求書の消費税（erpnext_japan/tax/sales_invoice.py）
            "Item": [
                {
                    "fieldname": "jp_item_kind",
                    "fieldtype": "Select",
                    "module": "ERPNext Japan",
                    "label": "品目の区分（消費税）",
                    "options": "\n標準\n飲食料品\n新聞（定期購読）",
                    "insert_after": "item_group",
                    "description": "税率を決める。飲食料品は酒類・外食を除く。新聞は週 2 回以上発行の定期購読",
                }
            ],
            "Sales Invoice Item": [
                {
                    "fieldname": "jp_delivery_date",
                    "fieldtype": "Date",
                    "module": "ERPNext Japan",
                    "label": "引渡し日",
                    "insert_after": "item_name",
                    "in_list_view": 1,
                    "columns": 1,
                    "description": "税率はこの日で決まる。納品書から作った明細は納品書の日付を引き継ぐ",
                },
                {
                    "fieldname": "jp_tax_category",
                    "fieldtype": "Data",
                    "module": "ERPNext Japan",
                    "label": "確定時の税区分",
                    "read_only": 1,
                    "insert_after": "item_tax_template",
                    "description": "保存・確定のときに、税テンプレートから記録する。確定後は変わらない。印刷はこの値を使う（D15）",
                }
            ],
            # 以下は仕入請求書の消費税（erpnext_japan/tax/purchase_invoice.py）
            "Supplier": [
                {
                    "fieldname": "jp_overseas",
                    "fieldtype": "Check",
                    "module": "ERPNext Japan",
                    "label": "国外の仕入先（消費税）",
                    "insert_after": "tax_id",
                    "description": "国内の仕入先は、登録番号（税番号に T＋13 桁）があれば「適格」、無ければ「経過措置」が控除区分の既定値になる。国外は既定値なし",
                }
            ],
            "Purchase Invoice Item": [
                {
                    "fieldname": "jp_purchase_date",
                    "fieldtype": "Date",
                    "module": "ERPNext Japan",
                    "label": "仕入日",
                    "insert_after": "item_name",
                    "in_list_view": 1,
                    "columns": 1,
                    "description": "課税仕入れを行った日。税率の確認と経過措置の割合はこの日で決まる",
                },
                {
                    "fieldname": "jp_credit",
                    "fieldtype": "Select",
                    "module": "ERPNext Japan",
                    "label": "控除区分",
                    "options": "\n適格\n経過措置\n帳簿のみ\n控除不可",
                    "insert_after": "jp_purchase_date",
                    "description": "空なら仕入先から決める。課税仕入れ以外（PNT・POUT・PRC）では空にする",
                },
                {
                    "fieldname": "jp_credit_note",
                    "fieldtype": "Data",
                    "module": "ERPNext Japan",
                    "label": "控除の摘要",
                    "read_only": 1,
                    "insert_after": "jp_credit",
                    "description": "経過措置の明細に「70%控除対象」などを自動で記す",
                },
                {
                    "fieldname": "jp_tax_category",
                    "fieldtype": "Data",
                    "module": "ERPNext Japan",
                    "label": "確定時の税区分",
                    "read_only": 1,
                    "insert_after": "item_tax_template",
                    "description": "保存・確定のときに記録する。確定後は変わらない（D15）",
                },
            ],
            "Purchase Invoice": [
                {
                    "fieldname": "jp_stated_taxes",
                    "fieldtype": "Table",
                    "module": "ERPNext Japan",
                    "label": "請求書に記載された消費税額",
                    "options": "JP Stated Tax",
                    "insert_after": "taxes",
                    "no_copy": 1,  # 返品に正の税額が写らないように（返品では返還インボイスの額を負で入力する）
                    "description": "適格請求書に書かれた税率ごとの税額。あればその額を仮払消費税にする（記載の無い簡易インボイスは空）",
                }
            ],
            # 以下は消費税の期末締め（erpnext_japan/tax/closing.py、決定記録 D19）
            "Journal Entry": [
                {
                    "fieldname": "jp_tax_closing",
                    "fieldtype": "Link",
                    "options": "Fiscal Year",
                    "module": "ERPNext Japan",
                    "label": "消費税の期末振替（事業年度）",
                    "insert_after": "voucher_type",
                    "no_copy": 1,
                    "description": "消費税の期末振替の仕訳に付ける印。自動の振替では自動で付く。期末の判定を外れた会社が手で振替をしたときは、ここに事業年度を入れる",
                }
            ],
            "Period Closing Voucher": [
                {
                    "fieldname": "jp_tax_exception_reason",
                    "fieldtype": "Small Text",
                    "module": "ERPNext Japan",
                    "label": "期末の判定を外れた理由（消費税）",
                    "insert_after": "remarks",
                    "no_copy": 1,
                    "description": "課税売上割合 95% 未満などで、別の手段で計算した場合だけ書く。会計の管理者だけが使える。振替の仕訳と、仮受・仮払消費税の残高 0 は免除しない",
                }
            ],
            "Company": [
                {
                    "fieldname": "jp_tax_rounding",
                    "fieldtype": "Select",
                    "module": "ERPNext Japan",
                    "label": "消費税の端数処理（売上）",
                    "options": "切り捨て\n四捨五入\n切り上げ",
                    "default": "切り捨て",
                    "insert_after": "default_currency",
                    "description": "請求書 1 枚・税率ごとに 1 回。仕入には使わない",
                }
            ],
        }
    )


@frappe.whitelist()
def get_charts_for_country(country: str, with_standard: bool = False):
    charts = standard_charts.get_charts_for_country(country, with_standard)
    return [chart_definition.CHART_NAME, *charts] if country == "Japan" else charts


@frappe.whitelist()
def get_coa(doctype: str, parent: str, is_root: str | int | bool | None = None, chart: str | None = None):
    """会社を作る前の、科目表の表示。"""
    if (chart or frappe.flags.chart) != chart_definition.CHART_NAME:
        return accounts_utils.get_coa(doctype, parent, is_root, chart)
    frappe.flags.chart = chart_definition.CHART_NAME
    rows = chart_definition.accounts()
    labels = {row["code"]: f"{row['code']} - {row['name']}" for row in rows}
    parent = None if parent in ("All Accounts", _("All Accounts")) else parent
    return [
        {"parent_account": parent, "expandable": bool(row["is_group"]), "value": labels[row["code"]]}
        for row in rows
        if labels.get(row["parent"]) == parent
    ]


def before_company_insert(company, method=None):
    copying = company.create_chart_of_accounts_based_on == "Existing Company"
    source = company.parent_company or (copying and company.existing_company)
    selected = company.chart_of_accounts == chart_definition.CHART_NAME and not copying
    if source and (selected or _company_chart(source) == chart_definition.CHART_NAME):
        # 標準の複製では、税区分の既定値が消え、税行に税率が入った標準のひな型が付く
        frappe.throw("勘定科目表「日本（erpnext_japan）」は、親会社のある会社や、既存の会社からの複製には対応していない")
    if selected:
        _check_currency(company)
        company.enable_perpetual_inventory = 0  # 期首・期末の棚卸高で売上原価を出す科目表のため


def _company_chart(name):
    return frappe.db.get_value("Company", name, "chart_of_accounts")


def clear_marker(company, method=None):
    """前の会社の作成が途中で失敗して印が残っていたら、次の会社の保存の前に消す。"""
    if frappe.local.flags.pop(MARKER, None):
        frappe.local.flags.ignore_chart_of_accounts = False


def after_company_insert(company, method=None):
    # この直後の Company.on_update に、標準の科目表と「Japan Tax」（税行に税率が入る）を作らせない
    if company.chart_of_accounts == chart_definition.CHART_NAME and not company.parent_company:
        frappe.local.flags[MARKER] = company.name
        frappe.local.flags.ignore_chart_of_accounts = True


def on_company_update(company, method=None):
    if frappe.local.flags.get(MARKER) != company.name:
        return
    clear_marker(company)
    sync_financial_report_templates()  # 標準では科目表と一緒に作られる
    setup_company(company.name)
    company.reload()
    frappe.msgprint(
        "日本向けの勘定科目表と税テンプレートを登録した。開発中のため、実際の請求にはまだ使えない"
        "（月次締めでの確認が、まだ組み込まれていない）。適格請求書は印刷書式「JP Qualified Invoice」で印刷する。",
        title="ERPNext Japan",
        indicator="orange",
    )


def _check_currency(company):
    if company.default_currency != "JPY":
        frappe.throw("勘定科目表「日本（erpnext_japan）」は、通貨が JPY の会社だけで使える")


def add_missing_accounts():
    """科目表に後から足した科目（未収消費税等など）を、日本向けの科目表の既存の会社に足す。既にある科目は変えない。

    同じ番号の科目が定義と違えば（会社が空き番号を別の用途に使っていたなど）、作らずに違いを知らせる。
    子会社は除く（setup_company と同じ）。
    """
    companies = frappe.get_all(
        "Company", filters={"chart_of_accounts": chart_definition.CHART_NAME, "parent_company": ("in", ("", None))}, pluck="name"
    )
    for company in companies:
        result = {"created": 0, "differences": []}
        _create_accounts(company, result)
        if result["differences"]:
            message = f"ERPNext Japan: {company} の科目が定義と違う（作らずに残した）：" + "、".join(result["differences"])
            click.echo(message)
            frappe.log_error("ERPNext Japan: 科目の違い", message)


def record_existing_tax_categories():
    """確定時の税区分の項目より前に確定・取消した請求書に、税テンプレートの今の区分を一度だけ記録する（D15）。

    日本向けの科目表の会社の、確定済み・取消済みで記録の無い明細だけを埋める。何度実行しても同じ結果になる。
    """
    companies = frappe.get_all("Company", filters={"chart_of_accounts": chart_definition.CHART_NAME}, pluck="name")
    if not companies:
        return
    for invoice in ("Sales Invoice", "Purchase Invoice"):
        if not frappe.db.has_column(f"{invoice} Item", FIELD):
            continue
        frappe.db.sql(
            f"""
            update `tab{invoice} Item` item
            join `tab{invoice}` invoice on invoice.name = item.parent
            join `tabItem Tax Template` template on template.name = item.item_tax_template
            set item.{FIELD} = template.{FIELD}
            where invoice.docstatus in (1, 2) and invoice.company in %(companies)s
              and ifnull(item.{FIELD}, '') = '' and ifnull(template.{FIELD}, '') != ''
            """,
            {"companies": companies},
        )


def setup_company(company):
    """科目・税テンプレート・会社の既定の科目を登録する。

    戻り値：{"created": 作った数, "differences": [定義と違う既存のもの]}
    """
    doc = frappe.get_doc("Company", company)
    _check_currency(doc)
    if doc.parent_company:
        frappe.throw(f"{company} には親会社があるので、登録しない")
    existing = frappe.get_all("Account", filters={"company": company}, pluck="account_number")
    if existing and not set(chart_definition.ROOT_TYPES) <= set(existing):
        frappe.throw(f"{company} には別の勘定科目表が入っているので、登録しない")

    result = {"created": 0, "differences": []}
    names = _create_accounts(company, result)
    _create_item_tax_templates(company, names, result)
    _create_tax_charge_templates(company, names, result)
    for field, code in chart_definition.COMPANY_DEFAULTS.items():
        if not doc.get(field):
            doc.db_set(field, names[code])
    if doc.enable_perpetual_inventory:
        result["differences"].append(f"{company}: enable_perpetual_inventory = 1")
    if not existing:
        doc.create_default_warehouses()
        doc.set_mode_of_payment_account()
    return result


def _create_accounts(company, result):
    names = {}
    for row in chart_definition.accounts():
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
    for category, (title, rates) in chart_definition.item_tax_templates().items():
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
    for template in chart_definition.tax_charge_templates():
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
    titles = [template["title"] for template in chart_definition.tax_charge_templates()]
    for doctype in ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"):
        others = {"company": company, "is_default": 1, "title": ("not in", titles)}
        for name in frappe.get_all(doctype, filters=others, pluck="name"):
            result["differences"].append(f"{name}: 定義に無いひな型が既定になっている")
