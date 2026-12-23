#!/usr/bin/env python3
"""掲示板の見張り（段階 0：記録だけ）。docs/design/issue-wakeup.md を参照。

- AI を使わない。鍵を使わない（公開リポジトリを鍵なしで読む）。
- 段階 0 では何も起動しない。「起こすはずだった投稿」を記録するだけ。
  そのため、このファイルは subprocess などプログラムを起動する部品を読み込まない。
- 1 回の実行で 1 回だけ確認して終わる。間隔は launchd が決める（StartInterval）。
- 標準ライブラリだけを使う。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pwd
import sys
import urllib.error
import urllib.request
from pathlib import Path

STAGE = 0
REPO = "dev-kon555/erpnext_japan"
API = "https://api.github.com"
USER_AGENT = "erpnext-japan-issue-watcher"
EXPECTED_USER = "erpdev"
OWNER_LOGIN = "dev-kon555"
UMI_LOGIN = "erpdev-kon555"
UMI_APP = "meta-muse-ai"
INSTRUCTION_TITLE = "指示:"
INSTRUCTION_LINE = "## 指示"
STOP_LINE = "## 停止"
# 起動のたびに少し前から読み直す（GitHub の反映の遅れに備える）。重複は ID で除く。
OVERLAP = dt.timedelta(minutes=10)
SEEN_LIMIT = 5000

HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
LOG_DIR = Path(os.environ.get("WATCHER_LOG_DIR", HOME / "Library/Logs/erpnext-japan-wakeup"))
STATE_FILE = LOG_DIR / "state.json"
LOG_FILE = LOG_DIR / "decisions.jsonl"
STOP_FILE = LOG_DIR / "STOP"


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


def decide(item: dict, kind: str, is_pr: bool, processed: set[str]) -> tuple[str, str]:
    """(判定, 理由) を返す。判定は would_wake / stop / skip。

    kind は 'issue'（新しい Issue の本文）か 'comment'。
    """
    key = f"{kind}:{item.get('id')}"
    if key in processed:
        return "skip", "処理済み"
    if is_pr:
        return "skip", "PR（対象外）"
    who = author_kind(item)
    if who is None:
        return "skip", "指示する人の投稿ではない"
    body = item.get("body") or ""
    if who == "owner" and has_marker(body, STOP_LINE):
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


def is_pull_request(number: int, cache: dict) -> bool:
    k = str(number)
    if k not in cache:
        _, issue, _, _ = get_json(f"/repos/{REPO}/issues/{number}")
        cache[k] = "pull_request" in issue
    return cache[k]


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


def run() -> int:
    if pwd.getpwuid(os.getuid()).pw_name != EXPECTED_USER and not os.environ.get("WATCHER_LOG_DIR"):
        return 0  # /Library/LaunchAgents に置くと全ユーザで動くため、erpdev 以外では何もしない
    LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if STOP_FILE.exists():
        return 0  # 停止中。再開は erpdev で STOP を消す（掲示板からは再開できない）

    state = load_state()
    started = now()
    since = state.get("since") or iso(started - dt.timedelta(hours=1))
    order = list(state.get("processed", []))  # 古い順
    processed = set(order)
    pr_cache = state.setdefault("pr_cache", {})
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
            candidates.append((c, "comment", n, None))

        stop = False
        for it, kind, n, is_pr in candidates:
            if f"{kind}:{it.get('id')}" in processed:
                continue
            if is_pr is None:
                # PR かどうかは、指示する人の投稿のときだけ調べる（読み取りの回数を抑える）
                is_pr = is_pull_request(n, pr_cache) if author_kind(it) else False
            verdict, reason = decide(it, kind, is_pr, processed)
            record(it, kind, n, verdict, reason)
            processed.add(f"{kind}:{it.get('id')}")
            order.append(f"{kind}:{it.get('id')}")
            stop = stop or verdict == "stop"

        log({"verdict": "poll", "since": since, "issues_status": s1, "comments_status": s2,
             "candidates": len(candidates), "ratelimit_remaining": h2.get("X-RateLimit-Remaining")})
        if stop:
            STOP_FILE.write_text(f"{iso(now())} オーナーの「{STOP_LINE}」で停止\n", encoding="utf-8")
        state["since"] = iso(started - OVERLAP)
        state["processed"] = order[-SEEN_LIMIT:]
        save_state(state)
        return 0
    except Exception as e:  # 失敗は記録して終わる。次の起動でやり直す
        log({"verdict": "error", "error": f"{type(e).__name__}: {e}"})
        return 1


if __name__ == "__main__":
    sys.exit(run())
