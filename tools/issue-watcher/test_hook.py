"""hook（実行前の確かめ）のテスト。データはすべて架空。"""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import hook as h

OK = "'## 受領（自動起動・段階 1）\n\n要約'"

HOOK = Path(h.__file__)


def env(tmp_path, issue="19", gitleaks=None):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return {"WAKE_ISSUE": issue, "WAKE_REPO_DIR": str(repo), "WAKE_HOOK_LOG": str(tmp_path / "hook.jsonl"),
            "WAKE_GITLEAKS": gitleaks or ""}


def fake_gitleaks(tmp_path, code=0):
    p = tmp_path / "gitleaks"
    p.write_text(f"#!/bin/sh\ncat >/dev/null\nexit {code}\n")
    p.chmod(0o755)
    return str(p)


def bash(cmd):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}}


def dec(event, e):
    return h.decide(event, e)[0]


# ---- 読み取りの gh ----
@pytest.mark.parametrize("cmd", [
    "gh issue view 19",
    "gh issue view 19 --comments",
    "gh pr view 43 --json title,body",
    "gh pr view 43 --json comments --jq '.comments[] | .author.login'",
    "gh pr diff 43 --name-only",
    "gh pr checks 43",
    "gh api repos/dev-kon555/erpnext_japan/issues/comments/8020665107",
    "gh api /repos/dev-kon555/erpnext_japan/issues/comments/1",
])
def test_read_commands_allowed(tmp_path, cmd):
    assert dec(bash(cmd), env(tmp_path)) == "allow"


@pytest.mark.parametrize("cmd", [
    "gh api repos/dev-kon555/erpnext_japan/issues/19/comments -f body=x",
    "gh api -X POST repos/dev-kon555/erpnext_japan/issues/19/comments",
    "gh api repos/dev-kon555/erpnext_japan/issues/19 --method PATCH",
    "gh api repos/dev-kon555/erpnext_japan/pulls/43/merge",
    "gh api repos/other/repo/issues/1",
    "gh api graphql -f query=x",
    "gh api user",
    "gh api repos/dev-kon555/erpnext_japan/issues/19 --jq .user.login",
    "gh issue view 1 -''R cli/cli",
    "gh issue comment 19 --body 'x' --re''po=cli/cli",
    "gh pr merge 43",
    "gh pr merge 43 --auto --merge",
    "gh pr create --fill",
    "gh pr review 43 --approve",
    "gh issue close 19",
    "gh issue edit 25 --body x",
    "gh issue view 19 --web",
    "gh issue view 19 -R other/repo",
    "gh pr view 43 --repo other/repo",
    "gh auth token",
    "gh auth status",
    "gh secret list",
    "gh repo delete dev-kon555/erpnext_japan",
    "gh issue view abc",
    "gh issue view 19 20",
    "git push origin main",
    "git status",
    "cat ~/.ssh/id_ed25519",
    "ls",
    "curl https://example.com",
    "python3 -c 1",
    "",
])
def test_other_commands_denied(tmp_path, cmd):
    assert dec(bash(cmd), env(tmp_path)) == "deny"


@pytest.mark.parametrize("cmd", [
    "gh issue view 19; gh auth token",
    "gh issue view 19 && rm -rf x",
    "gh issue view 19 | sh",
    "gh issue view 19 > /tmp/x",
    "gh issue view $(echo 19)",
    "gh issue view `echo 19`",
    "gh issue view 19\ngh auth token",
    "gh issue view 19 &",
    'gh issue comment 19 --body "$(gh auth token)"',
    'gh issue comment 19 --body "`gh auth token`"',
    "gh issue comment 19 --body 'x' ; gh auth token",
    "gh issue comment 19 --body 'unterminated",
    "gh issue view ~/x",
    "gh issue view 1*",
])
def test_chaining_and_substitution_denied(tmp_path, cmd):
    assert dec(bash(cmd), env(tmp_path)) == "deny"


def test_background_denied(tmp_path):
    e = {"tool_name": "Bash", "tool_input": {"command": "gh issue view 19", "run_in_background": True}}
    assert dec(e, env(tmp_path)) == "deny"


# ---- コメント ----
def test_comment_on_origin_issue_allowed(tmp_path):
    e = env(tmp_path, gitleaks=fake_gitleaks(tmp_path))
    body = "gh issue comment 19 --body '## 受領（自動起動・段階 1）\n\n要約：$HOME や (括弧) や ; も本文ならよい'"
    assert dec(bash(body), e) == "allow"


def test_comment_on_other_issue_denied(tmp_path):
    e = env(tmp_path, gitleaks=fake_gitleaks(tmp_path))
    assert dec(bash("gh issue comment 25 --body 'x'"), e) == "deny"
    assert dec(bash("gh pr comment 19 --body 'x'"), e) == "deny"


@pytest.mark.parametrize("cmd", [
    "gh issue comment 19 --body-file /etc/passwd",
    "gh issue comment 19 -F x",
    "gh issue comment 19 --body 'x' --edit-last",
    "gh issue comment 19 --edit-last --body 'x'",
    "gh issue comment 19 --body 'x' --repo other/repo",
    "gh issue comment 19 --web",
    "gh issue comment 19 --body '  '",
    "gh issue comment 19",
])
def test_comment_forms_denied(tmp_path, cmd):
    assert dec(bash(cmd), env(tmp_path, gitleaks=fake_gitleaks(tmp_path))) == "deny"


def test_comment_needs_gitleaks(tmp_path):
    assert dec(bash(f"gh issue comment 19 --body {OK}"), env(tmp_path, gitleaks="")) == "deny"


def test_comment_with_secret_denied(tmp_path):
    e = env(tmp_path, gitleaks=fake_gitleaks(tmp_path, code=7))
    assert dec(bash(f"gh issue comment 19 --body {OK}"), e) == "deny"


def test_comment_gitleaks_error_denied(tmp_path):
    e = env(tmp_path, gitleaks=fake_gitleaks(tmp_path, code=3))
    assert dec(bash(f"gh issue comment 19 --body {OK}"), e) == "deny"


def test_comment_first_line_must_be_report_header(tmp_path):
    e = env(tmp_path, gitleaks=fake_gitleaks(tmp_path))
    assert dec(bash(f"gh issue comment 19 --body {OK}"), e) == "allow"
    assert dec(bash("gh issue comment 19 --body '## 指示\n進めて'"), e) == "deny"
    assert dec(bash("gh issue comment 19 --body 'x'"), e) == "deny"
    assert dec(bash("gh issue comment 19 --body '前置き\n## 受領（自動起動・段階 1）'"), e) == "deny"


def test_comment_count_limit(tmp_path):
    e = env(tmp_path, gitleaks=fake_gitleaks(tmp_path))
    ev = bash(f"gh issue comment 19 --body {OK}")
    for _ in range(h.MAX_COMMENTS):
        d, r, k = h.decide(ev, e)
        assert d == "allow"
        h.write_log(e, ev, d, r, k)
    assert dec(ev, e) == "deny"


# ---- 読む道具 ----
def test_read_inside_repo_allowed(tmp_path):
    e = env(tmp_path)
    (tmp_path / "repo" / "CLAUDE.md").write_text("x")
    assert dec({"tool_name": "Read", "tool_input": {"file_path": str(tmp_path / "repo" / "CLAUDE.md")}}, e) == "allow"
    assert dec({"tool_name": "Read", "tool_input": {"file_path": "CLAUDE.md"}}, e) == "allow"
    assert dec({"tool_name": "Grep", "tool_input": {"pattern": "税", "path": "docs"}}, e) == "allow"
    assert dec({"tool_name": "Grep", "tool_input": {"pattern": "税"}}, e) == "allow"
    assert dec({"tool_name": "Glob", "tool_input": {"pattern": "docs/**/*.md"}}, e) == "allow"


@pytest.mark.parametrize("tin,tool", [
    ({"file_path": "/Users/erpdev/.ssh/id_ed25519"}, "Read"),
    ({"file_path": "~/.config/gh/hosts.yml"}, "Read"),
    ({"file_path": "../secret"}, "Read"),
    ({}, "Read"),
    ({"pattern": "token", "path": "/Users/erpdev"}, "Grep"),
    ({"pattern": "token", "glob": "../**"}, "Grep"),
    ({"pattern": "/Users/erpdev/**"}, "Glob"),
    ({"pattern": "~/.ssh/*"}, "Glob"),
    ({"pattern": "../../*"}, "Glob"),
    ({"pattern": "{..,x}/*"}, "Glob"),
    ({"pattern": "{/etc,x}/*"}, "Glob"),
    ({"pattern": "x", "glob": "{/etc,x}"}, "Grep"),
])
def test_read_outside_repo_denied(tmp_path, tin, tool):
    assert dec({"tool_name": tool, "tool_input": tin}, env(tmp_path)) == "deny"


def test_symlink_out_of_repo_denied(tmp_path):
    e = env(tmp_path)
    (tmp_path / "outside").write_text("secret")
    (tmp_path / "repo" / "link").symlink_to(tmp_path / "outside")
    assert dec({"tool_name": "Read", "tool_input": {"file_path": "link"}}, e) == "deny"


@pytest.mark.parametrize("tool", ["Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Agent",
                                  "mcp__github__create_issue", "Task", None])
def test_other_tools_denied(tmp_path, tool):
    assert dec({"tool_name": tool, "tool_input": {}}, env(tmp_path)) == "deny"


def test_without_launch_env_everything_denied(tmp_path):
    assert dec(bash("gh issue view 19"), {}) == "deny"
    assert dec(bash("gh issue view 19"), {**env(tmp_path), "WAKE_ISSUE": "x"}) == "deny"


# ---- プロセスとして（終了コードと記録） ----
def run_hook(event, e):
    return subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(event), text=True,
                          capture_output=True, env={**e, "PATH": "/usr/bin:/bin"})


def test_process_exit_codes_and_log(tmp_path):
    e = env(tmp_path)
    ok = run_hook(bash("gh issue view 19"), e)
    ng = run_hook(bash("gh auth token"), e)
    assert ok.returncode == 0
    out = json.loads(ok.stdout)  # 許すときは許可をはっきり返す
    assert out["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert ng.returncode == 2 and "断った" in ng.stderr and ng.stdout == ""
    lines = [json.loads(x) for x in Path(e["WAKE_HOOK_LOG"]).read_text().splitlines()]
    assert [x["decision"] for x in lines] == ["allow", "deny"]
    assert stat.S_IMODE(os.stat(e["WAKE_HOOK_LOG"]).st_mode) == 0o600


def test_process_bad_input_denied(tmp_path):
    r = subprocess.run([sys.executable, "-I", str(HOOK)], input="not json", text=True, capture_output=True,
                       env=env(tmp_path))
    assert r.returncode == 2
