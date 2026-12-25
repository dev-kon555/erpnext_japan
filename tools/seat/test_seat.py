"""進行役・hook・仲介・後片付けの単体テスト（sudo も Claude も動かさない）。"""
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).parent


def load(name):
    spec = importlib.util.spec_from_file_location("t_" + name, HERE / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


seat = load("seat")
hook = load("seat_hook")
broker = load("broker")
cleanup = load("cleanup")

NOW = datetime(2027, 1, 10, 3, 0, 0, tzinfo=timezone.utc)
KEY = b"k" * 64
CHECKS = {"pytest-kpi": ["/x/python", "-m", "pytest", "-q", "tools/kpi"]}


def ticket(**over):
    t = {"unit": "21", "purpose": "KPI", "allowed_paths": ["tools/kpi/**"], "done_when": "合格", "checks": ["pytest-kpi"],
         "expires_at": "2027-01-10T09:00:00Z", "nonce": "n0nce0000000000000001", "approval": "self"}
    t.update(over)
    t["sig"] = seat.sign(t, KEY)
    t["id"] = "T20270110030000-abcdef"
    t["submitted_at"] = "2027-01-10T03:00:00Z"
    return t


def raw_of(t):
    return json.dumps(t, ensure_ascii=False, indent=1, sort_keys=True).encode()


def verify(t, used=None, raw=None, accepted=None, key=KEY):
    raw = raw or raw_of(t)
    accepted = {hashlib.sha256(raw).hexdigest()} if accepted is None else accepted
    return seat.verify_ticket(raw, "T20270110030000-abcdef", key, accepted, used or {"nonces": []}, CHECKS, NOW)


def unsigned(**over):
    t = ticket(**over)
    del t["sig"]
    return t


# ---------------------------------------------------------------- 印は任意（既定は無効。2026-12-25 うみ）

def test_no_key_accepts_unsigned_ticket():
    assert verify(unsigned(), key=None)["unit"] == "21"


def test_no_key_does_not_check_sig_value():
    t = ticket()
    t["sig"] = "0" * 64
    assert verify(t, key=None)["unit"] == "21"


@pytest.mark.parametrize("bad", ["", "XYZ", "0" * 63, "A" * 64, 5, None])
def test_no_key_still_checks_sig_form(bad):
    t = unsigned()
    t["sig"] = bad  # null も含め、項目があれば形を確かめる（省くときは項目ごと省く）
    with pytest.raises(seat.Refused, match="印の形"):
        verify(t, key=None)


def test_no_key_other_checks_still_apply():
    with pytest.raises(seat.Refused, match="期限切れ"):
        verify(unsigned(expires_at="2027-01-10T02:00:00Z"), key=None)
    with pytest.raises(seat.Refused, match="approval"):
        verify(unsigned(approval="owner"), key=None)
    with pytest.raises(seat.Refused, match="中継の記録"):
        verify(unsigned(), key=None, accepted=set())


def test_with_key_unsigned_is_refused():
    with pytest.raises(seat.Refused, match="印が合わない"):
        verify(unsigned())


def test_load_ticket_key_absent_is_none(tmp_path):
    assert seat.load_ticket_key(tmp_path / "ticket-key") is None


def test_load_ticket_key_rejects_non_root(tmp_path):
    f = tmp_path / "ticket-key"
    f.write_text("k" * 64)
    with pytest.raises(OSError):  # テストの利用者は root ではない
        seat.load_ticket_key(f)


def test_load_ticket_key_rejects_symlink(tmp_path):
    (tmp_path / "real").write_text("k" * 64)
    (tmp_path / "ticket-key").symlink_to(tmp_path / "real")
    with pytest.raises(OSError):
        seat.load_ticket_key(tmp_path / "ticket-key")


# ---------------------------------------------------------------- 印と伝票

def test_canonical_form_matches_design():
    t = {"b": 1, "a": "あ", "sig": "x", "id": "y", "submitted_at": "z"}
    assert seat.canonical(t) == b'{"a":"\\u3042","b":1}'


def test_verify_ok():
    assert verify(ticket())["unit"] == "21"


def test_sig_from_umi_side_matches():
    """うみの側の計算（設計 §4.1 の手順そのまま）と同じになる。"""
    import hmac
    t = ticket()
    body = {k: v for k, v in t.items() if k not in ("sig", "id", "submitted_at")}
    data = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    assert hmac.new(KEY, data, "sha256").hexdigest() == t["sig"]


@pytest.mark.parametrize("mutate,reason", [
    (lambda t: t.update(purpose="改ざん"), "印"),
    (lambda t: t.update(sig="0" * 64), "印"),
    (lambda t: t.pop("sig"), "印"),
    (lambda t: t.update(id="T20270110030000-000000"), "番号"),
])
def test_tampered(mutate, reason):
    t = ticket()
    mutate(t)
    with pytest.raises(seat.Refused, match=reason):
        verify(t)


def test_not_in_relay_log():
    with pytest.raises(seat.Refused, match="記録に無い"):
        verify(ticket(), accepted=set())


@pytest.mark.parametrize("over,reason", [
    ({"approval": "owner"}, "approval"),
    ({"expires_at": "2027-01-10T02:59:59Z"}, "期限切れ"),
    ({"expires_at": "2027-01-11T04:00:00Z"}, "24 時間"),
    ({"checks": ["rm-rf"]}, "検査"),
    ({"allowed_paths": ["**"]}, "allowed_paths"),
    ({"allowed_paths": ["tools/kpi/.git/hooks/x"]}, "allowed_paths"),
    ({"allowed_paths": ["README.md"]}, "allowed_paths"),
    ({"unit": "x"}, "unit"),
    ({"ref": True}, "ref"),
])
def test_ticket_rules(over, reason):
    with pytest.raises(seat.Refused, match=reason):
        verify(ticket(**over))


def test_nonce_reuse():
    t = ticket()
    with pytest.raises(seat.Refused, match="使い回し"):
        verify(t, used={"nonces": [seat.nonce_hash(t["nonce"])]})


def test_rate_limited():
    assert not seat.rate_limited(["2027-01-09T02:00:00Z"] * 6, NOW)
    assert seat.rate_limited(["2027-01-10T01:00:00Z"] * 6, NOW)


def test_read_spool_rules(tmp_path):
    f = tmp_path / "t.json"
    f.write_text("{}")
    assert seat.read_spool(f, os.getuid()) == b"{}"
    with pytest.raises(seat.Refused):
        seat.read_spool(f, os.getuid() + 1)
    os.link(f, tmp_path / "h.json")
    with pytest.raises(seat.Refused):
        seat.read_spool(f, os.getuid())
    os.symlink(tmp_path / "x", tmp_path / "l.json")
    with pytest.raises(OSError):
        seat.read_spool(tmp_path / "l.json", os.getuid())


def test_accepted_hashes(tmp_path):
    log = tmp_path / "relay.jsonl"
    log.write_text(json.dumps({"result": "accepted", "ticket_sha256": "ab"}) + "\n" +
                   json.dumps({"result": "refused", "ticket_sha256": "cd"}) + "\nbroken\n")
    assert seat.accepted_hashes(log, os.getuid()) == {"ab"}


# ---------------------------------------------------------------- 仲介の出力

def test_parse_broker_output_last_for_run():
    out = b'{"type":"x"}\n{"ok": true, "fake": 1}\n' + b'\n{"ok": false, "end": "stop"}\n'
    res, _ = seat.parse_broker_output(out)
    assert res == {"ok": False, "end": "stop"}


def test_parse_broker_output_first_for_collect():
    tar = b'abc\n{"ok": false, "fake": true}\nxyz'
    out = b'\n' + json.dumps({"ok": True, "tar_len": len(tar)}).encode() + b"\n" + tar
    res, data = seat.parse_broker_output(out, first=True)
    assert res["ok"] is True and data == tar
    res, _ = seat.parse_broker_output(out[:-2], first=True)
    assert res["ok"] is False


def test_count_denials():
    ev = {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True,
                                                    "content": "Permission to use Bash has been denied"}]}}
    assert seat.count_denials(json.dumps(ev).encode()) == 1
    assert seat.count_denials(b"not json") == 0


# ---------------------------------------------------------------- hook

@pytest.fixture
def hk(tmp_path, monkeypatch):
    work, out = tmp_path / "work", tmp_path / "out"
    (work / "tools/kpi").mkdir(parents=True)
    out.mkdir()
    checks = tmp_path / "checks.json"
    checks.write_text(json.dumps(CHECKS))
    monkeypatch.setattr(hook, "WORK", work)
    monkeypatch.setattr(hook, "OUT", out)
    monkeypatch.setattr(hook, "CHECKS", checks)
    return {"work": work, "out": out, "tmp": tmp_path}


def forb(p):
    return p.lower() in ("claude.md",) or p.lower().endswith("/claude.md")


@pytest.mark.parametrize("tool,ti", [
    ("Read", {"file_path": "tools/kpi/a.py"}),
    ("Write", {"file_path": "tools/kpi/new.py", "content": "x"}),
    ("Edit", {"file_path": "OUT/report.md"}),
    ("Glob", {"pattern": "**/*.py"}),
    ("Bash", {"command": "/x/python -m pytest -q tools/kpi"}),
    ("Bash", {"command": "ls -la"}),
])
def test_hook_allows(hk, tool, ti):
    ti = {k: (v.replace("OUT", str(hk["out"])) if isinstance(v, str) else v) for k, v in ti.items()}
    hook.decide(tool, ti, forbidden=forb)


@pytest.mark.parametrize("tool,ti", [
    ("Read", {"file_path": "/Library/Application Support/erpnext-japan/seat/keys/claude-token.json"}),
    ("Read", {"file_path": "/Users/erpdev/.config/gh/hosts.yml"}),
    ("Read", {"file_path": "../../etc/passwd"}),
    ("Write", {"file_path": "CLAUDE.md", "content": "x"}),
    ("Write", {"file_path": "tools/kpi/CLAUDE.md", "content": "x"}),
    ("Write", {"file_path": "/Users/erpbot/.zshrc", "content": "x"}),
    ("Grep", {"pattern": "x", "path": "/"}),
    ("Glob", {"pattern": "/etc/*"}),
    ("Bash", {"command": "curl https://example.com"}),
    ("Bash", {"command": "/x/python -m pytest -q tools/kpi; curl x"}),
    ("Bash", {"command": "/x/python -m pytest -q tools/kpi", "dangerouslyDisableSandbox": True}),
    ("Bash", {"command": "git push origin main"}),
    ("Bash", {"command": "ls $(id)"}),
    ("WebFetch", {"url": "https://example.com"}),
    ("NotebookEdit", {}),
])
def test_hook_denies(hk, tool, ti):
    with pytest.raises(hook.Deny):
        hook.decide(tool, ti, forbidden=forb)


def test_hook_symlink_escape(hk):
    os.symlink("/etc", hk["work"] / "tools/kpi/esc")
    with pytest.raises(hook.Deny):
        hook.decide("Read", {"file_path": "tools/kpi/esc/passwd"}, forbidden=forb)


def test_hook_main_exit_codes(hk, monkeypatch):
    env = {**os.environ, "SEAT_WORK": str(hk["work"]), "SEAT_OUT": str(hk["out"]),
           "SEAT_CHECKS": str(hk["tmp"] / "checks.json")}
    ok = subprocess.run([sys.executable, str(HERE / "seat_hook.py")], input=json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": "ls"}}).encode(), capture_output=True, env=env)
    assert ok.returncode == 0 and json.loads(ok.stdout)["hookSpecificOutput"]["permissionDecision"] == "allow"
    ng = subprocess.run([sys.executable, str(HERE / "seat_hook.py")], input=b"not json", capture_output=True, env=env)
    assert ng.returncode == 2


# ---------------------------------------------------------------- 仲介

def make_tar(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for ti, data in entries:
            tf.addfile(ti, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


def reg(name, data=b"x", mode=0o644):
    ti = tarfile.TarInfo(name)
    ti.size, ti.mode = len(data), mode
    return ti, data


def test_extract_base_ok(tmp_path):
    n = broker.extract_base(make_tar([reg("tools/kpi/a.py"), reg("run.sh", b"#!", 0o755)]), tmp_path / "w")
    assert n == 2 and (tmp_path / "w/tools/kpi/a.py").read_bytes() == b"x"
    assert os.stat(tmp_path / "w/run.sh").st_mode & 0o100


@pytest.mark.parametrize("bad", ["sym", "dotdot", "abs", "dotgit"])
def test_extract_base_refuses(tmp_path, bad):
    if bad == "sym":
        ti = tarfile.TarInfo("l")
        ti.type, ti.linkname = tarfile.SYMTYPE, "/etc"
        entries = [(ti, None)]
    else:
        entries = [reg({"dotdot": "a/../../x", "abs": "/tmp/x", "dotgit": "a/.git/config"}[bad])]
    with pytest.raises(broker.Refused):
        broker.extract_base(make_tar(entries), tmp_path / "w")


def test_collect_tar_skips_links(tmp_path):
    w = tmp_path / "w"
    (w / "tools/kpi").mkdir(parents=True)
    (w / "tools/kpi/a.py").write_text("x")
    os.symlink("/etc/hosts", w / "tools/kpi/link")
    (tmp_path / "secret").write_text("s")
    os.link(tmp_path / "secret", w / "tools/kpi/hard")
    os.symlink("/etc", w / "dirlink")
    data, skipped = broker.collect_tar(w)
    names = tarfile.open(fileobj=io.BytesIO(data)).getnames()
    assert names == ["tools/kpi/a.py"]
    assert set(skipped) == {"tools/kpi/link", "tools/kpi/hard", "dirlink"}


def test_read_request_limits():
    h, b = broker.read_request(io.BytesIO(b'{"cmd": "peek"}\nBODY'))
    assert h == {"cmd": "peek"} and b == b"BODY"
    with pytest.raises(broker.Refused):
        broker.read_request(io.BytesIO(b'{"cmd": "peek"}'))


def test_build_argv_and_env(monkeypatch):
    argv = broker.build_argv("claude", "{}", "p")
    assert "--restricted" in argv and argv[argv.index("--tools") + 1] == "Read,Grep,Glob,Edit,Write,Bash"
    assert "--add-dir" in argv and "--no-session-persistence" in argv and "--verbose" in argv
    env = broker.build_env({"ANTHROPIC_API_KEY": "k"})
    assert env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1" and env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"


def test_auth_env():
    tok = "A" * 43
    assert broker.auth_env({"base_url": "http://127.0.0.1:50123", "token": tok}) == \
        {"ANTHROPIC_BASE_URL": "http://127.0.0.1:50123", "ANTHROPIC_API_KEY": tok}
    for bad in (None, {"base_url": "https://api.anthropic.com", "token": tok},
                {"base_url": "http://127.0.0.1:50123", "token": "sk-ant-short"},
                {"base_url": "http://10.0.0.1:1", "token": tok}, {"kind": "api_key", "value": "sk-ant-x"}):
        with pytest.raises(broker.Refused):
            broker.auth_env(bad)


def test_deleted_tests_mark():
    sender = load("sender")
    entries = [{"status": "D", "path": "tests/tax/test_core.py"}, {"status": "M", "path": "tools/kpi/test_a.py"},
               {"status": "D", "path": "tools/kpi/x_test.py"}, {"status": "D", "path": "tools/kpi/a.py"}]
    assert sender.deleted_tests(entries) == ["tests/tax/test_core.py", "tools/kpi/x_test.py"]
    body = sender.pr_body("r", {"id": "T20270110030000-abcdef", "unit": "21"}, [], ["tests/tax/test_core.py"])
    assert body.startswith("**注意：テストのファイルを消した**")


def test_checks_use_root_ini_and_settings_allow_them():
    checks = json.loads((HERE / "checks.json").read_text())
    settings = json.loads((HERE / "seat-settings.json").read_text())
    for argv in checks.values():
        assert "-c" in argv and argv[argv.index("-c") + 1].endswith("/seat/pytest.ini") and "--rootdir" in argv
        assert "Bash(%s)" % " ".join(argv) in settings["permissions"]["allow"]
    assert "defaultMode" not in settings["permissions"]
    assert settings["sandbox"]["allowUnsandboxedCommands"] is False


def test_check_env_has_no_credentials(monkeypatch, tmp_path):
    seen = {}

    class FakePopen:
        def __init__(self, argv, **kw):
            seen["argv"], seen["env"] = argv, kw["env"]
            self.returncode, self.pid = 0, 1

        def poll(self):
            return 0

        def wait(self):
            return 0

    checks = tmp_path / "checks.json"
    checks.write_text(json.dumps(CHECKS))
    monkeypatch.setattr(broker, "CHECKS", checks)
    monkeypatch.setattr(broker, "HOME", tmp_path)
    monkeypatch.setattr(broker, "WORK", tmp_path)
    monkeypatch.setattr(broker, "ROOT_STOP", tmp_path / "STOP")
    monkeypatch.setattr(broker.subprocess, "Popen", FakePopen)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-leak")
    res = broker.cmd_check({"name": "pytest-kpi"}, b"")
    assert res["ok"] and seen["argv"][0] == "/usr/bin/sandbox-exec"
    prof = seen["argv"][2]
    assert "sk-ant-leak" not in json.dumps(seen["env"]) and "(deny network*)" in prof
    assert "/keys" in prof and "(deny mach-lookup)" in prof and '"/bin/launchctl"' in prof
    with pytest.raises(broker.Refused):
        broker.cmd_check({"name": "unknown"}, b"")


def test_sandbox_profile_really_blocks(tmp_path):
    """sandbox-exec の規則で、作業のフォルダの外への書き込みとネットワークが断られ、Python は動くこと（実機）。"""
    work, tmp = tmp_path / "w", tmp_path / "t"
    work.mkdir()
    tmp.mkdir()
    prof = broker.SANDBOX_PROFILE.format(work=work.resolve(), tmp=tmp.resolve(), install=tmp_path / "inst")
    code = ("import socket,sys,pathlib\n"
            "pathlib.Path('ok.txt').write_text('x')\n"
            "try:\n  open(sys.argv[1],'w'); print('WRITE-OUTSIDE')\nexcept OSError: pass\n"
            "try:\n  socket.create_connection(('127.0.0.1', 22), timeout=2); print('NET')\nexcept OSError: pass\n"
            "print('DONE')\n")
    r = subprocess.run(["/usr/bin/sandbox-exec", "-p", prof, "/usr/bin/python3", "-I", "-c", code,
                        str(tmp_path / "outside.txt")], cwd=str(work), capture_output=True, text=True, timeout=60)
    assert "DONE" in r.stdout, r.stderr
    assert "WRITE-OUTSIDE" not in r.stdout and "NET" not in r.stdout
    assert (work / "ok.txt").exists() and not (tmp_path / "outside.txt").exists()
    r2 = subprocess.run(["/usr/bin/sandbox-exec", "-p", prof, "/bin/launchctl", "list"], capture_output=True, timeout=30)
    assert r2.returncode != 0


def test_parse_broker_output_requires_nonce_shape():
    out = b'{"type":"x"}\n{"ok": true, "nonce": "fake"}\n' + b'\n{"ok": true, "end": "done", "nonce": "real"}\n'
    res, _ = seat.parse_broker_output(out)
    assert res["nonce"] == "real"


def test_count_denials_seat_marker_and_result():
    ev = {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True,
                                                    "content": "SEAT-DENY: 作業のフォルダの外"}]}}
    assert seat.count_denials(json.dumps(ev).encode()) == 1
    assert seat.count_denials(json.dumps({"type": "result", "permission_denials": [1, 2, 3]}).encode()) == 3


def test_load_used_broken_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(seat, "USED", tmp_path / "used.json")
    assert seat.load_used()["nonces"] == []
    (tmp_path / "used.json").write_text("{broken")
    with pytest.raises(ValueError):
        seat.load_used()
    (tmp_path / "used.json").write_text('{"nonces": []}')
    with pytest.raises(ValueError):
        seat.load_used()


def test_hook_denial_has_marker(hk, monkeypatch, capsys):
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps({"tool_name": "WebFetch", "tool_input": {}})))
    assert hook.main() == 2
    assert capsys.readouterr().err.startswith("SEAT-DENY:")


def test_stream_stops_on_stop_file(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "import time\nwhile True: print('x', flush=True); time.sleep(0.1)"],
                         stdout=subprocess.PIPE, start_new_session=True)
    stop = tmp_path / "STOP"
    stop.write_text("x")
    out = io.BytesIO()
    assert broker.stream(p, deadline=1e18, out=out, stop_file=stop) == "stop"
    assert p.returncode is not None


# ---------------------------------------------------------------- 後片付け（root ではないので、自分の uid で試す）

def test_sweep_removes_only_owned_and_not_through_links(tmp_path):
    shared = tmp_path / "shared"
    (shared / "sub").mkdir(parents=True)
    (shared / "mine.txt").write_text("x")
    (shared / "sub" / "deep.txt").write_text("x")
    target = tmp_path / "keep"
    target.mkdir()
    (target / "important").write_text("x")
    os.symlink(target, shared / "link")
    removed = cleanup.sweep([shared], os.getuid())
    assert not (shared / "mine.txt").exists() and not (shared / "sub").exists()
    assert (target / "important").exists()  # リンクの先は消さない
    assert cleanup.sweep([shared], os.getuid() + 12345) == []


def test_rebuild_home(tmp_path):
    home, tpl = tmp_path / "home", tmp_path / "tpl"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude/settings.json").write_text("{}")
    (home / ".zshrc").write_text("evil")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f").write_text("x")
    os.symlink(outside, home / "link")
    (tpl / ".config").mkdir(parents=True)
    cleanup.rebuild_home(home, os.getuid(), os.getgid(), tpl)
    assert sorted(p.name for p in home.iterdir()) == [".config"]
    assert (outside / "f").exists()
    os.symlink(home, tmp_path / "homelink")
    with pytest.raises(cleanup.Refused):
        cleanup.rebuild_home(tmp_path / "homelink", os.getuid(), os.getgid(), tpl)


def test_kill_all_loops_until_empty():
    calls = {"n": 0}
    killed = []

    def run(argv, **kw):
        calls["n"] += 1
        out = "111\n222\n" if calls["n"] < 3 else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    assert cleanup.kill_all(999, run=run, kill=lambda p, s: killed.append(p), sleep=lambda x: None) == 0
    assert killed == [111, 222, 111, 222]


def fake_broker_factory(script):
    def fake(header, body=b"", timeout=120, popen=False):
        code = script.replace("NONCE", header.get("nonce", ""))
        return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stdin=subprocess.PIPE)
    return fake


def test_stream_broker_ok_and_nonce(monkeypatch, tmp_path):
    monkeypatch.setattr(seat, "ERP_STOP", tmp_path / "STOP")
    monkeypatch.setattr(seat, "ROOT_STOP", tmp_path / "RSTOP")
    monkeypatch.setattr(seat, "cleanup", lambda mode: {"ok": True})
    monkeypatch.setattr(seat, "broker", fake_broker_factory(
        "import json\nprint(json.dumps({'type':'x'}))\nprint()\nprint(json.dumps({'ok': True, 'end': 'done', 'nonce': 'NONCE'}))"))
    res, end = seat.stream_broker({"cmd": "run"}, b"", 1e18)
    assert end == "done" and res["ok"]


@pytest.mark.parametrize("script,expect", [
    ("import json\nprint()\nprint(json.dumps({'ok': True, 'end': 'done', 'nonce': 'forged'}))", "broker:"),
    ("import json\nprint()\nprint(json.dumps({'ok': False, 'end': 'timeout', 'nonce': 'NONCE'}))", "broker:timeout"),
    ("import json\nprint()\nprint(json.dumps({'ok': False, 'end': 'disk', 'nonce': 'NONCE'}))", "broker:disk"),
    ("import sys\nsys.exit(1)", "broker:"),
])
def test_stream_broker_not_done(monkeypatch, tmp_path, script, expect):
    monkeypatch.setattr(seat, "ERP_STOP", tmp_path / "STOP")
    monkeypatch.setattr(seat, "ROOT_STOP", tmp_path / "RSTOP")
    monkeypatch.setattr(seat, "cleanup", lambda mode: {"ok": True})
    monkeypatch.setattr(seat, "broker", fake_broker_factory(script))
    res, end = seat.stream_broker({"cmd": "run"}, b"", 1e18)
    assert end.startswith(expect) and end != "done"


def test_stream_broker_stop(monkeypatch, tmp_path):
    (tmp_path / "STOP").write_text("x")
    monkeypatch.setattr(seat, "ERP_STOP", tmp_path / "STOP")
    monkeypatch.setattr(seat, "ROOT_STOP", tmp_path / "RSTOP")
    called = []
    monkeypatch.setattr(seat, "cleanup", lambda mode: called.append(mode) or {"ok": True})
    monkeypatch.setattr(seat, "broker", fake_broker_factory("import time\nwhile True:\n print('x', flush=True)\n time.sleep(0.2)"))
    _, end = seat.stream_broker({"cmd": "run"}, b"", 1e18)
    assert end == "stop" and "procs" in called


# ---------------------------------------------------------------- pf（設計 前提 6）

def _pf_conf():
    return (HERE / "pf-seat.conf").read_text(encoding="utf-8")


def test_pf_port_matches_keyproxy():
    port = json.loads((HERE / "keyproxy.json").read_text())["port"]
    rules = [l for l in _pf_conf().splitlines() if l and not l.startswith("#")]
    assert rules[0] == "pass out quick on lo0 inet proto tcp from any to 127.0.0.1 port %d user erpbot keep state" % port
    assert all(r.startswith("block return out quick inet") and r.endswith("user erpbot") for r in rules[1:])
    assert len(rules) == 3


@pytest.mark.skipif(not Path("/sbin/pfctl").exists(), reason="pfctl が無い")
def test_pf_guard_patterns_match_pfctl_output(tmp_path):
    """pfctl -n で読んだ規則の表示が、pf-guard.sh の確かめの正規表現に合う（root は要らない）。"""
    import re
    conf = tmp_path / "pf.conf"
    conf.write_text(_pf_conf().replace("user erpbot", "user nobody"))
    out = subprocess.run(["/sbin/pfctl", "-nvf", str(conf)], capture_output=True, text=True).stdout
    import pwd
    uid = str(pwd.getpwnam("nobody").pw_uid & 0xFFFFFFFF)
    lines = out.splitlines()
    assert any(re.match(r"^pass out quick on lo0 inet proto tcp from any to 127\.0\.0\.1 port = 47811 .*user = %s " % uid, l)
               for l in lines), out
    assert sum(bool(re.match(r"^block return out quick inet6? proto (tcp|udp) all user = %s( |$)" % uid, l)) for l in lines) >= 4, out


def test_pf_guard_script_checks():
    s = (HERE / "pf-guard.sh").read_text(encoding="utf-8")
    assert 'ANCHOR="com.apple/erpnext-japan-seat"' in s
    assert "set[[:space:]]+skip" in s and 'printf \'pf-guard: %s\\n\' "$1" > "$STOP"' in s
    assert subprocess.run(["/bin/sh", "-n", str(HERE / "pf-guard.sh")]).returncode == 0
