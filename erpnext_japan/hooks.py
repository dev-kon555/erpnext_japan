# SPDX-License-Identifier: GPL-3.0-only
app_name = "erpnext_japan"
app_title = "ERPNext Japan"
app_publisher = "erpnext_japan contributors"
app_description = "ERPNext の日本向けアプリ（作成中）"
app_license = "gpl-3.0"
required_apps = ["erpnext"]

after_install = [
    "erpnext_japan.accounting.setup.create_fields",
    "erpnext_japan.printing.ensure_chromium",
]
after_migrate = [
    "erpnext_japan.accounting.setup.create_fields",
    "erpnext_japan.accounting.setup.add_missing_accounts",
    "erpnext_japan.accounting.setup.record_existing_tax_categories",
    "erpnext_japan.printing.ensure_chromium",
]

doc_events = {
    "Company": {
        "before_insert": "erpnext_japan.accounting.setup.before_company_insert",
        "before_validate": "erpnext_japan.accounting.setup.clear_marker",
        "after_insert": "erpnext_japan.accounting.setup.after_company_insert",
        "on_update": "erpnext_japan.accounting.setup.on_company_update",
    },
    # 消費税の期末振替が済むまで、期末の Period Closing Voucher を確定させない（決定記録 D19）
    "Period Closing Voucher": {
        "before_submit": "erpnext_japan.tax.closing.check_period_closing",
    },
    "Journal Entry": {
        "validate": "erpnext_japan.tax.closing.check_closing_entry",
        "before_submit": "erpnext_japan.tax.closing.check_closing_entry",
    },
}

# 売上請求書の消費税（税ロジック。erpnext_japan/tax/sales_invoice.py）
override_doctype_class = {
    "Sales Invoice": "erpnext_japan.tax.sales_invoice.JapanSalesInvoice",
    "Purchase Invoice": "erpnext_japan.tax.purchase_invoice.JapanPurchaseInvoice",
}

# 適格請求書の印刷書式「JP Qualified Invoice」が使う（税ロジック。erpnext_japan/tax/invoice_print.py）
jinja = {"methods": ["erpnext_japan.tax.invoice_print.qualified_invoice"]}

override_whitelisted_methods = {
    "erpnext.accounts.doctype.account.chart_of_accounts.chart_of_accounts.get_charts_for_country": (
        "erpnext_japan.accounting.setup.get_charts_for_country"
    ),
    "erpnext.accounts.utils.get_coa": "erpnext_japan.accounting.setup.get_coa",
}
