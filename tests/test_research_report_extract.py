"""第二条研究链路：LLM 财报抽取的核验闸门、落库与 dashboard 聚合测试。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from fundamental.models import ChatMessage, ResearchConfidence
from fundamental.services import research_report_extract as rre
from fundamental.services.research_dashboard import build_research_dashboard
from fundamental.storage import db, repository


class TestClaimNumbers(unittest.TestCase):
    def test_all_numbers_in_quote_pass(self):
        self.assertTrue(rre._claim_numbers_in_quote(
            "收入增长14%至7,518亿元", "收入同比增長14% 至人民幣7,518億元"))

    def test_fabricated_number_rejected(self):
        self.assertFalse(rre._claim_numbers_in_quote(
            "收入增长15%至7,518亿元", "收入同比增長14% 至人民幣7,518億元"))

    def test_no_numbers_passes(self):
        self.assertTrue(rre._claim_numbers_in_quote("公司提升了产品体验", "公司持续提升产品体验"))


class TestSegmentExtraction(unittest.TestCase):
    DOC = {
        "doc_id": 1, "doc_type": "annual_report", "period": "2025",
        "title": "2025 年报", "source_url": "https://example.com/ar.pdf",
    }
    SEG = {"index": 1, "section": "管理层讨论", "text": "公司收入同比增長14% 至人民幣7,518億元。"}

    def _run(self, llm_result):
        with patch.object(rre, "chat_json", return_value=llm_result):
            return rre._extract_one_segment(self.SEG, self.DOC, "00700.HK")

    def test_verified_quote_accepted(self):
        result = self._run({"facts": [{
            "dimension": "business_model",
            "claim": "收入增长14%至7,518亿元",
            "quote": "公司收入同比增長14% 至人民幣7,518億元。",
            "confidence": "high", "reason": "直接陈述",
        }]})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["confidence"], "high")
        self.assertEqual(result[0]["period"], "2025")

    def test_unverifiable_quote_rejected(self):
        result = self._run({"facts": [{
            "dimension": "business_model", "claim": "收入创新高",
            "quote": "这句话根本不在原文里", "confidence": "high", "reason": "",
        }]})
        self.assertEqual(result, [])

    def test_claim_number_mismatch_rejected(self):
        result = self._run({"facts": [{
            "dimension": "business_model", "claim": "收入增长99%至7,518亿元",
            "quote": "公司收入同比增長14% 至人民幣7,518億元。",
            "confidence": "high", "reason": "",
        }]})
        self.assertEqual(result, [])

    def test_invalid_dimension_rejected(self):
        result = self._run({"facts": [{
            "dimension": "made_up", "claim": "某事实",
            "quote": "公司收入同比增長14% 至人民幣7,518億元。",
            "confidence": "high", "reason": "",
        }]})
        self.assertEqual(result, [])


class TestDashboardReportFacts(unittest.TestCase):
    """研报抽取事实应单独成列，不混入数值 metric grid，且来源级别 A。"""

    def test_report_facts_separated(self):
        # 用真实库里已导入的腾讯数据验证（导入脚本已跑过）；无则跳过
        dashboard = build_research_dashboard("00700.HK")
        rf = dashboard.get("report_facts", [])
        if not rf:
            self.skipTest("腾讯研报抽取事实尚未导入")
        self.assertIn("claim", rf[0])
        self.assertIn("quote", rf[0])
        self.assertIn("confidence", rf[0])
        self.assertTrue(all(item.get("dimension") in rre._ALLOWED_DIMENSIONS for item in rf))
        self.assertTrue(all(item.get("quote") for item in rf))
        # 不带 value_num 混入数值指标
        for topic in dashboard["topics"].values():
            self.assertNotIn("report_extracted", topic["metrics"])


if __name__ == "__main__":
    unittest.main()
