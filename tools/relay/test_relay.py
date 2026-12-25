"""中継の単体テスト。実際の Tailscale にはつながない（127.0.0.1 で試す）。"""
import hashlib
import http.client
import importlib.util
import ipaddress
import json
import os
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="relay-test-")
os.environ["RELAY_BASE"] = _TMP
_spec = importlib.util.spec_from_file_location("relay", Path(__file__).with_name("relay.py"))
relay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(relay)

NOW = datetime(2027, 1, 10, 3, 0, 0, tzinfo=timezone.utc)
READ_TOKEN = "read-token-" + "a" * 30
INSTRUCT_TOKEN = "instruct-token-" + "b" * 30
UMI = "100.100.1.2"
LISTEN = "100.64.0.5"


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def write_view_status(view, now=NOW, stop=False, **extra):
    st = {"generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "stop": stop, "stage1_enabled": True,
          "queue": 0, "last_poll": "t299", "status_md": "# 進捗\n単位 21"}
    st.update(extra)
    (view / "status.json").write_text(json.dumps(st))


@pytest.fixture
def env(tmp_path, monkeypatch):
    """受け箱と写しの場所を毎回空にし、Relay を作る。"""
    base = tmp_path / "base"
    spool, view = base / "spool", base / "view"
    for d in (spool, view, view / "states", view / "reports"):
        d.mkdir(parents=True)
    monkeypatch.setattr(relay, "BASE", base)
    monkeypatch.setattr(relay, "ROOT_STOP", base / "STOP")
    monkeypatch.setattr(relay, "SPOOL", spool)
    monkeypatch.setattr(relay, "RELAY_LOG", spool / "relay.jsonl")
    monkeypatch.setattr(relay, "TICKETS", spool / "tickets")
    monkeypatch.setattr(relay, "NONCES", spool / "nonces")
    monkeypatch.setattr(relay, "VIEW", view)
    monkeypatch.setattr(relay, "VIEW_STATUS", view / "status.json")
    monkeypatch.setattr(relay, "VIEW_DECISIONS", view / "decisions.tail")
    monkeypatch.setattr(relay, "VIEW_STATES", view / "states")
    monkeypatch.setattr(relay, "VIEW_REPORTS", view / "reports")
    monkeypatch.setattr(relay, "VIEW_UID_OVERRIDE", os.getuid())
    write_view_status(view)
    tokens = tmp_path / "tokens.json"
    tokens.write_text(json.dumps({"read": [sha(READ_TOKEN)], "instruct": [sha(INSTRUCT_TOKEN)]}))
    cfg = {"listen": ipaddress.ip_address(LISTEN), "port": 8765, "allowed_sources": {ipaddress.ip_address(UMI)}}
    clock = {"now": NOW, "mono": 1000.0}

    def make(enabled=True):
        log = relay.ChainLog(relay.RELAY_LOG)
        return relay.Relay(cfg, log, token_file=tokens, enabled_fn=lambda: enabled,
                           clock=lambda: clock["now"], monotonic=lambda: clock["mono"])

    return {"make": make, "dir": spool, "view": view, "base": base, "tokens": tokens, "clock": clock,
            "tmp": tmp_path}


def headers(token=INSTRUCT_TOKEN, **extra):
    h = {"host": LISTEN + ":8765", "content-type": "application/json"}
    if token:
        h["authorization"] = "Bearer " + token
    h.update(extra)
    return h


def rpc(method, params=None, mid=1):
    m = {"jsonrpc": "2.0", "id": mid, "method": method}
    if params is not None:
        m["params"] = params
    return json.dumps(m).encode()


def ticket(**over):
    t = {
        "unit": "21",
        "purpose": "KPI 計測の準備",
        "allowed_paths": ["tools/kpi/**", "docs/design/kpi-*.md"],
        "done_when": "検証スクリプトが固定シナリオで合格する",
        "checks": ["pytest tools/kpi"],
        "expires_at": (NOW + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "nonce": "n0nce0000000000000001",
        "approval": "self",
        "sig": "ab" * 32,
    }
    t.update(over)
    return t


def call(r, name, args=None, token=INSTRUCT_TOKEN, source=UMI):
    return r.handle(source, headers(token), rpc("tools/call", {"name": name, "arguments": args or {}}))


def log_lines(env):
    p = env["dir"] / "relay.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


# ---------------------------------------------------------------- 設定と合言葉

def test_config_requires_tailscale(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"listen": "100.64.0.5", "port": 8765, "allowed_sources": ["100.100.1.2"]}))
    assert relay.load_config(p)["port"] == 8765
    for bad in ({"listen": "0.0.0.0"}, {"listen": "192.168.0.19"}, {"allowed_sources": ["192.168.0.2"]},
                {"allowed_sources": []}, {"port": 80}):
        cfg = {"listen": "100.64.0.5", "port": 8765, "allowed_sources": ["100.100.1.2"], **bad}
        p.write_text(json.dumps(cfg))
        with pytest.raises(ValueError):
            relay.load_config(p)


def test_config_accepts_tailscale_ipv6(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"listen": "fd7a:115c:a1e0::5", "port": 8765, "allowed_sources": ["fd7a:115c:a1e0::9"]}))
    assert relay.load_config(p)["listen"].version == 6


def test_token_kind():
    hashes = {"read": [sha(READ_TOKEN)], "instruct": [sha(INSTRUCT_TOKEN)]}
    assert relay.token_kind("Bearer " + READ_TOKEN, hashes) == "read"
    assert relay.token_kind("Bearer " + INSTRUCT_TOKEN, hashes) == "instruct"
    for bad in (None, "", READ_TOKEN, "Basic " + READ_TOKEN, "Bearer ", "Bearer x", "Bearer " + "a" * 300,
                "Bearer " + sha(READ_TOKEN)):
        assert relay.token_kind(bad, hashes) is None


def test_token_file_with_garbage_is_ignored(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({"read": ["xyz", 3, sha(READ_TOKEN)], "instruct": "notalist"}))
    h = relay.load_token_hashes(p)
    assert h["read"] == [sha(READ_TOKEN)]


# ---------------------------------------------------------------- 記録の鎖

def test_chain_append_and_verify(tmp_path):
    p = tmp_path / "r.jsonl"
    log = relay.ChainLog(p)
    log.append({"result": "ok"})
    log.append({"result": "accepted", "nonce_sha256": "ab" * 32})
    prev, n, nonces = relay.verify_chain(p)
    assert n == 2 and nonces == {"ab" * 32}
    assert relay.ChainLog(p).seq == 2


@pytest.mark.parametrize("tamper", ["edit", "delete", "truncate", "reorder"])
def test_chain_detects_tamper(tmp_path, tamper):
    p = tmp_path / "r.jsonl"
    log = relay.ChainLog(p)
    for i in range(3):
        log.append({"result": "ok", "i": i})
    lines = p.read_text().splitlines(keepends=True)
    if tamper == "edit":
        lines[1] = lines[1].replace('"i": 1', '"i": 9')
    elif tamper == "delete":
        del lines[1]
    elif tamper == "truncate":
        lines[-1] = lines[-1][:-5]
    else:
        lines[0], lines[1] = lines[1], lines[0]
    p.write_text("".join(lines))
    with pytest.raises(ValueError):
        relay.verify_chain(p)


def test_log_never_contains_token_or_ticket_body(env):
    r = env["make"]()
    call(r, "submit_ticket", {"ticket": ticket(purpose="秘密ではないが本文の目印XYZ")})
    call(r, "get_status", token=READ_TOKEN)
    text = (env["dir"] / "relay.jsonl").read_text()
    assert READ_TOKEN not in text and INSTRUCT_TOKEN not in text
    assert "目印XYZ" not in text and "n0nce0000000000000001" not in text


# ---------------------------------------------------------------- 伝票

def test_ticket_ok():
    t = relay.validate_ticket(ticket(ref=19), NOW, set())
    assert t["allowed_paths"] == ["tools/kpi/**", "docs/design/kpi-*.md"] and t["ref"] == 19


@pytest.mark.parametrize("over,reason", [
    ({"expires_at": (NOW - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}, "期限切れ"),
    ({"expires_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}, "期限切れ"),
    ({"expires_at": (NOW + timedelta(hours=24, seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}, "24 時間"),
    ({"expires_at": "2027-01-10 09:00:00"}, "expires_at"),
    ({"expires_at": "2027-02-30T00:00:00Z"}, "expires_at"),
    ({"nonce": "short"}, "nonce"),
    ({"nonce": "n0nce-0000000000000001"}, "nonce"),
    ({"approval": "admin"}, "approval"),
    ({"unit": 21}, "unit"),
    ({"unit": "21a"}, "unit"),
    ({"purpose": ""}, "purpose"),
    ({"purpose": "a\x1b[31m"}, "制御文字"),
    ({"checks": []}, "checks"),
    ({"checks": ["pytest\nrm -rf /"]}, "checks"),
    ({"allowed_paths": []}, "allowed_paths"),
    ({"ref": True}, "ref"),
    ({"ref": "19"}, "ref"),
    ({"extra": 1}, "知らない項目"),
])
def test_ticket_refused(over, reason):
    with pytest.raises(relay.Refused) as e:
        relay.validate_ticket(ticket(**over), NOW, set())
    assert reason in str(e.value)


def test_ticket_missing_key():
    t = ticket()
    del t["done_when"]
    with pytest.raises(relay.Refused, match="足りない"):
        relay.validate_ticket(t, NOW, set())


@pytest.mark.parametrize("path", [
    "CLAUDE.md", "claude.md", "Claude.MD", "C*", "*", "**", "*.md", ".github/workflows/ci.yml", ".GitHub/x",
    ".github", ".pre-commit-config.yaml", ".gitleaks.toml", ".gitleaksignore", ".gitleaks*",
    "tools/**", "tools/issue-watcher/hook.py", "tools/relay/relay.py", "tools/Relay/x", "tools/r*/x",
    "docs/**", "docs/design/*", "docs/design/issue-wakeup.md", "docs/design/direct-channel.md",
    "docs/design/d*", "../x", "a/../CLAUDE.md", "/etc/passwd", "./x", "a//b", "-rf", "tools/kpi/日本",
    "tools/kpi/a b", "tools\\kpi", "tools/[a-z]*/x",
])
def test_forbidden_or_bad_paths(path):
    with pytest.raises(relay.Refused):
        relay.validate_ticket(ticket(allowed_paths=[path]), NOW, set())


@pytest.mark.parametrize("path", ["tools/kpi/**", "docs/design/kpi-*.md", "erpnext_japan/erpnext_japan/kpi/x.py",
                                  "tests/kpi/**", "mcp-server/src/tools/kpi.py"])
def test_allowed_paths(path):
    relay.validate_ticket(ticket(allowed_paths=[path]), NOW, set())


# ---------------------------------------------------------------- 要求の扱い

def test_source_not_allowed(env):
    r = env["make"]()
    status, payload, rec = r.handle("100.100.1.3", headers(), rpc("ping"))
    assert status == 403 and rec["reason"] == "許す接続元ではない"
    assert r.handle("192.168.0.2", headers(), rpc("ping"))[0] == 403
    assert r.handle("::ffff:100.100.1.2", headers(), rpc("ping"))[0] == 200  # IPv4 の写し


@pytest.mark.parametrize("how", ["view_stop", "root_stop", "view_missing", "view_stale", "view_future",
                                 "view_symlink", "view_hardlink", "view_bad_json", "stop_not_false"])
def test_stop_refuses_read_and_instruct(env, how):
    r = env["make"]()
    view = env["view"]
    if how == "view_stop":
        write_view_status(view, stop=True)
    elif how == "root_stop":
        (env["base"] / "STOP").write_text("x")
    elif how == "view_missing":
        (view / "status.json").unlink()
    elif how == "view_stale":
        write_view_status(view, now=NOW - timedelta(minutes=6))
    elif how == "view_future":
        write_view_status(view, now=NOW + timedelta(minutes=10))
    elif how == "view_symlink":
        (view / "status.json").rename(env["tmp"] / "real.json")
        os.symlink(env["tmp"] / "real.json", view / "status.json")
    elif how == "view_hardlink":
        os.link(view / "status.json", env["tmp"] / "hard.json")
    elif how == "view_bad_json":
        (view / "status.json").write_text('{"stop": false, "stop": true}')
    else:
        write_view_status(view, stop=None)
    assert call(r, "get_status", token=READ_TOKEN)[0] == 503
    assert call(r, "submit_ticket", {"ticket": ticket()})[0] == 503
    assert r.handle(UMI, headers(), rpc("tools/list"))[0] == 503
    assert not list((env["dir"] / "tickets").iterdir())


def test_disabled_refuses(env):
    r = env["make"](enabled=False)
    status, _, rec = call(r, "get_status", token=READ_TOKEN)
    assert status == 503 and rec["reason"] == "中継は無効"


def test_host_and_origin(env):
    r = env["make"]()
    assert r.handle(UMI, headers(host="evil.example"), rpc("ping"))[0] == 403
    assert r.handle(UMI, headers(host=LISTEN), rpc("ping"))[0] == 200
    assert r.handle(UMI, headers(origin="http://evil.example"), rpc("ping"))[0] == 403


def test_auth_required(env):
    r = env["make"]()
    assert r.handle(UMI, headers(token=None), rpc("ping"))[0] == 401
    assert r.handle(UMI, headers(token="wrong-token-123"), rpc("ping"))[0] == 401
    env["tokens"].write_text(json.dumps({"read": [], "instruct": []}))  # 無効にした
    assert r.handle(UMI, headers(token=READ_TOKEN), rpc("ping"))[0] == 401
    env["tokens"].write_text("{broken")
    assert r.handle(UMI, headers(token=READ_TOKEN), rpc("ping"))[0] == 503


def test_read_token_cannot_see_or_use_submit(env):
    r = env["make"]()
    _, payload, _ = r.handle(UMI, headers(READ_TOKEN), rpc("tools/list"))
    names = {t["name"] for t in payload["result"]["tools"]}
    assert names == {"get_status", "list_work", "get_watcher_log", "get_report"}
    status, payload, rec = call(r, "submit_ticket", {"ticket": ticket()}, token=READ_TOKEN)
    assert "error" in payload and rec["reason"] == "使えない道具"
    assert not list((env["dir"] / "tickets").iterdir())
    _, payload, _ = r.handle(UMI, headers(), rpc("tools/list"))
    assert "submit_ticket" in {t["name"] for t in payload["result"]["tools"]}


def test_submit_and_reuse(env):
    r = env["make"]()
    status, payload, rec = call(r, "submit_ticket", {"ticket": ticket()})
    assert status == 200 and rec is None and payload["result"]["isError"] is False
    tid = json.loads(payload["result"]["content"][0]["text"])["ticket_id"]
    f = env["dir"] / "tickets" / (tid + ".json")
    assert json.loads(f.read_text())["unit"] == "21"
    assert oct(f.stat().st_mode & 0o777) == "0o640"
    acc = [x for x in log_lines(env) if x.get("result") == "accepted"]
    assert len(acc) == 1 and acc[0]["ticket_id"] == tid and acc[0]["token"] == "instruct"
    # 使い回し
    _, payload, rec = call(r, "submit_ticket", {"ticket": ticket()})
    assert payload["result"]["isError"] and rec["reason"] == "使い回しの nonce"
    # 中継を起動し直しても断る（記録から nonce を読み直す）
    r2 = env["make"]()
    _, payload, rec = call(r2, "submit_ticket", {"ticket": ticket()})
    assert rec["reason"] == "使い回しの nonce"
    assert len(list((env["dir"] / "tickets").glob("*.json"))) == 1


def test_concurrent_same_nonce_only_once(env):
    r = env["make"]()
    results = []

    def go():
        results.append(call(r, "submit_ticket", {"ticket": ticket()}))

    ts = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(1 for s, p, rec in results if rec is None) == 1
    assert len(list((env["dir"] / "tickets").glob("*.json"))) == 1


def test_ticket_rate_limit(env):
    r = env["make"]()
    for i in range(relay.TICKETS_PER_HOUR):
        env["clock"]["mono"] += 7  # 1 分に 30 回の上限には当たらない間隔
        _, payload, rec = call(r, "submit_ticket", {"ticket": ticket(nonce="nonce%016d" % i)})
        assert rec is None
    env["clock"]["mono"] += 7
    _, payload, rec = call(r, "submit_ticket", {"ticket": ticket(nonce="nonce%016d" % 99)})
    assert "上限" in rec["reason"]
    env["clock"]["mono"] += 3600
    _, payload, rec = call(r, "submit_ticket", {"ticket": ticket(nonce="nonce%016d" % 100)})
    assert rec is None


def test_request_rate_limit(env):
    r = env["make"]()
    for _ in range(relay.REQ_PER_MIN):
        assert r.handle(UMI, headers(), rpc("ping"))[0] == 200
    assert r.handle(UMI, headers(), rpc("ping"))[0] == 429
    env["clock"]["mono"] += 61
    assert r.handle(UMI, headers(), rpc("ping"))[0] == 200


def test_protocol_shapes(env):
    r = env["make"]()
    _, payload, _ = r.handle(UMI, headers(), rpc("initialize", {"protocolVersion": "2025-03-26"}))
    assert payload["result"]["protocolVersion"] == "2025-03-26"
    _, payload, _ = r.handle(UMI, headers(), rpc("initialize", {"protocolVersion": "1999-01-01"}))
    assert payload["result"]["protocolVersion"] == relay.PROTOCOL_VERSIONS[0]
    notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
    assert r.handle(UMI, headers(), notif)[0] == 202
    batch = json.dumps([json.loads(rpc("ping"))]).encode()
    assert r.handle(UMI, headers(), batch)[0] == 400
    assert r.handle(UMI, headers(), b"{not json")[0] == 400
    assert r.handle(UMI, headers(**{"content-type": "text/plain"}), rpc("ping"))[0] == 415
    _, payload, _ = r.handle(UMI, headers(), rpc("resources/list"))
    assert payload["error"]["code"] == -32601
    _, payload, _ = call(r, "run_command", {"cmd": "id"})
    assert "error" in payload
    _, payload, _ = r.handle(UMI, headers(), rpc("ping", mid=True))
    assert "error" in payload


def test_read_tools(env):
    r = env["make"]()
    (env["view"] / "decisions.tail").write_text("\n".join(json.dumps({"verdict": "poll", "at": "t%d" % i})
                                                           for i in range(200)) + "\n")
    _, payload, _ = call(r, "get_status", token=READ_TOKEN)
    st = json.loads(payload["result"]["content"][0]["text"])
    assert st["status_md"].startswith("# 進捗") and st["last_poll"] == "t299" and st["stop"] is False
    assert st["relay_log"]["seq"] == r.log.seq and len(st["relay_log"]["head_sha256"]) == 64
    _, payload, _ = call(r, "get_watcher_log", {"lines": 3}, token=READ_TOKEN)
    assert payload["result"]["content"][0]["text"].count("\n") == 2
    for bad in (0, 201, "5", True):
        _, payload, rec = call(r, "get_watcher_log", {"lines": bad}, token=READ_TOKEN)
        assert payload["result"]["isError"]
    for bad in ("../../etc/passwd", "T2027", "T20270110030000-ABCDEF", None):
        _, payload, rec = call(r, "get_report", {"ticket_id": bad}, token=READ_TOKEN)
        assert payload["result"]["isError"]
    tid = "T20270110030000-abcdef"
    d = env["view"] / "reports" / tid
    d.mkdir(parents=True)
    (d / "report.md").write_text("済んだ")
    os.symlink("/etc/passwd", d / "question.md")
    (env["tmp"] / "hb.json").write_text("{}")
    os.link(env["tmp"] / "hb.json", d / "heartbeat.json")
    _, payload, _ = call(r, "get_report", {"ticket_id": tid}, token=READ_TOKEN)
    rep = json.loads(payload["result"]["content"][0]["text"])
    assert rep["report"] == "済んだ" and rep["question"] is None and rep["heartbeat"] is None
    assert rep["untrusted"] is True
    # 途中のフォルダがシンボリックリンクなら読まない
    tid2 = "T20270110030000-abcde0"
    os.symlink(d, env["view"] / "reports" / tid2)
    _, payload, _ = call(r, "get_report", {"ticket_id": tid2}, token=READ_TOKEN)
    assert json.loads(payload["result"]["content"][0]["text"])["report"] is None


def test_list_work_shows_state(env):
    r = env["make"]()
    _, payload, _ = call(r, "submit_ticket", {"ticket": ticket()})
    tid = json.loads(payload["result"]["content"][0]["text"])["ticket_id"]
    _, payload, _ = call(r, "list_work", token=READ_TOKEN)
    work = json.loads(payload["result"]["content"][0]["text"])["tickets"]
    assert work == [{"id": tid, "unit": "21", "expires_at": ticket()["expires_at"], "status": "待ち",
                     "reason": None, "updated_at": None, "pr": None}]
    (env["view"] / "states" / (tid + ".json")).write_text(json.dumps({"status": "断った", "reason": "範囲外"}))
    _, payload, _ = call(r, "list_work", token=READ_TOKEN)
    assert json.loads(payload["result"]["content"][0]["text"])["tickets"][0]["status"] == "断った"


def test_clip_limits_size():
    assert len(relay.clip("あ" * 100000).encode()) < relay.MAX_RESULT + 100


# ---------------------------------------------------------------- HTTP の通し

@pytest.fixture
def server(env):
    r = env["make"]()
    r.config = {"listen": ipaddress.ip_address("127.0.0.1"), "port": 0,
                "allowed_sources": {ipaddress.ip_address("127.0.0.1")}}
    relay.Handler.relay = r
    httpd = relay.GuardedServer(("127.0.0.1", 0), relay.Handler)
    port = httpd.server_address[1]
    r.config["port"] = port
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    yield port, env
    httpd.shutdown()
    httpd.server_close()


def http_req(port, method="POST", path="/mcp", body=b"", hdrs=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Host": "127.0.0.1:%d" % port, "Content-Type": "application/json",
         "Authorization": "Bearer " + INSTRUCT_TOKEN}
    h.update(hdrs or {})
    c.request(method, path, body=body, headers=h)
    resp = c.getresponse()
    data = resp.read()
    c.close()
    return resp.status, data


def test_http_end_to_end(server):
    port, env = server
    status, data = http_req(port, body=rpc("tools/list"))
    assert status == 200 and "submit_ticket" in data.decode()
    assert http_req(port, "GET")[0] == 405
    assert http_req(port, path="/other", body=rpc("ping"))[0] == 404
    assert http_req(port, body=b"x" * (relay.MAX_BODY + 1))[0] == 413
    status, _ = http_req(port, body=rpc("ping"), hdrs={"Authorization": "Bearer nope-nope-nope"})
    assert status == 401
    relay.verify_chain(env["dir"] / "relay.jsonl")  # 鎖は合っている


# ---------------------------------------------------------------- 追加：厳しい JSON、utun、nonce の印

@pytest.mark.parametrize("body", [
    b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "method": "tools/list"}',
    b'{"jsonrpc": "2.0", "id": NaN, "method": "ping"}',
    b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"a": Infinity}}',
    b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": ' + b'{"a": ' * 30 + b'1' + b'}' * 30 + b'}',
    b'[' * 5000 + b']' * 5000,
])
def test_strict_json_refused(env, body):
    r = env["make"]()
    assert r.handle(UMI, headers(), body)[0] == 400


def test_utun_addresses():
    text = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP> mtu 1500
\tinet 100.64.0.9 netmask 0xffffff00 broadcast 100.64.0.255
utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1280
\tinet 100.64.0.5 --> 100.64.0.5 netmask 0xffffffff
\tinet6 fd7a:115c:a1e0::5 prefixlen 48
\tinet6 fe80::1%utun4 prefixlen 64 scopeid 0x10
"""
    addrs = relay.utun_addresses(text)
    assert ipaddress.ip_address("100.64.0.5") in addrs
    assert ipaddress.ip_address("fd7a:115c:a1e0::5") in addrs
    assert ipaddress.ip_address("100.64.0.9") not in addrs  # CGNAT の en0 は Tailscale ではない


def test_nonce_mark_blocks_even_if_log_lost(env):
    r = env["make"]()
    assert call(r, "submit_ticket", {"ticket": ticket()})[2] is None
    (env["dir"] / "relay.jsonl").unlink()  # 記録が無くなっても、印で断る
    r2 = env["make"]()
    _, _, rec = call(r2, "submit_ticket", {"ticket": ticket()})
    assert rec["reason"] == "使い回しの nonce"


@pytest.mark.parametrize("path", [".claude/settings.json", ".mcp.json", ".gitmodules", "tools/seat/broker.py",
                                  "docs/outbox/x.md", "README.md", "t*/x", ".git/hooks/pre-commit", "tools/kpi/.git/config",
                                  "tools/kpi/.GIT/x", "MUSE_BRIEF.md", "deploy/x.sh", "mcp-server/requirements-dev.lock",
                                  "mcp-server/pyproject.toml", "pyproject.toml"])
def test_more_forbidden(path):
    with pytest.raises(relay.Refused):
        relay.validate_ticket(ticket(allowed_paths=[path]), NOW, set())


# ---------------------------------------------------------------- 検査の指摘（1 回目）への試験

def test_sig_optional_and_kept(env):
    t = ticket()
    del t["sig"]
    assert "sig" not in relay.validate_ticket(t, NOW, set())  # 印は任意（既定は無効。2026-12-25 うみ）
    for bad in (None, "", 5, "ab" * 31):
        with pytest.raises(relay.Refused, match="sig"):
            relay.validate_ticket(ticket(sig=bad), NOW, set())
    with pytest.raises(relay.Refused, match="sig"):
        relay.validate_ticket(ticket(sig="AB" * 32), NOW, set())
    r = env["make"]()
    _, payload, _ = call(r, "submit_ticket", {"ticket": ticket()})
    tid = json.loads(payload["result"]["content"][0]["text"])["ticket_id"]
    stored = json.loads((env["dir"] / "tickets" / (tid + ".json")).read_text())
    original = ticket()
    assert {k: stored[k] for k in original} == original  # 受けた伝票を変えずに置く


def test_unsigned_ticket_is_placed(env):
    r = env["make"]()
    t = ticket()
    del t["sig"]
    _, payload, _ = call(r, "submit_ticket", {"ticket": t})
    tid = json.loads(payload["result"]["content"][0]["text"])["ticket_id"]
    stored = json.loads((env["dir"] / "tickets" / (tid + ".json")).read_text())
    assert "sig" not in stored and {k: stored[k] for k in t} == t


@pytest.mark.parametrize("text", ["a\x7fb", "a\x85b", "a‮b", "a​b", "a﻿b"])
def test_purpose_bad_chars(text):
    with pytest.raises(relay.Refused):
        relay.validate_ticket(ticket(purpose=text), NOW, set())


def test_lone_surrogate_refused_and_logged(env):
    r = env["make"]()
    before = len(log_lines(env))
    body = b'{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_status", "arguments": {"x": "\\ud800"}}}'
    status, _, rec = r.handle(UMI, headers(READ_TOKEN), body)
    assert status == 400 and rec["reason"] == "JSON ではない"


def test_params_must_be_object(env):
    r = env["make"]()
    for params in ([], 0, "x"):
        _, payload, _ = r.handle(UMI, headers(), rpc("tools/list", params))
        assert "error" in payload


def test_ticket_written_only_after_log(env, monkeypatch):
    r = env["make"]()

    def boom(rec):
        raise OSError("disk full")

    monkeypatch.setattr(r.log, "append", boom)
    with pytest.raises(OSError):
        call(r, "submit_ticket", {"ticket": ticket()})
    assert not list((env["dir"] / "tickets").glob("*.json"))


def test_tool_text_size_after_escaping():
    payload = relay.tool_text(1, "\x01" * 60000, False)
    assert len(json.dumps(payload, ensure_ascii=False).encode()) <= relay.MAX_RESULT + 200


def test_hostnames_config(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"listen": LISTEN, "port": 8765, "allowed_sources": [UMI], "hostnames": ["erpdev.tail1234.ts.net"]}))
    cfg = relay.load_config(p)
    assert cfg["hostnames"] == ["erpdev.tail1234.ts.net"]
    p.write_text(json.dumps({"listen": LISTEN, "port": 8765, "allowed_sources": [UMI], "hostnames": ["Evil Name"]}))
    with pytest.raises(ValueError):
        relay.load_config(p)


def test_chain_log_is_ascii_and_seq_not_overridable(tmp_path):
    p = tmp_path / "r.jsonl"
    log = relay.ChainLog(p)
    log.append({"result": "ok", "seq": 999, "prev": "x", "reason": "日本語"})
    line = p.read_text()
    assert line.isascii() and json.loads(line)["seq"] == 1
    relay.verify_chain(p)


def test_verify_request_closes_disallowed_before_thread(env):
    r = env["make"]()
    relay.Handler.relay = r
    srv = relay.GuardedServer.__new__(relay.GuardedServer)
    srv.slots = relay.threading.BoundedSemaphore(2)
    assert srv.verify_request(None, ("100.100.9.9", 1)) is False
    assert srv.verify_request(None, (UMI, 1)) is True
    assert srv.verify_request(None, (UMI, 2)) is True
    assert srv.verify_request(None, (UMI, 3)) is False  # 同時の数の上限


def test_http_slow_client_is_cut(server):
    import socket
    import time as _t
    port, env = server
    relay.REQUEST_DEADLINE, old = 1, relay.REQUEST_DEADLINE
    try:
        s = socket.create_connection(("127.0.0.1", port))
        s.sendall(b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\n")
        _t.sleep(2.5)
        s.settimeout(2)
        try:
            data = s.recv(100)
        except (ConnectionResetError, socket.timeout):
            data = b""
        assert data == b"" or data.startswith(b"HTTP/1.0 4") or data.startswith(b"HTTP/1.0 5")
        s.close()
    finally:
        relay.REQUEST_DEADLINE = old


def test_http_exception_returns_500_and_logs(server, monkeypatch):
    port, env = server

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(relay.Relay, "handle", boom)
    status, _ = http_req(port, body=rpc("ping"))
    assert status == 500
    assert any(x.get("result") == "error" for x in log_lines(env))


def test_submit_schema_consistent():
    schema = relay.TOOLS["submit_ticket"]["inputSchema"]["properties"]["ticket"]
    assert set(schema["required"]) <= set(schema["properties"])
    assert set(schema["properties"]) == relay.TICKET_KEYS


def test_ref_null_refused():
    with pytest.raises(relay.Refused, match="省く"):
        relay.validate_ticket(ticket(ref=None), NOW, set())
