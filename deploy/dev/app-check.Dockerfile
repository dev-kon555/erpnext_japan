# SPDX-License-Identifier: GPL-3.0-only
# 検証環境のイメージに、このリポジトリの Frappe アプリを加える（app-check.sh が使う）。
FROM erpnext-japan-dev:16.60.0
COPY --chown=1000:0 . /home/frappe/frappe-bench/apps/erpnext_japan
RUN env/bin/python -m pip install --no-deps -e apps/erpnext_japan
