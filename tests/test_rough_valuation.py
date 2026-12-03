"""毛估估口径单测：主口径用有息负债 + 未扣息现金流，总负债仅作压力测试。"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fundamental.analysis import rough_valuation as rv
from fundamental.services import rough_valuation as rv_service


class TestRoughValuationBasis(unittest.TestCase):
    def test_owner_earnings_adds_back_after_tax_interest(self):
        history = [{
            "year": "2025",
            "profit": 100.0,
            "ocf": 120.0,
            "depr": 10.0,
            "capex": 5.0,
            "interest": 20.0,
            "income_tax": 25.0,
            "total_profit": 100.0,
        }]
        result = rv.analyze_owner_earnings(history)
        self.assertAlmostEqual(result["latest_tax_rate"], 0.25)
        self.assertAlmostEqual(result["latest_after_tax_interest"], 15.0)
        self.assertAlmostEqual(result["latest_owner_earnings"], 105.0)
        self.assertAlmostEqual(result["latest_unlevered_owner_earnings"], 120.0)

    def test_investment_income_is_stripped_after_tax(self):
        history = [{
            "year": "2025",
            "profit": 100.0,
            "ocf": 120.0,
            "depr": 10.0,
            "capex": 5.0,
            "interest": 20.0,
            "investment_income": 40.0,
            "income_tax": 25.0,
            "total_profit": 100.0,
        }]
        result = rv.analyze_owner_earnings(history)
        self.assertAlmostEqual(result["latest_after_tax_investment_income"], 30.0)
        self.assertAlmostEqual(result["latest_unlevered_owner_earnings"], 120.0)
        self.assertAlmostEqual(result["latest_owner_earnings_ex_investments"], 90.0)

    def test_scenarios_prefer_ex_investment_cash_flow(self):
        owner = {
            "latest_year": "2025",
            "latest_owner_earnings": 80.0,
            "latest_unlevered_owner_earnings": 95.0,
            "latest_owner_earnings_ex_investments": 50.0,
            "median_5y_owner_earnings_ex_investments": 50.0,
            "peak_owner_earnings_ex_investments": 60.0,
            "peak_ex_investments_year": "2024",
            "ex_investments_growth": 0.0,
        }
        result = rv.compute_rough_valuation(
            market_cap=1000.0,
            cash=200.0,
            interest_bearing_debt=100.0,
            annual_profit=80.0,
            operating_cash={"excess_cash": 50.0},
            owner_earnings=owner,
        )
        self.assertEqual(result["payback_scenarios"][0]["cash_flow"], 50.0)
        self.assertEqual(result["payback_scenarios"][0]["years"], 21)
        self.assertEqual(result["primary_flow"], "剔除投资后所有者收益")

    def test_price_uses_interest_bearing_debt_and_stress_uses_total_liabilities(self):
        owner = {
            "latest_year": "2025",
            "latest_owner_earnings": 80.0,
            "latest_unlevered_owner_earnings": 95.0,
            "median_5y_owner_earnings": 80.0,
            "median_5y_unlevered_owner_earnings": 95.0,
            "peak_owner_earnings": 90.0,
            "peak_unlevered_owner_earnings": 105.0,
            "peak_year": "2024",
            "peak_unlevered_year": "2024",
            "owner_growth": 0.05,
            "unlevered_growth": 0.05,
        }
        result = rv.compute_rough_valuation(
            market_cap=1000.0,
            cash=200.0,
            interest_bearing_debt=100.0,
            annual_profit=80.0,
            assets={"non_operating_assets": 20.0},
            operating_cash={"excess_cash": 50.0},
            owner_earnings=owner,
            total_liabilities=300.0,
        )
        self.assertAlmostEqual(result["enterprise_price"], 1050.0)
        self.assertAlmostEqual(result["core_business_price"], 1030.0)
        self.assertAlmostEqual(result["enterprise_price_stress"], 1250.0)
        self.assertAlmostEqual(result["core_business_price_stress"], 1230.0)
        self.assertEqual(result["payback_scenarios"][0]["years"], 11)
        self.assertEqual(result["payback_scenarios_stress"][0]["years"], 13)
        self.assertIn("有息负债", result["pricing_basis"])

    def test_recompute_ratio_keeps_both_pricing_bases(self):
        item = rv.compute_rough_valuation(
            market_cap=1000.0,
            cash=200.0,
            interest_bearing_debt=100.0,
            annual_profit=80.0,
            assets={"non_operating_assets": 20.0},
            operating_cash={"excess_cash": 50.0, "latest_cash": 200.0, "latest_revenue": 500.0},
            total_liabilities=300.0,
        )
        updated = rv.recompute_with_cash_ratio(item, 0.1, "测试比例")
        self.assertAlmostEqual(updated["excess_cash"], 150.0)
        self.assertAlmostEqual(updated["core_business_price"], 930.0)
        self.assertAlmostEqual(updated["core_business_price_stress"], 1130.0)
        self.assertIn("压力测试", updated["pricing_basis"])


class TestCapexExpansionState(unittest.TestCase):
    def test_missing_capex_history_is_unknown_not_false(self):
        result = rv.analyze_free_cash_flow([{"year": "2025", "ocf": 100.0}])
        self.assertIsNone(result["capex_expansion"])
        self.assertIn("无法判定", result["capex_status"])

    def test_fcf_capex_does_not_become_maintenance_capex(self):
        history = [{
            "year": "2025", "profit": 100.0, "ocf": 120.0,
            "fcf_capex": 30.0, "fcf_capex_source": "财报原文四季汇总（TTM）",
        }]
        fcf = rv.analyze_free_cash_flow(history)
        owner = rv.analyze_owner_earnings(history)
        self.assertEqual(fcf["latest_fcf"], 90.0)
        self.assertEqual(fcf["latest_capex_source"], "财报原文四季汇总（TTM）")
        self.assertIsNone(owner["maintenance_capex"])


class TestQuoteTiming(unittest.TestCase):
    def test_hk_market_cap_is_converted_to_cny_with_timestamp(self):
        snap = SimpleNamespace(
            fetched_at="2026-12-03T05:01:00+00:00",
            price=340.4,
            market_cap=3095136299791.5996,
        )
        with patch.object(rv_service, "_live_snapshot", return_value=snap), \
             patch.object(rv_service.fx, "hkd_to_cny", return_value={
                 "rate": 0.85, "source": "测试汇率", "date": "2026-12-02", "is_fallback": False,
             }):
            quote = rv_service._quote_context(None, 1, "00700.HK")
        self.assertEqual(quote["quote_currency"], "HKD")
        self.assertAlmostEqual(quote["market_cap"], snap.market_cap * 0.85)
        self.assertEqual(quote["quote_as_of"], "2026-12-03 13:01")
        self.assertEqual(quote["fx_source"], "测试汇率")
        self.assertFalse(quote["quote_is_stale"])

    def test_a_share_keeps_cny_and_marks_stale_snapshot(self):
        snap = SimpleNamespace(
            fetched_at="2026-11-19T03:08:47+00:00",
            price=1453.62,
            market_cap=1817140000000.0,
        )
        with patch.object(rv_service, "_live_snapshot", return_value=snap):
            quote = rv_service._quote_context(None, 1, "600519.SH")
            snapshot = dict(snap.__dict__)
            with patch.object(rv_service, "_live_snapshot", return_value=None), \
                 patch.object(rv_service.repository, "fetch_one", return_value=snapshot):
                stale = rv_service._quote_context(None, 1, "600519.SH")
        self.assertEqual(quote["quote_currency"], "CNY")
        self.assertEqual(quote["fx_rate"], 1.0)
        self.assertAlmostEqual(quote["market_cap"], snapshot["market_cap"])
        self.assertTrue(stale["quote_is_stale"])
        self.assertEqual(stale["quote_as_of"], "2026-11-19 11:08")


if __name__ == "__main__":
    unittest.main()
