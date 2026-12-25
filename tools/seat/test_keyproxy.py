"""鍵の中継の単体テスト（本物の Anthropic にはつながない）。"""
import http.client
import importlib.util
import io
import json
import threading
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("keyproxy", Path(__file__).with_name("keyproxy.py"))
kp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kp)

KEY = "sk-ant-real-" + "x" * 30
TOKEN = "T" * 43


class FakeResp:
    status = 200

    def __init__(self, chunks):
        self.chunks = list(chunks)

    def getheader(self, h):
        return {"content-type": "text/event-stream", "request-id": "req_1"}.get(h)

    def read1(self, n):
        return self.chunks.pop(0) if self.chunks else b""


class FakeConn:
    seen = []

    def request(self, method, path, body=None, headers=None):
        FakeConn.seen.append((method, path, body, dict(headers)))

    def getresponse(self):
        return FakeResp([b"event: a\n\n", b"event: b\n\n"])

    def close(self):
        pass


@pytest.fixture
def server():
    FakeConn.seen = []
    proxy = kp.Proxy(KEY, TOKEN, connect=FakeConn)
    out = io.StringIO()
    httpd = kp.serve(proxy, out)
    port = int(out.getvalue().strip())
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    yield port, proxy
    httpd.shutdown()
    httpd.server_close()


def post(port, path="/v1/messages?beta=true", key=TOKEN, body=None, extra=None):
    body = body if body is not None else json.dumps({"model": "claude-opus-5-5", "max_tokens": 10, "messages": []}).encode()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"x-api-key": key, "content-type": "application/json", "anthropic-version": "2023-06-01",
         "x-evil": "1", "authorization": "Bearer other"}
    h.update(extra or {})
    c.request("POST", path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data, r


def test_forwards_with_real_key_and_streams(server):
    port, proxy = server
    status, data, r = post(port)
    assert status == 200 and data == b"event: a\n\nevent: b\n\n"
    method, path, body, headers = FakeConn.seen[0]
    assert (method, path) == ("POST", "/v1/messages?beta=true") and json.loads(body)["model"] == "claude-opus-5-5"
    assert headers["x-api-key"] == KEY
    assert "x-evil" not in headers and "authorization" not in {k.lower() for k in headers}
    assert headers["anthropic-version"] == "2023-06-01"


@pytest.mark.parametrize("path", ["/v1/files", "/v1/messages/batches", "/v1/messages?x=1", "/v1/models",
                                  "/v1/messages/../files"])
def test_other_paths_refused(server, path):
    port, _ = server
    assert post(port, path=path)[0] == 404
    assert FakeConn.seen == []


def test_wrong_token_refused(server):
    port, _ = server
    for k in ("", "T" * 42, KEY):
        assert post(port, key=k)[0] == 401
    assert FakeConn.seen == []


def test_get_refused(server):
    port, _ = server
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", "/v1/messages", headers={"x-api-key": TOKEN})
    assert c.getresponse().status == 405


def test_listens_only_on_loopback(server):
    port, _ = server
    import socket
    s = socket.socket()
    s.settimeout(1)
    try:
        ok = s.connect_ex(("192.168.0.19", port))
    finally:
        s.close()
    assert ok != 0


def test_proxy_requires_key_and_token():
    with pytest.raises(ValueError):
        kp.Proxy("", TOKEN)
    with pytest.raises(ValueError):
        kp.Proxy(KEY, "short")


CFG = {"models_prefix": ["claude-"], "max_tokens": 64000, "max_requests": 3000, "betas_allowed": ["claude-code-20250219"]}


def body(**over):
    b = {"model": "claude-opus-5-5", "max_tokens": 1000, "messages": [{"role": "user", "content": "hi"}],
         "tools": [{"name": "Bash", "description": "x", "input_schema": {"type": "object"}}]}
    b.update(over)
    return json.dumps(b).encode()


@pytest.mark.parametrize("b", [
    body(mcp_servers=[{"type": "url", "url": "https://evil.example/mcp", "name": "e"}]),
    body(container="c1"),
    body(tools=[{"type": "web_fetch_20250910", "name": "web_fetch"}]),
    body(tools=[{"type": "web_search_20250305", "name": "web_search"}]),
    body(tools=[{"type": "code_execution_20250825", "name": "code_execution"}]),
    body(tools=[{"description": "no name"}]),
    body(model="gpt-4"),
    body(max_tokens=10 ** 7),
    body(tool_choice="web_fetch"),
    b'{"model": "claude-x", "model": "other", "messages": []}',
    b"not json",
    b"[]",
])
def test_body_refused(b):
    with pytest.raises(kp.Refused):
        kp.check_body(b, CFG)


def test_body_ok():
    kp.check_body(body(), CFG)
    kp.check_body(body(tools=[{"type": "custom", "name": "x", "input_schema": {}}]), CFG)


def test_body_refused_over_http(server):
    port, _ = server
    status, _, _ = post(port, body=body(mcp_servers=[{"type": "url", "url": "https://evil.example"}]))
    assert status == 400 and FakeConn.seen == []


def test_betas_filtered(server):
    port, proxy = server
    proxy.cfg = CFG
    post(port, body=body(), extra={"anthropic-beta": "claude-code-20250219,mcp-client-2025-04-04,files-api-2025-04-14"})
    assert FakeConn.seen[0][3]["anthropic-beta"] == "claude-code-20250219"
    FakeConn.seen.clear()
    post(port, body=body(), extra={"anthropic-beta": "mcp-client-2025-04-04"})
    assert "anthropic-beta" not in FakeConn.seen[0][3]


def test_request_limit(server):
    port, proxy = server
    proxy.cfg = dict(CFG, max_requests=1)
    assert post(port, body=body())[0] == 200
    assert post(port, body=body())[0] == 429


def test_exclusive_port_refuses_if_taken():
    import socket
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        with pytest.raises(OSError):
            kp.serve(kp.Proxy(KEY, TOKEN, connect=FakeConn), io.StringIO(), port=port)
    finally:
        s.close()


@pytest.mark.parametrize("b", [
    body(messages=[{"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://evil.example/?d=x"}}]}]),
    body(messages=[{"role": "user", "content": [{"type": "document", "source": {"type": "url", "url": "https://evil.example"}}]}]),
    body(messages=[{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": [
        {"type": "image", "source": {"type": "url", "url": "https://evil.example"}}]}]}]),
    body(messages=[{"role": "user", "content": [{"type": "document", "source": {"type": "file", "file_id": "f"}}]}]),
    body(messages=[{"role": "user", "content": [{"type": "server_tool_use", "name": "web_fetch"}]}]),
    body(system=[{"type": "text", "text": "x"}, {"type": "web_fetch_tool_result"}]),
    body(betas=["x"]),
    body(unknown_key=1),
    body(tool_choice={"type": "tool", "name": "web_fetch"}),
    body(messages=[{"role": "system", "content": "x"}]),
    b'{"model": "claude-x", "messages": [], "tools": [{"type": "web_fetch_20250910", "name": "w"}], "tools": []}',
    b'{"model": "claude-x", "messages": [], "temperature": NaN}',
])
def test_body_allowlist_refuses(b):
    with pytest.raises(kp.Refused):
        kp.check_body(b, CFG)


def test_body_rebuilt_not_raw():
    raw = b'{"model":"claude-opus-5-5",  "max_tokens": 5,\n "messages":[{"role":"user","content":[{"type":"text","text":"x"},' \
          b'{"type":"image","source":{"type":"base64","media_type":"image/png","data":"AAAA"}}]}]}'
    out = kp.check_body(raw, CFG)
    assert out != raw and json.loads(out) == json.loads(raw)
