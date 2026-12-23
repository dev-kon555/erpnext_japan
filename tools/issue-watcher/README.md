# 掲示板の見張り（段階 0：記録だけ）

設計：`docs/design/issue-wakeup.md`。オーナーの判断（Issue #28、2026-12-23）：方式は erpdev で見張る、段階 0 から、鍵なし、設置はオーナーが root の持ち物として行う。

## 何をするか
- 3 分ごとに、公開リポジトリの新しい Issue とコメントを**鍵なしで**読む。
- 指示する人の投稿で、指示の目印があるものを「起こすはずだった」として記録する。**Claude も、ほかのプログラムも起動しない。**
- 判定の条件は設計 §3.1。`## 停止` は `dev-kon555` の投稿だけで受ける。

## 記録の場所（erpdev だけが読める。リポジトリの外）
`/Users/erpdev/Library/Logs/erpnext-japan-wakeup/`
- `decisions.jsonl`：投稿ごとの判定（ID、投稿者、アプリの記録、本文の SHA-256、判定と理由）と、確認ごとの 1 行
- `state.json`：処理済みの ID、次に読む日時
- `STOP`：これがあると何もしない

## 設置（オーナーが、管理者のアカウントで「ターミナル」から行う）
erpdev が書き換えられないよう、root の持ち物として置く。マージされた main のコミットから入れる。

```bash
cd /Users/erpdev/erpnext_japan && git -C . log -1 --oneline   # main の最新であることを確かめる
D="/Library/Application Support/erpnext-japan/issue-watcher"
sudo install -d -o root -g wheel -m 755 "$D"
sudo install -o root -g wheel -m 644 tools/issue-watcher/watcher.py "$D/watcher.py"
sudo install -o root -g wheel -m 644 tools/issue-watcher/local.erpnext-japan.issue-watcher.plist /Library/LaunchAgents/
```

`/Library/LaunchAgents` に置くため、全ユーザのログイン時に読み込まれる。見張りは erpdev 以外では何もせずに終わる。

起動（erpdev でログインした状態で、erpdev が行ってよい）：

```bash
launchctl bootstrap gui/$(id -u) /Library/LaunchAgents/local.erpnext-japan.issue-watcher.plist
```

次のログインからは自動で動く。

## 確かめ方
```bash
tail -n 5 ~/Library/Logs/erpnext-japan-wakeup/decisions.jsonl
```
3 分ごとに `"verdict": "poll"` の行が増えればよい。

## 止め方
- 掲示板から：`dev-kon555` が、最初の行が `## 停止` のコメントを書く。次の確認で `STOP` ができ、以後は何もしない。
- erpdev で：`touch ~/Library/Logs/erpnext-japan-wakeup/STOP`、または `launchctl bootout gui/$(id -u)/local.erpnext-japan.issue-watcher`
- 再開：erpdev で `STOP` を消す。掲示板からは再開できない。
- 取り外し（オーナー）：`sudo rm -r "/Library/Application Support/erpnext-japan" /Library/LaunchAgents/local.erpnext-japan.issue-watcher.plist`

## テスト
```bash
cd tools/issue-watcher && python3 -m pytest -q
```
判定の条件と、段階 0 がプログラムを起動する部品を読み込まないことを確かめる。CI の対象には入っていない（`.github/` の変更はオーナーの操作）。

## 段階 0 で見ること（1 週間）
- 誤り：起こすべきでない投稿を `would_wake` にしていないか、その逆はないか
- `poll` の行に抜けが無いか（スリープやログアウトの間は止まる）
- 読み取りの回数の残り（`ratelimit_remaining`）
