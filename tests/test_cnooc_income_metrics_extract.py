"""中海油年报补充口径（DD&A / 研发开支）抽取测试。"""

from __future__ import annotations

import unittest

from fundamental.services import cnooc_income_metrics_extract as mod


class TestCnoocIncomeMetricsExtract(unittest.TestCase):
    def test_unit_divisor_switch(self) -> None:
        """2007-2010 千元，2011 起百万元。"""
        self.assertEqual(mod._unit_divisor("人民幣千元 人民幣千元", "2007"), 1000.0)
        self.assertEqual(mod._unit_divisor("人民幣千元 人民幣千元", "2010"), 1000.0)
        self.assertEqual(mod._unit_divisor("二零一一年 二零一零年", "2011"), 1.0)
        self.assertEqual(mod._unit_divisor("二零二五年 二零二四年", "2025"), 1.0)
        self.assertEqual(mod._unit_divisor("人民幣百萬元", "2016"), 1.0)

    def test_extract_dda_modern(self) -> None:
        text = (
            "現金流量表附註 稅前利潤與經營業務現金流入淨額的調節如下： 二零二五年 二零二四年 "
            "稅前利潤 169,639 189,976 調整： 利息收入 (5,062) (4,582) "
            "折舊、折耗及攤銷 79,771 74,606 處置及沖銷物業、廠房及設備之虧損 6,708 4,831"
        )
        doc = {"period": "2025", "title": "二零二五年年報", "text": text, "path": "/x/2025.txt"}
        items = {it["field_code"]: it for it in mod._extract_dda(doc, text, "2025")}
        self.assertEqual(items["HK_DDA_TOTAL"]["value_million"], 79771.0)
        self.assertEqual(items["HK_DDA_TOTAL"]["report_type"], "FY")
        self.assertEqual(items["HK_DDA_TOTAL"]["report_date"], "2025-12-31")

    def test_extract_dda_legacy_thousand_yuan(self) -> None:
        text = (
            "現金流量表附註 稅前利潤與經營業務現金流入淨額的調節如下： 二零零七年 二零零六年 "
            "人民幣千元 人民幣千元 稅前利潤 43,310,622 44,123,256 調整： 利息收入 (672,987) (781,536) "
            "折舊、折耗及攤銷 7,374,469 6,933,214 處置及撇銷物業、廠房及設備之虧損 55,755 408"
        )
        doc = {"period": "2007", "title": "二零零七年年報", "text": text, "path": "/x/2007.txt"}
        items = {it["field_code"]: it for it in mod._extract_dda(doc, text, "2007")}
        self.assertEqual(items["HK_DDA_TOTAL"]["value_million"], 7374.47)  # 千元→百万元

    def test_extract_dda_loss_variant_header(self) -> None:
        """2016/2017 表头用「税前（损失）/利润」变体，仍须命中。"""
        text = (
            "現金流量表附註 稅前（損失）╱利潤與經營業務現金流入淨額的調節如下： "
            "二零一六年 二零一五年 稅前（損失）╱利潤 (5,275) 17,130 調整： 利息收入 (901) (873) "
            "折舊、折耗及攤銷 68,907 73,439 處置及沖銷物業、廠房及設備之虧損 2,304 2,115"
        )
        doc = {"period": "2016", "title": "二零一六年年報", "text": text, "path": "/x/2016.txt"}
        items = {it["field_code"]: it for it in mod._extract_dda(doc, text, "2016")}
        self.assertEqual(items["HK_DDA_TOTAL"]["value_million"], 68907.0)

    def test_extract_dda_rejects_wrong_year_header(self) -> None:
        """表头年份与报告期不符时拒绝出数，防止把上期列当本期。"""
        text = (
            "合理安排 -organized 現金流量表附註 稅前利潤與經營業務現金流入淨額的調節如下： "
            "二零二零年 二零一九年 稅前利潤 34,907 85,649 "
            "折舊、折耗及攤銷 52,306 57,699"
        )
        doc = {"period": "2025", "text": text}
        self.assertEqual(mod._extract_dda(doc, text, "2025"), [])

    def test_extract_rnd(self) -> None:
        text = (
            "費用 作業費用 (40,273) (38,227) 勘探費用 (15,365) (13,860) "
            "研究及開發費用 3,112 3,436 處置物業、廠房及設備之損失 13 5"
        )
        doc = {"period": "2025", "title": "二零二五年年報", "text": text, "path": "/x/2025.txt"}
        items = {it["field_code"]: it for it in mod._extract_rnd(doc, text, "2025")}
        self.assertEqual(items["HK_RND_EXPENSE"]["value_million"], 3112.0)
        self.assertEqual(items["HK_RND_EXPENSE"]["report_type"], "FY")

    def test_period_year_filters_semi_annual(self) -> None:
        """半年度报告无年度 DD&A，跳过。"""
        self.assertIsNone(mod._period_year({"period": "2026", "title": "2026年半年度報告"}))
        self.assertIsNone(mod._period_year({"period": "2025H1"}))
        self.assertEqual(mod._period_year({"period": "2025"}), "2025")


if __name__ == "__main__":
    unittest.main()
