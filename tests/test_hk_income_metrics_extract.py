"""港股原文利润口径抽取：单季/累计分离、非IFRS 取列规则、研发附注。"""

from __future__ import annotations

import unittest

from fundamental.services.hk_income_metrics_extract import (
    _extract_ebitda_table,
    _extract_non_ifrs_tables,
    _extract_rnd_expense,
    _period_columns,
)


class HkIncomeMetricsExtractTest(unittest.TestCase):
    def test_period_columns_split_single_and_ytd(self) -> None:
        header = (
            "未經審核截至下列日期止三個月截至下列日期止年度"
            "二零二五年二零二五年二零二四年二零二五年二零二四年"
            "十二月三十一日九月三十日十二月三十一日十二月三十一日十二月三十一日"
        )
        self.assertEqual(_period_columns(header), [
            ("2025-12-31", "Q4_SINGLE", "三個月"),
            ("2025-09-30", "Q3_SINGLE", "三個月"),
            ("2024-12-31", "Q4_SINGLE", "三個月"),
            ("2025-12-31", "FY", "年度"),
            ("2024-12-31", "FY", "年度"),
        ])

    def test_ebitda_table_keeps_both_bases(self) -> None:
        text = """下表載列本集團所示期間經營盈利與EBITDA及經調整的EBITDA之間的調節：
截至下列日期止三個月 截至下列日期止年度
二零二五年 二零二五年 二零二四年 二零二五年 二零二四年
十二月三十一日 九月三十日 十二月三十一日 十二月三十一日 十二月三十一日
（人民幣百萬元，另有指明者除外）
經營盈利
60,338
63,554
51,478
241,562
208,099
物業、設備及器材以及
投資物業的折舊
7,912
7,297
5,811
26,580
21,141
使用權資產的折舊
1,638
1,511
1,595
6,219
6,191
無形資產及土地使用權
的攤銷
8,553
8,478
7,546
33,229
28,881
EBITDA
77,126
80,357
63,917
310,767
256,310
經調整的EBITDA
83,048
86,698
69,579
336,427
277,012
非國際財務報告準則財務計量
"""
        doc = {"title": "2025 年度业绩公布", "path": "x.txt"}
        items = _extract_ebitda_table(doc, text)
        by_key = {(x["field_code"], x["report_date"], x["report_type"]): x["value_million"]
                  for x in items}
        self.assertEqual(by_key[("HK_EBITDA", "2025-12-31", "Q4_SINGLE")], 77126)
        self.assertEqual(by_key[("HK_EBITDA", "2025-12-31", "FY")], 310767)
        self.assertEqual(by_key[("HK_ADJUSTED_EBITDA", "2025-12-31", "FY")], 336427)
        # 折旧合计来自原文两个分项，不把调整项或股份酬金算进去
        self.assertEqual(by_key[("HK_DEPRECIATION", "2025-12-31", "FY")], 26580 + 6219)
        self.assertEqual(by_key[("HK_DEPRECIATION", "2025-12-31", "Q4_SINGLE")], 7912 + 1638)

    def test_non_ifrs_takes_reported_and_last_columns(self) -> None:
        text = """非國際財務報告準則財務計量
未經審核截至二零二五年十二月三十一日止三個月
調整 已報告 股份酬金 無形資產攤銷 非國際財務報告準則
（人民幣百萬元，另有指明者除外）
經營盈利
60,338
7,210
1,594
69,518
分佔聯營公司及合營公司
盈利╱（虧損）淨額
6,832
773
1,522
9,147
期內盈利
59,089
7,983
3,116
66,711
本公司權益持有人
應佔盈利
58,260
7,902
2,793
64,694
"""
        doc = {"title": "2025 年度业绩公布", "path": "x.txt"}
        items = _extract_non_ifrs_tables(doc, text)
        by_key = {(x["field_code"], x["report_type"]): x["value_million"] for x in items}
        self.assertEqual(by_key[("HK_SHARE_ASSOCIATES_JV_NET", "Q4_SINGLE")], 6832)
        self.assertEqual(by_key[("HK_NON_IFRS_OPERATING_PROFIT", "Q4_SINGLE")], 69518)
        self.assertEqual(by_key[("HK_NON_IFRS_PERIOD_PROFIT", "Q4_SINGLE")], 66711)
        self.assertEqual(by_key[("HK_NON_IFRS_PARENT_PROFIT", "Q4_SINGLE")], 64694)
    def test_rnd_expense_splits_single_ytd_and_ignores_comparatives(self) -> None:
        text = """(b) 截至二零二五年六月三十日止三個月及六個月，本集團就研究及開發產生的開支
分別約為人民幣202.51 億元及人民幣391.61 億元（截至二零二四年六月三十日止三個月及
六個月：分別為人民幣172.77 億元及人民幣329.55 億元），其中主要包括僱員福利開支。
        """
        items = _extract_rnd_expense({"title": "2025 中期报告", "path": "x.txt"}, text)
        by_key = {(x["report_date"], x["report_type"]): x["value_million"] for x in items}
        # 亿元折算为百万元；括号里的上年比较数不覆盖本期。
        self.assertEqual(by_key[("2025-06-30", "Q2_SINGLE")], 20251.0)
        self.assertEqual(by_key[("2025-06-30", "H1")], 39161.0)
        self.assertNotIn(("2024-06-30", "H1"), by_key)

    def test_rnd_expense_annual_and_q1_bases(self) -> None:
        text = """截至二零二五年十二月三十一日止年度，本集團就研發產生的開支約為人民幣857.47 億元。
截至二零二六年三月三十一日止三個月，本集團就研發產生的開支約為人民幣225.42 億元。
        """
        items = _extract_rnd_expense({"title": "业绩公告", "path": "x.txt"}, text)
        by_key = {(x["report_date"], x["report_type"]): x["value_million"] for x in items}
        self.assertEqual(by_key[("2025-12-31", "FY")], 85747.0)
        # 一季度单季值同时作为年初至今累计值落库。
        self.assertEqual(by_key[("2026-03-31", "Q1_SINGLE")], 22542.0)
        self.assertEqual(by_key[("2026-03-31", "Q1")], 22542.0)


if __name__ == "__main__":
    unittest.main()
