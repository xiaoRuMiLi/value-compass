"""股东回报承诺原文抽取单测：只抽原文、区分承诺与历史、不编造。"""
import unittest

from fundamental.services.commitment_extract import extract_commitments


class CommitmentExtractTest(unittest.TestCase):
    def test_extracts_dividend_plan_with_future_tense(self) -> None:
        text = (
            "第五节 重要事项\n"
            "公司经本次董事会审议通过的2024年度利润分配方案为：以3,881,608,005股为基数，"
            "向全体股东每10股派发现金红利31.69元（含税），本方案尚需股东大会批准。\n"
            "公司拟使用自有资金回购股份，回购资金总额不低于人民币80亿元、不超过100亿元，"
            "回购股份将全部予以注销并减少注册资本。\n"
            "公司前十名股东中不存在回购专户的特别说明（如有）。"
        )
        facts = extract_commitments(text)
        self.assertTrue(facts)
        kinds = {f["kind"] for f in facts}
        self.assertIn("commitment", kinds)  # 含 拟/尚需 应标为承诺
        # 持股表噪声不能被当成承诺
        self.assertFalse(any("回购专户" in f["quote"] for f in facts))
        self.assertTrue(any("31.69" in f["quote"] for f in facts))

    def test_no_fabrication_when_no_relevant_content(self) -> None:
        """无分红/回购内容时返回空，绝不编造承诺。"""
        text = "一、公司基本情况 公司主要从事白酒生产销售，报告期内实现营业收入若干。二、管理层讨论与分析。"
        self.assertEqual(extract_commitments(text), [])

    def test_quote_keeps_original_numbers(self) -> None:
        """承诺原文中的金额/比例必须逐字保留，不被改写。"""
        text = "经董事会决定，2024-2026年度股东回报规划承诺每年现金分红比例不低于70%，且分红总额不低于200亿元（含税）。"
        facts = extract_commitments(text)
        self.assertTrue(facts)
        self.assertIn("不低于70%", facts[0]["quote"])
        self.assertIn("不低于200亿元", facts[0]["quote"])  # 原文数字逐字保留


if __name__ == "__main__":
    unittest.main()
