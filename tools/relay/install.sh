#!/bin/sh
# 中継を root の持ち物として置く（オーナーが管理者のアカウントで sudo で実行する）。手順は README「設置」。
#
# erpdev が書き換えられる場所のファイルは使わない。オーナーが確かめたコミットの SHA を指定し、
# そのコミットのファイルを GitHub から root の一時フォルダに取ってきて置く（見張りの install.sh と同じ）。
#
#   sudo sh install.sh accounts                              # 利用者 erprelay、グループ、受け箱と写しのフォルダを作る
#   sudo sh install.sh install <コミットの SHA（40 桁）>      # 置く・更新する（無効のまま）
#   sudo sh install.sh configure <待ち受け> <ポート> <接続元>...  # Tailscale のアドレスを設定する
#   sudo sh install.sh token read|instruct                   # 合言葉を作る（表示は 1 回だけ。古いものは無効になる）
#   sudo sh install.sh token-revoke read|instruct            # 合言葉を無効にする
#   sudo sh install.sh enable | disable                      # 中継を有効・無効にする
#   sudo sh install.sh uninstall                             # 取り外す
set -eu
# ロケールに左右されないようにする（UTF-8 のロケールでは、変数名の読み方や文字の範囲が変わる）
export LC_ALL=C

D="/Library/Application Support/erpnext-japan/relay"
PLIST="local.erpnext-japan.relay.plist"
VPLIST="local.erpnext-japan.relay-view.plist"
FILES="relay.py export_view.py $PLIST $VPLIST"
BASE="/private/var/erpnext-japan"

if [ "$(id -u)" != 0 ]; then
  echo "sudo で実行してください" >&2
  exit 1
fi

need_installed() {
  [ -f "$D/relay.py" ] || { echo "先に install を実行してください" >&2; exit 1; }
}

# 空いている ID（400〜499）を探す。利用者とグループの両方で使われていないもの
free_id() {
  /usr/bin/python3 -I - <<'PY'
import subprocess
used = set()
for kind, key in (("/Users", "UniqueID"), ("/Groups", "PrimaryGroupID")):
    out = subprocess.run(["/usr/bin/dscl", ".", "-list", kind, key], capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[-1].lstrip("-").isdigit():
            used.add(int(parts[-1]))
print(next(i for i in range(400, 500) if i not in used))
PY
}

case "${1:-}" in
  accounts)
    # 中継の利用者 erprelay（鍵なし、ログインできない、admin でない、staff に入らない）
    if ! dscl . -read /Groups/erprelay >/dev/null 2>&1; then
      G=$(free_id)
      dscl . -create /Groups/erprelay
      dscl . -create /Groups/erprelay PrimaryGroupID "$G"
      dscl . -create /Groups/erprelay Password '*'
    fi
    G=$(dscl . -read /Groups/erprelay PrimaryGroupID | awk '{print $2}')
    if ! dscl . -read /Users/erprelay >/dev/null 2>&1; then
      U=$(free_id)
      dscl . -create /Users/erprelay
      dscl . -create /Users/erprelay UniqueID "$U"
      dscl . -create /Users/erprelay PrimaryGroupID "$G"
      dscl . -create /Users/erprelay UserShell /usr/bin/false
      dscl . -create /Users/erprelay NFSHomeDirectory /var/empty
      dscl . -create /Users/erprelay RealName "erpnext-japan relay"
      dscl . -create /Users/erprelay Password '*'
      dscl . -create /Users/erprelay IsHidden 1
    fi
    # erpspool：erpdev が受け箱を読む。erpview：erprelay が写しを読む
    for g in erpspool erpview; do
      if ! dscl . -read "/Groups/$g" >/dev/null 2>&1; then
        dseditgroup -o create -i "$(free_id)" "$g"
      fi
    done
    dseditgroup -o edit -a erpdev -t user erpspool
    dseditgroup -o edit -a erprelay -t user erpview
    for g in staff admin; do
      if dseditgroup -o checkmember -m erprelay "$g" >/dev/null 2>&1; then
        echo "erprelay が ${g} に入っている。置かない" >&2; exit 1
      fi
    done
    [ "$(dscl . -read /Users/erprelay UserShell | awk '{print $2}')" = /usr/bin/false ] \
      || { echo "erprelay のシェルが /usr/bin/false ではない。置かない" >&2; exit 1; }
    # erprelay と erpdev が書ける場所の中のパスを、root がたどらない。
    # 最初に作るときだけ作り、すでにあるときは「リンクではない本物のフォルダ・ファイルで、持ち主が正しい」ことだけを確かめる。
    check_real() {  # check_real <パス> <種類 Directory|Regular File> <持ち主>
      [ ! -L "$1" ] || { echo "リンクになっている: ${1}。置かない" >&2; exit 1; }
      [ "$(stat -f '%HT %Su' "$1")" = "$2 $3" ] || { echo "種類か持ち主が違う: ${1}。置かない" >&2; exit 1; }
    }
    if [ -e "$BASE" ] || [ -L "$BASE" ]; then check_real "$BASE" Directory root; else install -d -o root -g wheel -m 755 "$BASE"; fi
    chmod 755 "$BASE"
    if [ -e "$BASE/spool" ] || [ -L "$BASE/spool" ]; then
      check_real "$BASE/spool" Directory erprelay
    else
      # root の持ち物のうちに記録のファイルを作り、追記だけにしてから、最後にフォルダを erprelay に渡す
      install -d -o root -g wheel -m 700 "$BASE/spool"
      install -o erprelay -g erpspool -m 640 /dev/null "$BASE/spool/relay.jsonl"
      chflags -h sappnd "$BASE/spool/relay.jsonl"
      chown erprelay:erpspool "$BASE/spool"
      chmod 750 "$BASE/spool"
    fi
    check_real "$BASE/spool/relay.jsonl" "Regular File" erprelay
    ls -lO "$BASE/spool/relay.jsonl" | grep -q sappnd \
      || { echo "記録のファイルに sappnd が付いていない。README の「記録を直す」を見る" >&2; exit 1; }
    if [ -e "$BASE/view" ] || [ -L "$BASE/view" ]; then
      check_real "$BASE/view" Directory erpdev
    else
      install -d -o erpdev -g erpview -m 750 "$BASE/view"
    fi
    echo "利用者 erprelay と、グループ erpspool・erpview、受け箱と写しのフォルダを用意した。"
    echo "erpdev が受け箱を読めるのは、erpdev がログインし直した後（グループの変更が反映される）。"
    exit 0 ;;
  configure)
    need_installed
    shift
    [ "$#" -ge 3 ] || { echo "使い方：install.sh configure <待ち受け> <ポート> <接続元>..." >&2; exit 1; }
    /usr/bin/python3 -I - "$D/config.json" "$@" <<'PY'
import ipaddress, json, os, sys
out, listen, port, sources = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
nets = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
def ts(a):
    a = ipaddress.ip_address(a)
    if not any(a.version == n.version and a in n for n in nets):
        sys.exit("Tailscale のアドレスではない: %s" % a)
    return str(a)
p = int(port)
if not 1024 <= p <= 65535:
    sys.exit("ポートは 1024〜65535")
cfg = {"listen": ts(listen), "port": p, "allowed_sources": sorted({ts(s) for s in sources})}
tmp = out + ".tmp"
with open(tmp, "w") as f:
    json.dump(cfg, f, indent=1)
os.chmod(tmp, 0o644)
os.replace(tmp, out)
print("設定した：待ち受け %s:%d、接続元 %s" % (cfg["listen"], p, ", ".join(cfg["allowed_sources"])))
PY
    chown root:wheel "$D/config.json"
    echo "中継が動いていれば、disable の後に enable を行うと反映される。"
    exit 0 ;;
  token|token-revoke)
    need_installed
    KIND="${2:-}"
    case "$KIND" in
      read|instruct) ;;
      *) echo "read か instruct を指定してください" >&2; exit 1 ;;
    esac
    /usr/bin/python3 -I - "$D/tokens.json" "$1" "$KIND" <<'PY'
import hashlib, json, os, secrets, sys
path, action, kind = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(path) as f:
        data = json.load(f)
except FileNotFoundError:
    data = {}
data = {k: data.get(k, []) for k in ("read", "instruct")}
if action == "token":
    token = secrets.token_urlsafe(32)
    data[kind] = [hashlib.sha256(token.encode()).hexdigest()]
else:
    data[kind] = []
tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(data, f, indent=1)
os.chmod(tmp, 0o644)
os.replace(tmp, path)
if action == "token":
    print("合言葉（%s）を作った。表示はこの 1 回だけ。うみの VM の秘密の置き場所に入れ、ここの画面は閉じる：" % kind)
    print(token)
    print("古い %s の合言葉は無効になった。" % kind)
else:
    print("%s の合言葉を無効にした（次の要求から断る）。" % kind)
PY
    chown root:wheel "$D/tokens.json"
    exit 0 ;;
  enable)
    need_installed
    [ -f "$D/config.json" ] || { echo "先に configure を実行してください" >&2; exit 1; }
    [ -f "$D/tokens.json" ] || { echo "先に token を実行してください" >&2; exit 1; }
    [ -d "$BASE/spool" ] || { echo "先に accounts を実行してください" >&2; exit 1; }
    touch "$D/ENABLE_RELAY"
    chown root:wheel "$D/ENABLE_RELAY"
    chmod 644 "$D/ENABLE_RELAY"
    launchctl bootout system/local.erpnext-japan.relay 2>/dev/null || true
    sleep 2  # bootout の直後の bootstrap は失敗することがある
    launchctl bootstrap system "/Library/LaunchDaemons/$PLIST"
    echo "中継を有効にした（erprelay で動く）。写しの書き出しは、erpdev で次を行うと動き出す（ログインし直しでもよい）："
    echo "  launchctl bootstrap gui/\$(id -u) /Library/LaunchAgents/$VPLIST"
    exit 0 ;;
  disable)
    rm -f "$D/ENABLE_RELAY"
    launchctl bootout system/local.erpnext-japan.relay 2>/dev/null || true
    echo "中継を無効にし、プロセスを止めた。"
    exit 0 ;;
  uninstall)
    launchctl bootout system/local.erpnext-japan.relay 2>/dev/null || true
    rm -rf "$D" "/Library/LaunchDaemons/$PLIST" "/Library/LaunchAgents/$VPLIST"
    echo "プログラムを取り外した。受け箱と記録（${BASE}）、利用者 erprelay、グループは残した（消すのはオーナーの判断）。"
    echo "写しの書き出しは、erpdev で launchctl bootout gui/\$(id -u)/local.erpnext-japan.relay-view を行うとすぐ止まる。"
    exit 0 ;;
  install) ;;
  *) echo "使い方：install.sh accounts | install <SHA> | configure | token | token-revoke | enable | disable | uninstall" >&2; exit 1 ;;
esac

SHA="${2:-}"
case "$SHA" in
  *[!0123456789abcdef]*|"") echo "コミットの SHA（40 桁の小文字の 16 進）を指定してください" >&2; exit 1 ;;
esac
[ "${#SHA}" = 40 ] || { echo "コミットの SHA は 40 桁で指定してください" >&2; exit 1; }

# そのコミットが main から辿れることを確かめる（フォークだけにあるコミットを置かない）
STATUS=$(curl -fsSL --proto '=https' --max-time 60 \
  "https://api.github.com/repos/dev-kon555/erpnext_japan/compare/main...$SHA" \
  | /usr/bin/python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("status",""))')
case "$STATUS" in
  identical|behind) ;;
  *) echo "コミット $SHA は main から辿れない（compare の結果：${STATUS}）。置かない" >&2; exit 1 ;;
esac

# root だけが読み書きできる一時フォルダに、そのコミットのファイルを取ってくる
TMP=$(mktemp -d /private/var/root/erpnext-japan-relay.XXXXXX)
trap 'rm -rf "$TMP"' EXIT
RAW="https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$SHA/tools/relay"
for f in $FILES; do
  curl -fsSL --proto '=https' --max-time 60 "$RAW/$f" -o "$TMP/$f"
done

# 今置いてあるものとの差分を見せ、オーナーの確認を取る
# 端末の表示を偽装されないよう、制御文字と文字の向きを変える Unicode の文字だけを \x{..} の形にする（日本語はそのまま）
show() {
  /usr/bin/python3 -I -c 'import sys,re
d = sys.stdin.buffer.read().decode("utf-8", "replace")
d = re.sub("[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u2069\ufeff]", lambda m: "\\x{%x}" % ord(m.group()), d)
sys.stdout.buffer.write(d.encode("utf-8"))'
}
echo "コミット $SHA のファイル："
( cd "$TMP" && shasum -a 256 $FILES )
CHANGED=0
for f in $FILES; do
  case "$f" in
    "$PLIST") CUR="/Library/LaunchDaemons/$PLIST" ;;
    "$VPLIST") CUR="/Library/LaunchAgents/$VPLIST" ;;
    *) CUR="$D/$f" ;;
  esac
  if [ -f "$CUR" ]; then
    if ! cmp -s "$CUR" "$TMP/$f"; then
      CHANGED=1
      echo "---- 変わる：$f"
      diff -u "$CUR" "$TMP/$f" | show || { echo "差分を表示できない。置かない" >&2; exit 1; }
    fi
  else
    CHANGED=1
    echo "---- 新しく置く：${f}（中身）"
    show < "$TMP/$f" || { echo "中身を表示できない。置かない" >&2; exit 1; }
  fi
done
if [ "$CHANGED" = 0 ]; then
  echo "$SHA" > "$D/INSTALLED_COMMIT"
  chmod 644 "$D/INSTALLED_COMMIT"
  echo "置いてあるものと同じ。INSTALLED_COMMIT だけ $SHA にした。"
  exit 0
fi
printf "relay.py、export_view.py、plist の差分を確かめてください。置きますか？ [y/N] "
read -r ANSWER
[ "$ANSWER" = y ] || { echo "やめた。"; exit 1; }

# 新しいフォルダを作ってから一度に入れ替える（設定・合言葉・有効化の印は引き継ぐ）
P="/Library/Application Support/erpnext-japan"
install -d -o root -g wheel -m 755 "$P"
NEW="$P/relay.new"
rm -rf "$NEW"
install -d -o root -g wheel -m 755 "$NEW"
install -o root -g wheel -m 644 "$TMP/relay.py" "$NEW/relay.py"
install -o root -g wheel -m 644 "$TMP/export_view.py" "$NEW/export_view.py"
for keep in config.json tokens.json ENABLE_RELAY; do
  if [ -f "$D/$keep" ]; then
    install -o root -g wheel -m 644 "$D/$keep" "$NEW/$keep"
  fi
done
echo "$SHA" > "$NEW/INSTALLED_COMMIT"
chmod 644 "$NEW/INSTALLED_COMMIT"
if [ -d "$D" ]; then
  rm -rf "$P/relay.old"
  mv "$D" "$P/relay.old"
fi
mv "$NEW" "$D"
rm -rf "$P/relay.old"
install -o root -g wheel -m 644 "$TMP/$PLIST" "/Library/LaunchDaemons/$PLIST"
install -o root -g wheel -m 644 "$TMP/$VPLIST" "/Library/LaunchAgents/$VPLIST"

echo "置いた：$SHA"
if [ -f "$D/ENABLE_RELAY" ]; then
  launchctl bootout system/local.erpnext-japan.relay 2>/dev/null || true
  sleep 2
  launchctl bootstrap system "/Library/LaunchDaemons/$PLIST"
  echo "中継：有効（新しい版で動かし直した）。写しの書き出しは erpdev のログインし直しで新しい版になる。"
else
  echo "中継：無効（accounts、configure、token、enable の順に行う）"
fi
