# SPDX-License-Identifier: GPL-3.0-only
"""MCP サーバが起動時に使う、狭い読み取りの窓口（決定記録 D20）。

道具ごとに「この利用者が使えるか」だけを真偽で返す。理由や役割の一覧、会社の情報は返さない。
ERPNext 側の各関数も、それぞれ権限を確かめる（二重の確認）。
"""

import frappe

from erpnext_japan.tax.closing import MANAGER


@frappe.whitelist()
def capabilities():
    roles = set(frappe.get_roles())
    return {
        "get_monthly_tax_check": bool(frappe.has_permission("GL Entry", "read")),
        "close_consumption_tax": MANAGER in roles and bool(frappe.has_permission("Journal Entry", "submit")),
    }
