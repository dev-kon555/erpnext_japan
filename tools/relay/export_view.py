"""erpdev の状態の写し（view）を、中継が読める場所に書き出す。設計：docs/design/direct-channel.md §3.1。

- erpdev のユーザで 1 分ごとに動く（LaunchAgent）。プログラムは root の持ち物。
- 中継（erprelay）は erpdev の home を読めない。中継が読むのは、ここで書き出した写しだけ。
- 書き出すもの：状態（STOP、段階 1、待ち行列、最後の確認、docs/status.md）、見張りの判定の最後の 200 行、
  実装席の伝票の状態と報告（PR 2 の見張りが ~/Library/Logs/erpnext-japan-wakeup/seat/ に書くもの）。
- 写しのフォルダは erpdev:erpview の 750（BSD の決まりで、中のファイルはフォルダのグループ erpview になる）。
"""
from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

EXPECTED_USER = "erpdev"
HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
LOG_DIR = Path(os.environ.get("VIEW_LOG_DIR", HOME / "Library/Logs/erpnext-japan-wakeup"))
BASE = Path(os.environ.get("RELAY_BASE", "/private/var/erpnext-japan"))
VIEW = BASE / "view"
ROOT_STOP = BASE / "STOP"
STATUS_MD = Path(os.environ.get("VIEW_STATUS_MD", HOME / "erpnext_japan-auto/docs/status.md"))
STAGE1_FILE = Path("/Library/Application Support/erpnext-japan/issue-watcher/ENABLE_STAGE1")
TAIL_LINES = 200
MAX_FILE = 64 * 1024
TICKET_ID_RE = re.compile(r"T[0-9]{14}-[0-9a-f]{6}")
REPORT_NAMES = ("report.md", "heartbeat.json", "question.md")


def write_view(path: Path, data: bytes) -> None:
    """一時ファイルに書いてから置き換える（中継が書きかけを読まない）。"""
    tmp = path.with_name("." + path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640)
    try:
        os.write(fd, data)
        os.fchmod(fd, 0o640)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def read_own(path: Path, limit: int) -> bytes | None:
    """erpdev の持ち物の普通のファイルだけを読む（リンクは読まない）。"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1:
            return None
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(limit)
    finally:
        os.close(fd)


def tail(path: Path, n: int) -> bytes:
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 512 * 1024))
            lines = f.read().splitlines()
    except OSError:
        return b""
    if size > 512 * 1024:
        lines = lines[1:]
    return b"\n".join(lines[-n:]) + (b"\n" if lines else b"")


def last_poll(tail_bytes: bytes) -> str | None:
    for line in reversed(tail_bytes.decode("utf-8", "replace").splitlines()):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("verdict") == "poll":
            return rec.get("at")
    return None


def build_status(now: datetime, decisions_tail: bytes) -> dict:
    state = {}
    raw = read_own(LOG_DIR / "state.json", 1024 * 1024)
    if raw:
        try:
            state = json.loads(raw)
        except ValueError:
            state = {}
    md = read_own(STATUS_MD, 48 * 1024)
    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stop": (LOG_DIR / "STOP").exists() or ROOT_STOP.exists(),
        "stage1_enabled": STAGE1_FILE.exists(),
        "queue": len(state.get("queue") or []),
        "last_poll": last_poll(decisions_tail),
        "status_md": None if md is None else md.decode("utf-8", "replace"),
    }


def mirror(src: Path, dst: Path, names) -> None:
    """src の中の決まった名前のファイルを dst へ写し、src に無いものは dst から消す。"""
    dst.mkdir(mode=0o750, exist_ok=True)
    keep = set()
    for name in names:
        data = read_own(src / name, MAX_FILE)
        if data is not None:
            write_view(dst / name, data)
            keep.add(name)
    for p in dst.iterdir():
        if p.name not in keep and not p.name.startswith("."):
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
            else:
                p.unlink()


def export(now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    dec = tail(LOG_DIR / "decisions.jsonl", TAIL_LINES)
    write_view(VIEW / "decisions.tail", dec)
    # 伝票の状態と報告（PR 2 の見張りが書く。無ければ空）
    seat = LOG_DIR / "seat"
    states_src = seat / "states"
    names = []
    if states_src.is_dir():
        names = [p.name for p in states_src.iterdir() if TICKET_ID_RE.fullmatch(p.stem) and p.suffix == ".json"]
    mirror(states_src, VIEW / "states", names)
    reports_dst = VIEW / "reports"
    reports_dst.mkdir(mode=0o750, exist_ok=True)
    tids = []
    if (seat / "reports").is_dir():
        tids = [p.name for p in (seat / "reports").iterdir() if TICKET_ID_RE.fullmatch(p.name) and p.is_dir()
                and not p.is_symlink()]
    for tid in tids:
        mirror(seat / "reports" / tid, reports_dst / tid, REPORT_NAMES)
    for p in reports_dst.iterdir():
        if p.name not in tids and not p.name.startswith("."):
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    # 状態は最後に書く（中継は状態の日時で写しの新しさを判断する）
    status = build_status(now, dec)
    write_view(VIEW / "status.json", json.dumps(status, ensure_ascii=False, indent=1).encode("utf-8"))


def main() -> int:
    if pwd.getpwuid(os.getuid()).pw_name != EXPECTED_USER and not os.environ.get("RELAY_BASE"):
        return 0  # /Library/LaunchAgents に置くと全ユーザで動くため、erpdev 以外では何もしない
    try:
        st = VIEW.lstat()
    except OSError:
        return 0  # 中継を置いていない
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        print("写しのフォルダの持ち主が違う: %s" % VIEW, file=sys.stderr)
        return 1
    export()
    return 0


if __name__ == "__main__":
    sys.exit(main())
