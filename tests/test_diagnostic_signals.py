"""诊断信号：趋势画像、跨表背离检测、原文检索词。"""

from __future__ import annotations

import unittest
from unittest import mock

from fundamental.services.narrative import _diagnostic_signals as ds
from fundamental.services.narrative import _statement_group_narrative as sg
from fundamental.utils.prompts import load_prompt


def _series(pairs: list[tuple[str, float]]) -> list[dict]:
    return [{"期": label, "值": value} for label, value in pairs]


class DiagnosticSignalsTest(unittest.TestCase):
    def test_trend_streak_delta_and_yoy(self) -> None:
        trend = ds.trend(
            _series([("2025Q3", 1.0), ("2025Q4", 2.0), ("2026Q1", 3.0), ("2026Q2", 4.0)]),
            "净利润",
        )
        assert trend is not None
        self.assertEqual(trend["连续方向"], "上升")
        self.assertEqual(trend["连续期数"], 3)
        self.assertEqual(trend["环比变化额"], 1.0)
        self.assertIsNone(trend["同比%"])

        yoy = ds.trend(_series([("2025Q3", 1.0), ("2026Q3", 2.0)]), "净利润")
        assert yoy is not None
        self.assertEqual(yoy["同比%"], 100.0)
        self.assertEqual(yoy["同比对照期"], "2025Q3")

    def test_trend_ignores_missing_values(self) -> None:
        self.assertIsNone(ds.trend([{"期": "2026Q1", "值": None}], "净利润"))

    def test_profit_up_ocf_down(self) -> None:
        cross = {
            "净利润单季亿元": _series([("2026Q1", 1.0), ("2026Q2", 2.0), ("2026Q3", 3.0)]),
            "经营现金流单季亿元": _series([("2026Q1", 1.5), ("2026Q2", 1.0), ("2026Q3", 0.5)]),
            "应收账款亿元": _series([("2026-06-30", 2.0), ("2026-09-30", 5.0)]),
            "存货亿元": _series([("2026-06-30", 1.0), ("2026-09-30", 1.5)]),
        }
        signals = ds.detect_divergences(cross, [], statement="利润表")
        hit = [s for s in signals if "盈利与回款方向背离" in s["信号"]]
        self.assertEqual(len(hit), 1)
        self.assertIn("应收账款由 2.0 亿元变为 5.0 亿元", hit[0]["信号"])
        self.assertTrue(any("将净利润调节为经营现金流" in c for c in hit[0]["验证方向"]))
        self.assertTrue(any("营运资本占用变化" in c for c in hit[0]["可能原因"]))

    def test_fair_value_flat_but_investing_outflow(self) -> None:
        cross = {
            "公允价值计量投资亿元": _series(
                [("2026Q1", 10.0), ("2026Q2", 10.0), ("2026Q3", 9.9)]
            ),
            "投资现金流单季亿元": _series(
                [("2026Q1", -2.0), ("2026Q2", -3.0), ("2026Q3", -1.0)]
            ),
        }
        signals = ds.detect_divergences(cross, [], statement="现金流量表")
        hit = [s for s in signals if "公允价值计量投资" in s["信号"]]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["强度"], "高")
        self.assertTrue(any("估值下行抵消了本期新增投入" in c for c in hit[0]["可能原因"]))

    def test_ebitda_positive_but_fcf_negative(self) -> None:
        cross = {
            "EBITDA单季亿元": _series([("2026Q3", 5.0)]),
            "自由现金流亿元": _series([("2026Q3", -1.0)]),
        }
        signals = ds.detect_divergences(cross, [], statement="利润表")
        self.assertTrue(any("自由现金流" in s["信号"] for s in signals))

    def test_revenue_up_but_cash_collection_down(self) -> None:
        cross: dict = {}
        items = [
            {
                "科目": "营业总收入",
                "最近单季亿元": _series([("2026Q1", 1.0), ("2026Q2", 2.0), ("2026Q3", 3.0)]),
            },
            {
                "科目": "销售商品提供劳务收到现金",
                "最近单季亿元": _series([("2026Q1", 2.0), ("2026Q2", 1.5), ("2026Q3", 1.0)]),
            },
        ]
        signals = ds.detect_divergences(cross, items, statement="利润表")
        self.assertTrue(any("销售收现" in s["信号"] for s in signals))

    def test_capex_exceeds_ocf(self) -> None:
        cross = {
            "经营现金流单季亿元": _series([("2026Q2", 1.0), ("2026Q3", 1.2)]),
        }
        items = [{
            "科目": "购建长期资产支付的现金",
            "最近单季亿元": _series([("2026Q2", 2.0), ("2026Q3", 2.5)]),
        }]
        signals = ds.detect_divergences(cross, items, statement="现金流量表")
        self.assertTrue(any("资本开支" in s["信号"] or "购建长期资产" in s["信号"] for s in signals))

    def test_no_signal_when_data_missing(self) -> None:
        self.assertEqual(ds.detect_divergences({}, [], statement="利润表"), [])

    def test_evidence_terms_are_stable(self) -> None:
        cross = {
            "公允价值计量投资亿元": _series([("2026Q1", 10.0), ("2026Q2", 10.0), ("2026Q3", 9.9)]),
            "投资现金流单季亿元": _series([("2026Q1", -1.0), ("2026Q2", -2.0), ("2026Q3", -3.0)]),
        }
        signals = ds.detect_divergences(cross, [], statement="现金流量表")
        terms = ds.evidence_terms(signals, statement="现金流量表")
        self.assertIn("公允价值", terms)
        self.assertEqual(len(terms), len(set(terms)))


class DiagnosticsInFactsTest(unittest.TestCase):
    def test_attach_evidence_adds_signals_and_quotes(self) -> None:
        facts = {
            "报表": "现金流量表",
            "报告期": "2026-09-30",
            "跨表验证": {
                "净利润单季亿元": _series([("2026Q1", 1.0), ("2026Q2", 2.0), ("2026Q3", 3.0)]),
                "经营现金流单季亿元": _series([("2026Q1", 1.5), ("2026Q2", 1.0), ("2026Q3", 0.5)]),
            },
            "关键科目": [{
                "科目": "经营活动现金流量净额",
                "最近单季亿元": _series([("2026Q2", 1.0), ("2026Q3", 0.5)]),
            }],
        }
        digest = {
            "available": True,
            "要点": [{"报告期": "2026-09-30", "章节": "管理层讨论", "内容": "应收增加"}],
            "原文引文": [{
                "原文": "贸易应收款项增加", "章节": "管理层讨论",
                "报告期": "2026-09-30", "来源": "2026三季报",
            }],
        }
        with mock.patch("fundamental.services.narrative._report_digest.ensure_report_digest", return_value=digest), \
             mock.patch("fundamental.services.narrative._evidence.retrieve_for_terms", return_value=[{
                 "text": "经营现金流下降主要由于应收增加", "source": "2026三季报",
                 "period": "2026Q3", "keywords": "应收账款",
             }]):
            sg._attach_evidence(facts, "TEST.SZ", statement="现金流量表", focus=("净利润",))
        self.assertTrue(facts["异常信号"])
        self.assertTrue(facts["趋势画像"])
        self.assertEqual(facts["当期财报要点"]["原文引文"][0]["原文"], "贸易应收款项增加")
        self.assertEqual(facts["财报原文证据"][0]["period"], "2026Q3")
        self.assertIn("原样引用", facts["说明"])

        excerpts = sg._evidence_excerpts(facts)
        self.assertEqual(len(excerpts), 2)
        self.assertEqual(excerpts[0]["类别"], "当期要点引文")
        self.assertEqual(excerpts[0]["来源"], "2026三季报")
        self.assertEqual(excerpts[1]["类别"], "原文检索段落")
        self.assertEqual(excerpts[1]["期次"], "2026Q3")
        self.assertEqual(excerpts[1]["命中词"], "应收账款")

    def test_finalize_carries_excerpts_even_when_llm_unavailable(self) -> None:
        facts = {
            "报表": "利润表", "报告期": "2026-09-30", "分组组成": [],
            "当期财报要点": {"原文引文": [{
                "原文": "收入同比增长", "来源": "2026三季报", "报告期": "2026-09-30",
            }]},
            "财报原文证据": [],
        }
        with mock.patch.object(sg, "has_live_llm", return_value=False):
            output = sg._finalize(facts, "income_breakdown_narrative", "income_breakdown")
        self.assertEqual(output["source"], "template")
        self.assertEqual(output["财报原文摘录"][0]["片段"], "收入同比增长")

    def test_prompts_require_causal_attribution(self) -> None:
        for name in ("income_breakdown_narrative", "cashflow_breakdown_narrative"):
            prompt = load_prompt(name)
            self.assertIn("【原因与证据】", prompt)
            self.assertIn("公司未对该变化作出说明", prompt)
            self.assertIn("【需继续验证】", prompt)
            self.assertIn("不得自行计算或改写任何数字", prompt)


if __name__ == "__main__":
    unittest.main()
