"""采集 A 股股本变动历年序列，落 share_capital_history。

用法：python scripts/collect_a_share_capital.py 000858.SZ [000333.SZ ...]

为什么需要：股东研究页「分红总金额 = 每股现金 × 除权日当时总股本」必须取
除权日当时股本，不能用最新股本倒推（五粮液 1998 年 2.4 亿股 → 现在 38.8 亿股，
差 16 倍）。东财 F10 权益变动报表覆盖上市以来历次送转/增发/配股，
日期与分红除权日对齐。港股股本走 collect_holders.py 的港股分支，不适用本脚本。

落库 source 标 eastmoney_f10_eh_equity，与港股 eastmoney_hkf10 区分。
"""

from __future__ import annotations

import argparse

from fundamental.providers.holding.eastmoney import EastmoneyHoldingProvider
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_COLUMNS = [
    "stock_id", "notice_date", "change_date", "total_shares", "hk_shares",
    "unhk_shares", "change_reason", "source",
]


def collect(symbol: str, start: str | None = None, end: str | None = None) -> dict:
    code, market = parse_symbol(symbol)
    if market.value == "HK":
        raise SystemExit(f"{symbol} 是港股，港股股本请走 scripts/collect_holders.py。")

    rows = EastmoneyHoldingProvider().fetch_a_share_capital_history(symbol, start=start, end=end)
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"{symbol} 未入库，请先跑 scripts/fetch_data.py {symbol}")
        payload = [
            (stock_id, r["notice_date"], r["change_date"], r["total_shares"],
             r["hk_shares"], r["unhk_shares"], r["change_reason"], "eastmoney_f10_eh_equity")
            for r in rows
        ]
        col_sql = ", ".join(_COLUMNS)
        placeholder_sql = ", ".join("?" for _ in _COLUMNS)
        conn.executemany(
            f"INSERT OR REPLACE INTO share_capital_history ({col_sql}) "
            f"VALUES ({placeholder_sql})",
            payload,
        )
        conn.commit()
        return {
            "symbol": symbol,
            "written": len(payload),
            "first_date": min((r["change_date"] for r in rows), default=None),
            "last_date": max((r["change_date"] for r in rows), default=None),
        }
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="采集 A 股股本变动历史")
    parser.add_argument("symbols", nargs="+")
    parser.add_argument("--start", help="起始日期 YYYY-MM-DD")
    parser.add_argument("--end", help="结束日期 YYYY-MM-DD")
    args = parser.parse_args()
    for symbol in args.symbols:
        print(symbol, collect(symbol, start=args.start, end=args.end))


if __name__ == "__main__":
    main()
