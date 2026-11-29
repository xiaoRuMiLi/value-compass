"""阿里完整年报公允价值层级表投资细分抽取单测。"""

from __future__ import annotations

import unittest

from fundamental.services.ali_investment_note_extract import (
    _clean_number,
    _parse_section,
)

# 模拟阿里年报层级表的一段（含脚注标注、破折号、总计列）
_SAMPLE = """
於2026年3月31日
第1級
第2級
第3級
總計
人民幣
人民幣
人民幣
人民幣
（百萬元）
資產
定期存款和大額存單(i)
―
244,844
―
244,844
理財產品(i)
―
81,501
―
81,501
有價債務證券(i)
―
64,311
―
64,311
上市公司股權證券(ii)
95,318(v)
5,276
―
100,594
可轉換及可交換債券(ii)
―
―
2,989
2,989
"""


class CleanNumberTest(unittest.TestCase):
    def test_thousands_with_footnote(self) -> None:
        self.assertEqual(_clean_number("95,318(v)"), 95318.0)

    def test_dash_is_zero(self) -> None:
        self.assertEqual(_clean_number("－"), 0.0)
        self.assertEqual(_clean_number("—"), 0.0)

    def test_plain_number(self) -> None:
        self.assertEqual(_clean_number("81,501"), 81501.0)


class ParseSectionTest(unittest.TestCase):
    def test_extracts_listed_equity_and_wealth(self) -> None:
        items = _parse_section(_SAMPLE, 2026)
        by_field = {i["field_code"]: i for i in items}
        self.assertIn("FV_LISTED_EQUITY", by_field)
        self.assertIn("FV_WEALTH_OTHER", by_field)
        listed = by_field["FV_LISTED_EQUITY"]
        self.assertEqual(listed["value_million"], 100594.0)
        self.assertEqual(listed["tiers"], [95318.0, 5276.0, 0.0])
        # 财年 2026（截至 2026-03-31）映射库内 2025-12-31
        self.assertEqual(listed["report_date"], "2025-12-31")
        wealth = by_field["FV_WEALTH_OTHER"]
        self.assertEqual(wealth["value_million"], 81501.0)

    def test_no_cross_row_contamination(self) -> None:
        # 总计必须等于三级之和；错误串行（如读到下一行 145）会被丢弃
        items = _parse_section(_SAMPLE, 2026)
        for item in items:
            self.assertEqual(abs(sum(item["tiers"]) - item["value_million"]) <= 1, True)

    def test_missing_table_returns_empty(self) -> None:
        self.assertEqual(_parse_section("无任何目标科目", 2026), [])


if __name__ == "__main__":
    unittest.main()
