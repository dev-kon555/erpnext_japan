# SPDX-License-Identifier: GPL-3.0-only
"""売上請求書への消費税の組み込み（税ロジック）。

規則：docs/design/tax-categories.md §5、docs/decisions/2026-12-22-tax-categories.md（D12〜）。
勘定科目表「日本（erpnext_japan）」の会社の売上請求書だけを対象にし、ほかは ERPNext の標準のまま。

1. 明細ごとに、引渡し日と品目の区分から税区分を決め、明細の税テンプレートを設定・検証する。
2. 税額は core.sales_tax で、請求書 1 枚・税率ごとに 1 回だけ端数処理し、明細と税行に割り振る。
"""

import frappe
from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice
from erpnext.controllers.taxes_and_totals import calculate_taxes_and_totals
from frappe.utils import cint, flt, getdate

from erpnext_japan.accounting import chart as chart_definition
from erpnext_japan.tax import core

CATEGORY_FIELD = "jp_tax_category"  # 税テンプレートの税区分。明細では「確定時の税区分」（D15）
ITEM_KIND_FIELD = "jp_item_kind"
DELIVERY_FIELD = "jp_delivery_date"
ROUNDING_FIELD = "jp_tax_rounding"

ITEM_KINDS = {"標準": "standard", "飲食料品": "food", "新聞（定期購読）": "newspaper"}
ROUNDINGS = {"切り捨て": "down", "四捨五入": "half_up", "切り上げ": "up"}
MANUAL = {"SEX": "export", "SNT": "exempt", "SOUT": "out_of_scope"}  # 人が明細ごとに選ぶ税区分


def applies(doc):
    return (
        doc.doctype == "Sales Invoice"
        and frappe.db.get_value("Company", doc.company, "chart_of_accounts", cache=True)
        == chart_definition.CHART_NAME
    )


class JapanSalesInvoice(SalesInvoice):
    def validate(self):
        try:
            if applies(self):
                prepare(self)
            super().validate()
        finally:
            # 保存の検証の外では、記録ではなくテンプレートから計算する（記録が古いまま使われないように）
            self.flags.jp_prepared = False

    def calculate_taxes_and_totals(self):
        if not applies(self):
            return super().calculate_taxes_and_totals()
        JapanTaxesAndTotals(self)
        self.calculate_commission()
        self.calculate_contribution()


# ---- 1. 税区分 -------------------------------------------------------------------

def _row_error(item, message):
    frappe.throw(f"明細 {item.idx}（{item.item_code or item.item_name or ''}）：{message}", title="消費税")


def _template_category(name, company):
    if not name:
        return None
    values = frappe.db.get_value("Item Tax Template", name, ["company", CATEGORY_FIELD], as_dict=True)
    if not values or values.company != company or not values.get(CATEGORY_FIELD):
        return False
    return values.get(CATEGORY_FIELD)


def _template_for(category, company):
    names = frappe.get_all(
        "Item Tax Template",
        filters={"company": company, CATEGORY_FIELD: category, "disabled": 0},
        pluck="name",
        order_by="name",
    )
    if len(names) != 1:
        frappe.throw(f"{company} の税区分 {category} の明細の税テンプレートが {len(names)} 件ある（1 件にする）")
    return names[0]


def _item_kind(item):
    if not item.item_code:
        return None
    label = frappe.db.get_value("Item", item.item_code, ITEM_KIND_FIELD, cache=True)
    return ITEM_KINDS.get(label)


def _delivery_date(doc, item):
    if not item.get(DELIVERY_FIELD) and item.get("delivery_note"):
        # 納品書から作った明細は、納品書の日付を引き継ぐ（tax-categories.md §5.1 の 2）
        item.set(DELIVERY_FIELD, frappe.db.get_value("Delivery Note", item.delivery_note, "posting_date"))
    if not item.get(DELIVERY_FIELD):
        _row_error(item, "引渡し日が無い。請求書の日付では代用しない（tax-categories.md §5.1 の 3）")
    return getdate(item.get(DELIVERY_FIELD))


def _call(item, function, *args):
    try:
        return function(*args)
    except (TypeError, ValueError) as error:
        _row_error(item, str(error))


def prepare(doc):
    """保存の前に、明細の税区分を決めて検証する。ERPNext の計算より先に動く。"""
    doc.flags.jp_prepared = True
    if (doc.currency and doc.currency != "JPY") or flt(doc.conversion_rate or 1) != 1:
        frappe.throw("消費税の計算は、通貨が JPY（換算レート 1）の請求書だけで行う", title="消費税")
    if frappe.db.get_value("Company", doc.company, "default_currency", cache=True) != "JPY":
        frappe.throw(f"{doc.company} の通貨が JPY でない", title="消費税")
    if flt(doc.discount_amount) or flt(doc.additional_discount_percentage):
        frappe.throw("請求書全体の値引きは使えない。値引きは明細で、税率ごとに分けて入力する（D12）", title="消費税")
    if doc.taxes_and_charges and not doc.get("taxes"):
        # 税行が空だと、ERPNext はひな型を指定していても明細のテンプレートから外税の税行を作る（§5.6）。ひな型の税行を使う
        doc.append_taxes_from_master()
    linked_return = doc.is_return and doc.return_against
    for item in doc.items:
        # 確定時の税区分を記録する。税額の計算と印刷はこの値を使い、確定後は validate が動かないので変わらない（D15）
        item.set(CATEGORY_FIELD, _prepare_line(doc, item, linked_return) or None)


def _prepare_line(doc, item, linked_return):
    """明細の税区分を決めて検証し、記録する税区分を返す。"""
    if flt(item.get("distributed_discount_amount")) or flt(item.get("mapped_additional_discount_amount")):
        _row_error(item, "請求書全体の値引きを割り振った明細は使えない（D12）")
    day = _delivery_date(doc, item)
    category = _template_category(item.item_tax_template, doc.company)
    if category is False:
        _row_error(item, f"税テンプレート {item.item_tax_template} は、この会社の税区分付きのものではない")
    if category and category not in core.SALES_RATES and category not in core.SALES_UNTAXED:
        _row_error(item, f"仕入の税区分 {category} は売上に使えない")
    if linked_return:
        # 元の請求書の明細の税区分を引き継ぐ。伝票の日付で決め直さない（§5.2）
        if not category:
            _row_error(item, "返品の明細に税テンプレートが無い（元の明細の税区分を引き継ぐ）")
        _call(item, core.sales_category, "taxable", "standard", day)  # 日付の範囲を確かめる
        original = item.get("sales_invoice_item") and frappe.db.get_value(
            "Sales Invoice Item",
            {"name": item.sales_invoice_item, "parent": doc.return_against},
            ["item_tax_template", DELIVERY_FIELD, CATEGORY_FIELD],
            as_dict=True,
        )
        if not original:
            _row_error(item, f"元の請求書 {doc.return_against} の明細と紐づいていない")
        # 元の明細の確定時の税区分を引き継ぐ（記録の前に確定したものはテンプレートの区分）。
        # 元と同じテンプレートなら、その後にテンプレートの区分が変わっていても元の記録を使う
        recorded = original.get(CATEGORY_FIELD) or _template_category(original.item_tax_template, doc.company)
        if item.item_tax_template != original.item_tax_template and category != recorded:
            _row_error(item, "返品の税区分は、元の明細と同じにする（§5.2）")
        if original.get(DELIVERY_FIELD) and getdate(original.get(DELIVERY_FIELD)) != day:
            _row_error(item, "返品の引渡し日は、元の明細の引渡し日と同じにする（§5.2）")
        return recorded
    if category in MANUAL:
        _call(item, core.sales_category, MANUAL[category], "standard", day)
        return category
    kind = _item_kind(item)
    if category == "S08T":
        if _call(item, core.sales_category, "taxable", kind or "standard", day, True) != "S08T":
            _row_error(item, "経過措置（S08T）は、引下げ期間中に引き渡す飲食料品だけに使える")
        return category
    if kind is None:
        _row_error(item, "品目の区分（標準／飲食料品／新聞）が無いので、税区分を決められない")
    expected = _call(item, core.sales_category, "taxable", kind, day)
    if category is None:
        if doc.is_return:
            _row_error(item, "元の請求書に紐づかない返品では、税テンプレートを明示する（§5.2）")
        item.item_tax_template = _template_for(expected, doc.company)
    elif category != expected:
        _row_error(
            item, f"税区分 {category} は、品目の区分と引渡し日 {day} から決まる {expected} と違う"
        )
    return expected


# ---- 2. 税額 ---------------------------------------------------------------------

def _yen(value, label):
    value = flt(value, 6)
    if value != int(value):
        frappe.throw(f"{label} が円の整数でない: {value}", title="消費税")
    return int(value)


def _sales_tax_accounts(company):
    rows = frappe.get_all(
        "Account",
        filters={"company": company, "account_number": ("in", list(core.SALES_ACCOUNTS.values()))},
        fields=["name", "account_number"],
    )
    by_number = {row.account_number: row.name for row in rows}
    return {category: by_number[number] for category, number in core.SALES_ACCOUNTS.items() if number in by_number}


def _line_category(doc, item):
    """計算に使う税区分。prepare の後は記録した値、その前（納品書からの作成など）はテンプレートの区分。"""
    if doc.flags.jp_prepared and item.get(CATEGORY_FIELD):
        return item.get(CATEGORY_FIELD)
    return _template_category(item.item_tax_template, doc.company)


class JapanTaxesAndTotals(calculate_taxes_and_totals):
    """ERPNext の計算の流れを使い、明細ごと・税行ごとの税額だけを core の結果に置き換える。"""

    def calculate(self, ignore_tax_template_validation=False):
        self.jp_accounts = _sales_tax_accounts(self.doc.company)
        self.jp_tax = {}
        return super().calculate(ignore_tax_template_validation)

    def initialize_taxes(self):
        self.jp_check_taxes()
        super().initialize_taxes()
        self.jp_compute()

    def jp_check_taxes(self):
        accounts = set(self.jp_accounts.values())
        inclusive = set()
        for tax in self.doc.get("taxes"):
            if tax.account_head not in accounts or tax.charge_type != "On Net Total":
                frappe.throw(
                    f"税行 {tax.idx}（{tax.account_head}）：売上の請求書の税行は、仮受消費税の科目の「On Net Total」だけにする",
                    title="消費税",
                )
            tax.rate = 0  # 税額は明細の税区分から決める。税行の税率は使わない（§5.6）
            inclusive.add(cint(tax.included_in_print_rate))
        if len(inclusive) > 1:
            frappe.throw("1 枚の請求書に、内税と外税の税行を混ぜない", title="消費税")
        self.jp_inclusive = bool(inclusive and inclusive.pop())
        master = self.doc.get("taxes_and_charges")
        if master and self.doc.get("taxes"):
            rows = frappe.get_all(
                "Sales Taxes and Charges", filters={"parent": master, "parenttype": "Sales Taxes and Charges Template"},
                pluck="included_in_print_rate",
            )
            if rows and {cint(v) for v in rows} != {int(self.jp_inclusive)}:
                frappe.throw(f"税行の内税・外税が、ひな型 {master} と違う", title="消費税")
        present = {tax.account_head for tax in self.doc.get("taxes")}
        for item in self._items:
            category = _line_category(self.doc, item)
            account = self.jp_accounts.get(category)
            if account and account not in present:
                self.doc.append(
                    "taxes",
                    {
                        "charge_type": "On Net Total",
                        "account_head": account,
                        "rate": 0,
                        "description": account.split(" - ")[1] if " - " in account else account,
                        "included_in_print_rate": int(self.jp_inclusive),
                    },
                )
                present.add(account)

    def jp_compute(self):
        lines, categories = [], []
        for item in self._items:
            category = _line_category(self.doc, item)
            if not category:
                if self.doc.flags.jp_prepared:
                    _row_error(item, "税テンプレートが無い")
                # 保存の前（納品書からの作成など）は税区分が未定。保存時に prepare が決めるので、ここでは税 0円とする
                category = "SOUT"
            amount = item.amount if self.jp_inclusive else item.net_amount
            lines.append({"category": category, "amount": _yen(amount, f"明細 {item.idx} の金額")})
            categories.append(category)
        if not lines:
            return
        rounding = ROUNDINGS.get(
            frappe.db.get_value("Company", self.doc.company, ROUNDING_FIELD, cache=True) or "切り捨て"
        )
        result = core.sales_tax(lines, self.jp_inclusive, rounding)
        for item, category, line, share in zip(self._items, categories, lines, result["lines"], strict=True):
            self.jp_tax[id(item)] = (self.jp_accounts.get(category), share["tax"])
            if self.jp_inclusive:
                item.net_amount = line["amount"] - share["tax"]
                item._unrounded_net_amount = item.net_amount
                qty = self.get_billed_qty(item)
                item.net_rate = flt(item.net_amount / qty, item.precision("net_rate")) if qty else item.net_amount
                self._set_in_company_currency(item, ["net_rate", "net_amount"])

    def validate_item_tax_template(self):
        # ERPNext は、品目・品目グループの税テンプレートの一覧から、請求書の日付で有効なものに差し替える。
        # 税区分は引渡し日で決めるので差し替えさせない（§5.1）。使えるか（無効・ほかの会社）の検査だけ残す。
        # 元の請求書に紐づく返品は ERPNext と同じく検査しない（引下げ期間に無効にした S08R の返品を止めない）
        if self.doc.get("is_return") and self.doc.get("return_against"):
            return
        if not self.ignore_tax_template_validation:
            self.validate_item_tax_templates_are_usable()

    def determine_exclusive_rate(self):
        # 内税の本体額は jp_compute で決めた。ERPNext の逆算（明細ごと・小数）は使わない
        return

    def get_current_tax_and_net_amount(self, item, tax, item_tax_map):
        account, amount = self.jp_tax.get(id(item), (None, 0))
        current_tax = float(amount) if tax.account_head == account else 0.0
        current_net = item.net_amount if tax.account_head in item_tax_map else 0.0
        if not tax.get("dont_recompute_tax"):
            rate = self._get_tax_rate(tax, item_tax_map) if tax.account_head == account else 0
            self.set_item_wise_tax(item, tax, rate, current_tax, current_net)
        return current_net, current_tax
