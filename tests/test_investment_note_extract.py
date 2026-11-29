"""年报附注投资细分抽取单测：粘连数字、分段、三项归并、缺失降级。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from fundamental.services.investment_note_extract import (
    _items_in_section,
    _numbers,
    _section,
    extract_investment_breakdown,
)

_FVTPL = (
    "以公允價值計量且其變動計入損益的金融資產包括：於十二月三十一日"
    "二零二五年二零二四年人民幣百萬元人民幣百萬元計入非流動資產："
    "於上市企業的投資7,5198,655於非上市企業的投資179,553178,824"
    "理財投資及其他20,08517,520207,157204,999計入流動資產："
    "理財投資及其他35,9299,568243,086214,567"
    "以公允價值計量且其變動計入損益的金融資產的變動分析如下：年初214,567"
)
_FVOCI = (
    "以公允價值計量且其變動計入其他全面收益的金融資產包括：於十二月三十一日"
    "二零二五年二零二四年人民幣百萬元人民幣百萬元計入非流動資產："
    "於上市企業的股權投資323,116285,134於非上市企業的股權投資22,74613,963"
    "理財投資10,7783,263356,640302,360計入流動資產："
    "理財投資8,7813,345365,421305,705"
    "以公允價值計量且其變動計入其他全面收益的金融資產的變動分析如下：年初305,705"
)
_SAMPLE = _FVTPL + "4311應收賬款..." + _FVOCI


class NumbersTest(unittest.TestCase):
    def test_glued_thousands_split(self) -> None:
        self.assertEqual(_numbers("7,5198,655"), [7519.0, 8655.0])
        self.assertEqual(_numbers("179,553178,824"), [179553.0, 178824.0])
        self.assertEqual(_numbers("20,08517,520207,157204,999"),
                         [20085.0, 17520.0, 207157.0, 204999.0])

    def test_no_thousands_single_number(self) -> None:
        self.assertEqual(_numbers("7519"), [7519.0])
        self.assertEqual(_numbers("1–1"), [1.0, 1.0])  # 破折号是分隔符，两段各是一个数


class SectionTest(unittest.TestCase):
    def test_cut_at_change_analysis(self) -> None:
        seg = _section(_SAMPLE, "以公允價值計量且其變動計入損益的金融資產包括")
        self.assertIsNotNone(seg)
        self.assertIn("於上市企業的投資7,519", seg)
        self.assertNotIn("變動分析如下", seg)

    def test_missing_section(self) -> None:
        self.assertIsNone(_section("无附注", "不存在的标题"))


class ExtractTest(unittest.TestCase):
    def test_extract_three_groups_from_sample(self) -> None:
        doc = {
            "doc_type": "annual_report", "period": "2025",
            "title": "截至二零二五年十二月三十一日止年度全年業績公佈",
            "text": _SAMPLE, "path": "/tmp/2025.txt",
        }
        with patch(
            "fundamental.services.investment_note_extract._load_report_texts",
            return_value=[doc],
        ):
            data = extract_investment_breakdown("00700.HK")
        self.assertTrue(data["available"])
        by_code = {i["field_code"]: i for i in data["items"]}
        self.assertEqual(by_code["FV_LISTED_EQUITY"]["value_million"], 330635.0)  # 7519+323116
        self.assertEqual(by_code["FV_UNLISTED_EQUITY"]["value_million"], 202299.0)  # 179553+22746
        self.assertEqual(by_code["FV_WEALTH_OTHER"]["value_million"], 75573.0)  # 20085+35929+10778+8781
        self.assertEqual(by_code["FV_LISTED_EQUITY"]["report_date"], "2025-12-31")
        self.assertEqual(by_code["FV_LISTED_EQUITY"]["report_type"], "FY")
        self.assertIn("於上市企業的投資7,519", by_code["FV_LISTED_EQUITY"]["quote"])
        self.assertEqual(
            [c["value_million"] for c in by_code["FV_WEALTH_OTHER"]["components"]],
            [20085.0, 35929.0, 10778.0, 8781.0],
        )

    def test_no_annual_returns_unavailable(self) -> None:
        with patch(
            "fundamental.services.investment_note_extract._load_report_texts",
            return_value=[{"doc_type": "q1_report", "period": "2025", "text": _SAMPLE}],
        ):
            data = extract_investment_breakdown("00700.HK")
        self.assertFalse(data["available"])
        self.assertIn("年报", data["reason"])

    def test_no_note_returns_unavailable(self) -> None:
        with patch(
            "fundamental.services.investment_note_extract._load_report_texts",
            return_value=[{"doc_type": "annual_report", "period": "2025", "text": "无相关附注"}],
        ):
            data = extract_investment_breakdown("00700.HK")
        self.assertFalse(data["available"])
        self.assertIn("未找到", data["reason"])

    def test_items_in_section_skips_dash_value(self) -> None:
        """早期年报「於上市企業的投資–1理財投資…」不能把 1 当成上市股权。"""
        seg = "計入流動資產：於上市企業的投資–1理財投資及其他9,56814,902"
        parts = _items_in_section(seg, (
            ("FV_LISTED_EQUITY", r"於上市企業的投資(?P<nums>[\d,]+)", False),
            ("FV_WEALTH_OTHER", r"理財投資及其他(?P<nums>[\d,]+)", True),
        ))
        # 正则不跨破折号匹配，上市股权为空；理财取到首个数 9568
        self.assertEqual([p["key"] for p in parts], ["FV_WEALTH_OTHER"])
        self.assertEqual(parts[0]["value_million"], 9568.0)


if __name__ == "__main__":
    unittest.main()
