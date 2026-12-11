"""利润表拆解计算层回归测试：口径、去重、利润桥对账。"""

from __future__ import annotations

import unittest

from fundamental.analysis.income_breakdown import build_income_breakdown


def row(date: str, code: str, value: float, name: str | None = None) -> dict:
    return {
        "report_date": date,
        "report_type": "Q3",
        "statement_type": "income",
        "item_code": code,
        "item_name": name or code,
        "item_value": value,
    }


class IncomeBreakdownTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rows: list[dict] = []
        for date, revenue, cost, tax, other, inv, op, profit, income_tax, net, parent, minority in [
            ("2024-03-31", 100, 40, 5, 1, 2, 58, 58, 13, 45, 43, 2),
            ("2024-06-30", 220, 90, 10, 2, 4, 126, 126, 28, 98, 94, 4),
            ("2024-09-30", 350, 140, 16, 3, 6, 203, 203, 47, 156, 150, 6),
            ("2024-12-31", 500, 200, 22, 4, 8, 290, 290, 68, 222, 214, 8),
            ("2025-03-31", 120, 50, 6, 1, 2, 67, 67, 15, 52, 50, 2),
        ]:
            self.rows.extend([
                row(date, "TOTAL_OPERATE_INCOME", revenue),
                row(date, "OPERATE_INCOME", revenue),
                row(date, "TOTAL_OPERATE_COST", cost + tax),
                row(date, "OPERATE_COST", cost),
                row(date, "OPERATE_TAX_ADD", tax),
                row(date, "OTHER_INCOME", other),
                row(date, "INVEST_INCOME", inv),
                row(date, "OPERATE_PROFIT", op),
                row(date, "TOTAL_PROFIT", profit),
                row(date, "INCOME_TAX", income_tax),
                row(date, "NETPROFIT", net),
                row(date, "PARENT_NETPROFIT", parent),
                row(date, "MINORITY_INTEREST", minority),
            ])

    def test_single_quarter_diff(self) -> None:
        v = build_income_breakdown(self.rows)
        net = next(t for t in v["totals"] if t["name"] == "净利润")
        self.assertEqual(net["values"][-1], 52)
        # 2025Q1 是 Q1 累计，单季值等于累计值；2024 各季由差分得到。
        self.assertEqual(net["single_values"][-1], 52)
        self.assertEqual(net["single_values"][0], 45)
        self.assertEqual(net["single_values"][1], 98 - 45)
        self.assertEqual(net["single_values"][3], 222 - 156)

    def test_yearly_takes_last_cumulative(self) -> None:
        v = build_income_breakdown(self.rows)
        net = next(t for t in v["totals"] if t["name"] == "净利润")
        self.assertEqual(net["yearly_values"][0], 222)  # 2024 年报累计，非四单季相加
        self.assertEqual(net["yearly_quarters"][0], 4)

    def test_gross_profit_computed_for_a_share(self) -> None:
        v = build_income_breakdown(self.rows)
        gross = next(t for t in v["totals"] if t["name"] == "毛利")
        self.assertEqual(gross["latest"], 70)  # 120 − 50
        self.assertEqual(gross["source_label"] if "source_label" in gross else "代码计算值", "代码计算值")

    def test_profit_bridge_reconciles(self) -> None:
        v = build_income_breakdown(self.rows)
        for bridge in (v["profit_bridge"], v["single_profit_bridge"]):
            for step in bridge["steps"]:
                if step["kind"] == "check":
                    self.assertAlmostEqual(step["diff"] or 0, 0, places=6, msg=step["name"])

    def test_no_double_count_joint_venture(self) -> None:
        rows = list(self.rows) + [row("2025-03-31", "INVEST_JOINT_INCOME", 2)]
        v = build_income_breakdown(rows)
        for step in v["profit_bridge"]["steps"]:
            self.assertNotEqual(step["name"], "联营合营投资收益")

    def test_nonrecurring_derived(self) -> None:
        rows = list(self.rows) + [row("2025-03-31", "DEDUCT_PARENT_NETPROFIT", 48)]
        v = build_income_breakdown(self.rows + rows)
        item = next(i for i in v["sections"]["tax_profit"]["items"] if i["name"] == "非经常性损益")
        self.assertEqual(item["latest"], 2)  # 归母 50 − 扣非 48

    def test_negative_expense_not_in_pie(self) -> None:
        rows = list(self.rows) + [row("2025-03-31", "FINANCE_EXPENSE", -10)]
        v = build_income_breakdown(rows)
        for item in v["pie"]["expense_structure"]:
            self.assertGreater(item["value"], 0)

    def test_pie_keeps_cumulative_and_single_separate(self) -> None:
        v = build_income_breakdown(self.rows)
        pie = v["pie"]
        parent_cum = next(x for x in pie["cumulative"]["netprofit_attribution"]
                          if x["name"] == "归母净利润")["value"]
        parent_single = next(x for x in pie["single"]["netprofit_attribution"]
                             if x["name"] == "归母净利润")["value"]
        # 累计最新 50；单季最新也是 50（Q1），但两套来自不同序列，不再互相回退。
        self.assertEqual(parent_cum, 50)
        self.assertEqual(parent_single, 50)
        self.assertEqual(pie["cumulative"]["basis"], "年初至今累计值")
        self.assertEqual(pie["single"]["basis"], "差分单季值")
        self.assertEqual(pie["cumulative"]["period"], v["current_period"])
        self.assertIsNotNone(pie["single"]["period"])
        self.assertTrue(pie["single"]["available"])

    def test_pie_single_disabled_when_bridge_unusable(self) -> None:
        rows = [
            {**r, "item_value": 30}
            if r["report_date"] == "2024-06-30"
            and r["item_code"] in ("OPERATE_COST", "TOTAL_OPERATE_COST") else r
            for r in self.rows
        ]
        v = build_income_breakdown(rows)
        self.assertFalse(v["single_profit_bridge"]["available"])
        self.assertFalse(v["pie"]["single"]["available"])
        # 单季不可用时，默认字段（累计口径）仍有值供前端回退。
        self.assertTrue(v["pie"]["netprofit_attribution"])

    def test_a_share_depreciation_from_cashflow(self) -> None:
        cashflow = [
            {"report_date": date, "statement_type": "cashflow", "item_code": code,
             "item_name": name, "item_value": round(value * factor, 2)}
            for date, value in (("2024-12-31", 30), ("2025-03-31", 10))
            for code, name, factor in (("FA_IR_DEPR", "固定资产/油气资产/生产性生物资产折旧", 1),
                                       ("IA_AMORTIZE", "无形资产摊销", 1 / 3))
        ]
        v = build_income_breakdown(self.rows + cashflow)
        sup = v["sections"]["supplement"]
        self.assertFalse(sup["summable"])
        self.assertIsNone(sup["total"][-1])  # EBITDA 与折旧不可相加，不能给假合计
        dep = next(i for i in sup["items"] if i["name"] == "固定资产折旧")
        self.assertEqual(dep["latest"], 10)
        self.assertEqual(dep["latest_single_date"], "2025-03-31")
        self.assertEqual(dep["source_label"], "现金流量表科目")
        total = next(i for i in sup["items"] if i["name"] == "折旧与摊销合计（现金流）")
        self.assertAlmostEqual(total["latest"], 10 + 10 / 3, places=2)

    def test_hk_extracted_single_and_cumulative_separated(self) -> None:
        rows = [
            row("2024-12-31", "OPERATE_INCOME", 1000, "营运收入"),
            row("2025-03-31", "OPERATE_INCOME", 300, "营运收入"),
        ]
        extracted = [
            {"field_code": "HK_EBITDA", "report_date": "2024-12-31",
             "report_type": "FY", "value_cny": 1000},
            {"field_code": "HK_EBITDA", "report_date": "2024-12-31",
             "report_type": "Q4_SINGLE", "value_cny": 300},
            {"field_code": "HK_EBITDA", "report_date": "2025-03-31",
             "report_type": "Q1_SINGLE", "value_cny": 260},
            {"field_code": "HK_RND_EXPENSE", "report_date": "2024-12-31",
             "report_type": "FY", "value_cny": 400},
            {"field_code": "HK_RND_EXPENSE", "report_date": "2025-03-31",
             "report_type": "Q1_SINGLE", "value_cny": 90},
        ]
        v = build_income_breakdown(rows, currency="HKD", extracted_rows=extracted)
        item = next(i for i in v["sections"]["supplement"]["items"] if i["name"] == "EBITDA")
        self.assertEqual(item["values"], [1000, 260])  # FY 累计未被单季覆盖
        self.assertEqual(item["single_values"], [300, 260])
        yearly = dict(zip(v["year_labels"], item["yearly_values"]))
        self.assertEqual(yearly["2024年"], 1000)
        self.assertIsNone(yearly["2025年"])  # 未披露 FY，不用 Q1 冒充全年
        rnd = next(i for i in v["sections"]["supplement"]["items"]
                   if i["name"] == "研发开支（财报附注披露）")
        self.assertEqual(rnd["values"], [400, 90])
        self.assertEqual(rnd["single_values"], [None, 90])
        self.assertEqual(rnd["source_label"], "财报附注原文披露")

    def test_monotonic_series_keeps_single_bridge(self) -> None:
        v = build_income_breakdown(self.rows)
        self.assertTrue(v["single_profit_bridge"]["available"])
        cost = next(i for i in v["sections"]["revenue"]["items"] if i["name"] == "营业成本")
        self.assertTrue(cost["single_reliable"])

    def test_cumulative_drop_disables_single_bridge(self) -> None:
        rows = [
            {**r, "item_value": 30}
            if r["report_date"] == "2024-06-30"
            and r["item_code"] in ("OPERATE_COST", "TOTAL_OPERATE_COST") else r
            for r in self.rows
        ]
        v = build_income_breakdown(rows)
        bridge = v["single_profit_bridge"]
        self.assertFalse(bridge["available"])
        self.assertIn("营业总成本", bridge["unreliable_steps"])
        cost = next(i for i in v["sections"]["revenue"]["items"] if i["name"] == "营业成本")
        self.assertIn("累计值下降", cost["single_reliability_note"])
        self.assertTrue(v["profit_bridge"]["available"])  # 累计桥仍可用

    def test_alias_switch_disables_single_value(self) -> None:
        rows = [
            row("2025-03-31", "OTHER_CODE", 10, "溢利其他项目"),
            row("2025-06-30", "004011997", 20),
            row("2025-09-30", "004011997", 30),
        ]
        v = build_income_breakdown(rows, currency="HKD")
        item = next(i for i in v["sections"]["other_income"]["items"] if i["name"] == "其他经营项目")
        self.assertFalse(item["single_reliable"])
        self.assertIn("累计来源科目变更", item["single_reliability_note"])

    def test_hk_aliases_normalized(self) -> None:
        rows = [
            row("2025-06-30", "004001999", 1000, "营运收入"),
            row("2025-06-30", "OPERATE_INCOME", 1000, "营运收入"),
            row("2025-06-30", "004007999", 400, "毛利"),
            row("2025-06-30", "004010999", 200, "经营溢利"),
            row("2025-06-30", "004011999", 210, "除税前溢利"),
            row("2025-06-30", "004012999", 160, "除税后溢利"),
            row("2025-06-30", "004025002", 150, "股东应占溢利"),
            row("2025-06-30", "004025001", 10, "少数股东损益"),
            row("2025-06-30", "004012001", 50, "税项"),
        ]
        v = build_income_breakdown(rows, currency="HKD")
        revenue = next(t for t in v["totals"] if t["name"] == "营业收入")
        self.assertEqual(revenue["latest"], 1000)  # 两条同义记录不重复加总
        gross = next(t for t in v["totals"] if t["name"] == "毛利")
        self.assertEqual(gross["latest"], 400)  # 港股直接披露，不重新计算


if __name__ == "__main__":
    unittest.main()
