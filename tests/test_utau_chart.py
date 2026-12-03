# -*- coding: utf-8 -*-
"""`bots/utau_chart` 的单元测试（stdlib unittest，全部离线、不联网、不读 create-tool 路径）。

用例取自 create-tool 2026-12-03 的《周刊UTAU排行榜64》修复：

* `clean_song_title()` 的 #64 七种句式、幂等（`LEVEL5-Judgelight-` / `Double-Action SWORD-FORM`）；
* `solve_weight()` / `apply_weights()` / `verify_row()`：印刷权重被示例 `0.94` 污染时纠正为
  0.97，印刷值在反解区间内时保留；`追忆` / `忧郁` 两行验证区间 ±0.006 含真值；
* `sanitize_table()`：列串位丢弃、共用数字组按卡片读数裁决、单调违反按卡片裁决；
* `audit_rows()`：共用数字组清多余行、TOPIC 缺名次、翻唱漏标、オリジナル 不误标；
* `postprocess()`：深拷贝、曲名变更记录、报告字段；
* CLI 端到端：写一份 create-tool 形态的 cache（3 行），跑
  `python -m bots.utau_chart --input ... --out ... --report ...`。
"""
import json
import logging
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bots.utau_chart import numbers as nb
from bots.utau_chart import pipeline as pl
from bots.utau_chart import text as tx

REPO_ROOT = Path(__file__).resolve().parents[1]


def setUpModule():
    """审计函数会打 INFO/WARNING 日志；单测跑起来不需要，收起来看结果更清楚。"""
    logging.disable(logging.CRITICAL)


def tearDownModule():
    logging.disable(logging.NOTSET)


def row(rank, title, score="", view="", comment="", mylist="", weight="", **extra):
    """造一行中文键的内部行（权重为空时不写 `评论权重` 那格）。"""
    data = {"本周": str(rank), "曲名": title, "得点": str(score), "再生": str(view),
            "评论": str(comment), "收藏": str(mylist)}
    if weight != "":
        data["评论权重"] = str(weight)
    data.update(extra)
    return data


class CleanSongTitleTest(unittest.TestCase):
    """曲名清洗：create-tool 现行规则的移植。"""

    def test_seven_patterns_from_chart_64(self):
        """#64 用户点名的七种「歌姬 + 曲名」混写，外加整串【…】先拆括号。"""
        cases = [
            # `A配布／B（…カバー）` → B
            ('波音リツ"強"連続音配布／ラビリンス（鏡音リン曲カバー）', "ラビリンス"),
            # `A：オリジナル曲：B` → B
            ("和音マコ：オリジナル曲：デリュージョン・ガール", "デリュージョン・ガール"),
            # 整串以 `オリジナル曲「B」` 开头 → B
            ("オリジナル曲「春歌終灯」", "春歌終灯"),
            # `A「B」【…】` → B
            ("リツ「食らえ‥ストロング・ヴォイス・マテリアル！！」",
             "食らえ‥ストロング・ヴォイス・マテリアル！！"),
            # `Aが「B」歌ってもらった` → B
            ("三舟由一が「 トエト」歌ってもらった。", "トエト"),
            # `B『C』`（C 是翻唱歌姬）→ B
            ("Magnet Shot.ver『霧音ニズx光音ツヒ』", "Magnet Shot.ver"),
            # `A(…) - B` → B
            ("夢音リアト(ボウネリアト) - ロミオとシンデレラ", "ロミオとシンデレラ"),
            # 整串只有一对【…】时先拆括号再洗
            ("【和音マコ：オリジナル曲：デリュージョン・ガール】",
             "デリュージョン・ガール"),
        ]
        for raw, want in cases:
            with self.subTest(raw=raw):
                self.assertEqual(want, tx.clean_song_title(raw))

    def test_cleaning_is_idempotent(self):
        """`c(c(x)) == c(x)`：连字符两侧没空格的曲名不能被越洗越短（#64 的坑）。"""
        titles = [
            "LEVEL5-Judgelight-",
            "Double-Action SWORD-FORM",
            '波音リツ"強"連続音配布／ラビリンス（鏡音リン曲カバー）',
            "和音マコ：オリジナル曲：デリュージョン・ガール",
            "オリジナル曲「春歌終灯」",
            "リツ「食らえ‥ストロング・ヴォイス・マテリアル！！」",
            "三舟由一が「 トエト」歌ってもらった。",
            "Magnet Shot.ver『霧音ニズx光音ツヒ』",
            "夢音リアト(ボウネリアト) - ロミオとシンデレラ",
            "【UTAU連続音】Lilium　【重音テト】",
            "『炉心融解(Hard-R.K.mix)』",
            "和音マコで『ワールドイズマイン』",
        ]
        for title in titles:
            with self.subTest(title=title):
                once = tx.clean_song_title(title)
                self.assertEqual(once, tx.clean_song_title(once))

    def test_dash_title_needs_spaces_around_the_hyphen(self):
        """`歌手 - 曲名` 只在连字符两侧都有空格时才切（#64 的 `LEVEL5-Judgelight-`）。"""
        self.assertEqual("Melt", tx.clean_song_title("Kurumi Reita - Melt"))
        self.assertEqual("LEVEL5-Judgelight-", tx.clean_song_title("LEVEL5-Judgelight-"))
        self.assertEqual("Double-Action SWORD-FORM",
                         tx.clean_song_title("Double-Action SWORD-FORM"))

    def test_real_chart_64_titles_are_not_over_cleaned(self):
        """用户 2026-12-03：拿 #64 真实缓存跑出来的回归 —— 以下三首站上曲名是整串，不能切。"""
        # 引号里是副标题（不是歌姬名）：`B『C』` 规则不能动
        self.assertEqual("ボーカロイドたちの日常２４『道化師の面接』",
                         tx.clean_song_title("【トークロイド】ボーカロイドたちの日常２４『道化師の面接』"))
        # 前缀很长（系列名 + 引号副标题）：`A「B」` 规则只认短歌姬名
        self.assertEqual("スペースたこルカ伝説 宇宙編「たことの遭遇」",
                         tx.clean_song_title("【紙芝居】スペースたこルカ伝説　宇宙編「たことの遭遇」"))
        # 尾部 `「カバー曲」` 是翻唱记号，清掉之后 `A(…) - B` 才能切出曲名
        self.assertEqual("ロミオとシンデレラ",
                         tx.clean_song_title("夢音リアト(ボウネリアト) - ロミオとシンデレラ 「カバー曲」"))

    def test_vocalist_table_is_optional(self):
        """歌姬表默认空：`AでX` 认不出歌姬就不切；`set_vocalists()` 之后才切。

        create-tool 从名字表读歌姬，纯后处理层不 import 那些模块 —— 这是行为差异，
        也是 `set_vocalists()` 的用途。
        """
        tx.set_vocalists({})                       # 先确保是空表
        try:
            self.assertEqual("重音テトで炉心融解", tx.clean_song_title("重音テトで炉心融解"))
            tx.set_vocalists({"重音テト": "重音Teto"})
            self.assertEqual("炉心融解", tx.clean_song_title("重音テトで炉心融解"))
        finally:
            tx.set_vocalists({})


class WeightSolveTest(unittest.TestCase):
    """权重求解：得点只印整数，反解的是区间，不是唯一值。"""

    def test_xiangkou_leaked_weight_is_corrected_to_097(self):
        """#64 根因 2：12 行把示例 0.94 抄了下来，向こう 的真值是 0.97。"""
        item = row("2", "向こう", 6819, 2256, 65, 225, weight="0.94")
        solved = nb.solve_weight(item, "2008")
        self.assertEqual("solved", solved["source"])
        self.assertEqual("0.97", solved["weight"])
        self.assertIn("0.94→0.97", solved["note"])

        result = nb.apply_weights([item], "2008")
        self.assertEqual(1, len(result["fixed"]))
        self.assertEqual("0.97", item["评论权重"])
        self.assertIn("评论权重", item["备注"])
        self.assertIs(True, nb.verify_row(item, "2008")[0])

    def test_printed_weight_inside_the_interval_is_kept(self):
        """ieee（#64 第 16 名）印刷 0.93 落在反解区间里，原样保留。"""
        item = row("16", "ieee", 1254, 502, 35, 36, weight="0.93")
        solved = nb.solve_weight(item, "2008")
        self.assertEqual("printed", solved["source"])
        self.assertEqual("0.93", solved["weight"])
        result = nb.apply_weights([item], "2008")
        self.assertEqual([], result["fixed"])
        self.assertEqual(1, result["kept"])
        self.assertEqual("0.93", item["评论权重"])

    def test_interval_contains_the_truth_weight(self):
        """区间（±0.006）必须包含站上印的真值权重（取整方式两行回归样例）。"""
        samples = [
            # #64 第13名 追忆：524 + 21×0.94 + 46×20 = 1463.74 → 站上 1464（截断会得 1463）
            ("追忆", row("13", "追忆", 1464, 524, 21, 46, weight="0.94"), 0.94),
            # #63 第15名 忧郁的心情：336 + 20×0.94 + 47×20 = 1294.8 → 站上 1295
            ("忧郁的心情", row("15", "忧郁的心情", 1295, 336, 20, 47, weight="0.94"), 0.94),
        ]
        for name, item, truth in samples:
            with self.subTest(title=name):
                solved = nb.solve_weight(item, "2008")
                self.assertIsNotNone(solved["low"])
                self.assertIsNotNone(solved["high"])
                self.assertGreaterEqual(truth, solved["low"] - nb.WEIGHT_MATCH_SLACK)
                self.assertLessEqual(truth, solved["high"] + nb.WEIGHT_MATCH_SLACK)
                # 印刷值在区间内 → 保留
                self.assertEqual("printed", solved["source"])

    def test_correct_rows_are_not_failed_because_of_the_weight(self):
        """只要存在合理权重能解释这一行就判 True —— 缺权重 / 权重抄错都不算错。"""
        for item in (row("2", "向こう", 6819, 2256, 65, 225, weight="0.94"),
                     row("2", "向こう", 6819, 2256, 65, 225)):
            self.assertIs(True, nb.verify_row(item, "2008")[0])

    def test_repair_numbers_does_not_clear_correct_rows(self):
        rows = [row("2", "向こう", 6819, 2256, 65, 225, weight="0.94"),
                row("16", "ieee", 1254, 502, 35, 36, weight="0.93"),
                row("20", "モノクロ", 996, 415, 23, 28, weight="0.95")]
        report = nb.repair_numbers(rows, "2008")
        self.assertEqual([], report["failed"])
        for item in rows:
            self.assertTrue(item.get("得点"), item.get("曲名"))


class TableSanitizeTest(unittest.TestCase):
    """整页表结构校验（#64 的 E 类修复）。"""

    @staticmethod
    def _table_row(title, score, view, comment, weight, mylist):
        return {"曲名": title, "得点": str(score), "再生": str(view), "评论": str(comment),
                "评论权重": str(weight), "收藏": str(mylist)}

    def test_column_shift_is_dropped(self):
        """得点空、再生有值 = 整行串列，必须丢。"""
        table = {"1": self._table_row("a", 3045, 1000, 50, 0.9, 100),
                 "2": {"曲名": "串位", "得点": "", "再生": "500", "评论": "10", "收藏": "2"}}
        clean = nb.sanitize_table(table, "2008")
        self.assertIn("1", clean)
        self.assertNotIn("2", clean)

    def test_shared_number_group_keeps_the_row_matching_the_card(self):
        """#63 的 65/82 共用一组数字：与卡片读数吻合的 82 留下，65 丢掉。"""
        numbers_row = self._table_row("LOKE", 320, 209, 37, 0.85, 4)
        table = {"65": dict(numbers_row, 曲名="けんか別れ"),
                 "82": dict(numbers_row, 曲名="LOKE")}
        cards = [{"本周": "82", "曲名": "LOKE", "得点": "320", "再生": "209",
                  "评论": "37", "收藏": "4"}]
        clean = nb.sanitize_table(table, "2008", rows=cards)
        self.assertIn("82", clean)
        self.assertNotIn("65", clean)

    def test_monotonic_violation_keeps_the_row_matching_the_card(self):
        """第 2 名得点反而更高：按卡片读数裁决，丢掉与卡片不符的那行。"""
        good = self._table_row("A", 3045, 1000, 50, 0.9, 100)      # 第 1 名
        jumped = self._table_row("B", 3340, 900, 40, 1.0, 120)     # 第 2 名，得点反而更高
        table = {"1": good, "2": jumped}
        cards = [{"本周": "1", "曲名": "A", "得点": "3045", "再生": "1000",
                  "评论": "50", "收藏": "100"},
                 {"本周": "2", "曲名": "B", "得点": "2736", "再生": "900",
                  "评论": "40", "收藏": "90"}]
        clean = nb.sanitize_table(table, "2008", rows=cards)
        self.assertIn("1", clean)
        self.assertNotIn("2", clean)

    def test_weightless_rows_survive(self):
        """评论权重缺失的行不能因为「按印刷权重算等式」被清掉（#64 的根因 1）。"""
        table = {"1": self._table_row("A", 3045, 1000, 50, 0.9, 100),
                 "2": self._table_row("B", 2736, 900, 40, 0.9, 90)}
        table["1"].pop("评论权重")
        table["2"].pop("评论权重")
        self.assertEqual({"1", "2"}, set(nb.sanitize_table(table, "2008")))


class AuditTest(unittest.TestCase):
    """收尾审计 `audit_rows()`（#64 的 F 类修复）。"""

    def test_shared_numbers_keep_the_table_consistent_row(self):
        numbers_row = {"得点": "320", "再生": "209", "评论": "37", "收藏": "4"}
        owner = dict(numbers_row, 本周="82", 曲名="LOKE")
        stolen = dict(numbers_row, 本周="94", 曲名="音源作ってみた")
        table = {"82": dict(numbers_row, 曲名="LOKE")}
        report = nb.audit_rows([owner, stolen], table, "2008")
        self.assertEqual(1, report["cleared"])
        self.assertEqual(1, len(report["shared"]))
        self.assertTrue(owner.get("得点"))
        self.assertNotIn("得点", stolen)
        self.assertIn("重复", stolen["备注"])

    def test_rankless_pickup_is_reported(self):
        item = {"曲名": "无号曲", "角标": "TOPIC"}
        report = nb.audit_rows([item], {}, "2008")
        self.assertEqual(1, len(report["rankless"]))
        self.assertIn("没有名次", item["备注"])

    def test_cover_missing_label_is_reported(self):
        item = {"本周": "5", "曲名": "千本桜を歌ってみた"}
        report = nb.audit_rows([item], {}, "2008")
        self.assertEqual(1, len(report["cover"]))
        self.assertIn("翻唱", item["备注"])

    def test_original_song_is_not_flagged_as_cover(self):
        item = {"本周": "5", "曲名": "オリジナル曲「春歌終灯」"}
        report = nb.audit_rows([item], {}, "2008")
        self.assertEqual([], report["cover"])

    def test_monotonic_violation_is_reported(self):
        rows = [row("1", "A", 1000, 900, 1, 0),
                row("2", "B", 2000, 1900, 1, 0)]
        report = nb.audit_rows(rows, {}, "2008")
        self.assertEqual(1, len(report["monotonic"]))
        self.assertIn("名次越大得点应越小", report["monotonic"][0])


class PipelineTest(unittest.TestCase):
    """`postprocess()`：顺序、深拷贝、报告字段。"""

    def test_postprocess_cleans_titles_and_keeps_input_untouched(self):
        raw = row("2", "【重音テト】向こう【オリジナル】", 6819, 2256, 65, 225, weight="0.94")
        original = json.loads(json.dumps(raw, ensure_ascii=False))
        fixed, report = pl.postprocess([raw], None, rule="2008")
        self.assertEqual(original, raw, "postprocess 不该改调用方的输入")
        self.assertEqual("向こう", fixed[0]["曲名"])
        self.assertEqual([{"before": "【重音テト】向こう【オリジナル】", "after": "向こう"}],
                         report["title_changes"])
        self.assertEqual("0.97", fixed[0]["评论权重"])
        self.assertEqual(1, report["rows"])
        self.assertEqual(1, report["numbered"])
        self.assertEqual(1, report["consistent"])
        self.assertEqual([], report["doubtful"])
        self.assertEqual(0, report["cleared"])
        self.assertIn("audit", report)
        self.assertEqual("2008", report["rule"])

    def test_postprocess_uses_the_table(self):
        """有整页表时按名次覆盖数字（番外不参与），缺权重的卡片行能补上。"""
        rows = [row("2", "向こう", 6819, 2256, 65, 225)]
        table = {"2": {"曲名": "向こう", "得点": "6819", "再生": "2256",
                       "评论": "65", "收藏": "225", "评论权重": "0.94"}}
        fixed, report = pl.postprocess(rows, table, rule="2008")
        self.assertEqual("0.97", fixed[0]["评论权重"])
        self.assertEqual([], report["doubtful"])


class CliTest(unittest.TestCase):
    """CLI 端到端：create-tool 形态的 cache → out / report。"""

    def _cache_payload(self):
        base = {"section": "", "badge": "", "cover": "", "last": "", "note": "",
                "like": "", "producer": "", "vocalist": "", "video_id": "",
                "entry": "", "time": ""}
        return {
            "version": 5,
            "chart": "utau",
            "index": 64,
            "rule": "2008",
            "rows": [
                dict(base, rank="2", title="向こう", score="6819", view="2256",
                     comment="65", mylist="225", other={"评论权重": "0.94"}),
                dict(base, rank="16", title="ieee", score="1254", view="502",
                     comment="35", mylist="36", other={"评论权重": "0.93"}),
                dict(base, rank="20", title="モノクロ", score="", view="",
                     comment="", mylist="", other={}),
            ],
        }

    def test_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            input_path = folder / "utau-64.json"
            out_path = folder / "utau-64.fixed.json"
            report_path = folder / "utau-64.report.json"
            input_path.write_text(
                json.dumps(self._cache_payload(), ensure_ascii=False),
                encoding="utf-8", newline="\n")
            command = [sys.executable, "-m", "bots.utau_chart",
                       "--input", str(input_path),
                       "--out", str(out_path),
                       "--report", str(report_path)]
            process = subprocess.run(command, cwd=str(REPO_ROOT),
                                     capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(0, process.returncode, process.stderr)
            self.assertTrue(out_path.exists(), process.stderr)
            self.assertTrue(report_path.exists(), process.stderr)

            payload = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual("utau", payload["chart"], "输出应保持 cache 形态")
            rows = payload["rows"]
            self.assertEqual(3, len(rows))
            self.assertEqual("0.97", rows[0]["other"]["评论权重"],
                             "向こう 的 0.94 应被纠正为 0.97")
            self.assertEqual("0.93", rows[1]["other"]["评论权重"],
                             "ieee 的 0.93 在区间内，应原样保留")
            self.assertEqual("", str(rows[2].get("score") or ""),
                             "缺数字的行不该被清成别的值")

            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertIn("numbered", report)
            self.assertIn("doubtful", report)
            self.assertEqual(2, report["numbered"])
            self.assertEqual(3, report["rows"])
            self.assertEqual("2008", report["rule"])
            self.assertEqual([], report["doubtful"])

    def test_cli_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            input_path = folder / "utau-64.json"
            out_path = folder / "should-not-exist.json"
            input_path.write_text(json.dumps(self._cache_payload(), ensure_ascii=False),
                                  encoding="utf-8", newline="\n")
            process = subprocess.run(
                [sys.executable, "-m", "bots.utau_chart", "--input", str(input_path),
                 "--out", str(out_path), "--dry-run"],
                cwd=str(REPO_ROOT), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(0, process.returncode, process.stderr)
            self.assertFalse(out_path.exists(), "--dry-run 不该写文件")
            self.assertIn("规则 2008", process.stdout)


if __name__ == "__main__":
    unittest.main()
