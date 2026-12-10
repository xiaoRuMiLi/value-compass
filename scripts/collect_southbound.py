"""采集港股通（南向）个股持股日序列，落 southbound_holdings。

用法：python scripts/collect_southbound.py 00700.HK [01810.HK ...]

数据流：东财 datacenter RPT_MUTUAL_STOCK_HOLDRANKS → 按交易日去重 → 幂等落库。
底层数据来自港交所 CCASS 参与者持股，免费接口只保留近端约两年，
覆盖范围由数据本身决定，不伪造更早数据。

口径要点：
- 港股通(沪) MUTUAL_TYPE=002 与港股通(深)=004 返回的是同一份合并持股数，
  必须按交易日去重；相加会让南向持股翻倍。
- 持股数与占比带交易日一起落库，排序、展示都用交易日，不用公告日。
"""

from __future__ import annotations

import argparse

from fundamental.providers.holding.eastmoney import EastmoneyHoldingProvider
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_COLUMNS = [
    "stock_id", "trade_date", "hold_shares", "hold_market_cap",
    "hold_shares_ratio", "close_price", "participant_num",
]


def collect(symbol: str, start: str | None = None, end: str | None = None) -> dict:
    code, market = parse_symbol(symbol)
    if market.value != "HK":
        raise SystemExit(f"{symbol} 不是港股，港股通南向持股只适用于港股。")

    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"{symbol} 未入库，请先跑 scripts/fetch_data.py {symbol}")
        rows = EastmoneyHoldingProvider().fetch_southbound_holdings(
            symbol, start=start, end=end
        )
        payload = [
            (stock_id, r["trade_date"], r["hold_shares"], r["hold_market_cap"],
             r["hold_shares_ratio"], r["close_price"], r["participant_num"])
            for r in rows
        ]
        col_sql = ", ".join(_COLUMNS)
        placeholder_sql = ", ".join("?" for _ in _COLUMNS)
        conn.executemany(
            f"INSERT OR REPLACE INTO southbound_holdings ({col_sql}) VALUES ({placeholder_sql})",
            payload,
        )
        conn.commit()
        return {
            "written": len(payload),
            "first_date": min((r["trade_date"] for r in rows), default=None),
            "last_date": max((r["trade_date"] for r in rows), default=None),
        }
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="采集港股通（南向）个股持股")
    parser.add_argument("symbols", nargs="+")
    parser.add_argument("--start", help="起始日期 YYYY-MM-DD")
    parser.add_argument("--end", help="结束日期 YYYY-MM-DD")
    args = parser.parse_args()
    for symbol in args.symbols:
        print(f"{symbol}: {collect(symbol, start=args.start, end=args.end)}")


if __name__ == "__main__":
    main()
