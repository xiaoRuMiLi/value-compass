"""港股融资额核查的单测：无命中时不能因空样例报错，也不能写 0。"""

from __future__ import annotations

import sqlite3
import unittest

from fundamental.services.shareholder_research import equity_raising_summary


class _Conn:
    """包裹 sqlite3 连接，提供 execute（_rows 需要 row_factory 可写）。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    @property
    def row_factory(self):
        return self._conn.row_factory

    @row_factory.setter
    def row_factory(self, value) -> None:
        self._conn.row_factory = value

    def execute(self, sql, params=()):
        return self._conn.execute(sql, params)


def _make_conn(checks: list[tuple]) -> _Conn:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "create table hk_raising_check (stock_id integer, keyword text, "
        "announcement_count integer, sample_titles text)"
    )
    conn.executemany(
        "insert into hk_raising_check values (?, ?, ?, ?)", checks
    )
    conn.commit()
    return _Conn(conn)


class HkRaisingSummaryTest(unittest.TestCase):
    def test_empty_sample_does_not_crash(self) -> None:
        """配售 0 条 → sample_titles='[]'，不能索引越界。"""
        result = equity_raising_summary(_make_conn([
            (1, "配售", 0, "[]"),
            (1, "供股", 0, "[]"),
        ]), 1, True)
        self.assertTrue(result["checked"])
        self.assertEqual(result["direct_hits"], 0)
        self.assertIsNone(result["total_yi"])
        self.assertIn("不写融资额 0", result["note"])
        self.assertEqual([c["sample"] for c in result["checks"]], [None, None])

    def test_non_financing_hits_are_explained(self) -> None:
        """認購/發行新股命中不算股权融资。"""
        result = equity_raising_summary(_make_conn([
            (1, "認購", 3, '[{"date":"2014-03-10","title":"認購JD.COM股份"}]'),
            (1, "發行新股", 27, '[{"date":"2023-05-18","title":"根據股份獎勵計劃發行新股份"}]'),
        ]), 1, True)
        self.assertEqual(result["direct_hits"], 0)
        self.assertIn("均非公司自身股权融资", result["note"])

    def test_spinoff_hits_are_not_own_financing(self) -> None:
        """招股章程/全球發售命中若为分拆上市，结论仍是未见自身融资。"""
        result = equity_raising_summary(_make_conn([
            (1, "全球發售", 2, '[{"date":"2017-11-07","title":"建議分拆CHINA LITERATURE LIMITED全球發售"}]'),
            (1, "招股章程", 1, '[{"date":"2017-10-26","title":"建議分拆...刊發招股章程"}]'),
        ]), 1, True)
        self.assertEqual(result["direct_hits"], 3)
        self.assertIn("未见公司自身配售/供股融资", result["note"])
        self.assertIsNone(result["total_yi"])

    def test_no_check_table_returns_unknown(self) -> None:
        """没有任何检索记录就保持不明，不假装已核查。"""
        conn = sqlite3.connect(":memory:")
        result = equity_raising_summary(_Conn(conn), 1, True)
        self.assertFalse(result["checked"])
        self.assertIsNone(result["total_yi"])


if __name__ == "__main__":
    unittest.main()
