# erpnext-japan MCP サーバ（骨格）

AI が ERPNext を操作するための MCP サーバです。v0.1 の骨格で、ツールは読み取り専用の 2 つだけです。

| ツール | 内容 | 必要な権限 |
|---|---|---|
| `ping` | ERPNext への疎通確認。認証したユーザ名を返す | なし |
| `get_company_info` | 会社の基本情報（会社名、略称、国、通貨、登録番号） | Company の読み取り |

## 安全設計

CLAUDE.md の「MCP サーバの安全設計」を、次のように実装しています。

- **ERPNext のロール権限に従う**：ERPNext のユーザに発行した API キーで接続し、ERPNext 側でそのユーザの権限が効きます。さらに起動時に各ツールの必要な権限を確かめ、**権限が足りないツールは登録しません**（一覧にも出ません）。
- **汎用 CRUD・任意メソッド実行・SQL を公開しない**：登録できるツール名を許可一覧（`registry.ALLOWED_TOOL_NAMES`）に限り、`sql`・`get_doc`・`run_method` などを含む名前は拒否します。ERPNext への接続クラスも、ツールが使う操作だけを個別のメソッドとして持ち、汎用の入口を持ちません。
- **書き込みは既定で dry-run、実行時は監査ログ必須**：書き込みツールには既定 `False` の `execute` 引数を必須にしています。`execute=False` では計画だけを返します。`execute=True` では実行の前後に監査ログ（JSON Lines）を書き、前のログが書けなければ実行しません。書き込み権限の確かめ方は最初の書き込みツールを作るときに決めるので、それまでは書き込み系の権限を宣言したツールは公開しません（安全側）。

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
