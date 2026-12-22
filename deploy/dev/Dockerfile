# SPDX-License-Identifier: GPL-3.0-only
# ERPNext 検証環境のイメージ。v0.0 探査と同じ版に固定し、日本語 PDF 用のフォントを加える。
# 探査時はフォントをコンテナに後から入れたため、作り直すと消えた。ここではイメージに焼き込む。
ARG ERPNEXT_IMAGE=frappe/erpnext:v16.60.0
FROM ${ERPNEXT_IMAGE}

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
USER frappe
