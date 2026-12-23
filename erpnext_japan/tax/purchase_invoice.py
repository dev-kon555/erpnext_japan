# SPDX-License-Identifier: GPL-3.0-only
"""仕入請求書への消費税の組み込み（税ロジック）。

規則：docs/design/tax-categories.md §3.1・§5.1・§5.3、決定記録 D6・D9・D10・D11・D13。
勘定科目表「日本（erpnext_japan）」の会社の仕入請求書だけを対象にし、ほかは ERPNext の標準のまま。

1. 明細ごとに、仕入日・品目の区分・売り手の税率から税区分を、仕入先から控除区分の既定値を決めて検証する。
2. 税額は core.purchase_tax で計算する。「適格」は記載された税額を使い、経過措置は割合の分だけを
   仮払消費税にして、残りは本体（仕入・経費・資産）に含める。
"""

import re

import frappe
from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import PurchaseInvoice
from erpnext.controllers.taxes_and_totals import calculate_taxes_and_totals
from frappe.utils import cint, flt, getdate

from erpnext_japan.accounting import chart as chart_definition
from erpnext_japan.tax import core
from erpnext_japan.tax.sales_invoice import _call, _item_kind, _row_error, _template_category, _template_for, _yen

DATE_FIELD = "jp_purchase_date"
CREDIT_FIELD = "jp_credit"
NOTE_FIELD = "jp_credit_note"
CATEGORY_FIELD = "jp_tax_category"  # 明細の「確定時の税区分」（D15）
STATED_FIELD = "jp_stated_taxes"
OVERSEAS_FIELD = "jp_overseas"

CREDITS = {"適格": "invoice", "経過措置": "transitional", "帳簿のみ": "books", "控除不可": "none"}
CREDIT_LABELS = {code: label for label, code in CREDITS.items()}
REGISTRATION = re.compile(r"^T\d{13}$")


def applies(doc):
    return (
        doc.doctype == "Purchase Invoice"
        and frappe.db.get_value("Company", doc.company, "chart_of_accounts", cache=True)
        == chart_definition.CHART_NAME
    )


class JapanPurchaseInvoice(PurchaseInvoice):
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
        JapanPurchaseTaxes(self)


# ---- 1. 税区分と控除区分 -------------------------------------------------------------

def _warn(doc, message):
    shown = doc.flags.jp_warnings = doc.flags.jp_warnings or set()
    if message not in shown:
        shown.add(message)
        frappe.msgprint(message, title="消費税", indicator="orange")


def _default_credit(doc, item):
    overseas, registration = frappe.db.get_value("Supplier", doc.supplier, [OVERSEAS_FIELD, "tax_id"]) or (0, None)
    if cint(overseas):
        _row_error(item, "国外の仕入先なので控除区分の既定値は無い。明細で選ぶ（tax-categories.md §3.1）")
    return "invoice" if REGISTRATION.match((registration or "").strip()) else "transitional"


def _check_stated(doc):
    seen = set()
    for row in doc.get(STATED_FIELD) or []:
        rate = cint(row.rate)
        if rate in seen:
            frappe.throw(f"記載された税額で、税率 {rate}% が 2 行ある", title="消費税")
        seen.add(rate)
        _yen(row.tax, f"記載された税額（{rate}%）")


def _check_receipt_cost(doc, item, credit, day):
    """在庫を更新しない請求書の在庫品・固定資産で、控除できない分があると、取得価額に入らない（D13 の 10）。

    受領書が先でも後でも、評価額は受領書（標準の計算）で決まり、請求書の本体額との差は受領済未請求に残る。
    """
    if doc.update_stock or not item.item_code:
        return
    stock, asset = frappe.db.get_value("Item", item.item_code, ["is_stock_item", "is_fixed_asset"], cache=True) or (0, 0)
    if not (cint(stock) or cint(asset)):
        return
    partial = credit == "none" or (credit == "transitional" and core.transitional_ratio(day) < 100)
    if partial and not cint(frappe.db.get_single_value("Buying Settings", "set_landed_cost_based_on_purchase_invoice_rate")):
        _row_error(
            item,
            "在庫を更新しない請求書の在庫品・固定資産で、控除できない消費税を取得価額に入れられない。"
            "請求書で在庫を受け入れる（在庫の更新）か、購買設定の「Set Landed Cost Based on Purchase Invoice Rate」を有効にする（D13）",
        )


def prepare(doc):
    """保存の前に、明細の税区分と控除区分を決めて検証する。ERPNext の計算より先に動く。"""
    doc.flags.jp_prepared = True
    if (doc.currency and doc.currency != "JPY") or flt(doc.conversion_rate or 1) != 1:
        frappe.throw("消費税の計算は、通貨が JPY（換算レート 1）の請求書だけで行う", title="消費税")
    if frappe.db.get_value("Company", doc.company, "default_currency", cache=True) != "JPY":
        frappe.throw(f"{doc.company} の通貨が JPY でない", title="消費税")
    if flt(doc.discount_amount) or flt(doc.additional_discount_percentage):
        frappe.throw("請求書全体の値引きは使えない。値引きは明細で、税率ごとに分けて入力する（D12）", title="消費税")
    if doc.taxes_and_charges and not doc.get("taxes"):
        doc.append_taxes_from_master()  # 明細のテンプレートから外税の税行を作らせない（§5.6）
    _check_stated(doc)
    linked_return = doc.is_return and doc.return_against
    for item in doc.items:
        if flt(item.get("distributed_discount_amount")) or flt(item.get("mapped_additional_discount_amount")):
            _row_error(item, "請求書全体の値引きを割り振った明細は使えない（D12）")
        category = _template_category(item.item_tax_template, doc.company)
        if category is False:
            _row_error(item, f"税テンプレート {item.item_tax_template} は、この会社の税区分付きのものではない")
        if category and category not in core.PURCHASE_RATES and category not in core.PURCHASE_UNTAXED:
            if category == "PIMP":
                _row_error(item, "輸入消費税（PIMP）は仕入請求書では扱わない（v0.1 は未対応）")
            _row_error(item, f"売上の税区分 {category} は仕入に使えない")
        credit = CREDITS.get(item.get(CREDIT_FIELD) or "")
        if linked_return:
            # 紐づく返品は、課税・非課税等の判断も含めて元の確定時の税区分で行う（テンプレートの区分が後で変わっても）
            category = _return_category(doc, item, category)
        if category in core.PURCHASE_UNTAXED:
            if credit:
                _row_error(item, f"{category} に控除区分は付けない")
            item.set(NOTE_FIELD, None)
            item.set(CATEGORY_FIELD, category)  # 確定時の税区分（D15）
            continue
        if not item.get(DATE_FIELD) and item.get("purchase_receipt"):
            # 受領書から作った明細は、受領書の日付を引き継ぐ（tax-categories.md §5.1 の 2）
            item.set(DATE_FIELD, frappe.db.get_value("Purchase Receipt", item.purchase_receipt, "posting_date"))
        if not item.get(DATE_FIELD):
            _row_error(item, "仕入日が無い。請求書の日付では代用しない（tax-categories.md §5.1 の 3）")
        day = getdate(item.get(DATE_FIELD))
        if linked_return:
            _check_return_line(doc, item, credit, day)
        else:
            category = _check_category(doc, item, category, day)
            if not credit:
                if doc.is_return:
                    _row_error(item, "元の請求書に紐づかない返品では、控除区分を明示する")
                credit = _default_credit(doc, item)
                item.set(CREDIT_FIELD, CREDIT_LABELS[credit])
        if credit == "transitional":
            if cint(frappe.db.get_value("Supplier", doc.supplier, OVERSEAS_FIELD)):
                _warn(doc, f"明細 {item.idx}：国外の仕入先に「経過措置」を選んでいる。国外事業者の消費者向けネット系サービスには使えない")
            ratio = _call(item, core.transitional_ratio, day)
            item.set(NOTE_FIELD, f"{ratio}%控除対象" if ratio else "控除不可（経過措置の期間終了）")
        else:
            item.set(NOTE_FIELD, None)
        _check_receipt_cost(doc, item, credit, day)  # 割合の日付の検査（_call）の後に置く
        item.set(CATEGORY_FIELD, category)  # 確定時の税区分。計算はこの値を使い、確定後は変わらない（D15）


def _check_category(doc, item, category, day):
    kind = _item_kind(item)
    if kind is None:
        _row_error(item, "品目の区分（標準／飲食料品／新聞）が無いので、税区分を決められない")
    expected_rate = _call(item, core.expected_purchase_rate, kind, day)
    if category is None:
        if doc.is_return:
            _row_error(item, "元の請求書に紐づかない返品では、税テンプレートを明示する（§5.2）")
        category = _call(item, core.purchase_category, kind, expected_rate)
        item.item_tax_template = _template_for(category, doc.company)
        return category
    seller_rate = core.PURCHASE_RATES[category]
    if _call(item, core.purchase_category, kind, seller_rate) != category:
        _row_error(item, f"税区分 {category} は、品目の区分と合わない")
    if seller_rate != expected_rate:
        # 売り手の税率を優先し、警告だけ出す（§5.1 の 4、引下げＱ＆Ａ 問1-4）
        _warn(doc, f"明細 {item.idx}：売り手の税率 {seller_rate}% は、仕入日 {day} から決まる {expected_rate}% と違う")
    return category


def _original_line(doc, item):
    original = item.get("purchase_invoice_item") and frappe.db.get_value(
        "Purchase Invoice Item",
        {"name": item.purchase_invoice_item, "parent": doc.return_against},
        ["item_tax_template", CREDIT_FIELD, DATE_FIELD, CATEGORY_FIELD],
        as_dict=True,
    )
    if not original:
        _row_error(item, f"元の請求書 {doc.return_against} の明細と紐づいていない")
    return original


def _return_category(doc, item, category):
    """紐づく返品の税区分：元の確定時の税区分（記録が無ければ元のテンプレートの区分）を引き継ぐ（§5.2、D15）。

    元と同じテンプレートなら、その後にテンプレートの区分が変わっていても元の記録を使う。
    別のテンプレートに変えて区分が違えば止める。
    """
    original = _original_line(doc, item)
    recorded = original.get(CATEGORY_FIELD) or _template_category(original.item_tax_template, doc.company)
    if item.item_tax_template != original.item_tax_template and category != recorded:
        _row_error(item, "返品の税区分は、元の明細と同じにする（§5.2）")
    if recorded not in core.PURCHASE_RATES and recorded not in core.PURCHASE_UNTAXED:
        _row_error(item, f"元の明細の税区分 {recorded} は仕入の税区分ではない")
    return recorded


def _check_return_line(doc, item, credit, day):
    """元の請求書に紐づく返品は、控除区分・仕入日を元の明細から引き継ぐ（§5.2）。"""
    original = _original_line(doc, item)
    if CREDITS.get(original.get(CREDIT_FIELD) or "") != credit:
        _row_error(item, "返品の控除区分は、元の明細と同じにする（§5.2）")
    if original.get(DATE_FIELD) and getdate(original.get(DATE_FIELD)) != day:
        _row_error(item, "返品の仕入日は、元の明細と同じにする（§5.2）")


# ---- 2. 税額 ---------------------------------------------------------------------

def _purchase_tax_accounts(company):
    numbers = set(chart_definition.PURCHASE_TAX_ACCOUNTS)
    rows = frappe.get_all(
        "Account", filters={"company": company, "account_number": ("in", list(numbers))}, fields=["name", "account_number"]
    )
    return {row.account_number: row.name for row in rows}


class JapanPurchaseTaxes(calculate_taxes_and_totals):
    """ERPNext の計算の流れを使い、明細ごと・税行ごとの税額と本体額を core の結果に置き換える。"""

    def calculate(self, ignore_tax_template_validation=False):
        self.jp_accounts = _purchase_tax_accounts(self.doc.company)
        self.jp_tax = {}
        return super().calculate(ignore_tax_template_validation)

    def validate_item_tax_template(self):
        # 請求書の日付でテンプレートを差し替えさせない（§5.1、D12 の 5a）。紐づく返品は ERPNext と同じく検査しない
        if self.doc.get("is_return") and self.doc.get("return_against"):
            return
        if not self.ignore_tax_template_validation:
            self.validate_item_tax_templates_are_usable()

    def initialize_taxes(self):
        self.jp_lines = self.jp_collect()
        self.jp_check_taxes()
        super().initialize_taxes()
        self.jp_compute()

    def jp_collect(self):
        lines = []
        for item in self._items:
            category = (self.doc.flags.jp_prepared and item.get(CATEGORY_FIELD)) or _template_category(
                item.item_tax_template, self.doc.company
            )
            if not category:
                if self.doc.flags.jp_prepared:
                    _row_error(item, "税テンプレートが無い")
                category = "POUT"  # 保存の前（発注書からの作成など）は未定。保存時に prepare が決める
            credit = CREDITS.get(item.get(CREDIT_FIELD) or "") if category in core.PURCHASE_RATES else None
            if category in core.PURCHASE_RATES and not credit:
                if self.doc.flags.jp_prepared:
                    _row_error(item, "控除区分が無い")
                category, credit = "POUT", None
            day = getdate(item.get(DATE_FIELD)) if item.get(DATE_FIELD) else None
            account = None
            if category in core.PURCHASE_RATES:
                number = core.tax_account(category, credit)
                account = number and self.jp_accounts.get(number)
                if number and not account:
                    frappe.throw(f"{self.doc.company} に科目 {number} が無い", title="消費税")
            lines.append({"category": category, "credit": credit, "purchase_date": day, "account": account})
        return lines

    def jp_check_taxes(self):
        accounts = set(self.jp_accounts.values())
        inclusive = set()
        for tax in self.doc.get("taxes"):
            if (
                tax.account_head not in accounts
                or tax.charge_type != "On Net Total"
                or tax.category != "Total"
                or tax.add_deduct_tax != "Add"
            ):
                frappe.throw(
                    f"税行 {tax.idx}（{tax.account_head}）：仕入の請求書の税行は、仮払消費税の科目の「On Net Total」「Total」「Add」だけにする",
                    title="消費税",
                )
            tax.rate = 0  # 税額は明細の税区分と控除区分から決める（§5.6）
            inclusive.add(cint(tax.included_in_print_rate))
        if len(inclusive) > 1:
            frappe.throw("1 枚の請求書に、内税と外税の税行を混ぜない", title="消費税")
        self.jp_inclusive = bool(inclusive and inclusive.pop())
        master = self.doc.get("taxes_and_charges")
        if master and self.doc.get("taxes"):
            rows = frappe.get_all(
                "Purchase Taxes and Charges",
                filters={"parent": master, "parenttype": "Purchase Taxes and Charges Template"},
                pluck="included_in_print_rate",
            )
            if rows and {cint(v) for v in rows} != {int(self.jp_inclusive)}:
                frappe.throw(f"税行の内税・外税が、ひな型 {master} と違う", title="消費税")
        present = {tax.account_head for tax in self.doc.get("taxes")}
        for line in self.jp_lines:
            account = line["account"]
            if account and account not in present:
                self.doc.append(
                    "taxes",
                    {
                        "charge_type": "On Net Total",
                        "account_head": account,
                        "rate": 0,
                        "category": "Total",
                        "add_deduct_tax": "Add",
                        "description": account.split(" - ")[1] if " - " in account else account,
                        "included_in_print_rate": int(self.jp_inclusive),
                    },
                )
                present.add(account)

    def jp_compute(self):
        if not self._items:
            return
        lines = []
        for item, line in zip(self._items, self.jp_lines, strict=True):
            amount = item.amount if self.jp_inclusive else item.net_amount
            lines.append(
                {
                    "category": line["category"],
                    "amount": _yen(amount, f"明細 {item.idx} の金額"),
                    "credit": line["credit"],
                    "purchase_date": line["purchase_date"],
                }
            )
        stated = {cint(row.rate): _yen(row.tax, "記載された税額") for row in self.doc.get(STATED_FIELD) or []}
        for rate, tax in stated.items():
            amounts = [
                line["amount"]
                for line in lines
                if line["credit"] == "invoice" and core.PURCHASE_RATES.get(line["category"]) == rate
            ]
            total = sum(amounts)
            # 「適格」の明細が無い税率は core が止める。明細があって合計が 0円なら、0円でない税額は誤り
            if tax * total < 0 or (amounts and tax and not total):
                # 返品に元の請求書の正の税額をそのまま入れると、仮払消費税が逆符号になる
                frappe.throw(
                    f"記載された税額（{rate}%）が、その税率の「適格」の明細の金額の合計と符号が逆か、合計が 0円なのに 0円でない"
                    "（返品では、返還インボイスの税額を負の値で入力する）",
                    title="消費税",
                )
        try:
            result = core.purchase_tax(lines, self.jp_inclusive, stated or None)
        except (TypeError, ValueError) as error:
            hint = "" if self.jp_inclusive else "（経過措置・帳簿のみ・控除不可を含む請求書や、税額の記載が無い請求書は、ひな型「消費税・仕入（内税）」を選んで税込で入力する）"
            frappe.throw(f"消費税を計算できない：{error}{hint}", title="消費税")
        for message in result["warnings"]:
            _warn(self.doc, message)
        for item, line, share in zip(self._items, self.jp_lines, result["lines"], strict=True):
            self.jp_tax[id(item)] = (line["account"], share["tax"], core.PURCHASE_RATES.get(line["category"], 0))
            if self.jp_inclusive:
                # 控除できない分は本体に含める（§3.1）。本体額 ＝ 税込額 − 仮払消費税
                item.net_amount = share["cost"]
                item._unrounded_net_amount = item.net_amount
                qty = self.get_billed_qty(item)
                item.net_rate = flt(item.net_amount / qty, item.precision("net_rate")) if qty else item.net_amount
                self._set_in_company_currency(item, ["net_rate", "net_amount"])

    def determine_exclusive_rate(self):
        return  # 内税の本体額は jp_compute で決めた

    def get_current_tax_and_net_amount(self, item, tax, item_tax_map):
        account, amount, rate = self.jp_tax.get(id(item), (None, 0, 0))
        current_tax = float(amount) if tax.account_head == account else 0.0
        current_net = item.net_amount if tax.account_head in item_tax_map else 0.0
        if not tax.get("dont_recompute_tax"):
            # 内訳の税率は売り手の税率（経過措置の科目でも同じ）
            self.set_item_wise_tax(item, tax, rate if tax.account_head == account else 0, current_tax, current_net)
        return current_net, current_tax
