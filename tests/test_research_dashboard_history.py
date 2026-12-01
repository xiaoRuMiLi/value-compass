"""研究页 dashboard 的用户规模历史序列输出测试。

页面 mau-chart 依赖 topics.user_metrics_history.history：
- 已披露点与双情景预测分列，不互相覆盖；
- 序列按 period 升序，供前端画实线 + 预测虚线；
- 无数据时不应出现假 0 序列。
"""

from __future__ import annotations

import unittest

from fundamental.services.research_dashboard import build_research_dashboard


class TestResearchDashboardHistory(unittest.TestCase):
    def test_mau_history_series_present_and_sorted(self):
        d = build_research_dashboard("00700.HK")
        bucket = d["topics"].get("user_metrics_history", {})
        hist = bucket.get("history", {})
        if not hist:
            self.skipTest("用户规模数据未导入")

        self.assertIn("wechat_combined_mau", hist)
        pts = hist["wechat_combined_mau"]
        self.assertGreater(len(pts), 10)

        # 期次升序
        periods = [p["period"] for p in pts]
        self.assertEqual(periods, sorted(periods))

        # 已披露与预测同时在列
        kinds = {p["kind"] for p in pts}
        self.assertIn("observed", kinds)
        self.assertIn("forecast", kinds)

        # 预测点保留情景标签，供前端分画两条虚线
        fc = [p for p in pts if p["kind"] == "forecast"]
        scenarios = {p["scenario"] for p in fc}
        self.assertTrue({"linear", "logistic"}.issubset(scenarios))

        # 每个点都有数值与来源（不写假 0、不留空串）
        for p in pts:
            self.assertIsNotNone(p["value"])
            self.assertTrue(p["source"])

    def test_metrics_only_latest_not_overwritten_by_history(self):
        """历史序列不影响指标卡：metrics 仍是单个最新值/情景并列键。"""
        d = build_research_dashboard("00700.HK")
        metrics = d["topics"].get("user_metrics_history", {}).get("metrics", {})
        if not metrics:
            self.skipTest("用户规模数据未导入")
        self.assertIn("wechat_combined_mau", metrics)
        self.assertIn("wechat_combined_mau · linear", metrics)
        self.assertIn("wechat_combined_mau · logistic", metrics)
        # metrics 里的主指标应是最新已披露值（2026Q3 = 1449），不是历史首值或预测值
        self.assertEqual(metrics["wechat_combined_mau"]["period"], "2026Q3")
        self.assertEqual(metrics["wechat_combined_mau"]["value"], 1449.0)

    def test_ali_history_has_no_fake_forecast(self):
        """阿里 88VIP 只有两个已披露点，不应凭空生成预测。"""
        d = build_research_dashboard("09988.HK")
        hist = d["topics"].get("user_metrics_history", {}).get("history", {})
        if "ali_88vip_members" not in hist:
            self.skipTest("阿里用户规模数据未导入")
        pts = hist["ali_88vip_members"]
        self.assertGreaterEqual(len(pts), 1)
        self.assertTrue(all(p["kind"] == "observed" for p in pts))


if __name__ == "__main__":
    unittest.main()
