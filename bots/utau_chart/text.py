# -*- coding: utf-8 -*-
"""《周刊UTAU排行榜》曲名清洗与翻唱判断（纯函数，无网络、无 Qt、无 app 依赖）。

从桌面工具 `Vocawiki-create-tool` 的 `utils/chart_nico.py`（2026-12-03 的 #64 修复版）
与 `utils/string.py` 的 `title_match_key()` 移植而来。这里只干两件事：

* `clean_song_title()`：视频标题 → 站上条目里的曲名（固定点清洗，幂等）；
* `looks_like_cover()`：标题 / tag / 简介 → 是不是翻唱。

与 create-tool 版本的**唯一行为差异**是歌姬名表：create-tool 直接从
`utils/name_converter.py` + 用户词典建表，这里改成可选的模块级表：

    from bots.utau_chart.text import set_vocalists
    set_vocalists({"重音テト": "重音Teto", "初音ミク": "初音未来"})

不调用 `set_vocalists()` 时表是空的，此时：

* `_de_vocalist_title()`（`AでX`，A 是已知歌姬）认不出歌姬 → 不切，保留原文
  （create-tool 里 `重音テトで炉心融解` 会被切成 `炉心融解`，这里不会）；
* `_bracket_artist_title()`（`[UTAU]歌手名 曲名`）跳过「查表找最长前缀」这一步，
  直接走版式启发式（剥掉开头 ≤4 字的短词），大多数标题的结果与 create-tool 相同；
* 其余规则（`A - B` 版式、引号、`配布／`、`オリジナル曲：` 等）不依赖歌姬表，行为一致。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Dict, Optional

# ---------------------------------------------------------------- 曲名清洗

# 视频标题里的 `【…】` 段（`【UTAU連続音】Lilium　【重音テト】` 里两段都不是曲名）
SONG_BRACKET_RE = re.compile(r"【[^】]{0,60}】")
SPACE_RE = re.compile(r"[ \u3000]+")
# 整句被一对引号包住（`『炉心融解(Hard-R.K.mix)』`）→ 去掉那对引号；**只处理整句**，
# 句内的 `『』` 是标题的一部分（`和音マコで『ワールドイズマイン』` 不动）。
WRAPPED_QUOTES = {("『", "』"), ("「", "」")}
# 「这是翻唱」的记号：`～カバー～` / `(カバー)` / `【カバー】`（用户 2026-11-16 要求曲名里剥掉）。
# 只认被 ～ 或括号包起来的，`カバー曲` 这种不带标记的不动。
COVER_TOKEN_RE = re.compile(r"[～~]\s*カバー\s*[～~]"
                            r"|[（(【\[]\s*カバー(?:曲)?\s*[）)】\]]"
                            r"|[『「]\s*カバー(?:曲)?\s*[』」]")
# `「 X 」/歌姬`：斜杠前是引号包住的曲名、后面是歌姬（用户 2026-11-19 的 #61 第 5 名）
SLASH_TITLE_RE = re.compile(r"^\s*[『「]\s*(?P<title>[^』」]{1,60}?)\s*[』」]\s*[／/]\s*(?P<rest>.+)$")
# `前缀「X」（歌姬）`：引号里是整首曲名、后面括号里是歌姬
QUOTED_SONG_RE = re.compile(r"^[^『「]{0,16}[『「](?P<title>[^』」]{2,60})[』」]\s*[（(][^（()）]{1,40}[）)]$")
# 句内只剩一个 `『X』`、前缀是「…N人で」时取 `X`（`UTAU娘8人で『テトテト☆…』`）；
# `和音マコで『ワールドイズマイン』` 这种前缀没有人数的不动（站上的曲名就是整串）
ONE_BRACKET_RE = re.compile(r"^[^『]{0,12}?\d+\s*人で\s*[『](?P<title>[^』]{2,60})[』]\s*$")
# `A×B・X`：左边是歌姬组合，右边才是曲名（`teto kasane×komemitsu・時の足音`）
VOCALIST_MIX_RE = re.compile(r"^[^\n・]{0,40}[×][^\n・]{0,40}・(?P<title>[^\n・]{2,80})$")
# `Xの「Y」`：`Mac音ナナの「ナナ ナナ★ナイトフィーバー」` → `ナナ ナナ★ナイトフィーバー`
NO_QUOTED_RE = re.compile(r"^[^『「]{1,24}?の\s*[『「](?P<title>[^』」]{2,60})[』」]\s*$")
# `A - B`：左边是英字 / 假名歌手名（`Kurumi Reita - Melt` → `Melt`）。
# 连字符**两侧都要有空格**才算这种版式 —— `LEVEL5-Judgelight-` /
# `Double-Action SWORD-FORM` 是曲名本身，不能切（用户 2026-12-03 的 #64）。
DASH_TITLE_RE = re.compile(r"^(?P<left>[A-Za-z][A-Za-z0-9_.·\s]{1,30}?)\s+[-–—]\s+"
                           r"(?P<title>[^\s\-–—][^\n]{1,60})$")
# `A配布／B（…カバー）`：左边是音源配布说明、`／` 右边才是曲名
# （#64：`波音リツ"強"連続音配布／ラビリンス（鏡音リン曲カバー）` → `ラビリンス`）
HAIFU_SLASH_RE = re.compile(r"^[^\n／/]{1,48}?配布\s*[／/]\s*(?P<title>[^\n（()）]{1,80}?)"
                            r"(?:\s*[（(][^（()）]{1,60}[）)])?\s*$")
# `A：オリジナル曲：B`（#64：`和音マコ：オリジナル曲：デリュージョン・ガール`）
COLON_ORIGINAL_RE = re.compile(r"^[^\n：:]{1,48}[：:]\s*(?:オリジナル曲|オリジナル)\s*[：:]\s*"
                               r"(?P<title>[^\n]{2,80})$")
# 整串以 `オリジナル曲「B」` 开头（#64：`オリジナル曲「春歌終灯」` → `春歌終灯`）；
# `ORIGINAL_QUOTED_RE` 要求前面还有歌手名，这里管没有前缀的写法。
ORIGINAL_LEAD_QUOTED_RE = re.compile(r"^(?:オリジナル曲|オリジナル)\s*[『「]"
                                     r"(?P<title>[^』」]{2,80})[』」]\s*(?:【[^】]*】)?\s*$")
# `A「B」【…】`：引号里是曲名（#64：`リツ「食らえ‥ストロング・ヴォイス・マテリアル！！」`）
NAME_QUOTED_RE = re.compile(r"^[^\n『「【\]\s]{1,6}[「](?P<title>[^」]{2,80})[」]"
                            r"\s*(?:【[^】]*】\s*)*$")
# `Aが「B」歌ってもらった`（#64：`三舟由一が「 トエト」歌ってもらった。` → `トエト`）
GA_KUTTE_MORATTA_RE = re.compile(r"^[^\n『「]{1,40}?が\s*「(?P<title>[^」]{1,80})」\s*"
                                 r"歌ってもらった[^\n]*$")
# `B『C』`：后半是翻唱歌姬名，只取前面的曲名（#64：
# `Magnet Shot.ver『霧音ニズx光音ツヒ』` → `Magnet Shot.ver`）。
# 引号前一个字是 で/が/に/を/の 时不切（`和音マコで『ワールドイズマイン』` 是站上的曲名）。
TITLE_QUOTED_TAG_RE = re.compile(r"^(?P<title>[^\n『「]{2,80}?)\s*[『「]"
                                 r"(?P<tag>[^』」]{1,80})[』」]\s*$")
# `A(…) - B`：左边是带括号的写法、右边才是曲名（#64：
# `夢音リアト(ボウネリアト) - ロミオとシンデレラ` → `ロミオとシンデレラ`）
PAREN_DASH_RE = re.compile(r"^[^\n]{1,60}?[（(][^（()）]{1,60}[）)]\s+[-–—]\s+"
                           r"(?P<title>[^\n]{2,80})$")
# `…でオリジナル曲：Y`（`和音マコでオリジナル曲：私と黒メガネと。`）
DE_ORIGINAL_RE = re.compile(r"^.{2,40}?で\s*(?:オリジナル曲|オリジナル)\s*[:：]\s*"
                            r"(?P<title>[^\n]{2,60})$")
# `Xオリジナル曲「Y」`（`テトミクリンレンオリジナル曲「星が弧を描くように」`）
ORIGINAL_QUOTED_RE = re.compile(r"^[^\n『「]{2,30}?(?:オリジナル曲|オリジナル)\s*[『「]"
                                r"(?P<title>[^』」]{2,60})[』」]\s*(?:【[^】]*】)?\s*$")
# `[UTAU]歌手名 曲名`：方括号里是引擎、接着是歌手、空格后才是曲名
BRACKET_ARTIST_RE = re.compile(r"^\[(?:UTAU|VOCALOID|ボカロ|VOICEROID)\]\s*"
                               r"(?P<artist>[^\s]{1,24})\s+(?P<title>[^\n]{2,60})$")
# 同一个句式但歌手名带空格（`[UTAU]犬音 へいわ 耳のあるロボットの唄`）
BRACKET_ENGINE_RE = re.compile(r"^\[(?:UTAU|VOCALOID|ボカロ|VOICEROID)\]\s*(?P<rest>[^\n]{2,80})$")
# `A×B／X`：左边是歌姬组合、`／` 右边才是曲名（`初音ミク×雪歌ユフ／向こう（オリジナル）`）
MIX_SLASH_RE = re.compile(r"^[^\n／/]{0,40}?[×ｘ][^\n／/]{0,40}?[／/]\s*"
                          r"(?P<title>[^\n／/]{1,80}?)\s*"
                          r"(?:[（(]\s*(?:オリジナル|カバー|新音源)\s*[）)])?\s*$")
# `X vo.Y`：曲名 + 空白 + `vo.` 歌姬（`水底　vo.初音ミク・根音ネネ`）
VO_RE = re.compile(r"^(?P<title>[^\n]{1,80}?)\s+[vVｖＶ][oOｏＯ][.．]\s*[^\n]{1,60}$")
# `Aが歌う『X』`（`ゆっくりが歌う『LEVEL5-Judgelight-』`）
GA_UTAU_RE = re.compile(r"^[^\n『「]{1,40}?が歌う\s*[『「](?P<title>[^』」]{1,80})[』」]\s*$")
# `Aで「X」`（`UTAU三人娘で「エレクトロワールド」`）。只认 `「」`：`和音マコで『ワールドイズマイン』`
# 是站上原样的曲名，不能切（既有用例盯着这一点）。
DE_QUOTED_RE = re.compile(r"^[^\n『「]{1,40}?で\s*「(?P<title>[^』」]{1,80})」\s*$")
# `Aに「X」を歌ってもらった`（`重音テトに「炉心融解」を歌ってもらった`）
NI_QUOTED_RE = re.compile(r"^[^\n『「]{1,30}?に\s*[『「](?P<title>[^』」]{1,80})[』」]\s*を?歌")
# `[歌姫]X[オリジナル]`（`[重音テト]アネモネの涙[オリジナル]`）—— 半角方括号包住的版式词
LEAD_TAG_RE = re.compile(r"^\[[^\[\]]{1,30}\]\s*(?P<title>[^\[\]]{1,80}?)\s*"
                         r"(?:\[[^\[\]]{0,24}\])?\s*$")
# 曲名尾部的噪声：`（一番のみ）`、`(ry 画質修正版`
TITLE_TAIL_NOISE_RES = (
    re.compile(r"\s*[（(]\s*(?:一番のみ|ワンコーラス|short|フル|full)\s*[）)]\s*$", re.I),
    # `Song of WING（紙芝居PV付）` / `初音ミクの消失-DEAD END- (修正版)`：版式附注，不是曲名
    # （用户 2026-12-02 的 #63）
    re.compile(r"\s*[（(]\s*(?:紙芝居\s*PV\s*付|修正版|リテイク|再うp|再投稿|高音質|"
               r"フルver\.?|full\s*ver\.?|オリジナル|新音源|カバー)\s*[）)]\s*$", re.I),
    re.compile(r"\s*\((?:ry)[^)]*\)?\s*.*$", re.I),
    re.compile(r"\s*・カバー\s*$"),
)

# `【…】` / `（…）` 这类括起来的段（视频标题里通常是歌姬 / 引擎标签）
BRACKET_RE = re.compile(r"[【\[（(]([^】\]）)]{1,40})[】\]）)]")
# 标题括号里明显不是歌姬的标签（判断「片假名转罗马字」兜底时跳过）
NON_VOCALIST_TAGS = frozenset((
    "オリジナル", "オリジナル曲", "カバー", "歌ってみた", "演奏してみた", "踊ってみた",
    "utau", "vocaloid", "ボカロ", "新音源", "音源配布", "手描き", "手書き", "pv", "mmd",
    "full", "fullver", "フル", "short", "本家", "替え歌", "アレンジ", "remix",
))


def title_match_key(text: str) -> str:
    """标题比较用的键：全角 / 半角统一（NFKC）、去掉空白、大小写不敏感。

    移植自 create-tool 的 `utils/string.py`：2026-10-23 踩过 voca.wiki《5℃》，
    全角「５℃」与半角「5℃」是两条不同条目，原来的字符串完全相等比较会漏。
    """
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).casefold()


# ---------------------------------------------------------------- 歌姬表（可选）

# 已知歌姬名 → 站上写法，只建一次。默认空：纯后处理不联网、不依赖 create-tool 的名字表。
_VOCALISTS: Dict[str, str] = {}


def set_vocalists(mapping: Optional[Dict[str, str]] = None) -> None:
    """设置歌姬名表（`{"重音テト": "重音Teto", ...}`），影响 `AでX` / `[UTAU]歌手 曲名`。

    create-tool 从 `utils/name_converter.py` + 用户词典读这张表；移植版不 import 那些模块，
    所以由调用方（或以后的 phase 2）把表喂进来。不设置 / 传空表时走版式启发式：
    `AでX` 不切（认不出歌姬就不猜），`[UTAU]歌手 曲名` 仍按「引擎 + 歌手 + 曲名」剥短词。
    表里的键和值都会按 `title_match_key()` 归一后作为别名，查表时两种写法都认。
    """
    global _VOCALISTS
    table: Dict[str, str] = {}
    for name, value in (mapping or {}).items():
        key = title_match_key(name)
        canonical = str(value or name).strip()
        canonical_key = title_match_key(canonical)
        if key:
            table.setdefault(key, canonical)
        if canonical_key:
            table.setdefault(canonical_key, canonical)
    _VOCALISTS = table


def vocalist_lookup() -> Dict[str, str]:
    """当前歌姬表（只读；`set_vocalists()` 之前是空 dict）。"""
    return _VOCALISTS


# ---------------------------------------------------------------- 清洗实现


def _unwrap_quotes(text: str) -> str:
    """`『X』` / `「X」`（整句只有这一对引号）→ `X`；否则原样返回。"""
    for opening, closing in WRAPPED_QUOTES:
        if len(text) > len(opening) + len(closing) \
                and text.startswith(opening) and text.endswith(closing) \
                and text.count(opening) == 1 and text.count(closing) == 1:
            return text[len(opening):-len(closing)].strip() or text
    return text


def clean_song_title(text: str) -> str:
    """视频标题 → 曲名。

    规则（都是 create-tool 用户逐轮定的）：

    1. 去掉 `【…】` 段 —— 站上 #52 第 1 名的标题是 `【UTAU連続音】Lilium　【重音テト】`，
       条目里只写 `Lilium`；整条都在括号里时保留原文，不让曲名变空；
    2. **整句**被一对 `『』` / `「」` 包住时去掉那对引号（`『炉心融解(Hard-R.K.mix)』`
       → `炉心融解(Hard-R.K.mix)`）；句内的 `『』`、`（）` 都是原文，不动；
    3. `～カバー～` / `(カバー)` / `【カバー】` 这类「这是翻唱」的记号剥掉
       （`Packaged ～カバー～ 再エンコ版` → `Packaged 再エンコ版`）；
    4. 下面这些「歌姬 + 曲名」混写取曲名（#61 / #62 / #63 / #64 用户逐轮补的句式）：
       `「 １ 」/春歌ナナ` → `1`、`UTAUオリジナル「風が吹いて、雲が晴れて」（欲音ルコ）`
       → `風が吹いて、雲が晴れて`、`teto kasane×komemitsu・時の足音` → `時の足音`、
       `UTAU娘8人で『テトテト☆…』` → `テトテト☆…`、`A配布／B（…カバー）` → B、
       `A：オリジナル曲：B` → B、`A「B」` → B、`Aが「B」歌ってもらった` → B、
       `B『C』`（C 是歌姬）→ B、`A(…) - B` → B。只在「取出来的曲名 ≥2 字」时才用，
       其余情况原样保留。

    洗法是**固定点**：反复洗到结果不再变化（最多 3 轮），保证
    `clean_song_title(clean_song_title(x)) == clean_song_title(x)`。单轮规则只会把标题
    变短或不变（不会变长），所以不会来回振荡；同时注意别把有意义的前缀越洗越短 ——
    `LEVEL5-Judgelight-` / `Double-Action SWORD-FORM` 里的连字符两侧没有空格，
    不是「歌手 - 曲名」的版式，必须原样保留（用户 2026-12-03 的 #64）。
    """
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    for _round in range(3):                     # 固定点：一般 1~2 轮就稳定
        once = _clean_song_title_once(cleaned)
        if once == cleaned:
            break
        cleaned = once
    return cleaned


def _clean_song_title_once(text: str) -> str:
    """洗一遍曲名（`clean_song_title` 的固定点循环用它）。

    整串只有一对 `【…】` 时先拆括号再洗 —— 否则 `SONG_BRACKET_RE` 会把整串删空、
    后面只能原样保留原文（#64 的 `【和音マコ：オリジナル曲：デリュージョン・ガール】`）。
    拆开括号后**真的洗出了曲名**才用，洗不出来仍按原逻辑保留原文（`【歌ってみた】` 不动）。
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    inner = _unwrap_song_brackets(raw)
    if inner != raw:
        by_inner = _clean_song_title_text(inner)
        if by_inner != inner:
            return by_inner
    return _clean_song_title_text(raw)


def _clean_song_title_text(raw: str) -> str:
    """单轮清洗的主流程（去 `【…】` → 去整句引号 → 去翻唱记号 → 取曲名 → 去尾部噪声）。"""
    stripped = SPACE_RE.sub(" ", SONG_BRACKET_RE.sub(" ", raw)).strip() or raw
    stripped = _unwrap_quotes(stripped)
    without_cover = SPACE_RE.sub(" ", COVER_TOKEN_RE.sub(" ", stripped)).strip()
    trimmed = _trim_to_song_title(without_cover or stripped) or without_cover or stripped
    return _strip_title_tail(trimmed)


def _unwrap_song_brackets(text: str) -> str:
    """整串只有一对 `【…】` 时去掉那对括号；否则原样返回。"""
    raw = str(text or "").strip()
    if len(raw) > 2 and raw.startswith("【") and raw.endswith("】") \
            and raw.count("【") == 1 and raw.count("】") == 1:
        return raw[1:-1].strip() or raw
    return raw


def _strip_title_tail(text: str) -> str:
    """去掉曲名尾部的版式噪声（`（一番のみ）`、`(ry 画質修正版`、`・カバー`）。"""
    raw = str(text or "").strip()
    for _round in range(3):                      # 可能连着好几段噪声
        before = raw
        for pattern in TITLE_TAIL_NOISE_RES:
            raw = pattern.sub("", raw).strip()
        if raw == before:
            break
    return raw or str(text or "").strip()


def _bracket_artist_title(text: str) -> str:
    """`[UTAU]歌手名 曲名` → 曲名（歌手名可能有空格，也可能在歌姬表里）。

    `[UTAU]犬音 へいわ 耳のあるロボットの唄`：先按歌姬表找最长的前缀（`犬音 へいわ`），
    找不到再看版式 —— 这类标题是「引擎 + 歌手 + 曲名」，所以歌手带空格时可以取最后一段；
    只剩一段（`[UTAU]夜を越えてゆく オリジナル曲`，`オリジナル曲` 是版式词）时那一段就是曲名。

    与 create-tool 的差异：歌姬表默认空，查表那一步自然跳过，直接走版式启发式。
    """
    match = BRACKET_ENGINE_RE.match(str(text or "").strip())
    if not match:
        return ""
    rest = match.group("rest").strip()
    if not rest:
        return ""
    pieces = [piece for piece in rest.split(" ") if piece]
    while len(pieces) > 1 and pieces[-1].lower() in NON_VOCALIST_TAGS:
        pieces.pop()
    if not pieces:
        return ""
    known = _VOCALISTS
    for count in range(min(3, len(pieces) - 1), 0, -1):
        candidate = " ".join(pieces[:count])
        if title_match_key(candidate) in known:
            title = " ".join(pieces[count:]).strip()
            if len(title) >= 2:
                return _compact_title(title)
    if len(pieces) == 1:
        return _compact_title(pieces[0]) if len(pieces[0]) >= 3 else ""
    # 歌手名没在表里：这类标题是「引擎 + 歌手 + 曲名」，歌手通常是开头一两个短词
    # （`犬音 へいわ 耳のあるロボットの唄`），把开头的短词逐个剥掉。
    remaining = list(pieces)
    while len(remaining) > 1 and len(remaining[0]) <= 4 and len(" ".join(remaining[1:])) >= 4:
        remaining.pop(0)
    if len(remaining) != len(pieces):
        title = " ".join(remaining).strip()
        if len(title) >= 2:
            return _compact_title(title)
    return ""


def _trim_to_song_title(text: str) -> str:
    """`「X」/歌姬`、`前缀「X」（歌姬）`、`A×B・X`、`前缀N人で『X』`、`Xの「Y」`、
    `A - B`、`…でオリジナル曲：Y`、`Xオリジナル曲「Y」`、`[UTAU]歌手 曲名` → `X`。

    用户 2026-12-02（#63 一次补齐）：`A×B／X`、`X vo.Y`、`Aが歌う『X』`、`Aで「X」`、
    `[歌姫]X[オリジナル]`、`Aに「X」を歌ってもらった`、`AでX`（A 是歌姬）。

    用户 2026-12-03（#64 一次补齐）：`A配布／B（…カバー）`、`A：オリジナル曲：B`、
    `オリジナル曲「B」`、`A「B」【…】`、`Aが「B」歌ってもらった`、`B『C』`（C 是歌姬）、
    `A(…) - B`。

    取不出来返回空串（调用方原样保留原文）。
    """
    raw = str(text or "").strip()
    by_engine = _bracket_artist_title(raw)
    if by_engine:
        return by_engine
    for pattern, minimum in ((SLASH_TITLE_RE, 1), (QUOTED_SONG_RE, 2),
                             (VOCALIST_MIX_RE, 2), (ONE_BRACKET_RE, 2),
                             (NO_QUOTED_RE, 2), (DE_ORIGINAL_RE, 2),
                             (COLON_ORIGINAL_RE, 2),
                             (ORIGINAL_QUOTED_RE, 2), (ORIGINAL_LEAD_QUOTED_RE, 2),
                             (MIX_SLASH_RE, 2), (GA_UTAU_RE, 2), (DE_QUOTED_RE, 2),
                             (NI_QUOTED_RE, 2), (GA_KUTTE_MORATTA_RE, 2),
                             (VO_RE, 2), (HAIFU_SLASH_RE, 2),
                             (NAME_QUOTED_RE, 2), (PAREN_DASH_RE, 2),
                             (DASH_TITLE_RE, 2)):
        match = pattern.match(raw)
        if not match:
            continue
        title = _compact_title(match.group("title"))
        if len(title) >= minimum:
            return title
    before_tag = _title_before_quoted_tag(raw)
    if before_tag:
        return before_tag
    leader = _de_vocalist_title(raw)
    if leader:
        return leader
    tagged = LEAD_TAG_RE.match(raw)
    if tagged:
        title = _compact_title(tagged.group("title"))
        if len(title) >= 2:
            return title
    return ""


def _title_before_quoted_tag(text: str) -> str:
    """`B『C』`（C 是翻唱歌姬）→ `B`。

    用户 2026-12-03 的 #64：`Magnet Shot.ver『霧音ニズx光音ツヒ』` 的曲名是
    `Magnet Shot.ver`。但引号前一个字是 で/が/に/を/の 时不切 ——
    `和音マコで『ワールドイズマイン』` 是站上原样的曲名（既有用例盯着这一点）。
    """
    match = TITLE_QUOTED_TAG_RE.match(str(text or "").strip())
    if not match:
        return ""
    title = _compact_title(match.group("title"))
    if len(title) < 2 or title[-1] in "でがにをの":
        return ""
    tag = str(match.group("tag") or "")
    looks_like_names = any(separator in tag for separator in ("x", "×", "ｘ", "X", "&", "＆",
                                                              "、", ","))
    if not looks_like_names and not title.lower().endswith("ver"):
        return ""
    return title


def _de_vocalist_title(text: str) -> str:
    """`AでX`（A 是**已知歌姬**）→ `X`。

    用户 2026-12-02：#63 番外第 4 名 `重音テトで炉心融解` 的曲名是 `炉心融解`。
    只在左边确确实实是歌姬名时才切 —— 否则 `カラオケで歌ってみた` 这类会被切坏。

    与 create-tool 的差异：歌姬表默认空，认不出歌姬 → 返回空串、不切（保留原文）。
    需要这个行为时先 `set_vocalists({"重音テト": "重音Teto", ...})`。
    """
    match = re.match(r"^(?P<who>[^\n]{2,20}?)で\s*(?P<title>[^\n]{2,80})$",
                     str(text or "").strip())
    if not match:
        return ""
    who = title_match_key(_compact_title(match.group("who")))
    if not who:
        return ""
    known = _VOCALISTS
    if who not in known:
        return ""
    title = _compact_title(match.group("title"))
    return title if len(title) >= 2 else ""


def _compact_title(title: str) -> str:
    """去掉引号里的空白；整串是数字时换成半角（`「 １ 」/春歌ナナ` 的曲名是 `1`）。"""
    text = str(title or "").strip(" 　")
    compact = SPACE_RE.sub("", text)
    if compact.isdigit():
        return unicodedata.normalize("NFKC", compact)
    return text


def core_title(text: str) -> str:
    """搜索用的曲名（与 `clean_song_title` 同源，留着这个名字是为了以后好改规则）。"""
    return clean_song_title(text)


# ---------------------------------------------------------------- 翻唱判断

COVER_WORDS = ("カバー", "歌ってみた", "歌ってもら", "歌わせて", "が歌う", "トレス", "翻唱",
               "covered by", "cover",
               # 用户 2026-12-03 的 #64：这几类也是翻唱。`mmd` 比较前会 lower。
               "mmd", "踊ってみた", "を踊って", "踊ってもら", "童謡", "替え歌", "歌って貰")
# 明显是原创的字样：只有它们、没有任何翻唱字样时才判「不是翻唱」
ORIGINAL_WORDS = ("オリジナル", "書き下ろし", "新曲", "original")
# 简介里「这是在翻唱」的线索（标题/tag 没写时再看简介）。
# `mmd` 不放进这里：简介里提到 MMD 往往只是说用了 MMD 素材，不代表这是翻唱。
COVER_HINTS = ("本家", "原曲", "カバー", "歌ってみた", "covered by", "原曲様", "歌わせてみた",
               "元ネタ", "元動画", "歌ってもら", "歌わせて", "歌ってくれ", "歌わせていただ",
               "歌ってもらい", "踊ってみた", "を踊って", "踊ってもら", "童謡", "替え歌",
               "歌って貰")
# 「〇〇を××に歌ってもらいました」这种把曲名当宾语的写法也是翻唱（用户 2026-11-19）：
# 第 61 期第 11 名 sm9250978 的简介是「…初音ミクの消失をドナルドに歌ってもらいました」，
# 标题/tag 里一个翻唱字样都没有，以前就判成「不是翻唱」。
COVER_SENTENCE_RE = re.compile(r"[^\n]{2,60}?を[^\n。]{0,30}?歌(?:って|わせて|ってもら)")
# 简介里**引用了别的稿件当原曲**（用户 2026-11-16 提到的那两首就是这么判出来的）：
#   sm8758782 →「曲はsm4414892をショートバージョンに編集」
#   sm8752783 →「元ネタは…sm3787346」（这句在 nicolog 的説明里）
# 原创曲不会把别人的 sm 号当作「曲は / 原曲」引用，所以这条很可靠。
SOURCE_HINT_RE = re.compile(r"(?:曲|原曲|元曲|本家|元ネタ|元動画)[^\n。]{0,16}s[mn]\d+")


def looks_like_cover(info: Optional[dict]) -> bool:
    """这条稿件是不是**翻唱**（站上 `|翻唱 = 1` 那种）—— 只看 n 站元数据 / 标题。

    依据（按可信度）：

    1. 标题 / tag 里有 `カバー`（`【UTAUカバー】`）、`歌ってみた`、`歌わせて`、`歌ってもら`、
       `トレス`（描图 MAD）、`翻唱`、`cover`；
    2. 标题 / tag 没写，但**简介**里提到 `本家` / `原曲` / `カバー` / `歌ってみた`（UP 主自己
       写「本家様」就是在说这是翻唱），或者把别人的稿件当原曲引用（`曲はsm…`）；
    3. 只有 `オリジナル` / `書き下ろし` 这类字样、没有任何翻唱字样 → 不是。

    判断是启发式的（用户 2026-11-16 要求「通过 n 站视频的简介判断」），所以表格里这一格
    永远可改：程序只在空着的时候填。
    """
    if not info:
        return False
    title = str(info.get("title") or "")
    tags = " ".join(str(tag) for tag in (info.get("tags") or []))
    description = str(info.get("description") or "")
    head = f"{title} {tags}".lower()
    if any(word in head for word in COVER_WORDS):
        return True
    body = description.lower()
    if any(word in body for word in COVER_HINTS):
        return True
    if SOURCE_HINT_RE.search(description) or COVER_SENTENCE_RE.search(description):
        return True
    if any(word in head for word in ORIGINAL_WORDS):
        return False
    return False


def _cover_from_titles(row: dict) -> bool:
    """没有 n 站元数据时，退一步用**手上有的标题**判翻唱。

    素材是播放列表页抄下来的视频标题（`raw_title`）与我们自己的曲名 —— 实测
    `…～とりぷるばか～【トレスMAD】`、`自作音源で『サイハテ』カバー`、
    `…を歌ってもらいました`、`綿歌チトセ ／ Fire◎Flower 【UTAUカバー】` 都在标题里写着。
    """
    for key in ("raw_title", "标题", "曲名"):
        title = str(row.get(key) or "").strip()
        if title and looks_like_cover({"title": title}):
            return True
    return False


__all__ = [
    "BRACKET_RE", "COVER_HINTS", "COVER_SENTENCE_RE", "COVER_WORDS", "NON_VOCALIST_TAGS",
    "ORIGINAL_WORDS", "SONG_BRACKET_RE", "SOURCE_HINT_RE", "TITLE_TAIL_NOISE_RES",
    "clean_song_title", "core_title", "looks_like_cover", "set_vocalists",
    "title_match_key", "vocalist_lookup",
]
