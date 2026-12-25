#!/bin/sh
# 実装席の pf を見張る（root の LaunchDaemon、起動のときと 1 分ごと）。設計 前提 6。
# pf を有効にし、anchor を読み込み直し、規則が入ったことを確かめる。
# 確かめられなければ root の STOP を作る（閉じた側に倒れる。STOP を消すのはオーナー）。
set -u
export LC_ALL=C
PATH=/usr/bin:/bin:/usr/sbin:/sbin
D="/Library/Application Support/erpnext-japan/seat"
ANCHOR="com.apple/erpnext-japan-seat"
BASE="/private/var/erpnext-japan"
STOP="$BASE/STOP"

fail() {
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) pf-guard: $1" >&2
  if [ ! -e "$STOP" ] && [ ! -L "$STOP" ]; then
    install -d -o root -g wheel -m 755 "$BASE"
    printf 'pf-guard: %s\n' "$1" > "$STOP"
  fi
  exit 1
}

U=$(id -u erpbot 2>/dev/null) || fail "erpbot が無い"
case "$U" in ''|*[!0-9]*) fail "erpbot の uid が読めない" ;; esac
if grep -Eq '^[[:space:]]*set[[:space:]]+skip' /etc/pf.conf; then
  fail "/etc/pf.conf に set skip がある（loopback で user の規則が効かない）"
fi
grep -Eq '^[[:space:]]*anchor[[:space:]]+"com\.apple/\*"' /etc/pf.conf || fail "/etc/pf.conf に anchor \"com.apple/*\" が無い"
if ! pfctl -s info 2>/dev/null | grep -q '^Status: Enabled'; then
  pfctl -E >/dev/null 2>&1 || fail "pf を有効にできない"
fi
pfctl -a "$ANCHOR" -f "$D/pf-seat.conf" >/dev/null 2>&1 || fail "anchor を読み込めない"
RULES=$(pfctl -a "$ANCHOR" -s rules 2>/dev/null) || fail "anchor の規則を読めない"
PORT=$(/usr/bin/python3 -I -c 'import json,sys; print(int(json.load(open(sys.argv[1]))["port"]))' "$D/keyproxy.json" 2>/dev/null) \
  || fail "keyproxy.json の port が読めない"
echo "$RULES" | grep -Eq "^pass out quick on lo0 inet proto tcp from any to 127\.0\.0\.1 port = $PORT .*user = $U " \
  || fail "鍵の中継のポートの pass が anchor に無い（または port が keyproxy.json と違う）"
[ "$(echo "$RULES" | grep -Ec "^block return out quick inet6? proto (tcp|udp) all user = $U( |$)")" -ge 4 ] \
  || fail "erpbot の block が anchor に足りない"
pfctl -s info 2>/dev/null | grep -q '^Status: Enabled' || fail "pf が有効になっていない"
exit 0
