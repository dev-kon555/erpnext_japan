"""実装席の進行役。設計：docs/design/direct-channel.md §4、§5.2。

erpdev のユーザで 1 分ごとに動く（LaunchAgent）。プログラムは root の持ち物。

1. 受け箱（中継の spool）の伝票を読む。持ち主が erprelay の普通のファイルだけ。
2. 確かめる：中継の記録に ticket_sha256 があること、印（HMAC。任意で既定は無効。鍵のファイルがあるときだけ）、
   形、期限、使い回し（自分の記録）、
   approval は self だけ、検査の名前、2 つの STOP、root の持ち物の ENABLE_SEAT、回数の上限。
3. 送信係の複製で main を取り、基点を記録する。後片付け → prepare（main の tar）→ run。
4. 後片付け（プロセス）→ collect（tar を固定）→ 後片付け → prepare（集めた tar）→ check → 後片付け。
5. 集めた tar を送信係が確かめ、コミットを 1 つ作って auto/ のブランチへ送り、PR を作る。
状態と報告は ~/Library/Logs/erpnext-japan-wakeup/seat/ に書く（写しの書き出しが中継へ渡す）。
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import importlib.util
import json
import os
import pwd
import re
import select
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

EXPECTED_USER = "erpdev"
HERE = Path(__file__).resolve().parent
INSTALL = Path(os.environ.get("SEAT_INSTALL", "/Library/Application Support/erpnext-japan/seat"))
ENABLE = INSTALL / "ENABLE_SEAT"
KEY_FILE = INSTALL / "ticket-key"          # root:erpseat 640。任意（無ければ印を確かめない。2026-12-25 うみ）
KEYPROXY = INSTALL / "keyproxy.py"  # erpkey として動く。API キーは erpkey だけが読む
CHECKS = INSTALL / "checks.json"
GITLEAKS_CONFIG = INSTALL / "gitleaks.toml"
EMPTY_DIR = INSTALL / "empty"
PY = "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9"
BROKER = INSTALL / "broker.py"
CLEANUP = INSTALL / "cleanup.py"

HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
LOG_DIR = Path(os.environ.get("SEAT_LOG_DIR", HOME / "Library/Logs/erpnext-japan-wakeup"))
SEAT_DIR = LOG_DIR / "seat"
STATES = SEAT_DIR / "states"
REPORTS = SEAT_DIR / "reports"
USED = SEAT_DIR / "used.json"            # 使った nonce のハッシュ、処理した伝票、起動の日時
SEAT_LOG = SEAT_DIR / "seat.jsonl"
LOCK = SEAT_DIR / "seat.lock"
CLONE = Path(os.environ.get("SEAT_CLONE", HOME / "erpnext_japan-seat/clone"))
BASE = Path(os.environ.get("RELAY_BASE", "/private/var/erpnext-japan"))
ROOT_STOP = BASE / "STOP"
SPOOL_TICKETS = BASE / "spool" / "tickets"
RELAY_LOG = BASE / "spool" / "relay.jsonl"
ERP_STOP = LOG_DIR / "STOP"
RELAY_USER = "erprelay"

DAILY_LIMIT = 6
RUN_LIMIT = 60 * 60
CHECK_LIMIT = 16 * 60
DENY_STOP = 20
POLL = 10
PEEK_EVERY = 60
STALL = 10 * 60
HOME_LIMIT_KB = 1024 * 1024
TICKET_ID_RE = re.compile(r"T[0-9]{14}-[0-9a-f]{6}")
PATH_RE = re.compile(r"[A-Za-z0-9._/*-]{1,200}")


class Refused(Exception):
    pass


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def load_sender():
    spec = importlib.util.spec_from_file_location("seat_sender", HERE / "sender.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def root_owned(path: Path) -> bool:
    try:
        for p in [path, *path.parents]:
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode) or st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                return False
        return True
    except OSError:
        return False


def stopped() -> bool:
    return ERP_STOP.exists() or ROOT_STOP.exists()


# ---------------------------------------------------------------- 伝票の確かめ

def canonical(ticket: dict) -> bytes:
    """印の計算の形（設計 §4.1）：sig・id・submitted_at を除き、キーの順、区切りは , と :、ASCII。"""
    body = {k: v for k, v in ticket.items() if k not in ("sig", "id", "submitted_at")}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def sign(ticket: dict, key: bytes) -> str:
    return hmac.new(key, canonical(ticket), "sha256").hexdigest()


def load_ticket_key(path: Path = None):
    """伝票の印の鍵。無ければ None（印は任意で、既定は無効。設計 §4.1）。

    あるときは root の持ち物の普通のファイルで、グループと他人が書けないこと。空や形の違いは止める（OSError）。
    """
    path = KEY_FILE if path is None else path
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        raise OSError("伝票の印の鍵のファイルの形が違う: %s" % path)
    key = path.read_bytes().strip()
    if len(key) < 32:
        raise OSError("伝票の印の鍵が短い: %s" % path)
    return key


def nonce_hash(nonce: str) -> str:
    return hashlib.sha256(("nonce:" + nonce).encode("utf-8")).hexdigest()


def read_spool(path: Path, owner_uid: int, limit: int = 64 * 1024) -> bytes:
    """中継の持ち物の普通のファイルだけを読む（リンク、ハードリンク、ほかの持ち主は読まない）。"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != owner_uid or st.st_nlink != 1 or st.st_size > limit:
            raise Refused("受け箱のファイルの形が違う")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(limit)
    finally:
        os.close(fd)


def accepted_hashes(log_path: Path, owner_uid: int) -> set:
    """中継の記録で受け付けた伝票の SHA-256。記録に無い伝票は扱わない。"""
    out = set()
    try:
        data = read_spool(log_path, owner_uid, 64 * 1024 * 1024)
    except (OSError, Refused):
        return out
    for line in data.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("result") == "accepted" and isinstance(rec.get("ticket_sha256"), str):
            out.add(rec["ticket_sha256"])
    return out


def check_paths(paths) -> None:
    if not isinstance(paths, list) or not 1 <= len(paths) <= 20:
        raise Refused("allowed_paths は 1〜20 件")
    for p in paths:
        if not isinstance(p, str) or not PATH_RE.fullmatch(p):
            raise Refused("allowed_paths の形が違う")
        parts = p.split("/")
        if len(parts) < 2 or "*" in parts[0] or any(x in ("", ".", "..") or x.lower() == ".git" for x in parts):
            raise Refused("allowed_paths の形が違う: %s" % p)


def verify_ticket(raw: bytes, tid: str, key, accepted: set, used: dict, checks: dict, t: datetime) -> dict:
    if hashlib.sha256(raw).hexdigest() not in accepted:
        raise Refused("中継の記録に無い伝票")
    ticket = json.loads(raw.decode("utf-8"))
    if not isinstance(ticket, dict) or ticket.get("id") != tid:
        raise Refused("伝票の番号が合わない")
    sig = ticket.get("sig")
    if "sig" in ticket and (not isinstance(sig, str) or not re.fullmatch(r"[0-9a-f]{64}", sig)):
        raise Refused("印の形が違う")
    if key is not None:  # 鍵を置いたときだけ、印を必須にして確かめる
        if sig is None or not hmac.compare_digest(sign(ticket, key), sig):
            raise Refused("印が合わない")
    if ticket.get("approval") != "self":
        raise Refused("approval が self ではない（owner の伝票は当面扱わない）")
    try:
        exp = parse(ticket["expires_at"])
    except (KeyError, TypeError, ValueError):
        raise Refused("expires_at が読めない")
    if exp <= t:
        raise Refused("期限切れ")
    if exp > t + timedelta(hours=24, minutes=5):
        raise Refused("期限が 24 時間より先")
    if not isinstance(ticket.get("nonce"), str) or not re.fullmatch(r"[A-Za-z0-9]{16,64}", ticket["nonce"]):
        raise Refused("nonce の形が違う")
    if nonce_hash(ticket["nonce"]) in used.get("nonces", []):
        raise Refused("使い回しの nonce")
    for k, limit in (("purpose", 4000), ("done_when", 2000)):
        if not isinstance(ticket.get(k), str) or not ticket[k].strip() or len(ticket[k]) > limit:
            raise Refused("%s の形が違う" % k)
    if not re.fullmatch(r"[0-9]{1,6}", str(ticket.get("unit", ""))):
        raise Refused("unit の形が違う")
    check_paths(ticket.get("allowed_paths"))
    names = ticket.get("checks")
    if not isinstance(names, list) or not names or any(n not in checks for n in names):
        raise Refused("決まった検査の一覧に無い検査がある")
    ref = ticket.get("ref")
    if ref is not None and (not isinstance(ref, int) or isinstance(ref, bool) or ref <= 0):
        raise Refused("ref の形が違う")
    return ticket


def rate_limited(launches: list, t: datetime) -> bool:
    return sum(1 for x in launches if t - parse(x) < timedelta(days=1)) >= DAILY_LIMIT


# ---------------------------------------------------------------- 記録

def log(rec: dict) -> None:
    SEAT_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with SEAT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": iso(now()), **rec}, ensure_ascii=False) + "\n")


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def set_state(tid: str, status: str, reason: str | None = None, pr: int | None = None) -> None:
    write_json(STATES / (tid + ".json"), {"status": status, "reason": reason, "updated_at": iso(now()), "pr": pr})


def save_reports(tid: str, res: dict) -> None:
    """報告・心拍・質問を、形と大きさと秘密の形を確かめてから写す（写しは中継を通ってうみへ届く）。"""
    d = REPORTS / tid
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    sender = load_sender()
    for name in ("report.md", "heartbeat.json", "question.md"):
        v = res.get(name)
        if isinstance(v, str):
            v = v[:20000]
            try:
                sender.raw_secret_scan({name: v.encode("utf-8")})
                sender.text_secrets(v, sender_gitleaks(), GITLEAKS_CONFIG, EMPTY_DIR, SEAT_DIR)
            except Exception:
                v = "（秘密の形を含むか、確かめられないため写さない）"
            tmp = d / ("." + name + ".tmp")
            tmp.write_text(v[:20000], encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(d / name)


def load_used() -> dict:
    """使った nonce などの記録。無ければ空。壊れていたら止まる（空に戻すと伝票をもう一度扱ってしまう）。"""
    if not USED.exists():
        return {"nonces": [], "done": [], "launches": []}
    data = json.loads(USED.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in ("nonces", "done", "launches")):
        raise ValueError("used.json の形が違う")
    return data


# ---------------------------------------------------------------- 仲介と後片付け

def broker(header: dict, body: bytes = b"", timeout: int = 120, popen=False):
    cmd = ["/usr/bin/sudo", "-n", "-u", "erpbot", PY, "-I", str(BROKER)]
    data = json.dumps(header, ensure_ascii=False).encode("utf-8") + b"\n" + body
    if popen:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        p.stdin.write(data)
        p.stdin.close()
        return p
    r = subprocess.run(cmd, input=data, capture_output=True, timeout=timeout)
    return parse_broker_output(r.stdout, first=header.get("cmd") == "collect")


def parse_broker_output(out: bytes, first: bool = False) -> tuple[dict, bytes]:
    """仲介の出力：（流れた出力）\\n{"ok": ...}\\n（collect のときは tar）。

    collect は結果の行が最初にあり、後ろに tar が続く（tar の中の文字列に惑わされないよう最初を探す）。
    ほかは結果の行が最後にある（Claude の出力に惑わされないよう最後を探す）。
    """
    marker = b'\n{"ok": '
    idx = out.find(marker) if first else out.rfind(marker)
    if idx < 0:
        return {"ok": False, "error": "仲介の出力が読めない"}, b""
    rest = out[idx + 1:]
    nl = rest.find(b"\n")
    head, tail = (rest, b"") if nl < 0 else (rest[:nl], rest[nl + 1:])
    try:
        res = json.loads(head)
    except ValueError:
        return {"ok": False, "error": "仲介の結果が読めない"}, b""
    if res.get("tar_len") is not None:
        tail = tail[: res["tar_len"]]
        if len(tail) != res["tar_len"]:
            return {"ok": False, "error": "tar の長さが合わない"}, b""
    return res, tail


def cleanup(mode: str) -> dict:
    r = subprocess.run(["/usr/bin/sudo", "-n", PY, "-I", str(CLEANUP)], input=json.dumps({"mode": mode}).encode() + b"\n",
                       capture_output=True, timeout=600)
    try:
        res = json.loads(r.stdout.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        res = {"ok": False, "error": "後片付けの結果が読めない"}
    if not res.get("ok"):
        raise Refused("後片付けに失敗: %s" % res.get("error"))
    if mode == "full" and (res.get("home_kb") or 0) > HOME_LIMIT_KB:
        raise Refused("erpbot の home が大きすぎる")
    return res


def count_denials(line: bytes) -> int:
    """stream-json の 1 行から、断られた道具の呼び出しを数える（hook の印 SEAT-DENY と、最後の permission_denials）。"""
    try:
        ev = json.loads(line)
    except ValueError:
        return 0
    if not isinstance(ev, dict):
        return 0
    if ev.get("type") == "result" and isinstance(ev.get("permission_denials"), list):
        return len(ev["permission_denials"])
    n = 0
    msg = ev.get("message")
    for c in msg.get("content", []) if isinstance(msg, dict) and isinstance(msg.get("content"), list) else []:
        if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("is_error"):
            text = json.dumps(c.get("content"), ensure_ascii=False)
            if "SEAT-DENY" in text or "denied" in text or "Permission" in text:
                n += 1
    return n


def stream_broker(header: dict, body: bytes, deadline: float, clock=time.monotonic, on_line=None, on_tick=None):
    """仲介を流しながら、10 秒ごとに 2 つの STOP と時間を確かめる。

    終わったら最後の結果の行を読み、見出しで渡した乱数（nonce）と合うことを確かめる
    （Claude の出力に紛れた偽の結果の行を信じない）。(結果, 終わり方) を返す。
    """
    import secrets
    nonce = secrets.token_hex(16)
    p = broker({**header, "nonce": nonce}, body, popen=True)
    tail, buf, last_poll, reason = b"", b"", 0.0, None
    while True:
        r, _, _ = select.select([p.stdout], [], [], 1.0)
        if r:
            chunk = os.read(p.stdout.fileno(), 65536)
            if not chunk:
                break
            tail = (tail + chunk)[-65536:]
            buf += chunk
            *lines, buf = buf.split(b"\n")
            if on_line:
                for line in lines:
                    if on_line(line):
                        reason = "denials"
        t = clock()
        if t - last_poll >= POLL:
            last_poll = t
            if stopped():
                reason = "stop"
            elif t >= deadline:
                reason = "timeout"
            elif on_tick:
                reason = on_tick() or reason
        if reason:
            break
        if p.poll() is not None and not r:
            break
    if reason:
        cleanup("procs")
    try:
        p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        cleanup("procs")
    res, _ = parse_broker_output(tail)
    if res.get("nonce") != nonce:
        res = {"ok": False, "error": "仲介の結果の行が無いか、合わない"}
    return res, reason or ("done" if res.get("ok") and res.get("end", "done") == "done" else
                           "broker:%s" % (res.get("end") or res.get("error") or "failed"))


def run_claude(tid: str, ticket: dict, clock=time.monotonic) -> str:
    """仲介の run を流し、STOP・期限・断った数・心拍を確かめる。終わり方を返す。"""
    proxy, auth = start_keyproxy()
    try:
        return _run_claude(tid, ticket, auth, clock)
    finally:
        stop_keyproxy(proxy)


def start_keyproxy():
    """鍵の中継を erpkey として起こし、(プロセス, 仲介に渡す {base_url, token}) を返す。合言葉は標準入力で渡す。"""
    import secrets
    token = secrets.token_urlsafe(32)
    p = subprocess.Popen(["/usr/bin/sudo", "-n", "-u", "erpkey", PY, "-I", str(KEYPROXY)], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    p.stdin.write((json.dumps({"token": token}) + "\n").encode())
    p.stdin.flush()  # 標準入力は開けたままにする（閉じると鍵の中継が終わる）
    port = p.stdout.readline().decode().strip()
    if not port.isdigit() or port == "0":
        p.kill()
        raise Refused("鍵の中継を起こせない")
    return p, {"base_url": "http://127.0.0.1:%s" % port, "token": token}


def stop_keyproxy(proxy) -> None:
    """鍵の中継を終わらせる：標準入力を閉じる（EOF で鍵の中継が自分で終わる）。残れば sudo に信号を送る。"""
    try:
        proxy.stdin.close()
        proxy.wait(timeout=10)
        return
    except (subprocess.TimeoutExpired, OSError):
        pass
    try:
        proxy.terminate()
        proxy.wait(timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        proxy.kill()


def _run_claude(tid: str, ticket: dict, auth: dict, clock) -> str:
    """仲介の run を流す。進行役の側でも 60 分・期限・STOP・断った数を確かめる（仲介だけに頼らない）。"""
    exp = parse(ticket["expires_at"])
    state = {"denials": 0, "last_peek": clock()}

    def on_line(line):
        state["denials"] += count_denials(line)
        return state["denials"] >= DENY_STOP

    def on_tick():
        if now() >= exp:
            return "expired"
        if clock() - state["last_peek"] >= PEEK_EVERY:
            state["last_peek"] = clock()
            res, _ = broker({"cmd": "peek"}, timeout=60)
            if res.get("ok"):
                save_reports(tid, res)
                state_from_peek(tid, res)
        return None

    if stopped():
        return "stop"
    res, end = stream_broker({"cmd": "run", "auth": auth}, b"", clock() + RUN_LIMIT, clock, on_line, on_tick)
    log({"ticket": tid, "event": "run_end", "end": end, "denials": state["denials"]})
    return end


def state_from_peek(tid: str, res: dict) -> None:
    if res.get("question.md"):
        set_state(tid, "質問あり")
        return
    try:
        hb = json.loads(res.get("heartbeat.json") or "{}")
        at = parse(hb.get("at", ""))
        if (now() - at).total_seconds() > STALL:
            set_state(tid, "停滞")
            return
    except (ValueError, TypeError, AttributeError):
        pass
    set_state(tid, "動いている")


# ---------------------------------------------------------------- 1 件を扱う

def process_ticket(tid: str, ticket: dict, used: dict) -> None:
    sender = load_sender()
    set_state(tid, "動いている")
    base = sender.prepare_clone(CLONE)
    log({"ticket": tid, "event": "start", "base": base})
    cleanup("full")
    res, _ = broker({"cmd": "prepare", "ticket": ticket}, sender.base_tar(CLONE, base))
    if not res.get("ok"):
        raise Refused("prepare に失敗: %s" % res.get("error"))
    end = run_claude(tid, ticket)
    cleanup("procs")
    res, tar = broker({"cmd": "collect"}, timeout=300)
    if not res.get("ok"):
        raise Refused("collect に失敗: %s" % res.get("error"))
    save_reports(tid, res)
    tar_sha = hashlib.sha256(tar).hexdigest()
    log({"ticket": tid, "event": "collected", "tar_sha256": tar_sha, "skipped": res.get("skipped")})
    if end != "done":
        raise Refused("Claude が途中で終わった（%s）" % end)
    if res.get("skipped"):
        raise Refused("集められないファイルがある（リンク・大きすぎる・使えない名前）: %s" % ", ".join(res["skipped"][:10]))
    if res.get("question.md"):
        set_state(tid, "質問あり", "question.md を見てほしい")
        return
    # 集めた tar を新しい作業のフォルダに置いて検査する（送るのは集めた tar）
    cleanup("full")
    res2, _ = broker({"cmd": "prepare", "ticket": ticket}, tar)
    if not res2.get("ok"):
        raise Refused("検査の prepare に失敗: %s" % res2.get("error"))
    results = []
    for name in ticket["checks"]:
        if stopped():
            raise Refused("STOP")
        r, end = stream_broker({"cmd": "check", "name": name}, b"", time.monotonic() + CHECK_LIMIT)
        if end in ("stop", "timeout"):
            raise Refused("検査の途中で止めた（%s）" % end)
        results.append(r)
    cleanup("full")
    if hashlib.sha256(tar).hexdigest() != tar_sha:
        raise Refused("tar が変わった")
    info = {}
    sha, paths = sender.verify_and_build(CLONE, tar, base, ticket, sender_gitleaks(), GITLEAKS_CONFIG, EMPTY_DIR, info)
    removed = info.get("removed_tests") or []
    if stopped():
        raise Refused("STOP")
    branch = sender.branch_name(ticket)
    check_text = "\n".join("- %s：%s" % (r.get("name"), "合格" if r.get("ok") else "不合格（%s）" % r.get("returncode"))
                           for r in results)
    body = sender.pr_body((res.get("report.md") or "") + "\n\n### 検査（進行役が erpbot で実行）\n" + check_text, ticket, paths,
                          removed)
    sender.raw_secret_scan({"body": body.encode("utf-8")})
    sender.text_secrets(body, sender_gitleaks(), GITLEAKS_CONFIG, EMPTY_DIR, CLONE.parent)
    if stopped():
        raise Refused("STOP")
    sender.push(CLONE, sha, branch)
    if stopped():
        raise Refused("STOP")
    title = "作業単位 %s（実装席、伝票 %s）" % (ticket["unit"], tid)
    if removed:
        title = "【テストのファイルを消した】" + title
    url = sender.create_pr(branch, title, body)
    m = re.search(r"/pull/([0-9]+)", url)
    pr = int(m.group(1)) if m else None
    set_state(tid, "済んだ", None if all(r.get("ok") for r in results) else "検査に不合格がある", pr)
    log({"ticket": tid, "event": "pr", "pr": pr, "commit": sha})
    if ticket.get("ref") and not stopped():
        text = "伝票 %s の PR：#%s（自動マージなし、別の席の検査待ち）\n%s" % (tid, pr, check_text)
        sender.text_secrets(text, sender_gitleaks(), GITLEAKS_CONFIG, EMPTY_DIR, CLONE.parent)
        sender.comment(ticket["ref"], text)


def sender_gitleaks() -> str:
    for c in ("/opt/homebrew/bin/gitleaks", "/usr/local/bin/gitleaks", str(HOME / ".local/bin/gitleaks")):
        if Path(c).is_file():
            return c
    return ""


def main() -> int:
    if pwd.getpwuid(os.getuid()).pw_name != EXPECTED_USER:
        return 0
    if stopped() or not (ENABLE.exists() and root_owned(ENABLE)):
        return 0
    for p in (Path(__file__).resolve(), HERE / "sender.py", BROKER, CLEANUP, KEYPROXY, CHECKS, GITLEAKS_CONFIG):
        if not root_owned(p):
            print("root の持ち物ではない: %s" % p, file=sys.stderr)
            return 1
    SEAT_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0  # 動いている
    try:
        key = load_ticket_key()
    except OSError as e:
        log({"event": "ticket_key_broken", "reason": str(e)[:200]})
        return 1
    checks = json.loads(CHECKS.read_text(encoding="utf-8"))
    relay_uid = pwd.getpwnam(RELAY_USER).pw_uid
    accepted = accepted_hashes(RELAY_LOG, relay_uid)
    try:
        used = load_used()
    except (OSError, ValueError) as e:
        log({"event": "used_broken", "reason": str(e)[:200]})
        return 1
    try:
        names = sorted(p.name for p in SPOOL_TICKETS.iterdir() if p.suffix == ".json")
    except OSError:
        return 0
    for name in names:
        tid = name[:-5]
        if not TICKET_ID_RE.fullmatch(tid) or tid in used["done"]:
            continue
        t = now()
        if rate_limited(used["launches"], t):
            log({"event": "rate_limited"})
            break
        used["done"].append(tid)
        try:
            raw = read_spool(SPOOL_TICKETS / name, relay_uid)
            ticket = verify_ticket(raw, tid, key, accepted, used, checks, t)
        except (Refused, OSError, ValueError, TypeError, KeyError, AttributeError) as e:
            set_state(tid, "断った", str(e)[:300])
            log({"ticket": tid, "event": "refused", "reason": str(e)[:300]})
            write_json(USED, used)
            continue
        used["nonces"].append(nonce_hash(ticket["nonce"]))
        used["launches"].append(iso(t))
        write_json(USED, used)  # 起こす前に記録する（二重に起こさない）
        try:
            process_ticket(tid, ticket, used)
        except Exception as e:  # 送信係の Rejected を含む
            set_state(tid, "断った", str(e)[:300])
            log({"ticket": tid, "event": "failed", "reason": str(e)[:300]})
            try:
                cleanup("full")
            except Exception:
                pass
        break  # 1 回の起動で 1 件だけ
    return 0


if __name__ == "__main__":
    sys.exit(main())
