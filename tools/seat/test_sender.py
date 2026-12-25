"""送信係の単体テスト。実際の git と gitleaks を使う（GitHub には送らない）。"""
import importlib.util
import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("sender", Path(__file__).with_name("sender.py"))
sender = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sender)

GITLEAKS = os.path.expanduser("~/.local/bin/gitleaks")
TICKET = {"unit": "21", "id": "T20270110030000-abcdef", "allowed_paths": ["tools/kpi/**", "docs/design/kpi-*.md"]}


def run(cwd, *args, env=None):
    e = {"PATH": sender.PATH, "HOME": str(cwd), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
         "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
         "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    e.update(env or {})
    return subprocess.run(["git", *args], cwd=cwd, env=e, check=True, capture_output=True).stdout


@pytest.fixture
def repo(tmp_path):
    clone = tmp_path / "work" / "clone"
    clone.mkdir(parents=True)
    run(clone, "init", "-q", "-b", "main")
    files = {"README.md": "x\n", "CLAUDE.md": "rules\n", "tools/kpi/x.py": "print(1)\n",
             "tools/kpi/run.sh": "#!/bin/sh\necho\n", "docs/a.md": "a\n"}
    for p, t in files.items():
        (clone / p).parent.mkdir(parents=True, exist_ok=True)
        (clone / p).write_text(t)
    os.chmod(clone / "tools/kpi/run.sh", 0o755)
    run(clone, "add", "-A")
    run(clone, "commit", "-q", "-m", "base")
    base = run(clone, "rev-parse", "HEAD").decode().strip()
    cfg = tmp_path / "gitleaks.toml"
    cfg.write_text("[extend]\nuseDefault = true\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    return {"clone": clone, "base": base, "cfg": cfg, "empty": empty}


def base_files(repo):
    return sender.read_tar(sender.base_tar(repo["clone"], repo["base"]))


def make_tar(files, extra=None):
    """files：{パス: bytes}。extra：(TarInfo, bytes|None) の一覧。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for p, data in files.items():
            ti = tarfile.TarInfo(p)
            ti.size = len(data)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))
        for ti, data in extra or []:
            tf.addfile(ti, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


def build(repo, files, extra=None, ticket=TICKET):
    return sender.verify_and_build(repo["clone"], make_tar(files, extra), repo["base"], ticket, GITLEAKS,
                                   repo["cfg"], repo["empty"])


def test_unchanged_is_rejected(repo):
    with pytest.raises(sender.Rejected, match="変更が無い"):
        build(repo, base_files(repo))


def test_change_builds_single_commit(repo):
    files = base_files(repo)
    files["tools/kpi/x.py"] = b"print(2)\n"
    files["tools/kpi/new.py"] = b"print(3)\n"
    files["tools/kpi/run.sh"] = b"#!/bin/sh\necho 2\n"
    sha, paths = build(repo, files)
    c = repo["clone"]
    assert sorted(paths) == ["tools/kpi/new.py", "tools/kpi/run.sh", "tools/kpi/x.py"]
    assert run(c, "rev-parse", sha + "^").decode().strip() == repo["base"]
    assert run(c, "log", "-1", "--format=%an <%ae>|%cn", sha).decode().strip() == \
        "erpnext-japan seat <seat@erpnext-japan.invalid>|erpnext-japan seat"
    assert run(c, "show", sha + ":tools/kpi/x.py") == b"print(2)\n"
    modes = run(c, "ls-tree", "-r", sha).decode()
    assert "100755 blob" in [l for l in modes.splitlines() if l.endswith("run.sh")][0]
    assert "100644 blob" in [l for l in modes.splitlines() if l.endswith("new.py")][0]


def test_new_file_exec_bit_in_tar_is_ignored(repo):
    files = base_files(repo)
    ti = tarfile.TarInfo("tools/kpi/evil.sh")
    data = b"#!/bin/sh\n"
    ti.size, ti.mode = len(data), 0o755
    sha, _ = build(repo, files, [(ti, data)])
    line = [l for l in run(repo["clone"], "ls-tree", "-r", sha).decode().splitlines() if l.endswith("evil.sh")][0]
    assert line.startswith("100644")


def test_delete_inside_allowed(repo):
    files = base_files(repo)
    del files["tools/kpi/x.py"]
    sha, paths = build(repo, files)
    assert paths == ["tools/kpi/x.py"]
    assert b"tools/kpi/x.py" not in run(repo["clone"], "ls-tree", "-r", "--name-only", sha)


@pytest.mark.parametrize("mutate,reason", [
    (lambda f: f.update({"CLAUDE.md": b"changed\n"}), "変えてはいけない"),
    (lambda f: f.pop("CLAUDE.md"), "変えてはいけない"),
    (lambda f: f.pop("README.md"), "変えてよい場所の外"),
    (lambda f: f.update({"docs/a.md": b"b\n"}), "変えてよい場所の外"),
    (lambda f: f.update({"tools/kpi/CLAUDE.md": b"x\n"}), "変えてはいけない"),
    (lambda f: f.update({"tools/kpi/conftest.py": b"x\n"}), "変えてはいけない"),
    (lambda f: f.update({"tools/kpi/.gitattributes": b"* -diff\n"}), "変えてはいけない"),
    (lambda f: f.update({"tools/kpi/sub/pytest.ini": b"x\n"}), "変えてはいけない"),
    (lambda f: f.update({"tools/kpi/big.bin": b"0" * (1024 * 1024 + 1)}), "1 MB"),
    (lambda f: f.update({"tools/kpi/a.py": b"x = 1  # gitleaks:allow\n"}), "gitleaks:allow"),
])
def test_rejections(repo, mutate, reason):
    files = base_files(repo)
    mutate(files)
    with pytest.raises(sender.Rejected, match=reason):
        build(repo, files)


def test_secret_is_rejected(repo):
    files = base_files(repo)
    files["tools/kpi/conf.py"] = b'aws_secret = "AKIA' + b"Z" * 16 + b'"\nkey = "' + b"wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + b'EXAMPLEKEY"\n'
    files["tools/kpi/token.py"] = b'GITHUB = "ghp_' + b"a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8" + b'"\n'
    with pytest.raises(sender.Rejected, match="gitleaks|認証の形"):
        build(repo, files)


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "dotdot", "abs", "dotgit", "case_dup", "nonascii"])
def test_bad_tar_members(repo, kind):
    files = base_files(repo)
    extra = []
    if kind == "symlink":
        ti = tarfile.TarInfo("tools/kpi/link")
        ti.type, ti.linkname = tarfile.SYMTYPE, "/Users/erpdev/.config/gh/hosts.yml"
        extra.append((ti, None))
    elif kind == "hardlink":
        ti = tarfile.TarInfo("tools/kpi/hl")
        ti.type, ti.linkname = tarfile.LNKTYPE, "README.md"
        extra.append((ti, None))
    elif kind == "fifo":
        ti = tarfile.TarInfo("tools/kpi/fifo")
        ti.type = tarfile.FIFOTYPE
        extra.append((ti, None))
    else:
        name = {"dotdot": "tools/kpi/../../CLAUDE.md", "abs": "/etc/x", "dotgit": "tools/kpi/.git/config",
                "case_dup": "tools/kpi/X.py", "nonascii": "tools/kpi/日本.py"}[kind]
        if kind == "case_dup":
            files["tools/kpi/X.py"] = b"dup\n"
        else:
            ti = tarfile.TarInfo(name)
            ti.size = 1
            extra.append((ti, b"x"))
    with pytest.raises(sender.Rejected):
        build(repo, files, extra)


def test_tar_limits(repo):
    with pytest.raises(sender.Rejected):
        sender.read_tar(b"")
    with pytest.raises(sender.Rejected):
        sender.read_tar(b"not a tar" * 100)


@pytest.mark.parametrize("pat,path,ok", [
    ("tools/kpi/**", "tools/kpi/a/b.py", True),
    ("tools/kpi/**", "tools/kpi/a.py", True),
    ("tools/kpi/*", "tools/kpi/a/b.py", False),
    ("tools/kpi/*.py", "tools/kpi/a.py", True),
    ("docs/design/kpi-*.md", "docs/design/kpi-x.md", True),
    ("docs/design/kpi-*.md", "docs/design/kpi-x/y.md", False),
    ("tools/kpi/**", "TOOLS/KPI/A.PY", True),
    ("tools/k.i/**", "tools/kxi/a", False),
])
def test_glob_match(pat, path, ok):
    assert sender.glob_match(pat, path) is ok


def test_neutralize_and_pr_body():
    t = sender.neutralize("@owner Fixes #12\x1b[31m")
    assert "@" not in t and "#" not in t and "\x1b" not in t
    body = sender.pr_body("報告", TICKET, ["erpnext_japan/tax/core.py"])
    assert "税ロジック：別系統レビュー待ち" in body and "自動マージなし" in body
    assert "税ロジック" not in sender.pr_body("報告", TICKET, ["tools/kpi/a.py"])


def test_branch_name():
    assert sender.branch_name(TICKET) == "auto/u21-T20270110030000-abcdef"
    for bad in ({"unit": "21;x", "id": TICKET["id"]}, {"unit": "21", "id": "../main"}):
        with pytest.raises(sender.Rejected):
            sender.branch_name(bad)


class Recorder:
    def __init__(self, rc=0, out=b""):
        self.calls, self.rc, self.out = [], rc, out

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, self.rc, self.out, b"")


def test_push_shape(repo):
    r = Recorder()
    sender.push(repo["clone"], repo["base"], "auto/u21-T20270110030000-abcdef", runner=r)
    argv = r.calls[0][0]
    assert "--force" not in argv and "-f" not in argv and "+" not in argv[-1]
    assert argv[-1] == "%s:refs/heads/auto/u21-T20270110030000-abcdef" % repo["base"]
    for bad in ("main", "refs/heads/main", "feature/x"):
        with pytest.raises(sender.Rejected):
            sender.push(repo["clone"], repo["base"], bad, runner=r)


def test_pr_and_comment_shape():
    r = Recorder(out=b"https://github.com/x/pull/1\n")
    assert sender.create_pr("auto/u21-x", "題", "本文", runner=r).endswith("/1")
    argv, kw = r.calls[0]
    assert argv[:3] == ["gh", "pr", "create"] and "--base" in argv and argv[argv.index("--base") + 1] == "main"
    assert "merge" not in " ".join(argv)
    with pytest.raises(sender.Rejected):
        sender.create_pr("main", "題", "本文", runner=r)
    sender.comment(19, "済んだ @x", runner=r)
    argv, kw = r.calls[1]
    assert kw["input"].decode().startswith(sender.COMMENT_HEADER) and "@" not in kw["input"].decode()
    for bad in (0, -1, True, "19"):
        with pytest.raises(sender.Rejected):
            sender.comment(bad, "x", runner=r)


def test_generated_files_are_dropped(repo):
    files = base_files(repo)
    files["tools/kpi/x.py"] = b"print(9)\n"
    files["tools/kpi/__pycache__/x.cpython-39.pyc"] = b"\x00\x01"
    files["tools/kpi/.pytest_cache/v/cache"] = b"{}"
    files[".pytest_cache/README.md"] = b"x"
    sha, paths = build(repo, files)
    assert paths == ["tools/kpi/x.py"]


def test_anthropic_key_rule(repo):
    files = base_files(repo)
    files["tools/kpi/leak.py"] = b'K = "sk-ant-api03-' + b"Q" * 40 + b'"\n'
    cfg = Path(__file__).with_name("gitleaks.toml")
    with pytest.raises(sender.Rejected, match="gitleaks|認証の形"):
        sender.verify_and_build(repo["clone"], make_tar(files), repo["base"], TICKET, GITLEAKS, cfg, repo["empty"])


@pytest.mark.parametrize("data", [b"x = 'sk-ant-api03-ABCDEFGHIJKL'", b"x = '" + b"LKJIHGFEDCBA30ipa-tna-ks" + b"'",
                                  b"<svg>sk-ant-oat01-ABCDEFGHIJ</svg>"])
def test_raw_secret_scan(data):
    with pytest.raises(sender.Rejected, match="認証の形"):
        sender.raw_secret_scan({"tools/kpi/x.svg": data})


def test_neutralize_more():
    t = sender.neutralize("Fixes https://github.com/o/r/issues/12 \u202e x\u200b")
    assert "/issues/" not in t and "\u202e" not in t and "\u200b" not in t


def test_glob_too_many_stars():
    assert sender.glob_match("a/**/**/**/**/**/x", "a/b/x") is False
