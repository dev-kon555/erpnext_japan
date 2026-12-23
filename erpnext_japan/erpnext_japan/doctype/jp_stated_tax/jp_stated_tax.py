# SPDX-License-Identifier: GPL-3.0-only
from frappe.model.document import Document


class JPStatedTax(Document):
    """仕入請求書に記載された、税率ごとの消費税額（行があれば「記載あり」）。"""
