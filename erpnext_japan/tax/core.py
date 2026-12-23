# SPDX-License-Identifier: GPL-3.0-only
"""消費税の税区分の判定と税額の計算（主実装）。

規則：docs/design/tax-categories.md、入出力：docs/design/tax-core-api.md。
金額は円の整数だけを扱い、途中でも浮動小数点数を使わない。
"""

from datetime import date, datetime

RATES_START = date(2019, 10, 1)  # 10%・軽減 8% の開始日
FOOD_CUT_START = date(2027, 4, 1)
FOOD_CUT_END = date(2029, 4, 1)  # この日から 8% に戻る

SALES_RATES = {"S10": 10, "S08R": 8, "S08N": 8, "S08T": 8, "S01F": 1}
SALES_UNTAXED = ("SEX", "SNT", "SOUT")
PURCHASE_RATES = {"P10": 10, "P08R": 8, "P08N": 8, "P01F": 1}
PURCHASE_UNTAXED = ("PNT", "POUT", "PRC")
ITEM_KINDS = ("standard", "food", "newspaper")
CREDITS = ("invoice", "transitional", "books", "none")

SALES_ACCOUNTS = {"S10": "2150", "S08R": "2151", "S08N": "2152", "S08T": "2153", "S01F": "2154"}
PURCHASE_ACCOUNTS = {"P10": "1170", "P08R": "1171", "P08N": "1172", "P01F": "1173"}
TRANSITIONAL_ACCOUNTS = {"P10": "1175", "P08R": "1176", "P08N": "1176", "P01F": "1177"}

# (この日より前, 割合)。上から順に見る。
RATIO_START = date(2023, 10, 1)
RATIOS = (
    (date(2026, 10, 1), 80),
    (date(2028, 10, 1), 70),
    (date(2030, 10, 1), 50),
    (date(2031, 10, 1), 30),
)


def _check_date(value, name):
    if value is None:
        raise ValueError(f"{name} が必要")
    if isinstance(value, datetime) or not isinstance(value, date):
        raise TypeError(f"{name} は date で渡す")
    return value


def _check_yen(value, name):
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} は円の整数で渡す")
    return value


def _check_flag(value, name):
    if not isinstance(value, bool):
        raise TypeError(f"{name} は bool で渡す")
    return value


def _check_supply_date(value, name):
    if _check_date(value, name) < RATES_START:
        raise ValueError("2019-10-01 より前の取引は扱わない")
    return value


def _check_code(value, allowed, name):
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"認めない{name}: {value!r}")
    return value


def _check_rate(value):
    if isinstance(value, bool) or not isinstance(value, int) or value not in (10, 8, 1):
        raise ValueError(f"知らない税率: {value!r}")
    return value


def _line(line, allowed):
    if "category" not in line or "amount" not in line:
        raise ValueError("明細に category と amount が必要")
    return _check_code(line["category"], allowed, "税区分"), _check_yen(line["amount"], "amount")


def _in_food_cut(day):
    return FOOD_CUT_START <= day < FOOD_CUT_END


def _divide(numerator, denominator, rounding):
    """絶対値で端数処理し、符号を戻す（D8）。"""
    quotient, remainder = divmod(abs(numerator), denominator)
    if (rounding == "up" and remainder) or (rounding == "half_up" and remainder * 2 >= denominator):
        quotient += 1
    return -quotient if numerator < 0 else quotient


def _denominator(rate, inclusive):
    return ((100 + rate) if inclusive else 100) * 100  # 後ろの 100 は割合（%）の分


def _tax_on(amount, rate, inclusive, rounding, ratio=100):
    return _divide(amount * rate * ratio, _denominator(rate, inclusive), rounding)


def _allocate(tax, amounts, rate, inclusive, ratio=100):
    """計算した税額を、要素ごとの端数処理前の税額をもとに割り振る（D11）。"""
    nonzero = [i for i, amount in enumerate(amounts) if amount]
    if not nonzero:
        return [0] * len(amounts)
    if tax < 0 or (tax == 0 and amounts[nonzero[0]] < 0):
        return [-share for share in _allocate(-tax, [-amount for amount in amounts], rate, inclusive, ratio)]
    parts = [divmod(amount * rate * ratio, _denominator(rate, inclusive)) for amount in amounts]
    return _hand_out(tax, parts, nonzero)


def _allocate_difference(difference, amounts):
    """記載された税額と計算値の差を、金額の絶対値の比で割り振る（D11）。"""
    total = sum(abs(amount) for amount in amounts)
    if total == 0:
        raise ValueError("金額がすべて 0円なので、税額を割り振れない")
    if difference < 0:
        return [-share for share in _allocate_difference(-difference, amounts)]
    parts = [divmod(difference * abs(amount), total) for amount in amounts]
    return _hand_out(difference, parts, [i for i, amount in enumerate(amounts) if amount])


def _hand_out(target, parts, candidates):
    """切り捨てた値の合計が target になるまで、余りの大きい順（同じなら先の要素）に 1円ずつ足す。"""
    shares = [floor for floor, _ in parts]
    order = sorted(candidates, key=lambda i: (-parts[i][1], i))
    for i in order[: target - sum(shares)]:
        shares[i] += 1
    return shares


def sales_category(nature, item_kind, delivery_date, transitional=False):
    _check_code(nature, ("taxable", "export", "exempt", "out_of_scope"), "取引の性質")
    _check_code(item_kind, ITEM_KINDS, "品目の区分")
    _check_supply_date(delivery_date, "delivery_date")
    _check_flag(transitional, "transitional")
    if nature != "taxable":
        return {"out_of_scope": "SOUT", "exempt": "SNT", "export": "SEX"}[nature]
    if item_kind == "newspaper":
        return "S08N"
    if item_kind == "food":
        if not _in_food_cut(delivery_date):
            return "S08R"
        return "S08T" if transitional else "S01F"
    return "S10"


def purchase_category(item_kind, seller_rate):
    _check_code(item_kind, ITEM_KINDS, "品目の区分")
    _check_rate(seller_rate)
    table = {
        ("standard", 10): "P10",
        ("newspaper", 8): "P08N",
        ("food", 8): "P08R",
        ("food", 1): "P01F",
    }
    if (item_kind, seller_rate) not in table:
        raise ValueError(f"認めない組合せ: {item_kind!r} と {seller_rate}%")
    return table[item_kind, seller_rate]


def expected_purchase_rate(item_kind, purchase_date):
    _check_code(item_kind, ITEM_KINDS, "品目の区分")
    _check_supply_date(purchase_date, "purchase_date")
    if item_kind == "standard":
        return 10
    if item_kind == "newspaper":
        return 8
    return 1 if _in_food_cut(purchase_date) else 8


def transitional_ratio(purchase_date):
    _check_date(purchase_date, "purchase_date")
    if purchase_date < RATIO_START:
        raise ValueError("2023-10-01 より前の仕入れは扱わない")
    for before, ratio in RATIOS:
        if purchase_date < before:
            return ratio
    return 0


def sales_tax(lines, inclusive, rounding="down"):
    _check_flag(inclusive, "inclusive")
    _check_code(rounding, ("down", "half_up", "up"), "端数処理")
    if not lines:
        raise ValueError("明細が無い")
    amounts, parsed = {}, []
    for line in lines:
        category, amount = _line(line, (*SALES_RATES, *SALES_UNTAXED))
        amounts[category] = amounts.get(category, 0) + amount
        parsed.append((category, amount))

    by_category = {category: {"amount": amounts[category], "tax": 0} for category in sorted(amounts)}
    by_rate = {}
    for rate in (10, 8, 1):
        members = [category for category in by_category if SALES_RATES.get(category) == rate]
        if not members:
            continue
        member_amounts = [amounts[category] for category in members]
        tax = _tax_on(sum(member_amounts), rate, inclusive, rounding)
        by_rate[rate] = {"amount": sum(member_amounts), "tax": tax}
        for category, share in zip(members, _allocate(tax, member_amounts, rate, inclusive), strict=True):
            by_category[category]["tax"] = share

    # 税区分の税額を、その税区分の明細に割り振る（D11、同じなら入力の順で先の明細）
    line_tax = [0] * len(parsed)
    for category, rate in SALES_RATES.items():
        members = [i for i, (code, _) in enumerate(parsed) if code == category]
        if not members:
            continue
        shares = _allocate(by_category[category]["tax"], [parsed[i][1] for i in members], rate, inclusive)
        for i, share in zip(members, shares, strict=True):
            line_tax[i] = share

    total_tax = sum(entry["tax"] for entry in by_rate.values())
    total = sum(amounts.values())
    return {
        "by_rate": by_rate,
        "by_category": by_category,
        "lines": [{"tax": tax} for tax in line_tax],
        "total_tax": total_tax,
        "grand_total": total if inclusive else total + total_tax,
    }


def purchase_tax(lines, inclusive, stated_tax=None):
    _check_flag(inclusive, "inclusive")
    if not lines:
        raise ValueError("明細が無い")
    if stated_tax is not None and not isinstance(stated_tax, dict):
        raise TypeError("stated_tax は dict か None で渡す")
    stated = stated_tax or {}
    for rate, tax in stated.items():
        _check_rate(rate)
        _check_yen(tax, "stated_tax")

    amounts, groups = [], {}
    for index, line in enumerate(lines):
        category, amount = _line(line, (*PURCHASE_RATES, *PURCHASE_UNTAXED))
        credit = line.get("credit")
        amounts.append(amount)
        if category in PURCHASE_UNTAXED:
            if credit is not None:
                raise ValueError(f"{category} に控除区分は付けない")
            continue
        _check_code(credit, CREDITS, "控除区分")
        day = _check_date(line.get("purchase_date"), "purchase_date")
        rate = PURCHASE_RATES[category]
        if not inclusive and (credit != "invoice" or rate not in stated):
            raise ValueError("税抜の請求書は、すべて「適格」で税額の記載がある場合だけ扱う")
        ratio = transitional_ratio(day) if credit == "transitional" else (0 if credit == "none" else 100)
        groups.setdefault((rate, credit, ratio), []).append(index)

    unused = set(stated) - {rate for rate, credit, _ in groups if credit == "invoice"}
    if unused:
        raise ValueError(f"「適格」の明細が無い税率の税額がある: {sorted(unused)}")

    line_tax = [0] * len(lines)
    results, warnings = [], []
    for key in sorted(groups, key=lambda k: (-k[0], CREDITS.index(k[1]), -k[2])):
        rate, credit, ratio = key
        members = groups[key]
        member_amounts = [amounts[i] for i in members]
        total = sum(member_amounts)
        tax = _tax_on(total, rate, inclusive, "down", ratio)
        shares = _allocate(tax, member_amounts, rate, inclusive, ratio)
        if credit == "invoice" and rate in stated:
            if abs(stated[rate] - tax) > 1:
                warnings.append(f"{rate}%：記載された税額 {stated[rate]}円と計算値 {tax}円が 1円を超えて違う")
            if stated[rate] != tax:
                extras = _allocate_difference(stated[rate] - tax, member_amounts)
                shares = [share + extra for share, extra in zip(shares, extras, strict=True)]
            tax = stated[rate]
        if credit == "transitional" and ratio == 0:
            warnings.append(f"{rate}%：経過措置の期間が終わっているため控除できない")
        for i, share in zip(members, shares, strict=True):
            line_tax[i] = share
        results.append({"rate": rate, "credit": credit, "ratio": ratio, "amount": total, "tax": tax})

    total_tax = sum(line_tax)
    costs = [amount - tax if inclusive else amount for amount, tax in zip(amounts, line_tax, strict=True)]
    return {
        "lines": [{"tax": tax, "cost": cost} for tax, cost in zip(line_tax, costs, strict=True)],
        "groups": results,
        "total_tax": total_tax,
        "total_cost": sum(costs),
        "grand_total": sum(costs) + total_tax,
        "warnings": warnings,
    }


def tax_account(category, credit=None):
    known = (*SALES_RATES, *SALES_UNTAXED, *PURCHASE_RATES, *PURCHASE_UNTAXED, "PIMP")
    _check_code(category, known, "税区分")
    if category in PURCHASE_RATES:
        _check_code(credit, CREDITS, "控除区分")
        if credit == "none":
            return None
        return (TRANSITIONAL_ACCOUNTS if credit == "transitional" else PURCHASE_ACCOUNTS)[category]
    if credit is not None:
        raise ValueError(f"{category} に控除区分は付けない")
    if category in SALES_ACCOUNTS:
        return SALES_ACCOUNTS[category]
    if category == "PIMP":
        return "1174"
    return None


MONTHLY_TAXABLE = ("S10", "S08R", "S08N", "S08T", "S01F", "SEX")  # 課税売上高（輸出免税を含む）
CAP_CHANGE = date(2026, 10, 1)  # この日以後に始まる事業年度は、経過措置の上限額が 1億円
LARGE_SALES = 500_000_000


def monthly_tax_check(sales_totals, months, fiscal_year_start, transitional_totals):
    """月次締めでの確認（設計 §5.5・§3.1、決定記録 D18）。警告を返すだけで、締めは止めない。"""
    if not isinstance(sales_totals, dict) or not isinstance(transitional_totals, dict):
        raise TypeError("sales_totals と transitional_totals は dict で渡す")
    for category, amount in sales_totals.items():
        _check_code(category, (*SALES_RATES, *SALES_UNTAXED), "税区分")
        _check_yen(amount, "sales_totals")
    if isinstance(months, bool) or not isinstance(months, int):
        raise TypeError("months は整数で渡す")
    if not 1 <= months <= 12:
        raise ValueError("months は 1〜12")
    _check_date(fiscal_year_start, "fiscal_year_start")
    for supplier, amount in transitional_totals.items():
        if not isinstance(supplier, str) or not supplier:
            raise ValueError("仕入先は空でない文字列")
        _check_yen(amount, "transitional_totals")

    taxable = sum(sales_totals.get(category, 0) for category in MONTHLY_TAXABLE)
    exempt = sales_totals.get("SNT", 0)
    denominator = taxable + exempt
    at_least_95 = None if denominator <= 0 else taxable * 100 >= denominator * 95
    annualized = taxable * 12 // months
    cap = 100_000_000 if fiscal_year_start >= CAP_CHANGE else 1_000_000_000
    over_cap = sorted(supplier for supplier, amount in transitional_totals.items() if amount > cap)

    warnings = []
    if at_least_95 is False:
        warnings.append("課税売上割合が 95% 未満。v0.1 の対象外（個別対応方式か一括比例配分方式の計算が要る）")
    if annualized > LARGE_SALES:
        warnings.append(f"課税売上高の 12 か月換算 {annualized:,}円が 5億円を超える。v0.1 の対象外")
    for supplier in over_cap:
        warnings.append(f"{supplier}：経過措置の仕入れの累計 {transitional_totals[supplier]:,}円が上限 {cap:,}円を超える")
    return {
        "taxable_sales": taxable,
        "exempt_sales": exempt,
        "ratio_at_least_95": at_least_95,
        "annualized_taxable_sales": annualized,
        "over_500m": annualized > LARGE_SALES,
        "transitional_cap": cap,
        "suppliers_over_cap": over_cap,
        "warnings": warnings,
    }


CLOSING_SALES = ("2150", "2151", "2152", "2153", "2154")  # 仮受消費税
CLOSING_PURCHASE = ("1170", "1171", "1172", "1173", "1174", "1175", "1176", "1177")  # 仮払消費税（輸入を含む）
INTERIM_ACCOUNT, PAYABLE_ACCOUNT, RECEIVABLE_ACCOUNT = "1178", "2133", "1166"
GAIN_ACCOUNT, LOSS_ACCOUNT = "7140", "7520"


def _closing_balances(values, allowed, name):
    if not isinstance(values, dict):
        raise TypeError(f"{name} は dict で渡す")
    for key, amount in values.items():
        _check_code(key, allowed, name)
        _check_yen(amount, name)
    return values


def tax_closing(sales_balances, purchase_balances, interim_paid, annual_tax, sales_by_rate):
    """消費税の期末振替の仕訳の行と、入力した年税額の検査（tax-core-api.md §2.9、決定記録 D19）。"""
    _closing_balances(sales_balances, CLOSING_SALES, "仮受消費税の科目")
    _closing_balances(purchase_balances, CLOSING_PURCHASE, "仮払消費税の科目")
    _check_yen(interim_paid, "interim_paid")
    _check_yen(annual_tax, "annual_tax")
    if not isinstance(sales_by_rate, dict):
        raise TypeError("sales_by_rate は dict で渡す")
    for rate, amount in sales_by_rate.items():
        _check_rate(rate)
        _check_yen(amount, "sales_by_rate")

    lines = []

    def add(account, amount, debit_when_positive):
        if amount:
            debit = (amount > 0) == debit_when_positive
            lines.append({"account": account, "debit": abs(amount) if debit else 0, "credit": 0 if debit else abs(amount)})

    for account in CLOSING_SALES:
        add(account, sales_balances.get(account, 0), True)
    for account in CLOSING_PURCHASE:
        add(account, purchase_balances.get(account, 0), False)
    add(INTERIM_ACCOUNT, interim_paid, False)
    payable = max(annual_tax - interim_paid, 0)
    receivable = max(interim_paid - annual_tax, 0)
    add(PAYABLE_ACCOUNT, payable, False)
    add(RECEIVABLE_ACCOUNT, receivable, True)
    purchase_total = sum(purchase_balances.values())
    difference = sum(sales_balances.values()) - purchase_total - annual_tax
    if difference > 0:
        add(GAIN_ACCOUNT, difference, False)
    else:
        add(LOSS_ACCOUNT, -difference, True)
    if sum(line["debit"] for line in lines) != sum(line["credit"] for line in lines):
        raise AssertionError("振替の仕訳の借方と貸方が合わない")  # 起きないはずの誤り

    estimate = sum(amount * rate for rate, amount in sales_by_rate.items()) // 100 - purchase_total
    tolerance = max(abs(estimate) // 100, 10_000)
    return {
        "lines": lines,
        "difference": difference,
        "payable": payable,
        "receivable": receivable,
        "estimate": estimate,
        "tolerance": tolerance,
        "warning": abs(annual_tax - estimate) > tolerance,
    }
