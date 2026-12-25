# 中継（うみと erpdev の直接の経路）

設計：`docs/design/direct-channel.md` §3（PR #48）。作業単位 20 の PR 1。**設置・有効化・ACL・合言葉の設定は、安全試験の結果をうみ経由でオーナーへ報告し、承認を得てから行う。**

## 何をするか
- Tailscale の utun のアドレスだけで待ち受ける、最小の MCP サーバ。標準ライブラリだけで書いている。
- 道具は 5 つだけ。
  - 読む道具：`get_status`、`list_work`、`get_watcher_log`、`get_report`
  - 作業伝票を受け箱に置く道具：`submit_ticket`（指示用の合言葉のときだけ）
- 何も実行しない。受け箱に置かれた伝票を扱うのは、見張り（PR 2）。
- 中継は、鍵を持たない専用の利用者 `erprelay` で動く（LaunchDaemon）。
  - 書けるのは受け箱だけ。
  - 読めるのは、erpdev が 1 分ごとに書き出す写し（`export_view.py`）だけ。

| 場所 | 持ち主・グループ・権限 | 中身 |
|---|---|---|
| `/Library/Application Support/erpnext-japan/relay/` | root:wheel 755・644 | `relay.py`、`export_view.py`、`config.json`、`tokens.json`（合言葉の SHA-256）、`ENABLE_RELAY` |
| `/private/var/erpnext-japan/spool/` | erprelay:erpspool 750・640 | `relay.jsonl`（`chflags sappnd`）、`tickets/`、`nonces/` |
| `/private/var/erpnext-japan/view/` | erpdev:erpview 750・640 | `status.json`、`decisions.tail`、`states/`、`reports/` |
| `/private/var/erpnext-japan/STOP` | root | あると中継はすべて断る |

## 守り
| 仕組み | 中身 |
|---|---|
| 接続元 | 設定の許す接続元（うみの VM の Tailscale のアドレス）でなければ、本文を読む前に 403 |
| 合言葉 | `Authorization: Bearer`。読み取り用と指示用。SHA-256 だけを置き、比べ方は時間が一定 |
| 待ち受け | 起動時に、待ち受け先が Tailscale の範囲で、utun のアドレスであることを確かめる。満たさなければ起動しない |
| HTTP | `POST /mcp` だけ。64 KB まで。時間切れ 10 秒。`Host` が違う・`Origin` がある・問い合わせの文字列があれば断る。JSON の重複キー・NaN・深い入れ子を断る。batch を断る |
| 写しの読み方 | `O_NOFOLLOW` で開き、`fstat` で普通のファイル・持ち主が erpdev・リンクの数が 1・大きさの上限を確かめる。途中のフォルダも確かめる |
| 止まる | 写しの `stop` が `false` でない、写しが 5 分より古い・読めない、root の `STOP` がある、`ENABLE_RELAY` が無い。どれかに当たると、読み取りも指示も 503 |
| 伝票 | 形、期限（24 時間まで）、nonce の使い回し（`O_EXCL` の印と記録の両方）、変えてよい場所（禁止の場所と重なるもの、`.git`、最初の区切りの前の `*` を断る）、印 `sig` の形（任意。付けたときだけ形を確かめ、中身を確かめるのは見張り）。受けた伝票は変えずに受け箱へ置く。記録を書いてから受け箱へ置く |
| 接続 | 許す接続元でなければ、スレッドを作る前に閉じる。同時に 8 本まで。1 本 15 秒で切る。例外のときも 500 を返して記録する |
| 回数 | 1 つの接続元から 1 分に 30 回。伝票は 1 時間に 10 件 |
| 記録 | `do_POST` に届いた要求と、接続の段階で断った接続元（1 分に 1 行まで）を記録する。ヘッダの段階で切れた接続（時間切れ、壊れた要求の行）は記録しない。ハッシュの鎖。合言葉そのものと伝票の本文は書かない。`sappnd` が付いていなければ中継は起動しない |
| 外の錨 | `get_status` は、中継が数えた鎖の先頭（`relay_log`）と、erpdev の写しが数えた先頭（`relay_log_by_erpdev`、最大 1 分古い）を返す。うみは次を確かめる：erpdev の seq ≤ 中継の seq、同じ seq なら SHA も同じ、どちらも前回より減らない。両方とも中継を通って届くので、中継が乗っ取られれば偽れる（印を使わない間は、乗っ取った者が伝票を偽って置ける（設計 §9）） |

## 設置（オーナーが、管理者のアカウントの「ターミナル」で行う。承認の後）
前提：この Mac が Tailscale につながっていること。ACL で、うみの VM からこの Mac の中継のポートへの 1 本だけを許すこと。Funnel・Serve・Tailscale SSH は使わないこと。

まず GitHub の PR の画面で「merged commit」を見て、その SHA が main にあることを自分で確かめる（`install` も compare で確かめるが、`accounts` より先に `install` を行う）。

```bash
SHA=<PR をマージしたコミットの SHA（40 桁）>
curl -fsSL "https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$SHA/tools/relay/install.sh" -o ~/relay-install.sh
sudo sh ~/relay-install.sh install "$SHA"                 # main から辿れるかを確かめ、差分・中身を見せて確認を取ってから置く
sudo sh ~/relay-install.sh accounts                      # 利用者 erprelay、グループ、フォルダ（何度実行してもよい）
sudo sh ~/relay-install.sh configure <この Mac の Tailscale のアドレス> 8765 <うみの VM の Tailscale のアドレス>
sudo sh ~/relay-install.sh token read                     # 表示は 1 回だけ。うみの VM の秘密の置き場所へ
sudo sh ~/relay-install.sh token instruct
sudo sh ~/relay-install.sh enable
```

- erpdev は、`accounts` の後にログインし直す（`erpspool` のグループに入ったことを反映するため）。写しの書き出しは、ログインし直すと動き出す。
- 合言葉は、掲示板・リポジトリ・チャットに書かない。

## 止め方
| 方法 | 効き方 |
|---|---|
| 掲示板のオーナーの「停止」／erpdev の `touch ~/Library/Logs/erpnext-japan-wakeup/STOP` | 次の書き出し（1 分以内）で写しが `stop: true` になり、中継はすべて断る |
| `sudo touch /private/var/erpnext-japan/STOP` | すぐにすべて断る |
| `sudo sh ~/relay-install.sh token-revoke instruct`（`read` も） | その合言葉を断る |
| `sudo sh ~/relay-install.sh disable` | 中継を無効にし、プロセスを止める |
| Tailscale の ACL から外す | 経路が無くなる |

## 記録を直す（中継が起動しないとき）
- 記録の鎖が合わない（容量不足で行が途中で切れたなど）、または `sappnd` が無いとき、中継は起動しない（止まる側）。
- 直すのはオーナー（root）：`sudo chflags nosappnd /private/var/erpnext-japan/spool/relay.jsonl` → 退避（`sudo mv … relay.jsonl.broken-<日時>`）→ `sudo install -o erprelay -g erpspool -m 640 /dev/null …/relay.jsonl` → `sudo chflags sappnd …/relay.jsonl`。退避したものは消さずに、うみに伝える。

## テスト
```bash
cd tools/relay && python3 -m pytest -q
```
実際の Tailscale にはつながない（127.0.0.1 と仮の場所で試す）。
