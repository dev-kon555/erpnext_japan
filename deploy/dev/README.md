# ERPNext 検証環境（開発用）

v0.0 探査と同じ ERPNext 16.60.0 / Frappe 16.60.2 を、空の状態から再現する手順です。ダミー会社でセットアップを済ませ、ログイン画面に到達するまでを自動で行います。

- 構成は公式の [frappe_docker](https://github.com/frappe/frappe_docker) の `pwd.yml`（MIT）をもとにしています。
- 公開するのは **127.0.0.1:8080 だけ** です。LAN には出しません。
- 秘密情報（パスワード）は `setup.sh` が乱数で作り、`deploy/dev/.env`（権限 600）に置きます。`.env` は `.gitignore` 済みで、リポジトリには入りません。
- 会社・利用者はすべて架空のものです。

## 前提

- Apple Silicon の Mac で colima（6 CPU / 12 GiB / ディスク 60 GiB 以上を推奨）が動いていること。ほかの Docker 環境でも動く想定ですが、確認はしていません。
- `docker` と `docker compose` が使えること。Homebrew で入れた compose を Docker CLI が見つけられない場合は、`~/.docker/config.json` に次を足します。

  ```json
  "cliPluginsExtraDirs": ["/opt/homebrew/lib/docker/cli-plugins"]
  ```

- colima で、Docker の既定の公開先を 127.0.0.1 にしておくことを推奨します（`~/.colima/default/colima.yaml` の `docker: ip: 127.0.0.1`）。compose 側でも `127.0.0.1:8080` を明示しているので、二重の守りになります。

## 起動する

```sh
deploy/dev/setup.sh
```

`setup.sh` は次を順に行います。

1. `.env` が無ければ、乱数のパスワードで作る。
2. イメージ `erpnext-japan-dev:16.60.0` を作る（`frappe/erpnext:v16.60.0` に日本語フォント `fonts-noto-cjk` と、PDF を作る Chromium を加える。Chromium は `install_chromium.py` が版とハッシュを確かめて入れる。決定記録 D17）。
3. コンテナを起動し、サイト `frontend` の作成を待つ。
4. セットアップウィザードを、次のダミー会社で完了する。

   | 項目 | 値 |
   |---|---|
   | 会社 | 検証用架空商事株式会社（略称 KSK） |
   | 国 / 通貨 / タイムゾーン / 言語 | Japan / JPY / Asia/Tokyo / ja |
   | 勘定科目 | Standard |
   | 会計年度 | 2026-04-01〜2027-03-31 |
   | 管理ユーザ | setup-owner@example.com（パスワードは `.env` の `OWNER_PASSWORD`） |

5. `verify.sh` で受け入れ条件を確かめる。

ブラウザで http://127.0.0.1:8080 を開き、管理ユーザでログインできます。`Administrator` のパスワードは `.env` の `ADMIN_PASSWORD` です。

## 確かめる

```sh
deploy/dev/verify.sh
```

次を確かめ、1 つでも満たさなければ終了コード 1 を返します。

- `127.0.0.1:8080/login` がログインフォームを返し、管理ユーザでログインできる
- コンテナの公開先が 127.0.0.1 だけで、LAN の IP からは接続できない
- セットアップが済み、会社が JPY / Japan、会計年度が 2026-04-01〜2027-03-31
- 版が Frappe 16.60.2 / ERPNext 16.60.0 で、日本語フォントが入っている
- backend・queue のコンテナに、実行できる Chromium がある（最初の PDF が失敗しない）

## 止める・消す

```sh
cd deploy/dev
docker compose stop          # 止める（データは残る）
docker compose start         # 再開する
docker compose down -v       # コンテナとデータをすべて消す（空の状態に戻す）
rm .env                      # パスワードも作り直す場合
```

## 試験用の環境（erpnext_japan 入り、127.0.0.1:8081）

道具呼び出しの試験と、画面での確認のための環境です。8080 の検証環境（erpnext だけ、科目表 Standard）は変えません。

```sh
deploy/dev/probe-env.sh     # main の最新で実行する。先に setup.sh でイメージを作っておく
```

- 公開は 127.0.0.1:8081 だけ。会社は架空（試験用架空商事株式会社、JPY、会計年度 2026-04-01〜2027-03-31、科目表「日本（erpnext_japan）」）。
- パスワードと API キーは、リポジトリの外の `~/llm-work/probe-env/.env`（権限 600）にだけ書きます。画面・記録には出ません。画面に入るときは、そのファイルを自分で開いてください。
- 終わっても消しません。止める・消すときは次を使います。

  ```sh
  docker compose -p erpnext-japan-probe -f ~/llm-work/probe-env/compose.yaml stop      # 止める（データは残る）
  docker compose -p erpnext-japan-probe -f ~/llm-work/probe-env/compose.yaml start     # 再開する
  docker compose -p erpnext-japan-probe -f ~/llm-work/probe-env/compose.yaml down -v   # データごと消す
  ```

- 試験の決まりは [docs/design/tool-call-probe.md](../../docs/design/tool-call-probe.md)。

## 注意

- buildx が無い環境では、イメージを作るときに「legacy builder は非推奨」という警告が出ますが、イメージは作れます。
- 探査時と違い、日本語フォントはイメージに焼き込んであるので、コンテナを作り直しても消えません。
