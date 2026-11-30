"""单期指标解释的纯逻辑单测：同比/环比、当期快照、缓存指纹与不可用边界。

不依赖真实 LLM 与财报归档；涉及 DB/LLM 的分支用 mock 或纯函数验证。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fundamental.services.narrative import _metric_explanation as me


def _item(key: str, name: str, values: list[float | None], scale: float = 1e8) -> dict[str, Any]:
    return {"key": key, "name": name, "unit": "亿元", "scale": scale, "values": values}


class RatioTest(unittest.TestCase):
    def test_change_handles_missing_and_zero_base(self) -> None:
        self.assertEqual(me._change(120.0, 100.0), 20.0)
        self.assertEqual(me._change(80.0, 100.0), -20.0)
        self.assertIsNone(me._change(100.0, None))
        self.assertIsNone(me._change(100.0, 0))
        self.assertIsNone(me._change(None, 100.0))

    def test_period_year(self) -> None:
        self.assertEqual(me.period_year("2025年报"), "2025")
        self.assertEqual(me.period_year("2026-09-30"), "2026")
        self.assertEqual(me.period_year("无年份"), "0")


class SelectedFactsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.labels = ["2024年报", "2025年报", "2026Q3"]
        self.items = [
            _item("net_profit", "归母净利润", [100e8, 120e8, 30e8]),
            _item("revenue", "营业收入", [None, 500e8, 150e8]),
        ]

    def test_current_prior_yoy_qoq_and_history(self) -> None:
        facts = me._selected_facts(self.items, self.labels, ["net_profit"], 1)
        self.assertEqual(len(facts), 1)
        row = facts[0]
        self.assertEqual(row["指标"], "归母净利润")
        self.assertEqual(row["当期值"], 120.0)
        self.assertEqual(row["上期值"], 100.0)
        self.assertEqual(row["环比%"], 20.0)
        # 2024 年报为去年同期，同比即 20%
        self.assertEqual(row["同比%"], 20.0)
        self.assertEqual(len(row["历史序列"]), 2)

    def test_missing_current_kept_for_guard(self) -> None:
        facts = me._selected_facts(self.items, self.labels, ["net_profit"], 2)
        self.assertEqual(facts[0]["当期值"], 30.0)
        # 目标期若为空，值保留 None，供上层判为不可用
        empty = me._selected_facts(self.items, self.labels, ["revenue"], 0)
        self.assertIsNone(empty[0]["当期值"])

    def test_lookup_by_name_when_key_differs(self) -> None:
        facts = me._selected_facts(self.items, self.labels, ["归母净利润"], 1)
        self.assertEqual(facts[0]["指标"], "归母净利润")
        self.assertEqual(facts[0]["当期值"], 120.0)


class SnapshotTest(unittest.TestCase):
    def test_snapshot_caps_items_and_keeps_history(self) -> None:
        labels = ["2024年报", "2025年报"]
        items = [_item(f"k{i}", f"科目{i}", [(i + 1) * 1e8, (i + 2) * 1e8]) for i in range(30)]
        snap = me._snapshot(items, labels, 1)
        self.assertLessEqual(len(snap["当期同表科目"]), me._SNAPSHOT_LIMIT)
        # 金额最大的排前面
        self.assertEqual(snap["当期同表科目"][0]["科目"], "科目29")
        self.assertEqual(len(snap["历史同表科目"]), 2)
        self.assertEqual(snap["历史同表科目"][0]["报告期"], "2024年报")


class ProfitStructureAndMinedEvidenceTest(unittest.TestCase):
    """A（利润结构逐科目）与 D（复用通读缓存）的纯逻辑测试。"""

    def test_profit_bridge_covers_early_period_and_full_chain(self) -> None:
        """2022 年报不在体检缓存窗口内，但科目库齐全，利润桥仍应给出完整归因。"""
        current = {
            "OPERATE_INCOME": 5545.52e8, "GROSS_PROFIT": 2387.46e8,
            "004010003": 292.29e8, "004010004": 1066.96e8,
            "004010002": 80.06e8, "004010999": 1108.27e8,
            "004011997": 1162.87e8, "004011202": -161.29e8,
            "TOTAL_PROFIT": 2102.25e8, "004012001": 215.16e8,
            "004012999": 1887.09e8, "004025002": 1882.43e8,
        }
        previous = {
            "OPERATE_INCOME": 5601.18e8, "GROSS_PROFIT": 2459.44e8,
            "004010003": 405.94e8, "004010004": 898.47e8,
            "004010002": 1494.67e8, "004010999": 2649.70e8,
            "004011202": -164.44e8,
            "TOTAL_PROFIT": 2480.62e8, "004012001": 202.52e8,
            "004012999": 2278.10e8, "004025002": 2248.22e8,
        }

        def fake_rows(
            symbol: str, report_date: str, report_type: str, codes=None
        ) -> dict[str, float]:
            return current if report_date == "2022-12-31" else previous

        with patch.object(me, "_statement_by_code", side_effect=fake_rows):
            result = me._profit_structure_facts("00700.HK", "2022年报")
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["对比期"], "2021年报")
        self.assertAlmostEqual(result["营业利润"], 1108.27, places=2)
        self.assertAlmostEqual(result["税前利润"], 2102.25, places=2)
        self.assertAlmostEqual(result["营业利润以下合计"], 993.98, places=2)

        rows = {row["科目"]: row for row in result["利润桥"]}
        self.assertAlmostEqual(rows["营运收入"]["变化"], -55.66, places=2)
        self.assertAlmostEqual(rows["行政开支"]["变化"], 168.49, places=2)
        self.assertAlmostEqual(rows["其他收益"]["变化"], -1414.61, places=2)
        self.assertEqual(rows["行政开支"]["影响"], "上升")
        self.assertIsNone(rows["溢利其他项目（投资/处置/公允价值/减值等）"]["同报告期上期"])
        # 未披露科目不补 0，进入「未对齐科目」供模型提示
        self.assertTrue(any("溢利其他项目" in row["科目"] for row in result["未对齐科目"]))
        # 关键变化按绝对金额排序：经营溢利(−1541.43) > 其他收益(−1414.61)
        self.assertEqual(result["关键变化"][0]["科目"], "经营溢利")
        self.assertIn("其他收益", [row["科目"] for row in result["关键变化"][:3]])
        # 营业利润以下逐科目仍保留旧字段，前端兼容
        self.assertTrue(any("应占联营公司溢利" == row["科目"] for row in result["逐科目"]))

    def test_profit_bridge_reclass_hint_when_both_periods_disclose(self) -> None:
        current = {"004010002": 80.06e8, "004011997": 1162.87e8}
        previous = {"004010002": 1494.67e8, "004011997": -60.90e8}
        with patch.object(me, "_statement_by_code", side_effect=lambda *a: current if a[1] == "2023-12-31" else previous):
            result = me._profit_structure_facts("00700.HK", "2023年报")
        self.assertIn("核对提示", result)
        self.assertIn("重分类", result["核对提示"])

    def test_profit_bridge_missing_data_returns_none(self) -> None:
        with patch.object(me, "_statement_by_code", return_value={}):
            self.assertIsNone(me._profit_structure_facts("000001.SZ", "2023年报"))

    def test_profit_bridge_unsupported_period_returns_none(self) -> None:
        self.assertIsNone(me._profit_structure_facts("000001.SZ", "2024Q4"))

    def test_template_shows_profit_bridge_and_digest(self) -> None:
        facts = {
            "选中指标": [{
                "指标": "归母净利润", "当期报告期": "2023年报", "当期值": 1152.0,
                "单位": "亿元", "上期值": 1940.0, "去年同期值": 1940.0,
                "同比%": -40.6, "环比%": -40.6,
            }],
            "当期同表科目": [],
            "利润结构逐科目": {
                "报告期": "2023年报", "对比期": "2022年报",
                "营业利润": 1600.74, "税前利润": 1613.24, "营业利润以下合计": 12.5,
                "关键变化": [
                    {"层级": "营业利润以下", "科目": "其他项目", "本期": -60.9,
                     "同报告期上期": 1162.87, "变化": -1223.77, "影响": "对利润不利"},
                ],
                "逐科目": [
                    {"科目": "其他项目", "本期": -60.9, "同报告期上期": 1162.87, "变化": -1223.77},
                ],
            },
            "当期财报要点": {"原文引文": [{"报告期": "2023年报", "原文": "重分类说明"}]},
        }
        text = me._template(facts, [])
        self.assertIn("-1223.77", text)
        self.assertIn("重分类说明", text)


class CacheAndFallbackTest(unittest.TestCase):
    def test_cache_path_is_stable_and_separates_requests(self) -> None:
        a = me._cache_path("600519.SH", "2025年报", "primary", "", ["net_profit"])
        b = me._cache_path("600519.SH", "2025年报", "primary", "", ["net_profit"])
        c = me._cache_path("600519.SH", "2025年报", "primary", "", ["revenue"])
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_read_cache_checks_fingerprint_and_refresh(self) -> None:
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.json"
            good = {"fingerprint": "abc", "available": True, "version": me._NARRATIVE_VERSION}
            path.write_text(json.dumps(good), encoding="utf-8")
            self.assertIsNotNone(me._read_cache(path, "abc", False))
            self.assertIsNone(me._read_cache(path, "changed", False))
            self.assertIsNone(me._read_cache(path, "abc", True))
            path.write_text(json.dumps({**good, "version": -1}), encoding="utf-8")
            self.assertIsNone(me._read_cache(path, "abc", False))

    def test_template_lists_facts_and_evidence(self) -> None:
        facts = {
            "选中指标": [{
                "指标": "归母净利润", "单位": "亿元", "当期报告期": "2025年报",
                "当期值": 120.0, "上期值": 100.0, "去年同期值": 100.0,
                "同比%": 20.0, "环比%": 20.0,
            }],
            "当期同表科目": [],
        }
        evidence = [{"text": "公司原文", "source": "年报", "period": "2025", "keywords": "净利润"}]
        text = me._template(facts, evidence)
        self.assertIn("120.0", text)
        self.assertIn("公司原文", text)
        self.assertIn("人工核对", text)

    def test_invalid_scope_rejected(self) -> None:
        with self.assertRaises(ValueError):
            me.generate_metric_explanation("600519.SH", "2025年报", "unknown", ["x"])

    def test_invalid_period_returns_unavailable(self) -> None:
        result = me.generate_metric_explanation("600519.SH", "1900年报", "primary", ["net_profit"])
        self.assertFalse(result["available"])
        self.assertIn("不在当前指标序列", result["text"])

    def test_cached_only_never_generates(self) -> None:
        result = me.generate_metric_explanation(
            "600519.SH", "2025Q3", "primary", ["net_profit"], cached_only=True
        )
        self.assertFalse(result["available"])
        self.assertFalse(result["cached"])
        self.assertIn("尚无缓存", result["text"])


class DbCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        self._tmp = tempfile.TemporaryDirectory()
        from fundamental.storage import db

        self.db_path = Path(self._tmp.name) / "test.db"
        self.conn = db.init_db(self.db_path)
        self.conn.close()
        # 服务层每次调用都会关闭自己的连接，patch 必须每次返回新连接
        self._patcher = patch.object(
            me.db, "init_db", side_effect=lambda: db.connect(self.db_path)
        )
        self._patcher.start()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self._patcher.stop)

    def test_migration_creates_cache_table(self) -> None:
        from fundamental.storage import db

        conn = db.connect(self.db_path)
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
            names = [row[1] for row in conn.execute("PRAGMA table_info(metric_explanation_cache)")]
            self.assertIn("cache_key", names)
            self.assertIn("summary", names)
        finally:
            conn.close()

    def test_db_cache_roundtrip_and_index(self) -> None:
        output = {
            "symbol": "600519.SH", "period": "2025Q3", "scope": "primary",
            "stmt_type": "", "keys": ["net_profit"], "available": True,
            "text": "公司原文说明：本期盈利增长。", "source": "llm",
            "fingerprint": "fp-1", "version": me._NARRATIVE_VERSION,
            "generated_at": "2026-11-27T09:00:00+00:00",
        }
        me._write_db_cache("key-1", output)
        cached = me._read_db_cache("key-1", "fp-1", False)
        self.assertIsNotNone(cached)
        self.assertEqual(cached["text"], output["text"])
        self.assertIsNone(me._read_db_cache("key-1", "wrong-fp", False))
        self.assertIsNone(me._read_db_cache("key-1", "fp-1", True))
        index = me.list_cached_explanations("600519.SH")
        self.assertEqual(len(index), 1)
        self.assertEqual(index[0]["period"], "2025Q3")
        self.assertEqual(index[0]["keys"], ["net_profit"])
        self.assertIn("本期盈利增长", index[0]["summary"])

    def test_index_skips_stale_version(self) -> None:
        from fundamental.storage import db, repository

        conn = db.connect(self.db_path)
        try:
            repository.save_metric_explanation(
                conn, cache_key="old", symbol="600519.SH", period="2025Q3",
                scope="primary", stmt_type="", keys=["net_profit"], fingerprint="fp",
                version=-1, summary="旧版本缓存", payload={"available": True},
                generated_at="2026-01-01T00:00:00+00:00",
            )
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(me.list_cached_explanations("600519.SH"), [])


class AuditStyleExplanationTest(unittest.TestCase):
    """单期解释升级为质疑式交叉审计：prompt 约束 + 全文审计接入。"""

    def test_prompt_requires_skeptical_cross_validation(self) -> None:
        from fundamental.utils.prompts import load_prompt

        prompt = load_prompt("metric_explanation")
        self.assertIn("质疑", prompt)
        self.assertIn("交叉验证", prompt)
        self.assertIn("全文审计", prompt)
        self.assertIn("公司说法 vs 数据", prompt)
        self.assertIn("需核对", prompt)
        self.assertIn("定性为", prompt)  # 质疑把不利变化定性为「投入」
        self.assertIn("存在矛盾", prompt)
        self.assertIn("不得自行计算或改写任何数字", prompt)

    def test_fingerprint_includes_full_audit(self) -> None:
        """全文审计版本纳入指纹，审计更新时旧解释自动失效。"""
        import inspect

        src = inspect.getsource(me.generate_metric_explanation)
        self.assertIn("full_audit", src)
        self.assertIn("ensure_full_audit", src)
        self.assertIn("audit_brief", src)

    def test_full_audit_attached_in_facts(self) -> None:
        """generate 走通后，事实包里的全文审计有立场标记与摘录。"""
        from fundamental.services.narrative import _report_full_audit as fa

        audit = fa.ensure_full_audit("00700.HK", "2026-09-30")
        self.assertTrue(audit.get("available"))
        stances = {row.get("立场") for row in (audit.get("原文摘录") or [])}
        self.assertIn("negative", stances)
        # 不利信息优先：第一条应为 negative
        rows = audit.get("原文摘录") or []
        self.assertTrue(rows)
        self.assertEqual(rows[0].get("立场"), "negative")


class PeriodToDbKeysTest(unittest.TestCase):
    """仪表盘与拆解视图两套期次标签都要能解析，否则利润结构恒为 null。"""

    def test_dashboard_labels(self) -> None:
        self.assertEqual(
            me._period_to_db_keys("2026Q3"),
            ("2026-09-30", "Q3", "2025-09-30", "Q3"),
        )
        self.assertEqual(
            me._period_to_db_keys("2025年报"),
            ("2025-12-31", "FY", "2024-12-31", "FY"),
        )

    def test_breakdown_iso_and_year_labels(self) -> None:
        self.assertEqual(
            me._period_to_db_keys("2026-09-30"),
            ("2026-09-30", "Q3", "2025-09-30", "Q3"),
        )
        self.assertEqual(
            me._period_to_db_keys("2026-06-30"),
            ("2026-06-30", "H1", "2025-06-30", "H1"),
        )
        self.assertEqual(
            me._period_to_db_keys("2026-03-31"),
            ("2026-03-31", "Q1", "2025-03-31", "Q1"),
        )
        self.assertEqual(
            me._period_to_db_keys("2026-12-31"),
            ("2026-12-31", "FY", "2025-12-31", "FY"),
        )
        self.assertEqual(
            me._period_to_db_keys("2025年"),
            ("2025-12-31", "FY", "2024-12-31", "FY"),
        )

    def test_unknown_period_returns_none(self) -> None:
        self.assertIsNone(me._period_to_db_keys("2026-02-28"))  # 非报告期末
        self.assertIsNone(me._period_to_db_keys("bad"))


class EvidencePeriodResolutionTest(unittest.TestCase):
    """年度 FCF 标签在年报未出时须回退到最新季报，否则利润桥/原文全空。"""

    def test_year_without_annual_report_falls_back(self) -> None:
        with patch.object(me, "_latest_disclosed_period", return_value=("2026-09-30", "Q3")):
            eff, note = me._resolve_evidence_period("600519.SH", "2026年")
        self.assertEqual(eff, "2026-09-30")
        self.assertIn("年报尚未披露", note)
        self.assertIn("不是全年数", note)
        # 回退期次必须能被利润桥的库键解析，否则修了口径仍取不到科目
        self.assertEqual(
            me._period_to_db_keys(eff), ("2026-09-30", "Q3", "2025-09-30", "Q3")
        )

    def test_year_with_annual_report_keeps_label(self) -> None:
        with patch.object(me, "_latest_disclosed_period", return_value=("2025-12-31", "FY")):
            eff, note = me._resolve_evidence_period("600519.SH", "2025年")
        self.assertEqual(eff, "2025年")
        self.assertIsNone(note)

    def test_quarter_label_unchanged(self) -> None:
        eff, note = me._resolve_evidence_period("600519.SH", "2026Q3")
        self.assertEqual(eff, "2026Q3")
        self.assertIsNone(note)

    def test_no_disclosed_period_keeps_label(self) -> None:
        with patch.object(me, "_latest_disclosed_period", return_value=None):
            eff, note = me._resolve_evidence_period("999999.SH", "2026年")
        self.assertEqual(eff, "2026年")
        self.assertIsNone(note)

    def test_prompt_requires_partial_year_wording(self) -> None:
        from fundamental.utils.prompts import load_prompt

        text = load_prompt("metric_explanation")
        self.assertIn("年度口径说明", text)
        self.assertIn("利润桥与原文的取数期次", text)
        self.assertIn("不得称「全年」", text)

    def test_fingerprint_ignores_cache_status_field(self) -> None:
        first = {"报告期": "2026Q3", "cached": False, "生成时间": "t1", "要点": ["a"]}
        second = {"报告期": "2026Q3", "cached": True, "生成时间": "t2", "要点": ["a"]}
        self.assertEqual(
            me._stable_fingerprint_part(first), me._stable_fingerprint_part(second)
        )

    def test_code_guard_injects_partial_year_wording(self) -> None:
        note = "2026年年报尚未披露：年度累计值截至2026-09-30（2026Q3），不是全年数；利润桥取Q3。"
        guarded = me._ensure_period_wording("【变化与归因】\n本期826.09亿元。", note)
        self.assertTrue(guarded.startswith("【变化与归因】\n数据口径："))
        self.assertIn("截至2026-09-30", guarded)
        self.assertIn("本期826.09亿元", guarded)
        # 模型已写明口径时不重复注入
        already = "【变化与归因】\n截至2026Q3累计826.09亿元。"
        self.assertEqual(me._ensure_period_wording(already, note), already)


class AShareProfitBridgeTest(unittest.TestCase):
    """A 股科目与港股完全不同，必须用 A 股代码集取数。"""

    CN_CODES = (
        "TOTAL_OPERATE_INCOME", "OPERATE_INCOME", "OPERATE_COST", "OPERATE_PROFIT",
        "TOTAL_PROFIT", "INCOME_TAX", "PARENT_NETPROFIT", "SALE_EXPENSE",
        "MANAGE_EXPENSE", "RESEARCH_EXPENSE", "FINANCE_EXPENSE",
    )

    def test_a_share_uses_cn_codes_and_builds_bridge(self) -> None:
        current = {
            "TOTAL_OPERATE_INCOME": 1332.84e8,
            "OPERATE_INCOME": 1309.71e8,
            "OPERATE_COST": 136.46e8,
            "OPERATE_PROFIT": 889.8e8,
            "TOTAL_PROFIT": 890.18e8,
            "INCOME_TAX": 223.01e8,
            "PARENT_NETPROFIT": 644.67e8,
            "SALE_EXPENSE": 48.31e8,
            "MANAGE_EXPENSE": 53.23e8,
            "RESEARCH_EXPENSE": 1.48e8,
            "FINANCE_EXPENSE": -3.67e8,
        }
        previous = {
            "TOTAL_OPERATE_INCOME": 1284.54e8,
            "OPERATE_INCOME": 1270.0e8,
            "OPERATE_COST": 120.0e8,
            "OPERATE_PROFIT": 850.0e8,
            "TOTAL_PROFIT": 850.5e8,
            "INCOME_TAX": 210.0e8,
            "PARENT_NETPROFIT": 610.0e8,
        }

        def fake_by_code(symbol, report_date, report_type, codes=None):
            self.assertIsNotNone(codes)
            self.assertIn("OPERATE_PROFIT", codes)
            self.assertNotIn("004010999", codes)
            return dict(current if report_date == "2026-09-30" else previous)

        with patch(
            "fundamental.utils.symbols.parse_symbol", return_value=("600519", "SH")
        ), patch.object(me, "_statement_by_code", side_effect=fake_by_code):
            bridge = me._profit_structure_facts("600519.SH", "2026-09-30")

        self.assertIsNotNone(bridge)
        assert bridge is not None
        self.assertIn("SH 市场科目链", bridge["口径"])
        labels = {row["科目"] for row in bridge["利润桥"]}
        self.assertIn("营业利润", labels)
        self.assertIn("利润总额", labels)
        self.assertIn("归母净利润", labels)
        self.assertNotIn("经营溢利", labels)
        ranked = {row["科目"] for row in bridge["关键变化"]}
        self.assertNotIn("归母净利润", ranked)  # 结果层不作归因候选
        # 营业利润以下合计 = 利润总额 − 营业利润，由代码算
        self.assertAlmostEqual(bridge["营业利润以下合计"], 0.38, places=2)


class FcfScopeTest(unittest.TestCase):
    """FCF 图点击解释：fcf 口径从 fcf_history 构造三指标，单季/年度均覆盖。"""

    @staticmethod
    def _view() -> dict[str, Any]:
        return {
            "fcf_history": {
                "labels": ["2026-06-30", "2026-09-30"],
                "values": [100.0, -50.0],      # 已是亿元，不再缩放
                "ocf": [120.0, 30.0],
                "price": [1300.0, 1258.62],   # 元，右轴
                "yearly": {
                    "labels": ["2025年", "2026年"],
                    "values": [583.95, 826.09],
                    "ocf": [615.22, 840.6],
                    "price": [1377.18, 1485.8],
                },
            }
        }

    def test_scope_registered(self) -> None:
        self.assertIn("fcf", me._ALLOWED_SCOPE)

    def test_single_quarter_items(self) -> None:
        with patch(
            "fundamental.services.cashflow_breakdown.build_cashflow_view",
            return_value=self._view(),
        ):
            items, labels, _ = me._items_and_labels("600519.SH", "fcf", "", "2026-09-30")
        self.assertEqual(labels, ["2026-06-30", "2026-09-30"])
        self.assertEqual([it["key"] for it in items], ["自由现金流", "经营现金流", "期末股价"])
        self.assertEqual([it["scale"] for it in items], [1, 1, 1])  # 已是展示单位
        facts = me._selected_facts(
            items, labels, ["自由现金流", "经营现金流", "期末股价"], 1
        )
        self.assertEqual(facts[0]["当期值"], -50.0)
        self.assertEqual(facts[1]["当期值"], 30.0)
        self.assertEqual(facts[2]["当期值"], 1258.62)
        self.assertEqual(facts[2]["单位"], "元（右轴）")

    def test_yearly_items(self) -> None:
        with patch(
            "fundamental.services.cashflow_breakdown.build_cashflow_view",
            return_value=self._view(),
        ):
            items, labels, _ = me._items_and_labels("600519.SH", "fcf", "", "2026年")
        self.assertEqual(labels, ["2025年", "2026年"])
        facts = me._selected_facts(items, labels, ["自由现金流"], 1)
        self.assertEqual(facts[0]["当期值"], 826.09)
        self.assertEqual(facts[0]["单位"], "亿元")


if __name__ == "__main__":
    unittest.main()
