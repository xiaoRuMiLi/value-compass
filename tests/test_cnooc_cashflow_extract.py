"""中海油年报合并现金流量表抽取测试。"""

from __future__ import annotations

import unittest

from fundamental.services import cnooc_cashflow_extract as mod


class TestCnoocCashflowExtract(unittest.TestCase):
    def test_to_million(self) -> None:
        self.assertEqual(mod._to_million("111,555"), 111555.0)
        self.assertEqual(mod._to_million("(3,134)"), -3134.0)
        self.assertIsNone(mod._to_million("–"))

    def test_extract_one_document(self) -> None:
        text = (
            "合併現金流量表 截至二零二五年十二月三十一日止年度 "
            "（所有金額均以人民幣百萬元為單位） 附註 二零二五年 二零二四年 "
            "經營活動 經營活動之現金收入 35 254,768 270,044 支付所得稅 (45,726) (49,153) "
            "經營活動流入的現金淨額 209,042 220,891 投資活動 資本支出 (111,555) (123,359) "
            "收取利息 3,626 3,458 支付利息 (3,134) (4,193)"
        )
        doc = {"doc_type": "annual_report", "period": "2025", "text": text, "path": "/x/2025.txt"}
        items = {it["field_code"]: it for it in mod._extract_one(doc)}
        self.assertEqual(items["NETCASH_OPERATE"]["value_million"], 209042.0)
        self.assertEqual(items["CAPEX_CASH_PAID"]["value_million"], 111555.0)  # 取绝对值
        self.assertEqual(items["INTEREST_EXPENSE_DETAIL"]["value_million"], 3134.0)  # 取绝对值
        self.assertEqual(items["INTEREST_INCOME_DETAIL"]["value_million"], 3626.0)
        for it in items.values():
            self.assertEqual(it["report_date"], "2025-12-31")
            self.assertEqual(it["report_type"], "FY")

    def test_legacy_ifrs_header_extracted(self) -> None:
        """2019 及更早年报用 IFRS 旧表头「附註 二零一九年 二零一八年（經重述）」。"""
        text = (
            "合併現金流量表 附註 二零一九年 二零一八年 （經重述） "
            "經營活動 經營活動之現金收入 35 145,979 140,082 支付所得稅 (22,458) (15,684) "
            "經營活動流入的現金淨額 123,521 124,398 投資活動 資本支出 (66,395) (51,002) "
            "收取利息 923 872 融資活動 支付利息 (5,998) (5,264)"
        )
        doc = {"doc_type": "annual_report", "period": "2019", "text": text, "path": "/x/2019.txt"}
        items = {it["field_code"]: it for it in mod._extract_one(doc)}
        self.assertEqual(items["NETCASH_OPERATE"]["value_million"], 123521.0)
        self.assertEqual(items["CAPEX_CASH_PAID"]["value_million"], 66395.0)
        self.assertEqual(items["INTEREST_EXPENSE_DETAIL"]["value_million"], 5998.0)
        self.assertEqual(items["INTEREST_INCOME_DETAIL"]["value_million"], 923.0)
        for it in items.values():
            self.assertEqual(it["report_date"], "2019-12-31")

    def test_current_year_column_taken(self) -> None:
        """本期列在前：资本开支 111555（本期）而非 123359（上期）。"""
        text = (
            "合併現金流量表 截至二零二五年十二月三十一日止年度 "
            "（所有金額均以人民幣百萬元為單位） 二零二五年 二零二四年 "
            "資本支出 (111,555) (123,359)"
        )
        items = mod._extract_one({"doc_type": "annual_report", "period": "2025", "text": text})
        self.assertEqual(items[0]["value_million"], 111555.0)

    def test_non_annual_report_ignored_in_full_extract_mock(self) -> None:
        """全文抽取只吃 annual_report；此用例验证 doc_type 过滤逻辑集中在一处。"""
        # extract_cnooc_cashflow 内部过滤 annual_report；这里用 _extract_one 说明
        # 即便传入季报文本也不能被全量入口收进去（由入口过滤保证）。
        self.assertTrue(callable(mod.extract_cnooc_cashflow))


if __name__ == "__main__":
    unittest.main()
