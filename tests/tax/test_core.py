# SPDX-License-Identifier: GPL-3.0-only
"""設計文書と国税庁の記載例による、主実装のテスト。"""

from datetime import date, datetime

import pytest

from erpnext_japan.tax import core

D = date(2026, 12, 1)


def sale(*pairs, inclusive=False, rounding="down"):
    return core.sales_tax([{"category": c, "amount": a} for c, a in pairs], inclusive, rounding)


def buy(category, amount, credit, day=D):
    return {"category": category, "amount": amount, "credit": credit, "purchase_date": day}


@pytest.mark.parametrize(
    "day, transitional, expected",
    [
        (date(2027, 3, 31), False, "S08R"),
        (date(2027, 3, 31), True, "S08R"),
        (date(2027, 4, 1), False, "S01F"),
        (date(2027, 4, 1), True, "S08T"),
        (date(2029, 3, 31), False, "S01F"),
        (date(2029, 4, 1), False, "S08R"),
        (date(2029, 4, 1), True, "S08R"),
    ],
)
def test_food_by_delivery_date(day, transitional, expected):
    assert core.sales_category("taxable", "food", day, transitional) == expected


def test_nature_comes_before_item_kind():
    day = date(2027, 5, 1)
    assert core.sales_category("export", "food", day) == "SEX"
    assert core.sales_category("exempt", "standard", day) == "SNT"
    assert core.sales_category("out_of_scope", "newspaper", day) == "SOUT"
    assert core.sales_category("taxable", "newspaper", day) == "S08N"
    assert core.sales_category("taxable", "standard", day, True) == "S10"


@pytest.mark.parametrize(
    "day, ratio",
    [
        (date(2023, 10, 1), 80), (date(2026, 9, 30), 80),
        (date(2026, 10, 1), 70), (date(2028, 9, 30), 70),
        (date(2028, 10, 1), 50), (date(2030, 9, 30), 50),
        (date(2030, 10, 1), 30), (date(2031, 9, 30), 30),
        (date(2031, 10, 1), 0),
    ],
)
def test_transitional_ratio(day, ratio):
    assert core.transitional_ratio(day) == ratio


def test_design_6_1_exclusive():
    lines = [("S08R", 294), ("S08R", 77), ("S10", 861), ("S10", 45)]
    half = sale(*lines, rounding="half_up")
    assert (half["by_rate"][8]["tax"], half["by_rate"][10]["tax"], half["grand_total"]) == (30, 91, 1398)
    down = sale(*lines)
    assert (down["by_rate"][8]["tax"], down["by_rate"][10]["tax"], down["grand_total"]) == (29, 90, 1396)


def test_nta_q57_inclusive():
    result = sale(("S10", 60000), ("S08R", 40000), inclusive=True)
    assert (result["by_rate"][10]["tax"], result["by_rate"][8]["tax"]) == (5454, 2962)
    assert (result["total_tax"], result["grand_total"]) == (8416, 100000)


def test_nta_food_cut_examples():
    assert sale(("S01F", 40000), ("S10", 10000))["grand_total"] == 51400
    result = sale(("S01F", 20000), ("S08R", 40000), ("S10", 50000))
    assert (result["total_tax"], result["grand_total"]) == (8400, 118400)


def test_design_6_4_same_rate_is_rounded_once():
    result = sale(("S08T", 160), ("S08N", 199))
    assert result["by_rate"][8] == {"amount": 359, "tax": 28}
    assert result["by_category"]["S08T"]["tax"] == 12
    assert result["by_category"]["S08N"]["tax"] == 16


def test_full_return_cancels():
    lines = [("S08T", 160), ("S08N", 199), ("S10", 333), ("SNT", 50)]
    for inclusive in (True, False):
        for rounding in ("down", "half_up", "up"):
            plus = sale(*lines, inclusive=inclusive, rounding=rounding)
            minus = sale(*[(c, -a) for c, a in lines], inclusive=inclusive, rounding=rounding)
            assert minus["grand_total"] == -plus["grand_total"]
            assert {c: -v["tax"] for c, v in minus["by_category"].items()} == {
                c: v["tax"] for c, v in plus["by_category"].items()
            }


def test_design_6_5_transitional_purchases():
    result = core.purchase_tax([buy("P10", 110000, "transitional")], True)
    assert result["lines"] == [{"tax": 7000, "cost": 103000}]
    result = core.purchase_tax([buy("P01F", 10100, "transitional", date(2027, 5, 1))], True)
    assert result["lines"] == [{"tax": 70, "cost": 10030}]


def test_ratio_change_within_one_invoice():
    result = core.purchase_tax(
        [buy("P10", 11000, "transitional", date(2026, 9, 30)), buy("P10", 11000, "transitional", date(2026, 10, 1))],
        True,
    )
    assert [line["tax"] for line in result["lines"]] == [800, 700]


def test_stated_tax_wins_and_warns():
    result = core.purchase_tax([buy("P10", 1099, "invoice")], True, {10: 100})
    assert (result["total_tax"], result["warnings"]) == (100, [])
    result = core.purchase_tax([buy("P10", 1000, "invoice")], False, {10: 102})
    assert (result["total_tax"], result["grand_total"], len(result["warnings"])) == (102, 1102, 1)


def test_expired_ratio_and_not_deductible():
    result = core.purchase_tax(
        [buy("P10", 1100, "transitional", date(2031, 10, 1)), buy("P10", 1100, "none"), buy("P10", 1100, "books")], True
    )
    assert [line["tax"] for line in result["lines"]] == [0, 0, 100]
    assert len(result["warnings"]) == 1


@pytest.mark.parametrize(
    "call, error",
    [
        (lambda: sale(("S10", 1.5)), TypeError),
        (lambda: sale(("S10", True)), TypeError),
        (lambda: sale(("P10", 1)), ValueError),
        (lambda: core.sales_tax([], False), ValueError),
        (lambda: sale(("S10", 1), rounding="bankers"), ValueError),
        (lambda: core.sales_category("taxable", "food", None), ValueError),
        (lambda: core.sales_category("taxable", "food", datetime(2027, 4, 1)), TypeError),
        (lambda: core.transitional_ratio(date(2023, 9, 30)), ValueError),
        (lambda: core.purchase_category("standard", 8), ValueError),
        (lambda: core.purchase_tax([buy("P10", 1, None)], True), ValueError),
        (lambda: core.purchase_tax([buy("P10", 1, "books", None)], True), ValueError),
        (lambda: core.purchase_tax([buy("P10", 1, "books")], False), ValueError),
        (lambda: core.purchase_tax([buy("P10", 1, "invoice")], False), ValueError),
        (lambda: core.purchase_tax([buy("P10", 1, "books")], True, {10: 0}), ValueError),
        (lambda: core.purchase_tax([buy("PIMP", 1, None)], True), ValueError),
        (lambda: core.purchase_tax([buy("P10", 0, "invoice")], True, {10: 1}), ValueError),
        (lambda: core.purchase_tax([buy("P10", 1100, "invoice")], True, 0), TypeError),
        (lambda: core.purchase_category("food", 8.0), ValueError),
        (lambda: core.sales_category("taxable", "standard", date(2019, 9, 30)), ValueError),
        (lambda: core.sales_tax([{"category": "S10"}], False), ValueError),
        (lambda: core.sales_tax([{"category": "S10", "amount": 1}], 0), TypeError),
    ],
)
def test_rejects(call, error):
    with pytest.raises(error):
        call()


def test_mixed_signs_keep_the_breakdown_close():
    result = core.purchase_tax([buy("P10", 10000, "invoice"), buy("P10", -9999, "invoice")], True, {10: 1})
    assert [line["tax"] for line in result["lines"]] == [910, -909]
    result = core.purchase_tax([buy("P10", 11000, "books"), buy("P10", -10990, "books")], True)
    assert [line["tax"] for line in result["lines"]] == [1000, -1000]
    result = sale(("S08R", 10800), ("S08N", -10800), inclusive=True)
    assert (result["by_category"]["S08R"]["tax"], result["by_category"]["S08N"]["tax"]) == (800, -800)


def test_large_stated_difference_follows_amounts():
    result = core.purchase_tax([buy("P10", 1, "invoice"), buy("P10", 10999, "invoice")], True, {10: 1050})
    assert [line["tax"] for line in result["lines"]] == [0, 1050]
    result = core.purchase_tax([buy("P08N", 108, "invoice"), buy("P08R", 1080000, "invoice")], True, {8: 80040})
    assert [line["tax"] for line in result["lines"]] == [8, 80032]


def test_rounding_half_and_ties():
    assert sale(("S10", 5), rounding="half_up")["total_tax"] == 1
    assert sale(("S10", 4), rounding="half_up")["total_tax"] == 0
    tied = sale(("S08T", 50), ("S08N", 50), inclusive=True)["by_category"]  # 端数処理前はどちらも 3.70円
    assert (tied["S08N"]["tax"], tied["S08T"]["tax"]) == (4, 3)


def test_groups_order_and_warning_text():
    lines = [
        buy("P08R", 1080, "none"),
        buy("P08R", 1080, "transitional", date(2031, 10, 1)),
        buy("P10", 1100, "transitional"),
        buy("P10", 1100, "transitional", date(2026, 9, 30)),
        buy("P10", 1100, "invoice"),
    ]
    result = core.purchase_tax(lines, True, {10: 200})
    assert [(g["rate"], g["credit"], g["ratio"]) for g in result["groups"]] == [
        (10, "invoice", 100), (10, "transitional", 80), (10, "transitional", 70),
        (8, "transitional", 0), (8, "none", 0),
    ]
    assert [text.split("%")[0] for text in result["warnings"]] == ["10", "8"]


def test_first_supported_day():
    assert core.expected_purchase_rate("food", date(2019, 10, 1)) == 8
    with pytest.raises(ValueError):
        core.expected_purchase_rate("food", date(2019, 9, 30))


def test_accounts():
    assert core.tax_account("S08T") == "2153"
    assert core.tax_account("P08N", "transitional") == "1176"
    assert core.tax_account("P10", "books") == "1170"
    assert core.tax_account("P10", "none") is None
    assert core.tax_account("PIMP") == "1174"
    assert core.tax_account("SNT") is None


# --- 明細への割り振り（lines、D12） ---

def line_taxes(*pairs, **kw):
    return [line["tax"] for line in sale(*pairs, **kw)["lines"]]


def test_lines_split_category_tax_by_remainder():
    # S10：33+33+34 = 100 → 10円。端数処理前は 3.3・3.3・3.4 → 3・3・3、残り 1円は小数部分の大きい 3 行目
    assert line_taxes(("S10", 33), ("S10", 33), ("S10", 34)) == [3, 3, 4]


def test_lines_tie_goes_to_earlier_line():
    # 15+15 = 30 → 3円。1.5・1.5 → 1・1、残り 1円は先の明細
    assert line_taxes(("S10", 15), ("S10", 15)) == [2, 1]


def test_lines_follow_category_not_rate():
    # §6.4：S08T 160 と S08N 199 → 税区分は 12円・16円。明細は税区分の中で割り振る
    result = sale(("S08T", 100), ("S08N", 199), ("S08T", 60))
    assert result["by_category"]["S08T"]["tax"] == 12
    assert result["by_category"]["S08N"]["tax"] == 16
    assert [line["tax"] for line in result["lines"]] == [8, 16, 4]


def test_lines_untaxed_are_zero_and_order_kept():
    assert line_taxes(("SNT", 500), ("S10", 1000), ("SEX", 300), ("S08R", 1000)) == [0, 100, 0, 80]


def test_lines_inclusive():
    # 税込 60,000（10%）を 3 行に：5,454円を割り振る
    taxes = line_taxes(("S10", 20000), ("S10", 20000), ("S10", 20000), inclusive=True)
    assert sum(taxes) == 5454 and sorted(taxes) == [1818, 1818, 1818]


def test_lines_with_negative_and_zero():
    result = sale(("S10", 1000), ("S10", -999), ("S10", 0))
    assert result["by_category"]["S10"]["tax"] == 0
    assert sum(line["tax"] for line in result["lines"]) == 0
    assert result["lines"][2]["tax"] == 0


def test_lines_sum_matches_category():
    pairs = [("S10", 123), ("S08R", 98), ("S10", 45), ("S08R", 77), ("S08N", 11), ("S01F", 999), ("SOUT", 5)]
    for inclusive in (False, True):
        for rounding in ("down", "half_up", "up"):
            result = sale(*pairs, inclusive=inclusive, rounding=rounding)
            for category, entry in result["by_category"].items():
                got = sum(line["tax"] for (c, _), line in zip(pairs, result["lines"]) if c == category)
                assert got == entry["tax"]


# --- 月次締めでの確認（monthly_tax_check、D18） ---

FY = date(2026, 4, 1)


def monthly(sales=None, months=12, start=FY, transitional=None):
    return core.monthly_tax_check(sales or {}, months, start, transitional or {})


def test_monthly_ratio_boundary():
    assert monthly({"S10": 95, "SNT": 5})["ratio_at_least_95"] is True
    assert monthly({"S10": 9499, "SNT": 501})["ratio_at_least_95"] is False
    assert monthly({"SEX": 95, "SNT": 5, "SOUT": 10**9})["ratio_at_least_95"] is True  # 輸出は分子、不課税は入れない
    assert monthly({"SOUT": 100})["ratio_at_least_95"] is None
    assert monthly({"S10": 100, "SNT": -200})["warnings"] == []  # 分母が負なら判定しない


def test_monthly_annualize_and_threshold():
    r = monthly({"S10": 1, "S08R": 0}, months=5)
    assert r["annualized_taxable_sales"] == 2  # 12 ÷ 5 = 2.4 → 2
    assert monthly({"S10": 500_000_000})["over_500m"] is False
    assert monthly({"S10": 250_000_001}, months=6)["over_500m"] is True


def test_monthly_cap():
    assert monthly(start=date(2026, 9, 30))["transitional_cap"] == 1_000_000_000
    assert monthly(start=date(2026, 10, 1))["transitional_cap"] == 100_000_000
    r = monthly(start=date(2027, 4, 1), transitional={"乙": 100_000_001, "甲": 100_000_000, "丙": 2 * 10**8})
    assert r["suppliers_over_cap"] == sorted(["乙", "丙"])
    assert len(r["warnings"]) == 2


def test_monthly_errors():
    for args, error in (
        (({"P10": 1}, 12, FY, {}), ValueError),
        (({"S10": 1.0}, 12, FY, {}), TypeError),
        (({}, 0, FY, {}), ValueError),
        (({}, 13, FY, {}), ValueError),
        (({}, True, FY, {}), TypeError),
        (({}, 12, datetime(2026, 4, 1), {}), TypeError),
        (({}, 12, FY, {"": 1}), ValueError),
        (({}, 12, FY, {"甲": True}), TypeError),
    ):
        with pytest.raises(error):
            core.monthly_tax_check(*args)


# --- 消費税の期末振替（tax_closing、D19） ---

def closing(sales=None, purchase=None, interim=0, tax=0, by_rate=None):
    return core.tax_closing(sales or {}, purchase or {}, interim, tax, by_rate or {})


def test_closing_payable_with_interim_and_gain():
    r = closing({"2150": 100_000, "2151": 8_000}, {"1170": 30_000, "1175": 7_000}, interim=20_000, tax=70_500)
    assert r["payable"] == 50_500 and r["receivable"] == 0 and r["difference"] == 500
    assert r["lines"] == [
        {"account": "2150", "debit": 100_000, "credit": 0}, {"account": "2151", "debit": 8_000, "credit": 0},
        {"account": "1170", "debit": 0, "credit": 30_000}, {"account": "1175", "debit": 0, "credit": 7_000},
        {"account": "1178", "debit": 0, "credit": 20_000}, {"account": "2133", "debit": 0, "credit": 50_500},
        {"account": "7140", "debit": 0, "credit": 500},
    ]


def test_closing_refund_and_loss():
    r = closing({"2150": 10_000}, {"1170": 50_000, "1174": 5_000}, interim=3_000, tax=-44_000)
    assert (r["payable"], r["receivable"], r["difference"]) == (0, 47_000, -1_000)
    assert {"account": "1166", "debit": 47_000, "credit": 0} in r["lines"]
    assert {"account": "7520", "debit": 1_000, "credit": 0} in r["lines"]


def test_closing_negative_balance_goes_to_other_side():
    r = closing({"2152": -300}, {"1171": -200}, tax=-100)
    assert r["lines"][:2] == [{"account": "2152", "debit": 0, "credit": 300}, {"account": "1171", "debit": 200, "credit": 0}]
    assert sum(l["debit"] for l in r["lines"]) == sum(l["credit"] for l in r["lines"])


def test_closing_estimate_and_warning_boundary():
    r = closing(purchase={"1170": 1_000}, by_rate={10: 1_000_001, 8: 3}, tax=0)
    assert r["estimate"] == (10_000_010 + 24) // 100 - 1_000  # 100,000 − 1,000 = 99,000
    assert r["tolerance"] == 10_000
    assert closing(purchase={"1170": 1_000}, by_rate={10: 1_000_001, 8: 3}, tax=89_000)["warning"] is False
    assert closing(purchase={"1170": 1_000}, by_rate={10: 1_000_001, 8: 3}, tax=88_999)["warning"] is True
    big = closing(by_rate={10: 200_000_000})  # 概算 2,000万円 → 許容差 20万円
    assert big["tolerance"] == 200_000


def test_closing_errors():
    for args, error in (
        (({"2155": 1}, {}, 0, 0, {}), ValueError),
        (({}, {"1179": 1}, 0, 0, {}), ValueError),
        (({}, {}, 0, 0, {5: 1}), ValueError),
        (({"2150": 1.0}, {}, 0, 0, {}), TypeError),
        (({}, {}, True, 0, {}), TypeError),
        (([], {}, 0, 0, {}), TypeError),
    ):
        with pytest.raises(error):
            core.tax_closing(*args)
