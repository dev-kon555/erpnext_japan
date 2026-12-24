#!/bin/sh
# 掲示板の見張りを root の持ち物として置く（オーナーが管理者のアカウントで sudo で実行する）。
#
#   sudo sh /Users/erpdev/erpnext_japan/tools/issue-watcher/install.sh            # 置く・更新する（段階 1 は無効のまま）
#   sudo sh /Users/erpdev/erpnext_japan/tools/issue-watcher/install.sh enable     # 段階 1 を有効にする
#   sudo sh /Users/erpdev/erpnext_japan/tools/issue-watcher/install.sh disable    # 段階 1 を無効にする（段階 0 に戻る）
#   sudo sh /Users/erpdev/erpnext_japan/tools/issue-watcher/install.sh uninstall  # 取り外す
#
# 置く前に、手元のファイルが GitHub の main と同じであることを確かめる（erpdev が書き換えたものを置かない）。
set -eu

D="/Library/Application Support/erpnext-japan/issue-watcher"
PLIST="local.erpnext-japan.issue-watcher.plist"
FILES="watcher.py launcher.py hook.py wakeup-settings.json $PLIST"
SRC=$(cd "$(dirname "$0")" && pwd)

if [ "$(id -u)" != 0 ]; then
  echo "sudo で実行してください" >&2
  exit 1
fi

case "${1:-install}" in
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
  *) echo "使い方：install.sh [install|enable|disable|uninstall]" >&2; exit 1 ;;
esac

# GitHub の main を直接読み、手元のファイルと 1 バイトずつ比べる（erpdev のリポジトリには書き込まない）
COMMIT=$(git ls-remote https://github.com/dev-kon555/erpnext_japan.git refs/heads/main | cut -f1)
RAW="https://raw.githubusercontent.com/dev-kon555/erpnext_japan/$COMMIT/tools/issue-watcher"
for f in $FILES; do
  if ! curl -fsSL --proto '=https' "$RAW/$f" | cmp -s - "$SRC/$f"; then
    echo "手元の $f が GitHub の main（$COMMIT）と違うため、置かない（erpdev で git pull してからやり直す）" >&2
    exit 1
  fi
done

install -d -o root -g wheel -m 755 "/Library/Application Support/erpnext-japan" "$D"
for f in watcher.py launcher.py hook.py wakeup-settings.json; do
  install -o root -g wheel -m 644 "$SRC/$f" "$D/$f"
done
install -o root -g wheel -m 644 "$SRC/$PLIST" "/Library/LaunchAgents/$PLIST"

echo "置いた：main $COMMIT"
( cd "$D" && shasum -a 256 watcher.py launcher.py hook.py wakeup-settings.json )
if [ -f "$D/ENABLE_STAGE1" ]; then
  echo "段階 1：有効"
else
  echo "段階 1：無効（有効にするには：sudo sh $SRC/install.sh enable）"
fi
