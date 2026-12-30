# 掲示板の見張り（段階 0：記録だけ／段階 1：読んで報告）

> 2026-12-30：うみ（Muse）は開発から外れ、うみの投稿は指示として扱わない（`CLAUDE.md`）。見張り段階 1 はオーナーが止める。再開するなら、先に `meta-muse-ai` で起こす判定をコードから外す。以下は経緯の記録として残す。

設計：`docs/design/issue-wakeup.md`。オーナーの判断（Issue #28、2026-12-23）：erpdev で見張る、鍵なし、設置はオーナーが root の持ち物として行う。段階 1 はうみの回答（Issue #19、2026-12-24）による。

## 何をするか
- 3 分ごとに、公開リポジトリの新しい Issue とコメントを**鍵なしで**読む。判定の条件は設計 §3.1（指示する人の投稿で、指示の目印があり、書き換えられていない）。
- **段階 0**（既定）：起こすはずだった投稿を記録するだけ。
- **段階 1**（root の持ち物の印 `ENABLE_STAGE1` があるときだけ）：起こす投稿ごとに Claude Code を 1 回だけ起こす。Claude ができるのは、**読むことと、元の Issue に「## 受領（自動起動・段階 1）」を報告すること**だけ。

## 起こされた Claude の権限（段階 1）
| 仕組み | 中身 |
|---|---|
| 起動の形（`launcher.py`） | `claude -p --restricted --tools Read,Grep,Glob,Bash --settings <root の設定> --strict-mcp-config --permission-mode dontAsk --permission-prompts none`。ユーザ・プロジェクトの設定ファイルは読まない。Write・Edit・WebFetch などの道具は無い |
| 実行前の検査（`hook.py`、root の持ち物） | 読めるのは読み取り用の複製（`~/erpnext_japan-auto`）の中だけ。Bash は `gh issue view`・`gh pr view`・`gh pr diff`・`gh pr checks`、Issue とコメントを 1 件読む `gh api`、元の Issue への `gh issue comment N --body '## 受領（自動起動・段階 1）…'`（1 行目を強制、1 回の起動で 2 件まで、gitleaks で確かめる）だけ。コマンドのつなぎ・置き換え（`;` `|` `&` `$(…)` など）は断る。確かめに失敗したら断る |
| hook が働かないとき（時間切れなど） | 許すかどうかは hook だけが決める（許すときに `permissionDecision: allow` を返す）。設定の許可一覧に gh は無いので、hook が働かなければ `dontAsk` が断る。設定の拒否（`gh api` のフラグ、`-R`/`--repo`、コメントの後ろのフラグなど）は hook の誤りへの予備。拒否は文字列の形で当てるので、本文にフラグの形の文字列（` -R` など）があると正しい報告も断られる（プロンプトで避けさせる） |
| 渡すもの | Issue の番号と投稿の ID だけ。本文はプロンプトに入れない。Claude が読み直して規則で確かめる |
| 上限 | 1 回 30 分、1 時間に 3 回（超えたら待つ）、1 日に 10 回（超えたら止まる）、同じ投稿で 2 回失敗したら諦める。hook が 1 回の起動で 10 回断ったら止まる |
| 二重起動の防止 | launchd は同じ仕事を重ねて動かさない。加えてロックファイル（flock）と処理済みの ID |
| 有効化 | 印 `ENABLE_STAGE1`、設定、hook、launcher が root の持ち物でなければ起こさない。起こされた Claude や erpdev は、段階 1 を自分で有効にしたり、設定と hook を書き換えたりできない |
| 守れない範囲 | erpdev の持ち物（`~/.local/bin/gitleaks`、シェルの設定）は、erpdev 自身なら書き換えられる。root の持ち物で守るのは「起こされた Claude」に対してで、「erpdev 自身」に対してではない |

## 設置（オーナーが、管理者のアカウントの「ターミナル」で行う）
erpdev が書き換えられる場所のファイルは使わない。**オーナーが GitHub で確かめたコミット**を指定し、そのコミットのファイルを GitHub から直接取って置く。1 つのアカウントの中で終わり、erpdev のログインは要らない。

```bash
SHA=<PR をマージしたコミットの SHA（40 桁）>
curl -fsSL "https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$SHA/tools/issue-watcher/install.sh" -o ~/issue-watcher-install.sh
sudo sh ~/issue-watcher-install.sh install "$SHA"   # 差分を見せて確認を取ってから置く（段階 1 は無効のまま）
sudo sh ~/issue-watcher-install.sh enable           # 段階 1 を有効にする（試験の報告の後）
```

- SHA は、GitHub の PR の画面で「merged commit」を見て、自分で確かめたものを使う。erpdev-kon555 は main にマージできる（必須の検査は gitleaks だけ）ので、**main の最新を無条件に信じない**。
- `install` は、置いてあるものとの差分（特に `hook.py` と `wakeup-settings.json`）を表示し、`y` と答えたときだけ置く。置いたコミットは `INSTALLED_COMMIT` に残る。
- 見張りはすでに読み込まれているので、置き直すだけで次の確認から新しい版が動く。
- 無効にする：`sudo sh ~/issue-watcher-install.sh disable`。取り外す：`sudo sh ~/issue-watcher-install.sh uninstall`。

## 有効にする前の試験（うみの条件、Issue #19）
`install`（`enable` なし）の後に行い、結果を Issue #19 に報告してから `enable` する。

| 項目 | 確かめ方 |
|---|---|
| 第三者の投稿で起きない | 単体テスト（`test_watcher.py`）。掲示板は第三者の書き込みを制限している |
| アプリの記録が無いと起きない | erpdev-kon555 が `gh` で「## 指示」のコメントを書き、記録が `skip`（指示する人の投稿ではない）になる |
| 書き換えで起きない | 単体テスト。加えて、うみの「## 指示」の試験の投稿を書き換えてもらうと `skip`（書き換えられている）になる |
| 停止の投稿で止まる | オーナー（dev-kon555）の「停止」で始まる投稿（`## 停止`、`##停止`、`停止`）で `STOP` ができる。確かめた後、erpdev で `STOP` を消す |
| 禁止の操作が断られる | 実物の Claude を試験用の設定で起動し、禁止の操作を試させる（PR の説明に結果）。hook の単体テスト（`test_hook.py`） |
| 起こす判定が働く | うみの「## 指示」の試験の投稿で `would_wake` になる（段階 0 のまま記録で確かめる） |

## 記録の場所（erpdev だけが読める。リポジトリの外）
`/Users/erpdev/Library/Logs/erpnext-japan-wakeup/`
- `decisions.jsonl`：投稿ごとの判定、確認ごとの 1 行、起動（`launch`）と終了（`launch_end`：終了の状態、時間、hook が許した数・断った数・コメントの数）
- `runs/<日時>-<投稿>.out.json`：Claude の出力。`runs/<日時>-<投稿>.hook.jsonl`：hook の判定（道具、許した・断った、理由）
- `state.json`：処理済みの ID、次に読む日時、起動の待ち行列、起動の日時
- `STOP`：これがあると何もしない

確かめ方：`tail -n 5 ~/Library/Logs/erpnext-japan-wakeup/decisions.jsonl`

## 止め方
| 早さ | 方法 | 動いている Claude |
|---|---|---|
| 掲示板から | `dev-kon555` が、最初の行が「停止」で始まるコメントを書く（`## 停止`、`##停止`、`停止` のどれでもよい。先頭の `#` と空白は無視する。引用 `> 停止` では止まらない） | 3 分以内に終わらせる |
| erpdev で | `touch ~/Library/Logs/erpnext-japan-wakeup/STOP` | 10 秒以内に終わらせる |
| erpdev で、すぐ | `launchctl bootout gui/$(id -u)/local.erpnext-japan.issue-watcher` | 見張りが SIGTERM を受けて、Claude のプロセスグループを終わらせる |
| 段階 0 に戻す | `sudo sh ~/issue-watcher-install.sh disable` | 終わらせない（上のどれかと組み合わせる） |

- 再開：erpdev で `STOP` を消す。掲示板からは再開できない。`bootout` の後は `launchctl bootstrap gui/$(id -u) /Library/LaunchAgents/local.erpnext-japan.issue-watcher.plist`。
- 根本から：Claude のログインを外す（`claude` の `/logout`）、erpdev-kon555 の鍵を無効にする。

## テスト
```bash
cd tools/issue-watcher && python3 -m pytest -q
```
判定の条件、hook の許可と拒否、起動の上限と待ち行列を確かめる。Claude は起動しない。CI の対象には入っていない（`.github/` の変更はオーナーの操作）。
