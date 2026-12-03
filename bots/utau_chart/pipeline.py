# -*- coding: utf-8 -*-
"""把曲名清洗、权重求解、整页表校验与收尾审计串成一次后处理。

    from bots.utau_chart.pipeline import postprocess
    rows, report = postprocess(rows, table, rule="2008")

纯后处理层：不联网、不下载视频、不做 OCR / AI。它吃的是 create-tool 已经产出的
chart cache（或已经清洗过的中文键行），产出修正后的行 + 一份机器可读报告。
`fix_titles()` / `numbers.*` 都是幂等的，同一个输入重复跑结果一致。
"""
from __future__ import annotations

import copy
from typing import Dict, List, Optional, Sequence, Tuple

from .numbers import (NUMBER_FIELDS, apply_weights, audit_rows, fill_from_table,
                      merge_table, repair_numbers, sanitize_table, verify_row)
from .text import _looks_untranslated, clean_song_title


def fix_titles(rows: Sequence[dict]) -> List[Dict[str, str]]:
    """清洗每一行的 `曲名`（原地改）→ 变更记录 `[{"before": …, "after": …}]`。

    `曲名` 空着时退回清洗 `raw_title`（模型抄的原文标题）；清洗结果为空（整串都是
    歌姬标签之类）时保留原值，不把曲名洗没。记录只记真正变了的行。
    """
    changes: List[Dict[str, str]] = []
    for row in rows or []:
        current = str(row.get("曲名") or "").strip()
        source = current or str(row.get("raw_title") or "").strip()
        if not source:
            continue
        cleaned = clean_song_title(source)
        if not cleaned or cleaned == current:
            continue
        row["曲名"] = cleaned
        changes.append({"before": current or source, "after": cleaned})
    return changes


def postprocess(rows: Sequence[dict], table: Optional[Dict[str, dict]] = None,
                rule: str = "2008", main_limit: int = 0
                ) -> Tuple[List[dict], Dict[str, object]]:
    """跑完整条后处理链 → `(修正后的行, 报告)`；输入不被修改（深拷贝）。

    顺序严格复刻 create-tool 的收尾流程（用户 2026-12-03 的 #64 / #65 修复）：

    1. `fix_titles()`：曲名清洗（固定点，幂等），记录 before/after；
    2. 有整页表时：`sanitize_table()` → `merge_table()` → `fill_from_table()`
       （#65：覆盖 / 回填前先核对曲名，权重先 `clean_weight()`）；
    3. `repair_numbers()`：只修 `verify_row()` 明确判错的行，**不清空正确行**
       （#64 的根因就是「权重印错 → 整行数字被当成错的清掉」）；
    4. `apply_weights()`：先把抄脏的权重洗成两位小数，再按公式纠正泄漏的评论权重
       （如示例值 0.94 → 真值 0.97）；
    5. `audit_rows()`：单调性 / 共用数字组 / 缺名次 / 等式无解 / 翻唱漏标 / 数字不齐。

    报告字段：

    * `rule` / `rows`：规则与最终行数；
    * `numbered`：有数字（得点/再生/评论/收藏 任一非空）的行数；
    * `consistent`：`verify_row()` 判 True 的行数；
    * `doubtful`：`[{"title", "why"}]`，数字自洽性明确判错的行；
    * `cleared`：审计时清掉的「共用同一组数字」的行数；
    * `weights_fixed`：`apply_weights()` 按公式纠正了评论权重的行（带曲名与说明）；
    * `titles_untranslated`：清洗后看起来仍是「视频标题」的曲名（#65 复盘提示）；
    * `title_changes`：`[{"before", "after"}]`；
    * `audit`：`audit_rows()` 的完整明细
      （`monotonic/shared/rankless/cover/doubtful/incomplete/cleared`）。
    """
    rows = copy.deepcopy(list(rows or []))
    title_changes = fix_titles(rows)

    clean_table: Dict[str, dict] = {}
    if table:
        clean_table = sanitize_table(copy.deepcopy(dict(table)), rule, rows)
        merge_table(rows, clean_table)
        fill_from_table(rows, clean_table, rule)

    repair_numbers(rows, rule)
    weights = apply_weights(rows, rule)
    audit = audit_rows(rows, clean_table or None, rule, main_limit)

    numbered = sum(1 for row in rows
                   if any(str(row.get(name) or "").strip() for name in NUMBER_FIELDS))
    consistent = sum(1 for row in rows if verify_row(row, rule)[0] is True)
    report: Dict[str, object] = {
        "rule": rule,
        "numbered": numbered,
        "consistent": consistent,
        "doubtful": list(audit.get("doubtful") or []),
        "cleared": int(audit.get("cleared") or 0),
        "weights_fixed": list(weights.get("fixed") or []),
        "titles_untranslated": [str(row.get("曲名") or "") for row in rows
                                if _looks_untranslated(row.get("曲名"))],
        "title_changes": title_changes,
        "audit": audit,
        "rows": len(rows),
    }
    return rows, report


__all__ = ["fix_titles", "postprocess"]
