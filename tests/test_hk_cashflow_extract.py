"""港股现金流量表原文抽取：单季/累计分离、时点余额、单位换算。"""

from __future__ import annotations

import unittest

from fundamental.services.hk_cashflow_extract import extract_hk_cashflow, _extract_one_table


class HkCashflowExtractTest(unittest.TestCase):
    def test_annual_cashflow_takes_current_column(self) -> None:
        text = """簡明綜合現金流量表
截至二零二五年十二月三十一日止年度
截至十二月三十一日止年度
二零二五年
二零二四年
人民幣百萬元
人民幣百萬元
經營活動所得現金流量淨額
303,052
258,521
投資活動耗用現金流量淨額
(205,732)
(122,187)
融資活動耗用現金流量淨額
(87,155)
(176,494)
現金及現金等價物增加╱（減少）淨額
10,165
(40,160)
年初的現金及現金等價物
132,519
172,320
現金及現金等價物的滙兌（虧損）╱收益
(1,643)
359
年末的現金及現金等價物
141,041
132,519
"""
        doc = {"title": "2025 年度业绩公布", "path": "x.txt"}
        items = _extract_one_table(doc, text, 0)
        by_key = {(x["field_code"], x["report_type"]): x["value_million"] for x in items}
        self.assertEqual(by_key[("NETCASH_OPERATE", "FY")], 303052)
        self.assertEqual(by_key[("NETCASH_INVEST", "FY")], -205732)
        self.assertEqual(by_key[("CCE_ADD", "FY")], 10165)
        self.assertEqual(by_key[("FX_EFFECT", "FY")], -1643)
        self.assertEqual(by_key[("BEGIN_CCE", "FY")], 132519)
        self.assertEqual(by_key[("END_CCE", "FY")], 141041)

    def test_q1_single_and_ytd_and_older_unit(self) -> None:
        text = """簡明綜合現金流量表
截至二零一二年三月三十一日止三個月
未經審核
截至三月三十一日止三個月
二零一二年
二零一一年
人民幣千元
人民幣千元
經營活動所得現金流量淨額
19,825,000
26,614,000
期初的現金及現金等價物
10,569,000
10,569,000
期末的現金及現金等價物
11,707,000
10,569,000
"""
        doc = {"title": "2012 Q1", "path": "x.txt"}
        items = _extract_one_table(doc, text, 0)
        by_key = {(x["field_code"], x["report_type"]): x["value_million"] for x in items}
        # 千元 → 百万元；Q1 单季值同时作为年初至今累计值。
        self.assertEqual(by_key[("NETCASH_OPERATE", "Q1_SINGLE")], 19825)
        self.assertEqual(by_key[("NETCASH_OPERATE", "Q1")], 19825)
        self.assertEqual(by_key[("BEGIN_CCE", "Q1")], 10569)
        self.assertEqual(by_key[("END_CCE", "Q1")], 11707)

    def test_extract_hk_cashflow_returns_sorted_items(self) -> None:
        # 没有归档原文的标的必须如实返回不可用，不造数据。
        data = extract_hk_cashflow("000001.SH")
        self.assertFalse(data["available"])
        self.assertEqual(data["items"], [])


if __name__ == "__main__":
    unittest.main()
