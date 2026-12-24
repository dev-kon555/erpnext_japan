"""install.sh のテスト。root では動かさない。"""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

INSTALL = Path(__file__).parent / "install.sh"


def test_no_bare_variable_before_multibyte():
    """`$f（` のように変数の直後に ASCII 以外の文字が続くと、UTF-8 のロケールの sh では
    その文字のバイトまで変数名として読まれ、set -u で止まる（2026-12-24 の設置で起きた）。
    ${f} の形で書く。"""
    bad = [(i, line) for i, line in enumerate(INSTALL.read_text(encoding="utf-8").splitlines(), 1)
           if re.search(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]", line)]
    assert bad == []


def test_syntax():
    assert subprocess.run(["/bin/sh", "-n", str(INSTALL)]).returncode == 0


def test_refuses_without_root():
    r = subprocess.run(["/bin/sh", str(INSTALL), "install", "0" * 40], capture_output=True, text=True,
                       env={"LC_ALL": "ja_JP.UTF-8", "PATH": "/usr/bin:/bin"})
    assert r.returncode == 1 and "sudo" in r.stderr


# ---- 偽物の id・curl・install・chown を使い、写しを通しで動かす（本物の /Library には書かない） ----
HERE = Path(__file__).parent
GOOD_SHA = "0123456789abcdef0123456789abcdef01234567"

FAKE_CURL = """#!/bin/sh
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift 2 ;; --proto|--max-time) shift 2 ;; -*) shift ;; *) url="$1"; shift ;; esac
done
case "$url" in
  *api.github.com*compare*) body='{"status": "'"$FAKE_COMPARE"'"}' ;;
  *) [ -f "$FAKE_SRC/$(basename "$url")" ] || exit 22  # 本物の curl -f と同じく失敗する
     body=$(cat "$FAKE_SRC/$(basename "$url")") ;;
esac
if [ -n "$out" ]; then printf '%s\\n' "$body" > "$out"; else printf '%s\\n' "$body"; fi
"""

FAKE_INSTALL = """#!/bin/sh
dir=0; args=""
while [ $# -gt 0 ]; do
  case "$1" in -d) dir=1; shift ;; -o|-g|-m) shift 2 ;; *) args="$args
$1"; shift ;; esac
done
if [ $dir = 1 ]; then printf '%s\\n' "$args" | sed '/^$/d' | while IFS= read -r d; do mkdir -p "$d"; done
else src=$(printf '%s' "$args" | sed -n 2p); dst=$(printf '%s' "$args" | sed -n 3p); cp "$src" "$dst"; fi
"""


@pytest.fixture
def harness(tmp_path):
    root = tmp_path / "root"
    lib = root / "Library"
    (lib / "LaunchAgents").mkdir(parents=True)
    (lib / "Application Support").mkdir(parents=True)
    (root / "varroot").mkdir()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, body in {"id": "#!/bin/sh\necho 0\n", "chown": "#!/bin/sh\nexit 0\n",
                       "curl": FAKE_CURL, "install": FAKE_INSTALL}.items():
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    script = INSTALL.read_text(encoding="utf-8")
    script = script.replace("/private/var/root", str(root / "varroot")).replace("/Library", str(lib))
    copy = tmp_path / "install.sh"
    copy.write_text(script, encoding="utf-8")

    def run(*args, answer="y\n", compare="behind", lang="ja_JP.UTF-8", src=HERE):
        env = {"PATH": f"{bin_}:/usr/bin:/bin", "LANG": lang, "LC_ALL": lang, "FAKE_SRC": str(src),
               "FAKE_COMPARE": compare}
        return subprocess.run(["/bin/sh", str(copy), *args], input=answer, capture_output=True, text=True, env=env)

    run.dest = lib / "Application Support/erpnext-japan/issue-watcher"
    return run


@pytest.mark.parametrize("bad", [
    "0123456789ABCDEabcde0123456789abcdef0123",  # 大文字（UTF-8 の範囲では [a-f] に入っていた）
    "\uff10123456789abcdef0123456789abcdef01234567",  # 全角の０
    "\u00ea123456789abcdef0123456789abcdef01234567",  # ê
    "0123456789abcdef",  # 短い
    "",
])
def test_sha_validation_in_utf8_locale(harness, bad):
    r = harness("install", bad)
    assert r.returncode == 1 and "SHA" in r.stderr, r.stderr
    assert not harness.dest.exists()


def test_install_flow_in_utf8_locale(harness):
    r = harness("install", GOOD_SHA)
    assert r.returncode == 0, r.stderr
    assert "新しく置く：hook.py（" in r.stdout and "置いた" in r.stdout
    assert (harness.dest / "INSTALLED_COMMIT").read_text().strip() == GOOD_SHA
    assert not (harness.dest / "ENABLE_STAGE1").exists()
    r = harness("enable")
    assert r.returncode == 0 and (harness.dest / "ENABLE_STAGE1").exists()
    r = harness("install", GOOD_SHA)  # 同じ内容
    assert r.returncode == 0 and "同じ" in r.stdout
    (harness.dest / "hook.py").write_text("old\n")  # 置いてあるものを変えて、差分が出ることを見る
    r = harness("install", GOOD_SHA)
    assert r.returncode == 0 and "変わる：hook.py" in r.stdout and "置いた" in r.stdout
    assert (harness.dest / "ENABLE_STAGE1").exists()  # 有効化の印は引き継ぐ


def test_install_refused_when_not_on_main(harness):
    r = harness("install", GOOD_SHA, compare="ahead")
    assert r.returncode == 1 and "main から辿れない" in r.stderr
    assert not harness.dest.exists()


def test_install_aborts_without_yes(harness):
    r = harness("install", GOOD_SHA, answer="n\n")
    assert r.returncode == 1 and not harness.dest.exists()


def test_missing_file_stops_install(harness, tmp_path, monkeypatch):
    """取ってくるファイルが無ければ（curl -f の失敗）、何も置かない。"""
    import shutil
    src = tmp_path / "src"
    shutil.copytree(HERE, src, ignore=shutil.ignore_patterns("__pycache__"))
    (src / "hook.py").unlink()
    r = harness("install", GOOD_SHA, src=src)
    assert r.returncode != 0 and not harness.dest.exists()
