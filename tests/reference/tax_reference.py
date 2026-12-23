# SPDX-License-Identifier: GPL-3.0-only
"""消費税の計算部品の参照実装（二重実装の照合用）。

主実装を見ずに、次の文書だけから書いた。コメントでは次のように略す。
  API  = docs/design/tax-core-api.md
  設計 = docs/design/tax-categories.md
  科目 = docs/design/chart-of-accounts.md
  決定 = docs/decisions/2026-12-22-tax-categories.md
「解釈」と書いたコメントは、文書だけでは決まらず、この実装で選んだ読み方を示す。
"""

import datetime
import math
from fractions import Fraction

# ---------------------------------------------------------------------------
# 規則の表
# ---------------------------------------------------------------------------

# 飲食料品の税率引下げの期間（設計 §1、§4.1 の 6）。両端を含む。
REDUCTION_FIRST_DAY = datetime.date(2027, 4, 1)
REDUCTION_LAST_DAY = datetime.date(2029, 3, 31)

# 今の税率の開始日（API §1）。これより前の日付は扱わない。
CURRENT_RATES_FIRST_DAY = datetime.date(2019, 10, 1)

NATURES = ("taxable", "export", "exempt", "out_of_scope")
ITEM_KINDS = ("standard", "food", "newspaper")
ROUNDINGS = ("down", "half_up", "up")

# 売上の税区分（設計 §2）。課税売上は税率、それ以外は None。
SALES_RATE = {
    "S10": 10,
    "S08R": 8,
    "S01F": 1,
    "S08N": 8,
    "S08T": 8,
    "SEX": None,
    "SNT": None,
    "SOUT": None,
}

# 課税仕入れの税区分と税率（設計 §3）。
PURCHASE_RATE = {"P10": 10, "P08R": 8, "P01F": 1, "P08N": 8}
# 税額を計算しない仕入の税区分（設計 §3）。
PURCHASE_NO_TAX = ("PNT", "POUT", "PRC")

# 控除区分（設計 §3.1）。並びは API §2.6 の groups の並び。
CREDITS = ("invoice", "transitional", "books", "none")

# 免税事業者等からの仕入れの控除割合（設計 §1、§3.1）。（開始日、割合）。
RATIO_STEPS = (
    (datetime.date(2023, 10, 1), 80),
    (datetime.date(2026, 10, 1), 70),
    (datetime.date(2028, 10, 1), 50),
    (datetime.date(2030, 10, 1), 30),
    (datetime.date(2031, 10, 1), 0),
)

# 税額の科目（科目 §2.1・§2.2）。
SALES_ACCOUNT = {
    "S10": "2150",
    "S08R": "2151",
    "S08N": "2152",
    "S08T": "2153",
    "S01F": "2154",
    "SEX": None,
    "SNT": None,
    "SOUT": None,
}
FULL_CREDIT_ACCOUNT = {"P10": "1170", "P08R": "1171", "P08N": "1172", "P01F": "1173"}
TRANSITIONAL_ACCOUNT = {"P10": "1175", "P08R": "1176", "P08N": "1176", "P01F": "1177"}
IMPORT_ACCOUNT = "1174"


# ---------------------------------------------------------------------------
# 入力の検査（API §1）
# ---------------------------------------------------------------------------


def _check_amount(value, name):
    """金額は int だけ。bool、小数、文字列は TypeError。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} は円の整数（int）で渡す: {value!r}")


def _check_date(value, name):
    """日付は datetime.date だけ。None は ValueError、datetime は TypeError。"""
    if value is None:
        raise ValueError(f"{name} が無い")
    if isinstance(value, datetime.datetime) or not isinstance(value, datetime.date):
        raise TypeError(f"{name} は datetime.date で渡す: {value!r}")


def _check_rate_date(value, name):
    """税率を決める日付。2019-10-01 より前は ValueError（API §1）。"""
    _check_date(value, name)
    if value < CURRENT_RATES_FIRST_DAY:
        raise ValueError(f"{name} が 2019-10-01 より前: {value}")


def _check_flag(value, name):
    """inclusive・transitional が bool でなければ TypeError（API §1）。"""
    if not isinstance(value, bool):
        raise TypeError(f"{name} は bool で渡す: {value!r}")


def _check_code(value, allowed, name):
    """知らないコード（型が違うものを含む）は ValueError（API §1）。"""
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{name} が正しくない: {value!r}")


def _is_rate(value):
    """税率は int の 10・8・1 だけ。10.0 や True は認めない（API §1）。"""
    return type(value) is int and value in (10, 8, 1)


def _required(line, key):
    """category か amount の無い明細は ValueError（API §1）。"""
    if key not in line:
        raise ValueError(f"明細に {key} が無い: {line!r}")
    return line[key]


def _in_reduction_period(day):
    return REDUCTION_FIRST_DAY <= day <= REDUCTION_LAST_DAY


# ---------------------------------------------------------------------------
# 端数処理と割り振り
# ---------------------------------------------------------------------------


def _round(value, rounding):
    """1円未満の端数処理。絶対値で処理してから符号を戻す（API §3 の 1、決定 D8）。"""
    magnitude = abs(value)
    if rounding == "down":
        result = math.floor(magnitude)
    elif rounding == "half_up":
        result = math.floor(magnitude + Fraction(1, 2))
    else:  # "up"
        result = math.ceil(magnitude)
    return -result if value < 0 else result


def _tax_before_rounding(amount, rate, inclusive):
    """対価の合計から求めた、端数処理の前の税額（設計 §6.1・§6.2）。"""
    if inclusive:
        return Fraction(amount * rate, 100 + rate)
    return Fraction(amount * rate, 100)


def _allocate_computed(computed, amounts, values):
    """計算値 T0 を要素に割り振る（API §3 の 2 の手順 2〜4）。

    金額が 0円でない要素が 1 つ以上あることを前提とする。
    """
    nonzero = [i for i, amount in enumerate(amounts) if amount != 0]

    # 手順 2：符号を決める。
    reverse = computed < 0 or (computed == 0 and amounts[nonzero[0]] < 0)
    if reverse:
        computed = -computed
        values = [-value for value in values]

    # 手順 3：床関数で丸め、小数部分を求める。
    shares = [math.floor(value) for value in values]
    fractions = [value - share for value, share in zip(values, shares)]

    # 手順 4：差を、小数部分の大きいものから順に 1円ずつ足す。
    difference = computed - sum(shares)
    assert 0 <= difference <= len(nonzero)
    by_fraction = sorted(nonzero, key=lambda i: (-fractions[i], i))
    for i in by_fraction[:difference]:
        shares[i] += 1

    # 手順 2 の最後：結果の符号を戻す。
    return [-share for share in shares] if reverse else shares


def _allocate_difference(difference, amounts):
    """記載された税額との差 E を、金額の絶対値の比で割り振る（API §3 の 2 の手順 5）。"""
    weights = [abs(amount) for amount in amounts]
    exact = [Fraction(abs(difference) * weight, sum(weights)) for weight in weights]
    shares = [math.floor(value) for value in exact]
    # 解釈：ここの「小数部分」は、手順 3 の値ではなく、E を比で分けた値の小数部分。
    fractions = [value - share for value, share in zip(exact, shares)]
    leftover = abs(difference) - sum(shares)
    by_fraction = sorted(range(len(amounts)), key=lambda i: (-fractions[i], i))
    for i in by_fraction[:leftover]:
        shares[i] += 1
    return [-share for share in shares] if difference < 0 else shares


def _allocate(tax, computed, amounts, values):
    """確定した税額 T（tax）を要素に割り振る（API §3 の 2 と 4、決定 D11）。

    computed は計算値 T0。amounts は要素の金額、values は手順 1 で求めた要素ごとの
    端数処理前の税額。どちらも優先の順（仕入は入力の順、売上は税区分コードの順）で渡す。
    """
    # 手順 6：すべての要素が 0円のとき。
    if all(amount == 0 for amount in amounts):
        if tax != 0:
            raise ValueError("すべての要素が 0円なのに、税額が 0円でない")
        return [0 for _ in amounts]

    shares = _allocate_computed(computed, amounts, values)
    if tax != computed:
        extra = _allocate_difference(tax - computed, amounts)
        shares = [share + e for share, e in zip(shares, extra)]
    # 金額が 0円の要素は、どちらの割り振りでも 0円になる。
    return shares


# ---------------------------------------------------------------------------
# 公開する関数（API §2）
# ---------------------------------------------------------------------------


def sales_category(nature, item_kind, delivery_date, transitional=False):
    """売上の税区分（API §2.1、設計 §4.1）。"""
    _check_code(nature, NATURES, "nature")
    # item_kind と delivery_date は、nature によらず確かめる。
    _check_code(item_kind, ITEM_KINDS, "item_kind")
    _check_rate_date(delivery_date, "delivery_date")
    _check_flag(transitional, "transitional")

    # 設計 §4.1 の 1〜4：取引の性質が先に決まる。
    if nature == "out_of_scope":
        return "SOUT"
    if nature == "exempt":
        return "SNT"
    if nature == "export":
        return "SEX"

    # 5. 新聞の定期購読
    if item_kind == "newspaper":
        return "S08N"

    # 6. 飲食料品は引渡し日で判定
    if item_kind == "food":
        if _in_reduction_period(delivery_date):
            return "S08T" if transitional else "S01F"
        return "S08R"

    # 7. それ以外
    return "S10"


def purchase_category(item_kind, seller_rate):
    """仕入の税区分。売り手が適用した税率に従う（API §2.2、設計 §3）。"""
    _check_code(item_kind, ITEM_KINDS, "item_kind")
    if not _is_rate(seller_rate):
        raise ValueError(f"seller_rate が正しくない: {seller_rate!r}")

    allowed = {
        ("standard", 10): "P10",
        ("food", 8): "P08R",
        ("food", 1): "P01F",
        ("newspaper", 8): "P08N",
    }
    if (item_kind, seller_rate) not in allowed:
        raise ValueError(f"認めない組合せ: {item_kind} と {seller_rate}%")
    return allowed[(item_kind, seller_rate)]


def expected_purchase_rate(item_kind, purchase_date):
    """引渡し日から求めた税率（API §2.3）。経過的な取扱いは考えない。"""
    _check_code(item_kind, ITEM_KINDS, "item_kind")
    _check_rate_date(purchase_date, "purchase_date")
    if item_kind == "standard":
        return 10
    if item_kind == "newspaper":
        return 8
    return 1 if _in_reduction_period(purchase_date) else 8


def transitional_ratio(purchase_date):
    """免税事業者等からの仕入れの控除割合（API §2.4、設計 §1）。"""
    _check_date(purchase_date, "purchase_date")
    if purchase_date < RATIO_STEPS[0][0]:
        raise ValueError("2023-10-01 より前の仕入れには経過措置の割合が無い")
    ratio = None
    for first_day, step_ratio in RATIO_STEPS:
        if purchase_date >= first_day:
            ratio = step_ratio
    return ratio


def sales_tax(lines, inclusive, rounding="down"):
    """請求書 1 枚の売上税額（API §2.5、設計 §5.3 の 1〜3）。"""
    _check_flag(inclusive, "inclusive")
    _check_code(rounding, ROUNDINGS, "rounding")
    if not lines:
        raise ValueError("明細が無い")

    # 税区分ごとに対価を合計する。
    category_amount = {}
    for line in lines:
        category = _required(line, "category")
        amount = _required(line, "amount")
        _check_code(category, SALES_RATE, "category")
        _check_amount(amount, "amount")
        category_amount[category] = category_amount.get(category, 0) + amount

    by_category = {
        category: {"amount": category_amount[category], "tax": 0}
        for category in sorted(category_amount)
    }

    by_rate = {}
    for rate in (10, 8, 1):
        # 税区分コードの順（割り振りで小数部分が同じときの優先順）。
        categories = [c for c in sorted(category_amount) if SALES_RATE[c] == rate]
        if not categories:
            continue
        # 1. 同じ税率の対価を、税区分をまたいで合計する。
        amounts = [category_amount[c] for c in categories]
        rate_amount = sum(amounts)
        # 2. 合計から税額を計算し、1 回だけ端数処理する。
        rate_tax = _round(_tax_before_rounding(rate_amount, rate, inclusive), rounding)
        # 明細があれば、合計が 0円でもその税率を by_rate に出す。
        by_rate[rate] = {"amount": rate_amount, "tax": rate_tax}
        # 3. 税区分ごとの端数処理前の税額から割り振る。
        values = [_tax_before_rounding(a, rate, inclusive) for a in amounts]
        for category, share in zip(categories, _allocate(rate_tax, rate_tax, amounts, values)):
            by_category[category]["tax"] = share

    total_tax = sum(entry["tax"] for entry in by_rate.values())
    total_amount = sum(category_amount.values())
    return {
        "by_rate": by_rate,
        "by_category": by_category,
        "lines": _sales_line_tax(lines, by_category, inclusive),
        "total_tax": total_tax,
        "grand_total": total_amount if inclusive else total_amount + total_tax,
    }


def _sales_line_tax(lines, by_category, inclusive):
    """税区分の税額を、その税区分の明細に割り振る（API §2.5 の lines、§3 の 2 と 4）。

    要素は明細、T = T0 = by_category の tax、E = 0。小数部分が同じなら入力の順で
    先の明細を優先し、手順 2 の「最初の 0円でない要素」も入力の順で決める。
    課税売上以外の明細は 0円。
    """
    line_tax = [0 for _ in lines]
    for category, entry in by_category.items():
        rate = SALES_RATE[category]
        if rate is None:
            continue
        members = [i for i, line in enumerate(lines) if line["category"] == category]
        amounts = [lines[i]["amount"] for i in members]
        values = [_tax_before_rounding(a, rate, inclusive) for a in amounts]
        tax = entry["tax"]
        for i, share in zip(members, _allocate(tax, tax, amounts, values)):
            line_tax[i] = share
    return [{"tax": tax} for tax in line_tax]


def _check_purchase_line(line, inclusive):
    """仕入の明細 1 行の検査（API §2.6）。"""
    category = _required(line, "category")
    _check_code(category, tuple(PURCHASE_RATE) + PURCHASE_NO_TAX, "category")  # PIMP は対象外
    _check_amount(_required(line, "amount"), "amount")

    # credit と purchase_date の項目が無いときは None と同じに扱う（API §1）。
    credit = line.get("credit")
    if category in PURCHASE_NO_TAX:
        if credit is not None:
            raise ValueError(f"{category} に控除区分は付けられない: {credit!r}")
        # purchase_date は使わず、確かめない。
        return

    _check_code(credit, CREDITS, "credit")
    _check_date(line.get("purchase_date"), "purchase_date")
    # 税率と日付が合うか、2019-10-01 より前でないかは、ここでは確かめない（API §2.6）。
    if not inclusive and credit != "invoice":
        raise ValueError("税抜の請求書では、課税仕入れは「適格」だけを認める（決定 D10）")


def purchase_tax(lines, inclusive, stated_tax=None):
    """請求書 1 枚の仕入税額（API §2.6、§3、設計 §3.1・§5.3）。"""
    _check_flag(inclusive, "inclusive")
    # stated_tax は None か dict だけ。0 や空の文字列を「記載なし」とみなさない。
    if stated_tax is not None and not isinstance(stated_tax, dict):
        raise TypeError(f"stated_tax は None か dict で渡す: {stated_tax!r}")
    if not lines:
        raise ValueError("明細が無い")
    for line in lines:
        _check_purchase_line(line, inclusive)

    # 課税仕入れを（税率、控除区分、割合）でまとめる。値は明細の番号（入力の順）。
    members = {}
    for index, line in enumerate(lines):
        if line["category"] in PURCHASE_NO_TAX:
            continue
        rate = PURCHASE_RATE[line["category"]]
        credit = line["credit"]
        if credit == "transitional":
            ratio = transitional_ratio(line["purchase_date"])
        elif credit == "none":
            ratio = 0
        else:  # invoice、books
            ratio = 100
        members.setdefault((rate, credit, ratio), []).append(index)

    # stated_tax は「適格」の明細がある税率だけを認める。
    stated = {} if stated_tax is None else stated_tax
    for rate, tax in stated.items():
        if not _is_rate(rate) or (rate, "invoice", 100) not in members:
            raise ValueError(f"stated_tax の税率 {rate!r} に当たる「適格」の明細が無い")
        _check_amount(tax, "stated_tax")

    # 税率の大きい順、控除区分の順、割合の大きい順。
    ordered_keys = sorted(members, key=lambda k: (-k[0], CREDITS.index(k[1]), -k[2]))

    line_tax = [0 for _ in lines]
    groups = []
    warnings = []
    for key in ordered_keys:
        rate, credit, ratio = key
        amounts = [lines[i]["amount"] for i in members[key]]
        group_amount = sum(amounts)
        full_tax = _tax_before_rounding(group_amount, rate, inclusive)

        if credit == "invoice":
            # API §3 の 5：記載額があればその額。無ければ税込の合計から計算して切り捨て。
            computed = _round(full_tax, "down")
            if rate in stated:
                group_tax = stated[rate]
                if abs(group_tax - computed) > 1:
                    warnings.append(
                        f"{rate}%：記載された税額 {group_tax}円と計算値 {computed}円の差が 1円を超える"
                    )
            elif inclusive:
                group_tax = computed
            else:
                raise ValueError(f"税抜の請求書には {rate}% の stated_tax が必要")
        else:
            # 設計 §3.1：税額 × 割合。端数処理は最後に 1 回だけ切り捨て。
            # 帳簿のみは割合 100、控除不可は 0。
            computed = _round(full_tax * Fraction(ratio, 100), "down")
            group_tax = computed
            if credit == "transitional" and ratio == 0:
                warnings.append(f"{rate}%：経過措置の控除割合が 0 の仕入れがある")

        # 明細ごとの端数処理前の税額。仕入ではさらに割合を掛ける（API §3 の 2 の手順 1）。
        values = [
            _tax_before_rounding(a, rate, inclusive) * Fraction(ratio, 100) for a in amounts
        ]
        for i, share in zip(
            members[key], _allocate(group_tax, computed, amounts, values)
        ):
            line_tax[i] = share
        groups.append(
            {
                "rate": rate,
                "credit": credit,
                "ratio": ratio,
                "amount": group_amount,
                "tax": group_tax,
            }
        )

    result_lines = [
        {"tax": tax, "cost": line["amount"] - tax if inclusive else line["amount"]}
        for line, tax in zip(lines, line_tax)
    ]
    total_tax = sum(entry["tax"] for entry in result_lines)
    total_cost = sum(entry["cost"] for entry in result_lines)
    return {
        "lines": result_lines,
        "groups": groups,
        "total_tax": total_tax,
        "total_cost": total_cost,
        "grand_total": total_cost + total_tax,
        "warnings": warnings,
    }


def tax_account(category, credit=None):
    """税額を計上する科目コード（API §2.7、科目 §2.1・§2.2）。"""
    known = tuple(SALES_RATE) + tuple(PURCHASE_RATE) + PURCHASE_NO_TAX + ("PIMP",)
    _check_code(category, known, "category")

    if category in PURCHASE_RATE:
        _check_code(credit, CREDITS, "credit")  # 課税仕入れでは必須
        if credit == "transitional":
            return TRANSITIONAL_ACCOUNT[category]
        if credit == "none":
            return None  # 控除不可は税額を計上しない
        return FULL_CREDIT_ACCOUNT[category]  # invoice、books

    # 課税仕入れ以外に credit を付けたら ValueError。
    if credit is not None:
        raise ValueError(f"{category} に控除区分は付けられない: {credit!r}")
    if category == "PIMP":
        return IMPORT_ACCOUNT
    if category in PURCHASE_NO_TAX:
        return None
    return SALES_ACCOUNT[category]


# 月次締めでの確認（API §2.8、設計 §5.5・§3.1、決定 D18）。
# 課税売上高に入れる売上の税区分（輸出免税 SEX を含む）。SNT は非課税売上高。SOUT はどちらにも入れない。
TAXABLE_SALES_CATEGORIES = ("S10", "S08R", "S08N", "S08T", "S01F", "SEX")
EXEMPT_SALES_CATEGORY = "SNT"
# 12 か月換算の課税売上高の基準（API §2.8）。これを「超える」と警告。
ANNUAL_SALES_LIMIT = 500_000_000
# 一の免税事業者等からの仕入れの上限額（設計 §3.1）。
TRANSITIONAL_CAP_CHANGE_DAY = datetime.date(2026, 10, 1)
TRANSITIONAL_CAP_NEW = 100_000_000  # 2026-10-01 以後に開始した事業年度
TRANSITIONAL_CAP_OLD = 1_000_000_000  # それより前に開始した事業年度


def monthly_tax_check(sales_totals, months, fiscal_year_start, transitional_totals):
    """月次締めでの確認（API §2.8）。警告を返すだけで、締めは止めない。"""
    # 解釈：sales_totals・transitional_totals が dict でなければ TypeError（API に定めは無い）。
    if not isinstance(sales_totals, dict):
        raise TypeError(f"sales_totals は dict で渡す: {sales_totals!r}")
    if not isinstance(transitional_totals, dict):
        raise TypeError(f"transitional_totals は dict で渡す: {transitional_totals!r}")

    for category, amount in sales_totals.items():
        _check_code(category, tuple(SALES_RATE), "sales_totals の税区分")
        _check_amount(amount, f"sales_totals[{category}]")

    # months：1〜12 の整数。bool を含め int でなければ TypeError、範囲外は ValueError。
    if isinstance(months, bool) or not isinstance(months, int):
        raise TypeError(f"months は整数で渡す: {months!r}")
    if not 1 <= months <= 12:
        raise ValueError(f"months は 1〜12: {months}")

    _check_date(fiscal_year_start, "fiscal_year_start")

    for supplier, amount in transitional_totals.items():
        if not isinstance(supplier, str) or supplier == "":
            raise ValueError(f"仕入先は空でない文字列で渡す: {supplier!r}")
        _check_amount(amount, f"transitional_totals[{supplier}]")

    taxable_sales = sum(sales_totals.get(c, 0) for c in TAXABLE_SALES_CATEGORIES)
    exempt_sales = sales_totals.get(EXEMPT_SALES_CATEGORY, 0)
    warnings = []

    # 課税売上割合 95% 以上か。割り算をせず、整数で比べる。分母が 0円以下なら None。
    denominator = taxable_sales + exempt_sales
    if denominator <= 0:
        ratio_at_least_95 = None
    else:
        ratio_at_least_95 = taxable_sales * 100 >= denominator * 95
        if not ratio_at_least_95:
            warnings.append(
                f"課税売上割合が 95% 未満（課税売上高 {taxable_sales}円、分母 {denominator}円）"
            )

    # 12 か月換算：課税売上高 × 12 ÷ months の床関数。
    annualized = taxable_sales * 12 // months
    over_500m = annualized > ANNUAL_SALES_LIMIT
    if over_500m:
        warnings.append(f"課税売上高（12か月換算）が 5億円を超える: {annualized}円")

    cap = (
        TRANSITIONAL_CAP_NEW
        if fiscal_year_start >= TRANSITIONAL_CAP_CHANGE_DAY
        else TRANSITIONAL_CAP_OLD
    )
    # 解釈：「名前の昇順」は Python の文字列の比較（Unicode のコードポイント順）で並べる。
    suppliers_over_cap = sorted(s for s, amount in transitional_totals.items() if amount > cap)
    for supplier in suppliers_over_cap:
        warnings.append(
            f"免税事業者等からの仕入れの累計が上限額 {cap}円を超える: {supplier}"
            f"（{transitional_totals[supplier]}円）"
        )

    return {
        "taxable_sales": taxable_sales,
        "exempt_sales": exempt_sales,
        "ratio_at_least_95": ratio_at_least_95,
        "annualized_taxable_sales": annualized,
        "over_500m": over_500m,
        "transitional_cap": cap,
        "suppliers_over_cap": suppliers_over_cap,
        "warnings": warnings,
    }


# 消費税の期末振替（API §2.9、設計 tax-closing.md §1.1・§2.1、決定 D19）。
# 仮受消費税の科目（科目 §2.1）と仮払消費税の科目（科目 §2.2）。1174（輸入）を含む。
CLOSING_SALES_ACCOUNTS = ("2150", "2151", "2152", "2153", "2154")
CLOSING_PURCHASE_ACCOUNTS = ("1170", "1171", "1172", "1173", "1174", "1175", "1176", "1177")
INTERIM_PAID_ACCOUNT = "1178"  # 仮払消費税等（中間納付）
TAX_PAYABLE_ACCOUNT = "2133"  # 未払消費税等
TAX_RECEIVABLE_ACCOUNT = "1166"  # 未収消費税等
MISC_INCOME_ACCOUNT = "7140"  # 雑収入
MISC_LOSS_ACCOUNT = "7520"  # 雑損失
# 許容差の下限（API §2.9）。
CLOSING_TOLERANCE_FLOOR = 10_000


def _check_balances(balances, allowed, name):
    """{科目コード: 残高} の検査。dict でなければ TypeError、知らない科目は ValueError。"""
    if not isinstance(balances, dict):
        raise TypeError(f"{name} は dict で渡す: {balances!r}")
    for account, amount in balances.items():
        _check_code(account, allowed, f"{name} の科目コード")
        _check_amount(amount, f"{name}[{account}]")


def tax_closing(sales_balances, purchase_balances, interim_paid, annual_tax, sales_by_rate):
    """消費税の期末振替の仕訳の行と、入力した年税額の検査（API §2.9）。"""
    _check_balances(sales_balances, CLOSING_SALES_ACCOUNTS, "sales_balances")
    _check_balances(purchase_balances, CLOSING_PURCHASE_ACCOUNTS, "purchase_balances")
    _check_amount(interim_paid, "interim_paid")
    _check_amount(annual_tax, "annual_tax")
    if not isinstance(sales_by_rate, dict):
        raise TypeError(f"sales_by_rate は dict で渡す: {sales_by_rate!r}")
    for rate, amount in sales_by_rate.items():
        if not _is_rate(rate):
            raise ValueError(f"sales_by_rate の税率が正しくない: {rate!r}")
        _check_amount(amount, f"sales_by_rate[{rate}]")

    sales_total = sum(sales_balances.values())
    purchase_total = sum(purchase_balances.values())

    difference = (sales_total - purchase_total) - annual_tax
    payable = max(annual_tax - interim_paid, 0)
    receivable = max(interim_paid - annual_tax, 0)

    lines = []

    def add(account, debit, credit):
        # 額が 0円の行は出さない。
        if debit != 0 or credit != 0:
            lines.append({"account": account, "debit": debit, "credit": credit})

    # 1. 仮受消費税（コードの昇順）：正なら借方、負なら貸方に絶対値。
    for account in sorted(sales_balances):
        balance = sales_balances[account]
        add(account, max(balance, 0), max(-balance, 0))
    # 2. 仮払消費税（コードの昇順）：正なら貸方、負なら借方。
    for account in sorted(purchase_balances):
        balance = purchase_balances[account]
        add(account, max(-balance, 0), max(balance, 0))
    # 3. 中間納付：正なら貸方、負なら借方。
    add(INTERIM_PAID_ACCOUNT, max(-interim_paid, 0), max(interim_paid, 0))
    # 4. 未払消費税等の貸方、または未収消費税等の借方。
    add(TAX_PAYABLE_ACCOUNT, 0, payable)
    add(TAX_RECEIVABLE_ACCOUNT, receivable, 0)
    # 5. 差額：正なら雑収入の貸方、負なら雑損失の借方。
    if difference > 0:
        add(MISC_INCOME_ACCOUNT, 0, difference)
    else:
        add(MISC_LOSS_ACCOUNT, -difference, 0)

    assert sum(l["debit"] for l in lines) == sum(l["credit"] for l in lines)

    # 概算の年税額：Σ(対価 × 税率) を 100 で割った床関数 − 仮払の残高の合計。
    # 解釈：床関数は数直線上の小さい側（負なら絶対値が大きくなる側。Python の //）。
    gross = sum(rate * amount for rate, amount in sales_by_rate.items())
    estimate = gross // 100 - purchase_total
    # 許容差：|概算| の 1%（床関数）と 10,000円の大きい方。
    tolerance = max(abs(estimate) // 100, CLOSING_TOLERANCE_FLOOR)
    warning = abs(annual_tax - estimate) > tolerance

    return {
        "lines": lines,
        "difference": difference,
        "payable": payable,
        "receivable": receivable,
        "estimate": estimate,
        "tolerance": tolerance,
        "warning": warning,
    }
