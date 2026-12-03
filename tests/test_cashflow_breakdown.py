"""现金流量表拆解：单季/累计、时点余额、现金桥与口径隔离。"""

from __future__ import annotations

import unittest

from fundamental.analysis.cashflow_breakdown import build_cashflow_breakdown


def row(date: str, code: str, value: float, name: str = "") -> dict:
    return {
        "report_date": date, "report_type": "", "statement_type": "cashflow",
        "item_code": code, "item_name": name or code, "item_value": value,
    }


class CashflowBreakdownTest(unittest.TestCase):
    def test_a_share_single_and_balance_not_differenced(self) -> None:
        rows = []
        for date, ocf, end in (
            ("2025-03-31", 100, 2010), ("2025-06-30", 400, 2020),
            ("2025-09-30", 700, 2050), ("2025-12-31", 1000, 2100),
            ("2026-03-31", 300, 2400),
        ):
            rows += [
                row(date, "NETCASH_OPERATE", ocf),
                row(date, "END_CCE", end),
            ]
        v = build_cashflow_breakdown(rows)
        self.assertEqual(
            v["labels"],
            ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31"],
        )
        ocf = next(i for i in v["sections"]["operating"]["items"]
                   if i["name"] == "经营活动现金流量净额")
        balance = next(i for i in v["sections"]["cash"]["items"]
                       if i["name"] == "期末现金及现金等价物余额")
        self.assertEqual(ocf["values"], [100, 400, 700, 1000, 300])
        self.assertEqual(ocf["single_values"], [100, 300, 300, 300, 300])
        # 时点余额没有单季差分值，不能把累计数当成单季流量。
        self.assertEqual(balance["values"], [2010, 2020, 2050, 2100, 2400])
        self.assertEqual(balance["single_values"], [None, None, None, None, None])

    def test_a_share_fx_derived_from_official_net_change(self) -> None:
        rows = []
        for date, ocf, invest, finance, change, begin, end in (
            ("2025-09-30", 700, -100, -200, 420, 100, 520),
            ("2025-12-31", 1000, -200, -300, 550, 100, 650),
        ):
            rows += [
                row(date, "NETCASH_OPERATE", ocf),
                row(date, "NETCASH_INVEST", invest),
                row(date, "NETCASH_FINANCE", finance),
                row(date, "CCE_ADD", change),
                row(date, "BEGIN_CCE", begin),
                row(date, "END_CCE", end),
            ]
        v = build_cashflow_breakdown(rows)
        fx = next(i for i in v["sections"]["cash"]["items"]
                  if i["name"] == "汇率变动对现金的影响")
        self.assertEqual(fx["latest"], 50)  # 550-1000+200+300
        self.assertEqual(fx["single_values"], [None, 30.0])  # Q4 单季 = 50 - 20
        self.assertEqual(fx["source_label"], "代码推导（净增加额−经营−投资−筹资）")
        self.assertEqual(v["cash_bridge"]["steps"][-1]["diff"], 0)
        self.assertEqual(v["single_cash_bridge"]["steps"][-1]["diff"], 0)
        self.assertTrue(next(r for r in v["section_reconciliation"]
                             if r["section"] == "cash")["aligned"])

    def test_hk_extracted_balances_and_single_bridge(self) -> None:
        rows = [
            row("2025-12-31", "NETCASH_OPERATE", 1000),
            row("2025-12-31", "NETCASH_INVEST", -400),
            row("2025-12-31", "NETCASH_FINANCE", -200),
        ]
        extracted = [
            {"field_code": "CCE_ADD", "report_date": "2025-12-31",
             "report_type": "FY", "value_cny": 400},
            {"field_code": "FX_EFFECT", "report_date": "2025-12-31",
             "report_type": "FY", "value_cny": -50},
            {"field_code": "BEGIN_CCE", "report_date": "2025-12-31",
             "report_type": "FY", "value_cny": 1500},
            {"field_code": "END_CCE", "report_date": "2025-12-31",
             "report_type": "FY", "value_cny": 1850},
        ]
        v = build_cashflow_breakdown(rows, currency="HKD", extracted_rows=extracted)
        begin = next(i for i in v["sections"]["cash"]["items"]
                     if i["name"] == "期初现金及现金等价物余额")
        self.assertEqual(begin["values"], [1500])
        self.assertEqual(begin["source_label"], "财报原文简明现金流量表·时点余额")
        steps = v["cash_bridge"]["steps"]
        self.assertEqual(steps[0]["name"], "期初现金")
        self.assertEqual(steps[-1]["name"], "期末现金")
        self.assertEqual(steps[-1]["diff"], 0)
        # 腾讯净增加额不含汇率影响；单季桥不能用它校验含汇率的流量和。
        single = v["single_cash_bridge"]["steps"]
        self.assertNotIn("汇率影响", [s["name"] for s in single])

    def test_fcf_sources_are_not_mixed(self) -> None:
        rows = [
            row("2025-12-31", "NETCASH_OPERATE", 1000),
            row("2025-12-31", "CONSTRUCT_LONG_ASSET", 300),
        ]
        computed = build_cashflow_breakdown(rows)
        fcf = next(i for i in computed["sections"]["supplement"]["items"]
                   if "自由现金流" in i["name"])
        self.assertEqual(fcf["latest"], 700)
        self.assertEqual(fcf["source_label"], "代码计算（OCF−资本开支）")

        extracted = [
            {"field_code": "FCF_DISCLOSED", "report_date": "2025-12-31",
             "report_type": "FY", "value_cny": 640},
        ]
        hk = build_cashflow_breakdown(rows, currency="HKD", extracted_rows=extracted)
        names = [i["name"] for i in hk["sections"]["supplement"]["items"]]
        self.assertIn("自由现金流（公司披露）", names)
        self.assertNotIn("自由现金流（OCF−资本开支）", names)

    def test_hk_disclosed_fcf_year_is_sum_of_quarters_not_fy_row(self) -> None:
        extracted = [
            {"field_code": "FCF_DISCLOSED", "report_date": date,
             "report_type": report_type, "value_cny": value}
            for date, report_type, value in (
                ("2025-03-31", "Q1", 100.0),
                ("2025-06-30", "H1", 200.0),
                ("2025-09-30", "Q3", 300.0),
                ("2025-12-31", "FY", 400.0),  # FY 行只是 Q4，不是全年
                ("2026-03-31", "Q1", 50.0),
                ("2026-06-30", "H1", 60.0),
            )
        ]
        v = build_cashflow_breakdown([], currency="HKD", extracted_rows=extracted)
        fcf = next(i for i in v["sections"]["supplement"]["items"]
                   if i["name"] == "自由现金流（公司披露）")
        by_year = dict(zip(v["year_labels"], fcf["yearly_values"]))
        quarters = dict(zip(v["year_labels"], fcf["yearly_quarters"]))
        self.assertEqual(by_year["2025年"], 1000.0)
        self.assertEqual(by_year["2026年"], 110.0)
        self.assertEqual(quarters["2025年"], 4)
        self.assertEqual(quarters["2026年"], 2)


if __name__ == "__main__":
    unittest.main()
