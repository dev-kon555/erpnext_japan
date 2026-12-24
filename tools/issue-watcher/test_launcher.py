"""起動の部品のテスト。Claude は起動しない。データはすべて架空。"""
import datetime as dt
import json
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
    a = L.build_argv("/opt/homebrew/bin/claude", Path("/x/settings.json"), "p")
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


def test_settings_file():
    s = json.loads((Path(L.__file__).parent / "wakeup-settings.json").read_text())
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
