#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
# MCP サーバの検証用に、ERPNext のユーザ 2 人へ API キーを発行し、deploy/dev/.env に追記する。
#   - MCP_FULL_*   : ダミー会社の管理ユーザ（setup-owner@example.com、会社を読める）
#   - MCP_NOPERM_* : ロールを持たない架空ユーザ（mcp-noperm@example.com、会社を読めない）
# .env は .gitignore 済み。キーは画面に出さない。
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] || { echo ".env がない。先に setup.sh を実行する"; exit 1; }

py=$(cat <<'PY'
import json, frappe
frappe.init(site="frontend", sites_path=".")
frappe.connect()
if not frappe.db.exists("User", "mcp-noperm@example.com"):
    frappe.get_doc({"doctype": "User", "email": "mcp-noperm@example.com", "first_name": "権限なし",
                    "user_type": "Website User", "send_welcome_email": 0}).insert(ignore_permissions=True)
from frappe.core.doctype.user.user import generate_keys
out = {}
for label, user in (("FULL", "setup-owner@example.com"), ("NOPERM", "mcp-noperm@example.com")):
    frappe.set_user("Administrator")
    secret = generate_keys(user)["api_secret"]
    out[label] = {"key": frappe.db.get_value("User", user, "api_key"), "secret": secret}
frappe.db.commit()
print(json.dumps(out))
PY
)
json=$(docker compose exec -T backend bash -c "cd sites && ../env/bin/python -c '$py'" 2>/dev/null | tail -n 1)

tmp=$(mktemp)
grep -v -E '^MCP_(FULL|NOPERM)_API_(KEY|SECRET)=' .env > "$tmp" || true
python3 - "$json" >> "$tmp" <<'PY2'
import json, sys
d = json.loads(sys.argv[1])
for label in ("FULL", "NOPERM"):
    print("MCP_%s_API_KEY=%s" % (label, d[label]["key"]))
    print("MCP_%s_API_SECRET=%s" % (label, d[label]["secret"]))
PY2
cat "$tmp" > .env && rm -f "$tmp"
chmod 600 .env
echo "API キーを .env に書いた（MCP_FULL_*、MCP_NOPERM_*）"
