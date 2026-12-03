# -*- coding: utf-8 -*-
"""`python -m bots.utau_chart` 的命令行入口。

    python -m bots.utau_chart --input cache.json --out fixed.json --report report.json
    python -m bots.utau_chart --input rows.json --table table.json --dry-run

输入（`--input`，必填）：

* create-tool 的 chart cache：`{"rows": [...], "rule": "2008", ...}`，行是英文键
  （`rank/title/score/view/comment/mylist/like/section/badge/cover/last/note`），
  权重放在 `other.评论权重` 里；
* 或者裸数组 `[{...}, ...]`；行也可以直接是中文键（`本周/曲名/得点/再生/评论/收藏/...`），
  那就是 `--out` 产物的格式，可以原样回灌。

`--table`（可选）是整页排名表：`{"2": {"曲名": ..., "得点": ...}, ...}` 或
`{"table": {...}}`；表行一律用中文内部键（英文键也认，会先映射）。

输出：

* `--out`：修正后的行，**与输入同形态**——输入是 cache 就回写成 cache，输入是裸数组
  就回写成裸数组；输入行是英文键就回写成英文键（权重放回 `other`），否则保持中文键。
* `--report`：机器可读报告（`rule/numbered/consistent/doubtful/cleared/title_changes/
  audit/rows`）。两个路径都不给时，内容打到 stdout。

纯后处理：不联网、不下载视频、不做 OCR / AI。
"""
from __future__ import annotations

import argparse
import copy
import json
import logging
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .pipeline import postprocess

# create-tool chart cache 的英文键 → 站上「榜单」页的中文列名（内部一律用中文键）。
# 只映射与后处理有关的列；`raw_title` / `raw_vocalist` / `seq` 等内部字段原样保留。
CACHE_TO_CN = {
    "rank": "本周", "title": "曲名", "vocalist": "歌姬", "producer": "P主",
    "video_id": "id", "time": "时间", "score": "得点", "view": "再生",
    "comment": "评论", "mylist": "收藏", "like": "点赞", "entry": "条目",
    "cover": "翻唱", "last": "上周", "trend": "走势", "rate": "rate",
    "section": "小节", "badge": "角标", "note": "备注",
    "raw_title": "raw_title", "raw_vocalist": "raw_vocalist",
    "auto_entry": "auto_entry", "seq": "seq",
}
CN_TO_CACHE = {value: key for key, value in CACHE_TO_CN.items()}
# 这些权重在 create-tool 的 cache 里放在行的 `other` 字典里（`ChartRow.other`）
OTHER_FIELDS = ("评论权重", "收藏权重", "再生权重", "点赞权重")
# 只要行里出现这些英文键，就当成 create-tool 的英文键缓存
CACHE_ROW_KEYS = frozenset(CACHE_TO_CN)


# ---------------------------------------------------------------- JSON 读写

def _read_json(path: Path) -> object:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")


# ---------------------------------------------------------------- 行格式转换

def _is_cache_rows(rows: Sequence[dict]) -> bool:
    """这份 rows 是不是 create-tool 的英文键缓存（有 `曲名` 就按中文键处理）。"""
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("曲名") or "").strip():
            return False
        if CACHE_ROW_KEYS & set(row):
            return True
    return False


def _cache_to_cn(row: dict) -> dict:
    """create-tool 的英文键行 → 中文键内部行（权重从 `other` 摊平，原 `other` 留底）。"""
    out: Dict[str, str] = {}
    for key, value in row.items():
        if key == "other":
            continue
        name = CACHE_TO_CN.get(str(key), str(key))
        out[name] = "" if value is None else str(value)
    other = row.get("other")
    if isinstance(other, dict):
        for key, value in other.items():
            text = "" if value is None else str(value)
            if text.strip() and not str(out.get(str(key)) or "").strip():
                out[str(key)] = text
        out["_other"] = {str(key): ("" if value is None else str(value))
                         for key, value in other.items() if str(value).strip()}
    return out


def _cn_to_cache(row: dict) -> dict:
    """中文键内部行 → create-tool 的英文键行（权重放回 `other`，下划线键丢掉）。"""
    out: Dict[str, object] = {}
    extra = {str(key): str(value) for key, value in (row.get("_other") or {}).items()
             if str(value).strip()}
    for key, value in row.items():
        if str(key).startswith("_"):
            continue
        text = "" if value is None else str(value)
        if key in OTHER_FIELDS:
            if text.strip():
                extra[key] = text
            continue
        out[CN_TO_CACHE.get(key, key)] = text
    # 被清空的权重不能从 `other` 里复活（例如共用数字组去重时清了评论权重）
    extra = {key: value for key, value in extra.items()
             if key not in OTHER_FIELDS or str(row.get(key) or "").strip()}
    if extra:
        out["other"] = extra
    return out


def _strip_internal(row: dict) -> dict:
    """去掉 `_表名次` / `_other` 等下划线内部键（不写进输出）。"""
    return {key: value for key, value in row.items() if not str(key).startswith("_")}


def _table_row_to_cn(row: dict) -> dict:
    """整页表的一行 → 中文内部键（英文键也认；`other` 里的权重摊平到行上）。"""
    out: Dict[str, str] = {}
    for key, value in row.items():
        if key == "other":
            continue
        name = CACHE_TO_CN.get(str(key), str(key))
        if name == "曲名" and key == "title" and str(row.get("曲名") or "").strip():
            continue                                  # 表里同时有 title 与 曲名 时以 曲名 为准
        text = "" if value is None else str(value)
        if name not in out or not str(out[name]).strip():
            out[name] = text
    other = row.get("other")
    if isinstance(other, dict):
        for key, value in other.items():
            text = "" if value is None else str(value)
            if text.strip() and not str(out.get(str(key)) or "").strip():
                out[str(key)] = text
    return out


# ---------------------------------------------------------------- 输入 / 输出

def _load_rows(payload: object) -> Tuple[List[dict], str]:
    """→ `(行列表, 外层形态)`；外层形态是 `"work"`（dict 里带 rows）或 `"list"`。"""
    if isinstance(payload, list):
        return list(payload), "list"
    if isinstance(payload, dict) and isinstance(payload.get("rows"), list):
        return list(payload["rows"]), "work"
    raise SystemExit("--input 必须是 {\"rows\": [...]} 或裸数组")


def _load_table(payload: object) -> Dict[str, dict]:
    """→ `{名次: 中文键行}`；接受 `{"table": {...}}` 或裸 dict。"""
    if isinstance(payload, dict) and isinstance(payload.get("table"), dict):
        payload = payload["table"]
    if not isinstance(payload, dict):
        raise SystemExit("--table 必须是 {名次: {...}} 或 {\"table\": {...}}")
    table: Dict[str, dict] = {}
    for key, row in payload.items():
        if isinstance(row, dict):
            table[str(key)] = _table_row_to_cn(row)
    return table


def _summary(report: dict, verbose: bool = False) -> str:
    """给人看的报告摘要（stdout）。`verbose` 时展开明细（`--dry-run` 用）。"""
    lines = [
        "规则 %s：共 %d 行，有数字 %d 行，自洽 %d 行，存疑 %d 行，清空重复 %d 行，"
        "曲名变更 %d 处"
        % (report.get("rule"), report.get("rows", 0), report.get("numbered", 0),
           report.get("consistent", 0), len(report.get("doubtful") or []),
           report.get("cleared", 0), len(report.get("title_changes") or []))
    ]
    if not verbose:
        return lines[0]
    for item in (report.get("title_changes") or [])[:10]:
        lines.append("  曲名：%s → %s" % (item.get("before"), item.get("after")))
    for item in (report.get("doubtful") or [])[:10]:
        lines.append("  存疑「%s」：%s" % (item.get("title"), item.get("why")))
    audit = report.get("audit") or {}
    for key, label in (("monotonic", "得点顺序异常"), ("shared", "共用数字组"),
                       ("rankless", "缺名次"), ("cover", "翻唱漏标")):
        for text in (audit.get(key) or [])[:10]:
            lines.append("  %s：%s" % (label, text))
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    # Windows / Toolforge 的 stdout 默认编码不一定是 UTF-8；曲名里全是日文汉字。
    # 放在 argparse 之前，`--help` 里的中文才不会乱码。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass

    parser = argparse.ArgumentParser(
        prog="python -m bots.utau_chart",
        description="《周刊UTAU排行榜》纯后处理：曲名清洗 + 权重求解 + 整页表校验 + 收尾审计"
                    "（不联网、不做 OCR / AI）。")
    parser.add_argument("--input", required=True,
                        help="输入 JSON：create-tool chart cache（{\"rows\": [...]}）或裸数组")
    parser.add_argument("--table", default="",
                        help="整页排名表 JSON：{名次: {...}} 或 {\"table\": {...}}（可选）")
    parser.add_argument("--out", default="",
                        help="修正后的行写到哪里（与输入同形态；不给就打到 stdout）")
    parser.add_argument("--report", default="",
                        help="机器可读报告写到哪里（不给就打到 stdout）")
    parser.add_argument("--rule", default="2008", help="计分规则：2008（默认）/ 2023")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印报告摘要，不写任何文件")
    args = parser.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(level=logging.INFO, format="%(message)s")

    input_path = Path(args.input)
    payload = _read_json(input_path)
    raw_rows, outer = _load_rows(payload)
    cache_format = _is_cache_rows(raw_rows)
    rows: List[dict] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        rows.append(_cache_to_cn(row) if cache_format else dict(row))

    table: Dict[str, dict] = {}
    if args.table:
        table = _load_table(_read_json(Path(args.table)))

    rule = str(args.rule or "2008")
    fixed, report = postprocess(rows, table or None, rule=rule)

    print(_summary(report, verbose=bool(args.dry_run)))
    if args.dry_run:
        print("[--dry-run] 未写任何文件。")
        return 0

    if args.out:
        if cache_format:
            output_rows = [_cn_to_cache(row) for row in fixed]
        else:
            output_rows = [_strip_internal(row) for row in fixed]
        if outer == "work":
            output_payload = copy.deepcopy(payload)
            output_payload["rows"] = output_rows
        else:
            output_payload = output_rows
        _write_json(Path(args.out), output_payload)
        logging.info("已写出修正后的行：%s", args.out)
    else:
        if cache_format:
            stdout_rows = [_cn_to_cache(row) for row in fixed]
        else:
            stdout_rows = [_strip_internal(row) for row in fixed]
        print(json.dumps(stdout_rows, ensure_ascii=False, indent=1))

    if args.report:
        _write_json(Path(args.report), report)
        logging.info("已写出报告：%s", args.report)
    else:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
