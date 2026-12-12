"""维护 [[Vocawiki:动员令/2027年冬/计分板]] 与 [[…/排行榜]]。

按 `/计分板` 页面上那张说明表格约定的方式识别得分点（新建 / 移动 / 编辑摘要关键字），
再把每个人的得分写进计分板、把汇总写进排行榜。

    python -m bots.mobilization_tally                     # 预演：只打印，不写维基
    python -m bots.mobilization_tally --out-dir output/x   # 预演 + 把两个页面写成文件
    python -m bots.mobilization_tally --write              # 真正写回维基

活动窗口是 2026-12-01 00:00 ~ 2027-02-15 23:59（+0800）；窗口外脚本直接退出，
所以 cron 可以一直挂着，到点自然开始。`--ignore-window` 用于预演：完全不管窗口，
抓到的编辑全算（活动还没开始时想看效果就靠它）。
"""
from __future__ import annotations

import argparse
import pickle
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import pywikibot
from pywikibot import Page
from pywikibot.exceptions import EditConflictError

from bots.mobilization_tally.presets import (ARTICLE_SCORE_CATEGORY,
                                             RANKING_SCORE_CATEGORY,
                                             TEMPLATE_SCORE_CATEGORY,
                                             TRANSLATION_KEYWORDS,
                                             TRANSLATION_SCORE_CATEGORY,
                                             article_creation_points,
                                             creation_timestamp, get_preset,
                                             is_imported_creation, ranking_points,
                                             scored_line, template_creation_points,
                                             translation_annotators,
                                             translation_points, _translated_bytes)
from bots.mobilization_tally.update_scoreboard import (add_score_lines, category_titles,
                                                       collect_scores, drop_known_additions,
                                                       existing_score_keys,
                                                       rebuild_ranking, rescore_scoreboard,
                                                       score_targets)
from bots.mobilization_tally.utils import (CST, adjust, format_points, link_titles,
                                          set_site)

TARGET_DEFAULT = "Vocawiki:动员令/2027年冬"
STATE_PATH = Path("data/vj2027winter_mobilization.pickle")

EVENT_START = datetime(2026, 12, 1, 0, 0, tzinfo=CST)
EVENT_END = datetime(2027, 2, 15, 23, 59, tzinfo=CST)
# 早于任何维基编辑的时间点：`--ignore-window` 时当作窗口起点
ANY_TIME = datetime(1970, 1, 1, tzinfo=CST)

SIGNUP_SUFFIX = "/报名"
SCOREBOARD_SUFFIX = "/计分板"
RANKING_SUFFIX = "/排行榜"

SCOREBOARD_SUMMARY = "更新计分板"
RANKING_SUMMARY = "更新排行榜"

DEFAULT_EDIT_LIMIT = 500
EVENT_START_KEY = "__EVENT_START"
# 机器人上一轮写进计分板的分值：`{类别: {页面: {"points": 分数, "revid": …}}}`。
# 用来区分「机器人自己写的值」和「评委手改过的值」——只有前者能被按规则重算。
RESCORED_KEY = "__RESCORED"


# ---------------------------------------------------------------- 小工具

def parse_time(value: Optional[str]) -> Optional[datetime]:
    """`2026-12-01` / `2026-12-01T00:00:00+08:00` → 带时区的 datetime（默认东八区）。"""
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=CST)
    return parsed.astimezone(CST)


def participants(site, target: str) -> List[str]:
    """报名区里的用户名（`*-{[[U:某某]]}-` 这种链接），去重保序。"""
    text = Page(site, target + SIGNUP_SUFFIX).text or ""
    result: List[str] = []
    for title in link_titles(text):
        lowered = title.lower()
        if lowered.startswith("user:"):
            name = title[len("user:"):].strip()
        elif lowered.startswith("u:"):
            name = title[len("u:"):].strip()
        else:
            continue
        if name and name not in result:
            result.append(name)
    return result


def parse_timestamp(value) -> Optional[datetime]:
    """把各种时间戳统一成东八区 datetime。

    认三种：`datetime`、pywikibot 11 起的 ISO 字符串（旧版是 `Timestamp` 对象）、
    以及进度文件里存的 **Unix 秒数**（`datetime.timestamp()` 的 float）。最后这种
    以前解析不出来，于是每轮都从活动开始重扫——`since` 落回窗口起点，同一次编辑会
    因为字节口径变了再记一行（2026-12-06 就是靠这个把「内容扩充」记成了两倍）。
    """
    if isinstance(value, datetime):
        return value.astimezone(CST) if value.tzinfo else value.replace(tzinfo=CST)
    if not value:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value), CST)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(CST) if parsed.tzinfo else parsed.replace(tzinfo=CST)


def user_contributions(site, username: str, limit: int = DEFAULT_EDIT_LIMIT) -> List[dict]:
    """最近 `limit` 笔编辑，转成计分规则认识的形状（按时间正序）。

    ⚠️ pywikibot 11 起 `site.usercontribs()` 给的 `timestamp` 是 **ISO 字符串**
    （旧版是 `Timestamp` 对象），这里统一解析成 datetime——不解析的话时间比较
    会让每一条都落空（2026-11-21 实测：500 笔编辑一条都没进窗口）。
    """
    rows = []
    for item in site.usercontribs(user=username, total=limit):
        rows.append({
            "page": Page(site, item["title"]),
            "title": item["title"],
            "user": username,
            "ns": item["ns"],
            "timestamp": parse_timestamp(item.get("timestamp")),
            "new": "new" in item,
            "minor": "minor" in item,
            "comment": item.get("comment") or "",
            "revid": item.get("revid"),
        })
    rows.sort(key=lambda row: row["timestamp"] or datetime.min.replace(tzinfo=CST))
    return rows


def load_state(path: Path) -> Dict:
    try:
        with Path(path).open("rb") as handle:
            data = pickle.load(handle)
    except (OSError, pickle.PickleError, EOFError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: Path, state: Dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        pickle.dump(state, handle)


def in_window(stamp, start: datetime, end: datetime) -> bool:
    return start < stamp <= end


def redirect_map(site, titles: Sequence[str]) -> Dict[str, str]:
    """`{旧标题: 重定向目标}`（不含没有重定向的标题）。

    计分板上的链接可能只是标题翻译留下的重定向（`大江戸フラワー` → `大江户之花`），
    同一首歌会因此被记两次。批量查一次 `redirects=1`，50 个一批。
    """
    resolved: Dict[str, str] = {}
    batch: List[str] = []
    for title in dict.fromkeys(title for title in titles if title):
        batch.append(title)
        if len(batch) < 50:
            continue
        resolved.update(_query_redirects(site, batch))
        batch = []
    if batch:
        resolved.update(_query_redirects(site, batch))
    return resolved


def _query_redirects(site, titles: Sequence[str]) -> Dict[str, str]:
    try:
        data = site.simple_request(action="query", titles="|".join(titles),
                                   redirects="1", formatversion="2").submit()
    except Exception as exc:                     # noqa: BLE001  查不到就当没有重定向
        pywikibot.warning(f"查重定向失败（{exc}）")
        return {}
    query = (data or {}).get("query") or {}
    found: Dict[str, str] = {}
    renamed = {item.get("from"): item.get("to")
               for item in (query.get("normalized") or []) + (query.get("converted") or [])}
    for item in query.get("redirects") or []:
        source, target = item.get("from"), item.get("to")
        if not source or not target:
            continue
        for original, renamed_to in renamed.items():
            if renamed_to == source:
                found[original] = target
        found[source] = target
    return found


def _as_datetime(value) -> Optional[datetime]:
    return parse_timestamp(value)


def translation_credits(site, candidates: Sequence[str], users: Sequence[str],
                        window=None) -> Dict[str, dict]:
    """`{页面: {"users": [署名者], "points": 分数, "new_in_window": bool}}`：页面上写明的译者。

    只留**报名者**——署名写了站外的人（或没报名的用户）时谁也不记，免得把分数记到
    参与者以外的人头上。译文有效字节为 0 的页面跳过。正文是批量取的
    （`site.preloadpages`，每批 50 个），一轮多花一两个请求。

    `new_in_window` 表示这页是**活动期内**建立 / 草稿转正的（`window` 是
    `(起, 止)` 两个 datetime）。补分只认这种页：`Poltergeist(Noz.)` 的翻译 2026-07-11
    就在页面里了，Kuukigyo 活动期内一次都没编辑过它，不能因为署名是他就算进去
    （2026-12-08 反馈）。

    这一步解决两类问题：
      * `PANI PANI`：页面写着 Kuukigyo 译的，他却从没编辑过这一页 → 由这里补分；
      * `肠肝胆`：写着月隐夜色译的，Zhoumou 摘要里那句「翻译歌词」不该记给他 →
        `vj_translate` 已经不再记给编辑者，错位的历史行由
        `relocate_translation_lines` 搬走。
    """
    wanted = {name.strip() for name in users if name and name.strip()}
    credits: Dict[str, dict] = {}
    titles = [title for title in dict.fromkeys(candidates) if title]
    if not titles or not wanted:
        return credits
    targets = [Page(site, title) for title in titles]
    try:
        # 消费生成器即可：`preloadpages` 会把正文写回这些 Page 对象（每批 50 个）
        for _ in site.preloadpages(targets, groupsize=50, content=True):
            pass
    except Exception as exc:                     # noqa: BLE001  批量读失败就别硬算
        pywikibot.warning(f"批量读译者署名失败（{exc}）")
        return credits
    for page in targets:
        try:
            text = page.text or ""
        except Exception as exc:                 # noqa: BLE001
            pywikibot.warning(f"{page.title()}：读正文失败（{exc}）")
            continue
        names = [name for name in translation_annotators(text) if name in wanted]
        if not names:
            continue
        points = translation_points(_translated_bytes(text))
        if points <= 0:
            continue
        created, _ = creation_timestamp(page)
        new_in_window = bool(window) and created is not None and in_window(
            parse_timestamp(created), window[0], window[1])
        credits[page.title()] = {"users": names, "points": points,
                                 "new_in_window": new_in_window}
        pywikibot.output(f"  @ 译者署名：{page.title()} → " + "、".join(names)
                         + ("" if new_in_window else "（活动期前就有，不补分）"))
    return credits


def backfill_translation_lines(credits: Dict[str, dict], scoreboard_text: str
                               ) -> Dict[str, Dict[str, List[str]]]:
    """给「署名者名下还没有这一页的翻译行」补分行，返回 `{用户: {类别: [行]}}`。

    `PANI PANI` 这类没有任何人编辑摘要写过「翻译歌词」的页面，只有靠署名才拿得到分。
    已经有行的（`肠肝胆` 搬家之后）不会重复加。多人共同署名时按人数均分。

    **只补活动期内建立 / 转正的页**（`new_in_window`）：活动前就存在的译文不该在
    这次活动里再记一次（`Poltergeist(Noz.)` 的译文 2026-07-11 就有了）。
    """
    existing = existing_score_keys(scoreboard_text)
    additions: Dict[str, Dict[str, List[str]]] = {}
    for title, info in credits.items():
        if not info.get("new_in_window"):
            continue
        names = info.get("users") or []
        points = float(info.get("points") or 0)
        if not names or points <= 0:
            continue
        share = adjust(points / len(names))
        for name in names:
            if (name, TRANSLATION_SCORE_CATEGORY, title) in existing:
                continue
            additions.setdefault(name, {}).setdefault(
                TRANSLATION_SCORE_CATEGORY, []).append(scored_line(title, share))
    return additions


def rescore_want(site):
    """`rescore_scoreboard` 用的回调：按当前规则算「创建榜单」「创建大家族模板」「创建P主…」。

    榜单看标题表（不联网）；大家族模板要展开模板、查一次链接存在性；P主条目看进入
    主命名空间那一版（`creation_revision`）。其它类别不重算——创建歌曲 1.5 分、
    注音 0.2 分是常数。
    """
    def want(category: str, title: str, record: Optional[dict]):
        if category == RANKING_SCORE_CATEGORY:
            return ranking_points(title), None
        if category == TEMPLATE_SCORE_CATEGORY:
            # 蓝链不足 2 个 → 规则上不记分，返回 0 让 rescore 把这一行删掉：
            # 父模板只转写年份子页时就是这样，留着 +62.00 是重复计分（2026-12-12 反馈）
            result = template_creation_points(Page(site, title))
            return (0.0, None) if result is None else result
        if category == ARTICLE_SCORE_CATEGORY:
            # 「创建」按进入主命名空间那一版算（草稿转正的页面用移动那一版）
            return article_creation_points(Page(site, title))
        return None
    return want


def collect_additions(contributions: Sequence[dict], preset,
                      since: datetime, until: datetime) -> Dict[str, List[str]]:
    """跑一遍所有计分项，返回 `{类别: [计分行]}`（按时间顺序）。"""
    additions: Dict[str, List[str]] = {}
    for contribution in contributions:
        stamp = _as_datetime(contribution.get("timestamp"))
        if stamp is None or not in_window(stamp, since, until):
            continue
        if contribution.get("new") and is_imported_creation(contribution.get("comment")):
            # 日志里说明一句，免得有人翻着看「这条明明新建了怎么没分」
            pywikibot.output(f"  - 搬运/导入不算创建：{contribution.get('title')}")
        for category, score in preset.items():
            try:
                line = score(contribution)
            except Exception as exc:                    # noqa: BLE001  单条失败不能中断整轮
                pywikibot.error(f"{contribution.get('title')} 的「{category}」判定失败：{exc}")
                continue
            if line:
                additions.setdefault(category, []).append(line)
                pywikibot.output(f"  + [{category}] {line}")
    return additions


def save_page(site, title: str, text: str, summary: str) -> bool:
    """内容有变化才保存；编辑冲突时重读一次再写。"""
    page = Page(site, title)
    original = page.text or ""
    if original.strip() == (text or "").strip():
        pywikibot.output(f"{title}：没有变化，跳过")
        return False
    for attempt in (1, 2):
        try:
            page.text = text
            page.save(summary=summary, minor=True, bot=True, tags="Bot")
            pywikibot.output(f"{title}：已保存")
            return True
        except EditConflictError:
            if attempt == 2:
                raise
            pywikibot.warning(f"{title}：编辑冲突，重读后再写")
            page = Page(site, title)
            page.text = text
    return False


def write_preview(out_dir: Path, ranking: str, scoreboard: str) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, text in (("排行榜.wikitext", ranking), ("计分板.wikitext", scoreboard)):
        (out_dir / name).write_text(text, encoding="utf-8")
    pywikibot.output(f"预览已写入 {out_dir}（排行榜.wikitext / 计分板.wikitext）")


# ---------------------------------------------------------------- 主流程

def run_once(site, target: str = TARGET_DEFAULT, write: bool = False,
             out_dir: Optional[str] = None, state_path: Path = STATE_PATH,
             edit_limit: int = DEFAULT_EDIT_LIMIT,
             event_start: Optional[datetime] = None,
             event_end: Optional[datetime] = None,
             refresh: bool = False, ignore_window: bool = False,
             preset_name: str = "vj2027", now: Optional[datetime] = None,
             seed_rescore: Sequence[str] = (), seed_pages: Sequence[str] = ()) -> int:
    """跑一轮。返回本轮新增的计分行数。

    `seed_rescore` / `seed_pages` 是一次性维护开关（命令行 `--seed-rescore 类别` /
    `--seed-only-page 页面`）：列出的一类里，只把列出的页面中「没有机器人写入记录」
    的历史行按当前规则重算一次并补记录。
    """
    now = now or datetime.now(CST)
    start = event_start or EVENT_START
    end = event_end or EVENT_END
    if ignore_window:
        pywikibot.output("--ignore-window：不看活动窗口，抓到的编辑全算（预演用）。")
        scan_start, scan_end = ANY_TIME, now
    else:
        if now < start:
            pywikibot.output(f"活动还没开始（{start:%Y-%m-%d %H:%M %z}），本轮不处理。")
            return 0
        if now > end:
            pywikibot.output(f"活动已结束（{end:%Y-%m-%d %H:%M %z}），本轮不处理。")
            return 0
        scan_start, scan_end = start, min(now, end)

    set_site(site)
    preset = get_preset(preset_name)
    state = load_state(state_path)
    users = participants(site, target)
    pywikibot.output(f"报名者 {len(users)} 人：" + ("、".join(users) or "（空）"))

    scoreboard_page = Page(site, target + SCOREBOARD_SUFFIX)
    ranking_page = Page(site, target + RANKING_SUFFIX)
    scoreboard_text = scoreboard_page.text or ""
    ranking_text = ranking_page.text or ""
    state.setdefault(EVENT_START_KEY, time.mktime(start.timetuple()))

    additions: Dict[str, Dict[str, List[str]]] = {}
    candidates: List[str] = category_titles(scoreboard_text, TRANSLATION_SCORE_CATEGORY)
    full_scan: List[str] = []
    for username in users:
        stored = None if refresh else _as_datetime(state.get(username))
        since = max(stored or scan_start, scan_start)
        if stored is None:
            full_scan.append(username)
        contributions = user_contributions(site, username, edit_limit)
        pywikibot.output(f"{username}: {len(contributions)} 笔最近编辑，从 {since:%Y-%m-%d %H:%M} 起算")
        found = collect_additions(contributions, preset, since, scan_end)
        if found:
            additions[username] = found
        for contribution in contributions:
            stamp = _as_datetime(contribution.get("timestamp"))
            if stamp is None or not in_window(stamp, since, scan_end):
                continue
            comment = contribution.get("comment") or ""
            if (contribution.get("new") or "移动页面" in comment
                    or any(keyword in comment for keyword in TRANSLATION_KEYWORDS)):
                candidates.append(contribution.get("title") or "")
        state[username] = now.timestamp()

    targets = score_targets(scoreboard_text)
    redirects = redirect_map(site, targets) if targets else {}
    if redirects:
        pywikibot.output("计分板上的重定向: "
                         + "、".join(f"{old} → {new}" for old, new in redirects.items()))
    if full_scan:
        additions, dropped = drop_known_additions(additions, scoreboard_text, redirects,
                                                  users=full_scan)
        if dropped:
            pywikibot.output(f"全量重扫（{len(full_scan)} 人）：{dropped} 行页面上已经有了，跳过"
                             "（同一次编辑不会因为字节口径变了再记一行）")
    # 页面信息栏里写明的译者：分归译者，不归「把译文献上去」的人（见 `vj_translate`）
    credits = translation_credits(site, candidates, users, window=(start, end))
    scoreboard_text, added = add_score_lines(scoreboard_text, additions, redirects,
                                             credits={page: info["users"]
                                                      for page, info in credits.items()})
    backfill = backfill_translation_lines(credits, scoreboard_text)
    if backfill:
        scoreboard_text, added_more = add_score_lines(scoreboard_text, backfill, redirects)
        added += added_more
    recorded = state.get(RESCORED_KEY) or {}
    if isinstance(recorded, dict):
        scoreboard_text, rescored, recorded, unrecorded = rescore_scoreboard(
            scoreboard_text, rescore_want(site), recorded, seed_rescore, seed_pages)
        if rescored:
            pywikibot.output(f"按当前规则重算 {rescored} 行（只动机器人自己写的行）")
        if unrecorded:
            pywikibot.output(f"{unrecorded} 行没有机器人写入记录（多半是评委写的），未重算；"
                             "要让它按规则重算就删掉那一行")
        state[RESCORED_KEY] = recorded
    ranking_text = rebuild_ranking(ranking_text, scoreboard_text)
    scores = collect_scores(scoreboard_text)
    pywikibot.output(f"本轮新增 {added} 行；计分板共 {len(scores)} 人")
    for user, values in sorted(scores.items(),
                               key=lambda item: -adjust(sum(item[1].values()))):
        pywikibot.output(f"  {user}：总分 {format_points(sum(values.values()))}")

    if out_dir:
        write_preview(Path(out_dir), ranking_text, scoreboard_text)

    if write:
        save_page(site, scoreboard_page.title(), scoreboard_text, SCOREBOARD_SUMMARY)
        save_page(site, ranking_page.title(), ranking_text, RANKING_SUMMARY)
        save_state(state_path, state)          # 只在真写过之后推进进度
    else:
        pywikibot.output("预演模式：没有写回维基（加 --write 才会保存）。")
    return added


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="维护 2027 年冬动员令的计分板与排行榜")
    parser.add_argument("--target", default=TARGET_DEFAULT, help="活动主页（子页面按 /计分板 等拼）")
    parser.add_argument("--write", action="store_true", help="真正写回维基")
    parser.add_argument("--dry-run", action="store_true", help="只看结果，不写维基（默认行为）")
    parser.add_argument("--out-dir", help="把两个页面的完整 wikitext 写到这个目录，便于人工核对")
    parser.add_argument("--state", default=str(STATE_PATH), help="增量进度文件")
    parser.add_argument("--event-start", help="覆盖活动开始时间（默认 2026-12-01 00:00 +0800）")
    parser.add_argument("--event-end", help="覆盖活动结束时间（默认 2027-02-15 23:59 +0800）")
    parser.add_argument("--limit", type=int, default=DEFAULT_EDIT_LIMIT,
                        help="每人最多回看多少笔编辑")
    parser.add_argument("--refresh", action="store_true",
                        help="忽略上次进度，从活动开始重新扫（不会重复写行）")
    parser.add_argument("--ignore-window", action="store_true",
                        help="不看活动时间窗口，抓到的编辑全算（预演用）")
    parser.add_argument("--preset", default="vj2027", help="计分规则（目前只有 vj2027）")
    parser.add_argument("--seed-rescore", action="append", default=[], metavar="类别",
                        help="一次性维护：把该类别里没有机器人写入记录的历史行也按当前规则"
                             "重算并补记录（可重复，需配 --seed-only-page）")
    parser.add_argument("--seed-only-page", action="append", default=[], metavar="页面",
                        help="配合 --seed-rescore：只重算这些页面（页面标题，可重复）。"
                             "不给就整类放开——会把评委手工加的行也重算，慎用")
    args = parser.parse_args(argv)

    if args.write and args.dry_run:
        parser.error("--write 与 --dry-run 不能同时用")

    site = pywikibot.Site()
    if args.write:
        if not site.logged_in():
            site.login()
        if not site.logged_in():
            raise RuntimeError("登录失败：请检查 user-config.py 与 user-password.py")

    run_once(site, target=args.target, write=args.write, out_dir=args.out_dir,
             state_path=Path(args.state), edit_limit=args.limit,
             event_start=parse_time(args.event_start), event_end=parse_time(args.event_end),
             refresh=args.refresh, ignore_window=args.ignore_window,
             preset_name=args.preset, seed_rescore=args.seed_rescore,
             seed_pages=args.seed_only_page)


if __name__ == "__main__":
    main()
