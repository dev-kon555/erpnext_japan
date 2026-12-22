# ライセンスは GPL-3.0-only

- 日付：2026-12-22
- 判断者：オーナー
- 状態：決定

## 判断
リポジトリのすべての成果物を GNU General Public License v3.0 only（SPDX: `GPL-3.0-only`）で提供する。対象は Frappe アプリ `erpnext_japan`、MCP サーバ、Agent Skills、文書。

## 根拠
- 土台の ERPNext は GPL-3.0 で提供されている。ERPNext と組み合わせて動く Frappe アプリを同じ GPL v3 にすれば、ライセンスの整合を個別に検討せずに済む。Frappe Framework 本体は MIT で、GPL v3 と両立する。
- 成果物を分けず「すべて」を同じライセンスにする。そうすれば、Frappe アプリ・MCP サーバ・Skills の間でコードを移しても条件が変わらない。
- 「v3 以降（or-later）」ではなく「v3 のみ（only）」にする。将来の GPL の版でどんな条件になるかは、今は判断できない。だから、今内容を確認できる v3 に限る。v3 以外を認める必要が出たら、そのときに改めて判断する。

## 反映先
- `LICENSE`：GPL v3 の全文（gnu.org の原文）。
- `README.md`：ライセンスの節と SPDX 識別子 `GPL-3.0-only`。
- これから作るソースファイル：ヘッダに `SPDX-License-Identifier: GPL-3.0-only` を書く。Frappe アプリのメタデータ（pyproject.toml の license など）にも同じ識別子を使う。
