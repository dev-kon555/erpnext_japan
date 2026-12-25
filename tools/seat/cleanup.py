"""実装席の後片付け。設計：docs/design/direct-channel.md §4.3「起動をまたいで残る」、§5.1。

root の持ち物のプログラムで、erpdev が sudo で root として、引数なしで動かす（sudoers で Python の実体のパスと -I まで固定）。
標準入力の 1 行の JSON で、何をするかを受ける：{"mode": "full"} か {"mode": "procs"}。

- procs：erpbot の全プロセスを終わらせ（pgrep -U が空になるまで）、erpbot の launchd の利用者の領域を bootout する。
- full：procs に加えて、erpbot の home を root の持ち物の雛形から作り直し、全員が書ける場所と erpbot の
  一時の場所から erpbot の持ち物を消し、crontab が無いことを確かめる。

root として erpbot の持ち物を扱うので、リンクはたどらない（shutil.rmtree はリンクを使った攻撃を避ける作り。
lstat で確かめ、消す前にプロセスをすべて終わらせて、書き換えの競り合いを無くす）。
"""
from __future__ import annotations

import json
import os
import pwd
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

BOT = "erpbot"
INSTALL = Path("/Library/Application Support/erpnext-japan/seat")
TEMPLATE = INSTALL / "home-template"
SHARED_DIRS = (Path("/private/tmp"), Path("/private/var/tmp"), Path("/Users/Shared"), Path("/Library/Caches"))
VAR_FOLDERS = Path("/private/var/folders")
CRONTAB = Path("/usr/lib/cron/tabs")
MAX_ROUNDS = 30


class Refused(Exception):
    pass


def bot_account(name: str = BOT) -> pwd.struct_passwd:
    pw = pwd.getpwnam(name)
    if pw.pw_uid < 400 or pw.pw_uid == 0 or pw.pw_dir != "/Users/%s" % name:
        raise Refused("erpbot の利用者の形が違う")
    out = subprocess.run(["/usr/sbin/dseditgroup", "-o", "checkmember", "-m", name, "admin"], capture_output=True)
    if out.returncode == 0:
        raise Refused("erpbot が admin に入っている")
    return pw


def kill_all(uid: int, run=subprocess.run, kill=os.kill, sleep=time.sleep) -> int:
    """uid の全プロセスに SIGKILL を送り、pgrep が空になるまで繰り返す。残った数を返す（0 が成功）。"""
    for _ in range(MAX_ROUNDS):
        r = run(["/usr/bin/pgrep", "-U", str(uid)], capture_output=True, text=True)
        pids = [int(x) for x in r.stdout.split() if x.isdigit()]
        pids = [p for p in pids if p > 1 and p != os.getpid()]
        if not pids:
            return 0
        for p in pids:
            try:
                kill(p, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        sleep(0.2)
    r = run(["/usr/bin/pgrep", "-U", str(uid)], capture_output=True, text=True)
    return len(r.stdout.split())


def bootout(uid: int, run=subprocess.run) -> None:
    run(["/bin/launchctl", "bootout", "user/%d" % uid], capture_output=True)


def clear_flags(path: Path) -> None:
    """消せなくする印（uchg など）を、リンクをたどらずに外す。"""
    subprocess.run(["/usr/bin/chflags", "-R", "-h", "nouchg,nouappnd", str(path)], capture_output=True)


def remove(path: Path) -> None:
    st = path.lstat()
    if stat.S_ISDIR(st.st_mode):
        shutil.rmtree(path)
    else:
        path.unlink()


def rebuild_home(home: Path, uid: int, gid: int, template: Path = TEMPLATE) -> None:
    """古い home を root だけが入れる場所へ退かし、新しい home を一から作って雛形を写す。

    今あるパスに書かないので、erpbot が置いたハードリンクを通して root のファイルを書き換えることが無い。
    退かした古い home の中は、持ち主を問わず、リンクをたどらずに消す（リンクを外すだけで元のファイルは傷まない）。
    """
    import tempfile
    st = home.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
        raise Refused("erpbot の home が本物のフォルダではない")
    subprocess.run(["/usr/bin/chflags", "-h", "nouchg,nouappnd", str(home)], capture_output=True)
    hold = Path(tempfile.mkdtemp(prefix=".erpbot-old-", dir=str(home.parent)))  # root:… 700（試験では自分）
    os.chmod(hold, 0o700)
    os.rename(home, hold / "home")
    try:
        os.mkdir(home, 0o700)  # 既にあれば失敗する（erpbot のプロセスは終わらせてある）
    except FileExistsError:
        raise Refused("home を作り直せない（同じ名前のものがある）")
    clear_flags(hold)
    shutil.rmtree(hold)
    if template.is_dir():
        for p in template.iterdir():
            dst = home / p.name
            if p.is_symlink():
                continue
            if p.is_dir():
                shutil.copytree(p, dst, symlinks=True)
            else:
                shutil.copy2(p, dst, follow_symlinks=False)
    for root, dirs, files in os.walk(home, followlinks=False):
        for n in dirs + files:
            os.lchown(os.path.join(root, n), uid, gid)
    os.lchown(home, uid, gid)
    os.chmod(home, 0o700)


def sweep(dirs, uid: int) -> list:
    """全員が書ける場所から、uid の持ち物だけを消す。

    下の深さから順に見て、uid の持ち物のファイル・リンクを消し、uid の持ち物のフォルダは空になったときだけ消す
    （uid のフォルダの中にある他人のファイルは消さない）。リンクはたどらず、マウントの境目（st_dev）を越えない。
    """
    removed = []
    for d in dirs:
        try:
            top = d.lstat()
        except OSError:
            continue
        if not stat.S_ISDIR(top.st_mode):
            continue
        for root, subdirs, files in os.walk(d, topdown=False, followlinks=False):
            for n in files + subdirs:
                p = Path(root) / n
                try:
                    st = p.lstat()
                except OSError:
                    continue
                if st.st_dev != top.st_dev or st.st_uid != uid:
                    continue
                clear_flags(p) if not stat.S_ISLNK(st.st_mode) else None
                try:
                    if stat.S_ISDIR(st.st_mode):
                        p.rmdir()  # 空のときだけ消える
                    else:
                        p.unlink()
                    removed.append(str(p))
                except OSError:
                    pass
    return removed


def bot_var_folders(uid: int, base: Path = VAR_FOLDERS) -> list:
    """/private/var/folders/xx/yyyy のうち、erpbot の持ち物のフォルダの T と C の中身。"""
    out = []
    if not base.is_dir():
        return out
    for a in base.iterdir():
        if a.is_symlink() or not a.is_dir():
            continue
        try:
            entries = list(a.iterdir())
        except OSError:
            continue
        for b in entries:
            try:
                st = b.lstat()
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode) and st.st_uid == uid:
                out += [b / "T", b / "C"]
    return out


def clear_contents(dirs) -> None:
    for d in dirs:
        try:
            st = d.lstat()
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode):
            continue
        clear_flags(d)
        for p in list(d.iterdir()):
            try:
                remove(p)
            except OSError:
                pass


def main() -> int:
    res = {"ok": False}
    try:
        if os.geteuid() != 0:
            raise Refused("root として動かす")
        line = sys.stdin.readline(1024)
        mode = json.loads(line).get("mode") if line.strip() else "full"
        if mode not in ("full", "procs"):
            raise Refused("mode は full か procs")
        pw = bot_account()
        try:  # 鍵の中継（erpkey）も終わらせる
            kill_all(pwd.getpwnam("erpkey").pw_uid)
        except KeyError:
            pass
        left = kill_all(pw.pw_uid)
        bootout(pw.pw_uid)
        left = left or kill_all(pw.pw_uid)
        if left:
            raise Refused("erpbot のプロセスが残った: %d" % left)
        res["procs"] = "done"
        if mode == "full":
            rebuild_home(Path(pw.pw_dir), pw.pw_uid, pw.pw_gid)
            res["swept"] = len(sweep(SHARED_DIRS, pw.pw_uid))
            clear_contents(bot_var_folders(pw.pw_uid))
            tab = CRONTAB / BOT
            if tab.exists() or tab.is_symlink():
                tab.unlink()
                res["crontab_removed"] = True
            usage = subprocess.run(["/usr/bin/du", "-sk", pw.pw_dir], capture_output=True, text=True).stdout.split()
            res["home_kb"] = int(usage[0]) if usage and usage[0].isdigit() else None
        res["ok"] = True
    except (Refused, OSError, ValueError, KeyError) as e:
        res["error"] = str(e)[:300]
    sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
