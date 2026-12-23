#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
# ERPNext 検証環境の受け入れ条件を確かめる。どれか 1 つでも満たさなければ終了コード 1。
#   1. ログイン画面が 127.0.0.1:8080 で表示される
#   2. 公開ポートが 127.0.0.1 だけ（LAN の IP からは接続できない）
#   3. ダミー会社（JPY、会計年度 2026-04-01〜2027-03-31）でセットアップが済んでいる
#   4. 版が ERPNext 16.60.0 / Frappe 16.60.2、日本語フォントが入っている
set -uo pipefail
cd "$(dirname "$0")"

COMPOSE=(docker compose)
SITE=frontend
BASE_URL=http://127.0.0.1:8080
fail=0

ok()  { printf '  OK   %s\n' "$*"; }
ng()  { printf '  NG   %s\n' "$*"; fail=1; }
py()  { "${COMPOSE[@]}" exec -T backend bench --site "$SITE" execute "$@" 2>/dev/null | tail -n 1; }

echo "== 1. ログイン画面"
code=$(curl -s -o /tmp/erpnext-login.$$ -w '%{http_code}' "$BASE_URL/login")
if [ "$code" = "200" ] && grep -q 'login' /tmp/erpnext-login.$$; then
  ok "$BASE_URL/login が HTTP 200 で、ログインフォームを返す"
else
  ng "$BASE_URL/login が HTTP $code"
fi
rm -f /tmp/erpnext-login.$$
if [ -f .env ]; then
  owner_pw=$(grep '^OWNER_PASSWORD=' .env | cut -d= -f2-)
  login_code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE_URL/api/method/login" \
    --data-urlencode "usr=setup-owner@example.com" --data-urlencode "pwd=${owner_pw}")
  [ "$login_code" = "200" ] && ok "ダミー会社の管理ユーザ（setup-owner@example.com）でログインできる" \
    || ng "ダミー会社の管理ユーザでログインできない（HTTP ${login_code}）"
fi

echo "== 2. 公開ポート"
published=$(docker ps --filter label=com.docker.compose.project=erpnext-japan-dev --format '{{.Ports}}' | tr ',' '\n' | grep -- '->' | sed 's/^ *//' | sort -u)
echo "$published" | sed 's/^/       /'
if [ -n "$published" ] && ! echo "$published" | grep -vqE '^127\.0\.0\.1:'; then
  ok "コンテナの公開先は 127.0.0.1 だけ"
else
  ng "127.0.0.1 以外への公開がある"
fi
lan_ip=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)
if [ -n "$lan_ip" ]; then
  lan_code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://$lan_ip:8080/login" || true)
  if [ "$lan_code" = "000" ]; then
    ok "LAN の IP（$lan_ip:8080）からは接続できない"
  else
    ng "LAN の IP（$lan_ip:8080）から HTTP $lan_code で接続できた"
  fi
fi

echo "== 3. ダミー会社とセットアップ"
setup=$(py frappe.is_setup_complete)
[ "$setup" = "True" ] || [ "$setup" = "true" ] && ok "セットアップ完了" || ng "セットアップ未完了（${setup}）"
company=$(py frappe.db.get_value --args '["Company", {"company_name": "検証用架空商事株式会社"}, ["default_currency", "country"]]')
echo "       Company: $company"
echo "$company" | grep -q "JPY" && echo "$company" | grep -q "Japan" && ok "会社の通貨は JPY、国は Japan" || ng "会社の通貨・国が想定と違う"
fy=$(py frappe.db.get_value --args '["Fiscal Year", {}, ["year_start_date", "year_end_date"]]')
echo "       Fiscal Year: $fy"
echo "$fy" | grep -q "2026-04-01" && echo "$fy" | grep -q "2027-03-31" && ok "会計年度は 2026-04-01〜2027-03-31" || ng "会計年度が想定と違う"

echo "== 4. 版とフォント"
versions=$("${COMPOSE[@]}" exec -T backend bash -c 'cd apps && grep -h __version__ frappe/frappe/__init__.py erpnext/erpnext/__init__.py' | tr -d '"' | awk '{print $3}' | tr '\n' ' ')
echo "       Frappe / ERPNext: $versions"
[ "$versions" = "16.60.2 16.60.0 " ] && ok "Frappe 16.60.2 / ERPNext 16.60.0" || ng "版が想定と違う"
"${COMPOSE[@]}" exec -T backend fc-list 2>/dev/null | grep -q "Noto Sans CJK" && ok "日本語フォント（Noto Sans CJK）がある" || ng "日本語フォントが無い"

echo "== 5. PDF（Chromium、決定記録 D17）"
for service in backend queue-short queue-long; do
  "${COMPOSE[@]}" exec -T "$service" test -x /home/frappe/frappe-bench/chromium/chrome-linux/headless_shell \
    && ok "$service に実行できる Chromium がある" || ng "$service に実行できる Chromium が無い（最初の PDF が失敗する）"
done

echo
if [ "$fail" = "0" ]; then echo "結果: すべて合格"; else echo "結果: 不合格あり"; fi
exit "$fail"
