# erpnext-japan MCP サーバ（骨格）

AI が ERPNext を操作するための MCP サーバです。道具は 4 つです（上限 20）。

| ツール | 内容 | 必要な権限 |
|---|---|---|
| `ping` | ERPNext への疎通確認。認証したユーザ名を返す | なし |
| `get_company_info` | 会社の基本情報（会社名、略称、国、通貨、登録番号） | Company の読み取り |
| `get_monthly_tax_check` | 月次締めでの消費税の確認（読み取り）。税率ごとの対価・税額、仕訳との突き合わせ、課税売上割合・12 か月換算・経過措置の上限額の判定と警告 | GL Entry・Company の読み取り、窓口で可 |
| `close_consumption_tax` | 消費税の期末振替（書き込み）。既定は計画だけ。確定は `execute=True` と計画の `plan_id` が必要。戻り値に警告・概算・差額・未払/未収の内訳と仕訳の行 | 会計の管理者（窓口で可）。ERPNext 側でも確かめる |

ERPNext には Frappe アプリ `erpnext_japan` が入っている必要があります（月次の確認・期末振替・窓口は、このアプリの関数です）。

## 安全設計

CLAUDE.md の「MCP サーバの安全設計」を、次のように実装しています。

- **ERPNext のロール権限に従う**：ERPNext のユーザに発行した API キーで接続し、ERPNext 側でそのユーザの権限が効きます。さらに起動時に各ツールの必要な権限を確かめ、**権限が足りないツールは登録しません**（一覧にも出ません）。
- **汎用 CRUD・任意メソッド実行・SQL を公開しない**：登録できるツール名を許可一覧（`registry.ALLOWED_TOOL_NAMES`）に限り、`sql`・`get_doc`・`run_method` などを含む名前は拒否します。ERPNext への接続クラスも、ツールが使う操作だけを個別のメソッドとして持ち、汎用の入口を持ちません。
- **書き込みは既定で dry-run、実行時は監査ログ必須**：書き込みツールには既定 `False` の `execute` 引数を必須にしています。`execute=False` では計画だけを返します。`execute=True` では実行の前後に監査ログ（JSON Lines）を書き、前のログが書けなければ実行しません。実行が失敗したときも記録し、理由を返します（確定はしない）。
- **書き込みの権限は窓口で確かめる**（決定記録 D20）：起動時に Frappe アプリの窓口 `erpnext_japan.mcp_api.capabilities` に、道具ごとに「使えるか」（真偽だけ）を問い合わせ、真のときだけ登録します。窓口が使えない・答えが無い・真でないときは登録しません（失敗したときに開かない）。認証できなければ起動しません。ERPNext 側の関数も役割を確かめます（二重の確認）。
- **確定する内容は計画と同じ**：期末振替の確定には計画の `plan_id` が必要で、ERPNext が確定のときに計画を計算し直して照合し、合わなければ断ります。同じ会社の確定はロックして一つずつにし、確定済みは事業年度に 1 本までです。

テスト（`tests/test_safety.py`）で、これらを確かめています。

## 使い方

```sh
cd mcp-server
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements-dev.lock
.venv/bin/pip install --no-deps --no-build-isolation -e .
.venv/bin/pytest            # ユニットテスト（ERPNext は偽装）
```

依存は `requirements-dev.lock` で版とハッシュを固定しています。PyPI の中身がすり替わると、ハッシュが合わず導入が止まります。依存を更新するときは、新しい仮想環境で `pip install -e ".[dev]"` を実行し、テストが通ったら、その版の一覧とハッシュで `requirements-dev.lock` を作り直します。

ERPNext に接続して起動する（stdio）:

```sh
ERPNEXT_URL=http://127.0.0.1:8080 \
ERPNEXT_API_KEY=... ERPNEXT_API_SECRET=... \
.venv/bin/erpnext-japan-mcp
```

| 環境変数 | 内容 |
|---|---|
| `ERPNEXT_URL` | ERPNext の URL |
| `ERPNEXT_API_KEY` / `ERPNEXT_API_SECRET` | 操作するユーザの API キー。そのユーザの権限の範囲でしか操作できない |
| `ERPNEXT_MCP_AUDIT_LOG` | 監査ログの場所（既定 `~/.local/state/erpnext-japan-mcp/audit.jsonl`） |

## 検証環境での確認

`deploy/dev` の検証環境を使うと、権限のあるユーザと無いユーザの両方で確かめられます。

```sh
deploy/dev/setup.sh            # ERPNext を起動
deploy/dev/mcp-test-keys.sh    # 検証用ユーザ 2 人の API キーを deploy/dev/.env に書く
cd mcp-server
set -a; . ../deploy/dev/.env; set +a
ERPNEXT_URL=http://127.0.0.1:8080 ERPNEXT_API_KEY=$MCP_FULL_API_KEY ERPNEXT_API_SECRET=$MCP_FULL_API_SECRET \
  .venv/bin/python scripts/smoke_client.py
```

`MCP_NOPERM_*`（ロールなしのユーザ）で実行すると、`get_company_info` が一覧に出ないことを確かめられます。

## 導入の道具を作るときの注意

PDF を作る Chromium は、MCP からは用意しない（任意のコマンドを実行しない設計のため）。Frappe アプリ `erpnext_japan` の導入・移行の処理が用意する（決定記録 D17）。導入の道具では、導入の後に適格請求書の PDF を 1 回作り、1 回目から成功することを確かめる。
