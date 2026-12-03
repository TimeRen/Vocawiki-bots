# -*- coding: utf-8 -*-
"""《周刊UTAU排行榜》纯后处理：曲名清洗 + 数字/权重求解 + 整页表校验 + 收尾审计。

从桌面工具 `Vocawiki-create-tool` 的识别链路（2026-12-03 的 #64 修复版）移植，
**不联网、不下载视频、不做 OCR / AI** —— 只吃已经识别好的 chart cache 或中文键行。

    from bots.utau_chart import postprocess
    rows, report = postprocess(rows, table, rule="2008")

命令行入口见 `python -m bots.utau_chart --help`；部署脚本见
`deploy/toolforge/run-utau-chart.sh`。
"""
from __future__ import annotations

from .pipeline import fix_titles, postprocess
from .text import (clean_song_title, core_title, looks_like_cover, set_vocalists,
                   title_match_key)

__all__ = [
    "clean_song_title", "core_title", "fix_titles", "looks_like_cover", "postprocess",
    "set_vocalists", "title_match_key",
]
