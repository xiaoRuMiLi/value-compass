"""阿里 3 月财年 FCF 原文抽取：单季直取、半年累计差分、口径隔离。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from fundamental.services.ali_fcf_extract import extract_ali_fcf


_ANNUAL = """阿里巴巴集團控股有限公司
下表列示相應期間內經營活動產生的現金流量淨額及自由現金流的調節：
截至3 月31 日止三個月
截至3 月31 日止年度
2025
2026
2025
2026
人民幣
美元
（以百萬計）
經營活動產生的現金流量淨額
27,520
9,410
1,364
自由現金流
3,743
(17,300)
(2,508)
"""

_Q2 = """下表列示相應期間內經營活動產生的現金流量淨額及自由現金流的調節：
截至6 月30 日止三個月
2025
2026
人民幣
美元
自由現金流
17,372
(18,815)
(2,626)
"""

_H1 = """下表列示相應期間內經營活動產生的現金流量淨額及自由現金流的調節：
截至9月30日止六個月
2023
2024
人民幣
美元
自由現金流
84,309
31,107
4,433
"""

_DOCS = [
    {"doc_type": "annual_report", "period": "2026", "text": _ANNUAL, "title": "2026年度", "path": "x"},
    {"doc_type": "q1_report", "period": "2026", "text": _Q2, "title": "2026Q1", "path": "x"},
    {"doc_type": "semi_report", "period": "2026", "text": _H1, "title": "2026中期", "path": "x"},
]


class AliFcfExtractTest(unittest.TestCase):
    def test_single_and_cumulative_separated(self) -> None:
        with patch(
            "fundamental.services.ali_fcf_extract._load_report_texts", return_value=_DOCS
        ):
            data = extract_ali_fcf("09988.HK")
        self.assertTrue(data["available"])
        by_date = {item["report_date"]: item for item in data["items"]}
        # 年报取本期人民币列（第2个），负值括号生效，比较列与美元列不落库
        self.assertEqual(by_date["2026-03-31"]["value_million"], -17300.0)
        self.assertEqual(by_date["2026-03-31"]["report_type"], "Q1")
        # 6 月单季直取
        self.assertEqual(by_date["2026-06-30"]["value_million"], -18815.0)
        # 9 月半年累计差分：31107 - (-18815) = 49922
        self.assertEqual(by_date["2026-09-30"]["value_million"], 49922.0)
        self.assertEqual(by_date["2026-09-30"]["mode"], "derived_single")

    def test_cumulative_without_base_is_dropped(self) -> None:
        # 缺 6 月单季时，半年累计不可冒充单季，宁可留空
        docs = [d for d in _DOCS if d["doc_type"] != "q1_report"]
        with patch(
            "fundamental.services.ali_fcf_extract._load_report_texts", return_value=docs
        ):
            data = extract_ali_fcf("09988.HK")
        dates = {item["report_date"] for item in data["items"]}
        self.assertNotIn("2026-09-30", dates)

    def test_missing_table_reports_reason(self) -> None:
        with patch(
            "fundamental.services.ali_fcf_extract._load_report_texts",
            return_value=[{"doc_type": "q1_report", "period": "2026", "text": "无调节表"}],
        ):
            data = extract_ali_fcf("09988.HK")
        self.assertFalse(data["available"])
        self.assertIn("未找到", data["reason"])


if __name__ == "__main__":
    unittest.main()
