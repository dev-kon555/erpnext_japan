#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
# ERPNext 検証環境を空の状態から起動し、ダミー会社でセットアップを終えるまでを自動で行う。
# 使い方: deploy/dev/setup.sh   （colima などの Docker が動いていること）
set -euo pipefail
cd "$(dirname "$0")"

COMPOSE=(docker compose)
SITE=frontend
BASE_URL=http://127.0.0.1:8080

log() { printf '[%s] %s\n' "$(date '+%H:%M:%S')" "$*"; }

# 1. 秘密情報（.env）。無ければ乱数で作る。.env は .gitignore 済みで、リポジトリには入れない。
if [ ! -f .env ]; then
  umask 077
  {
    echo "ADMIN_PASSWORD=$(openssl rand -hex 16)"
    echo "DB_ROOT_PASSWORD=$(openssl rand -hex 16)"
    echo "OWNER_PASSWORD=$(openssl rand -hex 16)"
  } > .env
  log ".env を作った（権限 600）"
fi
# shellcheck disable=SC1091
set -a; . ./.env; set +a

# 2. イメージを作る（ERPNext 16.60.0 ＋ 日本語フォント）
log "イメージを作る"
docker build -t erpnext-japan-dev:16.60.0 .

# 3. 起動
log "コンテナを起動する"
"${COMPOSE[@]}" up -d

# 4. サイト作成の完了を待つ
log "サイト作成を待つ（初回は数分かかる）"
cid=$("${COMPOSE[@]}" ps -aq create-site)
code=$(docker wait "${cid}")
if [ "${code}" != "0" ]; then
  log "サイト作成に失敗した（終了コード ${code}）。docker compose logs create-site を確認する"
  exit 1
fi

# 5. Web が応答するまで待つ
log "Web の応答を待つ"
for _ in $(seq 1 60); do
  if [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE_URL/api/method/ping")" = "200" ]; then
    break
  fi
  sleep 5
done

# 6. セットアップウィザードをダミー会社で完了する（済んでいれば何もしない）
log "セットアップウィザードを実行する"
args=$(cat <<JSON
{"args": {
  "language": "ja",
  "country": "Japan",
  "timezone": "Asia/Tokyo",
  "currency": "JPY",
  "full_name": "検証 太郎",
  "email": "setup-owner@example.com",
  "password": "${OWNER_PASSWORD}",
  "company_name": "検証用架空商事株式会社",
  "company_abbr": "KSK",
  "chart_of_accounts": "Standard",
  "fy_start_date": "2026-04-01",
  "fy_end_date": "2027-03-31"
}}
JSON
)
"${COMPOSE[@]}" exec -T backend bench --site "$SITE" execute \
  frappe.desk.page.setup_wizard.setup_wizard.setup_complete --kwargs "$args"

# 7. 受け入れ条件の確認
log "確認を行う"
./verify.sh
