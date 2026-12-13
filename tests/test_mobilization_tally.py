"""动员令计分（bots/mobilization_tally）的单测：全部离线，不读写维基。

口径对照：`Vocawiki:动员令/2027年冬/计分规则`
（歌曲 1.5、翻译 字节/150、注音 0.2、榜单按系列 10/15/20/30、模板 每 10 链接 1 分、
P主等条目 字节/200 且按创建版本、内容扩充 ≥500 字节）。
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest import mock

from bots.mobilization_tally import mobilization_tally as mt
from bots.mobilization_tally import presets as pr
from bots.mobilization_tally import update_scoreboard as us
from bots.mobilization_tally.utils import CST, adjust, count_bytes, count_bytes_simple

SCOREBOARD = """{{../导航}}

说明文字。

== -{[[U:甲|甲]]}- ==
=== 创建歌曲 ===
#[[旧条目]]（+1.50）

== -{[[U:乙|乙]]}- ==
"""

RANKING = """{{../导航}}

排行榜由机器人自动维护。

== 排行榜 ==
"""


class FakeCategory:
    def __init__(self, name):
        self._name = name

    def title(self, with_ns: bool = False):
        return self._name


class FakePage:
    """够用的假 Page：分类、正文、标题。"""

    def __init__(self, title, text="", categories=()):
        self._title = title
        self.text = text
        self._categories = list(categories)

    def title(self, as_link: bool = False, allow_interwiki: bool = True):
        return f"[[{self._title}]]" if as_link else self._title

    def categories(self):
        return [FakeCategory(name) for name in self._categories]

    def site(self):
        return None


def _contribution(page, **kwargs):
    data = {"page": page, "ns": 0, "new": True, "minor": False, "comment": "",
            "revid": 1, "user": "甲"}
    data.update(kwargs)
    return data


# ---------------------------------------------------------------- 分数线

class ScoreMathTest(TestCase):
    def test_song_is_one_and_a_half(self):
        self.assertEqual(1.5, pr.SONG_POINTS)

    def test_translation_divides_by_150(self):
        self.assertEqual(2.0, pr.translation_points(300))
        self.assertEqual(0.67, pr.translation_points(100))
        self.assertEqual(0.0, pr.translation_points(0))

    def test_furigana_is_point_two(self):
        self.assertEqual(0.2, pr.FURIGANA_POINTS)

    def test_ranking_points_follow_the_series_table(self):
        self.assertEqual(20, pr.ranking_points("周刊VOCAL Character & UTAU排行榜341"))
        self.assertEqual(20, pr.ranking_points("周刊UTAU排行榜340"))
        self.assertEqual(15, pr.ranking_points("周刊虚拟歌手外语排行榜112"))
        self.assertEqual(10, pr.ranking_points("NICONICO VOCALOID SONGS TOP20/第196期"))
        self.assertEqual(10, pr.ranking_points("NICONICO VOCALOID SONGS TOP20/2026年"),
                         "年度页只有一个榜，按系列算 10 分（2026-12-06 反馈）")
        self.assertEqual(20, pr.ranking_points("虚拟歌手外语排行榜特刊25"),
                         "特刊默认 20，主持人复核后可以改小，机器人不覆盖")

    def test_template_counts_ten_links_per_point(self):
        self.assertEqual(0.0, pr.template_points(0))
        self.assertEqual(0.1, pr.template_points(1))
        self.assertEqual(0.2, pr.template_points(2))
        self.assertEqual(1.0, pr.template_points(10))
        self.assertEqual(2.5, pr.template_points(25))
        self.assertEqual(4.2, pr.template_points(42))

    def test_article_divides_by_200(self):
        self.assertEqual(2.0, pr.article_points(400))
        self.assertEqual(0.0, pr.article_points(-10))

    def test_expand_needs_500_raw_bytes(self):
        self.assertIsNone(pr.expand_points(499, 480))
        self.assertEqual(2.5, pr.expand_points(500, 500))
        self.assertIsNone(pr.expand_points(600, -5), "有效字节没增加就不记（机械填表的情况）")
        self.assertIsNone(pr.expand_points(600, 0))


class ByteTest(TestCase):
    def test_plain_bytes(self):
        self.assertEqual(12, count_bytes_simple("同一夜啊"))

    def test_mechanical_templates_count_a_quarter(self):
        text = "{{Producer_Song|a=" + "x" * 396 + "}}"
        raw = count_bytes_simple(text)
        self.assertEqual(round(raw * 0.25), count_bytes(text))

    def test_playlist_counts_a_tenth(self):
        text = "{{playlist|" + "y" * 100 + "}}"
        self.assertEqual(round(count_bytes_simple(text) / 10), count_bytes(text))

    def test_album_templates_count_a_tenth(self):
        """规则那句「歌曲列表以及专辑列表和专辑信息栏…只计算十分之一」。"""
        for name in ("Tracklist", "Album Infobox"):
            text = "{{" + name + "|" + "y" * 100 + "}}"
            self.assertEqual(round(count_bytes_simple(text) / 10), count_bytes(text), name)

    def test_unclosed_playlist_still_gets_the_discount(self):
        """`Sa骨` 的创建版本：`{{Playlist|` 忘了收尾，折扣不能整段失效。"""
        rows = "\n".join(["{{Songcard|a=" + "x" * 96 + "}}" for _ in range(5)])
        text = "{{Playlist|\n" + rows
        self.assertEqual(round(count_bytes_simple(text) / 10), count_bytes(text))

    def test_nested_mechanical_rows_are_found(self):
        """作品行套在 `{{Producer}}` 里时也要算得到（只看最外层会一个都数不到）。"""
        row = "{{Producer Song|name=" + "x" * 396 + "}}"
        text = "{{Producer|work=" + row + "}}"
        total, row_bytes = count_bytes_simple(text), count_bytes_simple(row)
        self.assertEqual(round(total - row_bytes * 3 / 4), count_bytes(text))

    def test_overlapping_templates_are_only_discounted_once(self):
        """Pinata 的形状：`{{Playlist}}` 里装着作品行，同一批字节不能扣两遍。"""
        row = "{{Producer Song|name=" + "x" * 296 + "}}"
        inner = "{{Playlist|" + "\n".join([row] * 5) + "}}"
        text = "{{Producer|work=" + inner + "}}"
        total = count_bytes_simple(text)
        row_bytes = count_bytes_simple(row) * 5
        only_playlist = count_bytes_simple(inner) - row_bytes   # 包在 playlist 里、不是作品行
        expected = round(total - row_bytes * 3 / 4 - only_playlist * 9 / 10)
        self.assertEqual(expected, count_bytes(text))
        self.assertGreater(count_bytes(text), 100, "扣两遍会算成 0（Pinata 那次）")

    def test_producer_song_outside_a_playlist_is_not_halved(self):
        row = "{{Producer Song|name=" + "x" * 396 + "}}"
        self.assertEqual(round(count_bytes_simple(row) / 4), count_bytes(row))


class RankingPointsTableTest(TestCase):
    """榜单按系列查表计分（[[Special:Diff/292667]]）。

    变体优先于系列：特刊 20、年刊/年榜/年度/「…2026年」30、半年榜 10。
    """

    def test_single_chart_series_score_10(self):
        for title in ("Biliboard术力口周榜/第1期",
                      "Bili Board初音未来独唱曲Top39榜/第2期",
                      "BiliboardB站热门钻头榜TOP15/第1期",
                      "NICONICO VOCALOID SONGS TOP20/第196期",
                      "月刊VOCALOID TOP30 2026年11月号",
                      "周刊MikuMiku排行榜",
                      "不定期刊VOCALOID排行榜",
                      "增刊VOCALOID排行榜"):
            self.assertEqual(10, pr.ranking_points(title), title)

    def test_two_chart_series_score_15(self):
        for title in ("周刊虚拟歌手外语排行榜112",
                      "月刊虚拟歌手外语排行榜202610",
                      "日刊虚拟歌手外语排行榜"):
            self.assertEqual(15, pr.ranking_points(title), title)

    def test_u_issues_score_20(self):
        for title in ("周刊UTAU排行榜62",
                      "周刊VOCALOID & UTAU排行榜356·298",
                      "周刊VOCAL Character & UTAU排行榜930·872"):
            self.assertEqual(20, pr.ranking_points(title), title)

    def test_special_issues_score_20(self):
        self.assertEqual(20, pr.ranking_points("虚拟歌手外语排行榜特刊25"))

    def test_annual_issues_score_30(self):
        for title in ("年刊虚拟歌手外语排行榜2025",
                      "Biliboard2024术力口年榜TOP50",
                      "Bili Board术力口2025年度榜单top100"):
            self.assertEqual(30, pr.ranking_points(title), title)

    def test_niconico_annual_pages_score_10(self):
        """`…/2026年` 这种年度页只有一个榜，和它的期数一样按系列算（2026-12-06 反馈）。"""
        for title in ("NICONICO VOCALOID SONGS TOP20/2026年",
                      "NICONICO VOCALOID SONGS TOP20/2025年",
                      "NICONICO VOCALOID SONGS TOP20/2023年"):
            self.assertEqual(10, pr.ranking_points(title), title)

    def test_half_year_issues_score_10(self):
        for title in ("Bili Board术力口2026上半年度榜单top50",
                      "NICONICO VOCALOID SONGS TOP20/2026上半期"):
            self.assertEqual(10, pr.ranking_points(title), title)

    def test_unknown_series_falls_back_to_10(self):
        pr._UNKNOWN_RANKING_SERIES.discard("某个新榜单/第1期")
        self.assertEqual(10, pr.ranking_points("某个新榜单/第1期"))


class ArticleCategoryTest(TestCase):
    """P主条目扩大到 音乐专辑 / 活动 / 概念 / 用语，`演唱会` 仍然算。"""

    def test_new_article_categories_count(self):
        for name in ("音乐专辑", "活动", "概念", "用语", "演唱会"):
            page = FakePage("某条目", "x" * 400, [name])
            self.assertEqual("[[某条目]]（+2.00）",
                             pr.vj_create_producer(_contribution(page)), name)

    def test_unrelated_categories_still_do_not_count(self):
        page = FakePage("某条目", "x" * 400, ["日本音乐作品"])
        self.assertIsNone(pr.vj_create_producer(_contribution(page)))


class ProducerCreationRevisionTest(TestCase):
    """P主条目按**进入主命名空间那一版**计分，不用当前版本，也不用草稿第一版。"""

    def setUp(self):
        pr.reset_creation_revisions()

    def tearDown(self):
        pr.reset_creation_revisions()

    @staticmethod
    def _page(title, text, revisions, oldest=None):
        page = FakePage(title, text, ["P主"])
        page.revisions = lambda **kwargs: iter(revisions)
        page.oldest_revision = oldest or revisions[0]
        return page

    @staticmethod
    def _reader(stub, moved):
        """按 revid 返回草稿第一版 / 转正版的正文。"""
        return lambda page, revid: moved if revid == 2 else stub

    def test_move_from_user_page_wins(self):
        """`大漠波新` 的形状：草稿 566 字节，转正时 44070 字节。"""
        page = self._page("大漠波新", "x" * 44120, [
            {"revid": 1, "comment": "创建页面，内容为“{{Producer…”"},
            {"revid": 2, "comment": "Kuukigyo移动页面[[User:Kuukigyo/草稿/dmbx]]至[[大漠波新]]，不留重定向"},
            {"revid": 3, "comment": ""},
        ])
        with mock.patch.object(pr, "revision_text", side_effect=self._reader("x" * 566, "x" * 44070)):
            text, revid = pr.creation_revision(page)
        self.assertEqual((44070, 2), (len(text), revid))
        with mock.patch.object(pr, "revision_text", side_effect=self._reader("x" * 566, "x" * 44070)):
            self.assertEqual((220.35, 2), pr.article_creation_points(page))

    def test_direct_creation_uses_the_first_revision(self):
        page = self._page("Kurage", "x" * 400, [{"revid": 5, "comment": "创建页面…"}],
                          oldest={"revid": 5, "timestamp": "2026-12-06T06:23:30Z",
                                  "slots": {"main": {"content": "x" * 400}}})
        text, revid = pr.creation_revision(page)
        self.assertEqual((400, 5), (len(text), revid))
        self.assertEqual(("2026-12-06T06:23:30Z", 5), pr.creation_timestamp(page))

    def test_rename_inside_main_namespace_is_not_a_creation(self):
        """主命名空间之间的改名（不是从 User: 移过来）不算「创建」。"""
        page = self._page("某P", "x" * 400, [
            {"revid": 1, "comment": "创建页面…"},
            {"revid": 2, "comment": "甲移动页面[[旧名字]]至[[某P]]：改名"},
        ], oldest={"revid": 1, "timestamp": "2026-12-02T03:00:00Z",
                   "slots": {"main": {"content": "x" * 400}}})
        text, revid = pr.creation_revision(page)
        self.assertEqual((400, 1), (len(text), revid))

    def test_last_promotion_wins(self):
        """`EasyPop` 的形状：先手滑转正 21 字节、中间 User→User 改名，最后才真正转正。"""
        page = self._page("EasyPop", "x" * 57276, [
            {"revid": 1, "comment": "东方璨巡天移动页面[[User:东方璨巡天/一滴P]]至[[一滴P]]：草稿转正"},
            {"revid": 2, "comment": "清空全部内容"},
            {"revid": 3, "comment": "东方璨巡天移动页面[[User:东方璨巡天/一滴P]]至"
                                   "[[User:东方璨巡天/EasyPop]]，不留重定向"},
            {"revid": 4, "comment": ""},
            {"revid": 5, "comment": "东方璨巡天移动页面[[User:东方璨巡天/EasyPop]]至"
                                   "[[EasyPop]]，不留重定向：草稿转正"},
        ])
        sizes = {1: 21, 2: 0, 3: 0, 4: 57276, 5: 57276}
        with mock.patch.object(pr, "revision_text",
                               side_effect=lambda page_, revid: "x" * sizes[revid]):
            text, revid = pr.creation_revision(page)
        self.assertEqual((57276, 5), (len(text), revid))

    def test_move_between_user_pages_is_not_a_promotion(self):
        self.assertTrue(pr.is_promotion("甲移动页面[[User:甲/草稿]]至[[成品]]：草稿转正"))
        self.assertTrue(pr.is_promotion("甲移动页面[[U:甲/草稿]]至[[成品]]"))
        self.assertFalse(pr.is_promotion("甲移动页面[[User:甲/草稿]]至[[User:甲/成品]]"))
        self.assertFalse(pr.is_promotion("甲移动页面[[旧名字]]至[[新名字]]：改名"))
        self.assertFalse(pr.is_promotion("创建页面，内容为“…”"))

    def test_creation_timestamp_follows_the_promotion(self):
        page = self._page("EasyPop", "", [
            {"revid": 1, "timestamp": "2026-12-06T15:14:40Z",
             "comment": "甲移动页面[[User:甲/草稿]]至[[一滴P]]：草稿转正"},
            {"revid": 5, "timestamp": "2026-12-08T09:16:45Z",
             "comment": "甲移动页面[[User:甲/EasyPop]]至[[EasyPop]]：草稿转正"},
        ])
        with mock.patch.object(pr, "revision_text", return_value="x"):
            self.assertEqual(("2026-12-08T09:16:45Z", 5), pr.creation_timestamp(page))

    def test_history_is_scanned_once_per_page(self):
        page = self._page("大漠波新", "", [{"revid": 2, "comment": "移动页面[[User:a/b]]至[[大漠波新]]"}])
        with mock.patch.object(pr, "revision_text", return_value="x" * 400) as reader:
            pr.creation_revision(page)
            pr.creation_revision(page)
        self.assertEqual(1, reader.call_count)

    def test_stub_revid_from_the_contribution_is_ignored(self):
        """贡献里带的 revid 可能是草稿第一版，不能拿它算分。"""
        page = self._page("大漠波新", "x" * 44120, [
            {"revid": 1, "comment": "创建页面…"},
            {"revid": 2, "comment": "移动页面[[User:a/b]]至[[大漠波新]]"},
        ])
        with mock.patch.object(pr, "revision_text", side_effect=self._reader("x" * 566, "x" * 44070)):
            self.assertEqual((220.35, 2), pr.article_creation_points(page, 1))

    def test_producer_line_uses_the_moved_version(self):
        page = self._page("大漠波新", "x" * 44120, [
            {"revid": 1, "comment": "创建页面…"},
            {"revid": 2, "comment": "移动页面[[User:a/b]]至[[大漠波新]]"},
        ])
        with mock.patch.object(pr, "revision_text", side_effect=self._reader("x" * 566, "x" * 44070)):
            self.assertEqual("[[大漠波新]]（+220.35）",
                             pr.vj_create_producer(_contribution(page, revid=1)))

    def test_current_text_is_only_the_fallback(self):
        page = FakePage("大漠波新", "x" * 400, ["P主"])
        with mock.patch.object(pr, "revision_text", return_value=None), \
                mock.patch.object(pr, "oldest_revision", return_value=(None, None)):
            self.assertEqual("[[大漠波新]]（+2.00）",
                             pr.vj_create_producer(_contribution(page)))


class TranslationAnnotationTest(TestCase):
    """译者署名：`*翻译：{{User|…}}` 三种写法都要认，分数归译者。"""

    def test_template_link_and_bare_name(self):
        for text in ("*翻译：{{User|月隐夜色}}",
                     "*翻译：{{user|月隐夜色}}",
                     "*翻译：[[User:月隐夜色|月隐夜色]]",
                     "*翻譯：[[U:月隐夜色|月隐夜色]]",
                     "*译者：月隐夜色"):
            self.assertEqual(["月隐夜色"], pr.translation_annotators(text), text)

    def test_ref_tail_is_ignored(self):
        text = ("*翻译：{{User|Wecury}}<ref>歌词转载自"
                "[https://petitlyrics.com/lyrics/4451801 プチリリ]。</ref>")
        self.assertEqual(["Wecury"], pr.translation_annotators(text))

    def test_multiple_translators(self):
        text = "*翻译：{{User|甲}}、[[User:乙|乙]]"
        self.assertEqual(["甲", "乙"], pr.translation_annotators(text))

    def test_other_credits_are_not_translators(self):
        self.assertEqual([], pr.translation_annotators("*作词：某某\n*作曲：某某"))

    def _page(self, annotation):
        text = ("{{LyricsKai|original=あ\n|translated=" + "啊" * 100 + "\n}}\n"
                + annotation)
        return FakePage("肠肝胆", text, ["使用VOCALOID的歌曲"])

    def test_editor_who_is_not_the_declared_translator_gets_nothing(self):
        contribution = _contribution(self._page("*翻译：{{User|月隐夜色}}"),
                                     new=False, comment="歌词翻译", user="Zhoumou")
        self.assertIsNone(pr.vj_translate(contribution))

    def test_declared_translator_still_scores(self):
        contribution = _contribution(self._page("*翻译：{{User|月隐夜色}}"),
                                     new=False, comment="歌词翻译", user="月隐夜色")
        self.assertEqual("[[肠肝胆]]（+2.00）", pr.vj_translate(contribution))

    def test_without_annotation_the_editor_scores(self):
        contribution = _contribution(self._page(""), new=False, comment="歌词翻译",
                                     user="Zhoumou")
        self.assertEqual("[[肠肝胆]]（+2.00）", pr.vj_translate(contribution))


class TranslationCreditsTest(TestCase):
    """署名环节：只留报名者，译文为 0 的页面跳过，活动前建好的页标 `new_in_window=False`。"""

    def setUp(self):
        self.pages = {
            "PANI PANI": "*翻译：{{User|Kuukigyo}}\n"
                         "{{LyricsKai|original=あ|translated=" + "啊" * 150 + "}}",
            "站外译者的歌": "*翻译：{{User|某站外用户}}\n"
                            "{{LyricsKai|original=あ|translated=" + "啊" * 150 + "}}",
            "没有译文的歌": "*翻译：{{User|Kuukigyo}}\n{{LyricsKai|original=あ}}",
        }

    def _credits(self, titles, users, window=None, created=None):
        created = created or {}

        class FakeSite:
            def preloadpages(inner, targets, groupsize=50, content=True):
                for page in targets:
                    if page.title() in self.pages:
                        page.text = self.pages[page.title()]
                return iter([])

        def fake_creation_timestamp(page):
            return created.get(page.title(), ("2026-12-05T08:08:00Z", 1))

        with mock.patch.object(mt, "Page", side_effect=lambda site, title: FakePage(title)), \
             mock.patch.object(mt, "creation_timestamp", side_effect=fake_creation_timestamp):
            return mt.translation_credits(FakeSite(), titles, users, window=window)

    def test_only_participants_are_credited(self):
        credits = self._credits(["PANI PANI", "站外译者的歌", "没有译文的歌"],
                                ["Kuukigyo", "Zhoumou"])
        # "啊" * 150 = 450 字节 → 450 / 150 = 3.0；没给窗口就不算「活动期内」
        self.assertEqual({"PANI PANI": {"users": ["Kuukigyo"], "points": 3.0,
                                        "new_in_window": False}}, credits)

    def test_page_created_in_window_is_marked(self):
        credits = self._credits(["PANI PANI"], ["Kuukigyo"],
                                window=(datetime(2026, 12, 1, tzinfo=CST),
                                        datetime(2027, 2, 15, tzinfo=CST)))
        self.assertTrue(credits["PANI PANI"]["new_in_window"])

    def test_page_created_before_the_event_is_not_marked(self):
        """`Poltergeist(Noz.)` 的形状：译文 7 月就在页面里了。"""
        credits = self._credits(["PANI PANI"], ["Kuukigyo"],
                                window=(datetime(2026, 12, 1, tzinfo=CST),
                                        datetime(2027, 2, 15, tzinfo=CST)),
                                created={"PANI PANI": ("2026-07-11T15:28:00Z", 222723)})
        self.assertFalse(credits["PANI PANI"]["new_in_window"])


class BackfillTranslationTest(TestCase):
    """署名者名下还没有这一页的行时补一行；已有的、活动前就有的都不补。"""

    def test_missing_line_is_backfilled(self):
        scoreboard = "== -{[[U:Kuukigyo|Kuukigyo]]}- ==\n=== 创建歌曲 ===\n#[[某歌]]（+1.50）\n"
        additions = mt.backfill_translation_lines(
            {"PANI PANI": {"users": ["Kuukigyo"], "points": 1.5, "new_in_window": True}},
            scoreboard)
        self.assertEqual({"Kuukigyo": {"歌词翻译": ["[[PANI PANI]]（+1.50）"]}}, additions)

    def test_page_from_before_the_event_is_skipped(self):
        """`Poltergeist(Noz.)`：活动前就有的译文不补分（2026-12-08 反馈）。"""
        additions = mt.backfill_translation_lines(
            {"Poltergeist(Noz.)": {"users": ["Kuukigyo"], "points": 11.88,
                                   "new_in_window": False}}, SCOREBOARD)
        self.assertEqual({}, additions)

    def test_existing_line_is_not_added_again(self):
        scoreboard = ("== -{[[U:Kuukigyo|Kuukigyo]]}- ==\n=== 歌词翻译 ===\n"
                      "#[[PANI PANI]]（+1.50）\n")
        additions = mt.backfill_translation_lines(
            {"PANI PANI": {"users": ["Kuukigyo"], "points": 1.5, "new_in_window": True}},
            scoreboard)
        self.assertEqual({}, additions)

    def test_multiple_translators_share_the_points(self):
        additions = mt.backfill_translation_lines(
            {"合唱曲": {"users": ["甲", "乙"], "points": 3.0, "new_in_window": True}},
            SCOREBOARD)
        for name in ("甲", "乙"):
            self.assertEqual(["[[合唱曲]]（+1.50）"], additions[name]["歌词翻译"])


class RefreshDedupeTest(TestCase):
    """`--refresh` 重扫时不给同一次编辑再记一行（字节口径变了也一样）。"""

    SCOREBOARD = """== -{[[U:甲|甲]]}- ==
=== 内容扩充 ===
#[[东京真中]]（+4.88）
"""

    def test_known_lines_are_dropped(self):
        additions = {"甲": {"内容扩充": ["[[东京真中]]（+4.76）"]}}
        kept, dropped = us.drop_known_additions(additions, self.SCOREBOARD)
        self.assertEqual({}, kept)
        self.assertEqual(1, dropped)

    def test_missing_lines_are_kept(self):
        additions = {"甲": {"内容扩充": ["[[另一个条目]]（+4.76）"]}}
        kept, dropped = us.drop_known_additions(additions, self.SCOREBOARD)
        self.assertEqual(0, dropped)
        self.assertEqual(additions, kept)

    def test_zero_score_line_does_not_block(self):
        board = ("== -{[[U:甲|甲]]}- ==\n=== 创建P主/歌姬/引擎条目 ===\n"
                 "#[[某P]]（+0.00）\n")
        additions = {"甲": {"创建P主/歌姬/引擎条目": ["[[某P]]（+2.00）"]}}
        kept, dropped = us.drop_known_additions(additions, board)
        self.assertEqual(0, dropped)
        self.assertEqual(additions, kept)

    def test_only_full_scan_users_are_filtered(self):
        additions = {"甲": {"内容扩充": ["[[东京真中]]（+4.76）"]},
                     "乙": {"内容扩充": ["[[东京真中]]（+4.76）"]}}
        kept, dropped = us.drop_known_additions(additions, self.SCOREBOARD, users=["乙"])
        self.assertEqual(0, dropped, "只有乙是全量重扫，甲那行该照常加")
        self.assertEqual(additions, kept)


class RelocateTranslationTest(TestCase):
    """错记到编辑者名下的翻译行搬到署名者名下（`肠肝胆` 那次）。"""

    SCOREBOARD = """{{../导航}}

== -{[[U:Zhoumou|Zhoumou]]}- ==
=== 创建歌曲 ===
#[[肠肝胆]]（+1.50）

=== 歌词翻译 ===
#[[肠肝胆]]（+10.23）

== -{[[U:月隐夜色|月隐夜色]]}- ==
=== 歌词翻译 ===
#[[肠肝胆]]（+10.23）
#[[彷徨齿轮]]（+5.56）
"""

    def _run(self, credits):
        return us.add_score_lines(self.SCOREBOARD, {}, credits=credits)

    def test_wrong_line_is_dropped(self):
        text, _ = self._run({"肠肝胆": ["月隐夜色"], "彷徨齿轮": ["月隐夜色"]})
        zhoumou = text.split("== -{[[U:月隐夜色|月隐夜色]]}- ==")[0]
        self.assertNotIn("（+10.23）", zhoumou, "Zhoumou 不该再拿这条翻译的分")
        self.assertIn("（+1.50）", zhoumou, "他的创建歌曲分要留着")

    def test_translator_does_not_get_a_second_line(self):
        text, _ = self._run({"肠肝胆": ["月隐夜色"]})
        self.assertEqual(1, text.count("[[肠肝胆]]（+10.23）"))

    def test_empty_category_heading_is_removed(self):
        text, _ = self._run({"肠肝胆": ["月隐夜色"]})
        zhoumou = text.split("== -{[[U:月隐夜色|月隐夜色]]}- ==")[0]
        self.assertNotIn("歌词翻译", zhoumou)

    def test_correct_lines_are_untouched(self):
        text, added = self._run({"彷徨齿轮": ["月隐夜色"]})
        self.assertEqual(0, added)
        self.assertIn("#[[彷徨齿轮]]（+5.56）", text)

    def test_running_twice_is_idempotent(self):
        once, _ = self._run({"肠肝胆": ["月隐夜色"]})
        twice, added = us.add_score_lines(once, {}, credits={"肠肝胆": ["月隐夜色"]})
        self.assertEqual(0, added)
        self.assertEqual(once, twice)


class RescoreTest(TestCase):
    """按当前规则重算**机器人自己写的**行；评委改过的、没记录的一律不动。"""

    SCOREBOARD = """== -{[[U:甲|甲]]}- ==
=== 创建榜单 ===
#[[周刊虚拟歌手外语排行榜112]]（+20.00）
#[[NICONICO VOCALOID SONGS TOP20/2026年]]（+30.00）
#[[虚拟歌手外语排行榜特刊25]]（+10.00）

== -{[[U:乙|乙]]}- ==
=== 创建P主/歌姬/引擎条目 ===
#[[大漠波新]]（+117.12）
#[[手改过的条目]]（+50.00）
"""

    # 机器人上一轮写进去的值：前三行是它写的（与页面一致），后两行没有记录（评委写的）
    RECORDED = {
        pr.RANKING_SCORE_CATEGORY: {
            "周刊虚拟歌手外语排行榜112": {"points": 20.0, "revid": None},
            "NICONICO VOCALOID SONGS TOP20/2026年": {"points": 30.0, "revid": None},
            "虚拟歌手外语排行榜特刊25": {"points": 20.0, "revid": None},
        },
    }

    @staticmethod
    def want(category, title, record):
        if category == pr.RANKING_SCORE_CATEGORY:
            return pr.ranking_points(title), None
        if category == pr.ARTICLE_SCORE_CATEGORY:
            return (2.83, 12345) if title == "大漠波新" else (1.0, 999)
        return None

    def test_bot_written_values_are_rewritten(self):
        text, changes, _, _ = us.rescore_scoreboard(self.SCOREBOARD, self.want,
                                                    self.RECORDED)
        self.assertIn("#[[周刊虚拟歌手外语排行榜112]]（+15.00）", text)
        self.assertIn("#[[NICONICO VOCALOID SONGS TOP20/2026年]]（+10.00）", text)
        self.assertEqual(2, changes)

    def test_judge_edit_is_left_alone(self):
        """特刊 25：记录 20、页面上改成 10 → 评委改过，不动。"""
        text, _, _, _ = us.rescore_scoreboard(self.SCOREBOARD, self.want, self.RECORDED)
        self.assertIn("#[[虚拟歌手外语排行榜特刊25]]（+10.00）", text)

    def test_lines_without_a_record_are_never_touched(self):
        text, changes, _, unrecorded = us.rescore_scoreboard(self.SCOREBOARD, self.want,
                                                             self.RECORDED)
        self.assertIn("#[[大漠波新]]（+117.12）", text)
        self.assertIn("#[[手改过的条目]]（+50.00）", text)
        self.assertEqual(2, unrecorded)

    def test_records_hold_the_written_values_and_revid(self):
        _, _, recorded, _ = us.rescore_scoreboard(self.SCOREBOARD, self.want, self.RECORDED)
        self.assertEqual({"points": 10, "revid": None},
                         recorded[pr.RANKING_SCORE_CATEGORY][
                             "NICONICO VOCALOID SONGS TOP20/2026年"])

    def test_second_run_changes_nothing(self):
        once, _, recorded, _ = us.rescore_scoreboard(self.SCOREBOARD, self.want,
                                                     self.RECORDED)
        twice, changes, _, _ = us.rescore_scoreboard(once, self.want, recorded)
        self.assertEqual(0, changes)
        self.assertEqual(once, twice)

    def test_other_categories_are_not_touched(self):
        text, changes, _, _ = us.rescore_scoreboard(
            "== -{[[U:甲|甲]]}- ==\n=== 创建歌曲 ===\n#[[某歌]]（+9.00）\n", self.want)
        self.assertEqual(0, changes)
        self.assertIn("#[[某歌]]（+9.00）", text)


class ZeroTemplateRescoreTest(TestCase):
    """大家族模板重算成 0 分（蓝链不足 2 个门槛）时把行删掉。

    2026-12-12 反馈：`Template:巡音流歌` 只转写 18 个年份子页，展开后算出 624 个链接
    记了 +62.00，而子页各有一行。现在父模板算得 0 分，这一行必须从计分板消失。
    """

    SCOREBOARD = """== -{[[U:丙|丙]]}- ==
=== 创建大家族模板 ===
#[[Template:巡音流歌/2009]]（+13.80）
#[[Template:巡音流歌]]（+62.00）
"""

    RECORDED = {
        pr.TEMPLATE_SCORE_CATEGORY: {
            "Template:巡音流歌/2009": {"points": 13.8, "revid": None},
            "Template:巡音流歌": {"points": 62.0, "revid": None},
        },
    }

    @staticmethod
    def want(category, title, record):
        if category != pr.TEMPLATE_SCORE_CATEGORY:
            return None
        # 父模板只转写子页 → template_creation_points 返回 None → want 给 0
        return (13.8, None) if title.endswith("/2009") else (0.0, None)

    def test_zero_row_is_deleted(self):
        text, changes, recorded, _ = us.rescore_scoreboard(self.SCOREBOARD, self.want,
                                                           self.RECORDED)
        self.assertNotIn("Template:巡音流歌]]", text)
        self.assertIn("Template:巡音流歌/2009]]（+13.80）", text)
        self.assertEqual(1, changes)
        self.assertEqual({"points": 0.0, "revid": None},
                         recorded[pr.TEMPLATE_SCORE_CATEGORY]["Template:巡音流歌"])

    def test_last_row_removal_drops_the_heading(self):
        text, _, _, _ = us.rescore_scoreboard(
            "== -{[[U:丙|丙]]}- ==\n=== 创建大家族模板 ===\n"
            "#[[Template:巡音流歌]]（+62.00）\n\n",
            self.want,
            {pr.TEMPLATE_SCORE_CATEGORY:
             {"Template:巡音流歌": {"points": 62.0, "revid": None}}})
        self.assertNotIn("创建大家族模板", text)

    def test_judge_edited_row_is_still_left_alone(self):
        """评委把 62.00 改成 60.00 → 记录对不上，不删。"""
        text, changes, _, _ = us.rescore_scoreboard(
            "== -{[[U:丙|丙]]}- ==\n=== 创建大家族模板 ===\n"
            "#[[Template:巡音流歌]]（+60.00）\n",
            self.want,
            {pr.TEMPLATE_SCORE_CATEGORY:
             {"Template:巡音流歌": {"points": 62.0, "revid": None}}})
        self.assertIn("（+60.00）", text)
        self.assertEqual(0, changes)


class SeedRescoreTest(TestCase):
    """`--seed-rescore 类别`：只把**指定类别**里没记录的历史行重算并补记录。"""

    SCOREBOARD = """== -{[[U:甲|甲]]}- ==
=== 创建大家族模板 ===
#[[Template:Sun Fuji]]（+0.20）
#[[Template:FuyuP]]（+0.80）

=== 创建榜单 ===
#[[周刊虚拟歌手外语排行榜112]]（+20.00）
"""

    @staticmethod
    def want(category, title, record):
        if category == pr.TEMPLATE_SCORE_CATEGORY:
            return (1.5 if "Sun" in title else 4.2, None)
        if category == pr.RANKING_SCORE_CATEGORY:
            return pr.ranking_points(title), None
        return None

    def test_named_category_is_seeded(self):
        text, changes, recorded, unrecorded = us.rescore_scoreboard(
            self.SCOREBOARD, self.want, seed_categories=[pr.TEMPLATE_SCORE_CATEGORY])
        self.assertIn("#[[Template:Sun Fuji]]（+1.50）", text)
        self.assertIn("#[[Template:FuyuP]]（+4.20）", text)
        self.assertEqual(2, changes)
        self.assertEqual({"points": 1.5, "revid": None},
                         recorded[pr.TEMPLATE_SCORE_CATEGORY]["Template:Sun Fuji"])
        self.assertEqual(1, unrecorded, "没被 seed 的类别照旧只报数")

    def test_seed_can_be_scoped_to_one_page(self):
        """整类放开会把评委手工加的行一起重算（`Una-Chance!` 那次），所以要能只放一页。"""
        text, changes, _, unrecorded = us.rescore_scoreboard(
            self.SCOREBOARD, self.want, seed_categories=[pr.TEMPLATE_SCORE_CATEGORY],
            seed_pages=["Template:Sun Fuji"])
        self.assertIn("#[[Template:Sun Fuji]]（+1.50）", text)
        self.assertIn("#[[Template:FuyuP]]（+0.80）", text, "没点名的页不动")
        self.assertEqual(1, changes)
        self.assertEqual(2, unrecorded)

    def test_other_categories_stay_untouched(self):
        text, _, _, unrecorded = us.rescore_scoreboard(
            self.SCOREBOARD, self.want, seed_categories=[pr.TEMPLATE_SCORE_CATEGORY])
        self.assertIn("#[[周刊虚拟歌手外语排行榜112]]（+20.00）", text)
        self.assertEqual(1, unrecorded)

    def test_second_run_needs_no_seed(self):
        once, _, recorded, _ = us.rescore_scoreboard(
            self.SCOREBOARD, self.want, seed_categories=[pr.TEMPLATE_SCORE_CATEGORY])
        twice, changes, _, _ = us.rescore_scoreboard(once, self.want, recorded)
        self.assertEqual(0, changes)
        self.assertEqual(once, twice)


class LyricsTransclusionTest(TestCase):
    """歌词放在独立模板里（`{{歌词:曲名}}`）也算歌曲——2026-12-02 反馈的
    `爱的赋格曲/根気P` 就是这样，那些页面正文里没有内联 `{{LyricsKai}}`。"""

    def setUp(self):
        pr.reset_lyrics_cache()

    def _page(self, text, categories=("使用VOCALOID的歌曲",), title="爱的赋格曲/根気P"):
        return FakePage(title, text, list(categories))

    def test_inline_lyrics_kai_is_enough(self):
        page = self._page("{{LyricsKai|original=あ}}")
        self.assertTrue(pr.has_lyrics(page))

    def test_transcluded_lyrics_template_counts(self):
        page = self._page("== 歌词 ==\n{{歌词:爱的赋格曲}}")
        with mock.patch.object(pr, "Page") as page_class:
            page_class.return_value.text = "{{LyricsKai|original=あ}}"
            self.assertTrue(pr.has_lyrics(page))
        self.assertEqual("Template:歌词:爱的赋格曲", page_class.call_args.args[1])

    def test_other_spellings_of_the_transclusion(self):
        for text in ("{{歌詞:某歌}}", "{{Lyrics:某歌}}", "{{Template:歌词:某歌}}"):
            pr.reset_lyrics_cache()
            page = self._page(text, title="页面" + text)
            with mock.patch.object(pr, "Page") as page_class:
                page_class.return_value.text = "{{LyricsKai|original=あ}}"
                self.assertTrue(pr.has_lyrics(page), text)

    def test_transcluded_template_without_lyrics_is_rejected(self):
        page = self._page("{{歌词:某歌}}")
        with mock.patch.object(pr, "Page") as page_class:
            page_class.return_value.text = "只有说明文字。"
            self.assertFalse(pr.has_lyrics(page))

    def test_missing_transcluded_template_is_rejected(self):
        page = self._page("{{歌词:不存在的歌}}")
        with mock.patch.object(pr, "Page") as page_class:
            page_class.side_effect = RuntimeError("no such page")
            self.assertFalse(pr.has_lyrics(page))

    def test_result_is_cached(self):
        page = self._page("{{歌词:爱的赋格曲}}")
        with mock.patch.object(pr, "Page") as page_class:
            page_class.return_value.text = "{{LyricsKai|original=あ}}"
            pr.has_lyrics(page)
            pr.has_lyrics(page)
        self.assertEqual(1, page_class.call_count, "同一个页面只查一次")

    def test_a_transcluded_lyrics_song_scores_1_5(self):
        page = self._page("{{歌词:爱的赋格曲}}")
        with mock.patch.object(pr, "Page") as page_class:
            page_class.return_value.text = "{{LyricsKai|original=あ}}"
            self.assertEqual("[[爱的赋格曲/根気P]]（+1.50）",
                             pr.vj_create_song(_contribution(page)))

    def test_transcluded_lyrics_without_the_engine_category_is_not_a_song(self):
        page = self._page("{{歌词:爱的赋格曲}}", categories=("日本音乐作品",))
        self.assertFalse(pr.is_vj_song(page))


class RankingCategoryTest(TestCase):
    """榜单按 `Category:榜单` 的分类树判定（2026-12-02 反馈的
    `周刊虚拟歌手外语排行榜112`），辅助页（`/门番`、`/冠军曲` …）不算。"""

    def setUp(self):
        pr.reset_ranking_categories()

    def tearDown(self):
        pr.reset_ranking_categories()

    def test_foreign_ranking_counts_15(self):
        page = FakePage("周刊虚拟歌手外语排行榜112", "", ["周刊虚拟歌手外语排行榜"])
        self.assertEqual("[[周刊虚拟歌手外语排行榜112]]（+15.00）",
                         pr.vj_create_ranking(_contribution(page)))

    def test_u_issue_counts_20(self):
        page = FakePage("周刊UTAU排行榜340", "", ["周刊VOCAL Character & UTAU排行榜"])
        self.assertEqual("[[周刊UTAU排行榜340]]（+20.00）",
                         pr.vj_create_ranking(_contribution(page)))

    def test_special_issue_is_20_for_now(self):
        page = FakePage("虚拟歌手外语排行榜特刊12", "", ["虚拟歌手外语排行榜"])
        self.assertEqual("[[虚拟歌手外语排行榜特刊12]]（+20.00）",
                         pr.vj_create_ranking(_contribution(page)))

    def test_auxiliary_subpages_are_not_rankings(self):
        for title in ("周刊VOCAL Character & UTAU排行榜/门番",
                      "周刊VOCAL Character & UTAU排行榜/冠军曲/旧周刊",
                      "周刊虚拟歌手外语排行榜/成就",
                      "Biliboard术力口周榜/片尾环节总结",
                      "NICONICO VOCALOID SONGS TOP20/冠军曲"):
            page = FakePage(title, "", ["周刊VOCAL Character & UTAU排行榜"])
            self.assertIsNone(pr.vj_create_ranking(_contribution(page)), title)
            self.assertTrue(pr.is_auxiliary_ranking_page(title), title)

    def test_regular_slash_titles_still_count(self):
        # `Biliboard术力口周榜/第1期` 这种是真正的一期
        page = FakePage("Biliboard术力口周榜/第1期", "", ["Biliboard术力口周榜"])
        self.assertEqual("[[Biliboard术力口周榜/第1期]]（+10.00）",
                         pr.vj_create_ranking(_contribution(page)))

    def test_unrelated_page_is_not_a_ranking(self):
        page = FakePage("某条目", "", ["日本音乐作品"])
        self.assertIsNone(pr.vj_create_ranking(_contribution(page)))


class RankingCategoriesWalkTest(TestCase):
    """`ranking_categories()` 走分类树：收录子分类，跳过 `榜单统计`。"""

    def setUp(self):
        pr.reset_ranking_categories()

    def tearDown(self):
        pr.reset_ranking_categories()

    def _fake_page(self, mapping):
        def factory(site, name):
            category = mock.Mock()
            category.subcategories.return_value = [FakeCategory(kid)
                                                  for kid in mapping.get(name, [])]
            return category
        return factory

    def test_tree_is_walked_two_levels(self):
        mapping = {
            "榜单": ["榜单统计", "虚拟歌手外语排行榜", "Biliboard术力口周榜"],
            "虚拟歌手外语排行榜": ["周刊虚拟歌手外语排行榜", "日刊虚拟歌手外语排行榜"],
        }
        with mock.patch.object(pr, "get_site", return_value="site"), \
                mock.patch.object(pr.pywikibot, "Category",
                                  side_effect=self._fake_page(mapping)):
            found = pr.ranking_categories()
        self.assertIn("虚拟歌手外语排行榜", found)
        self.assertIn("周刊虚拟歌手外语排行榜", found)
        self.assertIn("Biliboard术力口周榜", found)
        self.assertNotIn("榜单统计", found, "辅助页那一支要跳过")
        self.assertNotIn("榜单", found)

    def test_result_is_cached(self):
        calls = []

        def factory(site, name):
            calls.append(name)
            category = mock.Mock()
            category.subcategories.return_value = []
            return category

        with mock.patch.object(pr, "get_site", return_value="site"), \
                mock.patch.object(pr.pywikibot, "Category", side_effect=factory):
            pr.ranking_categories()
            pr.ranking_categories()
        self.assertEqual(1, len(calls), "第二次用缓存")

    def test_falls_back_to_the_static_list_when_offline(self):
        with mock.patch.object(pr, "get_site", return_value=None):
            found = pr.ranking_categories()
        self.assertEqual(set(pr.RANKING_CATEGORY_FALLBACK), found)
        self.assertIn("周刊虚拟歌手外语排行榜", found)


# ---------------------------------------------------------------- 各项判定

class SongRuleTest(TestCase):
    def test_new_vj_song_scores_1_5(self):
        page = FakePage("同一夜", "{{LyricsKai|original=あ}}", ["使用VOCALOID的歌曲"])
        self.assertEqual("[[同一夜]]（+1.50）", pr.vj_create_song(_contribution(page)))

    def test_page_without_lyrics_template_is_not_a_song(self):
        page = FakePage("某条目", "正文", ["使用VOCALOID的歌曲"])
        self.assertIsNone(pr.vj_create_song(_contribution(page)))

    def test_non_vj_page_is_not_a_song(self):
        page = FakePage("中华缘木娘", "{{LyricsKai|original=あ}}", ["中文歌曲"])
        self.assertIsNone(pr.vj_create_song(_contribution(page)))

    def test_only_new_or_moved_pages_count(self):
        page = FakePage("同一夜", "{{LyricsKai|original=あ}}", ["使用VOCALOID的歌曲"])
        self.assertIsNone(pr.vj_create_song(_contribution(page, new=False)))

    def test_moved_from_user_page_counts(self):
        page = FakePage("同一夜", "{{LyricsKai|original=あ}}", ["使用VOCALOID的歌曲"])
        contribution = _contribution(page, new=False,
                                     comment="移动页面 [[User:甲/同一夜]] 至 [[同一夜]]")
        self.assertEqual("[[同一夜]]（+1.50）", pr.vj_create_song(contribution))


class TranslationRuleTest(TestCase):
    def _translate(self, translated, comment="翻译歌词", extra=""):
        text = f"{{{{LyricsKai|original=あ\n|translated={translated}\n}}}}{extra}"
        page = FakePage("同一夜", text, ["使用VOCALOID的歌曲"])
        return pr.vj_translate(_contribution(page, new=False, comment=comment))

    def test_translated_bytes_divide_by_150(self):
        self.assertEqual("[[同一夜]]（+2.00）", self._translate("啊" * 100))     # 300 字节

    def test_both_summary_spellings(self):
        self.assertIsNotNone(self._translate("啊" * 100, comment="歌词翻译"))
        self.assertIsNotNone(self._translate("啊" * 100, comment="歌詞翻譯"))

    def test_without_keyword_is_ignored(self):
        self.assertIsNone(self._translate("啊" * 100, comment="修饰"))

    def test_empty_translated_is_ignored(self):
        self.assertIsNone(self._translate(""))

    def test_multiple_lyrics_blocks_are_summed(self):
        extra = "{{LyricsKai|original=い\n|translated=" + "啊" * 100 + "\n}}"
        self.assertEqual("[[同一夜]]（+4.00）", self._translate("啊" * 100, extra=extra))


class FuriganaRuleTest(TestCase):
    def test_furigana_scores_point_two(self):
        page = FakePage("同一夜", "{{LyricsKai|original=あ}}", ["使用VOCALOID的歌曲"])
        contribution = _contribution(page, new=False, comment="歌词注音")
        self.assertEqual("[[同一夜]]（+0.20）", pr.vj_furigana(contribution))

    def test_requires_keyword_and_song(self):
        page = FakePage("同一夜", "{{LyricsKai|original=あ}}", ["使用VOCALOID的歌曲"])
        self.assertIsNone(pr.vj_furigana(_contribution(page, new=False, comment="小修改")))
        other = FakePage("某条目", "{{LyricsKai|original=あ}}", ["杂项"])
        self.assertIsNone(pr.vj_furigana(_contribution(other, new=False, comment="歌词注音")))


class RankingRuleTest(TestCase):
    def test_ranking_pages_score_by_title(self):
        normal = FakePage("周刊VOCAL Character & UTAU排行榜341", "", [pr.RANKING_CATEGORY])
        u_issue = FakePage("周刊UTAU排行榜340", "", [pr.RANKING_CATEGORY])
        self.assertEqual("[[周刊VOCAL Character & UTAU排行榜341]]（+20.00）",
                         pr.vj_create_ranking(_contribution(normal)))
        self.assertEqual("[[周刊UTAU排行榜340]]（+20.00）",
                         pr.vj_create_ranking(_contribution(u_issue)))

    def test_irregular_rankings_score_10(self):
        # 「不定期刊」「增刊」这些只有主榜，按 10 分
        page = FakePage("不定期刊MikuMiku排行榜1", "", [pr.RANKING_CATEGORY])
        self.assertEqual("[[不定期刊MikuMiku排行榜1]]（+10.00）",
                         pr.vj_create_ranking(_contribution(page)))

    def test_other_pages_are_not_rankings(self):
        page = FakePage("普通条目", "", ["杂项"])
        self.assertIsNone(pr.vj_create_ranking(_contribution(page)))

    def test_category_label_is_榜单(self):
        self.assertIn("创建榜单", pr.CATEGORY_ORDER)
        self.assertNotIn("创建周刊", pr.CATEGORY_ORDER)


class ProducerTemplateRuleTest(TestCase):
    """大家族模板：门槛看蓝链（≥2），分值按**列举出来的链接数** / 10。"""

    def test_links_divide_by_ten(self):
        page = FakePage("Template:某P", "", ["P主模板"])
        contribution = _contribution(page, ns=10)
        self.assertEqual("[[Template:某P]]（+1.50）",
                         pr.vj_create_producer_template(
                             contribution,
                             links=[f"页面{i}" for i in range(15)],
                             blue=["页面0", "页面1"]))

    def test_red_links_still_count_when_two_are_blue(self):
        """`Template:Sun Fuji` 的回归：15 首歌只有 2 个蓝链 → 1.50，不是 0.20。"""
        page = FakePage("Template:Sun Fuji", "", ["P主模板"])
        links = [f"歌{i}" for i in range(15)]
        self.assertEqual("[[Template:Sun Fuji]]（+1.50）",
                         pr.vj_create_producer_template(
                             _contribution(page, ns=10), links=links, blue=links[:2]))

    def test_fewer_than_two_blue_links_is_not_scored(self):
        page = FakePage("Template:某P", "", ["P主模板"])
        links = [f"歌{i}" for i in range(20)]
        self.assertIsNone(pr.vj_create_producer_template(
            _contribution(page, ns=10), links=links, blue=links[:1]))
        self.assertIsNone(pr.vj_create_producer_template(
            _contribution(page, ns=10), links=links, blue=[]))

    def test_vocalist_template_categories_are_navboxes(self):
        """歌姬模板挂在 `Category:<歌姬>模板`，父分类是 `虚拟歌手模板`。"""
        page = FakePage("Template:初音未来", "", ["初音未来模板"])
        category = mock.Mock()
        category.categories.return_value = [FakeCategory(pr.VOCALIST_TEMPLATE_CATEGORY)]
        with mock.patch.object(pr, "get_site", return_value="site"), \
             mock.patch.object(pr, "Page", return_value=category) as page_cls:
            self.assertTrue(pr.is_navbox_template(page))
        self.assertEqual("Category:初音未来模板", page_cls.call_args.args[1])

    def test_vocalist_template_direct_category_is_a_navbox(self):
        """`Template:Lily` 直接挂在 `Category:虚拟歌手模板` 下，没有自己的 `Category:Lily模板`。"""
        page = FakePage("Template:Lily", "", ["缺少文档的模板", pr.VOCALIST_TEMPLATE_CATEGORY])
        self.assertTrue(pr.is_navbox_template(page))
        links = [f"歌{i}" for i in range(57)]
        self.assertEqual("[[Template:Lily]]（+5.70）",
                         pr.vj_create_producer_template(
                             _contribution(page, ns=10), links=links, blue=links[:46]))

    def test_unknown_template_category_is_not_a_navbox(self):
        page = FakePage("Template:某", "", ["杂项模板"])
        category = mock.Mock()
        category.categories.return_value = [FakeCategory("提示模板")]
        with mock.patch.object(pr, "get_site", return_value="site"), \
             mock.patch.object(pr, "Page", return_value=category):
            self.assertFalse(pr.is_navbox_template(page))

    def test_other_templates_are_ignored(self):
        page = FakePage("Template:某", "", ["杂项模板"])
        self.assertIsNone(pr.vj_create_producer_template(
            _contribution(page, ns=10), links=["a"] * 20, blue=["a", "b"]))


class TemplateLinksTest(TestCase):
    """`article_links_in_template`：列举的链接给分值（排除模板自身标题），蓝链给门槛。"""

    def _links(self, titles, existing):
        page = FakePage("Template:Sun Fuji", "", ["P主模板"])
        page.exists = lambda: True
        site = mock.Mock()

        def preloadpages(targets, groupsize=50, content=False):
            for target in targets:
                target.exists = lambda t=target: t._title in existing
                target.namespace = lambda: mock.Mock(id=0)
            return iter([])

        site.preloadpages = preloadpages

        def make_page(site_, title):
            p = FakePage(title)
            p.exists = lambda: title in existing
            p.namespace = lambda: mock.Mock(id=0)
            return p

        with mock.patch.object(pr, "get_site", return_value=site), \
             mock.patch.object(pr, "get_links_in_template", return_value=titles), \
             mock.patch.object(pr, "_is_article_title",
                               side_effect=lambda _, t: not t.startswith("Template:")), \
             mock.patch.object(pr, "Page", side_effect=make_page):
            return pr.article_links_in_template(page)

    def test_listed_links_exclude_the_subject_but_blue_links_keep_it(self):
        links, blue = self._links(["Sun Fuji", ":Sun Fuji", "Yamyi", "附身(Sun Fuji)",
                                   "空謝り", "食罪"],
                                  ["Sun Fuji", "Yamyi", "附身(Sun Fuji)"])
        self.assertEqual(["Yamyi", "附身(Sun Fuji)", "空謝り", "食罪"], links)
        self.assertEqual(["Yamyi", "附身(Sun Fuji)", "Sun Fuji"], blue,
                         "门槛按字面：导航框标题指向的 P主 条目也是蓝链")

    def test_namespace_and_duplicate_links_are_dropped(self):
        links, blue = self._links(["Template:Sun Fuji", "Yamyi", "Yamyi"],
                                  ["Yamyi"])
        self.assertEqual(["Yamyi"], links)
        self.assertEqual(["Yamyi"], blue)


class FamilyTemplateLinksTest(TestCase):
    """大家族模板拆成年份子页时，父页只算**自己**列举的链接（2026-12-12 巡音流歌反馈）。

    `Template:巡音流歌` 正文只有 `{{巡音流歌/2009}}` … `{{巡音流歌/2026}}`，
    展开后 620 个链接全来自子页；子页各自已经记过一条创建分，父页再按展开结果算
    就是重复计分（主模板被记成 +62.00）。
    """

    def _links(self, text, titles_by_page, existing=()):
        page = FakePage("Template:巡音流歌", text, ["巡音流歌模板"])
        page.exists = lambda: True
        site = mock.Mock()

        def preloadpages(targets, groupsize=50, content=False):
            for target in targets:
                target.exists = lambda t=target: t._title in existing
                target.namespace = lambda: mock.Mock(id=0)
            return iter([])

        site.preloadpages = preloadpages

        def make_page(site_, title):
            p = FakePage(title)
            p.exists = lambda: title in existing
            p.namespace = lambda: mock.Mock(id=0)
            return p

        return_value = None
        with mock.patch.object(pr, "get_site", return_value=site), \
             mock.patch.object(pr, "get_links_in_template",
                               side_effect=lambda target: titles_by_page.get(target.title(), [])), \
             mock.patch.object(pr, "_is_article_title",
                               side_effect=lambda _, t: not t.startswith("Template:")), \
             mock.patch.object(pr, "Page", side_effect=make_page):
            return_value = pr.article_links_in_template(page)
        return return_value

    def test_subpage_links_are_not_counted_twice(self):
        links, blue = self._links(
            "{{巡音流歌/2009}}",
            {"Template:巡音流歌": ["巡音流歌", "歌甲", "歌乙", "1972"],
             "Template:巡音流歌/2009": ["歌甲", "歌乙"]},
            existing=["巡音流歌", "歌甲", "歌乙", "1972"])
        self.assertEqual(["1972"], links,
                         "只留父页自己写的；歌甲/歌乙 由 /2009 那行计分")
        self.assertEqual(["1972", "巡音流歌"], blue)

    def test_template_of_only_subpages_scores_nothing(self):
        links, blue = self._links(
            "{{巡音流歌/2009}}",
            {"Template:巡音流歌": ["巡音流歌", "歌甲", "歌乙"],
             "Template:巡音流歌/2009": ["歌甲", "歌乙"]},
            existing=["巡音流歌", "歌甲", "歌乙"])
        self.assertEqual([], links)
        self.assertEqual(["巡音流歌"], blue)
        self.assertLess(len(blue), pr.TEMPLATE_MIN_LINKS,
                        "只剩导航框标题那个链接，够不上 2 个蓝链，不记分")

    def test_other_transclusions_are_still_expanded(self):
        links, _ = self._links("{{Navbox|list1 = {{links|歌甲}}}}",
                               {"Template:巡音流歌": ["歌甲", "歌乙"]},
                               existing=["歌甲", "歌乙"])
        self.assertEqual(["歌甲", "歌乙"], links,
                         "非子页的转写照旧按展开结果算（{{links}} / {{Navbox}}）")



class ProducerArticleRuleTest(TestCase):
    def test_p_producer_page_uses_effective_bytes(self):
        page = FakePage("某P", "x" * 400, ["P主"])
        self.assertEqual("[[某P]]（+2.00）", pr.vj_create_producer(_contribution(page)))

    def test_character_and_engine_pages_count(self):
        for categories in (["VOCALOID角色"], ["音声合成软件"], ["演唱会"]):
            page = FakePage("某条目", "x" * 400, categories)
            self.assertIsNotNone(pr.vj_create_producer(_contribution(page)), categories)

    def test_original_character_category_is_excluded(self):
        page = FakePage("某角色", "x" * 400, ["P主原创角色"])
        self.assertIsNone(pr.vj_create_producer(_contribution(page)))

    def test_song_pages_are_not_articles(self):
        page = FakePage("同一夜", "x" * 400, ["使用VOCALOID的歌曲"])
        self.assertIsNone(pr.vj_create_producer(_contribution(page)))


class ExpandRuleTest(TestCase):
    def test_expand_needs_keyword_threshold_and_category(self):
        page = FakePage("某P", "x" * 600, ["P主"])
        contribution = _contribution(page, new=False, comment="内容扩充")
        self.assertEqual("[[某P]]（+3.00）",
                         pr.vj_expand_article(contribution, texts=("x" * 600, "")))
        self.assertEqual("[[某P]]（+2.50）",
                         pr.vj_expand_article(contribution, texts=("x" * 600, "x" * 100)))
        self.assertIsNone(pr.vj_expand_article(contribution, texts=("x" * 400, "")),
                          "只增加 400 字节，未达 500 门槛")
        self.assertIsNone(pr.vj_expand_article(_contribution(page, new=False, comment="小改"),
                                               texts=("x" * 600, "")))

    def test_expand_ignores_non_article_pages(self):
        page = FakePage("同一夜", "x" * 900, ["使用VOCALOID的歌曲"])
        contribution = _contribution(page, new=False, comment="内容扩充")
        self.assertIsNone(pr.vj_expand_article(contribution, texts=("x" * 900, "")))


class ImportRuleTest(TestCase):
    """从萌百搬过来的页面不算「创建」（2026-11-30 反馈的 rev 278816）。"""

    # 用户报的那一版原样摘要
    REPORTED = ("搬运自[[zhmoe:星星，偶尔闪烁|萌娘百科]]，依CC BY-NC-SA 4.0 导入"
                "(by. [[User:Touhoupikachu]])")

    def test_reported_summary_is_an_import(self):
        self.assertTrue(pr.is_imported_creation(self.REPORTED))

    def test_other_import_wordings(self):
        for comment in ("搬运自萌娘百科(by. [[zhmoe:User:某人]])",
                        "导入自维基百科",
                        "摘自萌百",
                        "從萌娘百科導入",
                        "搬运自 https://zh.wikipedia.org/wiki/某条目",
                        "导入自 moegirl"):
            self.assertTrue(pr.is_imported_creation(comment), comment)

    def test_plain_creations_are_not_imports(self):
        for comment in ("创建页面", "新建条目：某曲", "新建 VOCALOID 歌曲条目",
                        "移动页面 [[User:甲/同一夜]] 至 [[同一夜]]", "", None):
            self.assertFalse(pr.is_imported_creation(comment), comment)

    def test_markers_alone_are_not_enough(self):
        # 「导入」不点站名（导入图片）、「搬运」不点站名（搬自己的沙盒）都不算搬运条目
        self.assertFalse(pr.is_imported_creation("导入图片"))
        self.assertFalse(pr.is_imported_creation("搬运页面 [[User:甲/沙盒]] 到主命名空间"))

    def test_imported_song_does_not_score(self):
        page = FakePage("星星，偶尔闪烁", "{{LyricsKai|original=あ}}",
                        ["使用VOCALOID的歌曲"])
        self.assertIsNone(pr.vj_create_song(_contribution(page, comment=self.REPORTED)))
        self.assertEqual("[[星星，偶尔闪烁]]（+1.50）",
                         pr.vj_create_song(_contribution(page, comment="创建页面")))

    def test_imported_template_and_article_do_not_score(self):
        template = FakePage("Template:某P", "", ["P主模板"])
        contribution = _contribution(template, ns=10, comment=self.REPORTED)
        self.assertIsNone(pr.vj_create_producer_template(contribution,
                                                         links=[f"页面{i}" for i in range(20)]))
        article = FakePage("某P", "x" * 400, ["P主"])
        self.assertIsNone(pr.vj_create_producer(_contribution(article, comment=self.REPORTED)))
        ranking = FakePage("周刊UTAU排行榜400", "", [pr.RANKING_CATEGORY])
        self.assertIsNone(pr.vj_create_ranking(_contribution(ranking, comment=self.REPORTED)))

    def test_later_edits_on_an_imported_page_still_score(self):
        # 搬运之后本人再做的翻译 / 注音 / 扩充仍然是他的工作
        page = FakePage("星星，偶尔闪烁", "{{LyricsKai|original=あ|translated=译文}}",
                        ["使用VOCALOID的歌曲"])
        self.assertTrue(pr.contribution_filter(
            _contribution(page, new=False, comment=self.REPORTED), new=False),
            "编辑类项不看摘要：搬运之后本人的编辑照旧算")
        self.assertEqual("[[星星，偶尔闪烁]]（+0.20）",
                         pr.vj_furigana(_contribution(page, new=False,
                                                      comment="歌词注音")))

    def test_collect_additions_skips_imported_creations(self):
        page = FakePage("星星，偶尔闪烁", "{{LyricsKai|original=あ}}",
                        ["使用VOCALOID的歌曲"])
        contribution = _contribution(page, comment=self.REPORTED,
                                     timestamp=datetime(2026, 12, 2, tzinfo=CST))
        additions = mt.collect_additions([contribution], {"创建歌曲": pr.vj_create_song},
                                         datetime(2026, 12, 1, tzinfo=CST),
                                         datetime(2027, 1, 1, tzinfo=CST))
        self.assertEqual({}, additions)


# ---------------------------------------------------------------- 计分板

class ScoreboardTest(TestCase):
    def test_parse_section_title_username(self):
        self.assertEqual("甲", us.parse_section_title_username("-{[[U:甲|甲]]}-"))
        self.assertEqual("甲", us.parse_section_title_username("-{[[U:甲]]}-"))
        self.assertIsNone(us.parse_section_title_username("创建歌曲"))

    def test_adds_lines_into_existing_section(self):
        text, added = us.add_score_lines(SCOREBOARD, {"甲": {"创建歌曲": ["[[新条目]]（+1.50）"]}})
        self.assertEqual(1, added)
        self.assertIn("=== 创建歌曲 ===\n#[[旧条目]]（+1.50）\n#[[新条目]]（+1.50）", text)

    def test_creates_user_and_category_sections(self):
        text, added = us.add_score_lines(SCOREBOARD, {"丙": {"歌词翻译": ["[[某歌]]（+2.00）"]}})
        self.assertEqual(1, added)
        self.assertIn("== -{[[U:丙|丙]]}- ==", text)
        self.assertIn("=== 歌词翻译 ===\n#[[某歌]]（+2.00）", text)

    def test_is_idempotent(self):
        once, _ = us.add_score_lines(SCOREBOARD, {"甲": {"创建歌曲": ["[[新条目]]（+1.50）"]}})
        twice, added = us.add_score_lines(once, {"甲": {"创建歌曲": ["[[新条目]]（+1.50）"]}})
        self.assertEqual(0, added)
        self.assertEqual(once, twice)
        self.assertEqual(1, twice.count("[[新条目]]"))

    def test_existing_human_lines_are_kept(self):
        text, _ = us.add_score_lines(SCOREBOARD, {"甲": {"创建歌曲": ["[[新条目]]（+1.50）"]}})
        self.assertIn("#[[旧条目]]（+1.50）", text)

    def test_collect_scores_sums_all_marks(self):
        text = ("== -{[[U:甲|甲]]}- ==\n=== 创建歌曲 ===\n#[[A]]（+1.50）\n#[[B]]（+1.5）（+0.5）\n"
                "=== 歌词翻译 ===\n#[[C]]（+2.00）\n")
        scores = us.collect_scores(text)
        self.assertEqual({"创建歌曲": 3.5, "歌词翻译": 2.0}, scores["甲"])

    def test_collect_scores_reads_manual_edits(self):
        """评委手写的分（用半角括号、少写小数）也要算进总分。"""
        text = "== -{[[U:甲|甲]]}- ==\n=== 创建歌曲 ===\n#[[A]] (+3)\n"
        self.assertEqual(3.0, us.collect_scores(text)["甲"]["创建歌曲"])

    def test_old_weekly_heading_counts_as_榜单(self):
        text = "== -{[[U:甲|甲]]}- ==\n=== 创建周刊 ===\n#[[周刊UTAU排行榜62]]（+25.00）\n"
        self.assertEqual({"创建榜单": 25.0}, us.collect_scores(text)["甲"])

    def test_same_line_in_both_headings_counts_once(self):
        # 2026-12-01 的计分板：改名后 `创建榜单` 与 `创建周刊` 各写了一遍同一行
        text = ("== -{[[U:甲|甲]]}- ==\n=== 创建榜单 ===\n#[[周刊UTAU排行榜62]]（+25.00）\n\n"
                "=== 创建周刊 ===\n#[[周刊UTAU排行榜62]]（+25.00）\n")
        self.assertEqual({"创建榜单": 25.0}, us.collect_scores(text)["甲"])

    def test_duplicate_lines_within_one_section_still_add_up(self):
        text = "== -{[[U:甲|甲]]}- ==\n=== 歌词翻译 ===\n#[[A]]（+1.50）\n#[[A]]（+1.50）\n"
        self.assertEqual(3.0, us.collect_scores(text)["甲"]["歌词翻译"])

    def test_add_lines_renames_the_old_heading(self):
        text = "== -{[[U:甲|甲]]}- ==\n\n=== 创建周刊 ===\n#[[周刊UTAU排行榜62]]（+25.00）\n"
        updated, added = us.add_score_lines(text, {"甲": {"创建榜单": ["[[周刊UTAU排行榜63]]（+25.00）"]}})
        self.assertEqual(1, added)
        self.assertNotIn("创建周刊", updated)
        self.assertEqual(1, updated.count("=== 创建榜单 ==="))
        self.assertIn("#[[周刊UTAU排行榜62]]（+25.00）", updated)
        self.assertIn("#[[周刊UTAU排行榜63]]（+25.00）", updated)

    def test_two_headings_are_merged_into_one(self):
        text = ("== -{[[U:甲|甲]]}- ==\n\n=== 创建榜单 ===\n#[[周刊UTAU排行榜62]]（+25.00）\n\n"
                "=== 创建周刊 ===\n#[[周刊UTAU排行榜62]]（+25.00）\n#[[周刊UTAU排行榜61]]（+25.00）\n")
        updated, _ = us.add_score_lines(text, {"甲": {"创建榜单": ["[[新榜单]]（+20.00）"]}})
        self.assertEqual(1, updated.count("=== 创建榜单 ==="))
        self.assertNotIn("创建周刊", updated)
        self.assertIn("#[[周刊UTAU排行榜61]]（+25.00）", updated, "旧小节里独有的行要保留")
        self.assertEqual(1, updated.count("#[[周刊UTAU排行榜62]]（+25.00）"), "重复的行只留一份")
        self.assertEqual({"创建榜单": 70.0},
                         us.collect_scores(updated)["甲"], "25 + 25 + 20")

    def test_old_heading_is_cleaned_up_without_new_lines(self):
        # 这一轮没有新行，也要把 `创建周刊` 收拾成 `创建榜单`（否则会一直重复计分）
        text = ("== -{[[U:甲|甲]]}- ==\n\n=== 创建榜单 ===\n#[[周刊UTAU排行榜62]]（+25.00）\n\n"
                "=== 创建周刊 ===\n#[[周刊UTAU排行榜62]]（+25.00）\n")
        updated, added = us.add_score_lines(text, {})
        self.assertEqual(0, added)
        self.assertNotIn("创建周刊", updated)
        self.assertEqual(1, updated.count("#[[周刊UTAU排行榜62]]（+25.00）"))
        self.assertEqual(25.0, us.collect_scores(updated)["甲"]["创建榜单"])

    def test_normalising_a_clean_scoreboard_changes_nothing(self):
        clean = "== -{[[U:甲|甲]]}- ==\n\n=== 创建榜单 ===\n#[[周刊UTAU排行榜62]]（+25.00）\n"
        self.assertEqual((clean, 0), us.add_score_lines(clean, {}))


class RedirectLineTest(TestCase):
    """记分行指向重定向时折到目标页（2026-12-02 反馈的 `大江戸フラワー`）。"""

    REDIRECTS = {"大江戸フラワー": "大江户之花"}

    def test_redirect_line_is_dropped_when_the_target_is_already_listed(self):
        text = ("== -{[[U:甲|甲]]}- ==\n\n=== 创建歌曲 ===\n"
                "#[[大江戸フラワー]]（+1.50）\n#[[大江户之花]]（+1.50）\n"
                "#[[别的歌]]（+1.50）\n")
        updated, _ = us.add_score_lines(text, {}, self.REDIRECTS)
        self.assertNotIn("大江戸フラワー", updated)
        self.assertEqual(1, updated.count("[[大江户之花]]"), "同一首歌只算一次")
        self.assertIn("#[[别的歌]]（+1.50）", updated)
        self.assertEqual(3.0, us.collect_scores(updated)["甲"]["创建歌曲"],
                         "两首不同的歌 1.50 + 1.50")

    def test_redirect_line_is_rewritten_when_the_target_is_missing(self):
        text = ("== -{[[U:甲|甲]]}- ==\n\n=== 创建歌曲 ===\n"
                "#[[大江戸フラワー]]（+1.50）\n")
        updated, _ = us.add_score_lines(text, {}, self.REDIRECTS)
        self.assertIn("#[[大江户之花]]（+1.50）", updated)
        self.assertNotIn("大江戸フラワー", updated)

    def test_rewrite_keeps_pipes_indent_and_multiple_scores(self):
        text = ("== -{[[U:甲|甲]]}- ==\n\n=== 歌词翻译 ===\n"
                "* [[大江戸フラワー|花]]（+1.50）（+0.50）\n")
        updated, _ = us.add_score_lines(text, {}, self.REDIRECTS)
        self.assertIn("* [[大江户之花|花]]（+1.50）（+0.50）", updated)

    def test_redirect_chain_is_followed(self):
        text = "== -{[[U:甲|甲]]}- ==\n\n=== 创建歌曲 ===\n#[[A]]（+1.50）\n"
        updated, _ = us.add_score_lines(text, {}, {"A": "B", "B": "C"})
        self.assertIn("#[[C]]（+1.50）", updated)

    def test_nothing_happens_without_a_redirect_map(self):
        text = "== -{[[U:甲|甲]]}- ==\n\n=== 创建歌曲 ===\n#[[大江戸フラワー]]（+1.50）\n"
        self.assertEqual((text, 0), us.add_score_lines(text, {}))

    def test_normalisation_is_idempotent(self):
        text = ("== -{[[U:甲|甲]]}- ==\n\n=== 创建歌曲 ===\n"
                "#[[大江戸フラワー]]（+1.50）\n#[[大江户之花]]（+1.50）\n")
        once, _ = us.add_score_lines(text, {}, self.REDIRECTS)
        twice, _ = us.add_score_lines(once, {}, self.REDIRECTS)
        self.assertEqual(once, twice)

    def test_same_page_twice_in_a_creation_category_is_merged(self):
        # 「创建…」里同一页只能记一行：--refresh 重扫、分值变了也不会变成两行
        text = "== -{[[U:甲|甲]]}- ==\n\n=== 创建P主/歌姬/引擎条目 ===\n#[[某P]]（+3.00）\n"
        updated, added = us.add_score_lines(
            text, {"甲": {"创建P主/歌姬/引擎条目": ["[[某P]]（+8.00）"]}})
        self.assertEqual(0, added)
        self.assertEqual(3.0, us.collect_scores(updated)["甲"]["创建P主/歌姬/引擎条目"])

    def test_same_page_through_a_redirect_is_not_added_again(self):
        text = "== -{[[U:甲|甲]]}- ==\n\n=== 创建歌曲 ===\n#[[大江户之花]]（+1.50）\n"
        updated, added = us.add_score_lines(
            text, {"甲": {"创建歌曲": ["[[大江戸フラワー]]（+1.50）"]}}, self.REDIRECTS)
        self.assertEqual(0, added)
        self.assertEqual(1.5, us.collect_scores(updated)["甲"]["创建歌曲"])

    def test_translations_may_still_have_two_lines(self):
        text = "== -{[[U:甲|甲]]}- ==\n\n=== 歌词翻译 ===\n#[[某歌]]（+1.50）\n"
        updated, added = us.add_score_lines(text, {"甲": {"歌词翻译": ["[[某歌]]（+2.00）"]}})
        self.assertEqual(1, added, "同一页翻译两次是合法的两行")

    def test_zero_score_lines_are_dropped(self):
        text = ("== -{[[U:甲|甲]]}- ==\n\n=== 创建P主/歌姬/引擎条目 ===\n"
                "#[[Pinata]]（+0.00）\n#[[某P]]（+3.00）\n")
        updated, _ = us.add_score_lines(text, {})
        self.assertNotIn("Pinata", updated)
        self.assertIn("#[[某P]]（+3.00）", updated)

    def test_zero_score_line_is_never_added(self):
        text = "== -{[[U:甲|甲]]}- ==\n\n=== 创建歌曲 ===\n#[[某歌]]（+1.50）\n"
        updated, added = us.add_score_lines(
            text, {"甲": {"创建P主/歌姬/引擎条目": ["[[小条目]]（+0.00）"]}})
        self.assertEqual(0, added)
        self.assertNotIn("小条目", updated)

    def test_a_stale_zero_line_does_not_block_the_real_score(self):
        # Pinata：页面上留着旧的 `（+0.00）`，重算成 23.53 时不能被「同一页面只记一行」挡住
        text = "== -{[[U:甲|甲]]}- ==\n\n=== 创建P主/歌姬/引擎条目 ===\n#[[某P]]（+0.00）\n"
        updated, added = us.add_score_lines(
            text, {"甲": {"创建P主/歌姬/引擎条目": ["[[某P]]（+23.53）"]}})
        self.assertEqual(1, added)
        self.assertIn("#[[某P]]（+23.53）", updated)
        self.assertNotIn("（+0.00）", updated)
        self.assertEqual(23.53, us.collect_scores(updated)["甲"]["创建P主/歌姬/引擎条目"])


class RedirectMapTest(TestCase):
    """`mobilization_tally.redirect_map`：批量查重定向（`大江戸フラワー` → `大江户之花`）。"""

    def test_parses_redirects_and_normalised_titles(self):
        site = mock.Mock()
        site.simple_request.return_value.submit.return_value = {
            "query": {"normalized": [{"from": "a_b", "to": "A b"}],
                      "redirects": [{"from": "A b", "to": "C"}]}}
        self.assertEqual({"a_b": "C", "A b": "C"}, mt.redirect_map(site, ["a_b"]))

    def test_title_without_a_redirect_is_absent(self):
        site = mock.Mock()
        site.simple_request.return_value.submit.return_value = {"query": {"pages": [{}]}}
        self.assertEqual({}, mt.redirect_map(site, ["某歌"]))

    def test_titles_are_batched(self):
        site = mock.Mock()
        site.simple_request.return_value.submit.return_value = {"query": {}}
        mt.redirect_map(site, [f"页面{i}" for i in range(120)])
        self.assertEqual(3, site.simple_request.call_count, "50 个一批")

    def test_failure_is_not_fatal(self):
        site = mock.Mock()
        site.simple_request.side_effect = RuntimeError("boom")
        self.assertEqual({}, mt.redirect_map(site, ["某歌"]))


class LayoutTest(TestCase):
    """排版：连续空行压成一个（`diff 287836 → 287908` 那次人工清理变成常态）。"""

    def test_blank_runs_collapse(self):
        text = "A\n\n\n\nB\n\n\nC\n"
        self.assertEqual("A\n\nB\n\nC\n", us.tighten_layout(text))

    def test_trailing_blank_lines_are_dropped(self):
        self.assertEqual("A\n", us.tighten_layout("A\n\n\n"))

    def test_clean_text_is_returned_unchanged(self):
        clean = "{{../导航}}\n\n导语。\n\n== 排行榜 ==\n\n{| class=\"wikitable\"\n|}\n"
        self.assertEqual(clean, us.tighten_layout(clean))

    def test_poem_blocks_are_left_alone(self):
        text = "<poem>\n甲\n\n\n乙\n</poem>\n\n\n后面的。\n"
        self.assertEqual("<poem>\n甲\n\n\n乙\n</poem>\n\n后面的。\n",
                         us.tighten_layout(text))

    def test_adding_lines_does_not_pile_up_blank_lines(self):
        text = "== -{[[U:甲|甲]]}- ==\n\n=== 创建歌曲 ===\n#[[A]]（+1.50）\n"
        for index in range(4):
            text, _ = us.add_score_lines(
                text, {"甲": {"创建歌曲": [f"[[新{index}]]（+1.50）"]}})
        self.assertNotIn("\n\n\n", text)
        self.assertEqual(5, text.count("#[["))


class RankingTest(TestCase):
    def test_table_sorted_by_total_then_name(self):
        scores = {"乙": {"创建歌曲": 3.0}, "甲": {"创建歌曲": 1.5, "歌词翻译": 0.5}}
        table = us.render_ranking(scores)
        self.assertIn("! 排名 !! 用户名 !! 创建歌曲 !! 歌词翻译", table)
        self.assertLess(table.index("-{[[U:乙|乙]]}-"), table.index("-{[[U:甲|甲]]}-"),
                        "乙 3 分在前")
        self.assertIn("| 1 || -{[[U:乙|乙]]}- || 3.00 || 0.00", table)
        self.assertIn("|| 0.00 || 3.00", table)
        self.assertIn("|- class=\"sortbottom\"", table)
        self.assertIn("! 总和 !! !! 4.50 !! 0.50", table)

    def test_ties_are_broken_by_username(self):
        scores = {"b": {"创建歌曲": 1.5}, "a": {"创建歌曲": 1.5}}
        table = us.render_ranking(scores)
        self.assertLess(table.index("-{[[U:a|a]]}-"), table.index("-{[[U:b|b]]}-"))

    def test_fixed_columns_even_when_empty(self):
        table = us.render_ranking({"甲": {"创建歌曲": 1.5}})
        for column in pr.CATEGORY_ORDER:
            self.assertIn(column, table)
        self.assertIn("内容扩充", us.render_ranking({}))

    def test_extra_columns_are_appended(self):
        table = us.render_ranking({"甲": {"评委加分": 1.0}})
        self.assertIn("内容扩充 !! 评委加分 !! 总分", table)
        self.assertIn("| 1 || -{[[U:甲|甲]]}- || 0.00 || 0.00 || 0.00 || 0.00 || 0.00 || 0.00 "
                      "|| 0.00 || 1.00 || 1.00", table)

    def test_rebuild_keeps_intro_and_replaces_section(self):
        updated = us.rebuild_ranking(RANKING, SCOREBOARD)
        self.assertIn("{{../导航}}", updated)
        self.assertIn("排行榜由机器人自动维护。", updated)
        self.assertEqual(1, updated.count("== 排行榜 =="))
        self.assertIn("-{[[U:甲|甲]]}-", updated)

    def test_rebuild_appends_section_when_missing(self):
        updated = us.rebuild_ranking("{{../导航}}\n", SCOREBOARD)
        self.assertIn("== 排行榜 ==", updated)


# ---------------------------------------------------------------- 流程

class WindowTest(TestCase):
    def test_parse_timestamp_accepts_all_shapes(self):
        """ISO 字符串、pywikibot 的 Timestamp（datetime 子类）、以及进度文件里的
        Unix 秒数（`datetime.timestamp()`）都认——最后这种以前解析不出来，
        于是每轮都从活动开始重扫。"""
        self.assertEqual(datetime(2026, 11, 17, 14, 1, 38, tzinfo=CST),
                         mt.parse_timestamp("2026-11-17T06:01:38Z"))
        self.assertEqual(datetime(2026, 11, 17, 14, 1, 38, tzinfo=CST),
                         mt.parse_timestamp(datetime(2026, 11, 17, 6, 1, 38,
                                                     tzinfo=timezone.utc)))
        epoch = datetime(2026, 12, 6, 11, 50, tzinfo=CST).timestamp()
        self.assertEqual(datetime(2026, 12, 6, 11, 50, tzinfo=CST),
                         mt.parse_timestamp(epoch))
        self.assertEqual(datetime(2026, 12, 6, 11, 50, tzinfo=CST),
                         mt.parse_timestamp(int(epoch)))
        self.assertIsNone(mt.parse_timestamp(None))
        self.assertIsNone(mt.parse_timestamp(""))

    def test_parse_time(self):
        self.assertEqual(datetime(2026, 12, 1, tzinfo=CST), mt.parse_time("2026-12-01"))
        self.assertEqual(datetime(2026, 12, 1, tzinfo=CST),
                         mt.parse_time("2026-12-01T00:00:00+08:00"))
        self.assertEqual(datetime(2026, 12, 1, tzinfo=CST),
                         mt.parse_time("2026-11-30T16:00:00Z"), "UTC 时间要换算成东八区")
        self.assertIsNone(mt.parse_time(None))

    def test_in_window(self):
        start = datetime(2026, 12, 1, tzinfo=CST)
        end = datetime(2027, 2, 15, 23, 59, tzinfo=CST)
        self.assertFalse(mt.in_window(start, start, end), "开始那一刻之前的编辑不算")
        self.assertTrue(mt.in_window(start + timedelta(minutes=1), start, end))
        self.assertTrue(mt.in_window(end, start, end))
        self.assertFalse(mt.in_window(end + timedelta(minutes=1), start, end))

    def test_collect_additions_filters_by_time_and_ignores_errors(self):
        page = FakePage("同一夜", "{{LyricsKai|original=あ}}", ["使用VOCALOID的歌曲"])
        early = _contribution(page, timestamp=datetime(2026, 11, 30, tzinfo=CST))
        later = _contribution(page, timestamp=datetime(2026, 12, 2, tzinfo=CST))
        preset = {"创建歌曲": pr.vj_create_song,
                  "出错项": mock.Mock(side_effect=RuntimeError("boom"))}
        additions = mt.collect_additions([early, later], preset,
                                         datetime(2026, 12, 1, tzinfo=CST),
                                         datetime(2027, 1, 1, tzinfo=CST))
        self.assertEqual({"创建歌曲": ["[[同一夜]]（+1.50）"]}, additions)


class ParticipantTest(TestCase):
    def test_reads_signup_links(self):
        text = "*-{[[U:人间百态]]}-\n*-{[[U:月隐夜色|月隐夜色]]}-\n*无关链接"
        with mock.patch.object(mt, "Page") as page:
            page.return_value.text = text
            self.assertEqual(["人间百态", "月隐夜色"], mt.participants(object(), "T"))
        page.assert_called_once()
        self.assertTrue(page.call_args.args[1].endswith("/报名"))


class FakeSitePage:
    """按标题返回固定正文的假 Page（`run_once` / `save_page` 用）。"""

    store: dict = {}

    def __init__(self, site, title):
        self._title = title

    @property
    def text(self):
        return self.store.get(self._title, "")

    @text.setter
    def text(self, value):
        self.store[self._title] = value

    def title(self):
        return self._title

    def save(self, **kwargs):
        self.saved = kwargs


class SavePageTest(TestCase):
    def setUp(self):
        FakeSitePage.store = {"Vocawiki:X/排行榜": "同样的内容"}

    def test_unchanged_text_is_not_saved(self):
        with mock.patch.object(mt, "Page", FakeSitePage):
            self.assertFalse(mt.save_page(object(), "Vocawiki:X/排行榜", "同样的内容", "更新"))

    def test_changed_text_is_saved(self):
        with mock.patch.object(mt, "Page", FakeSitePage):
            self.assertTrue(mt.save_page(object(), "Vocawiki:X/排行榜", "新内容", "更新排行榜"))
        self.assertEqual("新内容", FakeSitePage.store["Vocawiki:X/排行榜"])


class RunOnceTest(TestCase):
    """整轮流程：报名 → 扫贡献 → 计分板 → 排行榜（不联网）。"""

    def setUp(self):
        self.now = datetime(2026, 12, 2, 12, 0, tzinfo=CST)
        FakeSitePage.store = {
            "Vocawiki:X/报名": "*-{[[U:甲]]}-",
            "Vocawiki:X/计分板": "{{../导航}}\n\n说明。\n",
            "Vocawiki:X/排行榜": "{{../导航}}\n\n导语。\n\n== 排行榜 ==\n",
        }
        self.song = FakePage("同一夜", "{{LyricsKai|original=あ}}", ["使用VOCALOID的歌曲"])

    def _run(self, write=False, contributions=None, out_dir=None, ignore_window=True):
        contribution = _contribution(self.song, timestamp=datetime(2026, 12, 2, tzinfo=CST))
        contributions = contributions if contributions is not None else [contribution]
        with mock.patch.object(mt, "Page", FakeSitePage), \
             mock.patch.object(mt, "user_contributions", return_value=contributions), \
             mock.patch.object(mt, "save_page") as save, \
             mock.patch.object(mt, "save_state") as state:
            added = mt.run_once(object(), target="Vocawiki:X", write=write, now=self.now,
                                state_path=Path("unused"), ignore_window=ignore_window,
                                out_dir=out_dir)
        return added, save, state

    def test_dry_run_scores_without_writing(self):
        with TemporaryDirectory() as folder:
            added, save, state = self._run(out_dir=folder)
            ranking = Path(folder, "排行榜.wikitext").read_text(encoding="utf-8")
            scoreboard = Path(folder, "计分板.wikitext").read_text(encoding="utf-8")
        self.assertEqual(1, added)
        self.assertIn("-{[[U:甲|甲]]}-", ranking)
        self.assertIn("#[[同一夜]]（+1.50）", scoreboard)
        self.assertIn("说明。", scoreboard, "导语要保留")
        save.assert_not_called()
        state.assert_not_called()
        self.assertEqual("{{../导航}}\n\n导语。\n\n== 排行榜 ==\n",
                         FakeSitePage.store["Vocawiki:X/排行榜"], "预演不写页面")

    def test_write_saves_pages_and_advances_state(self):
        added, save, state = self._run(write=True)
        self.assertEqual(1, added)
        saved_titles = [call.args[1] for call in save.call_args_list]
        self.assertEqual(["Vocawiki:X/计分板", "Vocawiki:X/排行榜"], saved_titles)
        state.assert_called_once()

    def test_edits_outside_the_event_are_ignored(self):
        old = _contribution(self.song, timestamp=datetime(2026, 11, 30, tzinfo=CST))
        added, _, _ = self._run(contributions=[old], ignore_window=False)
        self.assertEqual(0, added)

    def test_ignore_window_scores_everything(self):
        old = _contribution(self.song, timestamp=datetime(2026, 11, 30, tzinfo=CST))
        added, _, _ = self._run(contributions=[old], ignore_window=True)
        self.assertEqual(1, added)

    def test_window_gate_skips_before_start(self):
        with mock.patch.object(mt, "Page", FakeSitePage), \
             mock.patch.object(mt, "user_contributions") as contributions:
            self.assertEqual(0, mt.run_once(object(), target="Vocawiki:X",
                                            now=datetime(2026, 11, 1, tzinfo=CST),
                                            state_path=Path("unused")))
        contributions.assert_not_called()
