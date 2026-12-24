#!/usr/bin/env python3
"""起こされた Claude の道具の使用を、実行の前に機械的に確かめる（PreToolUse の hook）。

設計：docs/design/issue-wakeup.md §4.3。段階 1 は「読んで、元の Issue に報告する」だけを許す。

- Claude Code が道具を使う前に、この hook を起動し、標準入力に JSON（tool_name、tool_input）を渡す。
- 許すときは終了コード 0、断るときは 2（理由を標準エラーに書く。Claude に伝わる）。
- 迷ったとき、確かめに失敗したときは断る（失敗時に閉じる）。
- 起動用の環境変数は見張り（launcher.py）が設定する。Claude の Bash の子プロセスからは変えられない。
  WAKE_ISSUE      コメントしてよい Issue の番号（元の Issue）
  WAKE_REPO_DIR   読んでよいリポジトリの場所
  WAKE_HOOK_LOG   判定の記録（JSON Lines）
  WAKE_GITLEAKS   gitleaks の実行ファイル
- 標準ライブラリだけを使う。
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

REPO = "dev-kon555/erpnext_japan"
MAX_COMMENTS = 2  # 1 回の起動で元の Issue に書けるコメントの数
REPORT_HEADER = "## 受領（自動起動・段階 1）"  # 報告の最初の行（人が指示と取り違えないように）
READ_TOOLS = {"Read", "Grep", "Glob"}
LOCK_TRIES = 50  # 0.2 秒 × 50 = 最長 10 秒（gitleaks の 30 秒と合わせて、hook の時間切れ 60 秒に余裕を残す）

# 引用の外で使えない文字（つなぎ、置き換え、書き出し、展開、ワイルドカード、改行）
UNQUOTED_FORBIDDEN = set(";|&`$()<>\\*?[]{}~#!\n\r")
# 二重引用の中で使えない文字（置き換えと展開）
DQUOTED_FORBIDDEN = set("$`\\!")

# gh の「サブコマンド → 使ってよいフラグ（値を取るか）」
VIEW_FLAGS = {"--comments": False, "-c": False, "--json": True, "--jq": True, "-q": True}
GH_ALLOWED = {
    ("issue", "view"): VIEW_FLAGS,
    ("pr", "view"): VIEW_FLAGS,
    ("pr", "diff"): {"--name-only": False},
    ("pr", "checks"): {"--json": True, "--jq": True, "-q": True},
}
API_PATHS = (f"repos/{REPO}/issues/comments/", f"repos/{REPO}/issues/")


class Deny(Exception):
    pass


# ---- コマンドの確かめ（純粋な関数。テストの対象） ---------------------------------

def check_shell_chars(command: str) -> None:
    """引用の状態を追いながら、つなぎや置き換えに使う文字が無いかを確かめる。"""
    state = None  # None / "'" / '"'
    for ch in command:
        if state is None:
            if ch in ("'", '"'):
                state = ch
            elif ch in UNQUOTED_FORBIDDEN:
                raise Deny(f"使えない文字 {ch!r}（コマンドのつなぎや置き換えは使えない）")
        elif state == "'":
            if ch == "'":
                state = None
        else:
            if ch == '"':
                state = None
            elif ch in DQUOTED_FORBIDDEN:
                raise Deny(f"二重引用の中で使えない文字 {ch!r}（本文は単一引用符で囲む）")
    if state is not None:
        raise Deny("引用符が閉じていない")


def is_number(s: str) -> bool:
    return s.isascii() and s.isdigit() and len(s) <= 12


def check_flags(args: list[str], allowed: dict[str, bool]) -> list[str]:
    """フラグを確かめ、残った位置引数を返す。"""
    rest, i = [], 0
    while i < len(args):
        a = args[i]
        if a.startswith("-"):
            name, eq, _ = a.partition("=")
            if name not in allowed:
                raise Deny(f"使えないフラグ {name}")
            if allowed[name] and not eq:
                i += 1
                if i >= len(args):
                    raise Deny(f"{name} の値が無い")
        else:
            rest.append(a)
        i += 1
    return rest


def check_bash(command: str, wake_issue: str) -> tuple[str, str | None]:
    """許すなら (種類, コメントの本文 or None) を返す。断るなら Deny。"""
    if not command.strip():
        raise Deny("空のコマンド")
    check_shell_chars(command)
    try:
        argv = shlex.split(command)
    except ValueError as e:
        raise Deny(f"コマンドを解釈できない：{e}")
    if not argv or argv[0] != "gh":
        raise Deny("使えるのは gh の読み取りと、元の Issue へのコメントだけ")
    if len(argv) < 3:
        raise Deny("gh のサブコマンドが足りない")
    sub = (argv[1], argv[2])

    if sub == ("issue", "comment"):
        args = argv[3:]
        if len(args) != 3 or not is_number(args[0]) or args[1] not in ("--body", "-b"):
            raise Deny(f"コメントは `gh issue comment {wake_issue} --body '本文'` の形だけ")
        if args[0] != wake_issue:
            raise Deny(f"コメントできるのは元の Issue #{wake_issue} だけ")
        if not args[2].strip():
            raise Deny("本文が空")
        if args[2].lstrip().split("\n", 1)[0].strip() != REPORT_HEADER:
            raise Deny(f"報告の最初の行は「{REPORT_HEADER}」にする")
        return "comment", args[2]

    if argv[1] == "api":
        args = argv[2:]
        rest = check_flags(args, {})  # フラグは付けさせない（設定の拒否 `gh api * -*` と同じ）
        if len(rest) != 1:
            raise Deny("gh api は、Issue かコメントを 1 件読む形だけ（フラグなし）")
        path = rest[0].lstrip("/")
        for prefix in API_PATHS:
            if path.startswith(prefix) and is_number(path[len(prefix):]):
                return "read", None
        raise Deny(f"gh api で読めるのは {API_PATHS[0]}<番号> と {API_PATHS[1]}<番号> だけ")

    if sub not in GH_ALLOWED:
        raise Deny(f"使えない gh のサブコマンド：{' '.join(sub)}")
    rest = check_flags(argv[3:], GH_ALLOWED[sub])
    if len(rest) != 1 or not is_number(rest[0]):
        raise Deny("番号を 1 つだけ指定する")
    return "read", None


def check_read_path(tool: str, tool_input: dict, repo_dir: Path) -> None:
    """読む道具は、リポジトリの中だけを許す。"""
    root = repo_dir.resolve()
    if tool == "Read" and not tool_input.get("file_path"):
        raise Deny("file_path が無い")
    for key in ("file_path", "path"):
        v = tool_input.get(key)
        if v is None:
            continue
        if not isinstance(v, str):
            raise Deny(f"{key} が文字列でない")
        p = Path(v).expanduser()
        p = (p if p.is_absolute() else root / p).resolve()
        if p != root and root not in p.parents:
            raise Deny(f"リポジトリの外は読めない：{v}")
    # Glob の pattern と Grep の glob は、外を指す書き方（絶対パス、~、..）を断る
    pats = [tool_input.get("glob")] + ([tool_input.get("pattern")] if tool == "Glob" else [])
    for v in pats:
        if v is None:
            continue
        if (not isinstance(v, str) or v.startswith(("/", "~")) or ".." in v.replace("\\", "/").split("/")
                or "{" in v or "}" in v):
            raise Deny(f"リポジトリの外を指すパターンは使えない：{v}")


def gitleaks_clean(body: str, gitleaks: str | None) -> None:
    if not gitleaks or not Path(gitleaks).is_file():
        raise Deny("gitleaks が見つからないため、コメントを確かめられない")
    try:
        r = subprocess.run([gitleaks, "stdin", "--no-banner", "--redact", "--exit-code", "7"],
                           input=body.encode("utf-8"), capture_output=True, timeout=30)
    except Exception as e:
        raise Deny(f"gitleaks の実行に失敗：{type(e).__name__}")
    if r.returncode == 7:
        raise Deny("本文に秘密情報の形がある（gitleaks）。書き直す")
    if r.returncode != 0:
        raise Deny(f"gitleaks が失敗した（終了コード {r.returncode}）")


def count_comments(log_path: Path) -> int:
    n = 0
    try:
        for line in log_path.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if rec.get("decision") == "allow" and rec.get("kind") == "comment":
                n += 1
    except FileNotFoundError:
        pass
    return n


def decide(event: dict, env: dict) -> tuple[str, str, str]:
    """(allow/deny, 理由, 種類) を返す。"""
    tool = event.get("tool_name")
    tin = event.get("tool_input") or {}
    if not isinstance(tin, dict):
        return "deny", "tool_input が不正", "-"
    wake_issue = env.get("WAKE_ISSUE", "")
    repo_dir = env.get("WAKE_REPO_DIR", "")
    if not is_number(wake_issue) or not repo_dir:
        return "deny", "起動の設定が無い（見張りから起動されていない）", "-"
    try:
        if tool in READ_TOOLS:
            check_read_path(tool, tin, Path(repo_dir))
            return "allow", "読み取り", "read"
        if tool == "Bash":
            if tin.get("run_in_background"):
                raise Deny("裏で動かすコマンドは使えない")
            kind, body = check_bash(str(tin.get("command", "")), wake_issue)
            if kind == "comment":
                log_path = Path(env.get("WAKE_HOOK_LOG", ""))
                if count_comments(log_path) >= MAX_COMMENTS:
                    raise Deny(f"1 回の起動でコメントできるのは {MAX_COMMENTS} 件まで")
                gitleaks_clean(body or "", env.get("WAKE_GITLEAKS"))
            return "allow", "許可一覧", kind
        raise Deny(f"段階 1 では使えない道具：{tool}")
    except Deny as e:
        return "deny", str(e), "-"


def write_log(env: dict, event: dict, decision: str, reason: str, kind: str) -> None:
    path = env.get("WAKE_HOOK_LOG")
    if not path:
        return
    tin = event.get("tool_input") or {}
    text = json.dumps(tin, ensure_ascii=False, sort_keys=True) if isinstance(tin, dict) else str(tin)
    rec = {
        "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool": event.get("tool_name"),
        "decision": decision,
        "kind": kind,
        "reason": reason,
        "input_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "input_head": text[:300],
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.chmod(path, 0o600)


def main() -> int:
    env = dict(os.environ)
    lock = None
    try:
        # コメントの数え上げと記録の間に、同時の呼び出しが割り込まないようにする
        log_path = env.get("WAKE_HOOK_LOG")
        if log_path:
            lock = open(log_path + ".lock", "a")
            for _ in range(LOCK_TRIES):  # 待ちに上限を付ける（hook の時間切れは道具を通してしまうため）
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.2)
            else:
                raise Deny("ほかの確かめが終わらない")
        event = json.loads(sys.stdin.read() or "{}")
        decision, reason, kind = decide(event, env)
    except Exception as e:  # 確かめに失敗したら断る
        event, decision, reason, kind = {}, "deny", f"hook の失敗：{type(e).__name__}", "-"
    try:
        write_log(env, event, decision, reason, kind)
    except Exception:
        decision, reason = "deny", "記録に書けないため断る"
    finally:
        if lock:
            lock.close()
    if decision == "allow":
        # 許可をはっきり返す。設定の許可一覧には gh を入れないので、hook が働かないとき
        # （時間切れ、起動の失敗）は dontAsk が断る側に倒れる。
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                                 "permissionDecisionReason": f"見張りの規則（段階 1）：{reason}"}},
                         ensure_ascii=False))
        return 0
    print(f"見張りの規則で断った（段階 1）：{reason}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
