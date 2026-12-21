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

## 残り（手順E→F）
- erpdev 内のローカル LLM とモデル配置（サーバは 127.0.0.1 のみ）。
- PR #1 のレビューとマージ（オーナー承認1件＋別系統レビュー）。
- オーナーが CI（gitleaks）を追加したら、main の保護にステータスチェック必須を追加する。
- 手順F の点検が全て通るまで開発は開始しない。
