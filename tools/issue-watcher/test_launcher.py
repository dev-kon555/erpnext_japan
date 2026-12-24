"""起動の部品のテスト。Claude は起動しない。データはすべて架空。"""
import datetime as dt
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import launcher as L

T = dt.datetime(2026, 12, 24, 12, 0, 0, tzinfo=dt.timezone.utc)


def ago(**kw):
    return L.iso(T - dt.timedelta(**kw))


def test_rate_limits():
    assert L.rate_limited([], T) is None
    assert L.rate_limited([ago(minutes=10), ago(minutes=20)], T) is None
    assert L.rate_limited([ago(minutes=10), ago(minutes=20), ago(minutes=30)], T) == "hour"
    assert L.rate_limited([ago(minutes=70), ago(minutes=80), ago(minutes=90)], T) is None
    assert L.rate_limited([ago(hours=h + 2) for h in range(10)], T) == "day"
    assert L.rate_limited([ago(hours=25 + h) for h in range(10)], T) is None


def test_prompt_has_ids_not_body():
    p = L.build_prompt({"kind": "comment", "issue": 19, "id": 8020665107})
    assert "issues/comments/8020665107" in p and "gh issue comment 19 --body" in p
    assert "## 受領（自動起動・段階 1）" in p
    p2 = L.build_prompt({"kind": "issue", "issue": 50, "id": 1})
    assert "issues/50" in p2 and "指示:" in p2


def test_argv_is_restricted():
    a = L.build_argv("/opt/homebrew/bin/claude", "/x/settings.json", "p")
    for flag in ("--restricted", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in a
    assert a[a.index("--tools") + 1] == "Read,Grep,Glob,Bash"
    assert a[a.index("--permission-mode") + 1] == "dontAsk"
    assert a[a.index("--permission-prompts") + 1] == "none"
    assert a[a.index("--settings") + 1] == "/x/settings.json"
    assert "bypassPermissions" not in a and "--dangerously-skip-permissions" not in a


def test_env_is_minimal(monkeypatch, tmp_path):
    monkeypatch.setenv("GH_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    e = L.build_env(tmp_path, {"issue": 19}, tmp_path / "r", tmp_path / "h", "/g")
    assert e["WAKE_ISSUE"] == "19" and e["WAKE_REPO_DIR"].endswith("/r")
    assert "GH_TOKEN" not in e and "ANTHROPIC_API_KEY" not in e


def test_root_owned(tmp_path):
    f = tmp_path / "f"
    f.write_text("")
    assert L.root_owned(f) is False
    assert L.root_owned(tmp_path / "missing") is False


BASE = Path(L.__file__).parent / "wakeup-settings.json"


def test_build_settings_adds_only_origin_issue_comment():
    s = json.loads(L.build_settings(BASE, 19))
    comments = [x for x in s["permissions"]["allow"] if "issue comment" in x]
    assert comments == ["Bash(gh issue comment 19 --body:*)"]
    assert s["disableAllHooks"] is False
    assert s["hooks"] == json.loads(BASE.read_text())["hooks"]


def test_settings_file():
    s = json.loads(BASE.read_text())
    assert not any("issue comment" in x for x in s["permissions"]["allow"])  # 起動ごとに足す
    assert all(x.startswith(("Read(//Users/erpdev/erpnext_japan-auto/", "Bash(gh ")) for x in s["permissions"]["allow"])
    for d in ("Bash(gh api * -*)", "Bash(gh api *=*)", "Bash(gh issue comment * -R*)",
              "Bash(gh issue comment * --edit-last*)", "Read(~/.ssh/**)"):
        assert d in s["permissions"]["deny"]
    for d in ("Bash(gh * -R*)", "Bash(gh * --repo*)", "Bash(gh api *'*)", "Bash(gh * '-*)"):
        assert d in s["permissions"]["deny"]
    # 広すぎる拒否（正しい報告の本文まで断るもの）は置かない。
    # タブを含むルールは空白と同じに扱われ、gh のすべてのフラグに当たってしまう（実物で確かめた）。
    assert not any(x.startswith("Bash(* ") for x in s["permissions"]["deny"])
    assert not any("\t" in x for x in s["permissions"]["deny"])
    hook = s["hooks"]["PreToolUse"][0]
    assert hook["matcher"] == "*"
    assert str(L.INSTALL_DIR / "hook.py") in hook["hooks"][0]["command"]
    assert s["permissions"]["defaultMode"] == "dontAsk"
    assert not any(x.startswith(("Bash(*", "Bash(gh:", "Bash(gh *")) for x in s["permissions"]["allow"])


class FakeLauncherEnv:
    def __init__(self, tmp_path, monkeypatch, result):
        self.logs, self.saved = [], 0
        self.stop = tmp_path / "STOP"
        monkeypatch.setattr(L, "root_owned", lambda p: True)
        monkeypatch.setattr(L, "launch", lambda item, **kw: dict(result))
        monkeypatch.setattr(L, "build_settings", lambda base, issue: "{}")
        self.kw = dict(home=tmp_path, log_dir=tmp_path, stop_file=self.stop,
                       save_state=self.save, log=self.logs.append, owner_stopped=lambda s: False)

    def save(self, state):
        self.saved += 1


def item(i=1):
    return {"key": f"comment:{i}", "kind": "comment", "issue": 19, "id": i, "attempts": 0}


def test_process_one_success(tmp_path, monkeypatch):
    f = FakeLauncherEnv(tmp_path, monkeypatch, {"ok": True, "denied": 0})
    state = {"queue": [item(1), item(2)]}
    L.process_one(state, **f.kw)
    assert [x["key"] for x in state["queue"]] == ["comment:2"]  # 1 回に 1 件だけ
    assert len(state["launches"]) == 1 and f.saved >= 2


def test_process_one_retries_then_gives_up(tmp_path, monkeypatch):
    f = FakeLauncherEnv(tmp_path, monkeypatch, {"ok": False, "stopped_by": None, "denied": 0})
    state = {"queue": [item(1)]}
    L.process_one(state, **f.kw)
    assert state["queue"][0]["attempts"] == 1
    L.process_one(state, **f.kw)
    assert state["queue"] == []
    assert any(x["verdict"] == "give_up" for x in f.logs)


def test_process_one_respects_stop_and_limits(tmp_path, monkeypatch):
    f = FakeLauncherEnv(tmp_path, monkeypatch, {"ok": True, "denied": 0})
    f.stop.write_text("")
    state = {"queue": [item(1)]}
    L.process_one(state, **f.kw)
    assert len(state["queue"]) == 1  # STOP の間は起こさない
    f.stop.unlink()
    now = L.now()
    state["launches"] = [L.iso(now - dt.timedelta(minutes=m)) for m in (1, 2, 3)]
    L.process_one(state, **f.kw)
    assert len(state["queue"]) == 1 and f.logs[-1]["reason"] == "1 時間の起動の上限"
    state["launches"] = [L.iso(now - dt.timedelta(hours=h + 2)) for h in range(10)]
    L.process_one(state, **f.kw)
    assert f.stop.exists()


def test_process_one_self_stops_on_many_denials(tmp_path, monkeypatch):
    f = FakeLauncherEnv(tmp_path, monkeypatch, {"ok": True, "denied": L.DENY_STOP})
    L.process_one({"queue": [item(1)]}, **f.kw)
    assert f.stop.exists()


def test_process_one_refuses_without_root_owned_settings(tmp_path, monkeypatch):
    f = FakeLauncherEnv(tmp_path, monkeypatch, {"ok": True, "denied": 0})
    monkeypatch.setattr(L, "root_owned", lambda p: False)
    state = {"queue": [item(1)]}
    L.process_one(state, **f.kw)
    assert len(state["queue"]) == 1 and f.logs[-1]["verdict"] == "launch_refused"


def test_owner_stop_during_run_is_not_retried(tmp_path, monkeypatch):
    f = FakeLauncherEnv(tmp_path, monkeypatch, {"ok": False, "stopped_by": "オーナーの「## 停止」", "denied": 0})
    state = {"queue": [item(1)]}
    L.process_one(state, **f.kw)
    assert state["queue"] == [] and f.stop.exists()


def test_no_retry_after_report_was_posted(tmp_path, monkeypatch):
    f = FakeLauncherEnv(tmp_path, monkeypatch, {"ok": False, "stopped_by": "時間の上限", "denied": 0, "comments": 1})
    state = {"queue": [item(1)]}
    L.process_one(state, **f.kw)
    assert state["queue"] == []  # 報告を書いた後は再試行しない（二重の報告を防ぐ）


def test_kill_group_kills_children(tmp_path):
    """Claude の子プロセスも含めて終わらせる。"""
    pidfile = tmp_path / "child.pid"
    p = subprocess.Popen(["/bin/sh", "-c", f"sleep 300 & echo $! > {pidfile}; wait"], start_new_session=True)
    for _ in range(50):
        if pidfile.exists() and pidfile.read_text().strip():
            break
        time.sleep(0.1)
    child = int(pidfile.read_text())
    L.kill_group(p)
    assert p.poll() is not None
    time.sleep(0.2)
    try:
        os.kill(child, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    assert not alive


def test_sigterm_handler_raises():
    old = signal.signal(signal.SIGTERM, L._on_sigterm)
    try:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(0.5)
            raised = False
        except L.Terminated:
            raised = True
        assert raised
    finally:
        signal.signal(signal.SIGTERM, old)


def test_terminated_is_not_an_exception():
    assert not issubclass(L.Terminated, Exception)


def test_launch_sigterm_during_stop_check_kills_claude(tmp_path, monkeypatch):
    """停止の確認の通信中に SIGTERM が来ても、握りつぶさずに Claude のグループを終わらせる。"""
    import threading
    pidfile = tmp_path / "claude.pid"
    fake = tmp_path / "claude"
    fake.write_text(f"#!/bin/sh\necho $$ > {pidfile}\nexec sleep 300\n")
    fake.chmod(0o755)
    monkeypatch.setattr(L.shutil, "which", lambda name, path=None: str(fake) if name == "claude" else None)
    monkeypatch.setattr(L, "find_gitleaks", lambda home: "/usr/bin/true")
    monkeypatch.setattr(L, "prepare_repo", lambda d: d.mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(L, "STOP_CHECK_INTERVAL", 0)

    def slow_owner_stopped(since):
        threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGTERM)).start()
        time.sleep(3)  # 通信の最中を模す
        return False

    old = signal.getsignal(signal.SIGTERM)
    raised = False
    try:
        L.launch({"key": "comment:1", "kind": "comment", "issue": 19, "id": 1, "attempts": 0},
                 home=tmp_path, log_dir=tmp_path, settings="{}", stop_file=tmp_path / "STOP",
                 owner_stopped=slow_owner_stopped, log=lambda r: None)
    except L.Terminated:
        raised = True
    finally:
        signal.signal(signal.SIGTERM, old)
    assert raised
    pid = int(pidfile.read_text())
    time.sleep(0.2)
    try:
        os.kill(pid, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    assert not alive
