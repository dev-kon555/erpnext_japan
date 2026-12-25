"""実装席の Claude の実行前の検査（PreToolUse の hook）。設計：docs/design/direct-channel.md §6。

root の持ち物のプログラムで、erpbot として動く。最後の守りではなく、手違いを早く止めるためのもの
（最後の守りは、利用者の分離、仲介、送信係の確かめ）。許すときは permissionDecision: allow を返し、
断るときは終了コード 2。確かめに失敗したら断る。

- Read・Grep・Glob：作業のフォルダと ~/seat-out/ の中だけ（実のパスで比べる）。
- Edit・Write：作業のフォルダと ~/seat-out/ の中だけ。禁止の場所（送信係と同じ一覧）は早めに断る。
- Bash：決まった検査の命令（checks.json）と、ls・pwd だけ。dangerouslyDisableSandbox は断る。
- それ以外の道具は断る。
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("SEAT_WORK", "/Users/erpbot/work"))
OUT = Path(os.environ.get("SEAT_OUT", "/Users/erpbot/seat-out"))
CHECKS = Path(os.environ.get("SEAT_CHECKS", str(HERE / "checks.json")))
SIMPLE = (["ls"], ["ls", "-la"], ["pwd"])


class Deny(Exception):
    pass


def load_forbidden():
    spec = importlib.util.spec_from_file_location("seat_sender_hook", HERE / "sender.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.forbidden


def inside(path: str, roots) -> Path:
    if not isinstance(path, str) or not path or "\0" in path:
        raise Deny("パスが無い")
    p = Path(path)
    if not p.is_absolute():
        p = WORK / p
    real = Path(os.path.realpath(p))
    for r in roots:
        rr = Path(os.path.realpath(r))
        if real == rr or rr in real.parents:
            return real
    raise Deny("作業のフォルダの外: %s" % path)


def check_commands() -> list:
    data = json.loads(CHECKS.read_text(encoding="utf-8"))
    return [v for v in data.values() if isinstance(v, list) and all(isinstance(x, str) for x in v)]


def decide(tool: str, ti: dict, forbidden=None) -> str:
    if not isinstance(ti, dict):
        raise Deny("入力の形が違う")
    if tool in ("Read",):
        inside(ti.get("file_path"), (WORK, OUT))
        return "読む"
    if tool in ("Grep", "Glob"):
        inside(ti.get("path") or str(WORK), (WORK, OUT))
        pat = str(ti.get("pattern", ""))
        if pat.startswith(("/", "~")) or ".." in pat:
            raise Deny("パターンに絶対パス・.. は使えない")
        return "探す"
    if tool in ("Edit", "Write", "MultiEdit"):
        real = inside(ti.get("file_path"), (WORK, OUT))
        rw = Path(os.path.realpath(WORK))
        if rw in real.parents:
            rel = str(real.relative_to(rw))
            if (forbidden or load_forbidden())(rel):
                raise Deny("変えてはいけない場所: %s" % rel)
        return "書く"
    if tool == "Bash":
        if ti.get("dangerouslyDisableSandbox"):
            raise Deny("sandbox の外では動かさない")
        cmd = ti.get("command")
        if not isinstance(cmd, str) or len(cmd) > 1000:
            raise Deny("命令が無い")
        try:
            argv = shlex.split(cmd)
        except ValueError:
            raise Deny("命令が読めない")
        if any(c in cmd for c in ";|&`$<>\n(){}"):
            raise Deny("命令のつなぎ・置き換えは使えない")
        if argv in [list(x) for x in SIMPLE] or argv in check_commands():
            return "命令"
        raise Deny("決まった検査の命令ではない")
    raise Deny("使えない道具: %s" % tool)


def main() -> int:
    try:
        data = json.loads(sys.stdin.read(1024 * 1024))
        kind = decide(data.get("tool_name"), data.get("tool_input") or {})
    except Deny as e:
        print(str(e), file=sys.stderr)
        return 2
    except Exception as e:  # 確かめに失敗したら断る
        print("確かめに失敗: %s" % type(e).__name__, file=sys.stderr)
        return 2
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                             "permissionDecisionReason": kind}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
