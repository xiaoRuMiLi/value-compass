"""阿里分部收入 / 经调整 EBITA 抽取与 dashboard 口径测试。"""

from __future__ import annotations

import unittest
from pathlib import Path

from fundamental.services.ali_segment_extract import _SEG_CN, _SEG_ORDER, collect, parse_annual
from fundamental.services.research_dashboard import build_research_dashboard
from fundamental.storage import db
from fundamental.utils import paths


def _latest_annual_txt() -> Path | None:
    conn = db.init_db()
    try:
        row = conn.execute(
            "SELECT local_path FROM documents WHERE stock_id=5 AND doc_type='annual_report' "
            "ORDER BY period DESC, id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    if not row or not row["local_path"]:
        return None
    txt = Path(row["local_path"][:-4] + ".txt")
    return txt if txt.is_file() else None


class TestAliSegmentParse(unittest.TestCase):
    def test_parse_latest_annual(self):
        txt = _latest_annual_txt()
        if txt is None:
            self.skipTest("阿里年报归档不存在")
        res = parse_annual(txt, "2026")
        segs = res["segments"]
        self.assertIn("cloud", segs)
        # FY2026 云智能集团收入 158,132 百万元、EBITA 14,265（与年报原文核对）
        self.assertEqual(segs["cloud"]["2026"]["revenue"], 158132.0)
        self.assertEqual(segs["cloud"]["2026"]["ebita"], 14265.0)
        # 合并收入 1,023,670
        self.assertEqual(res["total"]["2026"]["revenue"], 1023670.0)

    def test_collect_two_years(self):
        txt = _latest_annual_txt()
        if txt is None:
            self.skipTest("阿里年报归档不存在")
        res = collect(txt, "2026")
        self.assertTrue(res["ok"])
        self.assertEqual(res["years"], ["2025", "2026"])
        for seg in _SEG_ORDER:
            pts = res["series"].get(f"{seg}_revenue", [])
            self.assertEqual(len(pts), 2, f"{seg} 应有两年数据")
            for p in pts:
                self.assertIn("ebita", p)
                self.assertIn("revenue_share", p)
        self.assertIn("china_commerce", _SEG_CN)

    def test_negative_ebita_preserved(self):
        """国际数字商业 EBITA 为负，须保留负值，不截断为 0。"""
        txt = _latest_annual_txt()
        if txt is None:
            self.skipTest("阿里年报归档不存在")
        res = collect(txt, "2026")
        intl = {p["period"]: p for p in res["series"]["international_revenue"]}
        self.assertLess(intl["2026"]["ebita"], 0)
        self.assertLess(intl["2025"]["ebita"], 0)


class TestAliDashboardCaliber(unittest.TestCase):
    def test_ali_uses_ebita_caliber(self):
        d = build_research_dashboard("09988.HK")
        if not d.get("segment_history"):
            self.skipTest("阿里分部数据未导入")
        profile = d["segment_profile"]
        self.assertEqual(profile["profit_field"], "ebita")
        self.assertEqual(profile["profit_label"], "经调整 EBITA")
        self.assertIsNone(profile["profit_share_field"])
        self.assertIn("经调整 EBITA", d["segment_note"])
        self.assertNotIn("腾讯年报不披露", d["segment_note"])
        # ebita 字段透传到前端
        seg = d["segment_history"][0]
        self.assertIn("ebita", seg)

    def test_tencent_still_gross_caliber(self):
        d = build_research_dashboard("00700.HK")
        if not d.get("segment_history"):
            self.skipTest("腾讯分部数据未导入")
        profile = d["segment_profile"]
        self.assertEqual(profile["profit_field"], "gross_profit")
        self.assertEqual(profile["profit_share_field"], "gross_share")
        self.assertIn("腾讯年报不披露", d["segment_note"])


if __name__ == "__main__":
    unittest.main()
