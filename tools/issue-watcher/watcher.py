#!/usr/bin/env python3
"""掲示板の見張り。docs/design/issue-wakeup.md を参照。

- AI を使わない。鍵を使わない（公開リポジトリを鍵なしで読む）。
- 段階 0：「起こすはずだった投稿」を記録するだけ。
- 段階 1：root の持ち物の有効化の印（ENABLE_STAGE1）があるときだけ、起こす投稿を待ち行列に入れ、
  launcher.py で Claude Code を 1 回だけ起こす。
- このファイル自身は subprocess などプログラムを起動する部品を読み込まない（起動は launcher.py だけ）。
- 1 回の実行で 1 回だけ確認して終わる。間隔は launchd が決める（StartInterval）。
- 標準ライブラリだけを使う。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import json
import os
import pwd
import stat
import unicodedata
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO = "dev-kon555/erpnext_japan"
API = "https://api.github.com"
USER_AGENT = "erpnext-japan-issue-watcher"
EXPECTED_USER = "erpdev"
OWNER_LOGIN = "dev-kon555"
UMI_LOGIN = "erpdev-kon555"
UMI_APP = "meta-muse-ai"
INSTRUCTION_TITLE = "指示:"
INSTRUCTION_LINE = "## 指示"
STOP_LINE = "## 停止"  # 案内に書く形。受け付けるのはもっと緩い（is_owner_stop）
STOP_WORD = "停止"
# 起動のたびに少し前から読み直す（GitHub の反映の遅れに備える）。重複は ID で除く。
OVERLAP = dt.timedelta(minutes=10)
SEEN_LIMIT = 5000

HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
LOG_DIR = Path(os.environ.get("WATCHER_LOG_DIR", HOME / "Library/Logs/erpnext-japan-wakeup"))
STATE_FILE = LOG_DIR / "state.json"
LOG_FILE = LOG_DIR / "decisions.jsonl"
STOP_FILE = LOG_DIR / "STOP"
HERE = Path(__file__).resolve().parent
ENABLE_FILE = HERE / "ENABLE_STAGE1"


# ---- 判定（純粋な関数。テストの対象） -------------------------------------------

def first_line(body: str | None) -> str:
    for line in (body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.strip():
            return line.strip()
    return ""


def has_marker(body: str | None, marker: str) -> bool:
    """最初の行が marker か、marker の直後が括弧・空白で続く（例：「## 指示（うみ）」）。"""
    line = first_line(body)
    if not line.startswith(marker):
        return False
    rest = line[len(marker):]
    return rest == "" or rest[0] in "（( 　"


def author_kind(item: dict) -> str | None:
    """指示する人なら 'owner' か 'umi'、それ以外は None。"""
    login = (item.get("user") or {}).get("login")
    app = (item.get("performed_via_github_app") or {}).get("slug")
    if login == OWNER_LOGIN:
        return "owner"
    if login == UMI_LOGIN and app == UMI_APP:
        return "umi"
    return None


def is_owner_stop(body: str | None) -> bool:
    """停止の目印。止める方向なので、起こす方向（指示）より緩くする（設計 §8、2026-12-24 オーナー判断）。

    最初の行を NFKC で正規化し（全角の「＃」や互換の漢字をそろえる）、書式の文字（ゼロ幅の文字、BOM など）を除き、
    先頭の「#」と空白を除いたものが「停止」で始まれば止める。
    例：「## 停止」「##停止」「停止」「＃＃停止」「# 停止します」。引用（「> 停止」）は止めない。
    オーナーの投稿かどうかは decide() が先に確かめる。
    """
    line = unicodedata.normalize("NFKC", first_line(body))
    line = "".join(ch for ch in line if unicodedata.category(ch) != "Cf")
    i = 0
    while i < len(line) and (line[i] == "#" or line[i].isspace()):
        i += 1
    return line[i:].startswith(STOP_WORD)


def decide(item: dict, kind: str, is_pr: bool, processed: set[str]) -> tuple[str, str]:
    """(判定, 理由) を返す。判定は would_wake / stop / skip。

    kind は 'issue'（新しい Issue・PR の本文）か 'comment'（Issue と PR の会話のコメント）。
    PR の会話のコメントも Issue のコメントと同じに扱う（2026-12-23 うみ、Issue #28）。
    新しい PR の本文、PR のレビューとその行ごとのコメントは対象外（後者は読みに行かない）。
    """
    key = f"{kind}:{item.get('id')}"
    if key in processed:
        return "skip", "処理済み"
    if kind == "issue" and is_pr:
        return "skip", "新しい PR の本文（対象外）"
    who = author_kind(item)
    if who is None:
        return "skip", "指示する人の投稿ではない"
    body = item.get("body") or ""
    if who == "owner" and is_owner_stop(body):
        return "stop", "オーナーの停止"
    if kind == "issue":
        if not (item.get("title") or "").startswith(INSTRUCTION_TITLE):
            return "skip", "題名に指示の目印が無い"
        # Issue の updated_at はコメントやラベルでも変わるため、本文の書き換えは鍵なしでは確かめられない。
    else:
        if not has_marker(body, INSTRUCTION_LINE):
            return "skip", "最初の行に指示の目印が無い"
        if item.get("updated_at") != item.get("created_at"):
            return "skip", "書き換えられている"
    return "would_wake", f"指示（{who}）"


# ---- 入出力 ---------------------------------------------------------------------

def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(STATE_FILE)


def root_owned(path: Path) -> bool:
    """path と、その上のすべてのフォルダが root の持ち物で、ほかの人が書き換えられない。"""
    try:
        for p in [path, *path.parents]:
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode) or st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                return False
        return True
    except OSError:
        return False


def stage1_enabled() -> bool:
    """有効化の印と launcher.py が root の持ち物の場所にあるときだけ段階 1（erpdev が自分で有効にできない）。

    launcher.py を読み込む（実行する）前に確かめる。
    """
    return ENABLE_FILE.exists() and root_owned(ENABLE_FILE) and root_owned(HERE / "launcher.py")


_launcher = None


def load_launcher():
    """launcher.py を同じフォルダから読み込む（python3 -I では自分のフォルダが sys.path に入らない）。"""
    global _launcher
    if _launcher is None:
        spec = importlib.util.spec_from_file_location("issue_watcher_launcher", HERE / "launcher.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _launcher = mod
    return _launcher


STAGE = 0  # run() の最初に決める


def log(record: dict) -> None:
    record = {"at": iso(now()), "stage": STAGE, **record}
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    os.chmod(LOG_FILE, 0o600)


def get_json(path: str, etag: str | None = None) -> tuple[int, object, str | None, dict]:
    req = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    })
    if etag:
        req.add_header("If-None-Match", etag)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r), r.headers.get("ETag"), dict(r.headers)
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, None, etag, dict(e.headers)
        raise


def record(item: dict, kind: str, number: int, verdict: str, reason: str) -> None:
    log({
        "verdict": verdict,
        "reason": reason,
        "kind": kind,
        "issue": number,
        "id": item.get("id"),
        "login": (item.get("user") or {}).get("login"),
        "app": (item.get("performed_via_github_app") or {}).get("slug"),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "body_sha256": hashlib.sha256((item.get("body") or "").encode("utf-8")).hexdigest(),
        "url": item.get("html_url"),
    })


def owner_stopped(since: str) -> bool:
    """起動中の確認：since の後にオーナーの停止の投稿があるか（is_owner_stop）。"""
    s, comments, _, _ = get_json(f"/repos/{REPO}/issues/comments?sort=created&since={since}&per_page=100")
    return s == 200 and any(decide(c, "comment", False, set())[0] == "stop" for c in comments or [])


def run() -> int:
    global STAGE
    if pwd.getpwuid(os.getuid()).pw_name != EXPECTED_USER and not os.environ.get("WATCHER_LOG_DIR"):
        return 0  # /Library/LaunchAgents に置くと全ユーザで動くため、erpdev 以外では何もしない
    LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if STOP_FILE.exists():
        return 0  # 停止中。再開は erpdev で STOP を消す（掲示板からは再開できない）
    try:
        STAGE = 1 if stage1_enabled() else 0
    except Exception:
        STAGE = 0  # 確かめられないときは起こさない

    state = load_state()
    started = now()
    since = state.get("since") or iso(started - dt.timedelta(hours=1))
    order = list(state.get("processed", []))  # 古い順
    processed = set(order)
    state.pop("pr_cache", None)  # 以前の版の名残
    etags = state.setdefault("etags", {})

    try:
        q = f"since={since}&per_page=100"
        s1, issues, etags["issues"], h1 = get_json(f"/repos/{REPO}/issues?state=all&sort=created&{q}", etags.get("issues"))
        s2, comments, etags["comments"], h2 = get_json(f"/repos/{REPO}/issues/comments?sort=created&{q}", etags.get("comments"))
        candidates = []
        for it in (issues or []) if s1 == 200 else []:
            if it.get("created_at", "") >= since:  # since は更新日時で絞るので、新しい Issue だけに戻す
                candidates.append((it, "issue", it["number"], "pull_request" in it))
        for c in (comments or []) if s2 == 200 else []:
            n = int(c["issue_url"].rsplit("/", 1)[1])
            candidates.append((c, "comment", n, False))

        stop = False
        for it, kind, n, is_pr in candidates:
            if f"{kind}:{it.get('id')}" in processed:
                continue
            verdict, reason = decide(it, kind, is_pr, processed)
            record(it, kind, n, verdict, reason)
            if verdict == "would_wake" and STAGE == 1:
                state.setdefault("queue", []).append(
                    {"key": f"{kind}:{it.get('id')}", "kind": kind, "issue": n, "id": it.get("id"), "attempts": 0})
            processed.add(f"{kind}:{it.get('id')}")
            order.append(f"{kind}:{it.get('id')}")
            stop = stop or verdict == "stop"

        log({"verdict": "poll", "since": since, "issues_status": s1, "comments_status": s2,
             "candidates": len(candidates), "ratelimit_remaining": h2.get("X-RateLimit-Remaining")})
        if stop:
            STOP_FILE.write_text(f"{iso(now())} オーナーの停止の投稿で停止\n", encoding="utf-8")
        state["since"] = iso(started - OVERLAP)
        state["processed"] = order[-SEEN_LIMIT:]
        if STAGE == 0:
            state.pop("queue", None)  # 段階 0 に戻したら、待っていた起動は捨てる
        save_state(state)
    except Exception as e:  # 失敗は記録して終わる。次の起動でやり直す
        log({"verdict": "error", "error": f"{type(e).__name__}: {e}"})
        return 1

    if STAGE == 1 and not stop and state.get("queue"):
        try:
            load_launcher().process_one(state, home=HOME, log_dir=LOG_DIR, stop_file=STOP_FILE,
                                        save_state=save_state, log=log, owner_stopped=owner_stopped)
        except Exception as e:
            log({"verdict": "error", "error": f"起動：{type(e).__name__}: {e}"})
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(run())
