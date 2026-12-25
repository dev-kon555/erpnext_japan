# 作業単位 20 の設置の手順書（オーナーが実行する）

設計：`docs/design/direct-channel.md`。中継は `tools/relay/README.md`、実装席は `tools/seat/README.md`。

## この手順書の範囲（2026-12-25 のオーナーの承認 1 つ目、Issue #19 8067915572）
| 区切り | 内容 | この手順書 |
|---|---|---|
| 承認 1（済み） | マージと設置：この Mac を tailnet へつなぐ、erpdev の home を 700 にする、利用者 erprelay・erpbot・erpkey を作る、pf | **ここに書く** |
| 承認 2（まだ） | 安全試験の結果をうみ経由で報告した後：有効化（`enable`）、ACL、合言葉（`token`）、中継の待ち受けの設定（`configure`） | 書かない |
| 別の判断（まだ） | erpkey の API キーの契約と費用（`claude-key`） | 書かない |

- erpdev には管理者の権限が無い（`sudo` にパスワードが要る）。下の命令は、オーナーが**管理者のアカウントの「ターミナル」**で実行する。
- erpdev に管理者の権限を渡す形は勧めない。実装席の守りは、erpdev が root になれないことに頼っている。
- 合言葉・鍵は、この手順では作らない。掲示板・リポジトリ・チャットに書かない。

## 0. 始める前に
- PR #48〜#51 と、この手順書の PR がマージされていること。
- GitHub の PR の画面で「merged commit」の SHA を見て、それが main にあることを確かめる。下の `SHA` には、**最後にマージした PR のマージのコミット**（40 桁）を入れる。中継も実装席も、同じ SHA で置いてよい（main から辿れるコミットなら、中の `tools/relay`・`tools/seat` が入る）。

```bash
SHA=<40 桁の SHA>
curl -fsSL "https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$SHA/tools/relay/install.sh" -o ~/relay-install.sh
curl -fsSL "https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$SHA/tools/seat/install.sh" -o ~/seat-install.sh
```

## 1. この Mac を tailnet へつなぐ（前提 2）
1. Tailscale のアプリで、オーナーの tailnet にログインする。
2. Funnel・Serve・Tailscale SSH は使わない。
3. ACL はまだ変えない（承認 2 で、うみの VM からこの Mac の中継のポートへの 1 本だけを許す）。
4. この Mac の Tailscale のアドレスを控える：`tailscale ip -4`。掲示板に書いてよいのは「つないだ」という事実だけにする。

## 2. erpdev の home を 700 にする（前提 7・8）
```bash
sudo chmod 700 /Users/erpdev
ls -ld /Users/erpdev            # drwx------+ になること
```
home の外の、erpdev の全員が読めるもの（前提 8）も閉じる。erpdev は `staff` に入っている。erpbot・erpkey・erprelay は `staff` に入らない。だから、グループを `staff` にして他人の読みを外せば、erpdev は読めて、新しい利用者は読めない。
```bash
sudo chgrp -R staff /Users/Shared/erpdev-inbox /Users/Shared/erpdev-outbox
sudo chmod -R o-rwx /Users/Shared/erpdev-inbox /Users/Shared/erpdev-outbox
sudo chmod -R g+rX /Users/Shared/erpdev-inbox /Users/Shared/erpdev-outbox
```
`/Users/Shared/` の直下の `erpnext-*.md` も、中身に秘密が無ければそのままでよい（無ければ、同じように `o-rwx` にする）。

## 3. 中継を置く（有効にはしない）
```bash
sudo sh ~/relay-install.sh install "$SHA"     # 差分・中身を見せて確認を取ってから置く
sudo sh ~/relay-install.sh accounts           # 利用者 erprelay、グループ、受け箱と写しのフォルダ
```
`configure`・`token`・`enable` は、承認 2 の後に行う。

## 4. 実装席を置く（有効にはしない）
```bash
sudo sh ~/seat-install.sh install "$SHA"      # 差分・中身を見せて確認を取ってから置く
sudo sh ~/seat-install.sh accounts            # 利用者 erpbot・erpkey、グループ erpseat、sudoers、cron.deny・at.deny
sudo sh ~/seat-install.sh claude-bin /opt/homebrew/Caskroom/claude-code/<版>/claude
sudo sh ~/seat-install.sh pf                  # erpbot の TCP・UDP を 127.0.0.1 の鍵の中継のポートだけに
```
- `claude-bin` には、リンクではない実体のパスを渡す（`ls -l /opt/homebrew/bin/claude` の矢印の先）。
- `venv`（検査に使う Python 3.12）は、**root の持ち物の Python 3.12** が要る。Homebrew の Python はオーナーの持ち物なので使えない。python.org の 3.12 のインストーラで入れたもの（`/Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12`）を使う：
  ```bash
  sudo sh ~/seat-install.sh venv /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12
  ```
  安全試験で検査を動かすまでに入れればよい。
- `ticket-key`（伝票の印）は今は作らない（2026-12-25 うみ）。`claude-key` は API キーの判断が出てから。`enable` は承認 2 の後。
- `pf` が失敗すると、root の STOP（`/private/var/erpnext-japan/STOP`）が作られる。`/private/var/log/erpnext-japan-seat-pf.log` を見て、直してから STOP を消す。

## 5. erpdev のログインし直し
`accounts` で erpdev がグループ `erpspool`・`erpseat` に入った。反映には、erpdev のログインし直し（または Mac の再起動）が要る。

## 6. 終わったら
掲示板 Issue #19 に「設置の手順 1〜5 を終えた」とだけ書く（アドレス・合言葉・鍵は書かない）。erpdev Claude Code が次を確かめて、うみに報告する。
- `/Users/erpdev` が 700 のまま、colima と見張り（段階 1）が動くこと（前提 7）
- 利用者 erprelay・erpbot・erpkey が `staff`・`admin` に入っていないこと、home・シェル
- `/private/var/erpnext-japan/` の持ち主と権限、`relay.jsonl` の `sappnd`
- pf の anchor の規則と、STOP が無いこと（前提 6 の一部）
- 中継と実装席が**無効のまま**であること（`ENABLE_RELAY`・`ENABLE_SEAT` が無い）

その後、安全試験（設計 §7）の準備に進む。安全試験のうち、有効化や合言葉が要るものは、承認 2 の範囲との関係をうみに相談してから行う。

## 戻し方
| 戻すもの | 命令 |
|---|---|
| pf | `sudo sh ~/seat-install.sh pf-off` |
| 実装席のプログラム | `sudo sh ~/seat-install.sh pf-off && sudo sh ~/seat-install.sh uninstall`（利用者は残る） |
| 中継のプログラム | `sudo sh ~/relay-install.sh uninstall` |
| home | `sudo chmod 750 /Users/erpdev` |
| 利用者 | `sudo dscl . -delete /Users/<名前>` と `/Groups/<名前>`（削除なので、オーナーの判断で） |
