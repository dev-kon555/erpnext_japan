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


def post(port, path="/v1/messages?beta=true", key=TOKEN, body=b'{"x":1}', extra=None):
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
    assert (method, path, body) == ("POST", "/v1/messages?beta=true", b'{"x":1}')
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
