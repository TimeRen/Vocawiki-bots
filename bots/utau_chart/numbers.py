# -*- coding: utf-8 -*-
"""《周刊UTAU排行榜》数字 / 权重求解与整页表结构校验（纯函数，无网络、无 Qt）。

从桌面工具 `Vocawiki-create-tool` 的 `utils/chart_recognize.py`（2026-12-03 的 #65 修复版）
移植。核心是站上的计分公式：

* 2008 规则：`得点 = 再生 + 评论×评论权重 + 收藏×20`（收藏权重固定 20）；
* 2023 规则：`得点 = 再生 + 评论×评论权重 + (收藏+点赞)×收藏权重`。

得点只印整数、评论权重只印两位小数，所以「正确」不是唯一等式，而是一个**区间**：
`solve_weight()` 反解出评论权重的可行区间，印刷值落在里面就用印刷值，落在外面就按
区间中值纠正；`verify_row()` 用同一判据判对错 —— 只要存在合理权重能解释这一行，
就不因为「权重那格印错」把整行数字清掉（#64 的根因）。

用户 2026-12-03 的 #65 又补了两件事：抄脏的权重（`×0.94` / `12.92` / `0.9`）统一过
`clean_weight()` 洗成两位小数或丢掉；`merge_table()` / `fill_from_table()` 覆盖数字前先
核对曲名，避免整页表名次读串一位就把整列数字搬到别的曲子上。

字段名与 create-tool 一致，用「榜单」页的中文列名（`本周` / `曲名` / `得点` / …）；
内部键（如 `_表名次`）以下划线开头，不写进条目。

纯后处理层不 import `utils/chart_nico`：翻唱判断从 `bots.utau_chart.text` 取。
"""
from __future__ import annotations

import difflib
import logging
import re
import unicodedata
from typing import Dict, List, Optional, Sequence, Tuple

from .text import core_title, looks_like_cover, title_match_key

# 权重的合理范围（画面上印的那些值都在里面；超出就是读错了）
WEIGHT_BOUNDS = {"评论权重": (0.30, 1.20), "收藏权重": (5.0, 40.0),
                 "再生权重": (0.5, 2.0), "点赞权重": (5.0, 40.0)}
# 校验和的容差：印刷都是整数、权重只印两位小数，所以误差大约「2 + 各列之和的 1%」。
# 用比例（2%）当容差太松：得点 19570 时 2% 是 391，评论权重抄成 1.00（真值 0.93）
# 只差 23，会被漏过去 —— 而这正是用户说的「权重与视频不符」。
SCORE_TOLERANCE = 2.0
SCORE_TOLERANCE_RATE = 0.01

# 评论权重只印两位小数：反解区间与印刷值比较时留一点余量
WEIGHT_MATCH_SLACK = 0.006

NUMBER_FIELDS = ("得点", "再生", "评论", "收藏")
SECTION_EXTRA = "番外"


def clean_weight(value: object, kind: str = "评论权重") -> str:
    """画面/模型抄来的权重 → 干净的两位小数；不可信返回 `""`（用户 2026-12-03 的 #65）。

    #65 的自动结果里出现了 `×0.94`、`12.92`、`6.31` 这类值：`×` 是卡片上印的前缀被
    原样抄了下来，越界值是读花/串行造成的。这里统一：

    * 去掉 `×` / `✕` / `x` / `倍` / 全角字符 / 空格；
    * 解析失败或超出 `WEIGHT_BOUNDS` → 空串（宁可留空让 `solve_weight()` 重算）；
    * 统一成两位小数（站上 `/00` 的写法，`0.9` → `0.90`）。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[×✕✗xXｘＸ*＊\s]", "", text)
    text = text.replace("倍", "").replace("％", "").replace("%", "")
    text = text.strip(":：=＝")
    if not text:
        return ""
    try:
        number = float(text)
    except ValueError:
        return ""
    bounds = WEIGHT_BOUNDS.get(kind)
    if bounds is not None and not bounds[0] <= number <= bounds[1]:
        return ""
    return f"{number:.2f}"


def _clean_row_weights(row: dict) -> None:
    """把一行里的四个权重都过一遍 `clean_weight()`（空的直接删掉）。"""
    for kind in ("评论权重", "收藏权重", "再生权重", "点赞权重"):
        if kind not in row:
            continue
        value = clean_weight(row.get(kind), kind)
        if value:
            row[kind] = value
        else:
            row.pop(kind, None)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _round(value: float) -> str:
    text = f"{value:.2f}"
    if text.endswith("0"):
        text = f"{value:.1f}"
    return text


def _number(value: object) -> Optional[float]:
    """`"1,234"` → `1234.0`；认不出返回 None。"""
    text = re.sub(r"[^\d.\-]", "", str(value or ""))
    if not text or text in ("-", "."):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _rank_number(row: dict) -> Optional[float]:
    """`本周` 这一格里的数字（`第2名` / `2` / `2,` → 2.0；没有数字 → None）。"""
    digits = re.sub(r"[^\d.]", "", str(row.get("本周") or "").strip())
    if not digits:
        return None
    try:
        return float(digits)
    except ValueError:
        return None


def _richness(row: dict) -> Tuple[int, int]:
    """一行「有多全」：先看数字有几个，再看非空字段有几个。"""
    numbers = sum(1 for name in ("得点", "再生", "评论", "收藏", "点赞", "上周")
                  if str(row.get(name) or "").strip())
    filled = sum(1 for value in row.values() if str(value or "").strip())
    return (numbers, filled)


def _is_extra(row: dict) -> bool:
    """这一行属于番外榜吗。

    用户 2026-12-02（#63）：番外榜的名次也是 1、2、3…，会与主榜名次**撞号**；
    整页排名表只列主榜，按名次回填时必须跳过番外行，否则番外第 1 名会被写成主榜
    第 1 名的数字（`かがみうさぎを作ってみた` 被写成 `a day in the loop.` 的 56262）。
    """
    return str(row.get("小节") or "").strip() == SECTION_EXTRA


def _is_sequence(row: dict) -> bool:
    """OP / ED / HISTORY 行（条目里不写数字）。"""
    return str(row.get("角标") or "").strip().upper() in ("OP", "ED", "HISTORY")


def _numbers_of(row: dict) -> Tuple[str, str, str, str]:
    """一行的 `(得点, 再生, 评论, 收藏)`（都转成字符串，方便当字典键）。"""
    return tuple(str(row.get(name) or "").strip() for name in NUMBER_FIELDS)


def _same_number(left: object, right: object) -> bool:
    """两个格子写的数字是否相同（`1,234` 与 `1234` 也算相同）。"""
    a, b = _number(left), _number(right)
    if a is not None and b is not None:
        return abs(a - b) < 1e-9
    return str(left or "").strip() == str(right or "").strip()


def _numbers_agree(left: dict, right: dict) -> bool:
    """两行的数字是否**不矛盾**（至少两格都读到且相同；读到空的格子不参与比较）。"""
    if not any(_numbers_of(left)):
        return False
    same = 0
    for name in NUMBER_FIELDS:
        a = str(left.get(name) or "").strip()
        b = str(right.get(name) or "").strip()
        if not a or not b:
            continue
        if not _same_number(a, b):
            return False
        same += 1
    return same >= 2


# ---------------------------------------------------------------- 权重求解

def _is_new_rule(rule: str) -> bool:
    text = str(rule or "").strip()
    return text.startswith("2023") or text.startswith("202")


def _score_base(row: dict, rule: str = "") -> Optional[float]:
    """计分公式里「与评论权重无关」的那部分：再生 + 收藏×收藏权重（+ 点赞×收藏权重）。"""
    view = _number(row.get("再生"))
    if view is None:
        return None
    mylist = _number(row.get("收藏"))
    like = _number(row.get("点赞"))
    collect_weight = _number(row.get("收藏权重"))
    if collect_weight is None or not 5.0 <= collect_weight <= 40.0:
        collect_weight = 20.0                       # 越界的权重当没读到，按固定 20 算
    if like is not None and (_is_new_rule(rule) or row.get("收藏权重") or row.get("点赞权重")):
        return view + ((mylist or 0) + like) * collect_weight
    return view + (mylist or 0) * collect_weight


def solve_weight(row: dict, rule: str = "") -> dict:
    """由 `得点 = 再生 + 评论×评论权重 + 收藏×收藏权重` **反解**评论权重。

    得点只印整数，所以能确定的不是唯一值而是一个区间（同时覆盖截断与四舍五入
    两种取整方式，见用户 2026-12-03 对 `追忆` / `モノクロ` 的实测）：

        w ∈ [(得点-1-再生-收藏×收藏权重)/评论, (得点+1-再生-收藏×收藏权重)/评论]

    * 画面上印的 `评论权重` 落在区间里（±0.006）→ 用它；
    * 落在区间外 / 根本没印 → 取区间中值（保留两位小数，夹在合理范围内）；
    * 评论为 0、或缺 `得点`/`再生`/`评论` → 反解不了，保留印刷值（没有就空着）。

    返回 `{"low", "high", "weight", "source", "note"}`：`low`/`high` 是反解出的区间
    （反解不了时 None），`source` 是 `"printed"`（印刷值可信）/`"solved"`（按公式纠正）/
    `"none"`（没有可用的权重）。

    用户 2026-12-03（#64）的根因：提示词里的示例 `0.94` 被模型照抄，而旧的
    `verify_row()` 在缺权重时假设 1.0，于是**正确的数字被当成错的清空**。现在两边都改成
    「先解权重，再看等式能不能成立」—— 行本身正确就绝不会因为权重印错被清掉。
    """
    result: dict = {"low": None, "high": None, "weight": "", "source": "none", "note": ""}
    printed = _number(row.get("评论权重"))
    if printed is not None:
        result["weight"] = _round(printed)
        result["source"] = "printed"
    score = _number(row.get("得点"))
    comment = _number(row.get("评论"))
    base = _score_base(row, rule)
    if score is None or base is None or not comment or comment <= 0:
        return result
    low = (score - 1.0 - base) / comment
    high = (score + 1.0 - base) / comment
    result["low"], result["high"] = low, high
    if printed is not None and low - WEIGHT_MATCH_SLACK <= printed <= high + WEIGHT_MATCH_SLACK:
        result["source"] = "printed"
        return result
    bound_low, bound_high = WEIGHT_BOUNDS["评论权重"]
    if high < bound_low or low > bound_high:
        # 用户 2026-12-03（#65 的 Toolforge 验证）：反解区间整个落在合理范围外，说明这一行
        # 数字本身有问题，不能把端点（10.1 / 12.9）当权重写上去；印刷值在范围内就留着。
        if printed is not None and bound_low <= printed <= bound_high:
            result["weight"] = _round(printed)
            result["source"] = "printed"
        else:
            result["weight"] = ""
            result["source"] = "none"
            result["note"] = "得点与公式无解，评论权重留空待核对"
        return result
    value = _solved_weight(low, high, bound_low, bound_high)
    result["weight"] = _round(value)
    result["source"] = "solved"
    if printed is not None:
        result["note"] = f"评论权重按公式纠正 {_round(printed)}→{_round(value)}"
    else:
        result["note"] = f"评论权重按公式补为{_round(value)}"
    return result


def _solved_weight(low: float, high: float,
                   bound_low: float, bound_high: float) -> float:
    """解区间的中值（保留两位小数，夹在合理范围内）。

    用户 2026-12-03 的实测：站上「得点」的取整方式并不统一（`追忆` 1463.74 印成 1464、
    `モノクロ` 996.85 印成 996），所以区间取 `[(得点-1-base)/评论, (得点+1-base)/评论]`
    同时覆盖截断与四舍五入。真值离区间中点不超过 `0.5/评论`，取中值再保留两位小数
    基本能还原画面上的权重（`向こう` 0.9692 → 0.97），比「离印刷值最近」更稳：
    印刷值本身可能是照抄示例造成的整体偏差（#64 那 12 行都是 0.94）。
    """
    low = max(low, bound_low)
    high = min(high, bound_high)
    if high < low:
        return low                                    # 无解时交回合理下界，交给 verify 判
    return round((low + high) / 2.0, 2)


def apply_weights(rows: Sequence[dict], rule: str = "") -> Dict[str, list]:
    """把 `solve_weight()` 的结果写回行里（印刷值在解区间内就原样保留）→ 修正了几行。

    只在**行里已经有得点/再生/评论**时才有意义；缺材料的行不动（留给重读/补读）。
    写回前先用 `clean_weight()` 把抄脏的印刷值（`×0.94` / `0.9` / 越界值）洗干净，
    这样 `keep` 下来的一定是两位小数（#65：`×0.94` 曾被原样写进条目）。
    """
    fixed: List[str] = []
    kept = 0
    for row in rows or []:
        printed_raw = str(row.get("评论权重") or "").strip()
        if printed_raw:
            printed_clean = clean_weight(printed_raw, "评论权重")
            if printed_clean:
                row["评论权重"] = printed_clean
            else:
                row.pop("评论权重", None)          # 越界 / 认不出：让 solve_weight 重算
        solved = solve_weight(row, rule)
        if not solved["weight"]:
            continue
        current = str(row.get("评论权重") or "").strip()
        if solved["source"] == "printed":
            if not current:
                row["评论权重"] = solved["weight"]
            kept += 1
            continue
        row["评论权重"] = solved["weight"]
        name = str(row.get("曲名") or row.get("本周") or "")
        fixed.append(f"{name}（{solved['note']}）")
        note = str(row.get("备注") or "").strip()
        row["备注"] = f"{note}；{solved['note']}" if note else solved["note"]
    if fixed:
        logging.info("榜单：按公式纠正%d行的评论权重（%s）", len(fixed), "；".join(fixed[:8]))
    return {"fixed": fixed, "kept": kept}


def _solution_fits(row: dict, rule: str = "") -> Optional[bool]:
    """存在「合理范围内的评论权重」让等式在印刷容差内成立吗 → True / False / None（材料不够）。

    这就是「判定改成求解」的核心：只要**存在**一个合理权重能解释这一行，就判它是对的，
    不再因为画面上那格权重印错而清空整行。
    """
    score = _number(row.get("得点"))
    base = _score_base(row, rule)
    comment = _number(row.get("评论"))
    if score is None or base is None or comment is None:
        return None
    if comment <= 0:
        return abs(score - base) <= _print_tolerance(row)
    tolerance = _print_tolerance(row)
    low = (score - base - tolerance) / comment
    high = (score - base + tolerance) / comment
    bound_low, bound_high = WEIGHT_BOUNDS["评论权重"]
    return not (high < bound_low or low > bound_high)


def expected_score(row: dict, rule: str = "") -> Optional[float]:
    """按计分公式算出这一行「应该是多少分」；材料不够返回 None。

    缺 `评论权重` 时先用 `solve_weight()` 反解（以前写死 1.0，把
    `2256 + 65×0.97 + 4500 = 6819` 这样的正确行算成 6821 判成错的）。
    """
    view = _number(row.get("再生"))
    if view is None:
        return None
    comment = _number(row.get("评论"))
    mylist = _number(row.get("收藏"))
    like = _number(row.get("点赞"))
    comment_weight = _number(row.get("评论权重"))
    if comment_weight is None:
        solved = solve_weight(row, rule)
        comment_weight = _number(solved.get("weight")) if solved.get("weight") else 1.0
    if like is not None and (_is_new_rule(rule) or row.get("收藏权重")
                             or row.get("点赞权重")):
        collect_weight = _number(row.get("收藏权重"))
        if collect_weight is None or not 5.0 <= collect_weight <= 40.0:
            collect_weight = 20.0
        return view + (comment or 0) * comment_weight \
            + ((mylist or 0) + like) * collect_weight
    collect_weight = _number(row.get("收藏权重"))
    if collect_weight is None or not 5.0 <= collect_weight <= 40.0:
        collect_weight = 20.0
    if comment is None and mylist is None:
        return None
    return view + (comment or 0) * comment_weight + (mylist or 0) * collect_weight


def _print_tolerance(row: dict) -> float:
    """印刷取整带来的误差上限：得点截断 ≤1，评论权重只印两位小数 → ≤0.005×评论。"""
    comment = abs(_number(row.get("评论")) or 0.0)
    return 1.2 + 0.0055 * comment


def verify_row(row: dict, rule: str = "") -> Tuple[Optional[bool], str]:
    """这一行的数字自洽吗 → `(通过?, 原因)`；材料不够校验时返回 `(None, "")`。

    用户 2026-12-01 的要求：「不要再给我出现识别错误让我重修」—— 以前每一轮都只是
    「再补一条清洗规则」，错误本身没有发现机制。这里给每行一个**可计算的正确性判据**：

        得点 == 再生 + 评论×评论权重 + (收藏+点赞)×收藏权重

    用户 2026-12-03（#64）把判据从「按印刷权重算等式」改成**求解**：只要**存在**一个
    合理范围内的评论权重能让等式在印刷容差内成立，就判这行通过；`False` 只留给硬矛盾
    （得点 < 再生、任何合理权重都解不出）。这样「权重那格印错/抄错」不会再连累整行数字。

    容差按**印刷方式**算（用户 2026-12-02 的实测）：`得点` 是截断取整（≤1），
    `评论权重` 只保留两位小数（≤0.005×评论）。评论只有 4 的行
    （速栖ギル：`81 + 4×0.95 + 2×20 = 124.8 → 124`）不会被误判为错。
    """
    score = _number(row.get("得点"))
    view = _number(row.get("再生"))
    if score is None or view is None:
        return None, ""
    if score < view:
        return False, f"得点{score:g}小于再生{view:g}（多半把两格抄反了）"
    fits = _solution_fits(row, rule)
    if fits is None:
        return None, ""
    if fits:
        return True, ""
    solved = solve_weight(row, rule)
    if solved["low"] is not None:
        bound_low, bound_high = WEIGHT_BOUNDS["评论权重"]
        return False, (f"得点{score:g}与公式对不上（反解出评论权重 "
                       f"{solved['low']:.2f}～{solved['high']:.2f}，"
                       f"超出 {bound_low:g}～{bound_high:g} 的合理范围）")
    return False, f"得点{score:g}与公式算出的{expected_score(row, rule) or 0:.0f}对不上"


def repair_row(row: dict, rule: str = "") -> str:
    """尽量把这一行修到自洽 → 返回修了什么（`""` = 没动）。

    只做**不改语义**的动作：把抄反的 得点/再生 换回来、把 `×0.94` 这类抄脏的权重洗成
    两位小数、按公式纠正评论权重、丢掉超出范围的其它权重让 `derive_weights()` 重算。
    改不好就交给重读那一张卡（纯后处理层没有重读环节，会写进审计报告）。
    """
    changed: List[str] = []
    printed = str(row.get("评论权重") or "").strip()
    if printed:
        cleaned = clean_weight(printed, "评论权重")
        if not cleaned:
            row.pop("评论权重", None)
            changed.append("丢掉不可信的评论权重")
        elif cleaned != printed:
            row["评论权重"] = cleaned
            changed.append("清洗评论权重")
    if _number(row.get("得点")) is not None and _number(row.get("再生")) is not None \
            and _number(row.get("得点")) < _number(row.get("再生")):
        swapped = dict(row)
        swapped["得点"], swapped["再生"] = row.get("再生"), row.get("得点")
        ok, _why = verify_row(swapped, rule)
        if ok:
            row["得点"] = swapped["得点"]
            row["再生"] = swapped["再生"]
            changed.append("交换得点/再生")
    for name in ("收藏权重", "点赞权重", "再生权重"):
        if name not in row:
            continue
        raw = str(row.get(name) or "").strip()
        cleaned = clean_weight(raw, name)
        if not cleaned:
            row.pop(name, None)
            changed.append(f"丢掉不可信的{name}")
        elif cleaned != raw:
            row[name] = cleaned
            changed.append(f"清洗{name}")
    solved = solve_weight(row, rule)
    if solved["source"] == "solved" and solved["weight"]:
        row["评论权重"] = solved["weight"]
        changed.append(solved["note"])
    elif solved["source"] == "none":
        printed = _number(row.get("评论权重"))
        low, high = WEIGHT_BOUNDS["评论权重"]
        if printed is not None and not low <= printed <= high:
            row.pop("评论权重", None)
            changed.append("丢掉越界的评论权重")
    if changed:
        derive_weights([row])
    return "；".join(changed)


def repair_numbers(rows: Sequence[dict], rule: str = "") -> Dict[str, List[str]]:
    """把所有行过一遍 `repair_row()` → `{"fixed": [...], "failed": [...]}`（都带曲名）。

    只对 `verify_row()` 明确判 `False` 的行动手；`None`（材料不够）不动 —— 缺数字的
    行本来就该留给补读，不能当成错误清掉。
    """
    fixed: List[str] = []
    failed: List[str] = []
    for row in rows or []:
        ok, _why = verify_row(row, rule)
        if ok is not False:
            continue
        what = repair_row(row, rule)
        ok, why = verify_row(row, rule)
        name = str(row.get("曲名") or row.get("本周") or "")
        if ok:
            fixed.append(f"{name}（{what or '重算权重'}）")
        else:
            failed.append(f"{name}（{why}）")
    if fixed:
        logging.info("榜单：修正%d行数字（%s）", len(fixed), "；".join(fixed[:8]))
    return {"fixed": fixed, "failed": failed}


def derive_weights(rows: Sequence[dict], correct: bool = False) -> None:
    """按站上的计分公式反推权重（默认**只补缺**；`correct=True` 时连印错的也纠正）。

    * 2008 规则：`得点 = 再生 + 评论×评论权重 + 收藏×20`，收藏权重固定 20；
    * 2023 规则：`得点 = 再生 + 评论×评论权重 + (收藏+点赞)×收藏权重`，
      收藏权重与点赞权重相同，`再生权重` 恒为 1.00。

    用户 2026-12-01：「识别的评论权重与视频不符」—— 反推出来的值会和画面上印的对不上，
    所以现在**优先用画面上抄下来的（`评论权重` 已存在就不动）**，这里只补真正缺的，
    并且把结果限制在合理范围内（以前算出过 `-17.83`）。
    用户 2026-12-03（#64）：模型照着提示词里的示例把 12 行抄成 `0.94`，
    这种「印刷值落在解区间外」的要在收尾时纠正，所以加了 `correct=True`。
    """
    for row in rows or []:
        score = _number(row.get("得点"))
        view = _number(row.get("再生"))
        comment = _number(row.get("评论"))
        mylist = _number(row.get("收藏"))
        like = _number(row.get("点赞"))
        if score is None or view is None:
            continue
        if like is not None and not row.get("再生权重"):
            row["再生权重"] = "1.00"
        weight = _number(row.get("评论权重"))
        if correct and comment:
            solved = solve_weight(row)
            if solved["source"] == "solved" and solved["weight"]:
                row["评论权重"] = solved["weight"]
                note = str(row.get("备注") or "").strip()
                row["备注"] = f"{note}；{solved['note']}" if note else solved["note"]
                weight = _number(row["评论权重"])
        if comment and weight is None and like is None and mylist is not None:
            row["评论权重"] = _round(_clamp((score - view - mylist * 20) / comment,
                                           *WEIGHT_BOUNDS["评论权重"]))
        if (mylist or like) and like is not None:
            if not row.get("收藏权重"):
                used = weight if weight is not None else 1.0
                total = (mylist or 0) + (like or 0)
                if total:
                    value = _round(_clamp((score - view - comment * used) / total,
                                          *WEIGHT_BOUNDS["收藏权重"]))
                    row["收藏权重"] = value
                    row["点赞权重"] = value


# ---------------------------------------------------------------- 整页表结构校验

def cards_by_rank(rows: Optional[Sequence[dict]]) -> Dict[str, dict]:
    """卡片行按名次索引（番外 / OP / ED / HISTORY 不参与，它们与主榜表不是一回事）。"""
    cards: Dict[str, dict] = {}
    for row in rows or []:
        if _is_extra(row) or _is_sequence(row):
            continue
        number = _rank_number(row)
        if number is None:
            continue
        key = str(int(number))
        current = cards.get(key)
        if current is None or _richness(row) > _richness(current):
            cards[key] = row
    return cards


def table_matches_card(number: object, table_row: dict,
                       cards: Dict[str, dict]) -> bool:
    """整页表这一行与卡片读到的那一行数字吻合吗（用来裁决冲突时保留谁）。"""
    card = cards.get(str(number)) if cards else None
    if card is None:
        return False
    return _numbers_agree(card, table_row)


def drop_monotonic_violations(kept: Dict[int, dict],
                              cards: Dict[str, dict]) -> Dict[int, dict]:
    """整页表里「名次越大得点反而越大」的行按卡片读数裁决 → 修好后的表。

    真实表格的名次与得点是**单调**的（名次越大得点越小），违反处一定至少有一行读错。
    能确定是谁错（一行与卡片吻合、另一行不吻合）就丢掉错的那行；确定不了就两行都留着
    并写日志 —— 宁可留一行可疑数据，也不丢掉可能正确的行。
    """
    for _round in range(3):
        numbers = sorted(kept, key=int)
        victims: set = set()
        for previous, current in zip(numbers, numbers[1:]):
            if previous in victims or current in victims:
                continue
            before = _number(kept[previous].get("得点"))
            after = _number(kept[current].get("得点"))
            if before is None or after is None or after <= before:
                continue
            previous_ok = table_matches_card(previous, kept[previous], cards)
            current_ok = table_matches_card(current, kept[current], cards)
            if previous_ok and not current_ok:
                victims.add(current)
            elif current_ok and not previous_ok:
                victims.add(previous)
            else:
                logging.info("榜单：整页表第%d名(得点%g)与第%d名(得点%g)不满足单调递减，"
                             "没有卡片读数可以裁决，两行都保留请核对",
                             previous, before, current, after)
        if not victims:
            break
        for number in victims:
            kept.pop(number, None)
        logging.info("榜单：整页表有%d行违反得点单调递减（与卡片读数不符），已丢弃",
                     len(victims))
    return kept


def sanitize_table(table: Dict[str, dict], rule: str = "",
                   rows: Optional[Sequence[dict]] = None) -> Dict[str, dict]:
    """整页表自检 → 只留下可信的行（用户 2026-12-02 / 2026-12-03）。

    条件，任一不过就丢掉这一行：

    1. **等式可解**：存在合理区间的评论权重能让等式在印刷容差内成立
       （用户 2026-12-03：以前按「印刷权重算等式」，缺权重的行被当成错的，
       4 行本来一字不差的数字就是这样被清掉的）；
    2. **列没串**：`得点` 空却 `再生` 有值 —— 真实表格不可能这样，是整行读错了
       （#64 的 `ieee` 把得点读进了再生列）；
    3. **名次唯一**（同号只留数字最全的那行）；
    4. **数字组唯一**：同一组 `(得点,再生,评论,收藏)` 出现在两个名次上 —— 那是 AI 把一行
       抄了两遍（#63 的 65/82/94 三行共用 `320/209/37/4` 就是这么来的）。调用方给了
       卡片行（`rows`）时，**只保留与卡片读数吻合的那个名次**；没有卡片线索就整组丢。
    5. **单调性**：同一张表里名次越大得点越小；违反处按「与卡片读数吻合的那个」保留。
    """
    if not table:
        return {}
    cards = cards_by_rank(rows)
    ranked: Dict[int, dict] = {}
    for key, row in table.items():
        try:
            number = int(str(key).strip())
        except ValueError:
            continue
        current = ranked.get(number)
        if current is None or _richness(row) > _richness(current):
            ranked[number] = row
    kept: Dict[int, dict] = {}
    by_numbers: Dict[Tuple[str, str, str, str], List[int]] = {}
    for number, row in sorted(ranked.items()):
        score = str(row.get("得点") or "").strip()
        view = str(row.get("再生") or "").strip()
        if not score and view:
            logging.info("榜单：整页表第%d名得点空、再生有值（列串位），已丢弃", number)
            continue
        ok, why = verify_row(row, rule)
        if ok is False:
            logging.info("榜单：整页表第%d名没有通过等式校验，已丢弃（%s）", number, why)
            continue
        kept[number] = row
        numbers = _numbers_of(row)
        if any(numbers):
            by_numbers.setdefault(numbers, []).append(number)
    dropped = 0
    for numbers, ranks in by_numbers.items():
        if len(ranks) < 2:
            continue
        matched = [number for number in ranks
                   if table_matches_card(number, kept[number], cards)]
        victims = ranks if len(matched) != 1 else [n for n in ranks if n != matched[0]]
        for number in victims:
            if kept.pop(number, None) is not None:
                dropped += 1
        logging.info("榜单：整页表里第%s名共用同一组数字，保留%s（卡片读数吻合）",
                     "/".join(str(n) for n in ranks),
                     str(matched[0]) if len(matched) == 1 else "无（整组丢弃）")
    if dropped:
        logging.info("榜单：整页表里有%d行与他行共用同一组数字，已丢弃", dropped)
    kept = drop_monotonic_violations(kept, cards)
    return {str(number): row for number, row in kept.items()}


def _title_similarity(left: object, right: object) -> float:
    """两段曲名的相似度（0～1，先各自清洗再比）。"""
    first = title_match_key(core_title(str(left or "")))
    second = title_match_key(core_title(str(right or "")))
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    return difflib.SequenceMatcher(None, first, second).ratio()


def _table_row_matches(row: dict, source: dict) -> bool:
    """整页表这一行与卡片行是不是同一首曲子（两边都有曲名时才判断）。

    用户 2026-12-03（#65）：以前 `merge_table()` / `fill_from_table()` **只按名次**
    就把表里的数字盖到行上，表里名次读串一位就会把整列数字搬到别的曲子上
    （#65 的 `自分ルール` 被改成第 61 名、主榜 6/9 拿到番外的数字都有这个因素）。
    """
    mine = str(row.get("曲名") or "").strip()
    theirs = str(source.get("曲名") or "").strip()
    if not mine or not theirs:
        return True                                # 缺一边就没法判断，保持原行为
    return _title_similarity(mine, theirs) >= 0.5


def fill_from_table(rows: Sequence[dict], table: Dict[str, dict],
                    rule: str = "") -> int:
    """按**最终名次**把整页表的数字回填到行上 → 回填了几行。

    用户 2026-12-02：#63 的主榜 3 / 16 / 17 名一张卡都没读到，但整页表里有 ——
    以前的 `merge_table()` 跑在 `align()` 之前，那几行当时还没有名次，于是永远补不上。
    现在在 `align()` 之后、按最终名次再回填一次。

    用户 2026-12-03（#65）：回填前先核对曲名（`_table_row_matches()`），名次读串时
    不把邻行的数字搬过来；权重过一遍 `clean_weight()`。

    `rule` 目前不参与回填（保留参数是为了与 create-tool 的签名一致，以后按规则过滤用）。
    """
    if not table:
        return 0
    filled = 0
    blocked = 0
    fields = ("得点", "再生", "评论", "收藏", "点赞",
              "评论权重", "收藏权重", "再生权重")
    for row in rows or []:
        if _is_sequence(row) or _is_extra(row):
            continue                                  # 这几段本来就不写数字
        number = _rank_number(row)
        if number is None:
            continue
        source = table.get(str(int(number)))
        if not source:
            continue
        if not _table_row_matches(row, source):
            blocked += 1
            logging.info("榜单：整页表第%d名的曲名与这一行差太多（%s / %s），不回填",
                         int(number), source.get("曲名"), row.get("曲名"))
            continue
        for name in fields:
            value = str(source.get(name) or "").strip()
            if name in WEIGHT_BOUNDS:
                value = clean_weight(value, name)
            if value:
                row[name] = value
        row["_表名次"] = str(int(number))
        filled += 1
    if filled:
        logging.info("榜单：按整页排名表补全%d行的数字（这些卡片本身没读到或读花）", filled)
    if blocked:
        logging.info("榜单：%d行的整页表曲名对不上，未回填（避免把邻行的数字搬过来）", blocked)
    return filled


def merge_table(rows: Sequence[dict], table: Dict[str, dict]) -> Dict[str, int]:
    """把整页表里的数字/权重覆盖到卡片行上 → 统计 `{"over": …, "conflict": …}`。

    规则（用户 2026-12-01 定的口径）：

    * 表里有这个名次 → **以表为准**（表是结构化的一整列，还印着补正值）；
    * 卡片与表都通过校验但数字不同 → 仍然以表为准，但记一条日志方便事后核对；
    * 表里没有（TOPIC、番外、名次 >100 的 PICKUP）→ 保留卡片值，交给
      `verify_row()` 的等式校验与补读。

    用户 2026-12-03（#65）：先核对曲名再覆盖（名次读串时不把数字搬到别的曲子上），
    权重过一遍 `clean_weight()`（`×0.94` → `0.94`）。
    """
    if not table:
        return {"over": 0, "conflict": 0, "blocked": 0}
    over = 0
    conflict = 0
    blocked = 0
    fields = ("得点", "再生", "评论", "收藏", "点赞", "评论权重", "收藏权重", "再生权重")
    for row in rows or []:
        if _is_extra(row):
            continue                                  # 番外名次与主榜撞号，不能按名次覆盖
        rank = _rank_number(row)
        if rank is None:
            continue
        source = table.get(str(int(rank)))
        if not source:
            continue
        if not _table_row_matches(row, source):
            blocked += 1
            logging.info("榜单：整页表第%d名的曲名与这一行差太多（%s / %s），不按名次覆盖",
                         int(rank), source.get("曲名"), row.get("曲名"))
            continue
        changed = False
        clash = False
        for name in fields:
            value = str(source.get(name) or "").strip()
            if name in WEIGHT_BOUNDS:
                value = clean_weight(value, name)
            if not value:
                continue
            old = str(row.get(name) or "").strip()
            if old and old != value:
                clash = True
            row[name] = value
            changed = True
        if changed:
            over += 1
            # 记下「这一行的数字是从整页表第几名抄来的」：收尾去重时优先保留与表一致的
            # 那一行（`_表名次` 以 `_` 开头，不会被当成站上参数写进条目）。
            row["_表名次"] = str(int(rank))
        if clash:
            conflict += 1
    if over:
        logging.info("榜单：%d行的数字按整页排名表重写（其中%d行与卡片读数不同，已按表为准）",
                     over, conflict)
    if blocked:
        logging.info("榜单：%d行的整页表曲名对不上，已跳过（不让表把数字盖到别的曲子上）",
                     blocked)
    return {"over": over, "conflict": conflict, "blocked": blocked}


# ---------------------------------------------------------------- 收尾审计

def _matches_own_rank_number(row: dict) -> bool:
    """这一行的名次是不是就在它自己的数字里（整页表行会带 `_表名次`）。"""
    return str(row.get("_表名次") or "").strip() == str(row.get("本周") or "").strip()


def _keep_number_owner(members: Sequence[dict], numbers: Tuple[str, ...],
                       table: Optional[Dict[str, dict]]) -> dict:
    """一组共用同一组数字的行里，谁最可能是这组数字的主人。

    优先「与整页表该名次的数字一致」的行（`_表名次` 或表里查得到），
    其次「名次就在自己数字里」的行，最后才按读数完整度猜。

    `numbers` 参数保留是为了与 create-tool 的签名一致（当前实现直接读各行的数字）。
    """
    def score(row: dict) -> Tuple[int, int, int, int, int]:
        number = _rank_number(row)
        table_match = 0
        if table and number is not None:
            source = table.get(str(int(number)))
            if source is not None and _numbers_agree(source, row):
                table_match = 1
        own = 1 if _matches_own_rank_number(row) else 0
        from_table = 1 if str(row.get("_表名次") or "").strip() else 0
        numbers_count, filled = _richness(row)
        return (table_match, own, from_table, numbers_count, filled)

    return max(members, key=score)


def dedupe_numbers(rows: Sequence[dict],
                   table: Optional[Dict[str, dict]] = None) -> int:
    """同一组数字出现在多行 → 只留最可信的那一行，其余清空并写备注 → 清了几行。

    用户 2026-12-02：#63 的 `音源作ってみた`(94) 与 `けんか別れ`(65) 都拿到了 `LOKE`(82)
    的 `320/209/37/4`。「一组数字只能属于一首歌」，多出来的那些一定是错配。

    用户 2026-12-03（#64）：`dedupe_numbers()` 以前在重读/补读**之前**跑，
    重读又把数字写重复了；而且只清不救 —— 现在挪到收尾 `audit_rows()` 里跑，
    有整页表时优先保留与表一致的那一行（见 `_keep_number_owner()`）。
    """
    groups: Dict[Tuple[str, str, str, str], List[dict]] = {}
    for row in rows or []:
        numbers = _numbers_of(row)
        if not any(numbers) or all(value in ("0", "") for value in numbers):
            continue
        groups.setdefault(numbers, []).append(row)
    cleared = 0
    for numbers, members in groups.items():
        if len(members) < 2:
            continue
        keep = _keep_number_owner(members, numbers, table)
        for row in members:
            if row is keep:
                continue
            ranks = "、".join(
                "第%s名" % str(other.get("本周") or "?") for other in members if other is not keep)
            for name in ("得点", "再生", "评论", "收藏", "点赞",
                         "评论权重", "收藏权重", "再生权重"):
                row.pop(name, None)
            note = str(row.get("备注") or "").strip()
            extra = f"数字与他行重复（{ranks}共用同一组数字），已清空，请核对"
            row["备注"] = f"{note}；{extra}" if note else extra
            cleared += 1
    if cleared:
        logging.info("榜单：%d行的数字与其他行重复，已清空并写备注", cleared)
    return cleared


def audit_rows(rows: List[dict], table: Optional[Dict[str, dict]] = None,
               rule: str = "", main_limit: int = 0) -> Dict[str, list]:
    """收尾审计全表（用户 2026-12-03 的「一劳永逸的抓手」）→ 明细报告。

    在 `postprocess()` 最后跑一遍，把问题写进「备注」并交给报告。检查项：

    1. **单调性**：主榜 / 番外各段内，得点必须随名次递减；
    2. **共用数字组**：同一组数字出现在多行 → 只保留与整页表一致的那行，其余清空点名；
    3. **名次**：`角标` 是 TOPIC / PICKUP 却仍没有名次；
    4. **等式无解**：数字齐全但任何合理权重的等式都成立不了；
    5. **翻唱**：标题命中高置信词却没有标「翻唱」；
    6. **数字不齐**：四格数字有的读到、有的空着（常见于列串位，只报给人核对，不硬猜）。

    `main_limit` 目前只作为报告口径保留参数（create-tool 里用于「只收录前 N 名」的口径，
    纯后处理层不因为名次超过它而丢弃行）。
    """
    report: Dict[str, list] = {"monotonic": [], "shared": [], "rankless": [],
                               "cover": [], "doubtful": [], "incomplete": []}

    def add_note(row: dict, text: str) -> None:
        note = str(row.get("备注") or "").strip()
        if text not in note:
            row["备注"] = f"{note}；{text}" if note else text

    # 1. 单调性（主榜 / 番外各段）
    for section in ("", SECTION_EXTRA):
        sequence = sorted(
            (row for row in rows or []
             if str(row.get("小节") or "").strip() == section
             and not _is_sequence(row) and _rank_number(row) is not None
             and _number(row.get("得点")) is not None),
            key=lambda row: _rank_number(row) or 0)
        previous = None
        for row in sequence:
            score = _number(row.get("得点")) or 0.0
            if previous is not None:
                before = _number(previous.get("得点")) or 0.0
                if score > before:
                    message = (f"第{int(_rank_number(previous) or 0)}名「{previous.get('曲名')}」"
                               f"得点{before:g} < 第{int(_rank_number(row) or 0)}名"
                               f"「{row.get('曲名')}」得点{score:g}，名次越大得点应越小")
                    report["monotonic"].append(message)
                    add_note(previous, "与下一名的得点顺序相反，请核对")
                    add_note(row, "与上一名的得点顺序相反，请核对")
            previous = row

    # 2. 共用数字组：先记明细，再清掉多出来的行
    groups: Dict[Tuple[str, str, str, str], List[dict]] = {}
    for row in rows or []:
        numbers = _numbers_of(row)
        if any(numbers) and not all(value in ("0", "") for value in numbers):
            groups.setdefault(numbers, []).append(row)
    for numbers, members in groups.items():
        if len(members) < 2:
            continue
        owner = _keep_number_owner(members, numbers, table)
        report["shared"].append("、".join(
            "第%s名「%s」" % (str(row.get("本周") or "?"), str(row.get("曲名") or ""))
            for row in members) + "共用同一组数字（保留「%s」）"
            % str(owner.get("曲名") or owner.get("本周") or ""))
    cleared = dedupe_numbers(rows, table)

    # 2b. 数字不齐（有的格空着）：常见于只读到一个数、另一格被邻行吃掉（#65 主榜 1 名
    #     得点空、再生=54241 这种列串位），只能进报告让人核对，不能硬猜。
    for row in rows or []:
        if _is_sequence(row):
            continue
        numbers = _numbers_of(row)
        filled = [value for value in numbers if value]
        if filled and len(filled) < len(numbers):
            report["incomplete"].append("第%s名「%s」数字不齐（%s）" % (
                str(row.get("本周") or "?"), str(row.get("曲名") or ""),
                "、".join("%s=%s" % (name, value or "空") for name, value in
                         zip(("得点", "再生", "评论", "收藏"), numbers))))

    # 3. TOPIC / PICKUP 缺名次
    for row in rows or []:
        if _is_sequence(row) or _is_extra(row):
            continue
        badge = str(row.get("角标") or "").strip().upper()
        if badge in ("PICKUP", "TOPIC") and _rank_number(row) is None:
            report["rankless"].append(f"{badge}「{row.get('曲名')}」没有名次")
            add_note(row, f"{badge} 行没有名次，请核对")

    # 4. 等式无解（硬矛盾）
    for row in rows or []:
        if _is_sequence(row):
            continue
        ok, why = verify_row(row, rule)
        if ok is False:
            report["doubtful"].append({"title": str(row.get("曲名") or row.get("本周") or ""),
                                       "why": str(why or "数字对不上")})
            add_note(row, f"数字对不上（{why}），请核对")

    # 5. 翻唱漏标（标题里明明写着翻唱字样）
    for row in rows or []:
        if _is_sequence(row):
            continue
        if str(row.get("翻唱") or "").strip():
            continue
        titles = " ".join(str(row.get(name) or "") for name in ("raw_title", "曲名")
                          if str(row.get(name) or "").strip())
        if not titles:
            continue
        if looks_like_cover({"title": titles}):
            report["cover"].append(str(row.get("曲名") or row.get("本周") or ""))
            add_note(row, "标题里写着翻唱字样但没标「翻唱」，请核对")

    if report["monotonic"] or report["shared"] or report["rankless"] \
            or report["doubtful"] or report["cover"] or report["incomplete"]:
        logging.warning("榜单审计：得点顺序异常%d处、共用数字%d组、缺名次%d行、"
                        "等式无解%d行、疑似翻唱漏标%d行、数字不齐%d行（清空重复数字%d行）",
                        len(report["monotonic"]), len(report["shared"]),
                        len(report["rankless"]), len(report["doubtful"]),
                        len(report["cover"]), len(report["incomplete"]), cleared)
    else:
        logging.info("榜单审计：得点顺序、数字组、名次、等式、翻唱、数字完整性六类检查全部通过")
    report["cleared"] = cleared
    return report


__all__ = [
    "NUMBER_FIELDS", "SECTION_EXTRA", "WEIGHT_BOUNDS", "apply_weights", "audit_rows",
    "cards_by_rank", "clean_weight", "dedupe_numbers", "derive_weights",
    "drop_monotonic_violations", "expected_score", "fill_from_table", "merge_table",
    "repair_numbers", "repair_row", "sanitize_table", "solve_weight",
    "table_matches_card", "verify_row",
]
