# 税計算の部品の入出力（v0.1）

- 状態：税ロジック。別セッションのレビューと、二重実装の照合を経て確定する。
- 規則の正本は [tax-categories.md](tax-categories.md) と [決定記録](../decisions/2026-12-22-tax-categories.md)。この文書は、関数の名前と入出力、および規則だけでは決まらない細部を定める。
- ERPNext に依存しない純粋な Python（3.12、標準ライブラリのみ）で書く。画面や伝票への組み込みは次の単位で行う。
- 二重実装：主実装は `erpnext_japan/tax/core.py`、参照実装は `tests/reference/tax_reference.py`。参照実装は、主実装を見ずに文書だけから書く。

## 1. 共通の決まり
- 金額は円の整数（`int`）。`bool`、小数、文字列は `TypeError`。返品・値引きは負の金額で渡す。
- 日付は `datetime.date`（`datetime` は `TypeError`）。必要な日付が `None` なら `ValueError`。
- 計算の途中で浮動小数点数を使わない。
- 知らないコード・税率（型が違うもの、`10.0` や `True` を含む）、認めない組合せ、`category` か `amount` の無い明細は `ValueError`。黙って補わない。明細に `credit` か `purchase_date` が無ければ `None` と同じに扱う。知らない項目は無視する。
- `inclusive`・`transitional` が `bool` でなければ `TypeError`。
- 2019-10-01（今の税率の開始日）より前の `delivery_date`・`purchase_date` は扱わない。§2.1 と §2.3 では `ValueError`。
- 1 つの入力に誤りが 2 つ以上あるとき、どの例外になるかは決めない。
- 返す値は `dict`・`list`・`int`・`str` だけで作る。

## 2. 関数

### 2.1 `sales_category(nature, item_kind, delivery_date, transitional=False) -> str`
- `nature`：`"taxable"`、`"export"`、`"exempt"`、`"out_of_scope"`。人が判定した取引の性質（設計 §4.1 の 1〜4）。
- `item_kind`：`"standard"`、`"food"`（飲食料品）、`"newspaper"`（週2回以上発行の定期購読）。
- `transitional`：経過的な取扱い（引下げＱ＆Ａ 問1-6）の要件を満たすと、人が判定した場合に `True`。引下げ期間中の飲食料品だけに効く。それ以外では結果を変えない。
- `delivery_date` は `nature` によらず必須。`item_kind` も `nature` によらず確かめる。返品では元の取引の引渡し日を渡す（設計 §5.2）。返すのは設計 §2 の税区分コード。

### 2.2 `purchase_category(item_kind, seller_rate) -> str`
- `seller_rate`：売り手が請求書で適用した税率（10、8、1）。
- 返すのは P10・P08R・P01F・P08N。`standard` は 10 だけ、`newspaper` は 8 だけ、`food` は 8 か 1 を認める。

### 2.3 `expected_purchase_rate(item_kind, purchase_date) -> int`
- 引渡し日から求めた税率。経過的な取扱いは考えない。売り手の税率と違うときに警告を出すために使う。

### 2.4 `transitional_ratio(purchase_date) -> int`
- 免税事業者等からの仕入れの控除割合（80・70・50・30・0）。2023-10-01 より前は `ValueError`。

### 2.5 `sales_tax(lines, inclusive, rounding="down") -> dict`
- `lines`：`{"category": 税区分, "amount": 金額}` のリスト。空なら `ValueError`。
- `inclusive`：`True` なら金額は税込、`False` なら税抜。1 枚の請求書で混ぜない。
- `rounding`：`"down"`（切り捨て）、`"half_up"`（四捨五入）、`"up"`（切り上げ）。
- 返す値：

```
{"by_rate": {10: {"amount": 対価の合計, "tax": 税額}, ...},          # 課税売上の明細がある税率だけ（合計が 0円でも出す）
 "by_category": {"S10": {"amount": 対価の合計, "tax": 割り振った税額}, ...},  # 出てきた税区分すべて。課税売上以外の tax は 0
 "total_tax": 税額の合計, "grand_total": 請求額（税込）}
```

- `amount` は入力と同じ基準（税込なら税込）の合計。

### 2.6 `purchase_tax(lines, inclusive, stated_tax=None) -> dict`
- `lines`：`{"category", "amount", "credit", "purchase_date"}` のリスト。空なら `ValueError`。
- `credit`：P10・P08R・P01F・P08N では `"invoice"`（適格）、`"transitional"`（経過措置）、`"books"`（帳簿のみ）、`"none"`（控除不可）のどれか。PNT・POUT・PRC では `None`。
- `purchase_date`：P10・P08R・P01F・P08N で必須。ほかの税区分では使わず、確かめない。返品では元の仕入日を渡す。税率と日付が合うか、2019-10-01 より前でないかは、ここでは確かめない（呼び出し側が §2.3 で確かめる）。
- `stated_tax`：`{税率: 請求書に記載された税額}`。「適格」の明細だけを対象とする。「適格」の明細が無い税率を渡したら `ValueError`。
- PIMP は対象外（`ValueError`）。
- `inclusive=False` のとき、課税仕入れの明細はすべて「適格」で、その税率の `stated_tax` が必要。満たさなければ `ValueError`。PNT・POUT・PRC の明細は、税抜の請求書に混ざってよい。
- 返す値：

```
{"lines": [{"tax": 仮払消費税, "cost": 本体に計上する額}, ...],   # 入力と同じ順
 "groups": [{"rate", "credit", "ratio", "amount", "tax"}, ...],
 "total_tax": 仮払消費税の合計, "total_cost": 本体の合計, "grand_total": 支払額（税込）,
 "warnings": [文字列, ...]}
```

- `groups` は、課税仕入れを（税率、控除区分、割合）でまとめたもの。`ratio` は「経過措置」では §2.4 の割合、「適格」「帳簿のみ」は 100、「控除不可」は 0。並びは税率の大きい順、控除区分は invoice・transitional・books・none の順、割合の大きい順。
- `cost`：税込なら `amount − tax`、税抜なら `amount`。

### 2.7 `tax_account(category, credit=None) -> str | None`
- 税額を計上する科目コード（[chart-of-accounts.md](chart-of-accounts.md) §2.1・§2.2）。税額を計上しない組合せは `None`。
- 売上の税区分では `credit` は `None`。課税仕入れでは必須。PIMP は 1174（`credit` は `None`）。SEX・SNT・SOUT・PNT・POUT・PRC は `None`。これらに `credit` を付けたら `ValueError`。

## 3. 細部の決まり（決定記録 D8〜D11）
1. **負の金額の端数処理**：絶対値で処理してから符号を戻す。同じ内容の請求書と、その全部の返品の合計が 0円になる。
2. **割り振り**：確定した税額 T を、要素（売上では税区分、仕入では明細）に次の手順で割り振る（D11）。
   1. 各要素の端数処理前の税額を計算する。税込なら 金額 × 税率 ÷ (100＋税率)、税抜なら 金額 × 税率 ÷ 100。仕入ではさらに `ratio` ÷ 100 を掛ける。
   2. 符号を決める。T が負、または、T が 0円で最初の「0円でない要素」の金額が負なら、T と 1 の値の符号をすべて逆にして 3 以降を行い、最後に結果の符号を戻す。
   3. 各要素の値を床関数（小さい側の整数）で丸める。値から床関数の値を引いたものを小数部分とする。
   4. T と、3 の合計との差 d を求める。金額が 0円の要素を除いた要素の数を n とし、d を n で割った商 q（床関数）と余り r（0 以上 n 未満）を求める。金額が 0円でない要素のすべてに q を足し、小数部分の大きい要素から順に r 個へ 1円ずつ足す。
   5. 金額が 0円の要素は 0円とする。すべての要素が 0円なのに T が 0円でなければ `ValueError`。
   - 差 d は、T が計算値と同じなら 0 以上 n 以下になる。`stated_tax` が計算値と違うと、負にも n より大きくもなる。このとき、ごく小さい正の明細に −1円の税額が付くことがある。内訳の 1円のずれなので、そのまま認める。
3. **仕入の丸めの単位**：1 回の呼び出し（請求書 1 枚）の中で、`groups` の単位ごとに合計してから 1 回だけ切り捨てる。
4. **割り振りの順序**：小数部分が同じなら、仕入では入力の順で先の明細、売上では税区分コードの順で先の税区分を優先する。2 の「最初の要素」も同じ順で決める。
5. **「適格」の税額**：`stated_tax` があればその額。無ければ税込の合計から計算して切り捨てる。`stated_tax` と計算値（税抜なら税抜の合計から計算して切り捨てた額）の差が 1円を超えたら `warnings` に 1 件加える。
6. **割合が 0 の「経過措置」**（2031-10-01 以後）：税額は 0円とし、`warnings` に 1 件加える（税率ごとに 1 件）。
7. 警告の順序は `groups` の順。文言は自由で、照合では件数だけを比べる。

## 4. この部品で扱わないこと
- 取引の性質、飲食料品かどうか、経過的な取扱いの要件の判定（人か上位の部品が判定する）。
- 控除区分の既定値（仕入先の情報が要る）、上限額の確認、課税売上割合の計算。
- 値引きを税率ごとに分けること。分けた後の金額を渡す。
