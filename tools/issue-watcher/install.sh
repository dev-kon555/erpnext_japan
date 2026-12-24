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
    touch "$D/ENABLE_STAGE1" && chown root:wheel "$D/ENABLE_STAGE1" && chmod 644 "$D/ENABLE_STAGE1"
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
  *[!0-9a-f]*|"") echo "コミットの SHA（40 桁の小文字の 16 進）を指定してください" >&2; exit 1 ;;
esac
[ "${#SHA}" = 40 ] || { echo "コミットの SHA は 40 桁で指定してください" >&2; exit 1; }

# root だけが読み書きできる一時フォルダに、そのコミットのファイルを取ってくる
TMP=$(mktemp -d /private/var/root/erpnext-japan-install.XXXXXX)
trap 'rm -rf "$TMP"' EXIT
RAW="https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$SHA/tools/issue-watcher"
for f in $FILES; do
  curl -fsSL --proto '=https' --max-time 60 "$RAW/$f" -o "$TMP/$f"
done

# 今置いてあるものとの差分を見せ、オーナーの確認を取る
echo "コミット $SHA のファイル："
( cd "$TMP" && shasum -a 256 $FILES )
CHANGED=0
for f in watcher.py launcher.py hook.py wakeup-settings.json; do
  if [ -f "$D/$f" ]; then
    if ! cmp -s "$D/$f" "$TMP/$f"; then
      CHANGED=1
      echo "---- 変わる：$f"
      diff -u "$D/$f" "$TMP/$f" || true
    fi
  else
    CHANGED=1
    echo "---- 新しく置く：$f（$(wc -l < "$TMP/$f" | tr -d ' ') 行）"
  fi
done
if ! cmp -s "/Library/LaunchAgents/$PLIST" "$TMP/$PLIST" 2>/dev/null; then
  CHANGED=1
  echo "---- 変わる：$PLIST"
fi
if [ "$CHANGED" = 0 ]; then
  echo "置いてあるものと同じ。何もしない。"
  exit 0
fi
printf "特に hook.py と wakeup-settings.json の差分を確かめてください。置きますか？ [y/N] "
read -r ANSWER
[ "$ANSWER" = y ] || { echo "やめた。"; exit 1; }

install -d -o root -g wheel -m 755 "/Library/Application Support/erpnext-japan" "$D"
for f in watcher.py launcher.py hook.py wakeup-settings.json; do
  install -o root -g wheel -m 644 "$TMP/$f" "$D/$f"
done
install -o root -g wheel -m 644 "$TMP/$PLIST" "/Library/LaunchAgents/$PLIST"
echo "$SHA" > "$D/INSTALLED_COMMIT" && chmod 644 "$D/INSTALLED_COMMIT"

echo "置いた：$SHA"
if [ -f "$D/ENABLE_STAGE1" ]; then
  echo "段階 1：有効"
else
  echo "段階 1：無効（有効にするには：sudo sh <この install.sh> enable）"
fi
