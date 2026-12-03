# -*- coding: utf-8 -*-
"""《周刊UTAU排行榜》曲名清洗、歌姬过滤与翻唱判断（纯函数，无网络、无 Qt、无 app 依赖）。

从桌面工具 `Vocawiki-create-tool` 的 `utils/chart_nico.py`（2026-12-03 的 #65 修复版）
与 `utils/string.py` 的 `title_match_key()` 移植而来。这里负责：

* `clean_song_title()`：视频标题 → 站上条目里的曲名（固定点清洗，幂等）；
* `looks_like_cover()` / `_cover_from_titles()`：标题 / tag / 简介 → 是不是翻唱；
* `normalize_vocalists()` / `filter_vocalists()`：歌姬名归一与按 n 站证据过滤；
* `clean_producer()`：上传者 → P主（去掉其实是歌姬 / 版式词的格子）。

与 create-tool 版本的**唯一行为差异**是歌姬名表：create-tool 直接从
`utils/name_converter.py` + 用户词典建表，这里改成可选的模块级表：

    from bots.utau_chart.text import set_vocalists
    set_vocalists({"重音テト": "重音Teto", "初音ミク": "初音未来"})

内置的 `EXTRA_VOCALIST_ALIASES`（#65 站上惯用写法）与 `GENERIC_VOCALIST_KEYS`
（不能当歌姬名的版式 / 引擎词）始终生效；`set_vocalists()` 只补用户表。
没有 `set_vocalists()` 时：

* `_de_vocalist_title()`（`AでX`，A 是已知歌姬）只能认出内置别名表里的歌姬
  （`穂歌ソラ` 等），认不出就不切、保留原文；
* `_bracket_artist_title()`（`[UTAU]歌手名 曲名`）查表失败就退版式启发式
  （剥掉开头 ≤4 字的短词），大多数标题的结果与 create-tool 相同；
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
# 曲名尾部的**版式词**（视频排版说明，不是曲名的一部分）。用户 2026-12-03 的 #65 一次补齐：
#   `duet～カサネテ～ MMD版 short PV` → `duet～カサネテ～`
#   `Magnet full.ver『…』` → `Magnet`、`Bad Apple!! feat. nomico` → `Bad Apple!!`
#   `カンタレラ　歌わせてみた` → `カンタレラ`、`鳥の詩 じゃがりこＰアレンジVer` → `鳥の詩`
#   `重音テト×初音ミク　オリジナル曲「Alive」PV` 的尾巴 `PV`
# 单独一组是为了**不动** #63 / #64 那批盯着 `（一番のみ）` 的用例（见 `_strip_title_tail`）。
TITLE_LAYOUT_NOISE_RES = (
    # `short PV` / `full ver` 连写或空格分开都算
    re.compile(r"\s*(?:short|full|ロング|long)[\s.]*(?:pv|ｍｖ|mv)\s*$", re.I),
    re.compile(r"\s*(?:mmd\s*版|mmd版|mmd)\s*$", re.I),
    re.compile(r"\s*(?:pv|ｍｖ|mv)\s*$", re.I),
    re.compile(r"\s*full\s*\.?\s*ver\.?\s*$", re.I),
    # `鳥の詩 じゃがりこＰアレンジVer` / `…〇〇アレンジVer`（前面最多 20 字的编曲者名）
    re.compile(r"\s*[^\s（()）]{0,20}アレンジ\s*ver\.?\s*$", re.I),
    # `Bad Apple!! feat. nomico`（要求前面有空格，别把 `feat` 开头的曲名切坏）
    re.compile(r"\s+feat[.．]?\s*[^\n]+$", re.I),
    # `カンタレラ　歌わせてみた` / `…歌ってみた`。
    # ⚠️ 要求曲名和版式词之间**有空格**：`月読アイと月読ショウタに歌を歌わせてみた`
    # 是站上原样的曲名（#65 的真实行），不能因为结尾是「歌わせてみた」就切掉前半句。
    re.compile(r"\s+歌(?:って|わせて)みた\s*$"),
)
# 整段包在括号里的「引擎／歌姬／版权」版式说明（#65：`携帯写真（UTAU／卯想月レノ／オリジナル）`）。
# 只有括号里**同时有 `/` 或 `／`**、并且含引擎 / 版权词或一个已知歌姬时才整段剥 ——
# `少年期（ドラえもんのやつ）` 这种正常括注不能动。
TRAILING_BRACKET_RE = re.compile(r"\s*[（(](?P<inside>[^（()）]{1,80})[）)]\s*$")
# 组合括号里出现这些词就说明是版式说明（不要求歌姬表命中，快且稳）
LAYOUT_BRACKET_WORDS = ("UTAU", "ＵＴＡＵ", "VOCALOID", "ボカロ", "オリジナル", "カバー",
                        "新音源", "トークロイド", "歌ってみた", "歌わせてみた", "アレンジ",
                        "MMD", "PV", "MV")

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


# ---------------------------------------------------------------- 歌姬表（内置别名 + 可选用户表）

# 歌姬表之外的**兜底别名**（#65 的站上真值：create-tool 的 `user_dict` 里不一定有，
# 但站上就是那么写）。内置生效，不需要调用方喂表。
# 用户 2026-12-03 的 #65 手改清单：`デフォ姉妹` → `Defo姐妹`、`蜜音ばん。` → `蟹音ばん。`、
# `響音ぱん。` → `蟹音ぱん。`；`穂歌ソラ` → `穂歌Sora` 还必须进表，`穂歌ソラでGO MY WAY!!`
# 才能按「已知歌姬 + で + 曲名」切出 `GO MY WAY!!`（`_de_vocalist_title`）。
EXTRA_VOCALIST_ALIASES: Dict[str, str] = {
    "デフォ姉妹": "Defo姐妹",
    "蜜音ばん。": "蟹音ばん。",
    "響音ぱん。": "蟹音ぱん。",
    "穂歌ソラ": "穂歌Sora",
    # 站上惯用写法（`Category:波音律歌曲`）：name_converter 里已经有，这里只做兜底
    "波音リツ": "波音律",
}
# 用户词典里可能混进「通用词 → 名字」的旧映射（历史会话里手填后被 learn 的）。
# 这种键绝不能当歌姬名 —— 否则 `【UTAU】Pane dhiria【重音テト】` 会先命中
# `UTAU → シオンクレバー`，整行歌姬被污染成垃圾。用户真名（`重音テト` 等）照旧进表。
GENERIC_VOCALIST_KEYS = frozenset((
    "utau", "vocaloid", "ボカロ", "voiceroid", "cevio", "voisona", "mmd", "pv", "op", "ed",
    "dance", "dance×mixer", "dancexmixer", "original", "cover", "utauカバー", "utauオリジナル",
    "utau原创", "オリジナル", "カバー", "新音源", "音源配布", "トークロイド", "歌ってみた",
))
# 认不出歌姬时**不要**硬转罗马字的词：它们不是人名，是「合成音声的总称 / 版式词」。
# 用户 2026-12-01 的 #62：`トークロイド` 被转成 `Tookuroido`、`テニミュ` 被转成 `Tenimyu`，
# 条目里成了看不懂的垃圾。
JUNK_VOCALIST_WORDS = frozenset((
    "トークロイド", "ボクロイド", "ボーカロイド", "ボカロ", "ロイド", "テニミュ",
    "っぽいど", "ぼいすろいど", "うたう", "かばー", "からおけ", "そのた", "ふめい",
    "しんおんげん", "おんげん", "オリジナル", "カバー",
    # 以前「硬转罗马字」造出来的那些垃圾（旧缓存里还留着，读进来也要认得出）
    "tookuroido", "tenimyu", "bokaroido", "ramuppoido", "ramuppoi-do",
))
# 「…っぽいど」结尾的一律不是歌手名（`らむっぽいど` / `デフォっぽいど`）
JUNK_NAME_SUFFIXES = ("っぽいど", "ロイド")
NAME_ANNOTATION_RE = re.compile(r"\s*[（(][^（()）]{0,40}[）)]\s*$")
VOCALIST_SEPARATOR_RE = re.compile(r"[、,，/／]+")
ASCII_ONLY_RE = re.compile(r"^[\x00-\x7f]+$")
UPLOADER_BRACKET_RE = re.compile(r"[【\[（(][^】\]）)]*[】\]）)]")

# 已知歌姬名 → 站上写法，只建一次。默认只含内置别名；`set_vocalists()` 再叠加用户表。
_VOCALISTS: Dict[str, str] = {}
# 站上写法（归一键）→ 日文原名；`filter_vocalists()` 用它把中文写法反查回 n 站 tag。
_REVERSE_VOCALISTS: Dict[str, str] = {}


def _is_generic_vocalist_key(name: str) -> bool:
    """这个「名字」其实是引擎 / 版式 / 分类词吗？（不能当歌姬名）

    用户 2026-12-03 的 #65：create-tool 的 `user_names.yaml` 里有 `UTAU: シオンクレバー`、
    `MMD: …` 这类历史手填，`vocalist_lookup()` 要是照单全收，`【UTAU】` 标签就会被认成一个
    歌姬。这里把 `NON_VOCALIST_TAGS`、`GENERIC_VOCALIST_KEYS` 和 `_is_junk_name()` 判定的
    垃圾一起挡掉。
    """
    text = str(name or "").strip()
    if not text:
        return True
    key = title_match_key(text)
    if key in GENERIC_VOCALIST_KEYS or key in NON_VOCALIST_TAGS:
        return True
    return _is_junk_name(text)


# 公开别名：调用方挡掉「UTAU → 某歌姬」这种脏映射时用
is_generic_vocalist_key = _is_generic_vocalist_key


def _is_junk_name(name: str) -> bool:
    """`トークロイド` / `テニミュ` 这种「不是人名」的写法（歌姬、P主 都要过滤）。"""
    text = str(name or "").strip().strip("【】[]()（）")
    if not text:
        return True
    key = title_match_key(text)
    if key in JUNK_VOCALIST_WORDS or text.lower() in JUNK_VOCALIST_WORDS:
        return True
    return any(text.endswith(suffix) for suffix in JUNK_NAME_SUFFIXES)


def set_vocalists(mapping: Optional[Dict[str, str]] = None) -> None:
    """设置歌姬名表（`{"重音テト": "重音Teto", ...}`），影响 `AでX` / `[UTAU]歌手 曲名`。

    create-tool 从 `utils/name_converter.py` + 用户词典读这张表；移植版不 import 那些模块，
    所以由调用方把表喂进来，内置的 `EXTRA_VOCALIST_ALIASES` 始终保留。
    不设置 / 传空表时走版式启发式：`AでX` 只认内置别名，`[UTAU]歌手 曲名` 仍按
    「引擎 + 歌手 + 曲名」剥短词。表里的键和值都会按 `title_match_key()` 归一后作为别名，
    查表时两种写法都认；同时记下反查表（站上写法 → 日文原名），给 `filter_vocalists()` 用。
    """
    global _VOCALISTS, _REVERSE_VOCALISTS
    pairs = dict(EXTRA_VOCALIST_ALIASES)
    pairs.update(mapping or {})
    table: Dict[str, str] = {}
    reverse: Dict[str, str] = {}
    for name, value in pairs.items():
        canonical = str(value or name).strip()
        if not canonical or _is_generic_vocalist_key(name) or _is_generic_vocalist_key(canonical):
            continue
        key = title_match_key(name)
        canonical_key = title_match_key(canonical)
        if key:
            table.setdefault(key, canonical)
        if canonical_key:
            table.setdefault(canonical_key, canonical)
        if canonical_key and str(name).strip() and str(name).strip() != canonical:
            reverse.setdefault(canonical_key, str(name).strip())
    _VOCALISTS = table
    _REVERSE_VOCALISTS = reverse
    for japanese, chinese in EXTRA_VOCALIST_ALIASES.items():
        _REVERSE_VOCALISTS.setdefault(title_match_key(chinese), japanese)


def vocalist_lookup() -> Dict[str, str]:
    """当前歌姬表（只读；含内置 `EXTRA_VOCALIST_ALIASES`，`set_vocalists()` 叠加用户表）。"""
    return _VOCALISTS


def _reverse_vocalists() -> Dict[str, str]:
    """站上写法（归一键）→ 日文原名（`_VOCALISTS` 的反查表，只读）。"""
    return _REVERSE_VOCALISTS


# 模块导入时就装上内置别名（`穂歌ソラ` 等），保证 `clean_song_title()` 开箱能认 #65 的歌姬。
set_vocalists()


def _split_vocalist_names(text: str) -> List[str]:
    """`重音テト、巡音ルカ(VOCALOID)` → `["重音テト", "巡音ルカ"]`（剥尾部括注、去重）。"""
    names: List[str] = []
    for piece in VOCALIST_SEPARATOR_RE.split(str(text or "")):
        name = NAME_ANNOTATION_RE.sub("", piece).strip(" 　")
        if name and name not in names:
            names.append(name)
    return names


def _extra_vocalist_alias(name: str) -> str:
    """`EXTRA_VOCALIST_ALIASES` 里的兜底写法（`デフォ姉妹` → `Defo姐妹`）。"""
    if not name:
        return ""
    for japanese, chinese in EXTRA_VOCALIST_ALIASES.items():
        if name == japanese or title_match_key(name) == title_match_key(japanese) \
                or title_match_key(name) == title_match_key(chinese):
            return chinese
    return ""


def normalize_vocalists(text: str) -> str:
    """把「歌姬」这一格归一成站上写法：`重音テト、初音ミク` → `重音Teto、初音未来`。

    顺序：歌姬表（`set_vocalists()` 的 + 内置 `EXTRA_VOCALIST_ALIASES`）→ 实在认不出
    就**原样保留**（不瞎改）。用户 2026-12-03 的 #65：

    * 每个名字先剥掉尾部括注（`巡音ルカ(VOCALOID)` → 查表、`Kiddo（音声切り出し）` → `Kiddo`）；
    * 归一后**同一个人只留一次**（`波音リツ、波音律` → `波音律`、`重音テト、重音テト`
      → `重音Teto`），分隔符统一成 `、`。

    与 create-tool 的差异：没有 `name_converter` / 片假名转罗马字兜底，认不出就留原文
    （create-tool 会把「汉字 + 假名」拼成罗马字，这里不猜）。
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    found: List[str] = []
    known = vocalist_lookup()
    for name in _split_vocalist_names(raw):
        if not name or _is_junk_name(name):
            continue
        key = title_match_key(name)
        value = known.get(key) or _extra_vocalist_alias(name) or name
        if value and value not in found:
            found.append(value)
    return "、".join(found)


def filter_vocalists(text: str, info: Optional[dict] = None, title: str = "") -> str:
    """把 AI / OCR 抄来的歌姬名过滤一遍：只留 n 站能对上的（用户 2026-12-03 的 #65）。

    判断依据（强证据，按顺序）：

    * `info["tags"]` 里有这个名字（`重音テト` / `重音Teto` 都算，靠反查表把中文写法
      换回日文原名再比）；
    * 名字的**日文原名 / 站上写法**出现在 `info["title"]` 或传入的 `title`（一般是
      `raw_title`）里 —— 标题里写着 `【重音テト】` 就说明这一行确实用了它。

    `Kiddo（音声切り出し）` 这种括注先剥掉再比；分隔符统一成 `、`。
    **一个都命不中时原样返回**：宁可保留可疑数据，也不能因为 n 站 tag 不全就把整格清空
    （`ユーザー` 只写了歌姬没打 tag 的稿件不少）。

    与 create-tool 的差异：没有 `name_converter` 的完整名字表，只有内置别名 + 调用方
    `set_vocalists()` 喂进来的表；`info` / `title` 都没有时直接返回原值（不猜）。
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    names = _split_vocalist_names(raw)
    if not names:
        return raw
    tag_keys = {title_match_key(tag) for tag in ((info or {}).get("tags") or [])
                if str(tag or "").strip()}
    title_texts = []
    if info:
        title_texts.append(str(info.get("title") or ""))
    title_texts.append(str(title or ""))
    title_keys = [title_match_key(text) for text in title_texts if str(text or "").strip()]
    if not tag_keys and not title_keys:
        return raw                               # 没有任何强证据：别乱删
    known = vocalist_lookup()
    reverse = _reverse_vocalists()

    def _supported(name: str) -> bool:
        key = title_match_key(name)
        keys = {key}
        canonical = known.get(key) or ""
        if canonical:
            keys.add(title_match_key(canonical))
        japanese = reverse.get(key) or (reverse.get(title_match_key(canonical)) if canonical else "")
        if japanese:
            keys.add(title_match_key(japanese))
        keys.discard("")
        if any(candidate in tag_keys for candidate in keys):
            return True
        return any(candidate in title_key for candidate in keys for title_key in title_keys)

    kept = [name for name in names if _supported(name)]
    if not kept:
        return raw
    # 保留下来的名字顺手归一成站上写法（`巡音ルカ` → 表里的写法）
    return "、".join(normalize_vocalists(name) or name for name in kept)


def _join_name_pair(text: str) -> str:
    """空格隔开的两个名字 → `、`（#65：`ひいな アボカドP` → `ひいな、アボカドP`）。

    只处理「两段、都带非 ASCII 文字」的情况 —— `Hazuki Kai` / `DJ 横山` 这种
    本来就是英文 / 罗马字写法（或者第一段是纯 ASCII 缩写）的 P主名不能动。
    """
    stripped = str(text or "").strip()
    pieces = [piece for piece in stripped.split(" ") if piece]
    if len(pieces) != 2 or not all(len(piece) >= 2 for piece in pieces):
        return stripped
    if any(ASCII_ONLY_RE.match(piece) for piece in pieces):
        return stripped
    return "、".join(pieces)


def clean_producer(name: object, vocalist: object = "") -> str:
    """n 站的上传者 → `P主`；明显不是 P主的丢掉。

    用户 2026-12-01 的 #62 实测：上传者这一格常常是错的东西 ——
    `【Teto Kasane】`（其实是歌姬）、`スピカ`（歌姬名）、`デフォ姉妹 デフォ子`（两个歌姬）。
    规则：去掉 `【…】` 之类的括号内容；与 `歌姬` 相同、或是歌姬名、或落在
    `JUNK_VOCALIST_WORDS` 里的，一律当作没有 P主（留空总比写错好）。
    空格隔开的两个名字按站上写法用 `、` 连（#65）。
    """
    text = str(name or "").strip()
    if not text:
        return ""
    stripped = UPLOADER_BRACKET_RE.sub(" ", text).strip()
    stripped = SPACE_RE.sub(" ", stripped).strip()
    if not stripped:
        return ""                                # 整格只有 `【Teto Kasane】` 这种，扔掉
    if _is_junk_name(stripped):
        return ""
    vocalist_text = str(vocalist or "").strip()
    if vocalist_text:
        wanted = {title_match_key(piece) for piece in re.split(r"[、,，/／]+", vocalist_text)
                  if piece.strip()}
        if title_match_key(stripped) in wanted:
            return ""
    if title_match_key(stripped) in vocalist_lookup():
        return ""                                # 这一格其实是歌姬
    return _join_name_pair(stripped)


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
    5. 尾部版式词（#65）：`short PV` / `MMD版` / `full.ver` / `feat. 歌手` /
       `…アレンジVer` / `歌ってみた` / `歌わせてみた` 与 `（UTAU／歌姬／オリジナル）`
       组合括号都剥掉（`Bad Apple!! feat. nomico` → `Bad Apple!!`）。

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
    """去掉曲名尾部的版式噪声（`（一番のみ）`、`(ry 画質修正版`、`・カバー`）。

    #65 起把「版式词」（`PV` / `MMD版` / `short PV` / `full.ver` / `feat. xxx` /
    `歌わせてみた` / `…アレンジVer`）和「（UTAU／歌姬／オリジナル）」组合括号也一起剥。
    这些只在**尾部**生效，反复剥到不变（最多 3 轮）—— 剥完常常会露出上一层的版式词
    （`…オリジナル曲「Alive」PV` 先掉 `PV`，下一轮才切得进 `オリジナル曲「Alive」`）。
    """
    raw = str(text or "").strip()
    for _round in range(3):                      # 可能连着好几段噪声
        before = raw
        for pattern in (*TITLE_TAIL_NOISE_RES, *TITLE_LAYOUT_NOISE_RES):
            raw = pattern.sub("", raw).strip()
        raw = _strip_layout_bracket(raw)
        if raw == before:
            break
    return raw or str(text or "").strip()


def _strip_layout_bracket(text: str) -> str:
    """剥掉尾部的「（UTAU／歌姬／オリジナル）」组合括号（#65：`携帯写真（…）`→`携帯写真`）。

    只认括号里**同时有 `/` 或 `／`**、并且含引擎 / 版权词（见 `LAYOUT_BRACKET_WORDS`）
    或一个歌姬表里认得出来的名字。`少年期（ドラえもんのやつ）` 这种正常括注原样保留。

    与 create-tool 的差异：歌姬表默认只含内置别名（见 `set_vocalists()`），
    所以「括号里全是歌姬名」的情况要调用方喂过表才认；版式词命中不依赖表。
    """
    raw = str(text or "").strip()
    match = TRAILING_BRACKET_RE.search(raw)
    if not match:
        return raw
    inside = match.group("inside")
    pieces = [piece.strip() for piece in re.split(r"[／/]", inside) if piece.strip()]
    if len(pieces) < 2:
        return raw
    lowered = inside.casefold()
    if not any(word.casefold() in lowered for word in LAYOUT_BRACKET_WORDS):
        known = vocalist_lookup()
        if not any(title_match_key(piece) in known for piece in pieces):
            return raw
    return raw[:match.start()].strip() or raw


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

    与 create-tool 的差异：歌姬表默认只含内置别名（`EXTRA_VOCALIST_ALIASES`），
    认不出歌姬 → 返回空串、不切（保留原文）。需要认更多歌姬时先
    `set_vocalists({"重音テト": "重音Teto", ...})`。
    """
    match = re.match(r"^(?P<who>[^\n]{2,20}?)で\s*(?P<title>[^\n]{2,80})$",
                     str(text or "").strip())
    if not match:
        return ""
    who = title_match_key(_compact_title(match.group("who")))
    if not who:
        return ""
    known = _VOCALISTS
    if who not in known:                          # `set_vocalists()` 里含内置别名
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

# 明确的「这是翻唱」字样（标题 / tag 里出现就直接判翻唱，压过「原曲标记」）。
# 用户 2026-12-03 的 #65：`カバー` / `歌ってみた` / `翻唱` / `cover` / `トレス` 这些
# 是作者自己写明的翻唱，`オリジナル曲` 标记不能把它们压掉。
COVER_WORDS = ("カバー", "歌ってみた", "歌ってもら", "歌わせて", "が歌う", "トレス", "翻唱",
               "covered by", "cover", "歌って貰")
# 版式类的翻唱线索（用户 2026-12-03 的 #64 / #65）：MMD 舞蹈、踊ってみた、童謡、替え歌。
# 这些没有上面那批「明确翻唱词」硬，**原曲标记优先于它们**（`【オリジナル曲】` 的
# Pillow Talk 就不能因为标题里带 MMD / 简介带了弱线索被判成翻唱）。
LAYOUT_COVER_WORDS = ("mmd", "mikumikudance", "踊ってみた", "を踊って", "踊ってもら",
                      "童謡", "替え歌")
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
# 播放列表抄下来的标题里的**高置信**翻唱 / 版式记号（#65：删稿、取不到元数据的行用）。
# MMD / 踊ってみた / 歌ってみた 都在这里 —— 这类标题哪怕同时写着 `オリジナル` 也照样是
# 舞蹈 / 翻唱稿（`【MMD】…を踊ってみた`），不能因为原曲标记就漏判。
TITLE_COVER_MARK_RE = re.compile(
    r"mmd|miku\s*miku\s*dance|踊ってみた|を踊って|歌ってみた|歌わせてみた|カバー|トレス|"
    r"替え歌|童謡|翻唱", re.I)


def looks_like_cover(info: Optional[dict]) -> bool:
    """这条稿件是不是**翻唱**（站上 `|翻唱 = 1` 那种）—— 只看 n 站元数据 / 标题。

    依据（按可信度，用户 2026-12-03 的 #65 调整过优先级）：

    1. `セルフカバー` / `self cover` → **不是**（自我翻唱 = 作者自己的歌）；
    2. 标题 / tag 里有明确翻唱词（`カバー`、`歌ってみた`、`歌わせて`、`歌ってもら`、
       `が歌う`、`トレス`、`翻唱`、`cover`）→ **是**（哪怕同时写着 `オリジナル`）；
    3. 标题 / tag 有 `オリジナル` / `書き下ろし` / `新曲` / `original` 且没有明确翻唱词
       → **不是**（治 #65 的 Pillow Talk【オリジナル曲】误标；简介里的弱线索也不能压过它）；
    4. 标题 / tag 有版式类翻唱词（MMD / 踊ってみた / 童謡 / 替え歌）→ 是；
    5. 标题 / tag 没写，但**简介**里提到 `本家` / `原曲` / `カバー` / `歌ってみた`（UP 主自己
       写「本家様」就是在说这是翻唱），或者把别人的稿件当原曲引用（`曲はsm…`）→ 是；
    6. 其余 → 不是。

    判断是启发式的（用户 2026-11-16 要求「通过 n 站视频的简介判断」），所以表格里这一格
    永远可改：程序只在空着的时候填。
    """
    if not info:
        return False
    title = str(info.get("title") or "")
    tags = " ".join(str(tag) for tag in (info.get("tags") or []))
    description = str(info.get("description") or "")
    head = f"{title} {tags}".lower()
    # 用户 2026-12-03 的 #65：`Pillow Talk` 的稿件标题写着 `【セルフカバー】`，站上这一格
    # 是空的（自我翻唱 = 作者自己的歌，不算「翻唱别人的曲」）。要在 COVER_WORDS 之前判掉，
    # 否则 `セルフカバー` 里的 `カバー` 会先命中。
    if "セルフカバー" in head or "self cover" in head or "selfcover" in head:
        return False
    if any(word in head for word in COVER_WORDS):
        return True
    if any(word in head for word in ORIGINAL_WORDS):
        return False                             # 原曲标记压过简介弱线索 / 版式词
    if any(word in head for word in LAYOUT_COVER_WORDS):
        return True
    body = description.lower()
    if any(word in body for word in COVER_HINTS):
        return True
    if SOURCE_HINT_RE.search(description) or COVER_SENTENCE_RE.search(description):
        return True
    return False


def _cover_from_titles(row: dict) -> bool:
    """没有 n 站元数据时，退一步用**手上有的标题**判翻唱。

    素材是播放列表页抄下来的视频标题（`raw_title`）与我们自己的曲名 —— 实测
    `…～とりぷるばか～【トレスMAD】`、`自作音源で『サイハテ』カバー`、
    `…を歌ってもらいました`、`綿歌チトセ ／ Fire◎Flower 【UTAUカバー】` 都在标题里写着。

    用户 2026-12-03 的 #65：删稿 / 取不到元数据的行先看 `raw_title` 里的**高置信记号**
    （`MMD` / `踊ってみた` / `歌ってみた` / `カバー` / `トレス` …），命中就判翻唱 ——
    这类 OCR 标题常带 `【…】` 版式词，先整体看一遍比逐段猜稳。
    """
    raw = str(row.get("raw_title") or "").strip()
    if raw and TITLE_COVER_MARK_RE.search(raw):
        return True
    for key in ("raw_title", "标题", "曲名"):
        title = str(row.get(key) or "").strip()
        if title and looks_like_cover({"title": title}):
            return True
    return False


# ---------------------------------------------------------------- 曲名是否还是视频标题

TITLE_NOISE_HINT_RE = re.compile(
    r"【[^】]*】|（[^）]{1,40}(?:UTAU|オリジナル|カバー|歌って|MMD|Vo)[^）]*）"
    r"|(?:PV|ＭＭＤ|MMD|歌ってみた|歌わせてみた|feat\.|\bfull\.?ver\b|アレンジVer)",
    re.I)


def _looks_untranslated(title: object) -> bool:
    """曲名看起来还是「视频标题」而不是站上曲名（#65 复盘用，进报告提示人工核对）。"""
    text = str(title or "").strip()
    if not text:
        return False
    return _title_has_video_noise(text)


def _title_has_video_noise(text: str) -> bool:
    if re.search(r"【|】", text):
        return True
    if "（" in text or "(" in text:
        for inside in re.findall(r"[（(]([^（）()]{1,40})[）)]", text):
            if any(word in inside for word in ("UTAU", "オリジナル", "カバー", "歌って",
                                               "MMD", "Vo", "歌姫")):
                return True
    return bool(TITLE_NOISE_HINT_RE.search(text))


__all__ = [
    "BRACKET_RE", "COVER_HINTS", "COVER_SENTENCE_RE", "COVER_WORDS", "EXTRA_VOCALIST_ALIASES",
    "GENERIC_VOCALIST_KEYS", "LAYOUT_BRACKET_WORDS", "LAYOUT_COVER_WORDS", "NON_VOCALIST_TAGS",
    "ORIGINAL_WORDS", "SONG_BRACKET_RE", "SOURCE_HINT_RE", "TITLE_COVER_MARK_RE",
    "TITLE_LAYOUT_NOISE_RES", "TITLE_TAIL_NOISE_RES", "TRAILING_BRACKET_RE",
    "clean_producer", "clean_song_title", "core_title", "filter_vocalists",
    "is_generic_vocalist_key", "looks_like_cover", "normalize_vocalists", "set_vocalists",
    "title_match_key", "vocalist_lookup",
]
