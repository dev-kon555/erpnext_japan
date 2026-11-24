# status

## 2026-11-24 基盤構築
- 専用 macOS ユーザ erpdev（通常ユーザ、Apple アカウントなし）を作成。
- 安全設定：FileVault オン、ファイアウォール オン、共有は全オフ（リモートログインのみオン＝オーナー判断）、AC 電源時は自動スリープなし。
- コンテナ実行環境は colima に統一（オーナー判断）。
- GitHub：オーナー dev-kon555（2段階認証済み）、公開リポジトリ dev-kon555/erpnext_japan、main は Pull Request＋承認1件必須で保護。
- 専用アカウント erpdev-kon555（2段階認証済み）を共同編集者として追加。トークンは classic（repo / read:org / gist、90日、失効 2027-02-22）を erpdev 内の gh に登録。
- erpdev 内にリポジトリを clone 済み。

## 残り（手順E→F）
- erpdev 内のローカル LLM とモデル配置（サーバは 127.0.0.1 のみ）。
- 本 PR で文書と骨組み（CLAUDE.md、MUSE_BRIEF.md、docs 配下、tests/golden）を配置。
- gitleaks と CI を付けたら、main の保護にステータスチェック必須を追加する。
- 手順F の点検が全て通るまで開発は開始しない。
