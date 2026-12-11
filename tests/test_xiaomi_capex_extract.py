"""小米资本开支原文抽取：单季/半年口径、跨年口径差异、回退补缺。"""

from __future__ import annotations

import unittest

from fundamental.services.xiaomi_capex_extract import parse_all_capex, parse_capex_table


# 业绩公告：第一列=当季单季，第二列=上季单季（2026Q3 真实格式）
_Q3 = """資本開支
未經審核
截至以下日期止三個月
2026年9月30日2026年6月30日
（人民幣百萬元）
資本開支
　手機×AIoT
1,305.6
1,237.9
　新能源汽車及AI等創新業務
2,275.1
2,382.6
總計
3,580.7
3,620.5

資產負債表外承諾及安排"""

# 中期报告：第一列=本半年累计（2026H1 真实格式）
_SEMI = """資本開支
未經審核
截至以下
日期止六個月
2026年6月30日
2025年6月30日
（人民幣百萬元）
資本開支
　手機×AIoT
3,017.9
3,287.4
　智能電動汽車及AI等創新業務
3,876.7
4,310.1
總計
6,894.6
7,597.5

資產負債表外承諾"""

# 年报：2021 老口径「總計」含長期投資
_ANNUAL_OLD = """資本開支
截至以下日期止三個月
2021年
12月31日
2021年
9月30日
（人民幣百萬元）
資本開支
2,010.3
3,330.1
長期投資的支出
(1)
2,592.2
5,534.5
總計
4,602.5
8,864.6

資產負債表外承諾及安排"""

# 附注的资本承担表：含「資本開支」但表头是「已訂約」，必须排除
_NOTE = """資本承擔
期末及年末已訂約但尚未產生的資本開支如下
於2025年6月30日
人民幣千元
物業及廠房及設備
578,054
"""


class TestParseCapexTable(unittest.TestCase):
    def test_quarter_two_columns(self) -> None:
        r = parse_capex_table(_Q3, "q3_report")
        self.assertTrue(r["available"])
        self.assertEqual(r["kind"], "quarter")
        self.assertEqual(r["values_yuan"], [3_580_700_000.0, 3_620_500_000.0])

    def test_half_cumulative(self) -> None:
        r = parse_capex_table(_SEMI, "semi_report")
        self.assertTrue(r["available"])
        self.assertEqual(r["kind"], "half")
        self.assertEqual(r["values_yuan"][0], 6_894_600_000.0)

    def test_old_caliber_total_includes_long_term_investment(self) -> None:
        r = parse_capex_table(_ANNUAL_OLD, "annual_report")
        self.assertTrue(r["available"])
        # 2021 老口径總計含長期投資，按披露原样取 46.0 亿
        self.assertEqual(r["values_yuan"][0], 4_602_500_000.0)

    def test_early_thousand_yuan_unit(self) -> None:
        """2018-2019 年报资本开支表以「人民幣千元」披露，须归一到元。"""
        early = """資本開支
截至以下日期止三個月
2018年
12月31日
2018年
9月30日
（人民幣千元）
資本開支
2,252,610
518,971
長期投資的支出
(1)
528,060
561,050
總計
2,780,670
1,080,021
附註："""
        r = parse_capex_table(early, "annual_report")
        self.assertTrue(r["available"])
        # 1,080,021 千元 = 10.80021 亿元（不是 10800 亿）
        self.assertAlmostEqual(r["values_yuan"][1] / 1e8, 10.80021, places=2)

    def test_ignore_capital_commitment_note(self) -> None:
        r = parse_capex_table(_NOTE + "\n" + _Q3, "q3_report")
        self.assertTrue(r["available"])
        self.assertEqual(r["values_yuan"][0], 3_580_700_000.0)

    def test_no_table(self) -> None:
        r = parse_capex_table("無相關章節", "annual_report")
        self.assertFalse(r["available"])
        self.assertEqual(r["values_yuan"], [])


class TestParseAllCapex(unittest.TestCase):
    def test_fallback_q1_from_half_minus_q2(self) -> None:
        """Q1 无公告时，用半年累计 − Q2 单季回退补出 Q1。"""
        docs = [
            {"doc_type": "semi_report", "period": "2026", "source_url": "u1",
             "raw": _SEMI},  # H1 累计 68.946 亿
            {"doc_type": "q3_report", "period": "2026", "source_url": "u2",
             "raw": _Q3},  # Q2 单季 36.205 亿
        ]
        r = parse_all_capex(docs)
        single = r["single_quarter"]
        self.assertIn("2026-06-30", single)
        self.assertIn("2026-09-30", single)
        # Q1 = 68.946 - 36.205 = 32.741 亿
        self.assertAlmostEqual(single["2026-03-31"] / 1e8, 32.741, places=2)
        self.assertEqual(r["notes"], [])

    def test_no_fabrication_when_both_missing(self) -> None:
        """Q1、Q2 都无来源时留空，不硬凑。"""
        docs = [{"doc_type": "semi_report", "period": "2025", "source_url": "u",
                 "raw": _SEMI}]
        r = parse_all_capex(docs)
        self.assertNotIn("2025-03-31", r["single_quarter"])
        self.assertNotIn("2025-06-30", r["single_quarter"])


if __name__ == "__main__":
    unittest.main()
