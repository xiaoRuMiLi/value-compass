"""小米分部解析器单测：旧口径（4分部）/ 新口径（手机×AIoT+汽车）与勾稽。

解析器统一输出百万元（年报千元÷1000）；collect_all 的年份键为 int。
"""

from __future__ import annotations

import unittest

from fundamental.services import segment_extract_xiaomi as sx
from fundamental.utils import paths


class XiaomiSegmentExtractorTests(unittest.TestCase):
    def test_old_caliber_2023(self) -> None:
        path = paths.project_root() / "data/archive/documents/01810/2023/annual_report_2023_results_23f3444ebbc6.txt"
        if not path.exists():
            self.skipTest("小米 2023 年报归档不存在")
        result = sx.parse_annual(path.read_text(encoding="utf-8", errors="ignore"), 2023)
        self.assertEqual(result.get("keys"), sx._OLD_KEYS)
        self.assertTrue(result.get("tables"))
        rev = result["tables"][0]["revenue"]  # 百万元
        # 2023：手机 1574.6 亿 / 合计 2709.7 亿（年报千元值÷1000）
        self.assertAlmostEqual(rev[0], 157461.3, places=0)
        self.assertAlmostEqual(rev[4], 270970.1, places=0)
        self.assertLess(abs(sum(rev[:4]) - rev[4]), 2)

    def test_new_caliber_2025_with_auto(self) -> None:
        path = paths.project_root() / "data/archive/documents/01810/2025/annual_report_2025_results_ae69424ac451.txt"
        if not path.exists():
            self.skipTest("小米 2025 年报归档不存在")
        result = sx.parse_annual(path.read_text(encoding="utf-8", errors="ignore"), 2025)
        self.assertEqual(result.get("keys"), sx._NEW_KEYS)
        self.assertTrue(result.get("tables"))
        rev = result["tables"][0]["revenue"]
        # 2025：手机×AIoT 3512 亿 + 汽车 1061 亿 = 总计 4573 亿
        self.assertAlmostEqual(rev[4], 351217.2, places=0)
        self.assertAlmostEqual(rev[5], 106069.5, places=0)
        self.assertAlmostEqual(rev[6], 457286.7, places=0)
        self.assertLess(abs(sum(rev[:4]) - rev[4]), 2)
        self.assertLess(abs(rev[4] + rev[5] - rev[6]), 2)

    def test_two_year_tables_in_one_report(self) -> None:
        path = paths.project_root() / "data/archive/documents/01810/2025/annual_report_2025_results_ae69424ac451.txt"
        if not path.exists():
            self.skipTest("小米 2025 年报归档不存在")
        result = sx.parse_annual(path.read_text(encoding="utf-8", errors="ignore"), 2025)
        # 2025 年报同表披露 2025 + 2024 两年
        self.assertEqual(len(result["tables"]), 2)
        self.assertAlmostEqual(result["tables"][1]["revenue"][6], 365906.3, places=0)

    def test_collect_all_fills_prior_year(self) -> None:
        root = paths.project_root() / "data/archive/documents/01810"
        if not root.exists():
            self.skipTest("小米财报归档不存在")
        parsed = sx.collect_all(root, [2025, 2024, 2023, 2022, 2021])
        years = parsed["years"]
        self.assertIn("auto", years[2025]["segments"])
        self.assertIn("auto", years[2024]["segments"])  # 2024 由 2025 年报上年列补齐
        self.assertNotIn("auto", years[2023]["segments"])  # 旧年份无汽车分部，留空不编造

    def test_total_gross_profit_matches_sum(self) -> None:
        """合计毛利必须取年报合计行，且与各分部（含其他）求和一致。"""
        root = paths.project_root() / "data/archive/documents/01810"
        if not root.exists():
            self.skipTest("小米财报归档不存在")
        years = sx.collect_all(root, [2025, 2024, 2023])["years"]
        for year in (2023, 2024, 2025):
            total = years[year].get("total_gross_profit")
            self.assertIsNotNone(total, f"{year} 合计毛利缺失")
            seg_sum = sum(
                v["gross_profit"] for v in years[year]["segments"].values()
                if v.get("gross_profit") is not None
            )
            self.assertLess(abs(total - seg_sum), 1, f"{year} 合计毛利与分部求和不符")

    def test_payload_gross_share_not_null(self) -> None:
        """利润贡献占比图依赖 gross_share；小米此前因缺分母全为 null。"""
        from scripts.collect_segments import build_payload_xiaomi

        payload = build_payload_xiaomi("01810.HK")
        points = payload["series"].get("phone_revenue", [])
        self.assertTrue(points)
        self.assertTrue(all(p.get("gross_share") is not None for p in points))
        # 2025 手机毛利占比约 19.9%（分母含其他分部）
        y2025 = next(p for p in points if p["period"] == "2025")
        self.assertAlmostEqual(y2025["gross_share"], 19.9, places=1)


if __name__ == "__main__":
    unittest.main()
