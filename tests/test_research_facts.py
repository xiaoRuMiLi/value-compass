"""research_facts 表：迁移、导入、幂等与 API 聚合测试。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fundamental.models import ResearchConfidence, ResearchFact, ResearchFactKind
from fundamental.storage import db, repository
from fundamental.web.routes import api

PAYLOAD = {
    "schema_version": 1,
    "symbol": "00700.HK",
    "topic": "user_metrics_history",
    "unit": "百万人(mn)",
    "captured_at": "2026-11-30T20:48:00+08:00",
    "caliber_note": "合并账户口径，含多账户与海外WeChat",
    "sources": [
        {"tier": "A", "name": "腾讯官方XLS", "url": "https://example.com/official.xlsx",
         "covers": "2021Q1-2026Q2", "confidence": "high"},
        {"tier": "A", "name": "腾讯Q3公告", "url": "https://example.com/q3.pdf",
         "covers": "2026Q3", "confidence": "high"},
        {"tier": "C", "name": "券商汇编", "url": "https://example.com/c.html",
         "covers": "2018Q1-2020Q4", "confidence": "medium"},
    ],
    "series": {
        "wechat_combined_mau": [
            {"period": "2020Q4", "value": 1225, "tier": "C"},
            {"period": "2021Q1", "value": 1242, "tier": "A"},
            {"period": "2026Q3", "value": 1449, "tier": "A"},
        ],
        "qq_mobile_mau": [
            {"period": "2021Q1", "value": 606, "tier": "A"},
        ],
    },
    "forecast": {
        "target": "wechat_combined_mau",
        "method": "logistic_saturation + recent_linear",
        "points": [
            {"period": "2026Q4", "logistic": 1449, "linear": 1458},
            {"period": "2030Q3", "logistic": 1521, "linear": 1595},
        ],
    },
    "penetration_2025": {"combined_mau_over_population": "100.7%"},
}


class TestResearchFactsMigration(unittest.TestCase):
    def test_fresh_db_has_table_and_bumped_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.init_db(Path(tmp) / "fresh.db")
            try:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 10)
                columns = {row[1] for row in conn.execute("PRAGMA table_info(research_facts)")}
                self.assertIn("value_num", columns)
                self.assertIn("scenario", columns)
                self.assertIn("source_tier", columns)
            finally:
                conn.close()

    def test_old_db_migrates_to_research_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            setup = db.connect(path)
            setup.executescript("PRAGMA user_version = 9;")
            setup.close()
            conn = db.init_db(path)
            try:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 10)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM research_facts").fetchone()[0], 0)
            finally:
                conn.close()


class TestBuildFacts(unittest.TestCase):
    def test_split_observed_forecast_and_skip_unsourced_penetration(self):
        from scripts.collect_research import build_facts

        facts = build_facts(PAYLOAD, stock_id=1)
        observed = [f for f in facts if f.kind == ResearchFactKind.OBSERVED]
        forecast = [f for f in facts if f.kind == ResearchFactKind.FORECAST]
        self.assertEqual(len(observed), 4)
        self.assertEqual(len(forecast), 4)
        self.assertEqual(sum(1 for f in observed if f.metric == "wechat_combined_mau"), 3)
        self.assertFalse(any("penetration" in f.metric for f in facts))

    def test_source_selected_by_period_coverage(self):
        from scripts.collect_research import build_facts

        facts = build_facts(PAYLOAD, stock_id=1)
        by_period = {(f.metric, f.period): f for f in facts}
        self.assertEqual(by_period[("wechat_combined_mau", "2020Q4")].source_tier, "C")
        self.assertEqual(by_period[("wechat_combined_mau", "2021Q1")].source_url,
                         "https://example.com/official.xlsx")
        self.assertEqual(by_period[("wechat_combined_mau", "2026Q3")].source_url,
                         "https://example.com/q3.pdf")
        forecast_2026q4 = [f for f in facts if f.period == "2026Q4"]
        self.assertEqual(len(forecast_2026q4), 2)
        self.assertEqual({f.scenario for f in forecast_2026q4}, {"logistic", "linear"})
        self.assertTrue(all(f.confidence == ResearchConfidence.MEDIUM for f in forecast_2026q4))

    def test_missing_source_raises_instead_of_fabricating(self):
        from scripts.collect_research import build_facts

        payload = json.loads(json.dumps(PAYLOAD))
        payload["series"]["wechat_combined_mau"].append({"period": "2017Q1", "value": 900})
        with self.assertRaises(ValueError):
            build_facts(payload, stock_id=1)


class TestSaveAndApi(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmp.name) / "test.db"
        conn = db.init_db(self._db_path)
        conn.execute(
            "INSERT INTO stocks (code, market, name) VALUES ('00700', 'HK', '腾讯控股')"
        )
        conn.commit()
        conn.close()
        self._env = patch.dict(os.environ, {"VALUE_COMPASS_DB": str(self._db_path)})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def _fact(self, **kwargs):
        base = dict(
            topic="user_metrics_history", metric="wechat_combined_mau",
            source_name="腾讯官方XLS", source_url="https://example.com/official.xlsx",
            source_tier="A", confidence="high", captured_at="2026-11-30T20:48:00+08:00",
            unit="百万人(mn)", caliber="合并账户口径", period="2021Q1",
        )
        base.update(kwargs)
        return ResearchFact(**base)

    def test_upsert_is_idempotent_and_handles_null_stock_id(self):
        conn = db.connect(self._db_path)
        try:
            for _ in range(3):
                repository.save_research_fact(conn, self._fact(stock_id=1, value_num=1242))
            conn.commit()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM research_facts").fetchone()[0], 1)

            # 行业级事实 stock_id 为 NULL：SQLite UNIQUE 不约束 NULL，UPDATE-then-INSERT 仍须幂等。
            industry = self._fact(stock_id=None, topic="industry_trend", metric="game_market",
                                  period="2025", value_num=2416, value="2416亿元")
            for _ in range(2):
                repository.save_research_fact(conn, industry)
            conn.commit()
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM research_facts WHERE stock_id IS NULL").fetchone()[0],
                1,
            )
        finally:
            conn.close()

    def test_api_groups_observed_and_forecast(self):
        conn = db.connect(self._db_path)
        try:
            for fact in [
                self._fact(stock_id=1, value_num=1242, period="2021Q1"),
                self._fact(stock_id=1, value_num=1449, period="2026Q3",
                           source_name="腾讯Q3公告", source_url="https://example.com/q3.pdf"),
                self._fact(stock_id=1, value_num=1521, period="2030Q3",
                           kind=ResearchFactKind.FORECAST, scenario="logistic",
                           confidence=ResearchConfidence.MEDIUM, caliber="模型预测"),
                self._fact(stock_id=1, value_num=1595, period="2030Q3",
                           kind=ResearchFactKind.FORECAST, scenario="linear",
                           confidence=ResearchConfidence.MEDIUM, caliber="模型预测"),
            ]:
                repository.save_research_fact(conn, fact)
            conn.commit()
        finally:
            conn.close()

        data = api.get_research_facts("00700.HK")
        self.assertEqual(len(data["series"]["wechat_combined_mau"]), 2)
        self.assertEqual(data["series"]["wechat_combined_mau"][0]["period"], "2021Q1")
        self.assertEqual(data["forecast"][0]["logistic"], 1521)
        self.assertEqual(data["forecast"][0]["linear"], 1595)
        self.assertEqual(data["forecast_target"], "wechat_combined_mau")
        self.assertEqual(len(data["sources"]), 2)
        self.assertEqual(data["unit"], "百万人(mn)")

    def test_api_empty_topic_returns_no_fake_zero(self):
        data = api.get_research_facts("00700.HK", topic="not_collected")
        self.assertEqual(data["series"], {})
        self.assertEqual(data["forecast"], [])


if __name__ == "__main__":
    unittest.main()
