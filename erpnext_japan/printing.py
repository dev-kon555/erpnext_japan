# SPDX-License-Identifier: GPL-3.0-only
"""PDF を作る Chromium を、導入・移行のときに用意する（決定記録 D17）。

Frappe 16 は PDF を Chromium で作り、無ければ最初の PDF の要求のときに取得する。そのとき ARM64 では実行権限を
付けないため、最初の PDF が失敗する。Docker のイメージには deploy/dev/install_chromium.py で入れておくが、
それ以外の導入（bench を直接使う、MCP の導入の手順から入れるなど）のため、アプリの導入・移行のときにも用意する。
取得できなくても導入は止めない（PDF の要求のときに Frappe がもう一度試す）。
"""

import os

import click
import frappe


def ensure_chromium():
    from frappe.utils.print_utils import find_or_download_chromium_executable, make_chromium_executable

    try:
        executable = find_or_download_chromium_executable()
        make_chromium_executable(executable)  # 取得した直後は実行権限が無いことがある（ARM64）
    except Exception as error:  # 取得先に届かない環境でも、導入そのものは続ける
        click.echo(f"ERPNext Japan: PDF 用の Chromium を用意できなかった（最初の PDF が失敗することがある）: {error}")
        frappe.log_error("ERPNext Japan: Chromium の用意に失敗", str(error))
        return None
    if not os.access(executable, os.X_OK):
        click.echo(f"ERPNext Japan: Chromium に実行権限が無い: {executable}")
        return None
    return executable
