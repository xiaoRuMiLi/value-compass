"""股东研究 TSR 的口径单测：拆股保护、时点字段、缺失不补 0。"""

from __future__ import annotations

import unittest

from fundamental.services.shareholder_research import compute_tsr


def _px(d: str, c: float) -> dict:
    return {"trade_date": d, "close": c}


SPLIT_2014 = {
    "date": "2014-05-15", "prev_shares": 1_865_673_456.0, "new_shares": 9_319_999_970.0,
    "change_ratio": 3.9955, "reason": "资本重组",
}


class ComputeTsrSplitGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        # 未复权日线：拆股后价格约为拆股前的 1/5。
        self.prices = [
            _px("2014-05-13", 500.0), _px("2014-05-14", 505.0),
            _px("2014-05-15", 100.0), _px("2014-05-16", 102.0),
            _px("2020-01-02", 400.0),
        ]
        self.divs = [{"ex_date": "2014-05-16", "cash_per_share": 1.0}]

    def test_range_crossing_split_is_refused(self) -> None:
        """跨拆股必须拒绝出数：未复权价会把股本结构调整算成巨额亏损。"""
        r = compute_tsr(self.prices, self.divs, "2014-05-13", "2020-01-02", splits=[SPLIT_2014])
        self.assertTrue(r["split_blocked"])
        self.assertIsNone(r["tsr_reinvested"])
        self.assertIsNone(r["price_return"])
        self.assertIsNone(r["cagr"])
        self.assertIn("2014-05-15", r["note"])
        self.assertIn("未复权", r["note"])

    def test_range_starting_on_split_day_is_allowed(self) -> None:
        """起点正好是拆股日：区间内已全是拆股后价格，口径一致，可以计算。

        只有「起点早于拆股日、终点晚于拆股日」才跨越跳变。
        """
        r = compute_tsr(self.prices, self.divs, "2014-05-15", "2020-01-02", splits=[SPLIT_2014])
        self.assertFalse(r.get("split_blocked"))
        self.assertIsNotNone(r["tsr_reinvested"])

    def test_range_after_split_is_computed(self) -> None:
        """起点在拆股之后不受影响，照常计算。"""
        r = compute_tsr(self.prices, [], "2014-05-15", "2020-01-02", splits=[SPLIT_2014])
        self.assertFalse(r.get("split_blocked"))
        self.assertIsNotNone(r["tsr_reinvested"])
        self.assertAlmostEqual(r["price_return"], 400.0 / 100.0 - 1, places=6)

    def test_no_splits_argument_keeps_old_behavior(self) -> None:
        """不传 splits 时行为不变（向后兼容）。"""
        r = compute_tsr(self.prices, [], "2014-05-13", "2020-01-02")
        self.assertNotIn("split_blocked", r)
        self.assertIsNotNone(r["tsr_reinvested"])

    def test_reinvest_uses_ex_date_close(self) -> None:
        """复投按除权日收盘价折算，股数增加可核对。"""
        r = compute_tsr(self.prices, self.divs, "2014-05-15", "2014-05-16")
        # 1 股 → 分红 1.0 港元 → 按 102 买入 0.0098 股
        self.assertAlmostEqual(r["final_shares_after_reinvest"], 1 + 1.0 / 102.0, places=6)
        self.assertAlmostEqual(r["cumulative_cash_dividend_per_initial_share"], 1.0, places=6)

    def test_insufficient_days_returns_none_not_zero(self) -> None:
        """交易日不足返回 None，绝不写 0。"""
        r = compute_tsr(self.prices, [], "2021-01-01", "2021-12-31")
        self.assertIsNone(r["tsr"])
        self.assertIn("无法计算", r["note"])


if __name__ == "__main__":
    unittest.main()
