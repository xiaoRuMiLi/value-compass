"""产品与行业 LLM 解读 + 财报引文跳转字段测试。"""

from __future__ import annotations

import unittest

from fundamental.services.research_dashboard import build_research_dashboard
from fundamental.services.research_interpret import (
    _build_context,
    _fingerprint,
    interpret,
    load_cached,
)


class TestResearchInterpret(unittest.TestCase):
    def test_context_covers_all_data_sources(self):
        dashboard = build_research_dashboard("00700.HK")
        if not dashboard.get("topics"):
            self.skipTest("研究数据未导入")
        ctx = _build_context(dashboard)
        # 全量数据都要进上下文：数值主题 / 产品线分部 / 财报引文 / 交叉验证
        self.assertIn("【", ctx)
        self.assertIn("产品线分部历史", ctx)
        self.assertIn("LLM 从财报原文抽取的事实", ctx)
        self.assertIn("增值服务", ctx)
        self.assertGreater(len(ctx), 1000)

    def test_fingerprint_stable(self):
        dashboard = build_research_dashboard("00700.HK")
        self.assertEqual(_fingerprint(dashboard), _fingerprint(dashboard))
        self.assertEqual(len(_fingerprint(dashboard)), 12)

    def test_load_cached_or_interpret(self):
        """缓存命中或实时生成，二者至少其一可用；无 LLM 时降级不报错。"""
        result = load_cached("00700.HK")
        if result is None:
            result = interpret("00700.HK")
        self.assertIsInstance(result, dict)
        self.assertIn("available", result)
        if result["available"]:
            c = result["content"]
            self.assertIn("one_liner", c)
            self.assertIn("product_view", c)
            self.assertIn("industry_view", c)
            self.assertIn("sharp_risks", c)
            self.assertTrue(c["one_liner"])


class TestReportFactJump(unittest.TestCase):
    def test_report_facts_have_doc_id(self):
        dashboard = build_research_dashboard("00700.HK")
        rf = dashboard.get("report_facts", [])
        if not rf:
            self.skipTest("财报抽取事实未导入")
        with_id = [f for f in rf if f.get("doc_id")]
        self.assertEqual(len(with_id), len(rf), "每条研报引文都应能反查到财报文档用于跳转")
        # 2025 年报 doc_id 在库里是 49
        y2025 = [f for f in rf if f["period"] == "2025"]
        if y2025:
            self.assertTrue(all(f["doc_id"] > 0 for f in y2025))


if __name__ == "__main__":
    unittest.main()
