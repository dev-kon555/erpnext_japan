# SPDX-License-Identifier: GPL-3.0-only
"""消費税の期末締め（税ロジック）。設計 docs/design/tax-closing.md、決定記録 D19。

1. 期末振替の計画（書き込まない）と、会計の管理者による確定（Journal Entry を 1 本作って確定する）
2. 期末の Period Closing Voucher を確定するときの判定（振替の確定、仮受・仮払の残高 0、期末の判定）
"""

import hashlib
import json

import frappe
from frappe.utils import flt, getdate

from erpnext_japan.accounting import chart as chart_definition
from erpnext_japan.tax import core
from erpnext_japan.tax.monthly import _months, _sales_totals

MARKER = "jp_tax_closing"
REASON = "jp_tax_exception_reason"
CLEARED = (*core.CLOSING_SALES, *core.CLOSING_PURCHASE, core.INTERIM_ACCOUNT)
MANAGER = "Accounts Manager"


def _whole_yen(value):
    """入力の年税額は円の整数だけを受け付ける（小数を黙って切り捨てない）。"""
    if isinstance(value, bool):
        frappe.throw("年税額は円の整数で入れる", title="消費税")
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.lstrip("-").isdigit():
        return int(text)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    frappe.throw(f"年税額は円の整数で入れる（{value!r}）", title="消費税")


def _fiscal_year(name):
    values = frappe.db.get_value("Fiscal Year", name, ["year_start_date", "year_end_date"], as_dict=True)
    if not values:
        frappe.throw(f"事業年度 {name} が無い", title="消費税")
    return getdate(values.year_start_date), getdate(values.year_end_date)


def _accounts(company):
    """振替に使う科目。番号だけでなく名前も定義と同じかを確かめる（空き番号を別の用途に使っている会社で、無関係な科目を動かさない）。"""
    numbers = (*CLEARED, core.PAYABLE_ACCOUNT, core.RECEIVABLE_ACCOUNT, core.GAIN_ACCOUNT, core.LOSS_ACCOUNT)
    defined = {row["code"]: row["name"] for row in chart_definition.accounts() if row["code"] in numbers}
    rows = frappe.get_all("Account", filters={"company": company, "account_number": ("in", list(numbers))},
                          fields=["name", "account_number", "account_name"])
    found = {row.account_number: row.name for row in rows}
    missing = sorted(set(numbers) - set(found))
    if missing:
        frappe.throw(f"{company} に科目 {', '.join(missing)} が無い。移行の処理（bench migrate）で科目を足す", title="消費税")
    different = sorted(f"{row.account_number}（{row.account_name}、定義は {defined[row.account_number]}）"
                       for row in rows if row.account_name != defined[row.account_number])
    if different:
        frappe.throw(f"{company} の科目が定義と違うので、消費税の期末振替に使えない：{'、'.join(different)}", title="消費税")
    return found


def _balances(company, names, end):
    """事業年度の末日の時点の残高（借方 − 貸方）。"""
    rows = frappe.db.sql(
        """
        select account, sum(debit - credit) from `tabGL Entry`
        where company = %s and is_cancelled = 0 and posting_date <= %s and account in %s
        group by account
        """,
        (company, end, tuple(names.values())),
    )
    by_name = {account: int(round(flt(amount))) for account, amount in rows}
    return {number: by_name.get(name, 0) for number, name in names.items()}


def _judgement(company, start, end):
    totals = _sales_totals(company, start, end)
    totals.pop(None, None)
    return core.monthly_tax_check(totals, _months(start, end), start, {})


def judgement_passes(check):
    return check["ratio_at_least_95"] is not False and not check["over_500m"]


def closing_entries(company, fiscal_year, docstatus=1):
    return frappe.get_all("Journal Entry", filters={"company": company, MARKER: fiscal_year, "docstatus": docstatus}, pluck="name")


def plan_tax_closing(company, fiscal_year, annual_tax):
    """期末振替の計画。何も書き込まない。"""
    if frappe.db.get_value("Company", company, "chart_of_accounts") != chart_definition.CHART_NAME:
        frappe.throw(f"{company} は日本向けの科目表の会社ではない", title="消費税")
    annual_tax = _whole_yen(annual_tax)
    start, end = _fiscal_year(fiscal_year)
    if existing := closing_entries(company, fiscal_year):
        frappe.throw(f"{fiscal_year} の消費税の期末振替は確定済み（{existing[0]}）。作り直すときは取り消してから", title="消費税")
    check = _judgement(company, start, end)
    if not judgement_passes(check):
        frappe.throw(
            "期末の判定を外れた（課税売上割合 95% 未満、または課税売上高 5億円超）。v0.1 の自動の振替は使えない。"
            "振替の仕訳を手で作って「消費税の期末振替」に事業年度を入れ、Period Closing Voucher に理由を書く（D19）",
            title="消費税",
        )
    names = _accounts(company)
    balances = _balances(company, {n: names[n] for n in CLEARED}, end)
    sales_by_rate = {}
    for category, amount in _sales_totals(company, start, end).items():
        rate = core.SALES_RATES.get(category)
        if rate:
            sales_by_rate[rate] = sales_by_rate.get(rate, 0) + amount
    result = core.tax_closing(
        {n: -balances[n] for n in core.CLOSING_SALES},  # 仮受消費税は貸方を正にして渡す（_balances は借方 − 貸方）
        {n: balances[n] for n in core.CLOSING_PURCHASE},
        balances[core.INTERIM_ACCOUNT],
        annual_tax,
        sales_by_rate,
    )
    for line in result["lines"]:
        line["account_name"] = names[line["account"]]
    plan = {"company": company, "fiscal_year": fiscal_year, "posting_date": str(end), "annual_tax": annual_tax,
            "judgement": check, **result}
    plan["plan_id"] = plan_id(plan)
    return plan


def plan_id(plan):
    """計画の番号。確定する内容（会社・事業年度・日付・年税額・行・差額・未払・未収）から作る短い要約（D20）。"""
    content = {key: plan[key] for key in ("company", "fiscal_year", "posting_date", "annual_tax", "difference", "payable",
                                          "receivable", "estimate", "tolerance", "warning")}
    content["lines"] = [[line["account"], line["debit"], line["credit"]] for line in plan["lines"]]
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


@frappe.whitelist()
def make_tax_closing(company, fiscal_year, annual_tax, execute=False, plan_id=None):
    """会計の管理者だけが使える。execute が偽なら計画だけを返す（既定）。真なら仕訳を作って確定する。

    確定には、計画の結果の plan_id が要る。確定のときにサーバで計画を計算し直し、その番号と一致しなければ断る（D20）。
    """
    frappe.only_for(MANAGER)
    frappe.has_permission("Company", "read", company, throw=True)
    plan = plan_tax_closing(company, fiscal_year, annual_tax)
    if not frappe.utils.cint(execute):
        return {"executed": False, **plan}
    if not plan_id or str(plan_id) != plan["plan_id"]:
        frappe.throw(
            "計画の番号が無いか、今の内容と合わない（計画の後に請求書などが変わった）。計画を作り直して確かめてから確定する",
            title="消費税",
        )
    entry = frappe.get_doc(
        doctype="Journal Entry",
        voucher_type="Journal Entry",
        company=company,
        posting_date=plan["posting_date"],
        title=f"消費税の期末振替（{fiscal_year}）",
        user_remark=(f"消費税の期末振替。入力の年税額 {plan['annual_tax']:,}円、概算 {plan['estimate']:,}円、"
                     f"差額 {plan['difference']:,}円（不課税）"),
        **{MARKER: fiscal_year},
    )
    for line in plan["lines"]:
        entry.append("accounts", {"account": line["account_name"], "debit_in_account_currency": line["debit"],
                                  "credit_in_account_currency": line["credit"]})
    try:
        entry.insert()
        entry.submit()
    except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
        # 同時に別の確定が進んでいてロックで待ちきれなかった。内部の誤りにせず、確かめ直しを促す（D20）
        frappe.db.rollback()
        frappe.throw("同時に別の確定が進んでいたため、確定しなかった。計画を作り直して、確定済みかどうかを確かめる", title="消費税")
    entry.add_comment("Comment", f"消費税の期末振替を {frappe.session.user} が確定した。概算との差の警告：{'あり' if plan['warning'] else 'なし'}")
    return {"executed": True, "journal_entry": entry.name, **plan}


def check_closing_entry(doc, method=None):
    """印の付いた仕訳（Journal Entry の validate・before_submit）：日付は事業年度の末日、確定済みは 1 事業年度に 1 本まで。"""
    fiscal_year = doc.get(MARKER)
    if not fiscal_year:
        return
    _, end = _fiscal_year(fiscal_year)
    if getdate(doc.posting_date) != end:
        frappe.throw(f"消費税の期末振替の仕訳の日付は、事業年度 {fiscal_year} の末日（{end}）にする", title="消費税")
    if method == "before_submit":
        # 同じ会社の確定を一つずつにする（D20）。会社の行をロックしてから、ロックを取る読み込みで数える。
        # ロックを取らない読み込みは、REPEATABLE READ ではトランザクションの最初の時点の内容を読み、
        # 先に確定した仕訳が見えないことがある（#43 のレビューの指摘）。for update の読み込みは最新の確定済みを読む。
        frappe.db.sql("select name from `tabCompany` where name = %s for update", doc.company)
        others = [name for (name,) in frappe.db.sql(
            """select name from `tabJournal Entry`
            where company = %s and jp_tax_closing = %s and docstatus = 1 and name != %s for update""",
            (doc.company, fiscal_year, doc.name or ""),
        )]
        if others:
            frappe.throw(f"{fiscal_year} の消費税の期末振替は確定済み（{others[0]}）", title="消費税")


def check_period_closing(doc, method=None):
    """期末の Period Closing Voucher を確定する前の判定（D19、設計 tax-closing.md §4）。"""
    if frappe.db.get_value("Company", doc.company, "chart_of_accounts") != chart_definition.CHART_NAME:
        return
    fiscal_year = doc.fiscal_year
    start, end = _fiscal_year(fiscal_year)
    if getdate(doc.period_end_date) != end:
        return  # 事業年度の途中で終わるものは止めない
    problems = []
    if not closing_entries(doc.company, fiscal_year):
        problems.append(f"{fiscal_year} の消費税の期末振替の仕訳が確定していない")
    names = _accounts(doc.company)
    left = {n: v for n, v in _balances(doc.company, {n: names[n] for n in CLEARED}, end).items() if v}
    if left:
        problems.append("仮受・仮払消費税（中間納付を含む）の残高が 0 でない：" + "、".join(f"{n} {v:,}円" for n, v in sorted(left.items())))
    check = _judgement(doc.company, start, end)
    reason = (doc.get(REASON) or "").strip()
    if not judgement_passes(check):
        if not reason:
            problems.append("期末の判定を外れた（課税売上割合 95% 未満、または課税売上高 5億円超）。理由を書けば、この判定だけを免除する")
        elif MANAGER not in frappe.get_roles():
            problems.append("期末の判定を免除できるのは会計の管理者だけ")
    if problems:
        frappe.throw("期末の締めの前に、消費税の締めを済ませる：<br>" + "<br>".join(problems), title="消費税")
    if reason and not judgement_passes(check):
        frappe.msgprint(f"期末の判定を外れたが、理由により免除した（{frappe.session.user}）：{reason}", title="消費税",
                        indicator="orange")
