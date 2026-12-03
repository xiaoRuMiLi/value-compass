"""Adjusted NAV 计算层测试：公允价值重估、递延税、证据等级与缺数诚实。"""

from __future__ import annotations

import unittest

from fundamental.analysis.adjusted_nav import evaluate_adjusted_nav


def _assets(**overrides):
    base = {
        "cash": 100e8,
        "listed_equity": 50e8,
        "associates_jv": 30e8,
        "inventory": 40e8,
        "fixed_assets": 60e8,
        "_total_assets": 400e8,
    }
    base.update(overrides)
    return base


class EvaluateAdjustedNavTest(unittest.TestCase):
    def test_reported_fv_uplift_only_when_higher_than_book(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=80e8,
            minority_equity=5e8,
            shares=10e8,
            price=20.0,
            reported_fv={"associates_jv": {"value": 45e8, "source": "财报披露"}},
            gross_margin=0.5,
            tax_rate=0.25,
        )
        self.assertTrue(result["available"])
        assoc = [row for row in result["lines"] if row["key"] == "associates_jv"][0]
        self.assertAlmostEqual(assoc["fair"], 45e8)
        self.assertEqual(assoc["evidence"], "A")
        self.assertAlmostEqual(result["bridge"]["revaluation_uplift"], 15e8)
        self.assertAlmostEqual(result["bridge"]["deferred_tax"], 3.75e8)
        self.assertAlmostEqual(result["bridge"]["attributable_nav"], 400e8 + 15e8 - 3.75e8 - 80e8 - 5e8)

    def test_narrow_disclosure_does_not_silently_write_down_book(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=80e8,
            shares=10e8,
            reported_fv={"listed_equity": {"value": 30e8, "source": "窄口径"}},
            gross_margin=0.5,
        )
        listed = [row for row in result["lines"] if row["key"] == "listed_equity"][0]
        self.assertAlmostEqual(listed["fair"], 50e8)
        self.assertAlmostEqual(listed["change"], 0.0)
        self.assertIn("保留账面", listed["source"])

    def test_missing_book_with_reported_fv_is_added_and_removed_from_residual(self):
        assets = _assets()
        del assets["listed_equity"]
        result = evaluate_adjusted_nav(
            book_assets=assets,
            total_liabilities=80e8,
            shares=10e8,
            reported_fv={"listed_equity": {"value": 50e8, "source": "财报披露"}},
            gross_margin=0.5,
        )
        listed = [row for row in result["lines"] if row["key"] == "listed_equity"][0]
        other = [row for row in result["lines"] if row["key"] == "other_assets"][0]
        self.assertAlmostEqual(listed["fair"], 50e8)
        self.assertEqual(listed["evidence"], "A")
        # 现金100 + 联营30 + 存货40 + 固定资产60 + 上市股权50 = 280，总资产400，残差120。
        self.assertAlmostEqual(other["book"], 120e8)

    def test_inventory_proxy_uses_gross_margin_and_llm_factor(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=80e8,
            shares=10e8,
            gross_margin=0.6,
            factors={"inventory_realization": 0.5},
        )
        inv = [row for row in result["lines"] if row["key"] == "inventory"][0]
        self.assertAlmostEqual(inv["fair"], 40e8 * 1.3)
        self.assertEqual(inv["evidence"], "B")
        self.assertIn("可变现净值代理", inv["source"])

    def test_no_margin_means_no_inventory_revaluation(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=80e8,
            shares=10e8,
            gross_margin=None,
        )
        inv = [row for row in result["lines"] if row["key"] == "inventory"][0]
        self.assertAlmostEqual(inv["fair"], 40e8)
        self.assertTrue(any("毛利率" in item for item in result["missing"]))

    def test_factor_bounds_are_clamped(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=80e8,
            shares=10e8,
            gross_margin=0.5,
            factors={"inventory_realization": 5.0, "fixed_replacement": 9.0},
        )
        inv = [row for row in result["lines"] if row["key"] == "inventory"][0]
        fixed = [row for row in result["lines"] if row["key"] == "fixed_assets"][0]
        self.assertAlmostEqual(inv["fair"], 40e8 * 1.5)
        self.assertAlmostEqual(fixed["fair"], 60e8 * 2.0)

    def test_tax_rate_zero_keeps_gross_uplift(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=80e8,
            shares=10e8,
            gross_margin=0.5,
            factors={"inventory_realization": 0.4},
            tax_rate=0.0,
        )
        self.assertAlmostEqual(result["bridge"]["deferred_tax"], 0.0)
        self.assertAlmostEqual(
            result["bridge"]["attributable_nav"],
            result["bridge"]["adjusted_total"] - 80e8,
        )

    def test_negative_equityNeverOutputsPerShare(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=500e8,
            shares=10e8,
            gross_margin=0.5,
        )
        self.assertTrue(result["available"])
        self.assertIsNone(result["per_share"]["base"])
        self.assertIsNone(result["premium"]["base"])
        self.assertIsNotNone(result["reason"])

    def test_missing_core_fields_block_calculation(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=None,
            shares=10e8,
        )
        self.assertFalse(result["available"])
        self.assertIn("总负债", result["missing"])

    def test_market_cap_scenarios_and_premium_vs_base(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=80e8,
            minority_equity=5e8,
            shares=10e8,
            price=20.0,
            market_cap=200e8,
            gross_margin=0.5,
            factors={"inventory_realization": 0.4},
            tax_rate=0.0,
        )
        cap = result["market_cap"]
        self.assertAlmostEqual(cap["current"], 200e8)
        # 三档对应市值 = 各档每股价值 × 总股本 = 各档归母 NAV。
        for name in ("low", "base", "high"):
            self.assertAlmostEqual(
                cap[name],
                result["scenarios"][name]["per_share"] * 10e8,
                delta=1.0,
            )
        self.assertAlmostEqual(cap["premium_vs_base"], 200e8 - result["bridge"]["attributable_nav"])
        self.assertAlmostEqual(
            cap["premium_rate_vs_base"],
            200e8 / result["bridge"]["attributable_nav"] - 1.0,
        )
        self.assertAlmostEqual(cap["premium_rate_vs_base"], result["premium"]["base"])

    def test_market_cap_falls_back_to_price_times_shares(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=80e8,
            shares=10e8,
            price=20.0,
            gross_margin=0.5,
        )
        self.assertAlmostEqual(result["market_cap"]["current"], 200e8)
        self.assertNotIn("当前总市值（市值溢价留空）", result["missing"])

    def test_evidence_counts_are_reported(self):
        result = evaluate_adjusted_nav(
            book_assets=_assets(),
            total_liabilities=80e8,
            shares=10e8,
            gross_margin=0.5,
            factors={"inventory_realization": 0.3},
        )
        notes = " ".join(result["notes"])
        self.assertIn("A 2 项、B 1 项、C 3 项", notes)


if __name__ == "__main__":
    unittest.main()
