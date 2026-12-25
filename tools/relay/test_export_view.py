"""写しの書き出しの単体テスト。"""
import importlib.util
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("export_view", Path(__file__).with_name("export_view.py"))
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

NOW = datetime(2027, 1, 10, 3, 0, 0, tzinfo=timezone.utc)
TID = "T20270110030000-abcdef"


@pytest.fixture
def env(tmp_path, monkeypatch):
    logs, base = tmp_path / "logs", tmp_path / "base"
    (base / "view").mkdir(parents=True)
    logs.mkdir()
    monkeypatch.setattr(ev, "LOG_DIR", logs)
    monkeypatch.setattr(ev, "BASE", base)
    monkeypatch.setattr(ev, "VIEW", base / "view")
    monkeypatch.setattr(ev, "ROOT_STOP", base / "STOP")
    monkeypatch.setattr(ev, "STATUS_MD", tmp_path / "status.md")
    monkeypatch.setattr(ev, "STAGE1_FILE", tmp_path / "ENABLE_STAGE1")
    (tmp_path / "status.md").write_text("# 進捗")
    (logs / "decisions.jsonl").write_text("".join(json.dumps({"verdict": "poll", "at": "t%d" % i}) + "\n"
                                                  for i in range(300)))
    (logs / "state.json").write_text(json.dumps({"queue": [1, 2]}))
    return {"logs": logs, "view": base / "view", "tmp": tmp_path, "base": base}


def status(env):
    return json.loads((env["view"] / "status.json").read_text())


def test_export_basic(env):
    ev.export(NOW)
    st = status(env)
    assert st == {"generated_at": "2027-01-10T03:00:00Z", "stop": False, "stage1_enabled": False, "queue": 2,
                  "last_poll": "t299", "status_md": "# 進捗", "relay_log": None}
    assert len((env["view"] / "decisions.tail").read_text().splitlines()) == 200
    assert oct((env["view"] / "status.json").stat().st_mode & 0o777) == "0o640"


@pytest.mark.parametrize("where", ["erpdev", "root"])
def test_export_stop(env, where):
    (env["logs"] / "STOP" if where == "erpdev" else env["base"] / "STOP").write_text("x")
    ev.export(NOW)
    assert status(env)["stop"] is True


def test_export_does_not_follow_links(env):
    os.symlink("/etc/hosts", env["tmp"] / "status-link.md")
    ev.STATUS_MD = env["tmp"] / "status-link.md"
    seat = env["logs"] / "seat"
    (seat / "states").mkdir(parents=True)
    (seat / "reports" / TID).mkdir(parents=True)
    (seat / "states" / (TID + ".json")).write_text('{"status": "動いている"}')
    os.symlink("/etc/hosts", seat / "reports" / TID / "report.md")
    (env["tmp"] / "q").write_text("secret")
    os.link(env["tmp"] / "q", seat / "reports" / TID / "question.md")
    (seat / "reports" / TID / "heartbeat.json").write_text('{"at": "x"}')
    (seat / "states" / "../evil.json").exists()
    ev.export(NOW)
    assert status(env)["status_md"] is None
    assert (env["view"] / "states" / (TID + ".json")).read_text() == '{"status": "動いている"}'
    r = env["view"] / "reports" / TID
    assert not (r / "report.md").exists() and not (r / "question.md").exists()
    assert (r / "heartbeat.json").read_text() == '{"at": "x"}'


def test_export_removes_stale(env):
    seat = env["logs"] / "seat"
    (seat / "states").mkdir(parents=True)
    (seat / "states" / (TID + ".json")).write_text("{}")
    ev.export(NOW)
    assert (env["view"] / "states" / (TID + ".json")).exists()
    (seat / "states" / (TID + ".json")).unlink()
    ev.export(NOW)
    assert not (env["view"] / "states" / (TID + ".json")).exists()


def test_stop_written_even_if_export_fails(env, monkeypatch):
    ev.export(NOW)
    (env["logs"] / "STOP").write_text("x")

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(ev, "mirror", boom)
    with pytest.raises(RuntimeError):
        ev.export(NOW)
    assert status(env)["stop"] is True


def test_failure_without_stop_fails_closed(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(ev, "mirror", boom)
    with pytest.raises(RuntimeError):
        ev.export(NOW)
    assert status(env)["stop"] is True


def test_tail_does_not_follow_symlink(env):
    (env["logs"] / "decisions.jsonl").unlink()
    os.symlink("/etc/hosts", env["logs"] / "decisions.jsonl")
    ev.export(NOW)
    assert (env["view"] / "decisions.tail").read_text() == ""


def test_relay_chain_head(env, tmp_path, monkeypatch):
    log = tmp_path / "relay.jsonl"
    log.write_text('{"a": 1}\n{"b": 2}\n')
    monkeypatch.setattr(ev, "RELAY_LOG", log)
    ev.export(NOW)
    import hashlib
    assert status(env)["relay_log"] == {"seq": 2, "head_sha256": hashlib.sha256(b'{"b": 2}').hexdigest()}
