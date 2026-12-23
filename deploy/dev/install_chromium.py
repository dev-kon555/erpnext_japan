# SPDX-License-Identifier: GPL-3.0-only
"""PDF を作る Chromium を、イメージを作るときに入れる（Dockerfile から実行する。決定記録 D17）。

Frappe 16 は PDF を Chromium で作り、無ければ最初の PDF の要求のときに取得する。そのとき ARM64 では
実行権限を付けないため、最初の PDF が「Chromium not executable」で失敗する。また取得先はコンテナの中なので、
backend・queue などのコンテナごとに取得し直す。ここでは Frappe と同じ版・同じ場所に、ハッシュを確かめて入れる。

版と取得先は Frappe 16.60.2 の frappe/utils/print_utils.py の get_chromium_download_url と同じ。
Frappe を上げて版が変わったら、ここの版とハッシュも変える。
"""

import hashlib
import os
import platform
import shutil
import stat
import sys
import urllib.request
import zipfile

BENCH = "/home/frappe/frappe-bench"
TARGET = os.path.join(BENCH, "chromium", "chrome-linux")  # Frappe の EXECUTABLE_PATHS["linux"]
EXECUTABLE = os.path.join(TARGET, "headless_shell")

BUILDS = {
    # Playwright の Chromium（chrome-for-testing に Linux ARM64 版が無いため。Frappe と同じ）
    "aarch64": (
        "https://cdn.playwright.dev/dbazure/download/playwright/builds/chromium/1157/chromium-headless-shell-linux-arm64.zip",
        "63dcac52a47d8ef32758fdf01dd980855b64b2ffb2b575c0fb4af6edfaad7b70",
        "chrome-linux",
        "headless_shell",
    ),
    # Google の chrome-for-testing 133.0.6943.35
    "x86_64": (
        "https://storage.googleapis.com/chrome-for-testing-public/133.0.6943.35/linux64/chrome-headless-shell-linux64.zip",
        "4e5fa57a0338b28e35e16693a15c985c377eae58e54321f5642ff5adc5d9ae87",
        "chrome-headless-shell-linux64",
        "chrome-headless-shell",
    ),
}


def main():
    arch = platform.machine().lower()
    if arch not in BUILDS:
        sys.exit(f"この CPU（{arch}）の Chromium は用意していない")
    url, expected, folder, binary = BUILDS[arch]
    work = os.path.join(BENCH, "chromium")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    archive = os.path.join(work, "chromium.zip")

    request = urllib.request.Request(url, headers={"User-Agent": "Wget/1.21.1"})  # Playwright は User-Agent が要る
    digest = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=120) as response, open(archive, "wb") as out:
        while chunk := response.read(1 << 16):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != expected:
        sys.exit(f"Chromium のハッシュが違う: {digest.hexdigest()}（期待 {expected}）")

    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.namelist():
            if member.startswith("/") or ".." in member.split("/"):
                sys.exit(f"Chromium の zip に不正な名前がある: {member}")
        bundle.extractall(work)
    os.remove(archive)
    if folder != "chrome-linux":
        os.rename(os.path.join(work, folder), TARGET)
    if binary != "headless_shell":
        os.rename(os.path.join(TARGET, binary), EXECUTABLE)

    mode = os.stat(EXECUTABLE).st_mode
    os.chmod(EXECUTABLE, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if not os.access(EXECUTABLE, os.X_OK):
        sys.exit(f"Chromium に実行権限を付けられない: {EXECUTABLE}")
    print(f"Chromium を入れた: {EXECUTABLE}")


if __name__ == "__main__":
    main()
