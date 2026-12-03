"""格雷厄姆式资产法：纯计算层的口径与缺数行为测试。"""

from __future__ import annotations

import unittest

from fundamental.analysis.graham_asset import DEFAULT_RETENTION, evaluate_graham_asset


class GrahamAssetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assets = {
            "cash": 500e8,
            "listed_equity": 100e8,
            "associates_jv": 20e8,
            "inventory": 600e8,
            "fixed_assets": 200e8,
        }
        self.retention = {key: 1.0 for key in DEFAULT_RETENTION}

    def _run(self, **kwargs):
        payload = {
            "assets": self.assets,
            "total_assets": 3000e8,
            "total_liabilities": 400e8,
            "minority_equity": 100e8,
            "shares": 100e8,
            "price": 20.0,
            "retention": self.retention,
        }
        payload.update(kwargs)
        return evaluate_graham_asset(**payload)

    def test_full_assets_anchor_and_bridge(self):
        result = self._run()
        self.assertTrue(result["available"])
        # 其他资产残差 = 3000 - (500+100+20+600+200) = 1580 亿
        self.assertAlmostEqual(result["anchor"]["residual"], 1580e8, places=2)
        self.assertAlmostEqual(result["anchor"]["known_assets"], 1420e8, places=2)
        # 全部系数 1.0 时，调整后总资产 = 官方总资产
        self.assertAlmostEqual(result["bridge"]["adjusted_total"], 3000e8, places=2)
        self.assertAlmostEqual(result["bridge"]["attributable_equity"], 2500e8, places=2)
        self.assertAlmostEqual(result["per_share"]["base"], 25.0, places=6)
        self.assertAlmostEqual(result["premium"]["base"], 20.0 / 25.0 - 1, places=6)

    def test_discounts_applied_by_bucket(self):
        result = self._run(retention={
            "cash": 1.0, "listed_equity": 0.8, "associates_jv": 0.5,
            "inventory": 0.6, "fixed_assets": 0.5, "other_assets": 0.4,
        })
        expected_total = (
            500e8 + 100e8 * 0.8 + 20e8 * 0.5 + 600e8 * 0.6 + 200e8 * 0.5 + 1580e8 * 0.4
        )
        self.assertAlmostEqual(result["bridge"]["adjusted_total"], expected_total, places=2)
        self.assertLess(result["per_share"]["base"], 25.0)

    def test_cash_never_discounted_even_if_supplied(self):
        result = self._run(retention={**self.retention, "cash": 0.2})
        cash = next(row for row in result["buckets"] if row["key"] == "cash")
        self.assertEqual(cash["retention"], 1.0)
        self.assertAlmostEqual(cash["adjusted"], 500e8, places=2)

    def test_retention_clamped_to_range(self):
        result = self._run(retention={
            **self.retention, "inventory": 3.0, "fixed_assets": -1.0,
        })
        rates = {row["key"]: row["retention"] for row in result["buckets"]}
        self.assertEqual(rates["inventory"], 1.0)
        self.assertEqual(rates["fixed_assets"], 0.0)

    def test_missing_bucket_merged_into_residual_and_disclosed(self):
        assets = dict(self.assets)
        assets.pop("inventory")
        result = self._run(assets=assets)
        self.assertTrue(result["available"])
        self.assertTrue(any("存货" in item for item in result["missing"]))
        self.assertAlmostEqual(result["anchor"]["residual"], 2180e8, places=2)
        self.assertAlmostEqual(result["anchor"]["known_assets"], 820e8, places=2)

    def test_missing_required_totals_never_fabricated(self):
        result = self._run(total_assets=None)
        self.assertFalse(result["available"])
        self.assertEqual(result["per_share"], {})
        self.assertEqual(result["premium"], {})
        self.assertIn("总资产", result["missing"])

    def test_missing_shares_never_fabricated(self):
        result = self._run(shares=None)
        self.assertFalse(result["available"])
        self.assertEqual(result["per_share"], {})

    def test_nonpositive_equity_leaves_per_share_empty(self):
        result = self._run(total_liabilities=3500e8, retention={
            "cash": 0.5, "listed_equity": 0.5, "associates_jv": 0.5,
            "inventory": 0.5, "fixed_assets": 0.5, "other_assets": 0.5,
        })
        self.assertTrue(result["available"])
        self.assertIsNone(result["per_share"]["base"])
        self.assertIsNone(result["premium"]["base"])
        self.assertIn("≤ 0", result["reason"])

    def test_scenario_order_and_missing_price(self):
        result = self._run(retention={
            "cash": 1.0, "listed_equity": 0.9, "associates_jv": 0.7,
            "inventory": 0.8, "fixed_assets": 0.7, "other_assets": 0.5,
        })
        self.assertLess(result["per_share"]["low"], result["per_share"]["base"])
        self.assertLess(result["per_share"]["base"], result["per_share"]["high"])
        self.assertGreater(result["premium"]["low"], result["premium"]["base"])
        self.assertGreater(result["premium"]["base"], result["premium"]["high"])

        no_price = self._run(price=None)
        self.assertIsNone(no_price["premium"]["base"])

    def test_missing_minority_disclosed(self):
        result = self._run(minority_equity=None)
        self.assertTrue(any("少数股东权益" in item for item in result["missing"]))
        self.assertAlmostEqual(result["bridge"]["minority_equity"], 0.0)

    def test_negative_residual_flagged_not_silently_clamped(self):
        result = self._run(total_assets=1000e8)
        self.assertTrue(result["anchor"]["residual_negative"])
        self.assertEqual(result["anchor"]["residual"], 0.0)
        self.assertTrue(any("超过官方总资产" in note for note in result["notes"]))


if __name__ == "__main__":
    unittest.main()
