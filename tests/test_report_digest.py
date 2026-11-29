"""当期财报要点库的纯逻辑单测：落库复用、指纹失效、降级与按科目定向。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fundamental.services.narrative import _report_digest as rd
from fundamental.storage import db, repository


def _fake_doc(period: str = "2023") -> dict[str, Any]:
    return {
        "doc_type": "annual_report",
        "period": period,
        "title": f"{period} 年报原文",
        "local_path": "",
    }


class ReportDigestTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "test.db"
        conn = db.init_db(self.db_path)
        try:
            conn.execute(
                "INSERT OR IGNORE INTO stocks (id, code, market, name) VALUES (?, ?, ?, ?)",
                (999, "TEST", "SH", "测试"),
            )
            conn.commit()
        finally:
            conn.close()
        self._patcher = patch.object(rd.db, "init_db", side_effect=lambda _p=None: db.connect(self.db_path))
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def test_focus_key_ignores_order_and_duplicates(self) -> None:
        a = rd.focus_key(["归母净利润", "毛利", "其他收益"])
        b = rd.focus_key(["其他收益", "归母净利润", "毛利", "毛利"])
        self.assertEqual(a, b)
        self.assertNotEqual(a, rd.focus_key(["归母净利润", "营收"]))

    def test_missing_documents_return_unavailable_without_llm(self) -> None:
        with patch.object(rd, "_select_documents", return_value=[]), \
             patch.object(rd, "chat_json", side_effect=AssertionError("不应调用模型")):
            result = rd.ensure_report_digest("TEST.SH", "2022年报", ["归母净利润"])
        self.assertFalse(result["available"])
        self.assertIn("未归档", result["reason"])
        self.assertEqual(result["原文引文"], [])

    def test_cached_digest_reused_when_fingerprint_matches(self) -> None:
        txt = Path(self._tmp.name) / "2023.txt"
        txt.write_text("二零二三年毛利同比增加，主要由於高毛利率收入增长。", encoding="utf-8")
        selected = [(_fake_doc(), txt, txt.read_text(encoding="utf-8"))]
        payload = {"报告期": "2023年报", "关注科目": ["毛利"], "要点": [], "原文引文": []}
        conn = db.init_db(self.db_path)
        try:
            repository.save_report_digest(
                conn,
                symbol="TEST.SH", period="2023年报", focus_key=rd.focus_key(["毛利"]),
                doc_fingerprint=rd._doc_fingerprint([(txt, selected[0][2])]),
                version=rd._DIGEST_VERSION, payload=payload, summary="", segment_count=1,
                failed_segments=0, generated_at="2026-01-01T00:00:00+00:00",
            )
            conn.commit()
        finally:
            conn.close()
        with patch.object(rd, "_select_documents", return_value=selected), \
             patch.object(rd, "chat_json", side_effect=AssertionError("命中缓存不应调用模型")):
            result = rd.ensure_report_digest("TEST.SH", "2023年报", ["毛利"])
        self.assertTrue(result["cached"])
        self.assertEqual(result["报告期"], "2023年报")

    def test_refresh_and_changed_document_force_full_read(self) -> None:
        txt = Path(self._tmp.name) / "2023.txt"
        txt.write_text("第一段原文，含公司归因说明。", encoding="utf-8")
        selected = [(_fake_doc(), txt, txt.read_text(encoding="utf-8"))]
        conn = db.init_db(self.db_path)
        try:
            repository.save_report_digest(
                conn,
                symbol="TEST.SH", period="2023年报", focus_key=rd.focus_key(["毛利"]),
                doc_fingerprint="stale-fingerprint", version=rd._DIGEST_VERSION,
                payload={"报告期": "旧"}, summary="", segment_count=1,
                failed_segments=0, generated_at="2026-01-01T00:00:00+00:00",
            )
            conn.commit()
        finally:
            conn.close()
        calls: list[list[Any]] = []

        def fake_chat(messages: list[Any], **_kwargs: Any) -> dict[str, Any]:
            calls.append(messages)
            return {"summary": "公司说明毛利上升。", "excerpts": []}

        with patch.object(rd, "_select_documents", return_value=selected), \
             patch.object(rd, "has_live_llm", return_value=True), \
             patch.object(rd, "load_prompt", return_value="system"), \
             patch.object(rd, "split_report", return_value=[{"section": "正文", "text": "第一段原文"}]), \
             patch.object(rd, "chat_json", side_effect=fake_chat):
            result = rd.ensure_report_digest("TEST.SH", "2023年报", ["毛利"], refresh=True)
        self.assertFalse(result["cached"])
        self.assertTrue(result["available"])
        self.assertEqual(len(calls), 1)
        self.assertIn("毛利", str(calls[0][1].content))
        conn = db.init_db(self.db_path)
        try:
            saved = repository.get_report_digest(conn, "TEST.SH", "2023年报", rd.focus_key(["毛利"]))
        finally:
            conn.close()
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertNotEqual(saved["doc_fingerprint"], "stale-fingerprint")

    def test_fabricated_quote_is_rejected(self) -> None:
        txt = Path(self._tmp.name) / "2023.txt"
        txt.write_text("二零二三年毛利同比增加，主要由於高毛利率收入增长。", encoding="utf-8")
        selected = [(_fake_doc(), txt, txt.read_text(encoding="utf-8"))]

        def fake_chat(_messages: list[Any], **_kwargs: Any) -> dict[str, Any]:
            return {
                "summary": "归纳",
                "excerpts": [
                    {"quote": "主要由於高毛利率收入增长", "section": "正文", "why": "毛利"},
                    {"quote": "虚构的公司说明绝不存在于原文中", "section": "正文", "why": "毛利"},
                ],
            }

        with patch.object(rd, "_select_documents", return_value=selected), \
             patch.object(rd, "has_live_llm", return_value=True), \
             patch.object(rd, "load_prompt", return_value="system"), \
             patch.object(rd, "split_report", return_value=[{"section": "正文", "text": "原文"}]), \
             patch.object(rd, "chat_json", side_effect=fake_chat):
            result = rd.ensure_report_digest("TEST.SH", "2023年报", ["毛利"])
        self.assertEqual(len(result["原文引文"]), 1)
        self.assertIn("毛利率", result["原文引文"][0]["原文"])


if __name__ == "__main__":
    unittest.main()
