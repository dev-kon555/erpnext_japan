# SPDX-License-Identifier: GPL-3.0-only
"""科目表と税テンプレートの定義が、設計文書の表と一致することを確かめる。"""

import re
from pathlib import Path

from erpnext_japan.accounting import chart
from erpnext_japan.tax import core

DESIGN = Path(__file__).parents[2] / "docs" / "design"
SPECIAL = {"—": "", "元の売上の税区分": "S-ORIG", "元の仕入の税区分": "P-ORIG"}


def table_rows(name, pattern):
    for line in (DESIGN / name).read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if line.startswith("|") and re.fullmatch(pattern, cells[0]):
            yield cells


def designed_accounts():
    result = {}
    for cells in table_rows("chart-of-accounts.md", r"\d{4}"):
        if len(cells) == 6:
            code, name, _, account_type, tax, _ = cells
        elif len(cells) == 5:  # §2.5 には「区分」の列が無い
            code, name, account_type, tax, _ = cells
        else:  # §2 の親科目の表
            continue
        assert code not in result
        result[code] = (name, account_type, SPECIAL.get(tax, tax))
    return result


def test_accounts_match_design():
    actual = {
        row["code"]: (row["name"], row["account_type"], row["tax_category"])
        for row in chart.accounts()
        if row["code"] not in chart.ROOT_TYPES
    }
    assert len(actual) == 135
    assert actual == designed_accounts()


def test_roots_match_design():
    designed = {cells[0]: (cells[1], cells[2]) for cells in table_rows("chart-of-accounts.md", r"\d{4}") if len(cells) == 3}
    actual = {row["code"]: (row["name"], row["root_type"]) for row in chart.accounts() if not row["parent"]}
    assert actual == designed


def test_tree_follows_code_order():
    rows = chart.accounts()
    codes = [row["code"] for row in rows]
    assert codes == sorted(set(codes))
    groups = {row["code"] for row in rows if row["is_group"]}
    assert groups == set(chart.ROOT_TYPES) | {"1100", "1500", "1900", "2100", "2500"}
    for row in rows:
        if not row["parent"]:
            continue
        # 親は、自分より前にある同じ帯の親科目のうち、いちばん近いもの
        candidates = {code for code in groups if code < row["code"]}
        if row["is_group"]:
            candidates &= set(chart.ROOT_TYPES)
        assert row["parent"] == max(candidates), row["code"]


def test_categories_are_known():
    known = {"", *chart.SALES_CATEGORIES, *chart.PURCHASE_CATEGORIES, *chart.ORIGINAL_CATEGORIES}
    assert {row["tax_category"] for row in chart.accounts()} <= known


def test_company_defaults_match_design():
    designed = {
        cells[0].strip("`"): (cells[1], cells[2]) for cells in table_rows("chart-of-accounts.md", r"`[a-z_]+_account`")
    }
    ledgers = {row["code"]: row["name"] for row in chart.accounts() if not row["is_group"]}
    assert {field: (code, ledgers[code]) for field, code in chart.COMPANY_DEFAULTS.items()} == designed


def test_tax_goes_to_the_right_account():
    # 設計文書 §2.1・§2.2 の用途欄から書き写した対応
    expected = {
        "S10": "2150", "S08R": "2151", "S08N": "2152", "S08T": "2153", "S01F": "2154",
        "P10": "1170", "P08R": "1171", "P08N": "1172", "P01F": "1173",
    }  # fmt: skip
    charged = {
        category: [code for code, rate in rates.items() if rate]
        for category, (_, rates) in chart.item_tax_templates().items()
    }
    assert {category: codes[0] for category, codes in charged.items() if codes} == expected


def test_item_tax_templates_match_design():
    designed = {}
    for cells in table_rows("tax-categories.md", r"[SP][0-9A-Z]{2,4}"):
        designed.setdefault(cells[0], (cells[1], cells[2]))
    templates = chart.item_tax_templates()
    assert set(templates) == set(designed)
    names = {row["code"]: row["name"] for row in chart.accounts()}
    for category, (label, rate) in designed.items():
        title, rates = templates[category]
        assert title == f"{category} {label}"
        charged = {code: value for code, value in rates.items() if value}
        if rate.endswith("%") and rate not in ("0%",) and "/" not in rate:
            (code, value), = charged.items()
            assert f"{value}%" == rate
            assert names[code].startswith("仮受消費税" if category.startswith("S") else "仮払消費税")
        else:  # 免税・非課税・不課税・輸入・特定課税仕入れ
            assert charged == {}


def test_templates_cover_every_tax_row():
    rows = {t["doctype"][0]: set(t["accounts"]) for t in chart.tax_charge_templates()}
    for category, (_, rates) in chart.item_tax_templates().items():
        assert set(rates) == rows[category[0]]
    assert {*core.SALES_ACCOUNTS.values()} == rows["S"]
    assert {*core.PURCHASE_ACCOUNTS.values(), *core.TRANSITIONAL_ACCOUNTS.values()} == rows["P"]
