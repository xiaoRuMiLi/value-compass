"""利润表/现金流量表分组解读：事实包跨表字段与模板回退。"""

from __future__ import annotations

import unittest
from unittest import mock

from fundamental.services.narrative import _statement_group_narrative as sg
from fundamental.utils.prompts import load_prompt


def _item(name: str, latest: float, single: float) -> dict:
    return {
        "name": name,
        "latest": latest,
        "latest_single": single,
        "latest_date": "2026-09-30",
        "latest_single_date": "2026-09-30",
        "yoy": 5.0,
        "share_of_revenue": 10.0,
        "share_of_ocf": 20.0,
        "values": [latest],
        "single_values": [single],
        "yearly_values": [latest],
        "source_label": "测试科目",
    }


def _view(names: list[tuple[str, float, float]], *, is_cash: bool = False) -> dict:
    items = [_item(name, latest, single) for name, latest, single in names]
    view = {
        "labels": ["2026-09-30"],
        "year_labels": ["2026年"],
        "current_period": "2026-09-30",
        "currency": "CNY",
        "sections": {"group": {"name": "测试分组", "items": items}},
        "notes": ["测试口径"],
    }
    if is_cash:
        view["single_cash_bridge"] = {"steps": [{"name": "经营现金流", "value": 1e8, "sign": 1}]}
        view["section_reconciliation"] = []
        # _fcf_history 输出单位已经是亿元，不是元。
        view["fcf_history"] = {
            "labels": ["2026-09-30"], "values": [0.5],
            "yearly": {"labels": ["2026年"], "values": [2.0]},
        }
    else:
        view["single_profit_bridge"] = {"steps": [{"name": "营业总收入", "value": 2e8, "sign": 1}]}
    return view


def _balance() -> dict:
    return {
        "labels": ["2026-06-30", "2026-09-30"],
        "sections": {
            "assets_current": {"items": [
                {"name": "应收账款", "values": [1e8, 2e8]},
                {"name": "存货", "values": [0.5e8, 0.8e8]},
            ]},
            "liabilities_current": {"items": [
                {"name": "合同负债", "values": [0.3e8, 0.2e8]},
                {"name": "短期贷款", "values": [1e8, 1.5e8]},
            ]},
        },
        "investment_classes": [
            {
                "name": "公允价值计量投资",
                "values": [4e8, 5e8],
                "latest": 5e8,
                "share_of_assets": 12.0,
                "yoy": -3.0,
            },
            {
                "name": "权益法投资（联营/合营）",
                "values": [2.8e8, 3e8],
                "latest": 3e8,
                "share_of_assets": 8.0,
                "yoy": 1.0,
            },
        ],
        "totals": [{"name": "总资产", "values": [9e8, 10e8], "latest": 10e8}],
    }


class StatementGroupNarrativeTest(unittest.TestCase):
    def test_income_facts_include_cross_table_series(self) -> None:
        income = _view([("营业总收入", 2e8, 1e8), ("净利润", 0.5e8, 0.2e8)])
        cash = _view(
            [("经营活动现金流量净额", 1e8, 0.3e8), ("投资活动现金流量净额", -0.6e8, -0.2e8)],
            is_cash=True,
        )
        with mock.patch("fundamental.services.income_breakdown.build_income_view", return_value=income), \
             mock.patch("fundamental.services.cashflow_breakdown.build_cashflow_view", return_value=cash), \
             mock.patch("fundamental.services.balance_breakdown.build_balance_view", return_value=_balance()):
            facts = sg._build_income_facts("TEST.SZ")
        cross = facts["跨表验证"]
        self.assertIn("经营现金流单季亿元", cross)
        self.assertEqual(cross["经营现金流单季亿元"][-1]["值"], 0.3)
        # 利润表自身序列也必须在跨表里，否则「利润 vs 经营现金流」背离规则永不触发。
        self.assertEqual(cross["净利润单季亿元"][-1]["值"], 0.2)
        self.assertEqual(cross["营业收入单季亿元"][-1]["值"], 1.0)
        self.assertEqual(cross["公允价值计量投资亿元"][-1]["值"], 5.0)
        self.assertEqual(cross["自由现金流亿元"][-1]["值"], 0.5)
        self.assertEqual(cross["自由现金流年度亿元"][-1]["值"], 2.0)
        self.assertEqual(cross["应收账款亿元"][-1]["值"], 2.0)
        self.assertEqual(cross["存货亿元"][-1]["值"], 0.8)
        self.assertEqual(cross["合同负债亿元"][-1]["值"], 0.2)
        self.assertEqual(cross["短期贷款亿元"][-1]["值"], 1.5)

    def test_cashflow_facts_include_fair_value_vs_investing(self) -> None:
        cash = _view(
            [("经营活动现金流量净额", 1e8, 0.3e8), ("投资活动现金流量净额", -0.6e8, -0.2e8)],
            is_cash=True,
        )
        income = _view([("营业总收入", 2e8, 1e8), ("净利润", 0.5e8, 0.2e8)])
        with mock.patch("fundamental.services.cashflow_breakdown.build_cashflow_view", return_value=cash), \
             mock.patch("fundamental.services.income_breakdown.build_income_view", return_value=income), \
             mock.patch("fundamental.services.balance_breakdown.build_balance_view", return_value=_balance()):
            facts = sg._build_cashflow_facts("TEST.SZ")
        cross = facts["跨表验证"]
        invest = next(
            item for item in facts["关键科目"]
            if item["科目"] == "投资活动现金流量净额"
        )
        self.assertEqual(invest["最新累计亿元"], -0.6)
        self.assertEqual(cross["公允价值计量投资亿元"][-1]["值"], 5.0)
        self.assertEqual(cross["净利润单季亿元"][-1]["值"], 0.2)
        # 现金流视图自身序列必须在跨表里，否则「资本开支超过经营现金流」等规则永不触发。
        self.assertEqual(cross["经营现金流单季亿元"][-1]["值"], 0.3)
        self.assertEqual(cross["自由现金流亿元"][-1]["值"], 0.5)
        self.assertIn("跨表验证", sg._template(facts))

    def test_prompts_require_cross_validation(self) -> None:
        for name in ("income_breakdown_narrative", "cashflow_breakdown_narrative"):
            prompt = load_prompt(name)
            self.assertIn("跨表验证", prompt)
            self.assertIn("不得自行计算或改写任何数字", prompt)
            # 深度审计式解读的三项核心能力
            self.assertIn("全科目历史", prompt)
            self.assertIn("全文审计", prompt)
            self.assertIn("审计疑点", prompt)
        self.assertIn(
            "公允价值投资市值走平或缩水",
            load_prompt("cashflow_breakdown_narrative"),
        )


if __name__ == "__main__":
    unittest.main()
