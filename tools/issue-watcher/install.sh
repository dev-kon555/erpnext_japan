#!/bin/sh
# 掲示板の見張りを root の持ち物として置く（オーナーが管理者のアカウントで sudo で実行する）。
#
# erpdev が書き換えられる場所のファイルは使わない。オーナーが確かめたコミットの SHA を指定し、
# そのコミットのファイルを GitHub から root の一時フォルダに取ってきて置く。手順は README「設置」。
#
#   sudo sh install.sh install <コミットの SHA（40 桁）>   # 置く・更新する（段階 1 は無効のまま）
#   sudo sh install.sh enable                            # 段階 1 を有効にする
#   sudo sh install.sh disable                           # 段階 1 を無効にする（段階 0 に戻る）
#   sudo sh install.sh uninstall                         # 取り外す
set -eu
# ロケールに左右されないようにする（UTF-8 のロケールでは、変数名の読み方や [0-9a-f] の範囲が変わる）
export LC_ALL=C

D="/Library/Application Support/erpnext-japan/issue-watcher"
PLIST="local.erpnext-japan.issue-watcher.plist"
FILES="watcher.py launcher.py hook.py wakeup-settings.json $PLIST"

if [ "$(id -u)" != 0 ]; then
  echo "sudo で実行してください" >&2
  exit 1
fi

case "${1:-}" in
  enable)
    [ -f "$D/launcher.py" ] || { echo "先に install を実行してください" >&2; exit 1; }
    touch "$D/ENABLE_STAGE1"
    chown root:wheel "$D/ENABLE_STAGE1"
    chmod 644 "$D/ENABLE_STAGE1"
    echo "段階 1 を有効にした。次の確認（3 分以内）から、指示の投稿で Claude を起こす。"
    exit 0 ;;
  disable)
    rm -f "$D/ENABLE_STAGE1"
    echo "段階 1 を無効にした（段階 0：記録だけ）。動いている Claude は止めない。止めるには README の「止め方」。"
    exit 0 ;;
  uninstall)
    rm -rf "/Library/Application Support/erpnext-japan" "/Library/LaunchAgents/$PLIST"
    echo "取り外した。erpdev で launchctl bootout gui/\$(id -u erpdev)/local.erpnext-japan.issue-watcher も行うとすぐ止まる。"
    exit 0 ;;
  install) ;;
  *) echo "使い方：install.sh install <SHA> | enable | disable | uninstall" >&2; exit 1 ;;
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
TMP=$(mktemp -d /private/var/root/erpnext-japan-install.XXXXXX)
trap 'rm -rf "$TMP"' EXIT
RAW="https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$SHA/tools/issue-watcher"
for f in $FILES; do
  curl -fsSL --proto '=https' --max-time 60 "$RAW/$f" -o "$TMP/$f"
done

# 今置いてあるものとの差分を見せ、オーナーの確認を取る
# 端末の表示を偽装されないよう、制御文字と文字の向きを変える Unicode の文字だけを \x{..} の形にする（日本語はそのまま）
show() {
  /usr/bin/python3 -I -c 'import sys,re
d = sys.stdin.buffer.read().decode("utf-8", "replace")
d = re.sub("[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]", lambda m: "\\x{%x}" % ord(m.group()), d)
sys.stdout.buffer.write(d.encode("utf-8"))'
}
echo "コミット $SHA のファイル："
( cd "$TMP" && shasum -a 256 $FILES )
CHANGED=0
for f in $FILES; do
  if [ "$f" = "$PLIST" ]; then CUR="/Library/LaunchAgents/$PLIST"; else CUR="$D/$f"; fi
  if [ -f "$CUR" ]; then
    if ! cmp -s "$CUR" "$TMP/$f"; then
      CHANGED=1
      echo "---- 変わる：$f"
      diff -u "$CUR" "$TMP/$f" | show || { echo "差分を表示できない。置かない" >&2; exit 1; }
    fi
  else
    CHANGED=1
    echo "---- 新しく置く：${f}（$(wc -l < "$TMP/$f" | tr -d ' ') 行。中身は GitHub のコミットの画面で確かめる）"
  fi
done
if [ "$CHANGED" = 0 ]; then
  echo "$SHA" > "$D/INSTALLED_COMMIT" && chmod 644 "$D/INSTALLED_COMMIT"
  echo "置いてあるものと同じ。INSTALLED_COMMIT だけ $SHA にした。"
  exit 0
fi
printf "特に hook.py、wakeup-settings.json、%s の差分を確かめてください。置きますか？ [y/N] " "$PLIST"
read -r ANSWER
[ "$ANSWER" = y ] || { echo "やめた。"; exit 1; }

# 新しいフォルダを作ってから一度に入れ替える（新旧のファイルが混ざって動く瞬間を作らない）
P="/Library/Application Support/erpnext-japan"
install -d -o root -g wheel -m 755 "$P"
NEW="$P/issue-watcher.new"
rm -rf "$NEW"
install -d -o root -g wheel -m 755 "$NEW"
for f in watcher.py launcher.py hook.py wakeup-settings.json; do
  install -o root -g wheel -m 644 "$TMP/$f" "$NEW/$f"
done
[ -f "$D/ENABLE_STAGE1" ] && install -o root -g wheel -m 644 "$D/ENABLE_STAGE1" "$NEW/ENABLE_STAGE1"
echo "$SHA" > "$NEW/INSTALLED_COMMIT" && chmod 644 "$NEW/INSTALLED_COMMIT"
if [ -d "$D" ]; then
  rm -rf "$P/issue-watcher.old"
  mv "$D" "$P/issue-watcher.old"
fi
mv "$NEW" "$D"
rm -rf "$P/issue-watcher.old"
install -o root -g wheel -m 644 "$TMP/$PLIST" "/Library/LaunchAgents/$PLIST"

echo "置いた：$SHA"
if [ -f "$D/ENABLE_STAGE1" ]; then
  echo "段階 1：有効"
else
  echo "段階 1：無効（有効にするには：sudo sh <この install.sh> enable）"
fi
