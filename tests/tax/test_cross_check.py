# SPDX-License-Identifier: GPL-3.0-only
"""二重実装の照合。主実装と参照実装に同じ入力を渡し、結果と例外の型を比べる。

参照実装は、主実装を見ずに仕様の文書だけから書かれた（docs/design/tax-core-api.md）。
件数は環境変数 TAX_CROSS_CASES で増やせる。
"""

import itertools
import os
import random
from datetime import date, timedelta

import pytest

from erpnext_japan.tax import core
from tests.reference import tax_reference as reference

CASES = int(os.environ.get("TAX_CROSS_CASES", "3000"))
EDGES = [
    date(2019, 10, 1), date(2023, 10, 1), date(2026, 10, 1), date(2027, 4, 1),
    date(2028, 10, 1), date(2029, 4, 1), date(2030, 10, 1), date(2031, 10, 1),
]
DAYS = [edge + timedelta(days=n) for edge in EDGES for n in (-1, 0, 1)]
KINDS = ["standard", "food", "newspaper", "unknown"]
SALES = ["S10", "S08R", "S08N", "S08T", "S01F", "SEX", "SNT", "SOUT"]
TAXED = ["P10", "P08R", "P08N", "P01F"]
UNTAXED = ["PNT", "POUT", "PRC"]
CREDITS = ["invoice", "transitional", "books", "none"]
RATES = {"P10": 10, "P08R": 8, "P08N": 8, "P01F": 1}


def outcome(module, name, *args):
    try:
        result = getattr(module, name)(*args)
    except (TypeError, ValueError) as error:
        return type(error).__name__
    if isinstance(result, dict) and "warnings" in result:
        result = {**result, "warnings": len(result["warnings"])}
    return result


def same(name, *args):
    ours, theirs = outcome(core, name, *args), outcome(reference, name, *args)
    assert ours == theirs, f"{name}{args}\n主実装: {ours}\n参照実装: {theirs}"
    return ours


def amount(rng):
    value = rng.choice([rng.randint(0, 30), rng.randint(1, 2000), rng.randint(1, 10**9)])
    return -value if rng.random() < 0.3 else value


def test_judgements_all_combinations():
    natures = ["taxable", "export", "exempt", "out_of_scope", "unknown"]
    for args in itertools.product(natures, KINDS, [*DAYS, None], [False, True]):
        same("sales_category", *args)
    for args in itertools.product(KINDS, [10, 8, 1, 0, 5, True, 8.0, "8", None]):
        same("purchase_category", *args)
    for args in itertools.product(KINDS, [*DAYS, None, "2027-04-01"]):
        same("expected_purchase_rate", *args)
    for day in [*DAYS, None, "2027-04-01"]:
        same("transitional_ratio", day)
    for args in itertools.product([*SALES, *TAXED, *UNTAXED, "PIMP", "X", None], [None, *CREDITS, "x"]):
        same("tax_account", *args)


def test_sales_random():
    rng = random.Random(20261223)
    for _ in range(CASES):
        lines = [{"category": rng.choice(SALES), "amount": amount(rng)} for _ in range(rng.randint(1, 8))]
        inclusive, rounding = rng.random() < 0.5, rng.choice(["down", "half_up", "up"])
        result = same("sales_tax", lines, inclusive, rounding)
        assert sum(v["tax"] for v in result["by_category"].values()) == result["total_tax"]
        negated = core.sales_tax([{**line, "amount": -line["amount"]} for line in lines], inclusive, rounding)
        assert negated["grand_total"] == -result["grand_total"]
        assert all(negated["by_category"][c]["tax"] == -v["tax"] for c, v in result["by_category"].items())
        assert [line["tax"] for line in negated["lines"]] == [-line["tax"] for line in result["lines"]]


def test_purchase_random():
    rng = random.Random(20261224)
    accepted = 0
    for _ in range(CASES):
        inclusive = rng.random() < 0.7
        lines = []
        for _ in range(rng.randint(1, 8)):
            if rng.random() < 0.15:
                lines.append({"category": rng.choice(UNTAXED), "amount": amount(rng), "credit": None, "purchase_date": None})
                continue
            credit = rng.choice(CREDITS) if inclusive or rng.random() < 0.05 else "invoice"
            day = rng.choice(DAYS if rng.random() < 0.05 else DAYS[3:])
            lines.append({"category": rng.choice(TAXED), "amount": amount(rng), "credit": credit, "purchase_date": day})
        stated = {}
        for rate in (10, 8, 1):
            members = [x["amount"] for x in lines if x["credit"] == "invoice" and RATES[x["category"]] == rate]
            if members and (not inclusive or rng.random() < 0.5):
                exact = sum(members) * rate // (100 + rate if inclusive else 100)
                stated[rate] = exact + rng.choice([0, 0, 0, 1, -1, 2, -2, 50])
        result = same("purchase_tax", lines, inclusive, stated or None)
        if isinstance(result, str):
            continue
        accepted += 1
        negated = core.purchase_tax(
            [{**line, "amount": -line["amount"]} for line in lines], inclusive, {r: -t for r, t in stated.items()}
        )
        assert [-line["tax"] for line in negated["lines"]] == [line["tax"] for line in result["lines"]]
        assert sum(line["tax"] for line in result["lines"]) == result["total_tax"]
        assert result["total_cost"] + result["total_tax"] == result["grand_total"]
        if inclusive:
            assert result["grand_total"] == sum(line["amount"] for line in lines)
    assert accepted > CASES * 0.6


GOOD = {"category": "P10", "amount": 1100, "credit": "books", "purchase_date": date(2026, 12, 1)}


@pytest.mark.parametrize(
    "name, args",
    [
        ("sales_tax", ([], False, "down")),
        ("sales_tax", ([{"category": "S10", "amount": 1.0}], False, "down")),
        ("sales_tax", ([{"category": "S10", "amount": True}], False, "down")),
        ("sales_tax", ([{"category": "P10", "amount": 1}], False, "down")),
        ("sales_tax", ([{"amount": 1}], False, "down")),
        ("sales_tax", ([{"category": "S10", "amount": 1}], None, "down")),
        ("sales_tax", ([{"category": "S10", "amount": 1}], False, "bankers")),
        ("purchase_tax", ([], True, None)),
        ("purchase_tax", ([{**GOOD, "credit": None}], True, None)),
        ("purchase_tax", ([{**GOOD, "purchase_date": None}], True, None)),
        ("purchase_tax", ([{**GOOD, "category": "PIMP"}], True, None)),
        ("purchase_tax", ([{**GOOD, "category": "PNT"}], True, None)),
        ("purchase_tax", ([GOOD], True, {10: 100})),
        ("purchase_tax", ([GOOD], True, {})),
        ("purchase_tax", ([GOOD], False, None)),
        ("purchase_tax", ([{**GOOD, "credit": "invoice"}], False, None)),
        ("purchase_tax", ([{**GOOD, "credit": "invoice"}], True, {10: 1.0})),
        ("purchase_tax", ([{**GOOD, "credit": "invoice"}], True, {5: 1})),
        ("purchase_tax", ([{**GOOD, "credit": "invoice", "amount": 0}], True, {10: 1})),
        ("purchase_tax", ([{"category": "PNT", "amount": 500}], False, None)),
        *[("purchase_tax", ([{**GOOD, "credit": "invoice"}], True, bad)) for bad in (0, False, "", [], [(10, 100)])],
        # 計算値が 0円で、最初の要素が負の例
        ("sales_tax", ([{"category": c, "amount": a} for c, a in (("S08N", -1), ("S08R", 24), ("S08T", -13))], True, "down")),
        # 記載された税額が計算値と違う例
        ("purchase_tax", ([{**GOOD, "credit": "invoice", "amount": a} for a in (1, 10999)], True, {10: 1050})),
        ("purchase_tax", ([{**GOOD, "credit": "invoice", "amount": a} for a in (1000, 1005)], True, {10: 183})),
        ("purchase_tax", ([{**GOOD, "credit": "invoice", "amount": a} for a in (1, 2, 1003)], True, {10: 90})),
        ("purchase_tax", ([{**GOOD, "credit": "invoice", "amount": a} for a in (19, -34)], False, {10: 0})),
    ],
)
def test_edge_inputs(name, args):
    same(name, *args)


def test_monthly_random():
    rng = random.Random(20261228)
    names = ["甲商店", "乙商店", "Alpha", "beta", "あ"]
    starts = [date(2025, 4, 1), date(2026, 9, 30), date(2026, 10, 1), date(2027, 4, 1)]
    for _ in range(CASES):
        sales = {c: rng.choice([rng.randint(-10**6, 10**9), rng.randint(0, 10**10), 0]) for c in rng.sample(SALES, rng.randint(0, 8))}
        transitional = {n: rng.choice([10**8, 10**8 + 1, 10**9, 10**9 + 1, rng.randint(0, 2 * 10**9)]) for n in rng.sample(names, rng.randint(0, 5))}
        same("monthly_tax_check", sales, rng.choice([1, 5, 7, 12, 0, 13, True]), rng.choice(starts), transitional)


def test_closing_random():
    rng = random.Random(20261229)
    sales_accounts = ["2150", "2151", "2152", "2153", "2154"]
    purchase_accounts = ["1170", "1171", "1172", "1173", "1174", "1175", "1176", "1177"]
    for _ in range(CASES):
        sales = {a: amount(rng) for a in rng.sample(sales_accounts, rng.randint(0, 5))}
        purchase = {a: amount(rng) for a in rng.sample(purchase_accounts, rng.randint(0, 8))}
        by_rate = {r: amount(rng) for r in rng.sample([10, 8, 1], rng.randint(0, 3))}
        tax = rng.choice([amount(rng), sum(sales.values()) - sum(purchase.values()) + rng.randint(-20000, 20000)])
        same("tax_closing", sales, purchase, rng.choice([0, amount(rng)]), tax, by_rate)
    for args in (({"2155": 1}, {}, 0, 0, {}), ({}, {"1178": 1}, 0, 0, {}), ({}, {}, 0, 0, {5: 1}),
                 ({}, {}, True, 0, {}), ([], {}, 0, 0, {}), ({"2150": 1.5}, {}, 0, 0, {})):
        same("tax_closing", *args)
