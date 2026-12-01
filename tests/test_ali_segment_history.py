"""阿里 FY2022–FY2026 多年分部血缘归并测试。

校验三件事：
1. 四份年报能解析出 5 个财年，金额与年报原文一致（不改写原值）；
2. 业务血缘归并正确（旧分部→4 大业务群），original_parts 保留原始分部名；
3. 合并收入完全可比、口径断点标注到位、Dashboard 正确透传。
"""

from __future__ import annotations

import unittest
from pathlib import Path

from fundamental.services.ali_segment_history import (
    ARCH_BREAKS, GROUPS, parse_all,
)
from fundamental.services.research_dashboard import build_research_dashboard
from fundamental.storage import db


def _annual_txts() -> dict[str, Path]:
    conn = db.init_db()
    try:
        rows = conn.execute(
            "SELECT period, local_path FROM documents WHERE stock_id=5 "
            "AND doc_type='annual_report' ORDER BY period DESC"
        ).fetchall()
    finally:
        conn.close()
    out = {}
    for r in rows:
        if r["local_path"]:
            txt = Path(r["local_path"][:-4] + ".txt")
            if txt.is_file():
                out[str(r["period"])] = txt
    return out


class TestAliSegmentHistory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = _annual_txts()
        cls.res = parse_all(cls.docs) if cls.docs else None

    def test_parse_all_five_years(self):
        if not self.res:
            self.skipTest("阿里年报归档不存在")
        self.assertTrue(self.res["ok"])
        self.assertEqual(self.res["years"], ["2022", "2023", "2024", "2025", "2026"])

    def test_revenue_matches_annual_report(self):
        """金额取年报披露原值，FY2026 与 FY2022 关键值与原文核对。"""
        if not self.res:
            self.skipTest("阿里年报归档不存在")
        cc = {p["period"]: p for p in self.res["series"]["china_commerce_revenue"]}
        cloud = {p["period"]: p for p in self.res["series"]["cloud_revenue"]}
        # FY2026：中国电商 554,217、云智能 158,132（年报原文，单位百万元）
        self.assertEqual(cc["2026"]["value"], 554217.0)
        self.assertEqual(cloud["2026"]["value"], 158132.0)
        # FY2022：旧架构「中国商业」591,580、「云业务」74,568
        self.assertEqual(cc["2022"]["value"], 591580.0)
        self.assertEqual(cloud["2022"]["value"], 74568.0)

    def test_bloodline_merge_parts(self):
        """其他业务群由多个旧分部归并时，保留原始分部名并标注 is_merged。"""
        if not self.res:
            self.skipTest("阿里年报归档不存在")
        others = {p["period"]: p for p in self.res["series"]["all_others_revenue"]}
        # FY2022 旧架构：本地生活+菜鸟+数字媒体+创新业务 四个分部归并
        self.assertTrue(others["2022"]["is_merged"])
        names = [x["name"] for x in others["2022"]["original_parts"]]
        self.assertEqual(len(names), 4)
        self.assertIn("菜鳥", names)
        # FY2026 新架构：仅「所有其他」一个分部，披露原值
        self.assertFalse(others["2026"]["is_merged"])
        self.assertEqual([x["name"] for x in others["2026"]["original_parts"]], ["所有其他"])

    def test_arch_labels(self):
        """每个数据点标注架构，跨架构对比可被识别。"""
        if not self.res:
            self.skipTest("阿里年报归档不存在")
        cc = {p["period"]: p["arch"] for p in self.res["series"]["china_commerce_revenue"]}
        self.assertEqual(cc["2022"], "legacy")
        self.assertEqual(cc["2023"], "transitional")
        self.assertEqual(cc["2026"], "current")

    def test_total_revenue_fully_comparable(self):
        """合并收入覆盖 5 年、单调递增、带断点标注，是唯一完全可比线。"""
        if not self.res:
            self.skipTest("阿里年报归档不存在")
        totals = self.res["total_revenue"]
        self.assertEqual([p["period"] for p in totals], ["2022", "2023", "2024", "2025", "2026"])
        vals = [p["value"] for p in totals]
        self.assertEqual(vals, [853062.0, 868687.0, 941168.0, 996347.0, 1023670.0])
        self.assertTrue(all(vals[i] < vals[i + 1] for i in range(len(vals) - 1)))
        breaks = {p["period"] for p in totals if p["is_break"]}
        self.assertEqual(breaks, {"2023", "2025"})

    def test_arch_break_notes(self):
        self.assertIn("2023", ARCH_BREAKS)
        self.assertIn("2025", ARCH_BREAKS)
        self.assertIn("淘天", ARCH_BREAKS["2023"])
        self.assertIn("中国电商集团", ARCH_BREAKS["2025"])


class TestAliHistoryDashboard(unittest.TestCase):
    def test_dashboard_carries_five_years_and_breaks(self):
        d = build_research_dashboard("09988.HK")
        sh = d["segment_history"]
        if not sh:
            self.skipTest("阿里分部数据未导入")
        years = sorted({s["period"] for s in sh})
        self.assertEqual(years, ["2022", "2023", "2024", "2025", "2026"])
        profile = d["segment_profile"]
        self.assertTrue(profile["has_total_line"])
        self.assertEqual(len(profile["arch_breaks"]), 2)
        self.assertIn("口径断点", d["segment_note"])
        # 分部行带架构与原始分部字段
        seg = next(s for s in sh if s["segment"] == "all_others_revenue" and s["period"] == "2022")
        self.assertEqual(seg["arch"], "legacy")
        self.assertTrue(seg["is_merged"])
        self.assertGreater(len(seg["original_parts"]), 1)

    def test_total_row_present(self):
        d = build_research_dashboard("09988.HK")
        totals = [s for s in d["segment_history"] if s["segment"] == "total_revenue"]
        self.assertEqual(len(totals), 5)
        self.assertTrue(all(s["is_total"] for s in totals))


if __name__ == "__main__":
    unittest.main()
