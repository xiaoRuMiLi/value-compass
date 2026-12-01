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


class TestArchiveDocSelection(unittest.TestCase):
    """抽取范围：最近 N 份年报 + 最新年度全部季报。"""

    ROWS = [
        {"id": 1, "doc_type": "annual_report", "period": "2025"},
        {"id": 2, "doc_type": "annual_report", "period": "2024"},
        {"id": 3, "doc_type": "annual_report", "period": "2023"},
        {"id": 4, "doc_type": "q1_report", "period": "2026"},
        {"id": 5, "doc_type": "semi_report", "period": "2026"},
        {"id": 6, "doc_type": "q3_report", "period": "2026"},
        {"id": 7, "doc_type": "q1_report", "period": "2025"},
    ]

    def test_latest_year_interims_included_with_annual_reports(self):
        selected = rre._select_doc_rows(self.ROWS, 3)
        self.assertEqual({r["id"] for r in selected}, {1, 2, 3, 4, 5, 6})

    def test_older_interims_excluded(self):
        selected = rre._select_doc_rows(self.ROWS, 3)
        self.assertNotIn(7, [r["id"] for r in selected])

    def test_max_docs_limits_only_annual_reports(self):
        selected = rre._select_doc_rows(self.ROWS, 2)
        self.assertEqual({r["id"] for r in selected}, {1, 2, 4, 5, 6})

    def test_period_suffix_for_interims(self):
        self.assertEqual(rre._PERIOD_SUFFIX, {
            "q1_report": "Q1", "semi_report": "H1", "q3_report": "Q3"})


class TestOffTopicFilter(unittest.TestCase):
    """产品/行业口径：资本运作、会计科目、纯财务业绩不得入库。"""

    def test_financial_noise_rejected(self):
        for claim in [
            "公司于联交所以总代价约800亿港元购回合共153,415,000股股份。",
            "公司披露已派发末期股息409.66亿港元。",
            "应收账款主要指应收营销服务客户及代理商的款项。",
            "因上述收购交易确认商誉约人民币52亿元。",
            "捐款主要包括用于SSV及CPP项目的捐款约人民币16.80亿元。",
            "一般及行政开支增长由于研发开支增加及折旧费用增加。",
        ]:
            with self.subTest(claim=claim):
                self.assertTrue(rre._is_off_topic(claim), claim)

    def test_pure_financial_growth_rejected(self):
        self.assertTrue(rre._is_off_topic("公司称二零二五年收入同比增长14%至人民币7,518亿元。"))
        self.assertTrue(rre._is_off_topic("公司称毛利同比增长21%至人民币4,226亿元，毛利率由53%提升至56%。"))

    def test_business_driven_facts_kept(self):
        for claim in [
            "公司称金融科技及企业服务收入同比增长8%至人民币2,294亿元。",
            "营销服务收入增长受益于AI驱动的广告精准定向。",
            "公司主要提供增值服务、营销服务以及金融科技及企业服务。",
        ]:
            with self.subTest(claim=claim):
                self.assertFalse(rre._is_off_topic(claim), claim)

    def test_off_topic_fact_blocked_in_extraction(self):
        doc = {
            "doc_id": 1, "doc_type": "annual_report", "period": "2025",
            "title": "2025 年报", "source_url": "https://example.com/ar.pdf",
        }
        quote = "年度内公司以总代价约800亿港元购回合共153,415,000股股份。"
        seg = {"index": 1, "section": "财务附注", "text": quote}
        with patch.object(rre, "chat_json", return_value={"facts": [{
            "dimension": "business_model",
            "claim": "公司于联交所以总代价约800亿港元购回股份。",
            "quote": quote, "confidence": "high", "reason": "",
        }]}):
            self.assertEqual(rre._extract_one_segment(seg, doc), [])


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
            "claim": "增值服务收入增长14%至7,518亿元",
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
