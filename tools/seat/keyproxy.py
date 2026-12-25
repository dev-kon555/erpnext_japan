"""実装席の鍵の中継。設計：docs/design/direct-channel.md §5.3。

root の持ち物のプログラムで、進行役（erpdev）が run の間だけ子のプロセスとして動かす。
本物の API キーは erpbot のどのプロセスにも入れない（同じ利用者なら ps -E で親の環境を読めるため）。

- 標準入力の 1 行の JSON で {"key": 本物のキー, "token": 1 回だけの合言葉} を受ける（引数・環境には出さない）。
- 127.0.0.1 のでたらめなポートで待ち受け、最初の行にポートの番号を標準出力へ書く。
- x-api-key が合言葉と合う要求だけを、本物のキーに付け替えて https://api.anthropic.com へ送る。
- 送るのは POST /v1/messages と POST /v1/messages/count_tokens だけ（問い合わせは beta=true だけ）。
- ヘッダは決まったものだけを通す。応答はストリームのまま返す。
"""
from __future__ import annotations

import hmac
import http.client
import json
import re
import ssl
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = "api.anthropic.com"
PATHS = {"/v1/messages", "/v1/messages/count_tokens"}
QUERY_OK = {"", "beta=true"}
PASS_HEADERS = ("anthropic-version", "anthropic-beta", "content-type", "accept")
RESP_HEADERS = ("content-type", "request-id", "retry-after", "anthropic-ratelimit-requests-remaining",
                "anthropic-ratelimit-tokens-remaining")
MAX_BODY = 32 * 1024 * 1024
TIMEOUT = 600
MAX_CONCURRENT = 4


class Proxy:
    def __init__(self, key: str, token: str, connect=None):
        if not key or not token or len(token) < 32:
            raise ValueError("キーか合言葉が無い")
        self.key, self.token = key, token
        self.connect = connect or (lambda: http.client.HTTPSConnection(
            UPSTREAM, 443, timeout=TIMEOUT, context=ssl.create_default_context()))
        self.slots = threading.BoundedSemaphore(MAX_CONCURRENT)
        self.count = {"ok": 0, "refused": 0}


def make_handler(proxy: Proxy):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"  # 応答の後に接続を閉じる（長さが分からないストリームも返せる）
        server_version = "seat-keyproxy"
        sys_version = ""
        timeout = TIMEOUT

        def log_message(self, *a):  # ヘッダ（合言葉）を書き残さない
            pass

        def refuse(self, status: int) -> None:
            proxy.count["refused"] += 1
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            path, _, query = self.path.partition("?")
            if path not in PATHS or query not in QUERY_OK:
                return self.refuse(404)
            given = self.headers.get("x-api-key", "")
            if not hmac.compare_digest(given.encode(), proxy.token.encode()):
                return self.refuse(401)
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self.refuse(411)
            if not 0 < length <= MAX_BODY:
                return self.refuse(413)
            if not proxy.slots.acquire(blocking=False):
                return self.refuse(429)
            try:
                body = self.rfile.read(length)
                headers = {h: self.headers[h] for h in PASS_HEADERS if self.headers.get(h)}
                headers["x-api-key"] = proxy.key
                headers["Content-Length"] = str(len(body))
                conn = proxy.connect()
                try:
                    conn.request("POST", self.path, body=body, headers=headers)
                    resp = conn.getresponse()
                    self.send_response(resp.status)
                    for h in RESP_HEADERS:
                        v = resp.getheader(h)
                        if v:
                            self.send_header(h, v)
                    self.end_headers()
                    while True:
                        chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    proxy.count["ok"] += 1
                finally:
                    conn.close()
            except (OSError, http.client.HTTPException):
                try:
                    self.refuse(502)
                except OSError:
                    pass
            finally:
                proxy.slots.release()

        def do_GET(self):
            self.refuse(405)

        do_PUT = do_DELETE = do_PATCH = do_GET

    return Handler


def serve(proxy: Proxy, out=sys.stdout) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(proxy))
    httpd.daemon_threads = True
    out.write("%d\n" % httpd.server_address[1])
    out.flush()
    return httpd


def main() -> int:
    line = sys.stdin.readline(4096)
    try:
        cfg = json.loads(line)
        proxy = Proxy(cfg.get("key", ""), cfg.get("token", ""))
    except (ValueError, AttributeError):
        print("0", flush=True)
        return 1
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", proxy.token):
        print("0", flush=True)
        return 1
    httpd = serve(proxy)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
