"""2027 年冬动员令的计分规则（`Vocawiki:动员令/2027年冬/计分规则`）。

一个「计分项」= 一条贡献 → 一行计分板文本（`[[页面]]（+1.50）`）或 None。
判定只依赖站内事实（分类、编辑摘要、正文），不做质量判断——「非机翻」「有来源」这些留给评委。

口径出处（2026-11-21 与用户确认，2026-12-04 按 [[Special:Diff/292667]] 修订）：
  * 创建歌曲 1.5 分（歌词写在内联 `{{LyricsKai}}` 里，或放在 `{{歌词:曲名}}`
    这类独立模板里，都算）；
  * 翻译 = `translated` 字节 / 150；分数记在页面上写明的译者名下
    （见 `translation_annotators`），页面没写译者才记给编辑者；
  * 注音 0.2 分；
  * 榜单按内容多寡计分：只有主榜 10 分、双榜单 15 分、U榜（两个榜单以上）20 分、
    年刊 30 分、特刊默认 20 分；系列与分值的对应见 `RANKING_SERIES_POINTS`。
    榜单按 `Category:榜单` 的分类树判定，`…/门番`、`…/冠军曲` 这类辅助页不算；
  * 大家族模板 每 10 个（蓝链）链接 1 分，至少要 2 个；只算模板**自己**列出的链接，
    转写进来的年份子页（`Template:X/2009`）由子页各自的记分行算，父页不重复计；
  * P主 / 歌姬 / 引擎 / 音乐专辑 / 活动 / 概念 / 用语等条目 = 有效字节 / 200
    （不足 100 字节即 0 分，不写行）；字节数按**创建那一版**算，后续扩充另有「内容扩充」；
  * 内容扩充同上，但该笔原始增量要 ≥ 500 字节；
  * 「搬运自某站 / 导入自某站」的页面不算「创建」——那些条目在源站早就存在
    （见 `is_imported_creation`）。
  * 有效字节的折扣按区间算，同一批字节只扣一次（`utils.count_bytes`）。
"""
from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Sequence

import pywikibot
import wikitextparser as wtp
from pywikibot import Page

from bots.mobilization_tally.utils import (adjust, category_names, count_bytes,
                                           count_bytes_simple, format_points,
                                           get_site)
from utils.utils import find_templates, get_links_in_template

# ---------------------------------------------------------------- 分数线

SONG_POINTS = 1.5
TRANSLATION_BYTES_PER_POINT = 150
FURIGANA_POINTS = 0.2
TEMPLATE_LINKS_PER_POINT = 10
TEMPLATE_MIN_LINKS = 2
ARTICLE_BYTES_PER_POINT = 200
EXPAND_MIN_BYTES = 500

# ---------------------------------------------------------------- 榜单分值

# 规则（`/计分规则` §榜单，2026-12-04 修订，见 [[Special:Diff/292667]]）：
# 「按榜单的内容多寡来分别取分。如Biliboard术力口周榜和NICONICO VOCALOID SONGS TOP20
#  这种只有主榜的算10分，周刊虚拟歌手外语排行榜这种有双榜单的算15分，而U榜这种有两个
#  榜单以上的改成20分，年刊则为30分。特刊交给主持人复核处理，默认为20分。」
#
# 机器人不猜页面结构，按系列查表；表里查不到的按 10 分算并在日志里警告，
# 由主持人复核后补进表（新增系列时不用改代码逻辑）。
RANKING_ANNUAL_POINTS = 30
RANKING_SPECIAL_POINTS = 20
RANKING_DEFAULT_POINTS = 10
# 先看页面变体（年刊 / 特刊 / 半年榜），再看系列前缀。顺序不能换：
# `Bili Board术力口2026上半年度榜单top50` 里也有「年度」，得先被半年榜拦住。
# 年刊只认「年刊 / 年榜 / 年度」这些**明确的字眼**，不再按「结尾是 …2026年」猜：
# `NICONICO VOCALOID SONGS TOP20/2026年` 那种年度页和它的期数一样只有一个榜（10 分）。
RANKING_SPECIAL_RE = re.compile(r"特刊")
RANKING_HALF_YEAR_RE = re.compile(r"半年度|上半期|下半期")
RANKING_ANNUAL_RE = re.compile(r"年刊|年榜|(?<!半)年度")
RANKING_SERIES_POINTS = {
    # 20 分：两个榜单及以上（U 刊）
    "周刊VOCAL Character & UTAU排行榜": 20,
    "周刊VOCALOID & UTAU排行榜": 20,
    "周刊UTAU排行榜": 20,
    # 15 分：主榜 + 新曲榜
    "周刊虚拟歌手外语排行榜": 15,
    "月刊虚拟歌手外语排行榜": 15,
    "日刊虚拟歌手外语排行榜": 15,
    # 20 分：系列主页面 / 没标期的特刊，按「特刊默认为 20 分」处理
    "虚拟歌手外语排行榜": 20,
    # 10 分：只有主榜
    "NICONICO VOCALOID SONGS TOP20": 10,
    "Biliboard术力口周榜": 10,
    "Biliboard": 10,
    "Bili Board": 10,
    "月刊VOCALOID TOP30": 10,
    "月刊MikuMiku排行榜": 10,
    "周刊MikuMiku排行榜": 10,
    "不定期刊VOCALOID排行榜": 10,
    "不定期刊MikuMiku排行榜": 10,
    "不定期刊VOCAL Character排行榜": 10,
    "增刊VOCALOID排行榜": 10,
}
_UNKNOWN_RANKING_SERIES: set = set()

# ---------------------------------------------------------------- 站内分类

# 歌曲：这些分类说明「由虚拟歌手演唱」（与 `utils/name_converter` 的引擎表一致）
SONG_ENGINE_CATEGORIES = {
    "使用VOCALOID的歌曲", "使用UTAU的歌曲", "使用CeVIO的歌曲", "使用初音未来 NT的歌曲",
    "使用DeepVocal的歌曲", "使用MAIDLOID的歌曲", "使用MUTA的歌曲", "使用NEUTRINO的歌曲",
    "使用袅袅虚拟歌手的歌曲", "使用Sharpkey的歌曲", "使用Synthesizer V的歌曲",
    "使用VOICEROID的歌曲", "使用VOICEVOX的歌曲", "使用VocalSharp的歌曲",
    "使用X Studio的歌曲", "使用VOICEPEAK的歌曲", "使用VoiSona的歌曲",
    "使用A.I.VOICE的歌曲", "使用ACE Studio的歌曲",
}
# 榜单（周刊 / U刊 / 不定期刊 / 增刊 / 外语排行榜 / 年榜…）都挂在 `Category:榜单` 这棵树下面，
# 所以「创建榜单」按分类树判定（见 `ranking_categories`）。`榜单统计` 那一支放的是
# 冠军曲 / 门番 / 统计 这类辅助页，不是一期榜单，整体跳过。
RANKING_ROOT_CATEGORY = "榜单"
RANKING_AUXILIARY_CATEGORY = "榜单统计"
RANKING_CATEGORY_DEPTH = 2
# 查不到分类树时（离线单测、接口故障）用的静态名单：`Category:榜单` 的现有全部子分类。
RANKING_CATEGORY_FALLBACK = {
    "周刊VOCAL Character & UTAU排行榜",
    "Biliboard术力口周榜",
    "NICONICO VOCALOID SONGS TOP20",
    "虚拟歌手外语排行榜",
    "日刊虚拟歌手外语排行榜",
    "月刊虚拟歌手外语排行榜",
    "周刊虚拟歌手外语排行榜",
    "月刊VOCALOID TOP30",
}
# 榜单系列的子页面里，这些后缀是辅助页（`…/冠军曲`、`…/冠军曲/旧周刊`、`…/门番`、
# `…/成就`、`…/片尾环节总结`），不是一期榜单，不给分。
RANKING_AUXILIARY_SEGMENTS = {"冠军曲", "门番", "成就", "统计", "周刊梗及术语", "片尾环节总结"}
# 兼容旧代码：单测与文档里还按这个名字引用「主分类」。
RANKING_CATEGORY = "周刊VOCAL Character & UTAU排行榜"
# 大家族模板：P主模板直接在 `Category:P主模板`；歌姬模板有两种挂法——`Category:<歌姬>模板`
# （它属于 `Category:虚拟歌手模板`，如 `Category:初音未来模板`），或者**直接**挂在
# `Category:虚拟歌手模板` 下（2026-12 里贡献页工具建的、以及从萌百搬来的共 50 个都是这种，
# 例如 `Template:Lily`、`Template:ZOLA PROJECT`）。voca.wiki 上没有 moegirl 的
# 「虚拟歌手音乐人模板」，留着只为兼容旧数据。
VOCALIST_TEMPLATE_CATEGORY = "虚拟歌手模板"
NAVBOX_CATEGORIES = {"P主模板", "虚拟歌手音乐人模板", VOCALIST_TEMPLATE_CATEGORY}

# P主 / 歌姬 / 引擎 / 音乐专辑 / 活动 / 概念 / 用语等条目（`P主` 是 voca.wiki 上的实际分类，
# moegirl 那边叫「VOCALOID职人」）。2026-12-04 的修订把「演唱会」换成「音乐专辑/活动/概念/
# 用语」，演唱会本身属于「活动」，所以继续按这一类计分（现有 30 个页面不受影响）。
ARTICLE_CATEGORIES = {"P主", "音声合成软件", "演唱会",
                      "音乐专辑", "活动", "概念", "用语"}
ARTICLE_CATEGORY_SUFFIX = "角色"
ARTICLE_CATEGORY_EXCLUDE = {"P主原创角色"}

TRANSLATION_KEYWORDS = ("翻译歌词", "歌词翻译", "歌詞翻譯", "翻譯歌詞")
FURIGANA_KEYWORD = "歌词注音"
EXPAND_KEYWORD = "内容扩充"

# 搬运 / 导入的痕迹：摘要里既写了「搬运/導入/导入/摘自」，又点了站名，才算这一版是
# 从别处搬来的。只看「导入」不看站名会误伤「导入图片」这类摘要；只看「搬运」不看站名
# 会误伤「搬运页面 [[User:甲/沙盒]] 到主命名空间」。搬来的页面在萌百上早就存在，
# 不是这次活动里「创建」的条目，所以「创建…」各项不给分（见 contribution_filter）。
IMPORT_ACTIONS = ("搬运", "搬運", "导入", "導入", "摘自")
IMPORT_SITES = ("萌娘百科", "萌百", "zhmoe", "moegirl",
                "维基百科", "維基百科", "wikipedia", "wiki")


def is_imported_creation(comment: str) -> bool:
    """摘要说明这一版是从别处（通常是萌娘百科）搬来的吗。"""
    text = (comment or "").lower()
    return (any(marker in text for marker in IMPORT_ACTIONS)
            and any(site in text for site in IMPORT_SITES))


# ---------------------------------------------------------------- 歌词来源

# 歌词不一定写在内联的 `{{LyricsKai}}` 里：voca.wiki 上大量条目把歌词放在独立模板中，
# 正文只写 `{{歌词:曲名}}`（站上有 1.1 万个页面这样写）。这类也必须算歌曲条目。
# 整个模板名（含 `歌词:` 前缀）都要留着：它对应的页面是 `Template:歌词:曲名`。
LYRICS_TRANSCLUSION_RE = re.compile(
    r"\{\{\s*(?:Template\s*:\s*)?((?:歌[词詞]|[Ll]yrics)\s*:\s*[^|}\n]+)")

# 轮询过的页面标题 -> 有没有歌词；一轮 job 一个进程，够用。
_LYRICS_CACHE: Dict[str, bool] = {}


def reset_lyrics_cache() -> None:
    """清空歌词判定缓存（单测用；也可以在一轮开始时调）。"""
    _LYRICS_CACHE.clear()


def _has_lyrics_kai(text: str) -> bool:
    return len(find_templates(wtp.parse(text or "").templates, "lyricskai",
                              loose=True)) > 0


def has_lyrics(page) -> bool:
    """这个页面有没有歌词模板。

    先看内联的 `{{LyricsKai}}`；没有时再看它是不是转写了 `{{歌词:曲名}}` 这类模板
    （歌词在那个模板里）。转写的一律读一遍目标模板确认里面真有 `LyricsKai`，
    不靠名字猜——结果按页面标题缓存，没有内联歌词的页面才会多一次请求。
    """
    title = page.title()
    if title in _LYRICS_CACHE:
        return _LYRICS_CACHE[title]
    text = page.text or ""
    found = _has_lyrics_kai(text)
    if not found:
        match = LYRICS_TRANSCLUSION_RE.search(text)
        if match:
            name = re.sub(r"\s*:\s*", ":", match.group(1).strip())
            site = get_site() or page.site()
            try:
                found = _has_lyrics_kai(Page(site, "Template:" + name).text or "")
            except Exception as exc:             # noqa: BLE001  读不到就当没有
                pywikibot.warning(f"{title}：读歌词模板 {name} 失败（{exc}）")
                return False                         # 不缓存：下次还能再试
    _LYRICS_CACHE[title] = found
    return found


# ---------------------------------------------------------------- 榜单分类

_RANKING_CATEGORIES: Optional[set] = None


def reset_ranking_categories() -> None:
    """清空榜单分类缓存（单测与手动重跑时用）。"""
    global _RANKING_CATEGORIES
    _RANKING_CATEGORIES = None


def _subcategories(site, name: str) -> List[str]:
    """`Category:<name>` 的子分类名（不带前缀）；查不到返回空列表。"""
    try:
        return [c.title(with_ns=False)
                for c in pywikibot.Category(site, name).subcategories()]
    except Exception as exc:                     # noqa: BLE001  查不到就当没有
        pywikibot.warning(f"读分类 {name} 的子分类失败（{exc}）")
        return []


def ranking_categories() -> set:
    """站上所有「榜单」分类名（不带 `Category:` 前缀）。

    从 `Category:榜单` 往下走 `RANKING_CATEGORY_DEPTH` 级，跳过 `榜单统计` 那一支
    （冠军曲 / 门番 / 统计 这些辅助页挂在那里）。一共十来个请求，一小时一轮无所谓；
    结果在进程内缓存，查不到时退回静态名单。
    """
    global _RANKING_CATEGORIES
    if _RANKING_CATEGORIES is not None:
        return _RANKING_CATEGORIES
    site = get_site()
    if site is None:                             # 离线（单测）：直接用静态名单
        _RANKING_CATEGORIES = set(RANKING_CATEGORY_FALLBACK)
        return _RANKING_CATEGORIES
    found: set = set()
    frontier = [RANKING_ROOT_CATEGORY]
    for _ in range(RANKING_CATEGORY_DEPTH):
        following: List[str] = []
        for name in frontier:
            for child in _subcategories(site, name):
                if child == RANKING_AUXILIARY_CATEGORY or child in found:
                    continue
                found.add(child)
                following.append(child)
        frontier = following
        if not frontier:
            break
    _RANKING_CATEGORIES = found or set(RANKING_CATEGORY_FALLBACK)
    return _RANKING_CATEGORIES


def is_auxiliary_ranking_page(title: str) -> bool:
    """`…/门番`、`…/冠军曲/旧周刊`、`…/片尾环节总结` 这类辅助页（不是一期榜单）。"""
    segments = (title or "").split("/")[1:]
    return any(segment.strip() in RANKING_AUXILIARY_SEGMENTS for segment in segments)


def is_ranking_page(page) -> bool:
    """这个页面是不是一期榜单（含周刊 / U刊 / 特刊 / 日刊 / 月刊 / 年榜 / 外语榜…）。"""
    if is_auxiliary_ranking_page(page.title()):
        return False
    categories = category_names(page)
    if categories & ranking_categories():
        return True
    return bool(categories & RANKING_CATEGORY_FALLBACK)


# ---------------------------------------------------------------- 纯计算（可单测）

def translation_points(translated_bytes: int) -> float:
    """翻译得分 = 译文有效字节 / 150，保留两位小数。"""
    return adjust(max(0, translated_bytes) / TRANSLATION_BYTES_PER_POINT)


def ranking_points(title: str) -> float:
    """榜单条目的分值（规则 `/计分规则` §榜单，见 `RANKING_SERIES_POINTS` 上方注释）。

    先看页面变体：特刊 20 分（主持人复核后可改，改过的行机器人不覆盖）、
    年刊 / 年榜 / 年度 30 分、半年榜（上半期 / 下半期 / 半年度）10 分；
    再按系列前缀查表（长前缀优先，所以 `周刊VOCAL Character & UTAU排行榜930·872`
    不会被更短的键吃掉）；表里没有的系列按 10 分算，并在日志里提醒补表。

    注意：`NICONICO VOCALOID SONGS TOP20/2026年` 这种年度页**不**按年刊算——它和
    同系列的期数一样只有一个榜，落回系列就是 10 分（2026-12-06 用户反馈）。
    """
    name = title or ""
    if RANKING_SPECIAL_RE.search(name):
        return RANKING_SPECIAL_POINTS
    if RANKING_HALF_YEAR_RE.search(name):
        return RANKING_DEFAULT_POINTS
    if RANKING_ANNUAL_RE.search(name):
        return RANKING_ANNUAL_POINTS
    for series in sorted(RANKING_SERIES_POINTS, key=len, reverse=True):
        if name.startswith(series):
            return float(RANKING_SERIES_POINTS[series])
    if name not in _UNKNOWN_RANKING_SERIES:
        _UNKNOWN_RANKING_SERIES.add(name)
        pywikibot.warning(f"{name}：不在榜单分值表里，按 {RANKING_DEFAULT_POINTS} 分计，"
                          "请复核后补进 RANKING_SERIES_POINTS")
    return float(RANKING_DEFAULT_POINTS)


def template_points(link_count: int) -> Optional[float]:
    """大家族模板的分值：**列举出来的链接数** / 10（规则「每10个链接（至歌曲条目和专辑）计1分」）。

    门槛（「至少有2个指向不同歌曲/P主条目的**蓝链**」）由调用方用蓝链数单独判断，
    不在这里做——蓝链只当门槛，基数按列举的链接数算，否则作品还没建条目时分会严重偏低
    （`Template:Sun Fuji` 15 首只有 2 个蓝链，曾被算成 0.20）。
    """
    return adjust(max(0, link_count) / TEMPLATE_LINKS_PER_POINT)


def article_points(effective_bytes: int) -> float:
    """P主 / 歌姬 / 引擎等条目：有效字节 / 200。"""
    return adjust(max(0, effective_bytes) / ARTICLE_BYTES_PER_POINT)


def expand_points(raw_bytes: int, effective_bytes: int) -> Optional[float]:
    """内容扩充：原始增量 < 500 字节、或有效字节没增加时都不记。"""
    if raw_bytes < EXPAND_MIN_BYTES or effective_bytes <= 0:
        return None
    return article_points(effective_bytes)


def scored_line(title: str, points: float) -> str:
    """计分板里的一行：`[[页面]]（+1.50）`。"""
    return f"[[{title}]]（+{format_points(points)}）"


def is_article_category(categories: Sequence[str]) -> bool:
    for name in categories:
        if name in ARTICLE_CATEGORIES:
            return True
        if name.endswith(ARTICLE_CATEGORY_SUFFIX) and name not in ARTICLE_CATEGORY_EXCLUDE:
            return True
    return False


# ---------------------------------------------------------------- 贡献筛选

def contribution_filter(c, new: bool = True, ns: int = 0) -> bool:
    """这条贡献算不算「这次任务里的编辑」。

    `new=True` 表示只看新建页面；从用户页移动过来的（编辑摘要「移动页面 … [[User:…]]」）
    也算——那是页面主人常用的做法（见 `/计分板` 的说明表格）。

    摘要写着「搬运自某站 / 导入自某站」的新建不算：那个条目在源站早就存在，
    搬过来不是「创建」（见 ``is_imported_creation``）。只挡「创建…」各项——
    `new=False` 的后续编辑（翻译 / 注音 / 内容扩充）仍可能是本人做的，照旧计分。
    """
    comment = c.get("comment") or ""
    if c.get("ns") != ns:
        return False
    if not new:
        return True
    if c.get("new") and is_imported_creation(comment):
        return False
    return bool(c.get("new") or ("移动页面" in comment and "[[User:" in comment))


def is_vj_song(page) -> bool:
    """歌曲条目：属「使用X的歌曲」分类，并且真的能找到歌词。

    歌词可以写在内联的 `{{LyricsKai}}` 里，也可以放在独立模板中由页面转写
    （`{{歌词:曲名}}`），后者交给 ``has_lyrics`` 去确认。
    """
    if not (category_names(page) & SONG_ENGINE_CATEGORIES):
        return False
    return has_lyrics(page)


# ---------------------------------------------------------------- 歌词署名

# 歌曲条目信息栏里写明的译者：`*翻译：{{User|月隐夜色}}` / `*翻譯：[[User:x|x]]` /
# `*译者：某某`。实测站上三种写法都有（`{{User|}}`、`{{user|}}`、`[[User:…|…]]`），
# 有的还会在行尾挂 `<ref>`。
TRANSLATION_LINE_RE = re.compile(
    r"(?m)^[ \t]*[*#]?[ \t]*(?:翻译|翻譯|译者|譯者|翻译者|翻譯者)[ \t]*[:：](?P<value>[^\n]*)$")
ANNOTATOR_SPLIT_RE = re.compile(r"[、,，/／;；]|和|与|與")
REF_TAIL_RE = re.compile(r"<ref[^>]*?/>|<ref[^>]*>.*?</ref>", re.S)


def _annotator_names(value: str) -> List[str]:
    """`{{User|甲}}、[[User:乙|乙]]` → `["甲", "乙"]`；认不出名字的片段丢掉。"""
    names: List[str] = []
    for piece in ANNOTATOR_SPLIT_RE.split(REF_TAIL_RE.sub("", value or "")):
        piece = piece.strip()
        if not piece:
            continue
        link = wtp.parse(piece).wikilinks
        if link:
            target = (link[0].title or "").strip()
            lowered = target.lower()
            for prefix in ("user:", "u:"):
                if lowered.startswith(prefix):
                    target = target[len(prefix):].strip()
                    break
            else:
                continue
            if target and target not in names:
                names.append(target)
            continue
        template = wtp.parse(piece).templates
        if template:
            found = find_templates(template, "User", "U")
            if not found:
                continue
            name = (found[0].get_arg("1").value if found[0].get_arg("1") else "").strip()
            if name and name not in names:
                names.append(name)
            continue
        # 裸用户名：没有链接也没有模板
        bare = re.sub(r"\s+", " ", piece).strip()
        if bare and len(bare) <= 40 and not re.search(r"[<>\[\]{}|=]", bare):
            if bare not in names:
                names.append(bare)
    return names


def translation_annotators(text: str) -> List[str]:
    """页面信息栏里写明的译者（去重、保序）；没写译者返回空列表。

    计分只看「有没有写」，不看译得好不好——那是评委的事。署名可能有多个
    （合作翻译），调用方决定怎么分。
    """
    names: List[str] = []
    for match in TRANSLATION_LINE_RE.finditer(text or ""):
        for name in _annotator_names(match.group("value")):
            if name not in names:
                names.append(name)
    return names


def _translated_bytes(text: str) -> int:
    """译文有效字节：所有 `{{LyricsKai}}` 的 `translated` 参数之和。"""
    blocks = find_templates(wtp.parse(text or "").templates, "LyricsKai", loose=True)
    total = 0
    for block in blocks:
        arg = block.get_arg("translated")
        if arg is None:
            continue
        total += count_bytes_simple((arg.value or "").strip())
    return total


# ---------------------------------------------------------------- 各项判定

def vj_create_song(contribution) -> Optional[str]:
    if not contribution_filter(contribution):
        return None
    page: Page = contribution["page"]
    if not is_vj_song(page):
        return None
    return scored_line(page.title(), SONG_POINTS)


def vj_translate(contribution) -> Optional[str]:
    """歌词翻译：摘要里写了「翻译歌词 / 歌词翻译」，按 `translated` 字节 / 150 计分。

    分记给谁看页面上的署名：条目写了译者（`*翻译：{{User|…}}`）时，这位编辑只是把
    译文献上去，分归译者——所以这里返回 None，由 `mobilization_tally` 的署名环节
    补记（`肠肝胆` 记到 Zhoumou 头上就是这么错的）。页面没写译者时才记给编辑者。
    """
    if not contribution_filter(contribution, new=False):
        return None
    comment = contribution.get("comment") or ""
    if not any(keyword in comment for keyword in TRANSLATION_KEYWORDS):
        return None
    page: Page = contribution["page"]
    text = page.text or ""
    if not find_templates(wtp.parse(text).templates, "LyricsKai", loose=True):
        pywikibot.warning(f"{page.title()}：摘要说是翻译，但没找到 {{LyricsKai}}")
        return None
    translated_bytes = _translated_bytes(text)
    if translated_bytes == 0:
        return None
    annotators = translation_annotators(text)
    editor = contribution.get("user")
    if annotators and editor not in annotators:
        pywikibot.output(f"{page.title()}：页面写的译者是 " + "、".join(annotators)
                         + f"，不记给 {editor}")
        return None
    return scored_line(page.title(), translation_points(translated_bytes))


def vj_furigana(contribution) -> Optional[str]:
    """歌词注音：摘要里写了「歌词注音」的歌曲条目编辑。"""
    if not contribution_filter(contribution, new=False):
        return None
    if FURIGANA_KEYWORD not in (contribution.get("comment") or ""):
        return None
    page: Page = contribution["page"]
    if not is_vj_song(page):
        return None
    return scored_line(page.title(), FURIGANA_POINTS)


def vj_create_ranking(contribution) -> Optional[str]:
    """创建榜单条目：按系列与页面变体查表计分（见 ``ranking_points``）。

    榜单系列不止「周刊VOCAL Character & UTAU排行榜」一个：外语排行榜的日刊 / 月刊 /
    周刊、Biliboard、NICONICO TOP20、月刊 TOP30、年榜……都挂在 `Category:榜单` 下面，
    由 ``is_ranking_page`` 统一判定；`…/门番`、`…/冠军曲` 这些辅助页不算。
    """
    if not contribution_filter(contribution):
        return None
    page: Page = contribution["page"]
    if not is_ranking_page(page):
        return None
    return scored_line(page.title(), ranking_points(page.title()))


def _is_article_title(site, title: str) -> bool:
    """`页面` / `Re:Dial` 这种条目名 → True；命名空间（`Category:…`）与跨维基前缀
    （`zhmoe:…`）→ False。

    跨维基前缀必须挡掉：`Page(site, "zhmoe:理想之鄉")` 会跑到萌百去查，既慢又会报
    `action-notallowed`（官方站只放行 info 类模块，见 user-config.py 的注释）。
    `Re:Dial` 这类**标题本身带冒号**的条目不能误杀，所以交给 `pywikibot.Link` 解析。
    """
    try:
        link = pywikibot.Link(title, site)
    except Exception:                                # noqa: BLE001  解析不了就跳过
        return False
    if link.site != site:                            # 跨维基链接
        return False
    return link.namespace.id == 0


def _subject_titles(page: Page) -> set:
    """模板自身标题（`Template:Sun Fuji` → `Sun Fuji`）：导航框标题那个链接不是作品。"""
    title = (page.title() or "").strip()
    name = title.split(":", 1)[1] if ":" in title else title
    return {name.strip(), ":" + name.strip()}


def _family_subpage_links(page: Page) -> set:
    """本页转写的家谱子页（`Template:X/…`）里已经列举的链接。

    子页各自也会单独记一条创建分（同一个「创建大家族模板」类别），所以父页面不能
    按展开后的全部链接再算一遍：`Template:巡音流歌` 正文只有
    `{{#invoke:Nav|box|list1 = {{巡音流歌/2009|…}} …}}`，展开后 620 个链接全来自
    18 个年份子页，2026-12-12 因此被重复记了 +62.00（主模板自己一个作品都没列）。
    """
    site = get_site()
    title = (page.title() or "").strip()
    if site is None:                                 # 单测 / 离线：没有站点就比不了子页
        candidate = getattr(page, "site", None)
        site = candidate() if callable(candidate) else candidate
    inherited: set = set()
    if not title or site is None:
        return inherited
    for template in wtp.parse(page.text or "").templates:
        name = (template.name or "").strip()
        if not name or "/" not in name:
            continue
        full = name if ":" in name else "Template:" + name
        if not full.startswith(title + "/"):
            continue
        try:
            inherited.update(t.strip() for t in get_links_in_template(Page(site, full)) if t)
        except Exception as exc:                     # noqa: BLE001  读不到子页就当没转写
            pywikibot.warning(f"{title}：读子页 {full} 失败（{exc}）")
    return inherited


def article_links_in_template(page: Page) -> tuple:
    """模板里的条目链接：返回 `(列举的链接, 蓝链)`，两个都是去重的 ns0 标题。

    * **列举的链接**用来算分（规则「每10个链接（至歌曲条目和专辑）计1分」）——
      列举出来就算，哪怕条目还没建；模板自身标题那个链接（`<模板名>` / `:<模板名>`，
      导航框标题指向 P主 自己）不算作品，排除。只算**这个页面自己**列举的：
      转写进来的家谱子页（`{{X/2009}}` 这类）已经由子页各自的记分行计过分，
      再按展开结果算一遍就是重复（见 `_family_subpage_links`）。
    * **蓝链**只用来判断门槛（规则「至少有2个指向不同歌曲/P主条目的蓝链」）。
      门槛按字面算：导航框标题指向的是 P主 条目，它也是蓝链就计入（`Template:Kono`
      只有 `月降夜` 一个作品蓝链，加上自身的 `Kono` 才够 2 个）。

    蓝链是一次批量查的（`site.preloadpages`，每批 50 个）：`Template:IA` 那种有 500 多个
    链接，逐个 `exists()` 要 6 分钟（2026-11-21 实测），批量后几秒。
    """
    site = get_site() or page.site()
    subject = _subject_titles(page)
    inherited = _family_subpage_links(page)
    links: List[str] = []
    subject_links: List[str] = []
    seen = set()
    for title in get_links_in_template(page):
        title = (title or "").strip()
        if not title or title in seen:
            continue
        seen.add(title)
        if title in inherited:                       # 子页自己的记分行已经算过
            continue
        if not _is_article_title(site, title):
            continue
        if title in subject:
            subject_links.append(title)
            continue
        links.append(title)
    candidates = links + subject_links
    if not candidates:
        return [], []
    targets = [Page(site, title) for title in candidates]
    try:
        # 消费生成器即可：`preloadpages` 会把存在性写回这些 Page 对象（每批 50 个）
        for _ in site.preloadpages(targets, groupsize=50, content=False):
            pass
    except Exception as exc:                         # noqa: BLE001  批量查询失败就别硬算
        pywikibot.warning(f"{page.title()}：批量核对链接失败（{exc}）")
        return links, []
    blue = []
    for target in targets:
        try:
            if target.namespace().id == 0 and target.exists():
                blue.append(target.title())
        except Exception as exc:                     # noqa: BLE001
            pywikibot.warning(f"{page.title()}：核对链接 {target.title()} 失败（{exc}）")
    return links, blue


def is_navbox_template(page) -> bool:
    """大家族模板：P主模板（`Category:P主模板`）或歌姬模板。

    歌姬模板认两条路：直接挂在 `Category:虚拟歌手模板` 下（`Template:Lily`），
    或者挂在 `Category:<歌姬>模板` 下、该分类的父分类是 `虚拟歌手模板`（`Category:初音未来模板`）。
    """
    categories = category_names(page)
    if categories & NAVBOX_CATEGORIES:
        return True
    site = get_site() or page.site()
    if site is None:                                 # 单测 / 离线时只能按分类名判断
        return False
    for name in categories:
        if not name.endswith("模板"):
            continue
        try:
            parent = {c.title(with_ns=False) for c in Page(site, f"Category:{name}").categories()}
        except Exception as exc:                     # noqa: BLE001  读不到分类页就当不是
            pywikibot.warning(f"{page.title()}：核对分类 {name} 失败（{exc}）")
            continue
        if VOCALIST_TEMPLATE_CATEGORY in parent:
            return True
    return False


def template_creation_points(page: Page):
    """大家族模板的分数：返回 `(分数, None)`；不达门槛（蓝链不足 2 个）时返回 None。

    门槛与基数分开算：蓝链只用来判断「至少有2个指向不同歌曲/P主条目的蓝链」，
    分值按**列举出来的链接数** / 10（规则页 §大家族模板）。
    """
    links, blue = article_links_in_template(page)
    if len(blue) < TEMPLATE_MIN_LINKS:
        pywikibot.info(f"{page.title()}：只有 {len(blue)} 个蓝链，未达 {TEMPLATE_MIN_LINKS} 个门槛")
        return None
    return template_points(len(links)), None


def vj_create_producer_template(contribution, links: Optional[Sequence[str]] = None,
                                blue: Optional[Sequence[str]] = None) -> Optional[str]:
    """创建大家族模板：列举链接数 / 10，至少 2 个**蓝链**（`links` / `blue` 可注入，便于单测）。

    基数是「列举出来的链接」而不是「蓝链」：作品还没建条目时也要按列出来的算，
    不然 `Template:Sun Fuji`（15 首歌、只有 2 个蓝链）只会记 0.20 分。
    """
    if not contribution_filter(contribution, ns=10):
        return None
    page: Page = contribution["page"]
    if not is_navbox_template(page):
        return None
    if links is None or blue is None:
        found_links, found_blue = article_links_in_template(page)
        links = found_links if links is None else links
        blue = found_blue if blue is None else blue
    if len(blue) < TEMPLATE_MIN_LINKS:
        return None
    return scored_line(page.title(), template_points(len(links)))


def vj_create_producer(contribution, text: Optional[str] = None) -> Optional[str]:
    """创建 P主 / 歌姬 / 引擎 / 音乐专辑 / 活动 / 概念 / 用语等条目：有效字节 / 200。

    字节数按**这一版**（贡献对应的 `revid`，也就是创建那一版）算，不是当前版本：
    条目后来被扩充的部分另有「内容扩充」一项，用当前版本算会让同一个条目越算越多
    （大漠波新创建时 566 字节，现在是 4.4 万字节，按当前版本算是 117.12 分）。

    有效字节不足一百分（0.00 分）时返回 None：那种行是字节数算塌了的产物
    （Pinata 那次把同一批字节扣了两遍），写在计分板上只会误导评委。
    `text` 可注入，便于单测。
    """
    if not contribution_filter(contribution):
        return None
    page: Page = contribution["page"]
    if not is_article_category(category_names(page)):
        return None
    if text is None:
        result = article_creation_points(page, contribution.get("revid"))
        if result is None:
            pywikibot.warning(f"{page.title()}：读不到 revid {contribution.get('revid')} 的正文，"
                              "退回当前版本计分")
            text = page.text or ""
        else:
            points, _ = result
            return scored_line(page.title(), points) if points > 0 else None
    points = article_points(count_bytes(text))
    if points <= 0:
        return None
    return scored_line(page.title(), points)


def _revision_text(revision) -> str:
    """从 revision 里取正文：兼容 `'*'`、`slots.main['*']`、`slots.main['content']`。

    三种形状都见过：`page.revisions(content=True)` 给第一种，`formatversion=2` 的
    原始接口给最后一种。取不到就抛 `KeyError`，由调用方决定怎么兜底。
    """
    if '*' in revision:
        return revision['*']
    main = revision['slots']['main']
    if '*' in main:
        return main['*']
    return main['content']


def revision_text(page: Page, revid: Optional[int]) -> Optional[str]:
    """指定版本（`revid`）的正文；查不到返回 None。

    直接按 `revids` 查，不走 `page.revisions()`：条目很老时创建那一版早就落在最近
    100 版之外了（`revision_pair` 的 `limit` 兜不住），按 revid 查没有这个问题。
    """
    if not revid:
        return None
    site = page.site
    try:
        data = site.simple_request(action="query", prop="revisions", revids=str(revid),
                                   rvprop="content", rvslots="main",
                                   formatversion="2").submit()
    except Exception as exc:                         # noqa: BLE001  查不到交给调用方兜底
        pywikibot.warning(f"{page.title()}：读 revid {revid} 失败（{exc}）")
        return None
    for item in ((data or {}).get("query") or {}).get("pages") or []:
        for revision in item.get("revisions") or []:
            try:
                return _revision_text(revision)
            except (KeyError, TypeError):
                return None
    return None


def oldest_revision(page: Page):
    """`(第一版正文, revid)`：页面最早的那一版；读不到返回 `(None, None)`。"""
    try:
        revision = page.oldest_revision
    except Exception as exc:                         # noqa: BLE001
        pywikibot.warning(f"{page.title()}：读最早版本失败（{exc}）")
        return None, None
    if not revision:
        return None, None
    revid = revision.get("revid") if hasattr(revision, "get") else None
    try:
        return _revision_text(revision), revid
    except (KeyError, TypeError):
        return revision_text(page, revid), revid


# 从用户页草稿转正的移动摘要：
# `移动页面[[User:Kuukigyo/草稿/dmbx]]至[[大漠波新]]，不留重定向`
# 源与目标都要看：`移动页面[[User:甲/草稿]]至[[User:甲/成品]]` 是草稿改名，**不是**转正。
MOVE_RE = re.compile(r"移动页面\[\[(?P<src>[^\]]+)\]\]至\[\[(?P<dst>[^\]]+)\]\]")
USER_NAMESPACE_RE = re.compile(r"^(?:[Uu]ser|[Uu]|用户|用戶|小工具)(?:\s+talk|\s*讨论|\s*對話)?\s*:")
CREATION_SCAN_LIMIT = 500

# 页面标题 -> (创建版正文, revid)；一轮 job 一个进程，够用
_CREATION_REVISIONS: Dict[str, tuple] = {}
# 页面标题 -> (进入主命名空间的时间戳, revid)
_CREATION_TIMES: Dict[str, tuple] = {}


def reset_creation_revisions() -> None:
    """清空「创建版本」缓存（单测用）。"""
    _CREATION_REVISIONS.clear()
    _CREATION_TIMES.clear()


def is_promotion(comment: str) -> bool:
    """这条摘要是不是「从用户命名空间移进主命名空间」（草稿转正）。"""
    match = MOVE_RE.search(comment or "")
    if not match:
        return False
    return bool(USER_NAMESPACE_RE.match(match.group("src").strip())
                and not USER_NAMESPACE_RE.match(match.group("dst").strip()))


def _scan_creation(page: Page) -> None:
    """扫一遍历史，把「转正」版本与时间戳写进缓存（每个标题只扫一次）。"""
    title = page.title()
    revision = None
    try:
        for item in page.revisions(reverse=True, total=CREATION_SCAN_LIMIT):
            if is_promotion(item.get("comment") or ""):
                revision = item                # 取**最后一次**转正：中间可能手滑过好几回
    except Exception as exc:                     # noqa: BLE001  读不到历史就退回第一版
        pywikibot.warning(f"{page.title()}：扫历史找「转正」版本失败（{exc}）")
    if revision is not None:
        revid = revision.get("revid")
        _CREATION_REVISIONS[title] = (revision_text(page, revid), revid)
        _CREATION_TIMES[title] = (revision.get("timestamp"), revid)
        return
    # 一开始就建在主命名空间：用第一版，时间戳也要（「算不算活动期内建的」要看它）
    try:
        revision = page.oldest_revision
    except Exception as exc:                     # noqa: BLE001
        pywikibot.warning(f"{page.title()}：读最早版本失败（{exc}）")
        revision = None
    if not revision:
        _CREATION_REVISIONS[title] = (None, None)
        _CREATION_TIMES[title] = (None, None)
        return
    revid = revision.get("revid") if hasattr(revision, "get") else None
    try:
        text = _revision_text(revision)
    except (KeyError, TypeError):
        text = revision_text(page, revid)
    _CREATION_REVISIONS[title] = (text, revid)
    if hasattr(revision, "get"):
        _CREATION_TIMES[title] = (revision.get("timestamp"), revid)
    else:
        _CREATION_TIMES[title] = (None, revid)


def creation_revision(page: Page):
    """`(正文, revid)`：页面**最后一次进入主命名空间**的那一版。

    从用户页草稿移进来的页面，历史里带着草稿的全部版本：`大漠波新` 的草稿 12-05 03:11
    以 566 字节开个头，写到 44,070 字节，06:25 才「草稿转正」。按第一版算「创建」只有
    2.83 分（2026-12-06 反馈）。所以找「移动页面[[User:…]]至[[主命名空间…]]」的版本
    ——移动产生的空版本，正文就是移进来的内容。

    取**最后一次**：`EasyPop` 第一次转正是手滑的 21 字节（随即清空），中间还有一笔
    User→User 的草稿改名，真正的转正在一天半之后、57,276 字节（2026-12-08 反馈）。
    找不到（一开始就建在主命名空间）才退回页面第一版。主命名空间之间的普通改名不算「创建」。

    结果按标题缓存：一轮里同一页面只扫一次历史。
    """
    title = page.title()
    if title not in _CREATION_REVISIONS:
        _scan_creation(page)
    return _CREATION_REVISIONS[title]


def creation_timestamp(page: Page):
    """`(进入主命名空间的时间戳, revid)`：给「这页算不算活动期内建的」用。

    有转正版本就取转正那一刻，否则取第一版的 `timestamp`。读不到返回 `(None, None)`。
    """
    title = page.title()
    if title not in _CREATION_TIMES:
        _scan_creation(page)
    return _CREATION_TIMES[title]


def article_creation_points(page: Page, revid: Optional[int] = None):
    """条目按**创建版本**计分：返回 `(分数, 用到的 revid)`；正文读不到返回 None。

    「创建版本」= 页面**进入主命名空间**的那一版（见 ``creation_revision``）；参数
    `revid` 只用来兜底，正常情况下不再需要——贡献里带的 revid 可能是草稿的第一版。
    """
    text, used = creation_revision(page)
    if text is None and revid:
        text, used = revision_text(page, revid), revid
    if text is None:
        return None
    return article_points(count_bytes(text)), used


def revision_pair(page: Page, revid: Optional[int], limit: int = 100):
    """`(这一版正文, 上一版正文)`；在最近 `limit` 版里找不到时返回 None。"""
    if not revid:
        return None
    revisions = page.revisions(content=True, total=limit)
    for revision in revisions:
        if revision['revid'] == revid:
            current = _revision_text(revision)
            try:
                previous = _revision_text(next(revisions))
            except StopIteration:
                return None
            return current, previous
    return None


def vj_expand_article(contribution, texts=None) -> Optional[str]:
    """扩充 P主 / 歌姬 / 引擎条目：摘要「内容扩充」，原始增量 ≥500 字节才计分。

    `texts` 可注入 `(这一版, 上一版)`，便于单测。
    """
    if not contribution_filter(contribution, new=False):
        return None
    if EXPAND_KEYWORD not in (contribution.get("comment") or ""):
        return None
    page: Page = contribution["page"]
    if not is_article_category(category_names(page)):
        return None
    if texts is None:
        texts = revision_pair(page, contribution.get("revid"))
    if texts is None:
        pywikibot.warning(f"{page.title()}：找不到 revid {contribution.get('revid')} 的上一版，跳过")
        return None
    current, previous = texts
    raw = count_bytes_simple(current) - count_bytes_simple(previous)
    effective = max(0, count_bytes(current) - count_bytes(previous))
    points = expand_points(raw, effective)
    if points is None:
        pywikibot.info(f"{page.title()}：增加 {raw} 字节，未达 {EXPAND_MIN_BYTES} 字节门槛")
        return None
    return scored_line(page.title(), points)


# ---------------------------------------------------------------- 规则表

Preset = Dict[str, Callable[..., Optional[str]]]

# 计分板上的类别名（`=== 创建榜单 ===` 那种小节标题）。重算 / 搬家都要按这几个名字找行，
# 所以定成常量，别在两处各写一遍字面量。
TRANSLATION_SCORE_CATEGORY = "歌词翻译"
RANKING_SCORE_CATEGORY = "创建榜单"
ARTICLE_SCORE_CATEGORY = "创建P主/歌姬/引擎条目"
TEMPLATE_SCORE_CATEGORY = "创建大家族模板"

# 排行榜的固定列（顺序即规则页的顺序；页面里多出来的类别会追加在后面）
CATEGORY_ORDER = (
    "创建歌曲",
    TRANSLATION_SCORE_CATEGORY,
    "歌词注音",
    RANKING_SCORE_CATEGORY,
    TEMPLATE_SCORE_CATEGORY,
    ARTICLE_SCORE_CATEGORY,
    "内容扩充",
)

VJ_2027_WINTER: Preset = {
    "创建歌曲": vj_create_song,
    TRANSLATION_SCORE_CATEGORY: vj_translate,
    "歌词注音": vj_furigana,
    RANKING_SCORE_CATEGORY: vj_create_ranking,
    TEMPLATE_SCORE_CATEGORY: vj_create_producer_template,
    ARTICLE_SCORE_CATEGORY: vj_create_producer,
    "内容扩充": vj_expand_article,
}

PRESETS: Dict[str, Preset] = {"vj2027": VJ_2027_WINTER}


def get_preset_names() -> List[str]:
    return list(PRESETS)


def get_preset(name: str = "vj2027") -> Preset:
    if name not in PRESETS:
        raise RuntimeError("没有名为 " + name + " 的计分规则")
    return PRESETS[name]
