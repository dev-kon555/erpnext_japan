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
    others = set()
    for n in ("erpdev", "erprelay", "erpkey", "root"):
        try:
            others.add(pwd.getpwnam(n).pw_uid)
        except KeyError:
            pass
    if pw.pw_uid < 400 or pw.pw_uid in others or pw.pw_dir != "/Users/%s" % name:
        raise Refused("erpbot の利用者の形が違う")
    for g in ("admin", "staff"):
        out = subprocess.run(["/usr/sbin/dseditgroup", "-o", "checkmember", "-m", name, g], capture_output=True)
        if out.returncode == 0:
            raise Refused("erpbot が %s に入っている" % g)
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

    os.fwalk と dir_fd を使い、パスをたどり直さない（途中をリンクに替えられても、別の場所のものを消さない）。
    下の深さから順に見て、uid の持ち物のファイル・リンクを消し、uid の持ち物のフォルダは空になったときだけ消す
    （uid のフォルダの中の他人のファイルは消さない）。マウントの境目（st_dev）を越えない。消せない印のものは残る。
    """
    removed = []
    for d in dirs:
        try:
            top = d.lstat()
        except OSError:
            continue
        if not stat.S_ISDIR(top.st_mode):
            continue
        for root, subdirs, files, dfd in os.fwalk(str(d), topdown=False, follow_symlinks=False):
            for n in files + subdirs:
                try:
                    st = os.stat(n, dir_fd=dfd, follow_symlinks=False)
                except OSError:
                    continue
                if st.st_dev != top.st_dev or st.st_uid != uid:
                    continue
                try:
                    if stat.S_ISDIR(st.st_mode):
                        os.rmdir(n, dir_fd=dfd)  # 空のときだけ消える
                    else:
                        os.unlink(n, dir_fd=dfd)
                    removed.append(os.path.join(root, n))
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
                out += [b / "T", b / "C", b / "0", b / "X"]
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
            usage = subprocess.run(["/usr/bin/du", "-sk", pw.pw_dir], capture_output=True, text=True).stdout.split()
            res["home_kb"] = int(usage[0]) if usage and usage[0].isdigit() else None  # 作り直す前に測る
            rebuild_home(Path(pw.pw_dir), pw.pw_uid, pw.pw_gid)
            res["swept"] = len(sweep(list(SHARED_DIRS) + bot_var_folders(pw.pw_uid), pw.pw_uid))
            tab = CRONTAB / BOT
            if tab.exists() or tab.is_symlink():
                tab.unlink()
                res["crontab_removed"] = True
        res["ok"] = True
    except (Refused, OSError, ValueError, KeyError) as e:
        res["error"] = str(e)[:300]
    sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
