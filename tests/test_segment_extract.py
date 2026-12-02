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

    def test_segment_revenues_are_distinct_and_reconcile(self):
        """防回归：名称乱序曾导致所有分部都被赋成合计值，产品线六图重合。"""
        text = _real_report(2025)
        if not text:
            self.skipTest("腾讯 2025 年报归档不存在")
        result = parse_annual(text, 2025)
        segs = result["segments"]
        parts = [segs[k]["revenue"] for k in _SEG_ORDER[:4]]
        self.assertEqual(len(set(parts)), 4, "四个分部收入不应相同")
        self.assertNotEqual(segs["total"]["revenue"], segs["vas"]["revenue"])
        # 勾稽：四分部之和 = 合计（允许 1 百万元舍入差）
        self.assertLess(
            abs(sum(parts) - segs["total"]["revenue"]), 1,
            "四分部之和应等于合计",
        )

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

    def test_share_fields_for_trend_charts(self):
        """历史贡献走势图依赖 revenue_share / gross_share 逐年齐全且堆叠为 100%。"""
        dashboard = build_research_dashboard("00700.HK")
        sh = dashboard.get("segment_history", [])
        if not sh:
            self.skipTest("分部数据未导入")
        seg_keys = [f"{k}_revenue" for k in _SEG_ORDER if k != "total"]
        years = sorted({r["period"] for r in sh})
        self.assertGreaterEqual(len(years), 2)
        for year in years:
            rows = {r["segment"]: r for r in sh if r["period"] == year}
            for field in ("revenue_share", "gross_share"):
                vals = [rows[k][field] for k in seg_keys if k in rows and rows[k][field] is not None]
                # 早期年份可能缺个别分部，但只要有值，合计应≈100（100% 堆叠）
                if vals:
                    self.assertAlmostEqual(sum(vals), 100.0, places=0,
                                           msg=f"{year} {field} sum={sum(vals)}")
        # 利润贡献占比逐年应可比（2025 增值服务毛利占比最高）
        vas_2025 = next((r for r in sh if r["segment"] == "vas_revenue" and r["period"] == "2025"), None)
        self.assertIsNotNone(vas_2025)
        self.assertAlmostEqual(vas_2025["gross_share"], 52.6, places=1)


class CnProductLineTest(unittest.TestCase):
    """A 股白酒「分产品」表解析：防金额小数点/拆行标签/勾稽错配回归。"""

    def test_parse_wuliangye_2025_product_lines(self) -> None:
        from fundamental.services.segment_extract_cn import parse_product_lines, _total_revenue

        path = paths.project_root() / "data/archive/documents/000858/2025/annual_report_2025_report.txt"
        if not path.exists():
            self.skipTest("五粮液 2025 年报归档不存在")
        result = parse_product_lines(path.read_text(encoding="utf-8", errors="ignore"), 2025)
        segs = result.get("segments") or {}
        self.assertEqual(set(segs), {"liquor", "wly", "other_liquor"})
        # 年报披露值（元）：酒类 371.04 亿 / 五粮液产品 279.36 亿 / 其他酒 91.68 亿
        self.assertAlmostEqual(segs["liquor"]["revenue"] / 1e8, 371.04, places=1)
        self.assertAlmostEqual(segs["wly"]["revenue"] / 1e8, 279.36, places=1)
        self.assertAlmostEqual(segs["other_liquor"]["revenue"] / 1e8, 91.68, places=1)
        # 毛利率优先取年报披露值，不用毛利/收入现算覆盖
        self.assertAlmostEqual(segs["wly"]["gross_margin"], 89.55, places=1)
        self.assertAlmostEqual(segs["other_liquor"]["gross_margin"], 66.10, places=1)
        # 分产品收入须与酒类合计勾稽
        self.assertAlmostEqual(
            segs["wly"]["revenue"] + segs["other_liquor"]["revenue"],
            segs["liquor"]["revenue"], delta=1e4,
        )
        self.assertAlmostEqual(_total_revenue(path.read_text(encoding="utf-8", errors="ignore")) / 1e8, 405.29, places=1)

    def test_english_annual_report_product_lines(self) -> None:
        from fundamental.services.segment_extract_cn import parse_product_lines, _total_revenue

        path = paths.project_root() / "data/archive/documents/000858/2023/annual_report_2023_report.txt"
        if not path.exists():
            self.skipTest("五粮液 2023 英文年报归档不存在")
        text = path.read_text(encoding="utf-8", errors="ignore")
        result = parse_product_lines(text, 2023)
        segs = result.get("segments") or {}
        self.assertIn("wly", segs)
        self.assertIn("other_liquor", segs)
        # 英文表标签拆行（Of which: / Wuliangye-branded / Baijiu products）须归一
        self.assertAlmostEqual(segs["wly"]["revenue"] / 1e8, 628.04, places=1)
        # 营业总收入取 Operating revenue (RMB)，不是分行业酒类口径
        self.assertAlmostEqual(_total_revenue(text) / 1e8, 832.72, places=1)

    def test_maotai_vertical_and_inline_product_lines(self) -> None:
        """茅台 2021-2024 竖排 + 2025 一行多列，两子项须与酒类合计勾稽。"""
        from fundamental.services.segment_extract_cn import collect_all_cn

        root = paths.project_root() / "data/archive/documents/600519"
        if not root.exists():
            self.skipTest("茅台年报归档不存在")
        years = collect_all_cn(root, [2021, 2022, 2023, 2024, 2025])["years"]
        self.assertEqual(set(years), {2021, 2022, 2023, 2024, 2025})
        for year, data in years.items():
            segs = data["segments"]
            self.assertIn("maotai", segs, f"{year} 缺茅台酒")
            self.assertIn("series_liquor", segs, f"{year} 缺系列酒")
            self.assertIn("liquor", segs, f"{year} 缺酒类合计")
            # 两子项之和 = 酒类合计（年报分行业披露值或代码算，精确勾稽）
            self.assertAlmostEqual(
                segs["maotai"]["revenue"] + segs["series_liquor"]["revenue"],
                segs["liquor"]["revenue"], delta=1e4,
                msg=f"{year} 分产品收入与酒类合计不勾稽",
            )
            self.assertIsNotNone(data["total_revenue"], f"{year} 营业总收入缺失")
        # 关键披露值（亿元）：2025 茅台酒 1465.00 / 系列酒 222.75 / 营业总收入 1720.54
        self.assertAlmostEqual(years[2025]["segments"]["maotai"]["revenue"] / 1e8, 1465.00, places=1)
        self.assertAlmostEqual(years[2025]["segments"]["series_liquor"]["revenue"] / 1e8, 222.75, places=1)
        self.assertAlmostEqual(years[2025]["total_revenue"] / 1e8, 1720.54, places=1)
        self.assertAlmostEqual(years[2025]["segments"]["maotai"]["gross_margin"], 93.53, places=1)


if __name__ == "__main__":
    unittest.main()
