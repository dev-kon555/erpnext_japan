"""install.sh のテスト。root では動かさない。"""
import re
import subprocess
from pathlib import Path

INSTALL = Path(__file__).parent / "install.sh"


def test_no_bare_variable_before_multibyte():
    """`$f（` のように変数の直後に ASCII 以外の文字が続くと、UTF-8 のロケールの sh では
    その文字のバイトまで変数名として読まれ、set -u で止まる（2026-12-24 の設置で起きた）。
    ${f} の形で書く。"""
    bad = [(i, line) for i, line in enumerate(INSTALL.read_text(encoding="utf-8").splitlines(), 1)
           if re.search(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]", line)]
    assert bad == []


def test_braced_form_works_in_utf8_locale():
    """直した書き方が UTF-8 のロケールの /bin/sh で動くこと。"""
    for loc in ("ja_JP.UTF-8", "en_US.UTF-8", "C"):
        r = subprocess.run(["/bin/sh", "-c", 'set -u; f=x; echo "新しく置く：${f}（1 行）"'],
                           env={"LC_ALL": loc, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
        assert r.returncode == 0 and "x（" in r.stdout, (loc, r.stderr)


def test_syntax():
    assert subprocess.run(["/bin/sh", "-n", str(INSTALL)]).returncode == 0


def test_refuses_without_root():
    r = subprocess.run(["/bin/sh", str(INSTALL), "install", "0" * 40], capture_output=True, text=True,
                       env={"LC_ALL": "ja_JP.UTF-8", "PATH": "/usr/bin:/bin"})
    assert r.returncode == 1 and "sudo" in r.stderr
