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
- 推奨：erpdev の ollama を別のポート（例 127.0.0.1:11435）で動かし、erpdev のツールはそこを使う。アカウントを分けた目的（作業領域の分離）に沿い、オーナー側を止めずに済むため。オーナーの環境と erpdev の常駐設定に関わるので、今回は変えていない。

## 残り（手順E→F）
- erpdev のローカル LLM を erpdev 自身のサーバで動かす（ポートの分け方をオーナーが決めたうえで設定し、再起動ループを止める）。
- colima の常設インスタンスを ERPNext の構成に合わせた資源量で作る。
- main の保護にステータスチェック必須（Secret scan (gitleaks)）を追加する。PR #1 はマージ済みで、CI はオーナーが PR #2 で追加した。保護設定は erpdev の権限では読めないため、設定済みかどうかは確かめていない。
- 手順F の点検が全て通るまで開発は開始しない。
