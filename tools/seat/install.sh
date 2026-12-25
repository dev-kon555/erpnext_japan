#!/bin/sh
# 実装席を root の持ち物として置く（オーナーが管理者のアカウントで sudo で実行する）。手順は README「設置」。
# 置く・有効にするのは、安全試験の結果をうみ経由でオーナーへ報告し、承認を得てから。
#
#   sudo sh install.sh install <コミットの SHA（40 桁）>   # 置く・更新する（無効のまま）
#   sudo sh install.sh accounts                          # 利用者 erpbot、グループ erpseat、sudoers、cron.deny・at.deny
#   sudo sh install.sh ticket-key                        # 任意。伝票の印の鍵を作る（置くと印が必須。表示は 1 回だけ）
#   sudo sh install.sh claude-key                        # erpbot の Claude の API キーを置く（標準入力から）
#   sudo sh install.sh venv <Python 3.12 の実体のパス>     # 検査に使う venv（ハッシュで固定した依存）
#   sudo sh install.sh pf | pf-off                       # erpbot の通信を鍵の中継のポートだけにする pf と、その見張り
#   sudo sh install.sh enable | disable                  # 実装席を有効・無効にする
#   sudo sh install.sh uninstall                         # プログラムを取り外す（利用者は残す）
set -eu
export LC_ALL=C

D="/Library/Application Support/erpnext-japan/seat"
PLIST="local.erpnext-japan.seat.plist"
PFPLIST="local.erpnext-japan.seat-pf.plist"
PFANCHOR="com.apple/erpnext-japan-seat"
FILES="seat.py sender.py broker.py cleanup.py keyproxy.py seat_hook.py seat-settings.json checks.json gitleaks.toml pytest.ini keyproxy.json pf-seat.conf pf-guard.sh $PFPLIST $PLIST"
PY="/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9"
SUDOERS="/etc/sudoers.d/erpnext-japan-seat"

if [ "$(id -u)" != 0 ]; then
  echo "sudo で実行してください" >&2
  exit 1
fi

need_installed() {
  [ -f "$D/seat.py" ] || { echo "先に install を実行してください" >&2; exit 1; }
}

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
    need_installed
    [ -x "$PY" ] || { echo "Python の実体が無い: ${PY}" >&2; exit 1; }
    if ! dscl . -read /Groups/erpbot >/dev/null 2>&1; then
      G=$(free_id)
      dscl . -create /Groups/erpbot
      dscl . -create /Groups/erpbot PrimaryGroupID "$G"
      dscl . -create /Groups/erpbot Password '*'
    fi
    G=$(dscl . -read /Groups/erpbot PrimaryGroupID | awk '{print $2}')
    if ! dscl . -read /Users/erpbot >/dev/null 2>&1; then
      U=$(free_id)
      dscl . -create /Users/erpbot
      dscl . -create /Users/erpbot UniqueID "$U"
      dscl . -create /Users/erpbot PrimaryGroupID "$G"
      dscl . -create /Users/erpbot UserShell /usr/bin/false
      dscl . -create /Users/erpbot NFSHomeDirectory /Users/erpbot
      dscl . -create /Users/erpbot RealName "erpnext-japan seat"
      dscl . -create /Users/erpbot Password '*'
      dscl . -create /Users/erpbot IsHidden 1
    fi
    for g in staff admin; do
      if dseditgroup -o checkmember -m erpbot "$g" >/dev/null 2>&1; then
        echo "erpbot が ${g} に入っている。置かない" >&2; exit 1
      fi
    done
    if [ -e /Users/erpbot ] || [ -L /Users/erpbot ]; then
      [ ! -L /Users/erpbot ] && [ "$(stat -f '%HT %Su' /Users/erpbot)" = "Directory erpbot" ] \
        || { echo "/Users/erpbot が本物のフォルダではない。置かない" >&2; exit 1; }
    else
      install -d -o erpbot -g erpbot -m 700 /Users/erpbot
    fi
    # 鍵の中継の利用者 erpkey（API キーだけを読む。ログインできない、home なし）
    if ! dscl . -read /Groups/erpkey >/dev/null 2>&1; then
      G2=$(free_id)
      dscl . -create /Groups/erpkey
      dscl . -create /Groups/erpkey PrimaryGroupID "$G2"
      dscl . -create /Groups/erpkey Password '*'
    fi
    G2=$(dscl . -read /Groups/erpkey PrimaryGroupID | awk '{print $2}')
    if ! dscl . -read /Users/erpkey >/dev/null 2>&1; then
      U2=$(free_id)
      dscl . -create /Users/erpkey
      dscl . -create /Users/erpkey UniqueID "$U2"
      dscl . -create /Users/erpkey PrimaryGroupID "$G2"
      dscl . -create /Users/erpkey UserShell /usr/bin/false
      dscl . -create /Users/erpkey NFSHomeDirectory /var/empty
      dscl . -create /Users/erpkey RealName "erpnext-japan key proxy"
      dscl . -create /Users/erpkey Password '*'
      dscl . -create /Users/erpkey IsHidden 1
    fi
    for g in staff admin; do
      if dseditgroup -o checkmember -m erpkey "$g" >/dev/null 2>&1; then
        echo "erpkey が ${g} に入っている。置かない" >&2; exit 1
      fi
    done
    # 伝票の印の鍵を読むグループ（erpdev だけ）
    if ! dscl . -read /Groups/erpseat >/dev/null 2>&1; then
      dseditgroup -o create -i "$(free_id)" erpseat
    fi
    dseditgroup -o edit -a erpdev -t user erpseat
    # 常駐の手段を止める
    for f in /usr/lib/cron/cron.deny /usr/lib/cron/at.deny; do
      if ! grep -qx erpbot "$f" 2>/dev/null; then
        [ -s "$f" ] && [ "$(tail -c 1 "$f" | od -An -c | tr -d ' ')" != '\n' ] && echo >> "$f"
        echo erpbot >> "$f"
      fi
    done
    # sudoers：仲介（erpbot として）と後片付け（root として）だけ。引数まで固定
    TMPS=$(mktemp /private/var/root/erpnext-japan-sudoers.XXXXXX)
    {
      echo "# erpnext-japan 実装席（tools/seat/install.sh が置く）"
      echo "erpdev ALL=(erpbot) NOPASSWD: $(echo "$PY" | sed 's/ /\\ /g') -I /Library/Application\\ Support/erpnext-japan/seat/broker.py"
      echo "erpdev ALL=(root) NOPASSWD: $(echo "$PY" | sed 's/ /\\ /g') -I /Library/Application\\ Support/erpnext-japan/seat/cleanup.py"
      echo "erpdev ALL=(erpkey) NOPASSWD: $(echo "$PY" | sed 's/ /\\ /g') -I /Library/Application\\ Support/erpnext-japan/seat/keyproxy.py"
    } > "$TMPS"
    visudo -cf "$TMPS" >/dev/null || { rm -f "$TMPS"; echo "sudoers の形が正しくない。置かない" >&2; exit 1; }
    install -o root -g wheel -m 440 "$TMPS" "$SUDOERS"
    rm -f "$TMPS"
    install -d -o root -g wheel -m 755 "$D/home-template" "$D/empty"
    if [ "$(stat -f '%Lp' /Users/erpdev)" != 700 ]; then
      echo "注意：/Users/erpdev が 700 ではない（今は $(stat -f '%Lp' /Users/erpdev)）。enable の前に閉じる（設計 前提 7）。"
    fi
    echo "利用者 erpbot、グループ erpseat、sudoers、cron.deny・at.deny を用意した。erpdev はログインし直すと erpseat が反映される。"
    exit 0 ;;
  ticket-key)
    need_installed
    dscl . -read /Groups/erpseat >/dev/null 2>&1 || { echo "先に accounts を実行してください" >&2; exit 1; }
    K=$(/usr/bin/python3 -I -c 'import secrets; print(secrets.token_hex(32))')
    umask 077
    printf '%s\n' "$K" > "$D/ticket-key.tmp"
    chown root:erpseat "$D/ticket-key.tmp"
    chmod 640 "$D/ticket-key.tmp"
    mv "$D/ticket-key.tmp" "$D/ticket-key"
    echo "伝票の印の鍵を作った。表示はこの 1 回だけ。うみの VM の秘密の置き場所に入れ、ここの画面は閉じる："
    echo "$K"
    exit 0 ;;
  claude-key)
    need_installed
    dscl . -read /Groups/erpkey >/dev/null 2>&1 || { echo "先に accounts を実行してください" >&2; exit 1; }
    echo "erpbot の Claude の API キー（Console の専用の workspace、利用の上限つき）を貼り付けて Enter："
    stty -echo 2>/dev/null || true
    read -r KEY
    stty echo 2>/dev/null || true
    case "$KEY" in sk-ant-*) ;; *) echo "API キーの形ではない" >&2; exit 1 ;; esac
    umask 077
    install -d -o root -g erpkey -m 750 "$D/keys"  # erpkey だけが入れる（erpdev・erpbot は名前でも届かない）
    KEY="$KEY" /usr/bin/python3 -I -c 'import json,os,sys; json.dump({"kind": "api_key", "value": os.environ["KEY"]}, open(sys.argv[1], "w"))' "$D/keys/claude-token.json.tmp"
    chown root:erpkey "$D/keys/claude-token.json.tmp"  # 鍵の中継（erpkey）だけが読む
    chmod 640 "$D/keys/claude-token.json.tmp"
    mv "$D/keys/claude-token.json.tmp" "$D/keys/claude-token.json"
    echo "置いた（root:erpkey 640）。Console の workspace で web search と web fetch を無効にしておく。"
    exit 0 ;;
  venv)
    need_installed
    P312="${2:-}"
    [ -x "$P312" ] || { echo "Python 3.12 の実体のパスを指定してください" >&2; exit 1; }
    # root で動かすので、Python の実体と上のフォルダが root の持ち物で、ほかの人が書けないことを確かめる
    REAL=$(/usr/bin/python3 -I -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$P312")
    /usr/bin/python3 -I - "$REAL" <<'PY' || { echo "Python 3.12 の実体か上のフォルダが root の持ち物ではない、またはほかの人が書ける" >&2; exit 1; }
import os, stat, sys
p = sys.argv[1]
while True:
    st = os.lstat(p)
    if st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        sys.exit(1)
    if p == "/":
        break
    p = os.path.dirname(p)
PY
    "$REAL" -I -c 'import sys; assert sys.version_info[:2] == (3, 12)' || { echo "Python 3.12 ではない" >&2; exit 1; }
    P312="$REAL"
    rm -rf "$D/venv"
    "$P312" -I -m venv "$D/venv"
    "$D/venv/bin/python" -I -m pip install --quiet --require-hashes --no-deps --only-binary=:all: -r "$D/requirements-dev.lock"
    chown -R root:wheel "$D/venv"
    chmod -R go-w "$D/venv"
    echo "検査の venv を置いた（root の持ち物）。"
    exit 0 ;;
  claude-bin)
    need_installed
    SRC="${2:-}"
    [ -f "$SRC" ] && [ ! -L "$SRC" ] || { echo "Claude Code の実行ファイルのパスを指定してください（リンクではないもの）" >&2; exit 1; }
    install -d -o root -g wheel -m 755 "$D/claude"
    install -o root -g wheel -m 755 "$SRC" "$D/claude/claude"
    echo "Claude Code を root の持ち物として置いた：$D/claude/claude（$("$D/claude/claude" --version 2>/dev/null || echo 版が読めない)）"
    exit 0 ;;
  enable)
    need_installed
    [ -f "$D/keys/claude-token.json" ] || { echo "先に claude-key を用意してください" >&2; exit 1; }
    # ticket-key は任意（無ければ印を確かめない。2026-12-25 うみ）
    [ -f "$SUDOERS" ] || { echo "先に accounts を実行してください" >&2; exit 1; }
    [ -x "$D/venv/bin/python" ] || { echo "先に venv を実行してください" >&2; exit 1; }
    [ -x "$D/claude/claude" ] || { echo "先に claude-bin を実行してください" >&2; exit 1; }
    [ "$(stat -f '%Lp' /Users/erpdev)" = 700 ] || { echo "/Users/erpdev を 700 にしてから有効にする（設計 前提 7）" >&2; exit 1; }
    [ -f "/Library/LaunchDaemons/$PFPLIST" ] && /bin/sh "$D/pf-guard.sh" || { echo "先に pf を実行してください（設計 前提 6）" >&2; exit 1; }
    touch "$D/ENABLE_SEAT"
    chown root:wheel "$D/ENABLE_SEAT"
    chmod 644 "$D/ENABLE_SEAT"
    echo "実装席を有効にした。進行役は erpdev のログインし直し（または launchctl bootstrap gui/\$(id -u erpdev) /Library/LaunchAgents/${PLIST}）で動き出す。"
    exit 0 ;;
  pf)
    need_installed
    id -u erpbot >/dev/null 2>&1 || { echo "先に accounts を実行してください" >&2; exit 1; }
    install -o root -g wheel -m 644 "$D/$PFPLIST" "/Library/LaunchDaemons/$PFPLIST"
    launchctl bootout "system/${PFPLIST%.plist}" 2>/dev/null || true
    sleep 2  # bootout の直後の bootstrap は失敗することがある
    launchctl bootstrap system "/Library/LaunchDaemons/$PFPLIST"
    sleep 3
    if /bin/sh "$D/pf-guard.sh"; then
      echo "pf を有効にし、anchor ${PFANCHOR} を読み込んだ（見張りが起動のときと 1 分ごとに読み込み直す）："
      pfctl -a "$PFANCHOR" -s rules 2>/dev/null
    else
      echo "pf を確かめられなかった。root の STOP が作られている。/private/var/log/erpnext-japan-seat-pf.log を見てください" >&2
      exit 1
    fi
    exit 0 ;;
  pf-off)
    launchctl bootout "system/${PFPLIST%.plist}" 2>/dev/null || true
    rm -f "/Library/LaunchDaemons/$PFPLIST"
    pfctl -a "$PFANCHOR" -F rules 2>/dev/null || true
    echo "pf の見張りを止め、anchor の規則を消した（pf そのものの有効・無効は変えない）。"
    exit 0 ;;
  disable)
    rm -f "$D/ENABLE_SEAT"
    if [ -f "$D/cleanup.py" ]; then
      echo '{"mode": "procs"}' | "$PY" -I "$D/cleanup.py" || true
    fi
    echo "実装席を無効にし、erpbot のプロセスを終わらせた。"
    exit 0 ;;
  uninstall)
    rm -f "$D/ENABLE_SEAT"
    if [ -f "$D/cleanup.py" ]; then
      echo '{"mode": "procs"}' | "$PY" -I "$D/cleanup.py" || true
    fi
    if [ -f "/Library/LaunchDaemons/$PFPLIST" ]; then
      echo "pf の見張りが動いている。先に pf-off を実行してください（erpbot の通信の制限を外すことになるので、明示して行う）" >&2
      exit 1
    fi
    rm -rf "$D" "/Library/LaunchAgents/$PLIST" "$SUDOERS"
    echo "プログラムと sudoers を取り外した。利用者 erpbot・グループは残した（消すのはオーナーの判断）。"
    exit 0 ;;
  install) ;;
  *) echo "使い方：install.sh install <SHA> | accounts | ticket-key | claude-key | claude-bin <path> | venv <python3.12> | pf | pf-off | enable | disable | uninstall" >&2; exit 1 ;;
esac

SHA="${2:-}"
case "$SHA" in
  *[!0123456789abcdef]*|"") echo "コミットの SHA（40 桁の小文字の 16 進）を指定してください" >&2; exit 1 ;;
esac
[ "${#SHA}" = 40 ] || { echo "コミットの SHA は 40 桁で指定してください" >&2; exit 1; }

STATUS=$(curl -fsSL --proto '=https' --max-time 60 \
  "https://api.github.com/repos/dev-kon555/erpnext_japan/compare/main...$SHA" \
  | /usr/bin/python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("status",""))')
case "$STATUS" in
  identical|behind) ;;
  *) echo "コミット $SHA は main から辿れない（compare の結果：${STATUS}）。置かない" >&2; exit 1 ;;
esac

TMP=$(mktemp -d /private/var/root/erpnext-japan-seat.XXXXXX)
trap 'rm -rf "$TMP"' EXIT
RAW="https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$SHA"
for f in $FILES; do
  curl -fsSL --proto '=https' --max-time 60 "$RAW/tools/seat/$f" -o "$TMP/$f"
done
curl -fsSL --proto '=https' --max-time 60 "$RAW/mcp-server/requirements-dev.lock" -o "$TMP/requirements-dev.lock"

show() {
  /usr/bin/python3 -I -c 'import sys,re
d = sys.stdin.buffer.read().decode("utf-8", "replace")
d = re.sub("[\x00-\x08\x0b-\x1f\x7f-\x9f؜​-‏  ‪-‮⁠-⁩﻿]", lambda m: "\\x{%x}" % ord(m.group()), d)
sys.stdout.buffer.write(d.encode("utf-8"))'
}
echo "コミット $SHA のファイル："
( cd "$TMP" && shasum -a 256 $FILES requirements-dev.lock )
CHANGED=0
for f in $FILES requirements-dev.lock; do
  if [ "$f" = "$PLIST" ]; then CUR="/Library/LaunchAgents/$PLIST"; else CUR="$D/$f"; fi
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
printf "特に sender.py、broker.py、cleanup.py、seat_hook.py、seat-settings.json の差分を確かめてください。置きますか？ [y/N] "
read -r ANSWER
[ "$ANSWER" = y ] || { echo "やめた。"; exit 1; }

P="/Library/Application Support/erpnext-japan"
install -d -o root -g wheel -m 755 "$P"
NEW="$P/seat.new"
rm -rf "$NEW"
install -d -o root -g wheel -m 755 "$NEW"
for f in seat.py sender.py broker.py cleanup.py keyproxy.py seat_hook.py seat-settings.json checks.json gitleaks.toml pytest.ini keyproxy.json pf-seat.conf pf-guard.sh $PFPLIST requirements-dev.lock; do
  install -o root -g wheel -m 644 "$TMP/$f" "$NEW/$f"
done
# 引き継ぐもの（鍵、認証、venv、雛形、有効化の印）
for keep in ticket-key ENABLE_SEAT; do
  if [ -f "$D/$keep" ]; then
    cp -p "$D/$keep" "$NEW/$keep"
  fi
done
for keepd in venv home-template empty keys claude; do
  if [ -d "$D/$keepd" ]; then
    cp -Rp "$D/$keepd" "$NEW/$keepd"
  fi
done
echo "$SHA" > "$NEW/INSTALLED_COMMIT"
chmod 644 "$NEW/INSTALLED_COMMIT"
if [ -d "$D" ]; then
  rm -rf "$P/seat.old"
  mv "$D" "$P/seat.old"
fi
mv "$NEW" "$D"
rm -rf "$P/seat.old"
install -o root -g wheel -m 644 "$TMP/$PLIST" "/Library/LaunchAgents/$PLIST"
if [ -f "/Library/LaunchDaemons/$PFPLIST" ] && ! cmp -s "$D/$PFPLIST" "/Library/LaunchDaemons/$PFPLIST"; then
  echo "注意：pf の見張りの plist が変わった。sudo sh install.sh pf を実行し直してください。"
fi
echo "置いた：$SHA"
if [ -f "$D/ENABLE_SEAT" ]; then echo "実装席：有効"; else echo "実装席：無効（accounts、claude-key、venv、enable の順。ticket-key は任意）"; fi
