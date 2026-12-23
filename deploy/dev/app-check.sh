#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
# Frappe アプリを空のサイトに入れて、実機の確認（tests/erpnext/check_setup.py、check_sales.py、check_purchase.py、check_print.py）を行う。
# 検証環境（erpnext-japan-dev）とは別の一時的な環境を作り、終わったら消す。ポートは公開しない。
# 名前が固定なので、同時に 2 つは動かせない。
# 使い方: deploy/dev/app-check.sh   （先に setup.sh でイメージ erpnext-japan-dev:16.60.0 を作っておく）
# APP_CHECK_KEEP=1 で、終わった後も環境を残す（調べる用）。
set -euo pipefail
cd "$(dirname "$0")/../.."

IMAGE=erpnext-japan-app-check
ADMIN_PASSWORD=$(openssl rand -hex 16)
DB_ROOT_PASSWORD=$(openssl rand -hex 16)
export ADMIN_PASSWORD DB_ROOT_PASSWORD
WORK=$(mktemp -d)
COMPOSE=(docker compose -p erpnext-japan-app-check -f "${WORK}/compose.yaml")
cleanup() {
  if [ "${APP_CHECK_KEEP:-}" = 1 ]; then  # 調べるために残す。片付けは APP_CHECK_KEEP なしで再実行するか、compose down -v
    echo "残した: ${COMPOSE[*]}" >&2
    return
  fi
  "${COMPOSE[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  docker image rm "${IMAGE}" >/dev/null 2>&1 || true
  rm -rf "${WORK}"
}

# 使うのは db・redis・サイト作成・backend だけ。イメージと入れるアプリだけを替える。
sed -e "s/image: erpnext-japan-dev:16.60.0/image: ${IMAGE}/" \
    -e 's/--install-app erpnext /--install-app erpnext --install-app erpnext_japan /' \
    deploy/dev/compose.yaml > "${WORK}/compose.yaml"
trap cleanup EXIT

git ls-files -z --cached --others --exclude-standard erpnext_japan pyproject.toml README.md LICENSE tests/erpnext tests/reference \
  | tar --null -T - -cf "${WORK}/app.tar"
mkdir "${WORK}/app" && tar -xf "${WORK}/app.tar" -C "${WORK}/app"
docker build -q -t "${IMAGE}" -f deploy/dev/app-check.Dockerfile "${WORK}/app"

"${COMPOSE[@]}" up -d db redis-cache redis-queue configurator create-site backend
cid=$("${COMPOSE[@]}" ps -aq create-site)
if [ "$(docker wait "${cid}")" != "0" ]; then
  "${COMPOSE[@]}" logs create-site | tail -40
  exit 1
fi
"${COMPOSE[@]}" exec -T -w /home/frappe/frappe-bench/sites backend \
  ../env/bin/python ../apps/erpnext_japan/tests/erpnext/check_setup.py
"${COMPOSE[@]}" exec -T -w /home/frappe/frappe-bench/sites -e SALES_CHECK_CASES="${SALES_CHECK_CASES:-60}" backend \
  ../env/bin/python ../apps/erpnext_japan/tests/erpnext/check_sales.py
"${COMPOSE[@]}" exec -T -w /home/frappe/frappe-bench/sites -e PURCHASE_CHECK_CASES="${PURCHASE_CHECK_CASES:-60}" backend \
  ../env/bin/python ../apps/erpnext_japan/tests/erpnext/check_purchase.py
"${COMPOSE[@]}" exec -T -w /home/frappe/frappe-bench/sites -e PRINT_CHECK_CASES="${PRINT_CHECK_CASES:-60}" backend \
  ../env/bin/python ../apps/erpnext_japan/tests/erpnext/check_print.py
