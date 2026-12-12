"""计分板 / 排行榜的**文本处理**：解析、追加记分行、生成排行榜表格。

这里只跟字符串打交道（`wikitextparser` 只用来认节标题里的用户名），
不联网、不读页面，方便单测。
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

import wikitextparser as wtp

from bots.mobilization_tally.presets import (ARTICLE_SCORE_CATEGORY, CATEGORY_ORDER,
                                             RANKING_SCORE_CATEGORY,
                                             TEMPLATE_SCORE_CATEGORY,
                                             TRANSLATION_SCORE_CATEGORY)
from bots.mobilization_tally.utils import adjust, format_points, username_to_section_title

USERNAME_SECTION_LEVEL = 2
SCORE_SECTION_LEVEL = 3
TOTAL_COLUMN = "总分"
RANKING_SECTION = "排行榜"

# 2026-12-01 起类别改名：`创建周刊` → `创建榜单`（周刊 / U刊 / 不定期刊 / 增刊都算）。
# 页面上可能还留着旧标题的小节，归到新名下：不然排行榜会列出两列、同一行被数两遍。
LEGACY_CATEGORIES = {"创建周刊": "创建榜单"}

# 计分行里的分数：`（+1.50）` / `(+1.5)`；一行里出现多次时求和（上游就支持一行多个）
SCORE_RE = re.compile(r"[(（]\s*\+?\s*([0-9]+(?:\.[0-9]+)?)\s*[)）]")
HEADING_RE = re.compile(r"^(={1,6})\s*(.+?)\s*\1\s*$")
# 页面上的记分行：`#[[页面]]（+1.50）` / `* [[页面|显示名]]（+1.50）`（缩进、`#*:` 都认）
SCORE_LINE_RE = re.compile(r"^(?P<bullet>[#*:]+)\s*\[\[(?P<title>[^\]|]+)(?P<rest>[^\]]*)\]\]")
# 追加时传进来的行还没有列表符号：`[[页面]]（+1.50）`
PLAIN_LINE_RE = re.compile(r"^\s*[#*:]*\s*\[\[(?P<title>[^\]|]+)")
# 空行有意义的地方：整理排版时不能碰
VERBATIM_TAGS = ("<poem", "</poem", "<pre", "</pre", "<nowiki", "</nowiki",
                 "<syntaxhighlight", "</syntaxhighlight")
# 「创建一个页面」类类别：同一个页面只记一行（一页只可能被创建一次）
CREATION_CATEGORY_PREFIX = "创建"

# 分数记在页面上写明的译者名下的类别（见 `presets.translation_annotators`）
TRANSLATION_CATEGORY = TRANSLATION_SCORE_CATEGORY
# 分值会随规则变动的类别：每轮按当前规则重算（评委改过的行不动）
RESCORE_CATEGORIES = (RANKING_SCORE_CATEGORY, ARTICLE_SCORE_CATEGORY,
                      TEMPLATE_SCORE_CATEGORY)


# ---------------------------------------------------------------- 用户名 / 节

def parse_section_title_username(title: str) -> Optional[str]:
    """`-{[[U:人间百态|人间百态]]}-` → `人间百态`；不是用户链接返回 None。

    用链接**目标**判断，显示名只作参考：有人写 `[[U:x|x]]`，也有人写 `[[U:x]]`。
    """
    links = wtp.parse(title or "").wikilinks
    if not links:
        return None
    target = (links[0].title or "").strip()
    lowered = target.lower()
    for prefix in ("user:", "u:"):
        if lowered.startswith(prefix):
            return target[len(prefix):].strip() or None
    return None


def _heading(line: str) -> Optional[Tuple[int, str]]:
    match = HEADING_RE.match(line)
    if not match:
        return None
    return len(match.group(1)), match.group(2).strip()


def _find_section(lines: Sequence[str], level: int, start: int = 0,
                  stop: Optional[int] = None,
                  username: Optional[str] = None,
                  title: Optional[str] = None) -> Optional[Tuple[int, int, int]]:
    """找 `(标题行下标, 正文开始, 正文结束)`；正文到下一个同级或更高级标题为止。"""
    stop = len(lines) if stop is None else stop
    for index in range(start, stop):
        heading = _heading(lines[index])
        if not heading or heading[0] != level:
            continue
        if username is not None and parse_section_title_username(heading[1]) != username:
            continue
        if title is not None and heading[1] != title:
            continue
        end = stop
        for probe in range(index + 1, stop):
            following = _heading(lines[probe])
            if following and following[0] <= level:
                end = probe
                break
        return index, index + 1, end
    return None


# ---------------------------------------------------------------- 计分板

def _sections_by_user(text: str) -> Dict[str, Dict[str, List[Tuple[str, float]]]]:
    """计分板 → `{用户名: {小节标题: [(该行键, 分数), …]}}`（保持行顺序）。"""
    sections: Dict[str, Dict[str, List[Tuple[str, float]]]] = {}
    current: Optional[str] = None
    category: Optional[str] = None
    for line in (text or "").split("\n"):
        heading = _heading(line)
        if heading is not None:
            level, title = heading
            if level == USERNAME_SECTION_LEVEL:
                current = parse_section_title_username(title)
                category = None
                if current:
                    sections.setdefault(current, {})
                continue
            if level <= USERNAME_SECTION_LEVEL:             # 其他二级节：不再是某个人的
                current, category = None, None
                continue
            category = title if (level == SCORE_SECTION_LEVEL and current) else None
            if category is not None:
                sections[current].setdefault(category, [])
            continue
        if current is None or category is None:
            continue
        key = line.strip().lstrip("#*").strip()
        for match in SCORE_RE.finditer(line):
            sections[current][category].append((key, float(match.group(1))))
    return sections


def collect_scores(text: str) -> Dict[str, Dict[str, float]]:
    """计分板文本 → `{用户名: {类别: 分数}}`（只统计 `== 用户 ==` / `=== 类别 ===` 里的 `（+X）`）。

    手写的行与机器人写的一样处理：评委直接在页面上改分、加行都会被算进总分。

    改名前的旧标题（`创建周刊`）归到现用名（`创建榜单`）名下。同一个人的两个小节里
    出现**同一行**时只算一次——2026-12-01 的计分板上 `人间百态` 就有过这种情况
    （`#[[周刊UTAU排行榜62]]（+25.00）` 在 `创建榜单` 与 `创建周刊` 里各写了一遍，
    简单相加会变成 50 分）。
    """
    scores: Dict[str, Dict[str, float]] = {}
    for user, sections in _sections_by_user(text).items():
        merged: Dict[str, float] = {}
        seen: Dict[str, set] = {}
        # 现用名的小节先算（同一个小节里的重复行照旧累加：一个页面翻译两次就有两行）；
        # 旧标题的小节随后补，只补那些在前者里没出现过的行。
        ordered = ([name for name in sections if name not in LEGACY_CATEGORIES]
                   + [name for name in sections if name in LEGACY_CATEGORIES])
        for name in ordered:
            target = LEGACY_CATEGORIES.get(name, name)
            keys = seen.setdefault(target, set())
            merged.setdefault(target, 0.0)
            for key, value in sections[name]:
                if name in LEGACY_CATEGORIES and key and key in keys:
                    continue
                if key:
                    keys.add(key)
                merged[target] += value
        scores[user] = merged
    return scores


def ranking_columns(scores: Dict[str, Dict[str, float]]) -> List[str]:
    """固定 7 列在前，页面里多出来的类别按出现顺序追加。"""
    columns = list(CATEGORY_ORDER)
    for user in scores.values():
        for name in user:
            if name not in columns:
                columns.append(name)
    return columns


def _cell(value: float) -> str:
    return format_points(value)


def render_ranking(scores: Dict[str, Dict[str, float]]) -> str:
    """把分数渲染成 `wikitable sortable`（按总分降序，同分按用户名）。"""
    columns = ranking_columns(scores)
    totals = {name: 0.0 for name in [*columns, TOTAL_COLUMN]}
    rows: List[str] = []
    order = sorted(scores, key=lambda user: (-adjust(sum(scores[user].values())), user))
    for rank, user in enumerate(order, start=1):
        values = []
        for name in columns:
            value = scores[user].get(name, 0.0)
            totals[name] += value
            values.append(_cell(value))
        total = adjust(sum(scores[user].values()))
        totals[TOTAL_COLUMN] += total
        rows.append(f"| {rank} || -{{[[U:{user}|{user}]]}}- || "
                    + " || ".join([*values, _cell(total)]))

    table = ["{| class=\"wikitable sortable\"", "|-",
             "! 排名 !! 用户名 !! " + " !! ".join([*columns, TOTAL_COLUMN])]
    for row in rows:
        table.extend(["|-", row])
    table.extend(["|- class=\"sortbottom\"",
                  "! 总和 !! !! " + " !! ".join(_cell(totals[name])
                                                for name in [*columns, TOTAL_COLUMN]),
                  "|}"])
    return "\n".join(table)


def set_section_body(text: str, level: int, title: str, body: str) -> str:
    """把 `level` 级、标题为 `title` 的节的正文换成 `body`；没有这个节就追加到末尾。"""
    lines = (text or "").split("\n")
    found = _find_section(lines, level, title=title)
    if found is None:
        equal = "=" * level
        stripped = (text or "").rstrip("\n")
        return f"{stripped}\n\n{equal} {title} {equal}\n{body}\n"
    start, body_start, body_end = found
    new_lines = lines[:body_start] + ["", *body.split("\n"), ""] + lines[body_end:]
    return "\n".join(new_lines)


def rebuild_ranking(ranking_text: str, scoreboard_text: str) -> str:
    """由计分板文本重建排行榜页面（保留导语与其他节）。"""
    scores = collect_scores(scoreboard_text)
    return tighten_layout(
        set_section_body(ranking_text, USERNAME_SECTION_LEVEL, RANKING_SECTION,
                         render_ranking(scores)))


# ---------------------------------------------------------------- 追加记分行

def _find_category(lines: List[str], start: int, stop: int,
                   category: str) -> Optional[Tuple[int, int, int]]:
    """找某个类别小节：先按现用名，再试改名前的旧标题（见 ``LEGACY_CATEGORIES``）。"""
    names = [category] + [old for old, new in LEGACY_CATEGORIES.items() if new == category]
    for name in names:
        found = _find_section(lines, SCORE_SECTION_LEVEL, start=start, stop=stop,
                              title=name)
        if found is not None:
            return found
    return None


def _normalise_category_sections(lines: List[str], body_start: int, body_end: int,
                                 category: str) -> Optional[Tuple[int, int, int]]:
    """把「同一类别的多个小节」并成一个，并把旧标题改成现用名。

    改名前的 `=== 创建周刊 ===` 若与 `=== 创建榜单 ===` 并存，分数会被算两遍、页面上
    也会出现两个含义相同的小节（2026-12-01 的计分板上 `人间百态` 就是这样）。
    保留最靠前的那个小节，其余小节里没重复的行搬到它末尾，然后整段删掉。
    """
    names = {category} | {old for old, new in LEGACY_CATEGORIES.items() if new == category}
    spans = []
    for name in names:
        found = _find_section(lines, SCORE_SECTION_LEVEL, start=body_start, stop=body_end,
                              title=name)
        if found is not None:
            spans.append(found)
    if not spans:
        return None
    spans.sort()
    keep_head, keep_start, keep_end = spans[0]

    existing = {line.strip().lstrip("#*").strip() for line in lines[keep_start:keep_end]}
    payload: List[str] = []
    for head, start, end in spans[1:]:
        for line in lines[start:end]:
            key = line.strip().lstrip("#*").strip()
            if not key or key in existing:
                continue
            existing.add(key)
            payload.append("#" + key)
    # 从后往前删：前面小节的下标才不会失效
    for head, start, end in reversed(spans[1:]):
        tail = end
        while tail < len(lines) and not lines[tail].strip():
            tail += 1
        del lines[head:tail]
    if payload:
        insert_at = keep_end
        while insert_at > keep_start and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines[insert_at:insert_at] = payload
    heading = _heading(lines[keep_head])
    if heading and heading[1] != category:
        lines[keep_head] = (f"{'=' * SCORE_SECTION_LEVEL} {category} "
                            f"{'=' * SCORE_SECTION_LEVEL}")
    # 删过行之后行数变少，搜索范围要跟着收窄
    return _find_section(lines, SCORE_SECTION_LEVEL, start=body_start,
                         stop=min(body_end, len(lines)), title=category)


def _add_lines_to_category(lines: List[str], user: str, category: str,
                           new_lines: Sequence[str],
                           redirects: Optional[Dict[str, str]] = None) -> int:
    """给某个用户的某个类别追加 `#...` 行，返回实际新增条数（整行相同则跳过）。

    「创建…」类别里同一个页面**只记一行**：`--refresh` 重扫历史时，同一页面的分值
    可能变了（比如有效字节的算法修正过），那会变成第二行、把分数算两遍。
    """
    found = _find_section(lines, USERNAME_SECTION_LEVEL, username=user)
    if found is None:
        lines.extend(["", f"{'=' * USERNAME_SECTION_LEVEL} "
                           f"{username_to_section_title(user)} "
                           f"{'=' * USERNAME_SECTION_LEVEL}"])
        found = _find_section(lines, USERNAME_SECTION_LEVEL, username=user)
    _, body_start, body_end = found

    inside = _find_category(lines, body_start, body_end, category)
    if inside is None:
        lines[body_end:body_end] = ["", f"{'=' * SCORE_SECTION_LEVEL} {category} "
                                        f"{'=' * SCORE_SECTION_LEVEL}"]
        found = _find_section(lines, USERNAME_SECTION_LEVEL, username=user)
        _, body_start, body_end = found
        inside = _find_category(lines, body_start, body_end, category)
    inside = _normalise_category_sections(lines, body_start, body_end, category) or inside
    _, cat_start, cat_end = inside

    existing = {line.strip().lstrip("#*").strip() for line in lines[cat_start:cat_end]}
    pages = {_resolve_title(title, redirects)
             for title in (_line_title(line) for line in lines[cat_start:cat_end])
             if title}
    added = 0
    payload = []
    for line in new_lines:
        key = line.strip().lstrip("#*").strip()
        if not key or key in existing:
            continue
        title = _line_title(line)
        page = _resolve_title(title, redirects) if title else None
        if _is_creation_category(category) and _line_score(key) == 0:
            continue                          # 0 分的「创建」行没有意义
        if page and _is_creation_category(category) and page in pages:
            continue                          # 这一页已经记过了
        existing.add(key)
        if page:
            pages.add(page)
        payload.append("#" + key)
        added += 1
    if payload:
        # 追加到该类别正文的末尾（去掉尾部空行再补一个空行）
        insert_at = cat_end
        while insert_at > cat_start and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines[insert_at:insert_at] = payload
        if insert_at + len(payload) < len(lines):
            lines[insert_at + len(payload):insert_at + len(payload)] = [""]
    return added


def _line_title(line: str) -> Optional[str]:
    """`#[[页面]]（+1.50）` → `页面`；不是记分行返回 None。

    既要认页面上已经写好的行（带 `#` / `*`），也要认还没加符号的新行。
    """
    stripped = (line or "").strip()
    match = SCORE_LINE_RE.match(stripped) or PLAIN_LINE_RE.match(stripped)
    return match.group("title").strip() if match else None


def _resolve_title(title: str, redirects: Optional[Dict[str, str]]) -> str:
    """顺着重定向表走到真正承载内容的页面（`A→B→C` 取 `C`，防环）。"""
    if not redirects:
        return title
    name = title
    for _ in range(8):
        target = redirects.get(name)
        if not target or target == name:
            break
        name = target
    return name


def _retitle_line(line: str, title: str) -> str:
    """把记分行里的链接标题换成 `title`，缩进、列表符号、分数原样保留。"""
    stripped = line.strip()
    match = SCORE_LINE_RE.match(stripped)
    if not match:
        return line
    indent = line[:len(line) - len(line.lstrip())]
    return (indent + stripped[:match.start("title")] + title
            + stripped[match.end("title"):])


def _is_creation_category(category: str) -> bool:
    return (category or "").startswith(CREATION_CATEGORY_PREFIX)


def _line_score(line: str) -> float:
    return sum(float(match.group(1)) for match in SCORE_RE.finditer(line or ""))


def _set_line_score(line: str, points: float) -> str:
    """把记分行里的第一个 `（+X.XX）` 换掉，缩进、列表符号、别名原样保留。"""
    match = SCORE_RE.search(line or "")
    if not match:
        return line
    return (line[:match.start()] + f"（+{format_points(points)}）" + line[match.end():])


def existing_score_keys(text: str) -> set:
    """`{(用户名, 类别, 页面)}`——页面上已有的记分行，给「按署名补分」去重用。

    `（+0.00）` 的行不算：那种行本来就会被删掉，不该挡住同一页的正确分值。
    """
    keys = set()
    for user, sections in _sections_by_user(text).items():
        for name, rows in sections.items():
            category = LEGACY_CATEGORIES.get(name, name)
            for key, score in rows:
                if not score:
                    continue
                title = _line_title(key)
                if title:
                    keys.add((user, category, title))
    return keys


def drop_known_additions(additions: Dict[str, Dict[str, Sequence[str]]], text: str,
                         redirects: Optional[Dict[str, str]] = None,
                         users: Optional[Sequence[str]] = None):
    """全量重扫时用：只保留页面上还没有的记分行，返回 `(剩下的行, 丢掉的行数)`。

    重扫历史时会按**现在的**字节口径重算同一次编辑，数字与当年写下的略有出入
    （`东京真中` 的「内容扩充」就算出了 +4.88 和 +4.76 两个值）；直接追加会给同一次
    编辑记两行，分数翻倍。所以按「人 + 类别 + 页面」跳过已有的行，已经在页面上的
    分值留给评委或 `rescore_lines` 处理。

    `users` 给出时只过滤这几个人（增量运行里只有进度文件缺失的人需要全量重扫）。
    """
    existing: Dict[Tuple[str, str], set] = {}
    for user, category, title in existing_score_keys(text):
        existing.setdefault((user, category), set()).add(_resolve_title(title, redirects))
    scope = set(users) if users is not None else None
    kept: Dict[str, Dict[str, List[str]]] = {}
    dropped = 0
    for user, categories in additions.items():
        for category, lines in categories.items():
            for line in lines:
                title = _line_title(line)
                page = _resolve_title(title, redirects) if title else None
                if (scope is None or user in scope) and page \
                        and page in existing.get((user, category), set()):
                    dropped += 1
                    continue
                kept.setdefault(user, {}).setdefault(category, []).append(line)
    return kept, dropped


def relocate_translation_lines(lines: List[str],
                               credits: Optional[Dict[str, Sequence[str]]] = None,
                               redirects: Optional[Dict[str, str]] = None) -> int:
    """把「歌词翻译」的记分行搬到页面上写明的译者名下，返回改动行数。

    `credits` 是 `{页面: [报名者里的译者…]}`。名单里有这一页、而这一行记在别人名下
    （`肠肝胆` 就是：页面写的是月隐夜色，编辑摘要却是 Zhoumou 写的「翻译歌词」），
    就把这行删掉、记到译者名下——译者那边已经有同一页的行时不再重复加，
    所以同一轮里跑两次、或者每小时跑一轮都不会翻倍。
    """
    if not credits:
        return 0
    changes = 0
    moved: List[Tuple[str, str]] = []
    for user in _usernames(lines):
        found = _find_section(lines, USERNAME_SECTION_LEVEL, username=user)
        if found is None:
            continue
        _, body_start, body_end = found
        inside = _find_section(lines, SCORE_SECTION_LEVEL, start=body_start,
                              stop=body_end, title=TRANSLATION_CATEGORY)
        if inside is None:
            continue
        _, start, end = inside
        drop: List[int] = []
        for index in range(start, min(end, len(lines))):
            title = _line_title(lines[index])
            if title is None:
                continue
            page = _resolve_title(title, redirects)
            declared = credits.get(page) or credits.get(title)
            if not declared or user in declared:
                continue
            drop.append(index)
            key = _retitle_line(lines[index], page).strip().lstrip("#*").strip()
            for name in declared:
                moved.append((name, key))
        for index in reversed(drop):
            del lines[index]
            changes += 1
        if drop:
            _drop_empty_category(lines, user)
    for user, key in moved:
        changes += _add_lines_to_category(lines, user, TRANSLATION_CATEGORY, [key],
                                         redirects)
    return changes


def _drop_empty_category(lines: List[str], user: str,
                         category: str = TRANSLATION_CATEGORY) -> None:
    """删光了记分行之后，把空掉的 `=== 类别 ===` 小节连标题一起去掉。"""
    found = _find_section(lines, USERNAME_SECTION_LEVEL, username=user)
    if found is None:
        return
    _, body_start, body_end = found
    inside = _find_section(lines, SCORE_SECTION_LEVEL, start=body_start,
                           stop=body_end, title=category)
    if inside is None:
        return
    head, start, end = inside
    if any(line.strip() for line in lines[start:end]):
        return
    tail = end
    while tail < len(lines) and not lines[tail].strip():
        tail += 1
    del lines[head:tail]


def rescore_lines(lines: List[str], want, recorded=None, seed_categories=(),
                  seed_pages=()):
    """按当前规则重算 `RESCORE_CATEGORIES` 里**机器人自己写的**行。

    `want(类别, 页面, 记录) -> (分数, revid) | None` 由调用方给（可能联网）。
    `recorded` 是 `{类别: {页面: {"points": 分数, "revid": …}}}`，记录**机器人上一轮
    写进去的分数**：

    * 记录值和页面上的值一致 → 这一行还是机器人写的、没人碰过 → 按当前规则重算，
      需要就改写；
    * 记录值和页面上的值不同 → 评委手改过 → **不动**；
    * 还没有记录 → 来路不明（多半是评委手工加/改的）→ **也不动**，
      只在日志里报个数，提示「要重算就删掉那一行」。

    `seed_categories` / `seed_pages` 是一次性维护用的例外（命令行 `--seed-rescore 类别`
    / `--seed-only-page 页面`）：列出的一类里连「没有记录」的行也按当前规则重算并补上记录，
    用来把历史遗留的错值纠正一次。**要给 `seed_pages`**：整类放开会把评委手工加的行
    一起重算（2026-12-08 试跑时 `Una-Chance!` 那两行就被改掉了）。日常运行两个参数都不带，
    评委改过的行仍然受保护。

    规则不变时重算出来的值与现值相同，所以每轮跑一遍不会产生编辑；规则变了也只影响
    机器人自己写的那部分，评委的分值永远优先（2026-12-06 用户要求）。

    返回 `(改动行数, 新记录, 没有记录的行数)`。
    """
    recorded = {name: dict(items) for name, items in (recorded or {}).items()}
    seed = set(seed_categories or ())
    only = set(seed_pages or ())
    changes = 0
    unrecorded = 0
    for user in _usernames(lines):
        found = _find_section(lines, USERNAME_SECTION_LEVEL, username=user)
        if found is None:
            continue
        _, body_start, body_end = found
        category: Optional[str] = None
        drop: List[Tuple[int, str]] = []
        for index in range(body_start, min(body_end, len(lines))):
            heading = _heading(lines[index])
            if heading is not None:
                category = heading[1] if heading[0] == SCORE_SECTION_LEVEL else None
                continue
            if category not in RESCORE_CATEGORIES:
                continue
            title = _line_title(lines[index])
            if title is None:
                continue
            current = _line_score(lines[index])
            record = recorded.get(category, {}).get(title)
            if record is None:
                if category not in seed or (only and title not in only):
                    unrecorded += 1
                    continue
            elif abs(record.get("points", 0.0) - current) > 1e-9:
                continue                        # 评委改过这一行，别碰
            result = want(category, title, record)
            if result is None:
                continue
            points, revid = result
            recorded.setdefault(category, {})[title] = {"points": points, "revid": revid}
            if category == TEMPLATE_SCORE_CATEGORY and abs(points) <= 1e-9:
                # 大家族模板重算成 0 分说明它自己一个作品都没列（只转写了年份子页，
                # 子页各有一行），这一行是重复计分，删掉而不是留个 ＋0.00
                drop.append((index, category))
                continue
            if abs(points - current) > 1e-9:
                lines[index] = _set_line_score(lines[index], points)
                changes += 1
        for index, category in reversed(drop):
            del lines[index]
            changes += 1
        if drop:
            for category in {name for _, name in drop}:
                _drop_empty_category(lines, user, category)
    return changes, recorded, unrecorded


def normalise_score_lines(lines: List[str],
                          redirects: Optional[Dict[str, str]] = None) -> int:
    """整理各用户小节里的记分行，返回改动了几行。

    三件事，都很保守：

    1. **重定向折到目标页**：`#[[大江戸フラワー]]（+1.50）` 改写成
       `#[[大江户之花]]（+1.50）`——原名只是标题翻译留下的重定向，不是另一个条目。
    2. **同一个页面只算一次**：「创建…」类别里按折过的页面名去重（一页只可能被创建
       一次，出现两行必是重复计分：改名/移动之后重扫、标题翻译都会造成这种情况）；
       其他类别只去掉**完全相同**的行（翻译两次是合法的，两行分数一般不同）。
    3. **`（+0.00）` 的行删掉**：「创建…」里算出 0 分说明机器人的字节数算塌了，
       留着只会误导。
    """
    changes = 0
    for user in _usernames(lines):
        found = _find_section(lines, USERNAME_SECTION_LEVEL, username=user)
        if found is None:
            continue
        _, body_start, body_end = found
        category: Optional[str] = None
        seen_exact: set = set()
        seen_pages: set = set()
        drop: List[int] = []
        for index in range(body_start, min(body_end, len(lines))):
            heading = _heading(lines[index])
            if heading is not None:
                category = heading[1] if heading[0] == SCORE_SECTION_LEVEL else None
                seen_exact, seen_pages = set(), set()
                continue
            if category is None:
                continue
            title = _line_title(lines[index])
            if title is None:
                continue
            target = _resolve_title(title, redirects)
            if target != title:
                lines[index] = _retitle_line(lines[index], target)
                changes += 1
            key = lines[index].strip()
            page = _resolve_title(target, redirects)
            if _is_creation_category(category):
                if _line_score(key) == 0 or page in seen_pages:
                    drop.append(index)
                    continue
                seen_pages.add(page)
            else:
                if key in seen_exact:
                    drop.append(index)
                    continue
                seen_exact.add(key)
        for index in reversed(drop):
            del lines[index]
            changes += 1
    return changes


def tighten_layout(text: str) -> str:
    """整理排版：连续空行压成一个、去掉末尾空行。

    机器人以前每轮都会给同一小节多加一个空行（`_add_lines_to_category` 只挪插入点、
    不删旧空行），几轮下来就堆了 3–4 个，被人手动清过（`diff 287836 → 287908`）。
    这个 pass 把那次的清理变成常态。`<poem>` / `<pre>` / `<nowiki>` 这类块里的空行
    有意义，整块跳过。
    """
    result: List[str] = []
    verbatim = False
    for line in (text or "").split("\n"):
        lowered = line.lower()
        if any(tag in lowered for tag in VERBATIM_TAGS):
            if any(opener in lowered for opener in ("<poem", "<pre", "<nowiki",
                                                    "<syntaxhighlight")):
                verbatim = True
            if any(closer in lowered for closer in ("</poem", "</pre", "</nowiki",
                                                    "</syntaxhighlight")):
                verbatim = False
            result.append(line)
            continue
        if not verbatim and not line.strip() and (not result or not result[-1].strip()):
            continue                         # 上一个也是空行：这条丢掉
        result.append(line)
    while result and not result[-1].strip():
        result.pop()
    if not result:
        return ""
    return "\n".join(result) + "\n"


def _usernames(lines: Sequence[str]) -> List[str]:
    """计分板里出现过的用户名（按出现顺序）。"""
    names: List[str] = []
    for line in lines:
        heading = _heading(line)
        if heading and heading[0] == USERNAME_SECTION_LEVEL:
            name = parse_section_title_username(heading[1])
            if name and name not in names:
                names.append(name)
    return names


def _normalise_legacy_sections(lines: List[str]) -> None:
    """把所有用户的旧标题小节并到现用名下（即使这一轮没有新行也要做）。"""
    for target in dict.fromkeys(LEGACY_CATEGORIES.values()):
        for user in _usernames(lines):
            found = _find_section(lines, USERNAME_SECTION_LEVEL, username=user)
            if found is None:
                continue
            _, body_start, body_end = found
            _normalise_category_sections(lines, body_start, body_end, target)


def add_score_lines(scoreboard_text: str,
                    additions: Dict[str, Dict[str, Sequence[str]]],
                    redirects: Optional[Dict[str, str]] = None,
                    credits: Optional[Dict[str, Sequence[str]]] = None) -> Tuple[str, int]:
    """把 `{用户名: {类别: [行]}}` 追加进计分板文本，返回 `(新文本, 新增行数)`。

    只追加、不删除也不改顺序；已经存在的同一行会被跳过（重跑不会翻倍）。
    每轮还顺手做几件清理（这一轮没有新行时也会做，否则页面上会一直留着）：

    * 改名前的旧标题小节（`创建周刊`）并进现用名（`创建榜单`）；
    * 记分行里的重定向折到目标页、同一页面只算一次、`（+0.00）` 的行删掉
      （见 ``normalise_score_lines``，`redirects` 由调用方查好传进来）；
    * 「歌词翻译」的行按页面上的译者署名归位（见 ``relocate_translation_lines``，
      `credits` 由调用方查好传进来）；
    * 连续空行压成一个（见 ``tighten_layout``）。

    按规则重算已有分值放在追加**之后**（``rescore_scoreboard``）。
    """
    lines = (scoreboard_text or "").split("\n")
    _normalise_legacy_sections(lines)
    # 先清一遍再追加：`（+0.00）`、重定向重复行若还留在页面上，「同一页面只记一行」
    # 会把正确的行也挡在门外（Pinata 重算成 23.53 时就是这样被 0.00 那行挡住的）。
    normalise_score_lines(lines, redirects)
    relocate_translation_lines(lines, credits, redirects)
    total_added = 0
    for user, categories in additions.items():
        for category in [*CATEGORY_ORDER,
                         *[name for name in categories if name not in CATEGORY_ORDER]]:
            new_lines = categories.get(category)
            if not new_lines:
                continue
            total_added += _add_lines_to_category(lines, user, category, new_lines,
                                                  redirects)
    normalise_score_lines(lines, redirects)
    text = tighten_layout("\n".join(lines))
    return text, total_added


def score_targets(scoreboard_text: str) -> List[str]:
    """计分板上所有记分行指向的页面标题（去重、保序）——查重定向时用。"""
    titles: List[str] = []
    for line in (scoreboard_text or "").split("\n"):
        title = _line_title(line)
        if title and title not in titles:
            titles.append(title)
    return titles


def category_titles(text: str, category: str) -> List[str]:
    """计分板里某个类别下的所有页面标题（去重、保序）。

    给「按译者署名归位」找候选页用：光看本轮窗口内的编辑不够，页面上早就写着的
    `歌词翻译` 行（`肠肝胆` 那行）也要一起核对。
    """
    titles: List[str] = []
    for sections in _sections_by_user(text).values():
        for name, rows in sections.items():
            if LEGACY_CATEGORIES.get(name, name) != category:
                continue
            for key, _ in rows:
                title = _line_title(key)
                if title and title not in titles:
                    titles.append(title)
    return titles


def rescore_scoreboard(text: str, want, recorded=None, seed_categories=(),
                       seed_pages=()):
    """`rescore_lines` 的整页版本，返回 `(新文本, 改动行数, 新记录, 没有记录的行数)`。"""
    lines = (text or "").split("\n")
    changes, recorded, unrecorded = rescore_lines(lines, want, recorded, seed_categories,
                                                  seed_pages)
    if not changes:
        return text, 0, recorded, unrecorded
    return tighten_layout("\n".join(lines)), changes, recorded, unrecorded
