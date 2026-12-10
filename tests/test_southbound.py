"""港股通（南向）持股采集的单测：沪深通道去重、字段映射、A 股不适用。"""

from __future__ import annotations

import unittest

from fundamental.providers.holding.eastmoney import EastmoneyHoldingProvider


class _FakeClient:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def get_json(self, url: str, params: dict | None = None, **kwargs) -> dict:
        page = int((params or {}).get("pageNumber", 1))
        return {"result": {"data": self.rows if page == 1 else []}}


def _row(date: str, mutual_type: str, shares: float) -> dict:
    return {
        "TRADE_DATE": f"{date} 00:00:00",
        "MUTUAL_TYPE": mutual_type,
        "HOLD_SHARES": shares,
        "HOLD_MARKET_CAP": shares * 300,
        "HOLD_SHARES_RATIO": 12.22,
        "CLOSE_PRICE": 350.2,
        "PARTICIPANT_NUM": 2,
    }


class SouthboundProviderTest(unittest.TestCase):
    def test_dedup_sh_and_sz_channels(self) -> None:
        """港股通沪/深返回同一份合并持股数，同日只能留一条，不能相加。"""
        client = _FakeClient([
            _row("2026-12-09", "002", 1_112_395_579),
            _row("2026-12-09", "004", 1_112_395_579),  # 同一天同值，必须去重
            _row("2026-12-08", "002", 1_112_086_078),
        ])
        rows = EastmoneyHoldingProvider(client=client).fetch_southbound_holdings("00700.HK")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["trade_date"], "2026-12-09")
        self.assertEqual(rows[0]["hold_shares"], 1_112_395_579)
        self.assertNotIn("mutual_type", rows[0])

    def test_date_range_filter(self) -> None:
        client = _FakeClient([
            _row("2026-12-09", "002", 100), _row("2026-01-01", "002", 50),
        ])
        rows = EastmoneyHoldingProvider(client=client).fetch_southbound_holdings(
            "00700.HK", start="2026-06-01"
        )
        self.assertEqual([r["trade_date"] for r in rows], ["2026-12-09"])

    def test_a_share_returns_empty(self) -> None:
        """南向持股只适用于港股，A 股不能拿北向数据冒充。"""
        rows = EastmoneyHoldingProvider(client=_FakeClient([])).fetch_southbound_holdings(
            "600519.SH"
        )
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
