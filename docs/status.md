# status

## 2026-11-24 基盤構築
- 専用 macOS ユーザ erpdev（通常ユーザ、Apple アカウントなし）を作成。
- 安全設定：FileVault オン、ファイアウォール オン、共有は全オフ（リモートログインのみオン＝オーナー判断）、AC 電源時は自動スリープなし。
- コンテナ実行環境は colima に統一（オーナー判断）。
- GitHub：オーナー dev-kon555（2段階認証済み）、公開リポジトリ dev-kon555/erpnext_japan、main は Pull Request＋承認1件必須で保護。
- 専用アカウント erpdev-kon555（2段階認証済み）を共同編集者として追加。トークンは classic（repo / read:org / gist、90日、失効 2027-02-22）を erpdev 内の gh に登録。
- erpdev 内にリポジトリを clone 済み。

## 2026-12-22 基盤文書の PR（CI は分離）
結論：基盤文書と骨組みを PR #1（ブランチ foundation-setup）で提出した。CI 設定は含めず、オーナーが別途追加する。秘密情報の検査はローカルの gitleaks で代替し、漏えいはなかった。

- 内容：CLAUDE.md、MUSE_BRIEF.md、docs/status.md、docs 配下と tests/golden の空ディレクトリ、.pre-commit-config.yaml（gitleaks v8.28.0）。中身は 11/24 の納品物と同じ。
- 前提文書：依頼にあった BRIEF-2026-11-24.md は存在しなかった。inbox の 11/24 納品分を前提とした（オーナー判断）。
- CI を分けた理由：erpdev-kon555 のトークンに workflow 権限がなく、GitHub が .github/workflows/ci.yml を含む push を拒否した。トークンの権限は広げず、CI はオーナーのアカウントから追加する（オーナー判断）。ci.yml の案（gitleaks、permissions: contents: read）は erpdev 内のローカルブランチ chore/bootstrap に残してある。
- git の認証：gh はログイン済みだが、git の認証ヘルパーは設定していない。push はその都度 gh の認証を指定して行い、グローバル設定は変えていない。
- 秘密情報の検査：gitleaks v8.28.0（公式リリース、SHA256 確認済み）で全ブランチの git 履歴（3 コミット）と作業ツリーを検査し、検出なし。結果は PR #1 にコメントした。
- コミット時の自動検査：erpdev に gitleaks v8.28.0 と pre-commit 4.3.0 を入れ、リポジトリにフックを設定した。オーナーの Homebrew とシステムの Python は変えないため、erpdev のホーム配下（~/.local）だけに入れた。架空のトークンを含むコミットが止まることを確認した。フックは clone ごとの設定なので、clone し直したときは再設定が必要。

## 2026-12-22 colima とローカル LLM の確認
結論：colima は erpdev で問題なく起動し、コンテナも動く。ローカル LLM は、erpdev 自身の ollama サーバが動いていない。オーナーアカウントの ollama が 127.0.0.1:11434 を使っているためで、erpdev から 11434 に送った要求はオーナー側のサーバが受けている。どちらも 127.0.0.1 だけで待ち受けており、外には開いていない。

### colima
- colima 0.10.3（Docker クライアント 29.10.0 / サーバ 29.5.2）。erpdev 用の常設インスタンスはまだない。
- 確認専用のプロファイル check を既定の設定（2 CPU、2 GiB、ディスク 100 GiB、Virtualization.Framework、virtiofs）で起動した。hello-world が動くこと、ホストの 127.0.0.1 へのポート転送（nginx で HTTP 200）を確認し、確認後に削除した。
- 常設インスタンスを作らなかった理由：CPU・メモリ・ディスクの量は ERPNext の構成が決まってから決める。ディスクは作成後に小さくできない。

### ローカル LLM（ollama 0.40.22）
- erpdev の Ollama.app は起動しているが、内部の `ollama serve` は「127.0.0.1:11434 は使用中」で終了し、約1秒ごとに再起動を繰り返している（12/15 から）。そのためログが増え続けている（~/.ollama/logs、約 1 週間で数十 MB）。
- 127.0.0.1:11434 で待ち受けているのはオーナーアカウント（tatsuya）の ollama で、gpt-oss:120b、qwen3.6:35b、qwen3.8:latest を返す。
- erpdev 自身のモデル置き場（~/.ollama/models、46 GB）には qwen3.8:latest、qwen3.6:35b、qwen3.5:9b がある。ただしサーバが動いていないため使われていない。
- 対応：erpdev の ollama を 127.0.0.1:11435 で動かすことにした（オーナー判断）。アカウントを分けた目的（作業領域の分離）に沿い、オーナー側を止めずに済むため。

### erpdev の ollama を 11435 に移した
結論：erpdev の ollama serve が 127.0.0.1:11435 で動き、erpdev 自身のモデル（qwen3.5:9b、qwen3.8:latest、qwen3.6:35b）を返す。qwen3.5:9b で日本語の応答を確認した。再起動ループは止まり、server.log は増えなくなった。オーナー側の 11434 は変えていない。

- 設定の方法：Ollama.app の設定（db.sqlite）にはポートの項目がない。そのため環境変数 OLLAMA_HOST を使う。外部公開（expose）はオフのまま。
  - ~/Library/LaunchAgents/local.erpdev.ollama-env.plist：ログイン時に ~/.local/bin/erpdev-ollama-env.sh を実行する。スクリプトは launchctl setenv で OLLAMA_HOST を設定し、Ollama.app がそれより先に起動していれば止めて起動し直す。
  - ~/.zprofile：シェルから使う ollama コマンドのために OLLAMA_HOST=127.0.0.1:11435 を設定した。
- Ollama.app は AppleScript の終了要求を拒否するので、SIGTERM で止める。止める対象はプロセス名の完全一致（Ollama）で選ぶ。コマンドライン全体で照合すると、同じ文字列を含む別のプロセスまで止めてしまう。設定の途中でこれが一度起き、erpdev の Ollama.app と作業用のシェルが止まった。オーナー側には影響しなかった（pkill は自ユーザのプロセスに限られる）。
- 再起動後の動作（ログイン時の実行順）はまだ確かめていない。

## 2026-12-22 手順F 最終点検
結論：手順F の 8 項目はすべて合格した。開発を開始できる状態にある。ただし、再ログイン後に ollama が自動起動するかはまだ確かめていない（下の「残り」）。

点検は erpdev の権限で行った（管理者権限は使っていない）。

| # | 項目 | 結果 | 根拠 |
|---|---|---|---|
| 1 | erpdev が通常ユーザ | 合格 | admin グループに属していない（dseditgroup）。Apple アカウントの紐付けもない |
| 2 | FileVault オン | 合格 | `fdesetup status`：FileVault is On |
| 3 | ファイアウォール オン | 合格 | `socketfilterfw --getglobalstate`：enabled（ステルスモードはオフ） |
| 4 | 共有はリモートログイン以外オフ | 合格 | 下記 |
| 5 | AC 電源時は自動スリープなし | 合格 | `pmset -g custom`：AC Power の sleep 0 |
| 6 | ollama が 127.0.0.1:11435 のみで待ち受け | 合格 | 下記 |
| 7 | gh が erpdev-kon555 で認証済み | 合格 | `gh auth status` と `gh api user`：erpdev-kon555（scopes: repo / read:org / gist） |
| 8 | ホームに個人ファイルがない | 合格 | 下記 |

### 4. 共有
- オン：リモートログイン（sshd が launchd 経由で *:22 を待ち受け）。
- オフ：画面共有（5900 なし）、ファイル共有（SMB の 445 なし）、リモート Apple イベント、リモートマネージメント。いずれも launchd に読み込まれていない。プリンタ共有（cupsctl _share_printers=0）、コンテンツキャッシュ（Activated: false）もオフ。
- 共有の設定項目ではないが、外向きに待ち受けているもの：
  - rapportd（Continuity、erpdev とオーナーの両アカウント）
  - IPNExtension（Tailscale のネットワーク拡張と思われる。erpdev からはどのアカウントのものか見えない）
  - UDP の 137/138（NetBIOS）、5353（mDNS）

### 6. ollama
- erpdev の ollama serve：127.0.0.1:11435 だけで待ち受けている。LAN の IP アドレスからは接続できない。
- Ollama.app 本体も、内部用に 127.0.0.1 の空きポートを 1 つ待ち受けている。外からは届かない。
- 127.0.0.1:11434 はオーナーアカウントの ollama で、erpdev の点検対象外。

### 8. ホーム
- 書類・デスクトップ・ミュージック・ゴミ箱は空。
- ピクチャ：写真ライブラリの初期状態（写真 0 枚）。
- ムービー：TV ライブラリの初期状態（OS の表示名ファイルだけ）。
- ダウンロード：Muse のインストーラ（dmg）だけ。
- それ以外は作業用の領域：リポジトリ、~/llm-work（ローカル LLM の評価用、217 GB）、~/.ollama、~/.colima、~/.local、Claude Code の設定。個人の書類や写真はない。

## 2026-12-22 マージ運用の変更（自動マージ）
結論：承認なしの自動マージに切り替えた。PR を作ったら自動マージを設定し、必須検査が通ればそのままマージされる（オーナー判断）。

- 設定：オーナーが main の承認必須を外し、リポジトリの自動マージを有効にした。
- 必須検査：main の保護で Secret scan (gitleaks) が必須になっている。管理者にも適用される（enforcement: everyone）。自動マージはこの検査を待つので、検査が通らない PR はマージされない。今回、保護設定が erpdev の権限でも読めることを確認し、これで「ステータスチェック必須」の残作業も済んだ。
- マージ方式：これまでの履歴に合わせてマージコミット（`gh pr merge --auto --merge`）を使う。マージ後のブランチは自動で削除される（delete_branch_on_merge）。
- 記録先：CLAUDE.md の作業ルールを更新した。「CI 通過と別系統レビューを経てマージ」を「自動マージ、必須検査が通ればマージ、承認不要」に改めた。
- 例外（同日追加）：税ロジックの PR は自動マージを設定せず、別の系統のレビューを経てからマージする（オーナー判断）。必須検査は秘密情報の検査だけで、税計算の誤りは検出できないため。対象は、消費税の計算・丸め・税区分、適格請求書の税額表示、申告用の集計に一部でも関わる PR。これで「作成と検査の分離」「税ロジックの二重実装照合」の原則と、自動マージの運用が両立する。

## 2026-12-22 colima の常設インスタンス
結論：erpdev に colima の常設インスタンス（プロファイル default）を作った。コンテナの公開ポートは、IP を省いても 127.0.0.1 にだけ出るようにした。

- 資源：6 CPU、12 GiB メモリ、ディスク 60 GiB。VM は Virtualization.Framework、共有は virtiofs、ランタイムは docker。v0.0 探査で ERPNext（frappe_docker）を動かせた構成に合わせた。
  - メモリ：ローカル LLM が大きなメモリを使うため、増やしていない（マシン 96 GiB、作成時の空きは約 58 GiB）。
  - ディスク：作成後に広げることはできるが、縮めることはできない。そのため実績のある 60 GiB から始めた。
- 公開ポートの既定を 127.0.0.1 にした：既定の設定のままでは、`-p 18081:80` のように IP を省くとホストの全アドレスで待ち受け、LAN の IP からも接続できた（HTTP 200）。ファイアウォールはオンだが、colima のポート転送は通っていた。~/.colima/default/colima.yaml に `docker: ip: 127.0.0.1` を設定して再起動した。その後は、同じ指定で 127.0.0.1 だけで待ち受け、LAN の IP からは接続できないことを確認した。
  - `-p 0.0.0.0:ポート:…` のように明示すれば、今でも外に開ける。外に開ける指定は使わない。
- ホスト側のディレクトリ共有（mounts）は既定のまま。VM からホームディレクトリ（/Users/erpdev）全体が読み書きできる。
- 動作確認：hello-world と nginx で、コンテナの実行と 127.0.0.1 へのポート転送を確認した。
- ログイン時の自動起動は設定していない。再起動後は `colima start` が必要。

### 共有の限定と自動起動（同日、オーナー判断）
結論：VM と共有するディレクトリをリポジトリ（/Users/erpdev/erpnext_japan、読み書き可）だけに絞った。ログイン時に colima が起動するよう設定した。

- 共有：colima.yaml の mounts にリポジトリだけを指定した。VM からは ~/.ssh や ~/llm-work が見えなくなり、コンテナから ~/.ssh を bind mount しても中身は空になることを確認した。リポジトリはコンテナから読める。
- 自動起動：~/Library/LaunchAgents/local.erpdev.colima.plist で、ログイン時に `colima start` を 1 回だけ実行する。ログは ~/Library/Logs/colima.log。Homebrew はオーナーのアカウントのものなので、`brew services` は使っていない。
  - 最初は `colima start --foreground` を常駐させる形にした。しかしこのプロセスはシグナルを受けるまで終了せず、`colima stop` の後も残って、LaunchAgent から起動し直せなくなった。そこで、1 回だけ起動して終わる形に改めた。
  - 止める・起動し直すときは `colima stop` / `colima start` を使う。手動で止めた後に LaunchAgent が勝手に起動し直さないこと、起動し直しても共有とポートの設定が保たれることを確認した。
- 再ログイン後に実際に自動起動するかは、まだ確かめていない。

## 残り
- erpdev を再ログインし、ollama（127.0.0.1:11435）と colima が自動起動することを確かめる。ユーザの切り替えではセッションが続くため、完全にログアウトしてからログインし直す必要がある。
