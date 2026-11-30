"""产品线分部收入/毛利抽取与 dashboard 聚合测试。"""

from __future__ import annotations

import unittest
from pathlib import Path

from fundamental.services.research_dashboard import build_research_dashboard
from fundamental.services.segment_extract import _SEG_CN, _SEG_ORDER, collect_all, parse_annual
from fundamental.utils import paths


def _real_report(year: int) -> str:
    root = paths.project_root() / "data" / "archive" / "documents" / "00700" / str(year)
    files = list(root.glob("annual_report*.txt"))
    if not files:
        return ""
    return files[0].read_text(encoding="utf-8", errors="ignore")


class TestSegmentParse(unittest.TestCase):
    def test_vertical_table_parse(self):
        text = _real_report(2025)
        if not text:
            self.skipTest("腾讯 2025 年报归档不存在")
        result = parse_annual(text, 2025)
        segs = result["segments"]
        self.assertEqual(result["method"], "annual_report_vertical")
        self.assertIn("vas", segs)
        self.assertEqual(segs["vas"]["revenue"], 369281.0)
        self.assertEqual(segs["vas"]["gross_profit"], 222296.0)
        self.assertEqual(segs["total"]["revenue"], 751766.0)
        self.assertEqual(segs["vas"]["prior_revenue"], 319168.0)

    def test_all_five_segments(self):
        text = _real_report(2025)
        if not text:
            self.skipTest("腾讯 2025 年报归档不存在")
        result = parse_annual(text, 2025)
        for key in _SEG_ORDER:
            self.assertIn(key, result["segments"], f"missing segment {key}")

    def test_cross_year_consistency(self):
        """2025 年报的上年值应等于 2024 年报的当年值（逐年交叉校验）。"""
        root = paths.project_root() / "data" / "archive" / "documents" / "00700"
        if not root.exists():
            self.skipTest("腾讯年报归档不存在")
        data = collect_all(root, [2025, 2024, 2023])
        years = data["years"]
        if "vas" not in years.get(2025, {}).get("segments", {}):
            self.skipTest("年报解析未覆盖")
        vas_2024_from_2025 = years[2025]["segments"]["vas"].get("prior_revenue")
        vas_2024_direct = years[2024]["segments"]["vas"].get("revenue")
        if vas_2024_direct is not None and vas_2024_from_2025 is not None:
            self.assertEqual(vas_2024_from_2025, vas_2024_direct)

    def test_segment_labels_complete(self):
        for key in _SEG_ORDER:
            self.assertIn(key, _SEG_CN)


class TestSegmentDashboard(unittest.TestCase):
    def test_segment_history_in_dashboard(self):
        dashboard = build_research_dashboard("00700.HK")
        sh = dashboard.get("segment_history", [])
        if not sh:
            self.skipTest("分部数据未导入")
        self.assertTrue(all("segment" in r and "period" in r for r in sh))
        self.assertIn("segment_note", dashboard)
        self.assertIn("不披露分部经营利润", dashboard["segment_note"])
        # 2025 数据应含收入占比与毛利占比
        vas_2025 = next((r for r in sh if r["segment"] == "vas_revenue" and r["period"] == "2025"), None)
        self.assertIsNotNone(vas_2025)
        self.assertAlmostEqual(vas_2025["revenue_share"], 49.1, places=1)
        self.assertAlmostEqual(vas_2025["gross_margin"], 60.2, places=1)


if __name__ == "__main__":
    unittest.main()
