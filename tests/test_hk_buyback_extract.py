"""港交所「翌日披露报表」回购解析单元测试。

覆盖点：
- 新版（FF305）与旧版（FF304）字段名差异；
- 章节编号紧贴数字导致的数值污染（负向前瞻的回归测试）；
- 无第二章節 / 「購回報告 不適用」不产出数据；
- 旧版不披露拟注销时 cancelled_shares 必须为 None，不得回退到累计股数。
"""

from __future__ import annotations

import unittest

from fundamental.services.hk_buyback_extract import parse_hk_buyback_text

# 新版表单（FF305）：含拟注销、库存、授权决议日。
_NEW_FORM = """
FF305
翌日披露報表
(股份發行人 ── 已發行股份或庫存股份變動、股份購回及/或在場内出售庫存股份)
公司名稱：
騰訊控股有限公司
呈交日期：
2026年10月14日
第一章節
A. 已發行股份或庫存股份變動
於下列日期開始時的結存(註1)
2026年10月13日
9,092,620,581
第一章節
B. 贖回/購回股份 (擬註銷但截至期終結存日期尚未註銷)
1).
已購回作註銷但尚未註銷的股份
變動日期
2026年9月23日
227,000
0.0025 %
HKD
442.3505
第二章節
購回報告
A.
購回報告
交易日
購回股份數目
購回方式 (註1)
每股購回價或每股最高購回價 (元)
每股最低購回價 (元)
付出的價格總額 (元)
1).
2026年10月14日
237,000 於本交易所進行
HKD
430.2 HKD
416.6 HKD
100,228,935.3
合共購回股份總數
237,000
合共付出的價格總額 (元)
HKD
100,228,935.3
購回股份（擬註銷）數目
237,000
購回股份（擬持作庫存股份）
數目
0
B.
在本交易所作主要上市的發行人的其他資料
1).
購回授權的決議獲通過的日期
2026年5月13日
2).
發行人可根據購回授權購回股份的總數
911,799,163
3).
根據購回授權在本交易所或其他證券交易所購回股份的數目
(a)
50,225,700
4).
佔購回授權的決議獲通過當日的已發行股份數目的百分比
(a) x 100 / 購回授權的決議獲通過當日的已發行股份數目
0.55084 %
"""

# 旧版表单（FF304）：字段名不同，且不披露拟注销。
_OLD_FORM = """
FF304
翌日披露報表
公司名稱：
騰訊控股有限公司
呈交日期：
2023年12月20日
第一章節
購回股份(或其他證券)但沒有註銷
變動日期
2023年12月20日
1,280,000
第二章節
發行人持有購回報告或其他資料以表明本交易所為發行人的第一上市地
第二章節
A.
購回報告
交易日
購回證券數目
購回方式
每股價格或付出最高價 (元)
最低價 (元)
付出總額 (元)
1).
2023年12月20日
1,280,000 於本交易所進行
HKD
318.2 HKD
312.2 HKD
403,356,544
合共購回證券總數
1,280,000
合共付出總額 (元)
HKD
403,356,544
B.
以貴交易所為第一上市地的發行人的其他資料
1).
本年內至今天為止 (自普通決議案通過以來) 在貴交易所購回該等證券的數目
(a)
119,832,600
2).
自決議案通過日期以來在貴交易所購回的證券佔於普通決議案通過時已發行股份數目的百分比
( (a) x 100 )/已發行股份數目
1.24983 %
"""

# 无回购：只有期权行权等股本变动，无第二章節。
_NO_CHAPTER2 = """
股本變動
騰訊控股有限公司
提交日期: 2026年12月04日
B. 已發行股份及/或庫存股份
截至本日已發行股份總數
9,090,558,139 股
註銷先前購回/贖回的股份
-227,000
"""

# 有第二章節但明确「不適用」：当日无回购。
_CHAPTER2_NOT_APPLICABLE = """
翌日披露報表 - 已發行股份變動
呈交日期：
2026年8月13日
第二章節。
購回報告
不適用
在場内出售庫存股份報告
不適用
"""


# 早期表单（I 部/II 部，2018 年前后）：无「合共」字段标签，购回方式写「在貴交易所」。
# 数字紧邻无分隔符，是解析错位的高风险版式。
_LEGACY_FORM = """
適用於主板上市發行人
翌日披露報表
(股份發行人 ── 已發行股本變動及/或股份購回)
上市發行人名稱：騰訊控股有限公司
股份代號：700
呈交日期：2018 年10 月12 日
II 部。
證券詳情：普通股份
I.
發行股份
於下列日期開始時的結存
(註2) 2018 年10 月11 日
9,521,766,606
於2018 年10 月12 日股份購回
146,000
0.0015%
於下列日期結束時的結存
(註8)  2018 年10 月12 日
9,521,766,606
適用於主板上市發行人
購回報告
交易日
購回證券數目
購回方式
(註)
每股價格或
付出最高價 (元)
最低價
(元)
付出總額
(元)
2018 年
10 月12 日
146,000
在貴交易所
289.00
273.20
                41,082,954.60
合共
146,000
41,082,954.60
B.
以貴交易所為第一上市地的發行人的其他資料
1.
本年內至今天為止 (自普通決議案通過以來) 在貴交易所購回該等證券的數目
(a)      2,848,000
2.
自決議案通過日期以來在貴交易所購回的證券佔於普通決議案通過時已發行股本的百分比
(2,848,000 x 100)
9,503,686,366
0.03%
II 部註釋：請註明是於本交易所、另一家證券交易所 (列明交易所名稱)、以私人安排方式或以全面收購方式進行。
"""

# 早期表单但当日无回购：购回报告表为空，合共 后直接接 B 部。
_LEGACY_NO_BUYBACK = """
翌日披露報表
呈交日期：2010 年3 月30 日
II 部。
購回報告
交易日
購回證券數目
購回方式
(註)
每股價格或付出最高價 (港幣)
最低價 (港幣)
付出總額 (港幣)
合共
B.
以貴交易所為第一上市地的發行人的其他資料
1.
本年內至今天為止 (自普通決議案通過以來) 在貴交易所購回該等證券的數目
(a)
2.
自決議案通過日期以來在貴交易所購回的證券佔於普通決議案通過時已發行股本的百分比
((a)x100)已發行股本%
"""


class TestHkBuybackExtract(unittest.TestCase):
    def test_new_form_fields(self):
        ex = parse_hk_buyback_text(_NEW_FORM)
        self.assertTrue(ex.has_chapter2)
        self.assertEqual(ex.submit_date, "2026-10-14")
        self.assertEqual(ex.trade_date, "2026-10-14")
        self.assertAlmostEqual(ex.total_shares, 237_000)
        self.assertAlmostEqual(ex.total_amount, 100_228_935.3)
        self.assertEqual(ex.currency, "HKD")
        self.assertAlmostEqual(ex.max_price, 430.2)
        self.assertAlmostEqual(ex.min_price, 416.6)
        self.assertAlmostEqual(ex.cancelled_shares, 237_000)
        self.assertAlmostEqual(ex.treasury_shares, 0)
        self.assertEqual(ex.plan_board_date, "2026-05-13")
        self.assertFalse(ex.not_yet_cancelled_note)

    def test_new_form_avg_price_is_amount_over_shares(self):
        ex = parse_hk_buyback_text(_NEW_FORM)
        self.assertAlmostEqual(ex.avg_price, 100_228_935.3 / 237_000)

    def test_old_form_field_names(self):
        ex = parse_hk_buyback_text(_OLD_FORM)
        self.assertTrue(ex.has_chapter2)
        self.assertEqual(ex.trade_date, "2023-12-20")
        self.assertAlmostEqual(ex.total_shares, 1_280_000)
        self.assertAlmostEqual(ex.total_amount, 403_356_544)
        self.assertEqual(ex.currency, "HKD")
        self.assertTrue(ex.not_yet_cancelled_note)

    def test_old_form_has_no_cancelled_shares(self):
        """旧版不披露拟注销，不得回退到累计股数冒充。"""
        ex = parse_hk_buyback_text(_OLD_FORM)
        self.assertIsNone(ex.cancelled_shares)
        self.assertIsNone(ex.treasury_shares)

    def test_section_number_does_not_pollute_number(self):
        """回归：下一节编号紧贴数字时不得被吞进数值。

        「(a)119,832,6002).自決議案…」去空白后，贪婪匹配会把编号的 2 吞进去，
        变成 1,198,326,002。负向前瞻必须把它挡回 119,832,600。
        """
        ex = parse_hk_buyback_text(_OLD_FORM)
        self.assertAlmostEqual(ex.auth_cumulative_shares, 119_832_600)

        new = parse_hk_buyback_text(_NEW_FORM)
        self.assertAlmostEqual(new.auth_cumulative_shares, 50_225_700)

    def test_no_chapter2_returns_empty(self):
        ex = parse_hk_buyback_text(_NO_CHAPTER2)
        self.assertFalse(ex.has_chapter2)
        self.assertIsNone(ex.total_shares)
        self.assertIsNone(ex.total_amount)
        self.assertIsNone(ex.avg_price)

    def test_chapter2_not_applicable_has_no_totals(self):
        ex = parse_hk_buyback_text(_CHAPTER2_NOT_APPLICABLE)
        self.assertTrue(ex.has_chapter2)
        self.assertIsNone(ex.total_shares)
        self.assertIsNone(ex.total_amount)

    def test_avg_price_none_when_amount_missing(self):
        text = _NEW_FORM.replace("100,228,935.3", "--")
        ex = parse_hk_buyback_text(text)
        self.assertIsNone(ex.avg_price)

    def test_quotes_captured(self):
        ex = parse_hk_buyback_text(_NEW_FORM)
        self.assertIn("total_amount", ex.quotes)
        self.assertTrue(ex.quotes["total_amount"])

    def test_legacy_form_detected_and_parsed(self):
        """早期表单（I 部/II 部）必须产出数据，否则 2009-2020 回购整体漏掉。"""
        ex = parse_hk_buyback_text(_LEGACY_FORM)
        self.assertTrue(ex.has_chapter2)
        self.assertTrue(ex.legacy_form)
        self.assertEqual(ex.trade_date, "2018-10-12")
        self.assertAlmostEqual(ex.total_shares, 146_000)
        self.assertAlmostEqual(ex.total_amount, 41_082_954.60)
        self.assertAlmostEqual(ex.max_price, 289.00)
        self.assertAlmostEqual(ex.min_price, 273.20)
        self.assertEqual(ex.currency, "HKD")

    def test_legacy_form_numbers_not_merged(self):
        """回归：数字紧邻时不得把两个价格粘成一个。

        「289.00 273.20 41,082,954.60」去空白后相连，宽松匹配会得到
        289.00273 与 82954.6，金额差 500 倍。
        """
        ex = parse_hk_buyback_text(_LEGACY_FORM)
        self.assertNotAlmostEqual(ex.total_amount, 82_954.6)
        self.assertAlmostEqual(ex.avg_price, 41_082_954.60 / 146_000)

    def test_legacy_form_has_no_cancelled_shares(self):
        ex = parse_hk_buyback_text(_LEGACY_FORM)
        self.assertIsNone(ex.cancelled_shares)
        self.assertIsNone(ex.plan_board_date)

    def test_legacy_empty_buyback_table_yields_nothing(self):
        """当日无回购时表格为空，不得凭空造数。"""
        ex = parse_hk_buyback_text(_LEGACY_NO_BUYBACK)
        self.assertTrue(ex.has_chapter2)
        self.assertFalse(ex.legacy_form)
        self.assertIsNone(ex.total_shares)
        self.assertIsNone(ex.total_amount)
        self.assertIsNone(ex.avg_price)


if __name__ == "__main__":
    unittest.main()
