# 見張りの実装席（作業単位 20 の PR 2）

設計：`docs/design/direct-channel.md` §4〜§7（PR #48）。中継は PR #49。**マージ、設置、有効化、利用者・鍵・sudoers の設定は、安全試験の結果をうみ経由でオーナーへ報告し、承認を得てから行う。** 有効にするのは、設計の前提 1〜11 を実機で確かめた後。

## 何をするか
うみが中継に置いた作業伝票を確かめる。確かめが通ったら、別の利用者 `erpbot` で Claude を起こし、PR まで作る。

| 部品 | 利用者 | 中身 |
|---|---|---|
| `seat.py`（進行役） | erpdev（LaunchAgent、1 分ごと） | 次の伝票を確かめる：中継の記録、印（HMAC。任意で既定は無効：`ticket-key` を置いたときだけ必須）、期限、使い回し、`approval: self`、検査の名前、STOP、`ENABLE_SEAT`、1 日 6 回。そのうえで、後片付け → prepare → run → collect → 検査 → 送信の順に進める |
| `broker.py`（仲介） | erpbot（sudo、Python の実体と `-I` まで固定） | prepare（tar を空の作業のフォルダへ）、run（Claude を起こして出力を流す）、check（`sandbox-exec` で検査）、peek・collect（報告と tar）。git を動かさない |
| `cleanup.py`（後片付け） | root（sudo、引数なし） | erpbot の全プロセスを終わらせる、`launchctl bootout user/<uid>`、home を雛形から作り直す、全員が書ける場所の erpbot の持ち物を消す、crontab を確かめる |
| `keyproxy.py`（鍵の中継） | erpkey（sudo、run の間だけ） | 127.0.0.1 の決まったポート（`keyproxy.json`）で待ち受ける。1 回だけの合言葉を確かめ、本文を許すものを並べる形で確かめて（サーバ側の道具・MCP コネクタ・URL の source を断る）、JSON にし直し、本物の API キーを付けて Anthropic へ送る。本物のキーは erpkey だけが読む |
| `sender.py`（送信係） | erpdev | tar を展開せずに確かめる（変えてよい場所、禁止の場所、大きさ、gitleaks）。基点を親にしてコミットを 1 つ作り、`auto/` へ push し、PR を作る（自動マージなし） |
| `seat_hook.py` | erpbot（Claude の hook） | 作業のフォルダの外を断る。Bash は決まった検査と `ls`・`pwd` だけ |
| `seat-settings.json` | — | `--restricted` で渡す root の設定（許可・拒否・sandbox・hook） |
| `checks.json` | — | 決まった検査の名前と命令（root の venv の pytest） |
| `gitleaks.toml` | — | 送信係の gitleaks の設定（既定の規則と `sk-ant-` の形） |

## 守りの要（設計 §4.3）
- erpbot は GitHub の鍵も git の履歴も持たない。外へ出るのは、送信係が確かめて作ったコミットだけ。
- erpdev は erpbot の場所のパスを開かない。受け取るのは、仲介の標準出力だけ。
- 送信係は、tar の中の普通のファイルだけを受ける。パスの部品に `.git`・`..` があるもの、禁止の場所、`allowed_paths` の外、1 MB を超えるもの、`gitleaks:allow`、秘密の形は断る。実行の権限は基点のものを引き継ぐ。
- 本物の API キーは erpbot のどのプロセスにも入らない（鍵の中継が付ける）。erpbot が持つのは 1 回だけの合言葉。
- 進行役は、仲介の結果の行を、呼ぶたびに作る乱数で確かめる。Claude が途中で終わった・集められないファイルがある・時間切れ・STOP のときは送らない。検査の間も 10 秒ごとに STOP を見る。
- 送信係は gitleaks の外でも、認証の形（逆順を含む）をすべてのファイルと本文で探す。報告も、写しへ置く前に確かめる。

## 設置（オーナーが、管理者のアカウントで行う。承認の後）
```bash
SHA=<PR をマージしたコミットの SHA（40 桁）>
curl -fsSL "https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$SHA/tools/seat/install.sh" -o ~/seat-install.sh
sudo sh ~/seat-install.sh install "$SHA"      # main から辿れるかを確かめ、差分・中身を見せて確認を取ってから置く
sudo sh ~/seat-install.sh accounts            # erpbot、erpseat、sudoers（visudo で確かめる）、cron.deny・at.deny
# sudo sh ~/seat-install.sh ticket-key        # 任意。伝票の印の鍵（置くと印が必須になる。今は置かない：2026-12-25 うみ）
sudo sh ~/seat-install.sh claude-key          # API キー（専用の workspace、利用の上限つき、web search・web fetch は無効）。erpkey だけが読む
sudo sh ~/seat-install.sh claude-bin <Claude Code の実行ファイル>   # root の持ち物として置く
sudo sh ~/seat-install.sh venv <Python 3.12 の実体のパス>
sudo sh ~/seat-install.sh pf                  # erpbot の TCP・UDP を 127.0.0.1 の鍵の中継のポートだけに（設計 前提 6）
# ここで前提 1〜11 を実機で確かめる（erpdev の home を 700、home の外の erpdev のもの、など）
sudo sh ~/seat-install.sh enable              # 安全試験の後、オーナーの 2 つ目の承認を得てから
```
- `claude-key` は、API キーの契約と費用のオーナーの判断が出てから（2026-12-25 うみ）。
- pf：anchor `com.apple/erpnext-japan-seat` に `pf-seat.conf` を読み込む。`/etc/pf.conf` は変えない（OS の更新で戻るため）。root の LaunchDaemon `local.erpnext-japan.seat-pf` の `pf-guard.sh` が、起動のときと 1 分ごとに pf を有効にして読み込み直し、規則が入ったことを確かめる。確かめられなければ root の STOP を作る（閉じた側に倒れる）。`/etc/pf.conf` に `set skip` があると STOP になる。
- `pf-off` は erpbot の通信の制限を外すので、`uninstall` の前に明示して行う。

## 止め方
| 方法 | 効き方 |
|---|---|
| 掲示板のオーナーの「停止」／erpdev の `STOP`／root の `/private/var/erpnext-japan/STOP` | 進行役は新しく起こさない。動いている Claude は 10 秒以内に後片付けで終わらせる。送信の前にも確かめる |
| `sudo sh ~/seat-install.sh disable` | `ENABLE_SEAT` を消し、erpbot のプロセスを終わらせる |

## 記録
- `~/Library/Logs/erpnext-japan-wakeup/seat/`
  - `seat.jsonl`：起動、断った理由、集めた tar の SHA-256、PR の番号
  - `states/`、`reports/`：伝票ごとの状態と報告。写しの書き出しが中継へ渡す
  - `used.json`：使った nonce のハッシュ、処理した伝票、起動の日時

## 試していないこと（設置の前に実機で）
- sudo での仲介と後片付け、erpbot の Claude の起動（`--restricted` と `--add-dir`、sandbox の設定の書き方、`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`）
- `sandbox-exec` の規則で検査が動くこと、pf（`pf-guard.sh` の規則の確かめが実機の `pfctl -s rules` の形と合うか）、`launchctl bootout user/<uid>`
- 設計 §7 の安全試験の全部

## テスト
```bash
cd tools/seat && python3 -m pytest -q
```
実際の git と gitleaks を使う。sudo、Claude、GitHub への送信は動かさない。
