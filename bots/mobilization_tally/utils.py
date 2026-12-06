"""动员令计分的公共小工具：站点、分数线、有效字节数。

被 `presets` / `update_scoreboard` / `mobilization_tally` 共用；不联网、不写页面。
"""
from __future__ import annotations

import re
from datetime import timedelta, timezone
from typing import List, Optional, Sequence

import wikitextparser as wtp
from pywikibot import Site

from utils.utils import find_templates

# 活动时间一律按东八区墙钟（与站点上「2026-12-01 00:00 ~ 2027-02-15 23:59」一致）
CST = timezone(timedelta(hours=8))

# 有效字节数里要打折的模板（见 `count_bytes`）：
#   * Producer_Song 是机械填表，只算 1/4；
#   * playlist 里的歌曲列表、专辑列表（Tracklist）和专辑信息栏（Album Infobox）
#     只算 1/10（规则原文：「可以自动生成且工作较机械，因此只计算十分之一的字节数」，
#     2026-12-04 由「一半」改来，见 [[Special:Diff/292667]]）。
QUARTER_TEMPLATES = ("Producer_Song",)
TENTH_TEMPLATES = ("playlist", "Tracklist", "Album Infobox")

_site: Optional[Site] = None


def get_site() -> Site:
    return _site


def set_site(value: Site) -> None:
    global _site
    _site = value


def username_to_section_title(username: str) -> str:
    """计分板里用户的二级节标题：`-{[[U:人间百态|人间百态]]}-`。

    `-{ }-` 是给语言转换器看的：不加的话繁体界面会把用户名也转掉。
    """
    return "-{[[U:" + username + "|" + username + "]]}-"


def adjust(num: float) -> float:
    """分数一律保留两位小数（规则页写的是「保留两位小数」）。"""
    return round(float(num), 2)


def format_points(num: float) -> str:
    """计分板里写的分数：`1.50` / `0.20`（统一两位小数，评委核对时一眼看出精度）。"""
    return f"{adjust(num):.2f}"


def count_bytes_simple(text: str) -> int:
    """原始字节数（UTF-8）。"""
    return len((text or "").encode("utf-8"))


def _all_templates(parsed) -> List:
    """所有模板，**嵌套的也算**（深度优先）。

    `parsed.templates` 只给最外层：P主 条目把二十多个 `{{Producer Song}}` 包在
    `{{Producer|…}}` 里，只看外层一个都数不到（Pinata 那次就是这么算成 0 的）。
    """
    found = []
    stack = list(reversed(parsed.templates))
    while stack:
        template = stack.pop()
        found.append(template)
        stack.extend(reversed(template.templates))
    return found


def _merge_spans(spans) -> List[tuple]:
    """把区间合并成互不重叠、按起点排好的一串。"""
    merged: List[tuple] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _without(spans, covering) -> List[tuple]:
    """`spans` 里没被 `covering` 盖住的部分（两边都要先合并）。"""
    pieces: List[tuple] = []
    for start, end in spans:
        remaining = [(start, end)]
        for cover_start, cover_end in covering:
            following = []
            for left, right in remaining:
                if cover_end <= left or cover_start >= right:
                    following.append((left, right))
                    continue
                if left < cover_start:
                    following.append((left, cover_start))
                if cover_end < right:
                    following.append((cover_end, right))
            remaining = following
        pieces.extend(remaining)
    return pieces


def _unclosed_spans(text: str, names, found_spans) -> List[tuple]:
    """模板名出现了、解析器却没认出模板时，按「从那对 `{{` 到文末」算。

    页面结尾漏写一个 `}}` 就会这样：`Sa骨` 的创建版本第一行是 `{{Playlist|`，
    692 个作品行全在里面，但 `{{` 比 `}}` 多一个，wikitextparser 认不出这层模板，
    折扣整段失效（208220 字节一个子儿都没扣）。这种「只可能是整段包住」的情况，
    按文末补齐——不然漏一个括号就能把分数放大十倍。
    """
    covered = _merge_spans(found_spans)
    spans: List[tuple] = []
    for name in names:
        for match in re.finditer(r"\{\{[ \t]*" + re.escape(name), text, flags=re.I):
            start = match.start()
            if any(left <= start < right for left, right in covered):
                continue
            spans.append((start, len(text)))
    return spans


def count_bytes(text: str) -> int:
    """**有效字节数**：原始字节 − 3/4 的机械模板 − 9/10 的 playlist / 专辑列表。

    规则页（`/计分规则` 的「有效字节数（暂定）的解释」）要求的「日语原文等复制粘贴的内容不计」
    「没有可查证来源的内容不计」机器人判不了，留给评委；这里只做能自动判定的两项：
    `Producer_Song` 是机械填表（沿用上游的 3/4 折扣），`{{playlist}}` 里的歌曲 / 专辑列表、
    `Tracklist`（专辑列表）、`Album Infobox`（专辑信息栏）按 1/10 算。

    两类模板会**套在一起**（P主 条目：`{{Playlist}}` 里装着二十多个 `{{Producer Song}}`），
    所以按区间算、每批字节只扣一次（取更重的 3/4）——直接把各自的字节数相加会重复扣，
    Pinata 就因此从 23.53 掉到 0.00（12679 − 10537×3/4 − 10678×1/2 = −563）。
    """
    text = text or ""
    total = count_bytes_simple(text)
    if not total:
        return 0
    templates = _all_templates(wtp.parse(text))
    quarter_spans = _merge_spans(
        [found.span for name in QUARTER_TEMPLATES
         for found in find_templates(templates, name)])
    tenth_spans = [found.span for found in find_templates(templates, *TENTH_TEMPLATES,
                                                         loose=True)]
    tenth_spans = _merge_spans(
        tenth_spans + _unclosed_spans(text, TENTH_TEMPLATES, tenth_spans))
    quarter = sum(count_bytes_simple(text[start:end]) for start, end in quarter_spans)
    tenth_only = sum(count_bytes_simple(text[start:end])
                     for start, end in _without(tenth_spans, quarter_spans))
    return max(0, round(total - quarter * 3 / 4 - tenth_only * 9 / 10))


def link_titles(text: str) -> List[str]:
    """一段 wikitext 里的内部链接目标（去重、保序）。"""
    seen = set()
    result = []
    for link in wtp.parse(text or "").wikilinks:
        title = (link.title or "").strip()
        if title and title not in seen:
            seen.add(title)
            result.append(title)
    return result


def category_names(page) -> set:
    """页面所属分类（不带 `Category:` 前缀）。"""
    return {c.title(with_ns=False) for c in page.categories()}


def byte_difference(current: str, previous: str) -> int:
    """有效字节增量（可能为负，调用方自己截断到 0）。"""
    return count_bytes(current) - count_bytes(previous)


def join_lines(lines: Sequence[str]) -> str:
    return "\n".join(lines)
