#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
# erpnext_japan アプリ入りの試験用環境を 1 つ作る（道具呼び出しの試験と、人が画面で触る確認のため）。
#   - 検証環境（erpnext-japan-dev、127.0.0.1:8080）は変えない。別の compose プロジェクト erpnext-japan-probe を作る。
#   - 公開するのは 127.0.0.1:8081 だけ。LAN には出さない。
#   - 会社は架空（JPY、会計年度 2026-04-01〜2027-03-31）。勘定科目表は「日本（erpnext_japan）」。
#   - app-check.sh と違い、終わっても消さない。止める・消すのは README の手順で行う。
#   - パスワードと API キーは乱数で作り、リポジトリの外の ~/llm-work/probe-env/.env（権限 600）にだけ書く。
#     画面にも記録にも出さない（このスクリプトで set -x を使わない）。
# 使い方: deploy/dev/probe-env.sh   （main の最新で、先に setup.sh でイメージ erpnext-japan-dev:16.60.0 を作っておく）
set -euo pipefail
cd "$(dirname "$0")/../.."

PROJECT=erpnext-japan-probe
IMAGE=erpnext-japan-probe
PORT=8081
WORKDIR="${HOME}/llm-work/probe-env"
SITE=frontend
COMPANY_NAME="試験用架空商事株式会社"
COMPANY_ABBR=STK
FAKE_REGISTRATION_NO=T1234567890123

log() { printf '[%s] %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { echo "$*" >&2; exit 1; }

# 0. main の最新で作る（試験の条件は「main に入った版」）。
[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || die "main のブランチで実行する"
git diff --quiet HEAD || die "追跡中のファイルに未保存の変更がある。main をきれいにしてから実行する"
docker image inspect erpnext-japan-dev:16.60.0 >/dev/null 2>&1 || die "先に deploy/dev/setup.sh でイメージ erpnext-japan-dev:16.60.0 を作る"

mkdir -p "${WORKDIR}"
chmod 700 "${WORKDIR}"
COMPOSE_FILE="${WORKDIR}/compose.yaml"
COMPOSE=(docker compose -p "${PROJECT}" -f "${COMPOSE_FILE}")

# 1. 秘密情報。無ければ乱数で作る（リポジトリの外、権限 600）。
if [ ! -f "${WORKDIR}/.env" ]; then
  (
    umask 077
    {
      echo "ADMIN_PASSWORD=$(openssl rand -hex 16)"
      echo "DB_ROOT_PASSWORD=$(openssl rand -hex 16)"
      echo "OWNER_PASSWORD=$(openssl rand -hex 16)"
    } > "${WORKDIR}/.env"
  )
  log ".env を作った（権限 600）"
fi
chmod 600 "${WORKDIR}/.env"
# shellcheck disable=SC1091
set -a; . "${WORKDIR}/.env"; set +a

# 2. 検証環境の compose を書き換える（イメージ、入れるアプリ、公開ポート、プロジェクト名）。
sed -e "s/^name: erpnext-japan-dev\$/name: ${PROJECT}/" \
    -e "s/image: erpnext-japan-dev:16.60.0/image: ${IMAGE}/" \
    -e 's/--install-app erpnext /--install-app erpnext --install-app erpnext_japan /' \
    -e "s/127.0.0.1:8080:8080/127.0.0.1:${PORT}:8080/" \
    deploy/dev/compose.yaml > "${COMPOSE_FILE}"
grep -q "127.0.0.1:${PORT}:8080" "${COMPOSE_FILE}" || die "公開ポートを ${PORT} に替えられなかった"
if grep -q '8080:8080' "${COMPOSE_FILE}"; then die "8080 の公開が残っている"; fi
grep -q -- '--install-app erpnext_japan' "${COMPOSE_FILE}" || die "erpnext_japan を入れる指定を足せなかった"
grep -q "^name: ${PROJECT}\$" "${COMPOSE_FILE}" || die "プロジェクト名を替えられなかった"

# 3. 8081 が別のものに使われていないこと（この環境が動いている場合は除く）。
if [ -z "$("${COMPOSE[@]}" ps -q 2>/dev/null)" ] && lsof -nP -iTCP:"${PORT}" -sTCP:LISTEN >/dev/null 2>&1; then
  die "127.0.0.1:${PORT} は使用中"
fi

# 4. アプリ入りのイメージを作る（追跡中のファイルだけ。app-check.sh と同じ構成）。
WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
git ls-files -z --cached erpnext_japan pyproject.toml README.md LICENSE tests/erpnext tests/reference mcp-server/src \
  | tar --null -T - -cf "${WORK}/app.tar"
mkdir "${WORK}/app" && tar -xf "${WORK}/app.tar" -C "${WORK}/app"
log "イメージを作る"
docker build -q -t "${IMAGE}" -f deploy/dev/app-check.Dockerfile "${WORK}/app" >/dev/null

# 5. 起動し、サイト作成を待つ。
log "コンテナを起動する"
"${COMPOSE[@]}" up -d db redis-cache redis-queue configurator create-site backend
cid=$("${COMPOSE[@]}" ps -aq create-site)
code=$(docker wait "${cid}")
[ "${code}" = "0" ] || die "サイト作成に失敗した（終了コード ${code}）。docker compose -p ${PROJECT} logs create-site を確認する（出力に秘密情報が混ざらないか確かめてから貼る）"

# 新しいサイトは、最初に暗号化が要るまで暗号の鍵が無い。起動中の backend が別の鍵を持つと API キーを復号できない。
# 鍵を先に作って backend を起動し直し、同じ鍵を読ませる（app-check.sh と同じ）。
"${COMPOSE[@]}" exec -T backend bench --site "${SITE}" execute frappe.utils.password.get_encryption_key >/dev/null
"${COMPOSE[@]}" restart backend
"${COMPOSE[@]}" up -d

# 6. セットアップウィザードを架空の会社で完了する（済んでいれば何もしない）。パスワードは環境変数で渡す。
log "セットアップウィザードを実行する"
"${COMPOSE[@]}" exec -T -w /home/frappe/frappe-bench/sites \
  -e OWNER_PASSWORD -e COMPANY_NAME="${COMPANY_NAME}" -e COMPANY_ABBR="${COMPANY_ABBR}" -e REGISTRATION_NO="${FAKE_REGISTRATION_NO}" \
  backend ../env/bin/python - <<'PY'
import os
import frappe
from frappe.desk.page.setup_wizard.setup_wizard import setup_complete
from erpnext_japan.accounting.chart import CHART_NAME

frappe.init(site="frontend", sites_path=".")
frappe.connect()
frappe.set_user("Administrator")
if frappe.is_setup_complete():
    print("セットアップは済んでいる")
else:
    setup_complete({
        "language": "ja", "country": "Japan", "timezone": "Asia/Tokyo", "currency": "JPY",
        "full_name": "試験 太郎", "email": "setup-owner@example.com", "password": os.environ["OWNER_PASSWORD"],
        "company_name": os.environ["COMPANY_NAME"], "company_abbr": os.environ["COMPANY_ABBR"],
        "chart_of_accounts": CHART_NAME,
        "fy_start_date": "2026-04-01", "fy_end_date": "2027-03-31",
    })
    frappe.set_user("Administrator")
    frappe.db.set_value("Company", os.environ["COMPANY_NAME"], "tax_id", os.environ["REGISTRATION_NO"])
    frappe.db.commit()
    print("セットアップを完了した")
PY

# 7. MCP 用の API キー（管理ユーザ）。無ければ発行して .env にだけ書く。画面には出さない。
if ! grep -q '^MCP_FULL_API_KEY=' "${WORKDIR}/.env"; then
  keys=$("${COMPOSE[@]}" exec -T -w /home/frappe/frappe-bench/sites backend ../env/bin/python - <<'PY' | tail -n 1
import json
import frappe
from frappe.core.doctype.user.user import generate_keys

frappe.init(site="frontend", sites_path=".")
frappe.connect()
frappe.set_user("Administrator")
user = "setup-owner@example.com"
secret = generate_keys(user)["api_secret"]
frappe.db.commit()
print(json.dumps({"key": frappe.db.get_value("User", user, "api_key"), "secret": secret}))
PY
  )
  (
    umask 077
    python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print("MCP_FULL_API_KEY=%s\nMCP_FULL_API_SECRET=%s" % (d["key"], d["secret"]))' "${keys}" >> "${WORKDIR}/.env"
  )
  unset keys
  log "API キーを .env に書いた"
fi
set -a; . "${WORKDIR}/.env"; set +a

# 8. 確かめる（結果は合否だけを出す）。
log "確かめる"
fail=0
ok() { echo "  合格: $*"; }
ng() { echo "  不合格: $*"; fail=1; }

[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/api/method/ping")" = "200" ] && ok "127.0.0.1:${PORT} が応答する" || ng "127.0.0.1:${PORT} が応答しない"
lan_ip=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)
if [ -n "${lan_ip}" ]; then
  lan_code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://${lan_ip}:${PORT}/login" || true)
  [ "${lan_code}" = "000" ] && ok "LAN の IP からは接続できない" || ng "LAN の IP から接続できた（HTTP ${lan_code}）"
fi
"${COMPOSE[@]}" exec -T backend bench --site "${SITE}" list-apps 2>/dev/null | grep -q '^erpnext_japan' && ok "erpnext_japan が入っている" || ng "erpnext_japan が入っていない"
"${COMPOSE[@]}" exec -T -w /home/frappe/frappe-bench/sites backend ../env/bin/python -c '
import frappe
frappe.init(site="frontend", sites_path="."); frappe.connect()
from erpnext_japan.accounting.chart import CHART_NAME
c = frappe.get_all("Company", fields=["name", "default_currency", "chart_of_accounts"])
assert len(c) == 1 and c[0]["default_currency"] == "JPY" and c[0]["chart_of_accounts"] == CHART_NAME, c
' >/dev/null 2>&1 && ok "会社は 1 社で、JPY、勘定科目表は日本（erpnext_japan）" || ng "会社か勘定科目表が想定と違う"

# MCP の道具の一覧だけを取る（道具は呼ばない）。4 つ出ること。
tools=$(ERPNEXT_URL="http://127.0.0.1:${PORT}" ERPNEXT_API_KEY="${MCP_FULL_API_KEY}" ERPNEXT_API_SECRET="${MCP_FULL_API_SECRET}" \
  mcp-server/.venv/bin/python - 2>/dev/null <<'PY' || true
import asyncio, os, sys
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

async def main():
    params = StdioServerParameters(command=sys.executable, args=["-m", "erpnext_japan_mcp.server"],
                                   env={k: os.environ[k] for k in ("ERPNEXT_URL", "ERPNEXT_API_KEY", "ERPNEXT_API_SECRET", "PATH", "HOME") if k in os.environ})
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            print(",".join(sorted(t.name for t in (await session.list_tools()).tools)))
asyncio.run(main())
PY
)
expected="close_consumption_tax,get_company_info,get_monthly_tax_check,ping"
[ "$(echo "${tools}" | tail -n 1)" = "${expected}" ] && ok "MCP の道具が 4 つ出る" || ng "MCP の道具が想定と違う（${tools:-取得できず}）"
unset MCP_FULL_API_KEY MCP_FULL_API_SECRET

[ "${fail}" = 0 ] || die "確認に失敗した"
log "できた。画面は http://127.0.0.1:${PORT}。パスワードは ${WORKDIR}/.env（自分で開く）"
