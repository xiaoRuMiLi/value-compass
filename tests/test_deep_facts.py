"""深度事实包：全科目历史、全文审计压缩、疑点扫描。"""

from __future__ import annotations

import unittest

from fundamental.services.narrative import _deep_facts as df
from fundamental.services.narrative import _statement_group_narrative as sg


def _item(name: str, latest: float, series: list[float]) -> dict:
    return {
        "name": name,
        "latest": latest,
        "latest_single": series[-1] if series else None,
        "values": series,
        "single_values": series,
        "yoy": 10.0,
        "source_label": "test",
    }


class DeepFactsTest(unittest.TestCase):
    def test_all_items_view_covers_every_item_and_long_window(self) -> None:
        items = [_item(f"科目{i}", i, [float(j) for j in range(20)]) for i in range(5)]
        view = {"labels": [f"2026Q{j % 4}" for j in range(20)],
                "sections": {"g": {"name": "组", "items": items}}}
        rows = df.all_items_view(view, flow=True)
        self.assertEqual(len(rows), 5, "必须返回全部科目，不是 top3")
        self.assertEqual(len(rows[0]["最近单季亿元"]), df.DEEP_RECENT)
        self.assertEqual(rows[0]["分组"], "g")

    def test_audit_brief_keeps_negative_and_forward(self) -> None:
        audit = {
            "available": True,
            "立场分布": {"negative": 2, "forward": 1, "positive": 5, "neutral": 5},
            "原文摘录": [
                {"原文": "负面" * 20, "立场": "negative", "科目": "减值"},
                {"原文": "前瞻" * 20, "立场": "forward", "科目": "计划"},
            ] + [
                {"原文": f"中性{i}" * 20, "立场": "neutral", "科目": "其它"}
                for i in range(8)
            ],
        }
        brief = df.audit_brief(audit, limit=5)
        stances = [row["立场"] for row in brief["原文摘录"]]
        self.assertIn("negative", stances)
        self.assertIn("forward", stances)
        self.assertEqual(len(stances), 5)

    def test_suspicious_scan_flags_unexplained_large_move(self) -> None:
        item = {
            "科目": "折旧与摊销合计（现金流）",
            "最近单季亿元": [
                {"期": "2026Q2", "值": 10.0}, {"期": "2026Q3", "值": 5.0},
            ],
        }
        facts = {
            "报告期": "2026-09-30", "关键科目": [item],
        }
        audit = {
            "available": True,
            "原文摘录": [{"原文": "公司讨论了收入和利润的增长情况"}],
        }
        import unittest.mock as mock
        with mock.patch(
            "fundamental.services.narrative._report_full_audit.ensure_full_audit",
            return_value=audit,
        ):
            df.attach_audit(facts, "600519.SH")
        susp = facts["审计疑点"]
        self.assertEqual(len(susp), 1)
        self.assertEqual(susp[0]["科目"], "折旧与摊销合计（现金流）")
        self.assertFalse(susp[0]["原文是否提及"])
        self.assertIn("未摘到公司解释", susp[0]["提示"])

    def test_suspicious_scan_skips_small_move(self) -> None:
        item = {
            "科目": "存货",
            "最近单季亿元": [
                {"期": "2026Q2", "值": 10.0}, {"期": "2026Q3", "值": 10.5},
            ],
        }
        facts = {"报告期": "2026-09-30", "关键科目": [item]}
        import unittest.mock as mock
        with mock.patch(
            "fundamental.services.narrative._report_full_audit.ensure_full_audit",
            return_value={"available": False, "原文摘录": []},
        ):
            df.attach_audit(facts, "600519.SH")
        self.assertEqual(facts["审计疑点"], [])

    def test_deep_payload_includes_audit_and_all_items(self) -> None:
        facts = {
            "报表": "利润表", "报告期": "2026-09-30",
            "全科目历史": [{
                "科目": "营业收入", "分组": "g",
                "最新累计亿元": 100.0, "最新单季亿元": 100.0,
                "最近累计亿元": [{"期": "2026Q2", "值": 90.0}, {"期": "2026Q3", "值": 100.0}],
            }],
            "全文审计": {"available": True, "原文摘录": [], "要点": []},
            "当期财报要点": {"available": True, "原文引文": []},
            "跨表验证": {},
        }
        payload = sg._deep_payload(facts)
        self.assertIn("全文审计", payload)
        self.assertEqual(len(payload["全科目历史"]), 1)


if __name__ == "__main__":
    unittest.main()
