"""A 股巨潮回购公告解析单测。

回归点：美的与五粮液公告措辞不同——
- 美的：「累计回购股份数量为 X 股」「支付的总金额为 X 元」
- 五粮液：「已累计回购股份 X 股」「已支付的总金额为人民币 X 元」「用于减少注册资本」
解析器必须同时兼容，且进展公告有两个数字（当月 + 截至某日累计）时取累计。
"""

from __future__ import annotations

import unittest

from fundamental.services.buyback_extract import parse_buyback_text


class BuybackExtractATest(unittest.TestCase):
    def test_wuliangye_new_wording(self) -> None:
        """五粮液 2026 回购：兼容『已累计回购股份 X 股』『人民币』『减少注册资本』。"""
        text = """公告编号：2026/第050号
        同意公司使用自有资金回购股份，用于减少注册资本。
        2026年11月，公司累计回购股份1,399,800股，已支付的总金额为人民币100,003,761元。
        截至2026年11月30日，公司已累计回购股份25,937,238股，
        已支付的总金额为人民币1,900,740,770.41元（不含交易费用）。"""
        r = parse_buyback_text(text)
        # 必须取「截至某日累计」那一段，而不是当月数
        self.assertEqual(r.total_shares, 25_937_238)
        self.assertAlmostEqual(r.total_amount, 1_900_740_770.41, places=2)
        self.assertEqual(r.as_of_date, "2026-11-30")
        self.assertEqual(r.final_use, "cancellation")

    def test_midea_legacy_wording(self) -> None:
        """美的旧写法不能回归。"""
        text = """公司累计回购股份数量为10,000,000股，
        支付的总金额为人民币200,000,000元，用于依法注销减少注册资本。"""
        r = parse_buyback_text(text)
        self.assertEqual(r.total_shares, 10_000_000)
        self.assertEqual(r.total_amount, 200_000_000)
        self.assertEqual(r.final_use, "cancellation")


if __name__ == "__main__":
    unittest.main()
