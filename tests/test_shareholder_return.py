"""股东回报按年金额对照的单测：同量纲折算、共同区间、缺失不补 0。"""

from __future__ import annotations

import unittest

from fundamental.services.shareholder_research import (
    dividend_amount_by_year,
    shareholder_return_summary,
)


def _div(year: str, cps: float, currency: str = "HKD") -> dict:
    return {"ex_date": f"{year}-06-01", "cash_per_share": cps, "currency": currency}


def _cap(change_date: str, shares: float) -> dict:
    return {"change_date": change_date, "total_shares": shares}


CAPS = [_cap("2004-01-01", 10_000_000_000), _cap("2010-01-01", 9_000_000_000)]


class DividendAmountTest(unittest.TestCase):
    def test_uses_shares_at_ex_date(self) -> None:
        """每股分红按除权日当时股本折算，不用最新股本倒推。"""
        rows, unknown = dividend_amount_by_year(
            [_div("2009", 1.0), _div("2015", 2.0)], CAPS
        )
        self.assertEqual(unknown, [])
        self.assertEqual(rows["2009"]["dividend_amount"], 10_000_000_000.0)
        self.assertEqual(rows["2015"]["dividend_amount"], 18_000_000_000.0)

    def test_missing_shares_leaves_none_not_zero(self) -> None:
        """除权日早于股本记录：金额留 None，不补 0。"""
        rows, unknown = dividend_amount_by_year([_div("2001", 1.0)], CAPS)
        self.assertEqual(unknown, ["2001-06-01"])
        self.assertIsNone(rows["2001"]["dividend_amount"])
        self.assertFalse(rows["2001"]["amount_complete"])

    def test_multiple_dividends_same_year(self) -> None:
        rows, _ = dividend_amount_by_year([_div("2020", 1.0), _div("2020", 0.5)], CAPS)
        self.assertAlmostEqual(rows["2020"]["dividend_per_share"], 1.5)
        self.assertAlmostEqual(rows["2020"]["dividend_amount"], 13_500_000_000.0)


class ReturnSummaryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.divs = [_div("2009", 1.0), _div("2010", 2.0), _div("2011", 3.0)]
        self.buyback = {
            "currency": "HKD", "is_hk_daily": True,
            "by_scheme": [
                {"as_of_date": "2010-05-01", "amount": 2_000_000_000, "cancelled_amount": None},
                {"as_of_date": "2011-05-01", "amount": 4_000_000_000, "cancelled_amount": None},
            ],
        }

    def test_amounts_are_same_unit_and_per_share_yield(self) -> None:
        """分红总额与回购金额按年并列；合计与每股回报只取共同年份。"""
        r = shareholder_return_summary(self.divs, CAPS, self.buyback, 9_000_000_000, 100.0)
        rows = {row["year"]: row for row in r["rows"]}
        # 2009 分红 100 亿，无回购披露 → 该年不给合计
        self.assertEqual(rows["2009"]["dividend_amount"], 10_000_000_000.0)
        self.assertIsNone(rows["2009"]["buyback_amount"])
        self.assertIsNone(rows["2009"]["combined_amount"])
        # 2010 分红按当年股本 90 亿 × 2 = 180 亿 + 回购 20 亿
        self.assertEqual(rows["2010"]["dividend_amount"], 18_000_000_000.0)
        self.assertEqual(rows["2010"]["buyback_amount"], 2_000_000_000.0)
        self.assertEqual(rows["2010"]["combined_amount"], 20_000_000_000.0)
        # tooltip 用：该年合计 ÷ 当前股本（90 亿股）= 2.222 港元/股，再 ÷ 现价 100
        self.assertAlmostEqual(rows["2010"]["combined_per_share_current"], 200 / 90, places=4)
        self.assertAlmostEqual(rows["2010"]["yield_on_current_price"], (200 / 90) / 100, places=6)
        self.assertIsNone(rows["2009"]["combined_per_share_current"])
        self.assertEqual(r["totals"]["common_start"], "2010")
        self.assertEqual(r["totals"]["common_end"], "2011")
        self.assertEqual(r["totals"]["common_years_count"], 2)
        self.assertEqual(r["totals"]["excluded_years"], ["2009"])
        # 回购累计按有披露的年份相加，不因个别年份无记录就整列标「不明」
        self.assertEqual(r["totals"]["buyback_amount"], 6_000_000_000.0)
        # 共同区间：分红 180+270=450 亿，回购 20+40=60 亿，合计 510 亿 / 90 亿股 = 5.667 港元
        self.assertEqual(r["totals"]["combined_amount"], 51_000_000_000.0)
        self.assertAlmostEqual(r["current"]["combined_per_share"], 510 / 90, places=4)
        self.assertAlmostEqual(r["current"]["yield_on_price"], (510 / 90) / 100, places=6)

    def test_period_yield_uses_that_year_shares_and_price(self) -> None:
        """当期回报率用该年股本与该年末股价（shareholder yield），不是末期值。"""
        # 2010 年末股本 90 亿股（2010-01-01 变动后继承），年末股价 50
        eoy = {"2010": (50.0, "2010-12-31"), "2011": (40.0, "2011-12-31")}
        r = shareholder_return_summary(
            self.divs, CAPS, self.buyback, 9_000_000_000, 100.0,
            year_end_prices=eoy,
        )
        rows = {row["year"]: row for row in r["rows"]}
        row10 = rows["2010"]
        # 当期：合计 200 亿 ÷ 当期股本 90 亿 = 2.222 元/股 ÷ 当期股价 50 = 4.44%
        self.assertAlmostEqual(row10["period_shares"], 9_000_000_000)
        self.assertEqual(row10["period_close_date"], "2010-12-31")
        self.assertAlmostEqual(row10["combined_per_share"], 200 / 90, places=4)
        self.assertAlmostEqual(row10["yield_on_period_price"], (200 / 90) / 50, places=6)
        # 末期口径仍在且数值不同（÷ 现价 100），证明两者独立计算
        self.assertAlmostEqual(row10["yield_on_current_price"], (200 / 90) / 100, places=6)
        self.assertNotAlmostEqual(
            row10["yield_on_period_price"], row10["yield_on_current_price"], places=6
        )

    def test_dividend_yield_uses_ex_date_close(self) -> None:
        """股息率 = 每股分红 ÷ 除权日收盘价；与年末价口径可不同。"""
        eoy = {"2010": (50.0, "2010-12-31"), "2011": (40.0, "2011-12-31")}
        ex = {"2010": (30.0, "2010-06-01"), "2011": (35.0, "2011-06-01")}
        so_y = {"2010": (10.0, "2010-01-04")}
        r = shareholder_return_summary(
            self.divs, CAPS, self.buyback, 9_000_000_000, 100.0,
            year_end_prices=eoy, dividend_ex_prices=ex, year_start_prices=so_y,
        )
        rows = {row["year"]: row for row in r["rows"]}
        row10 = rows["2010"]
        # 每股分红 2 元 ÷ 除权日 30 = 6.67%（不是年末价 50 的 4%）
        self.assertAlmostEqual(row10["dividend_yield"], 2.0 / 30.0, places=6)
        self.assertEqual(row10["ex_date_close"], 30.0)
        self.assertEqual(row10["year_start_close"], 10.0)
        self.assertEqual(row10["year_end_close"], 50.0)
        # 当期回报率参考价用除权日价（合计每股 200/90 ÷ 30）
        self.assertAlmostEqual(row10["yield_on_period_price"], (200 / 90) / 30, places=6)
        self.assertEqual(row10["ref_close"], 30.0)

    def test_period_yield_uses_latest_prior_shares_not_future(self) -> None:
        """当期股本向后继承最近一期，绝不拿未来股本倒推。"""
        caps = [_cap("2015-01-01", 8_000_000_000)]  # 仅 2015 有记录
        eoy = {"2010": (50.0, "2010-12-31")}
        r = shareholder_return_summary(
            [_div("2010", 1.0)], caps,
            {"currency": "HKD", "by_scheme": []},
            None, None, buyback_checked=True, year_end_prices=eoy,
        )
        row = r["rows"][0]
        # 2010 早于 2015 记录 → 当期股本无数据，回报率留空，不补 0、不用 80 亿
        self.assertIsNone(row["period_shares"])
        self.assertIsNone(row["yield_on_period_price"])

    def test_checked_no_buyback_year_counts_as_zero(self) -> None:
        """有报表但 II 部合共为空 = 已核查无回购，金额记 0 而非不明。"""
        coverage = {2010: {"announcements": 30, "with_buyback": 0,
                           "empty_reports": 30, "parse_failed": 0}}
        bb = {"currency": "HKD", "is_hk_daily": True,
              "by_scheme": [{"as_of_date": "2011-05-01", "amount": 4_000_000_000}]}
        r = shareholder_return_summary(
            self.divs, CAPS, bb, 9_000_000_000, 100.0, buyback_coverage=coverage
        )
        row = next(x for x in r["rows"] if x["year"] == "2010")
        self.assertEqual(row["buyback_amount"], 0.0)
        self.assertEqual(row["buyback_status"], "checked_no_buyback")
        self.assertIsNotNone(row["combined_amount"])

    def test_a_share_checked_no_buyback_counts_as_zero(self) -> None:
        """A 股已跑过回购采集：无回购方案的年份记 0，合计能算。"""
        bb = {"currency": "HKD",
              "by_scheme": [{"as_of_date": "2011-05-01", "cancelled_amount": 4_000_000_000}]}
        r = shareholder_return_summary(
            self.divs, CAPS, bb, 9_000_000_000, 100.0, buyback_checked=True
        )
        row = next(x for x in r["rows"] if x["year"] == "2009")
        self.assertEqual(row["buyback_amount"], 0.0)
        self.assertEqual(row["buyback_status"], "checked_no_buyback")
        self.assertIsNotNone(row["combined_amount"])

    def test_a_share_unchecked_no_buyback_stays_unknown(self) -> None:
        """A 股未跑回购采集：无数据年份必须留空，不能伪装成零回购。"""
        bb = {"currency": "HKD",
              "by_scheme": [{"as_of_date": "2011-05-01", "cancelled_amount": 4_000_000_000}]}
        r = shareholder_return_summary(
            self.divs, CAPS, bb, 9_000_000_000, 100.0, buyback_checked=False
        )
        row = next(x for x in r["rows"] if x["year"] == "2009")
        self.assertIsNone(row["buyback_amount"])
        self.assertEqual(row["buyback_status"], "no_disclosure")

    def test_no_report_year_stays_unknown(self) -> None:
        """一份报表都检索不到，不能当成零回购。"""
        coverage = {2010: {"announcements": 0, "with_buyback": 0, "parse_failed": 0}}
        bb = {"currency": "HKD", "is_hk_daily": True,
              "by_scheme": [{"as_of_date": "2011-05-01", "amount": 4_000_000_000}]}
        r = shareholder_return_summary(
            self.divs, CAPS, bb, 9_000_000_000, 100.0, buyback_coverage=coverage
        )
        row = next(x for x in r["rows"] if x["year"] == "2010")
        self.assertIsNone(row["buyback_amount"])
        self.assertEqual(row["buyback_status"], "no_disclosure")

    def test_parse_failure_stays_unknown(self) -> None:
        """有解析失败就不宣称已核查完毕。"""
        coverage = {2010: {"announcements": 30, "with_buyback": 0, "parse_failed": 2}}
        bb = {"currency": "HKD", "is_hk_daily": True,
              "by_scheme": [{"as_of_date": "2011-05-01", "amount": 4_000_000_000}]}
        r = shareholder_return_summary(
            self.divs, CAPS, bb, 9_000_000_000, 100.0, buyback_coverage=coverage
        )
        row = next(x for x in r["rows"] if x["year"] == "2010")
        self.assertIsNone(row["buyback_amount"])
        self.assertEqual(row["buyback_status"], "incomplete")

    def test_mixed_currency_refuses_sum(self) -> None:
        """分红与回购币种不同，金额不相加、每股回报不给数。"""
        divs = [_div("2010", 1.0, currency="CNY")]
        r = shareholder_return_summary(divs, CAPS, self.buyback, 9_000_000_000, 100.0)
        self.assertIsNone(r["totals"]["combined_amount"])
        self.assertIsNone(r["current"]["combined_per_share"])
        self.assertIn("币种不一致", r["note"])

    def test_missing_current_shares_leaves_per_share_none(self) -> None:
        """当前股本不明，不拿别的年份股本硬算每股回报。"""
        r = shareholder_return_summary(self.divs, CAPS, self.buyback, None, 100.0)
        self.assertIsNotNone(r["totals"]["combined_amount"])
        self.assertIsNone(r["current"]["combined_per_share"])
        self.assertIsNone(r["current"]["yield_on_price"])

    def test_a_share_uses_cancelled_amount_only(self) -> None:
        """A 股按方案归并，只取明确披露的注销金额。"""
        bb = {
            "currency": "CNY", "is_hk_daily": False,
            "by_scheme": [
                {"as_of_date": "2010-05-01", "amount": 9_000_000_000, "cancelled_amount": None},
                {"as_of_date": "2011-05-01", "amount": 8_000_000_000, "cancelled_amount": 3_000_000_000},
            ],
        }
        divs = [_div(y, c, currency="CNY") for y, c in (("2009", 1.0), ("2010", 2.0), ("2011", 3.0))]
        r = shareholder_return_summary(divs, CAPS, bb, 9_000_000_000, 100.0)
        rows = {row["year"]: row for row in r["rows"]}
        self.assertIsNone(rows["2010"]["buyback_amount"])
        self.assertEqual(rows["2011"]["buyback_amount"], 3_000_000_000.0)


if __name__ == "__main__":
    unittest.main()
