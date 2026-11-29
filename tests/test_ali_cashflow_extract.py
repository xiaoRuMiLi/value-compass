"""阿里 3 月财年现金流原文抽取：简体行标签、本期单季列、断行标签。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from fundamental.services.ali_cashflow_extract import extract_ali_cashflow


_TEXT = """未經審計簡明合併現金流量表
截至3 月31 日止三個月
截至3 月31 日止年度
2025
2026
人民幣
美元
（以百萬計）
經營活動產生的現金流量淨額
27,520
9,410
1,364
163,509
76,213
11,049
投資活動（所用）產生的現金流量淨
額
(39,547)
9,704
1,407
(185,415)
(67,336)
(9,762)
融資活動所用的現金流量淨額
(4,102)
(15,002)
(2,175)
期初現金及現金等價物、受限制現金
205,966
170,519
24,720
期末現金及現金等價物、受限制現金
189,268
173,568
25,162
"""

_DOC = {"doc_type": "annual_report", "period": "2026", "text": _TEXT, "title": "2026年度", "path": "x"}


class AliCashflowExtractTest(unittest.TestCase):
    def test_current_single_column_and_simple_labels(self) -> None:
        with patch(
            "fundamental.services.ali_cashflow_extract._load_report_texts",
            return_value=[_DOC],
        ):
            data = extract_ali_cashflow("09988.HK")
        self.assertTrue(data["available"])
        by = {(i["field_code"], i["report_date"]): i["value_million"] for i in data["items"]}
        self.assertEqual(by[("NETCASH_OPERATE", "2026-03-31")], 9410.0)
        self.assertEqual(by[("NETCASH_INVEST", "2026-03-31")], 9704.0)
        self.assertEqual(by[("NETCASH_FINANCE", "2026-03-31")], -15002.0)
        # 时点余额取本期单季列，不与全年列混淆
        self.assertEqual(by[("BEGIN_CCE", "2026-03-31")], 170519.0)
        self.assertEqual(by[("END_CCE", "2026-03-31")], 173568.0)

    def test_no_table_reports_reason(self) -> None:
        with patch(
            "fundamental.services.ali_cashflow_extract._load_report_texts",
            return_value=[{"doc_type": "q1_report", "period": "2026", "text": "无表"}],
        ):
            data = extract_ali_cashflow("09988.HK")
        self.assertFalse(data["available"])
        self.assertIn("未找到", data["reason"])


if __name__ == "__main__":
    unittest.main()
