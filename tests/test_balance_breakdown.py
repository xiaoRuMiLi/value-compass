"""资产负债表拆解纯计算单测：去重、占比、同比、投资归类。"""

from __future__ import annotations

import unittest

from fundamental.analysis.balance_breakdown import (
    aggregate_fcf_yearly,
    aggregate_item_yearly,
    build_balance_breakdown,
    cumulative_to_single_quarter,
    yearly_labels_from,
)


def _row(date: str, name: str, value: float, stmt: str = "balance") -> dict:
    return {"report_date": date, "item_name": name, "item_value": value, "statement_type": stmt}


class AShareAliasTest(unittest.TestCase):
    """A 股科目名与港股不同，靠标准码兜底；防止商誉等科目再次被判为空。"""

    def test_a_share_aliases_resolve(self) -> None:
        rows = [
            _row("2025-12-31", "资产总计", 1000),
            _row("2025-12-31", "商誉", 5),
            _row("2025-12-31", "合同负债", 80),
            _row("2025-12-31", "一年内到期的非流动负债", 12),
            _row("2025-12-31", "资本公积", 26),
            _row("2025-12-31", "盈余公积", 42),
            _row("2025-12-31", "未分配利润", 70),
            _row("2025-12-31", "预付款项", 3),
        ]
        result = build_balance_breakdown(rows)
        items = {i["name"]: i for s in result["sections"].values() for i in s["items"]}
        for name, expected in [
            ("商誉", 5), ("合同负债", 80), ("一年内到期的非流动负债", 12),
            ("股本溢价", 26), ("储备", 42), ("保留溢利", 70),
        ]:
            self.assertIsNotNone(items[name]["latest"], f"{name} 不应为空")
            self.assertAlmostEqual(items[name]["latest"], expected)
        # 预付款项归入流动资产而非非流动资产
        self.assertIn("预付款项", [i["name"] for i in result["sections"]["assets_current"]["items"]])
        self.assertNotIn("预付款项", [i["name"] for i in result["sections"]["assets_noncurrent"]["items"]])

    def test_standard_code_only_alias(self) -> None:
        """只有标准码（无中文名）时也能命中，验证 code 索引生效。"""
        rows = [_row("2025-12-31", "GOODWILL", 7)]
        result = build_balance_breakdown(rows)
        goodwill = next(
            i for s in result["sections"].values() for i in s["items"] if i["name"] == "商誉"
        )
        self.assertEqual(goodwill["latest"], 7)

    def test_hk_ppe_and_a_share_fixed_plus_oil_gas_are_comparable(self) -> None:
        """港股 PP&E 含油气资产，A 股拆两行；合并后时序不得出现假断层。"""
        def row(date: str, name: str, code: str, value: float) -> dict:
            return {
                "report_date": date, "item_name": name, "item_code": code,
                "item_value": value, "statement_type": "balance",
            }

        rows = [
            row("2017-12-31", "物业厂房及设备", "FIXED_ASSET", 3958.68),
            row("2018-12-31", "固定资产", "FIXED_ASSET", 22.94),
            row("2018-12-31", "油气资产", "OIL_GAS_ASSET", 4097.06),
        ]
        result = build_balance_breakdown(rows, currency="CNY")
        ppe = next(
            i for i in result["sections"]["assets_noncurrent"]["items"]
            if i["name"] == "物业厂房及设备"
        )
        self.assertEqual(len(ppe["values"]), 2)
        self.assertAlmostEqual(ppe["values"][0], 3958.68)
        self.assertAlmostEqual(ppe["values"][1], 4120.0)
        self.assertIn("固定资产+油气资产", ppe["caliber_note"])


class BalanceBreakdownTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [
            _row("2024-12-31", "总资产", 1000),
            _row("2025-12-31", "总资产", 1200),
            _row("2024-12-31", "流动资产合计", 400),
            _row("2025-12-31", "流动资产合计", 480),
            # 联营公司权益：数字码与语义码同值，不能重复加总
            _row("2024-12-31", "联营公司权益", 100),
            _row("2024-12-31", "LONG_EQUITY_INVEST", 100),
            _row("2025-12-31", "联营公司权益", 150),
            _row("2025-12-31", "LONG_EQUITY_INVEST", 150),
            # 公允价值投资
            _row("2024-12-31", "指定以公允价值记账之金融资产", 200),
            _row("2025-12-31", "指定以公允价值记账之金融资产", 240),
            # 非流动负债
            _row("2025-12-31", "长期贷款", 300),
        ]

    def test_labels_sorted(self) -> None:
        result = build_balance_breakdown(self.rows)
        self.assertEqual(result["labels"], ["2024-12-31", "2025-12-31"])

    def test_dedup_alias_no_double_count(self) -> None:
        result = build_balance_breakdown(self.rows)
        assoc = next(
            i for i in result["sections"]["assets_noncurrent"]["items"] if i["name"] == "联营公司权益"
        )
        self.assertEqual(assoc["values"], [100, 150])
        self.assertEqual(assoc["latest"], 150)

    def test_share_and_yoy(self) -> None:
        result = build_balance_breakdown(self.rows)
        assoc = next(
            i for i in result["sections"]["assets_noncurrent"]["items"] if i["name"] == "联营公司权益"
        )
        # 150 / 1200 = 12.5%；同比 150/100-1 = 50%
        self.assertEqual(assoc["share_of_assets"], 12.5)
        self.assertEqual(assoc["yoy"], 50.0)

    def test_investment_class_equity_method(self) -> None:
        result = build_balance_breakdown(self.rows)
        eq = next(c for c in result["investment_classes"] if c["key"] == "equity_method")
        self.assertEqual(eq["values"], [100, 150])
        self.assertEqual(eq["latest"], 150)

    def test_investment_class_fair_value(self) -> None:
        result = build_balance_breakdown(self.rows)
        fv = next(c for c in result["investment_classes"] if c["key"] == "fair_value")
        self.assertEqual(fv["values"], [200, 240])

    def test_missing_item_marked(self) -> None:
        result = build_balance_breakdown(self.rows)
        missing = [
            i for i in result["sections"]["liabilities_current"]["items"] if i["latest"] is None
        ]
        self.assertTrue(len(missing) > 0)  # 前端据此提示"财报未单列"

    def test_investment_children_from_statement_items(self) -> None:
        """类别下挂主表独立科目子项，每项带自己的期次与来源。"""
        result = build_balance_breakdown(self.rows)
        eq = next(c for c in result["investment_classes"] if c["key"] == "equity_method")
        names = [c["name"] for c in eq["children"]]
        # 「其他投资（权益法核算的投资）」是阿里专属别名，样本中无值仍保留子项占位，
        # 前端会按 display_latest 过滤，不显示全空项。
        self.assertEqual(
            names, ["其他投资（权益法核算的投资）", "联营公司权益", "合营公司权益",
                    "于联营公司可赎回工具的投资"]
        )
        associate = next(c for c in eq["children"] if c["name"] == "联营公司权益")
        self.assertEqual(associate["latest"], 150)
        self.assertEqual(associate["latest_date"], "2025-12-31")
        self.assertEqual(associate["source"], "statement")
        self.assertEqual(associate["source_label"], "财报主表科目")

        deposit = next(c for c in result["investment_classes"] if c["key"] == "deposit")
        self.assertEqual(
            [c["name"] for c in deposit["children"]], ["短期存款", "中长期存款"]
        )

    def test_ali_investment_aliases_classified(self) -> None:
        """阿里三科目按年报核对的经济含义归类，且不影响既有科目。"""
        rows = self.rows + [
            _row("2025-12-31", "短期投资", 2350),
            _row("2025-12-31", "证券投资", 4030),
            _row("2025-12-31", "其他投资", 1925),
        ]
        result = build_balance_breakdown(rows)
        classes = {c["key"]: c for c in result["investment_classes"]}
        # 其他投资=权益法、证券投资=公允价值、短期投资=短期投资类
        self.assertEqual(classes["equity_method"]["latest"], 1925 + 150)
        self.assertEqual(classes["fair_value"]["latest"], 4030 + 240)
        self.assertEqual(classes["short_invest"]["latest"], 2350)
        short_child = next(c for c in classes["short_invest"]["children"] if c["name"] == "短期投资")
        self.assertEqual(short_child["latest"], 2350)
        self.assertEqual(short_child["source"], "statement")

    def test_child_latest_date_tracks_last_available_period(self) -> None:
        """子项最新值若非最新报告期，期次要如实标注，不能冒充当期。"""
        rows = list(self.rows) + [
            _row("2024-12-31", "合营公司权益", 80),  # 2025 年报未单列合营
        ]
        result = build_balance_breakdown(rows)
        eq = next(c for c in result["investment_classes"] if c["key"] == "equity_method")
        joint = next(c for c in eq["children"] if c["name"] == "合营公司权益")
        self.assertEqual(joint["latest"], 80)
        self.assertEqual(joint["latest_date"], "2024-12-31")

    def test_display_value_current_then_recent_annual_only(self) -> None:
        """展示值当期优先；当期无值只退到最近年报，更早数据不进展示。"""
        result = build_balance_breakdown(self.rows)
        self.assertEqual(result["current_period"], "2025-12-31")
        self.assertEqual(result["recent_annual_period"], "2025-12-31")
        eq = next(c for c in result["investment_classes"] if c["key"] == "equity_method")
        associate = next(c for c in eq["children"] if c["name"] == "联营公司权益")
        self.assertEqual(associate["period_group"], "current")
        self.assertEqual(associate["display_latest"], 150)
        self.assertEqual(associate["display_date"], "2025-12-31")
        self.assertEqual(associate["display_share_of_assets"], 12.5)
        joint = next(c for c in eq["children"] if c["name"] == "合营公司权益")
        self.assertEqual(joint["period_group"], "older")
        self.assertIsNone(joint["display_latest"])

    def test_recent_annual_fallback_when_current_is_quarter(self) -> None:
        """当期是季报且该科目未披露时，才补最近一期年报，并标注期次。"""
        rows = [
            _row("2025-12-31", "总资产", 1000),
            _row("2026-09-30", "总资产", 1100),
            _row("2025-12-31", "合营公司权益", 80),  # 2026Q3 未单列
        ]
        result = build_balance_breakdown(rows)
        self.assertEqual(result["current_period"], "2026-09-30")
        self.assertEqual(result["recent_annual_period"], "2025-12-31")
        eq = next(c for c in result["investment_classes"] if c["key"] == "equity_method")
        joint = next(c for c in eq["children"] if c["name"] == "合营公司权益")
        self.assertEqual(joint["period_group"], "recent_annual")
        self.assertEqual(joint["display_latest"], 80)
        self.assertEqual(joint["display_date"], "2025-12-31")

    def test_yearly_series_exposed_for_detail_modal(self) -> None:
        result = build_balance_breakdown(self.rows)
        self.assertEqual(result["year_labels"], ["2024年", "2025年"])
        assoc = next(
            i for i in result["sections"]["assets_noncurrent"]["items"] if i["name"] == "联营公司权益"
        )
        self.assertEqual(assoc["yearly_values"], [100, 150])

    def test_empty_rows(self) -> None:
        result = build_balance_breakdown([])
        self.assertEqual(result["labels"], [])
        self.assertTrue(any("尚未入库" in n for n in result["notes"]))


class YearlyItemTest(unittest.TestCase):
    def test_point_in_time_value_takes_last_available_period_not_sum(self) -> None:
        labels = ["2024-03-31", "2024-06-30", "2024-12-31", "2025-06-30", "2025-12-31"]
        series = [100.0, 110.0, None, 200.0, 230.0]
        year_labels = yearly_labels_from(labels)
        self.assertEqual(year_labels, ["2024年", "2025年"])
        # 资产负债表是时点值：2024 取 6-30 的 110，不累加 100+110；缺年报不硬凑
        self.assertEqual(aggregate_item_yearly(labels, series, year_labels), [110.0, 230.0])

    def test_missing_year_is_none(self) -> None:
        labels = ["2024-12-31", "2026-12-31"]
        year_labels = ["2024年", "2025年", "2026年"]
        self.assertEqual(
            aggregate_item_yearly(labels, [10.0, 30.0], year_labels), [10.0, None, 30.0]
        )


class OcfSingleQuarterTest(unittest.TestCase):
    def test_cumulative_diff_to_single_quarter(self) -> None:
        labels = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]
        cumulative = [768.89, 1512.65, 2365.77, 3030.52]
        result = cumulative_to_single_quarter(labels, cumulative)
        # Q1 直接取累计；Q2/Q3/Q4 为相邻差分
        self.assertEqual(result[0], 768.89)
        self.assertEqual(result[1], 743.76)   # 1512.65-768.89
        self.assertEqual(result[2], 853.12)   # 2365.77-1512.65
        self.assertEqual(result[3], 664.75)   # 3030.52-2365.77

    def test_missing_base_returns_none_not_zero(self) -> None:
        labels = ["2025-03-31", "2025-06-30", "2025-09-30"]
        result = cumulative_to_single_quarter(labels, [None, 500.0, 900.0])
        self.assertIsNone(result[0])
        self.assertIsNone(result[1])  # 缺 Q1 基数，不硬凑
        self.assertEqual(result[2], 400.0)


class FcfYearlyTest(unittest.TestCase):
    def test_fcf_single_quarters_summed_ocf_takes_year_end_cumulative(self) -> None:
        labels = [
            "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31",
            "2026-03-31", "2026-06-30",
        ]
        # FCF 单季值；OCF 年内累计（Q1→H1→前三季→全年）
        fcf = [100.0, 200.0, 150.0, 250.0, 120.0, None]
        ocf = [300.0, 700.0, 1100.0, 1600.0, 400.0, 900.0]
        result = aggregate_fcf_yearly(labels, fcf, ocf)
        self.assertEqual(result["labels"], ["2025年", "2026年"])
        self.assertEqual(result["values"], [700.0, 120.0])  # 2025 四季相加；2026 只有 Q1
        self.assertEqual(result["ocf"], [1600.0, 900.0])    # 取各年最后一个有值期（年末累计）
        self.assertEqual(result["fcf_quarters"], [4, 1])    # 标注参与求和的季度数

    def test_missing_fcf_quarter_keeps_partial_sum_and_count(self) -> None:
        labels = ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31"]
        result = aggregate_fcf_yearly(labels, [100.0, None, None, 200.0], [None] * 4)
        self.assertEqual(result["values"], [300.0])
        self.assertEqual(result["fcf_quarters"], [2])
        self.assertIsNone(result["ocf"][0])  # 无 OCF 不编造

    def test_annual_full_value_overrides_quarter_sum(self) -> None:
        """只披露年度现金流的标的（中海油）：全年值直接采用，季度数标 4。"""
        labels = ["2025-06-30", "2025-12-31"]  # 单季 FCF 序列为空（annual_only）
        annual_full = {"2025": 974.87}
        result = aggregate_fcf_yearly(labels, [None, None], [None, 2090.42], annual_full)
        self.assertEqual(result["values"], [974.87])
        self.assertEqual(result["fcf_quarters"], [4])  # 完整年度，非 1/4
        self.assertEqual(result["ocf"], [2090.42])
        self.assertIn("全年披露值", result["source"])

    def test_empty(self) -> None:
        result = aggregate_fcf_yearly([], [], [])
        self.assertEqual(result["labels"], [])
        self.assertEqual(result["values"], [])


if __name__ == "__main__":
    unittest.main()
