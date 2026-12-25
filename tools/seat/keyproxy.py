"""実装席の鍵の中継。設計：docs/design/direct-channel.md §5.3。

root の持ち物のプログラムで、進行役（erpdev）が run の間だけ、sudoers の固定の命令で erpkey として動かす。
本物の API キーは erpkey だけが読む（erpdev も erpbot も読まない。同じ利用者なら ps -E で親の環境を読めるため、
erpbot のプロセスには入れない）。

- 標準入力の 1 行の JSON で {"token": 1 回だけの合言葉} を受ける（引数・環境には出さない）。
- 127.0.0.1 の決まったポート（keyproxy.json）で、SO_REUSEADDR・SO_REUSEPORT なしに待ち受ける。
  取れなければ起動しない。最初の行にポートの番号を標準出力へ書く。
- 本文を確かめる：mcp_servers・container を断る、tools の中の type を持つもの（サーバ側の道具）を断る、
  model は一覧のもの、max_tokens の上限、1 回の起動の要求の数の上限。anthropic-beta は一覧の値だけを残す。
- root の STOP があれば断る。
- x-api-key が合言葉と合う要求だけを、本物のキーに付け替えて https://api.anthropic.com へ送る。
- 送るのは POST /v1/messages と POST /v1/messages/count_tokens だけ（問い合わせは beta=true だけ）。
- ヘッダは決まったものだけを通す。応答はストリームのまま返す。
"""
from __future__ import annotations

import hmac
import http.client
import json
import os
import re
import ssl
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

INSTALL = Path("/Library/Application Support/erpnext-japan/seat")
CONFIG = INSTALL / "keyproxy.json"
KEY_FILE = INSTALL / "keys" / "claude-token.json"   # root:erpkey 640（root:erpkey 750 のフォルダ）
ROOT_STOP = Path("/private/var/erpnext-japan/STOP")

UPSTREAM = "api.anthropic.com"
PATHS = {"/v1/messages", "/v1/messages/count_tokens"}
QUERY_OK = {"", "beta=true"}
PASS_HEADERS = ("anthropic-version", "anthropic-beta", "content-type", "accept")
RESP_HEADERS = ("content-type", "request-id", "retry-after", "anthropic-ratelimit-requests-remaining",
                "anthropic-ratelimit-tokens-remaining")
MAX_BODY = 32 * 1024 * 1024
TIMEOUT = 600
MAX_CONCURRENT = 4
TIME_LIMIT = 70 * 60  # 1 回の起動（60 分）＋余裕


class Refused(Exception):
    pass


def _no_dup(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError("重複したキー")
        d[k] = v
    return d


TOP_KEYS = {"model", "messages", "system", "max_tokens", "tools", "tool_choice", "stream", "metadata", "temperature",
            "top_p", "top_k", "stop_sequences", "thinking"}
BLOCK_TYPES = {"text", "image", "document", "tool_use", "tool_result", "thinking", "redacted_thinking"}
SOURCE_TYPES = {"base64", "text"}
MAX_DEPTH = 64


def _no_const(name):
    raise ValueError("NaN・Infinity は使えない")


def _check_blocks(content, depth: int = 0) -> None:
    """content（文字列か block の一覧）を、入れ子までたどって確かめる。"""
    if depth > MAX_DEPTH:
        raise Refused("入れ子が深すぎる")
    if isinstance(content, str):
        return
    if not isinstance(content, list):
        raise Refused("content の形が違う")
    for blk in content:
        if not isinstance(blk, dict) or blk.get("type") not in BLOCK_TYPES:
            raise Refused("使えない content block")
        src = blk.get("source")
        if src is not None:
            if not isinstance(src, dict) or src.get("type") not in SOURCE_TYPES:
                raise Refused("source は base64 か text だけ（URL・file は使えない）")
            if src.get("type") == "text" and not isinstance(src.get("data"), str):
                raise Refused("source の形が違う")
        if blk["type"] == "tool_result" and "content" in blk:
            _check_blocks(blk["content"], depth + 1)
        if blk["type"] == "document" and isinstance(src, dict) and isinstance(src.get("content"), list):
            _check_blocks(src["content"], depth + 1)


def check_body(body: bytes, cfg: dict) -> bytes:
    """本文を許すものを並べる形で確かめ、確かめた値を JSON にし直して返す（受けたバイト列は送らない）。"""
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_no_dup, parse_constant=_no_const)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Refused("本文が JSON として読めない")
    if not isinstance(data, dict):
        raise Refused("本文の形が違う")
    extra = set(data) - set(cfg.get("top_keys", TOP_KEYS))
    if extra:
        raise Refused("使えない項目: %s" % ", ".join(sorted(extra))[:200])
    model = data.get("model")
    if not isinstance(model, str) or not any(model.startswith(p) for p in cfg["models_prefix"]):
        raise Refused("一覧に無いモデル")
    mt = data.get("max_tokens")
    if mt is not None and (not isinstance(mt, int) or isinstance(mt, bool) or mt > cfg["max_tokens"]):
        raise Refused("max_tokens が上限を超える")
    _check_blocks(data["system"] if "system" in data else "")
    msgs = data.get("messages", [])
    if not isinstance(msgs, list):
        raise Refused("messages の形が違う")
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant") or "content" not in m:
            raise Refused("message の形が違う")
        _check_blocks(m["content"])
    tools = data.get("tools", [])
    if not isinstance(tools, list):
        raise Refused("tools の形が違う")
    names = set()
    for t in tools:
        if not isinstance(t, dict) or t.get("type", "custom") != "custom" or not isinstance(t.get("name"), str):
            raise Refused("サーバ側の道具は使えない")
        names.add(t["name"])
    tc = data.get("tool_choice")
    if tc is not None:
        if not isinstance(tc, dict) or tc.get("type") not in ("auto", "any", "tool", "none"):
            raise Refused("tool_choice の形が違う")
        if tc.get("type") == "tool" and tc.get("name") not in names:
            raise Refused("tool_choice の name が tools に無い")
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def filter_betas(value: str, allowed) -> str:
    return ",".join(v.strip() for v in value.split(",") if v.strip() in allowed)


class Proxy:
    def __init__(self, key: str, token: str, connect=None, cfg=None):
        if not key or not token or len(token) < 32:
            raise ValueError("キーか合言葉が無い")
        self.key, self.token = key, token
        self.cfg = cfg or {"models_prefix": ["claude-"], "max_tokens": 64000, "max_requests": 3000, "betas_allowed": []}
        self.requests = 0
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
            if ROOT_STOP.exists():
                return self.refuse(503)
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
            if proxy.requests >= proxy.cfg["max_requests"]:
                return self.refuse(429)
            if not proxy.slots.acquire(blocking=False):
                return self.refuse(429)
            try:
                body = self.rfile.read(length)
                try:
                    body = check_body(body, proxy.cfg)  # 確かめた値を JSON にし直したものを送る
                except Refused:
                    return self.refuse(400)
                proxy.requests += 1
                headers = {h: self.headers[h] for h in PASS_HEADERS if self.headers.get(h)}
                if "anthropic-beta" in headers:
                    betas = filter_betas(headers["anthropic-beta"], proxy.cfg["betas_allowed"])
                    if betas:
                        headers["anthropic-beta"] = betas
                    else:
                        del headers["anthropic-beta"]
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


class ExclusiveServer(ThreadingHTTPServer):
    allow_reuse_address = False  # SO_REUSEADDR を付けない（ほかの利用者が先に取っていたら bind が失敗する）
    daemon_threads = True


def serve(proxy: Proxy, out=sys.stdout, port: int = 0) -> ThreadingHTTPServer:
    httpd = ExclusiveServer(("127.0.0.1", port), make_handler(proxy))
    out.write("%d\n" % httpd.server_address[1])
    out.flush()
    return httpd


def main() -> int:
    import pwd
    try:
        if pwd.getpwuid(os.getuid()).pw_name != "erpkey":
            raise ValueError("erpkey として動かす")
        token = json.loads(sys.stdin.readline(4096)).get("token", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
            raise ValueError("合言葉の形が違う")
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        key = json.loads(KEY_FILE.read_text(encoding="utf-8")).get("value", "")
        proxy = Proxy(key, token, cfg=cfg)
        del key
        httpd = serve(proxy, port=int(cfg["port"]))
    except (ValueError, AttributeError, KeyError, OSError):
        print("0", flush=True)
        return 1

    def stop_on_eof():  # 進行役が標準入力を閉じたら（進行役が終わったら）終わる
        while sys.stdin.read(4096):
            pass
        httpd.shutdown()

    def stop_on_time():
        httpd.shutdown()

    threading.Thread(target=stop_on_eof, daemon=True).start()
    timer = threading.Timer(TIME_LIMIT, stop_on_time)
    timer.daemon = True
    timer.start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
