"""资产负债表诊断信号、引文质量排序与扩展口径测试。"""

from __future__ import annotations

import unittest

from fundamental.services.narrative import _balance_signals as bs
from fundamental.services.narrative import _diagnostic_signals as ds
from fundamental.services.narrative import _report_digest as rd
from fundamental.services.narrative import _statement_group_narrative as sg
from fundamental.utils.prompts import load_prompt


def _series(pairs: list[tuple[str, float]]) -> list[dict]:
    return [{"期": label, "值": value} for label, value in pairs]


class BalanceSignalsTest(unittest.TestCase):
    def test_fair_value_flat_with_investing_outflow(self) -> None:
        cross = {
            "公允价值计量投资亿元": _series([("2026-06-30", 100.0), ("2026-09-30", 99.5)]),
            "投资现金流单季亿元": _series([("2026Q1", -20.0), ("2026Q2", -30.0), ("2026Q3", -25.0)]),
        }
        signals = bs.detect_balance_signals(cross, [])
        hit = [s for s in signals if "公允价值计量投资" in s["信号"] and "资金仍在流出" in s["信号"]]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["强度"], "高")
        self.assertTrue(any("存款" in c for c in hit[0]["可能原因"]))

    def test_cash_down_but_debt_up(self) -> None:
        cross = {
            "现金及等价物亿元": _series([("2026-06-30", 200.0), ("2026-09-30", 150.0)]),
            "短期贷款亿元": _series([("2026-06-30", 50.0), ("2026-09-30", 70.0)]),
        }
        signals = bs.detect_balance_signals(cross, [])
        hit = [s for s in signals if "新增债务未沉淀为账面现金" in s["信号"]]
        self.assertEqual(len(hit), 1)
        self.assertIn("短期贷款环比+40.0%", hit[0]["信号"])

    def test_receivable_inventory_faster_than_revenue(self) -> None:
        cross = {
            "应收账款亿元": _series([("2026-06-30", 10.0), ("2026-09-30", 15.0)]),
            "存货亿元": _series([("2026-06-30", 20.0), ("2026-09-30", 28.0)]),
            "营业收入单季亿元": _series([("2026Q2", 100.0), ("2026Q3", 103.0)]),
        }
        signals = bs.detect_balance_signals(cross, [])
        hit = [s for s in signals if "营运资本占用上升" in s["信号"]]
        self.assertEqual(len(hit), 1)

    def test_no_signal_when_data_missing(self) -> None:
        # 只有一个点不出信号，缺数不补零
        cross = {
            "现金及等价物亿元": _series([("2026-09-30", 150.0)]),
            "短期贷款亿元": _series([("2026-09-30", 70.0)]),
        }
        self.assertEqual(bs.detect_balance_signals(cross, []), [])

    def test_evidence_terms_include_balance_scope(self) -> None:
        terms = bs.evidence_terms([{"信号": "公允价值计量投资走平但资金流出"}])
        self.assertIn("理财", terms)
        self.assertIn("存货", terms)
        self.assertLessEqual(len(terms), 10)


class ExtractCoverageTest(unittest.TestCase):
    def test_income_focus_covers_cost_and_expenses(self) -> None:
        focus = set(sg._INCOME_DIGEST_FOCUS)
        for word in ("营业成本", "毛利率", "销售费用", "管理费用", "财务费用", "研发开支"):
            self.assertIn(word, focus, f"利润表 focus 缺少口径 {word}")

    def test_cashflow_focus_covers_financing_and_capex(self) -> None:
        focus = set(sg._CASHFLOW_DIGEST_FOCUS)
        for word in ("筹资活动现金流量净额", "购建长期资产支付的现金", "分红", "回购", "偿债"):
            self.assertIn(word, focus, f"现金流 focus 缺少口径 {word}")

    def test_terms_include_non_divergence_metrics(self) -> None:
        terms = ds.evidence_terms([], statement="利润表")
        self.assertIn("毛利率", terms)
        self.assertIn("销售费用", terms)
        terms = ds.evidence_terms([], statement="现金流量表")
        self.assertIn("分红", terms)

    def test_excerpt_ranking_puts_explanation_before_numbers(self) -> None:
        rows = [
            {"原文": "经营活动产生的现金流量净额 40,187,380 57,066,085 36,511,624"},
            {
                "原文": "主要是本期公司控股子公司财务有限公司不可随时支取的同业存款到期收回及吸收存款净增加额变动所致",
            },
            {"原文": "五、现金及现金等价物净增加额 29,625,887 7,518,428"},
        ]
        ranked = rd._rank_excerpts(rows)
        self.assertIn("主要是本期", ranked[0]["原文"])
        # 排序不丢内容
        self.assertEqual(len(ranked), 3)

    def test_balance_prompt_requires_diagnosis(self) -> None:
        system = load_prompt("balance_breakdown_narrative")
        self.assertIn("【核心发现】", system)
        self.assertIn("【原因与证据】", system)
        self.assertIn("跨表验证", system)
        self.assertIn("不得自行计算", system)


if __name__ == "__main__":
    unittest.main()
