# SPDX-License-Identifier: GPL-3.0-only
# ERPNext 検証環境のイメージ。v0.0 探査と同じ版に固定し、日本語 PDF 用のフォントを加える。
# 探査時はフォントをコンテナに後から入れたため、作り直すと消えた。ここではイメージに焼き込む。
# タグは後から中身が変わりうるので、ダイジェストで固定する。
ARG ERPNEXT_IMAGE=frappe/erpnext:v16.60.0@sha256:a64a155445a39b29cc47071f01bc484d489108785178f5691a55c13e9dd98c83
FROM ${ERPNEXT_IMAGE}

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
USER frappe
