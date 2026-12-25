"""実装席の送信係。設計：docs/design/direct-channel.md §5.2。

erpdev のユーザで動き、GitHub の鍵を使うただ一つの部品。プログラムは root の持ち物。

- 起こされた Claude（erpbot）の作業のフォルダは、仲介が作った tar（バイト列）でだけ受け取る。
  tar はファイルに展開しない。中身を確かめながら、自分の複製に `git hash-object` で入れる。
  erpdev は erpbot の場所のパスを開かず、erpbot の場所で git を動かす者はいない。
- 基点（main の SHA）の tree と比べ、変わったファイル・消えたファイルを確かめる（変えてよい場所、
  禁止の場所、大きさ、gitleaks）。基点を親にしてコミットを 1 つ作って送る。作者とメッセージは固定。
- 送るのは auto/ のブランチ（--force なし）、PR（--base main、自動マージなし）、決まった Issue へのコメントだけ。
  マージの機能は無い。
"""
from __future__ import annotations

import hashlib
import io
import os
import tarfile
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO = "dev-kon555/erpnext_japan"
REPO_URL = "https://github.com/%s.git" % REPO
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
MAX_TAR = 20 * 1024 * 1024
MAX_TAR_FILES = 3000
MAX_ANY_FILE = 5 * 1024 * 1024
MAX_FILES = 200
MAX_BLOB = 1024 * 1024
AUTHOR = ("erpnext-japan seat", "seat@erpnext-japan.invalid")
COMMENT_HEADER = "## 報告（実装席）"
TICKET_ID_RE = re.compile(r"T[0-9]{14}-[0-9a-f]{6}")
SHA_RE = re.compile(r"[0-9a-f]{40}")
SAFE_PATH_RE = re.compile(r"[A-Za-z0-9._/@+-]{1,300}")

# 変えてはいけない場所（relay.py の FORBIDDEN_PATHS と同じ。大文字・小文字を区別しない）
FORBIDDEN_PREFIXES = (
    "claude.md",
    "muse_brief.md",
    ".claude/",
    ".mcp.json",
    ".github/",
    ".pre-commit-config.yaml",
    ".gitleaks.toml",
    ".gitmodules",
    "mcp-server/requirements",
    "pytest/",
    "_pytest/",
    "tools/issue-watcher/",
    "tools/relay/",
    "tools/seat/",
    "docs/design/issue-wakeup.md",
    "docs/design/direct-channel.md",
    "docs/outbox/",
    "deploy/",
)
# どの深さでも禁止の名前
FORBIDDEN_NAMES = ("claude.md", ".gitattributes", ".gitleaksignore", "conftest.py", "pytest.ini", "setup.cfg",
                   "tox.ini", "pyproject.toml", ".coveragerc", "codeowners", "sitecustomize.py", "usercustomize.py")
# 税ロジックに関わる場所（含めば PR に「税ロジック：別系統レビュー待ち」と書く。広めに当てる）
TAX_HINTS = ("tax", "erpnext_japan/accounting/", "erpnext_japan/printing.py", "tests/reference/")


class Rejected(Exception):
    """送らない。理由は記録と報告に使う。"""


# ---------------------------------------------------------------- パスの照合

def glob_match(pattern: str, path: str) -> bool:
    """`*` は / をまたがない。`**` はまたぐ（0 個以上の区切りを含む）。大文字・小文字を区別しない。"""
    pat, p = pattern.lower(), path.lower()
    if pat.count("**") > 4:  # 正規表現の後戻りを増やしすぎない
        return False
    rx, i = "", 0
    while i < len(pat):
        if pat.startswith("**/", i):
            rx += "(?:.*/)?"
            i += 3
        elif pat.startswith("**", i):
            rx += ".*"
            i += 2
        elif pat[i] == "*":
            rx += "[^/]*"
            i += 1
        elif pat[i] == "?":
            rx += "[^/]"
            i += 1
        else:
            rx += re.escape(pat[i])
            i += 1
    return re.fullmatch(rx, p) is not None


def forbidden(path: str) -> bool:
    low = path.lower()
    if any(low == f.rstrip("/") or low.startswith(f) for f in FORBIDDEN_PREFIXES):
        return True
    name = low.rsplit("/", 1)[-1]
    return name in FORBIDDEN_NAMES or name.endswith(".pth")


def is_tax(paths) -> bool:
    return any(h in p.lower() for p in paths for h in TAX_HINTS)


# ---------------------------------------------------------------- git

def git_env(home: Path) -> dict:
    return {
        "PATH": PATH,
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


def git(clone: Path, *args, input: bytes | None = None, env_extra: dict | None = None, check=True,
        timeout=300) -> bytes:
    env = git_env(clone.parent)
    env.update(env_extra or {})
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "transfer.fsckObjects=true",
           "-c", "core.fsmonitor=false", "-c", "protocol.file.allow=never", "-C", str(clone), *args]
    r = subprocess.run(cmd, input=input, capture_output=True, env=env, timeout=timeout)
    if check and r.returncode != 0:
        raise Rejected("git %s に失敗: %s" % (args[0], r.stderr.decode("utf-8", "replace")[-300:]))
    return r.stdout


def prepare_clone(clone: Path) -> str:
    """送信係の複製（erpdev の持ち物、700）を作り、main の最新の SHA を返す（これを基点にする）。"""
    if not (clone / ".git").exists():
        clone.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "clone", "--quiet", "--no-checkout", REPO_URL,
                        str(clone)], env=git_env(clone.parent), check=True, timeout=300, capture_output=True)
        os.chmod(clone, 0o700)
    git(clone, "fetch", "--quiet", "origin", "main")
    return git(clone, "rev-parse", "FETCH_HEAD").decode().strip()


def base_manifest(clone: Path, base: str) -> dict:
    """基点の tree の {パス: (モード, blob の SHA)}。"""
    if not SHA_RE.fullmatch(base):
        raise Rejected("基点の SHA の形が違う")
    out = git(clone, "ls-tree", "-r", "-z", "--full-tree", base)
    m = {}
    for item in out.split(b"\0"):
        if not item:
            continue
        meta, path = item.split(b"\t", 1)
        mode, kind, sha = meta.decode().split(" ")
        m[path.decode("utf-8", "surrogateescape")] = (mode, sha)
    return m


def base_tar(clone: Path, base: str) -> bytes:
    """仲介の prepare に渡す、基点のファイルの tar。"""
    return git(clone, "archive", "--format=tar", base)


def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def safe_path(p: str) -> bool:
    return (SAFE_PATH_RE.fullmatch(p) is not None and not p.startswith(("/", "-"))
            and not any(x in ("", ".", "..", ".git") or x.lower() == ".git" for x in p.split("/")))


def read_tar(data: bytes) -> dict:
    """tar の中の普通のファイルを {パス: 中身} にする。ファイルには展開しない。"""
    if not data or len(data) > MAX_TAR:
        raise Rejected("tar が空か、大きすぎる")
    files = {}
    try:
        tf = tarfile.open(fileobj=io.BytesIO(data), mode="r:")
    except tarfile.TarError:
        raise Rejected("tar として読めない")
    with tf:
        for i, m in enumerate(tf):
            if i >= MAX_TAR_FILES:
                raise Rejected("tar のファイルが多すぎる")
            name = m.name
            if m.isdir():
                continue
            if not m.isreg():
                raise Rejected("普通のファイルではないもの: %r" % name)
            if not safe_path(name):
                raise Rejected("使えない形のパス: %r" % name)
            if name in files or name.lower() in {k.lower() for k in files}:
                raise Rejected("同じパスが 2 回ある（大文字・小文字の違いを含む）: %r" % name)
            if m.size > MAX_ANY_FILE:
                raise Rejected("大きすぎるファイル: %s" % name)
            f = tf.extractfile(m)
            files[name] = f.read() if f else b""
    return files


def generated(path: str) -> bool:
    parts = path.split("/")
    return "__pycache__" in parts or ".pytest_cache" in parts or path.endswith((".pyc", ".pyo"))


def changes(manifest: dict, files: dict) -> list[dict]:
    """変わったファイル・増えたファイル・消えたファイルの一覧。権限は基点のものを引き継ぎ、新しいものは 100644。"""
    out = []
    for path, data in sorted(files.items()):
        if path not in manifest and generated(path):
            continue  # 検査の生成物の新しいファイルは捨てる
        sha = blob_sha(data)
        if path in manifest:
            mode, old = manifest[path]
            if mode in ("120000", "160000"):
                raise Rejected("基点でリンク・サブモジュールの場所に、ファイルがある: %s" % path)
            if old != sha:
                out.append({"status": "M", "path": path, "mode": mode, "sha": sha, "data": data})
        else:
            out.append({"status": "A", "path": path, "mode": "100644", "sha": sha, "data": data})
    for path, (mode, _) in sorted(manifest.items()):
        if path not in files and mode not in ("120000", "160000"):
            out.append({"status": "D", "path": path, "mode": mode, "sha": None, "data": None})
    return out


def check_entries(entries: list[dict], allowed_paths: list[str]) -> None:
    if not entries:
        raise Rejected("変更が無い")
    if len(entries) > MAX_FILES:
        raise Rejected("変えるファイルが %d を超える" % MAX_FILES)
    for e in entries:
        p = e["path"]
        if not safe_path(p):
            raise Rejected("使えない形のパス: %r" % p)
        if forbidden(p):
            raise Rejected("変えてはいけない場所: %s" % p)
        if not any(glob_match(a, p) for a in allowed_paths):
            raise Rejected("変えてよい場所の外: %s" % p)
        if e["data"] is not None and len(e["data"]) > MAX_BLOB:
            raise Rejected("1 MB を超えるファイル: %s" % p)


SECRET_RE = re.compile(rb"sk-ant-[A-Za-z0-9_-]{8,}|[A-Za-z0-9_-]{8,}-tna-ks|gh[pousr]_[A-Za-z0-9]{30,}")


def raw_secret_scan(files: dict) -> None:
    """gitleaks の外で、どのファイル・本文にも、認証の形（逆順を含む）が無いことを確かめる（allowlist に頼らない）。"""
    for name, data in files.items():
        if data is not None and SECRET_RE.search(data):
            raise Rejected("認証の形を含む: %s" % name)


def scan_secrets(clone: Path, entries: list[dict], gitleaks: str, config: Path, empty_dir: Path) -> None:
    """変えたファイルの中身を一時フォルダに出し、root の設定の gitleaks で確かめる。"""
    if not gitleaks or not Path(gitleaks).is_file():
        raise Rejected("gitleaks が見つからない")
    tmp = Path(tempfile.mkdtemp(prefix="seat-scan-", dir=str(clone.parent)))
    try:
        for e in entries:
            if e["status"] == "D":
                continue
            data = e["data"]
            if b"gitleaks:allow" in data:
                raise Rejected("gitleaks:allow を含む: %s" % e["path"])
            dst = tmp / e["path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
        r = subprocess.run([gitleaks, "dir", str(tmp), "--config", str(config), "--gitleaks-ignore-path", str(empty_dir),
                            "--ignore-gitleaks-allow", "--max-decode-depth", "2", "--no-banner", "--redact",
                            "--exit-code", "7", "--log-level", "error"],
                           capture_output=True, env={"PATH": PATH, "HOME": str(clone.parent)}, timeout=120)
        if r.returncode == 7:
            raise Rejected("gitleaks が秘密の形を見つけた")
        if r.returncode != 0:
            raise Rejected("gitleaks を動かせない（終了 %d）" % r.returncode)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def text_secrets(text: str, gitleaks: str, config: Path, empty_dir: Path, work: Path) -> None:
    """PR やコメントの本文も同じ gitleaks で確かめる。"""
    if "gitleaks:allow" in text:
        raise Rejected("本文に gitleaks:allow を含む")
    tmp = Path(tempfile.mkdtemp(prefix="seat-text-", dir=str(work)))
    try:
        (tmp / "body.md").write_text(text, encoding="utf-8")
        r = subprocess.run([gitleaks, "dir", str(tmp), "--config", str(config), "--gitleaks-ignore-path", str(empty_dir),
                            "--ignore-gitleaks-allow", "--max-decode-depth", "2", "--no-banner", "--redact",
                            "--exit-code", "7", "--log-level", "error"],
                           capture_output=True, env={"PATH": PATH, "HOME": str(work)}, timeout=60)
        if r.returncode != 0:
            raise Rejected("本文の gitleaks の確かめに通らない（終了 %d）" % r.returncode)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def build_commit(clone: Path, base: str, entries: list[dict], ticket: dict) -> str:
    """基点の tree に変更を当てた tree から、基点を親にしたコミットを 1 つ作る。作者とメッセージは固定。"""
    fd, index = tempfile.mkstemp(prefix="seat-index-", dir=str(clone.parent))
    os.close(fd)
    os.unlink(index)
    env = {"GIT_INDEX_FILE": index}
    try:
        git(clone, "read-tree", base, env_extra=env)
        lines = []
        for e in entries:
            if e["status"] == "D":
                lines.append("0 %s\t%s" % ("0" * 40, e["path"]))
            else:
                sha = git(clone, "hash-object", "-w", "--stdin", input=e["data"]).decode().strip()
                if sha != e["sha"]:
                    raise Rejected("blob の SHA が合わない")
                lines.append("%s %s\t%s" % (e["mode"], sha, e["path"]))
        git(clone, "update-index", "--index-info", input=("\n".join(lines) + "\n").encode(), env_extra=env)
        tree = git(clone, "write-tree", env_extra=env).decode().strip()
    finally:
        if os.path.exists(index):
            os.unlink(index)
    msg = "feat: 作業単位 %s（実装席、伝票 %s）\n\n実装席が作成。自動マージなし。別の席の検査待ち。\n" % (ticket["unit"], ticket["id"])
    who = {"GIT_AUTHOR_NAME": AUTHOR[0], "GIT_AUTHOR_EMAIL": AUTHOR[1],
           "GIT_COMMITTER_NAME": AUTHOR[0], "GIT_COMMITTER_EMAIL": AUTHOR[1]}
    return git(clone, "commit-tree", tree, "-p", base, "-m", msg, env_extra=who).decode().strip()


def branch_name(ticket: dict) -> str:
    if not re.fullmatch(r"[0-9]{1,6}", str(ticket.get("unit", ""))) or not TICKET_ID_RE.fullmatch(ticket.get("id", "")):
        raise Rejected("伝票の番号の形が違う")
    return "auto/u%s-%s" % (ticket["unit"], ticket["id"])


def _bad_char(c: str) -> bool:
    o = ord(c)
    if c in "\n\t":
        return False
    return (o < 0x20 or 0x7f <= o <= 0x9f or o in (0x061c, 0x200b, 0x200c, 0x200d, 0x200e, 0x200f, 0x2028, 0x2029, 0xfeff)
            or 0x202a <= o <= 0x202e or 0x2060 <= o <= 0x2069)


def neutralize(text: str, limit: int = 20000) -> str:
    """本文で人を呼ばない（@）、Issue を閉じない（# と /issues/ の URL）。制御文字・文字の向きを変える文字を除く。"""
    text = "".join(c for c in text if not _bad_char(c))
    text = text.replace("@", "＠").replace("#", "＃")
    text = re.sub(r"(?i)/(issues|pull)/", r"／\1／", text)
    return text[:limit]


def deleted_tests(entries) -> list:
    """消したテストのファイル（PR に目立つ印を付ける）。"""
    out = []
    for e in entries:
        p = e["path"].lower()
        name = p.rsplit("/", 1)[-1]
        if e["status"] == "D" and (name.startswith("test_") or name.endswith("_test.py") or p.startswith("tests/")
                                   or "/tests/" in p):
            out.append(e["path"])
    return out


def pr_body(report: str, ticket: dict, paths, removed_tests=()) -> str:
    lines = []
    if removed_tests:
        lines += ["**注意：テストのファイルを消した**（%s）" % ", ".join(removed_tests[:20]), ""]
    lines += [neutralize(report or "（報告なし）"), "", "---",
             "実装席（伝票 %s、作業単位 %s）が作成。自動マージなし。別の席の検査待ち。" % (ticket["id"], ticket["unit"])]
    if is_tax(paths):
        lines.append("税ロジック：別系統レビュー待ち")
    return "\n".join(lines)


# ---------------------------------------------------------------- 送る

def gh_env(home: Path) -> dict:
    return {"PATH": PATH, "HOME": str(home), "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1",
            "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}


def push(clone: Path, sha: str, branch: str, runner=subprocess.run) -> None:
    if not branch.startswith("auto/") or not SHA_RE.fullmatch(sha):
        raise Rejected("送り先は auto/ のブランチだけ")
    env = git_env(clone.parent)
    env["HOME"] = os.environ.get("HOME", str(clone.parent))  # gh の鍵（キーチェーン）を使う
    r = runner(["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
                "-c", "credential.helper=!gh auth git-credential", "-C", str(clone),
                "push", "--quiet", "--no-verify", REPO_URL, "%s:refs/heads/%s" % (sha, branch)],
               capture_output=True, env=env, timeout=300)
    if r.returncode != 0:
        raise Rejected("push に失敗（--force は使わない）")


def create_pr(branch: str, title: str, body: str, runner=subprocess.run) -> str:
    if not branch.startswith("auto/"):
        raise Rejected("PR の元は auto/ のブランチだけ")
    r = runner(["gh", "pr", "create", "--repo", REPO, "--base", "main", "--head", branch,
                "--title", neutralize(title, 200).replace("\n", " "), "--body-file", "-"],
               input=body.encode("utf-8"), capture_output=True,
               env=gh_env(Path(os.environ.get("HOME", "/"))), timeout=120)
    if r.returncode != 0:
        raise Rejected("PR を作れない")
    return r.stdout.decode().strip()


def comment(issue: int, text: str, runner=subprocess.run) -> None:
    if not isinstance(issue, int) or isinstance(issue, bool) or issue <= 0:
        raise Rejected("コメントの先の Issue の番号が違う")
    body = COMMENT_HEADER + "\n\n" + neutralize(text)
    r = runner(["gh", "issue", "comment", str(issue), "--repo", REPO, "--body-file", "-"],
               input=body.encode("utf-8"), capture_output=True,
               env=gh_env(Path(os.environ.get("HOME", "/"))), timeout=120)
    if r.returncode != 0:
        raise Rejected("コメントできない")


def verify_and_build(clone: Path, tar_data: bytes, base: str, ticket: dict, gitleaks: str, config: Path,
                     empty_dir: Path, info: dict | None = None) -> tuple[str, list[str]]:
    """tar を確かめ、作ったコミットの SHA と、変えたパスの一覧を返す。送るのは呼ぶ側。

    info を渡すと、消したテストのファイルの一覧を info["removed_tests"] に入れる。
    """
    manifest = base_manifest(clone, base)
    entries = changes(manifest, read_tar(tar_data))
    check_entries(entries, ticket["allowed_paths"])
    raw_secret_scan({e["path"]: e["data"] for e in entries})
    if info is not None:
        info["removed_tests"] = deleted_tests(entries)
    scan_secrets(clone, entries, gitleaks, config, empty_dir)
    sha = build_commit(clone, base, entries, ticket)
    # 作ったコミットと基点の差分が、確かめた変更と同じであることを確かめ直す
    got = git(clone, "diff-tree", "-r", "-z", "--no-renames", "--name-only", base, sha).split(b"\0")
    if sorted(x.decode() for x in got if x) != sorted(e["path"] for e in entries):
        raise Rejected("作ったコミットの差分が、確かめた変更と違う")
    return sha, [e["path"] for e in entries]
