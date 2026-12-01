"""生意模式业务树拆解测试：上下文编号、引用白名单、指纹、缓存降级。"""

from __future__ import annotations

import unittest

from fundamental.services.business_tree import (
    _fingerprint,
    _sanitize_content,
    breakdown,
    build_context,
    load_cached,
)
from fundamental.services.research_dashboard import build_research_dashboard


class TestBusinessTreeContext(unittest.TestCase):
    def setUp(self):
        self.dashboard = build_research_dashboard("00700.HK")
        if not self.dashboard.get("topics"):
            self.skipTest("研究数据未导入")

    def test_context_has_numbered_refs(self):
        ctx, refs = build_context(self.dashboard)
        self.assertIn("引用编号 M<n>", ctx)
        self.assertIn("引用编号 F<n>", ctx)
        self.assertIn("产品线分部历史", ctx)
        self.assertGreater(len(refs), 20)
        self.assertTrue(any(r["kind"] == "metric" for r in refs.values()))
        self.assertTrue(any(r["kind"] == "fact" for r in refs.values()))
        # 编号格式 M<n>/F<n>，且每条财报引文都带 doc_id（可跳财报）。
        for key in refs:
            self.assertRegex(key, r"^[MF]\d+$")
        facts = [r for r in refs.values() if r["kind"] == "fact"]
        if facts:
            self.assertTrue(all(f.get("doc_id") for f in facts), "财报引文应能反查 doc_id 供跳转")

    def test_ref_ids_stable(self):
        _, a = build_context(self.dashboard)
        _, b = build_context(build_research_dashboard("00700.HK"))
        self.assertEqual(list(a), list(b), "同一数据的引用编号顺序应稳定")

    def test_fingerprint_stable(self):
        self.assertEqual(_fingerprint(self.dashboard), _fingerprint(self.dashboard))
        self.assertEqual(len(_fingerprint(self.dashboard)), 12)


class TestReferenceWhitelist(unittest.TestCase):
    def test_fabricated_refs_removed(self):
        refs = {"F1": {"kind": "fact"}, "M2": {"kind": "metric"}}
        raw = {
            "one_liner": "测试",
            "segments": [{
                "name": "分部", "revenue_share": "49%", "summary": "说明",
                "evidence": ["F1", "F999", "NOTAREF"],
                "children": [{
                    "name": "子业务", "business_model": "怎么挣钱",
                    "momentum": "势头", "evidence": ["M2", "F888"], "confidence": "high",
                }],
            }],
            "cross_checks": [{"point": "洞察", "evidence": ["F1", "F777"]}],
            "sharp_risks": [{"point": "风险", "evidence": ["M2", "F666"]}],
            "data_gaps": ["缺口"],
        }
        out = _sanitize_content(raw, refs)
        self.assertEqual(out["segments"][0]["evidence"], ["F1"])
        self.assertEqual(out["segments"][0]["children"][0]["evidence"], ["M2"])
        self.assertEqual(out["cross_checks"][0]["evidence"], ["F1"])
        self.assertEqual(out["sharp_risks"][0]["evidence"], ["M2"])

    def test_duplicate_refs_deduped(self):
        refs = {"F1": {"kind": "fact"}}
        raw = {"segments": [{"name": "x", "evidence": ["F1", "f1", "F1"]}]}
        out = _sanitize_content(raw, refs)
        self.assertEqual(out["segments"][0]["evidence"], ["F1"])


class TestBreakdown(unittest.TestCase):
    def test_load_cached_or_breakdown(self):
        """缓存命中或实时生成，二者至少其一可用；无 LLM 时降级不报错。"""
        result = load_cached("00700.HK")
        if result is None:
            result = breakdown("00700.HK")
        self.assertIsInstance(result, dict)
        self.assertIn("available", result)
        self.assertIn("refs", result)
        if result["available"]:
            c = result["content"]
            self.assertIn("one_liner", c)
            self.assertTrue(c["segments"])
            self.assertTrue(any(seg.get("children") for seg in c["segments"]))
            # 每条引用的编号都必须在 refs 映射里（白名单已生效）。
            for seg in c["segments"]:
                for ref in seg.get("evidence", []):
                    self.assertIn(ref, result["refs"])
                for ch in seg["children"]:
                    for ref in ch.get("evidence", []):
                        self.assertIn(ref, result["refs"])


if __name__ == "__main__":
    unittest.main()
