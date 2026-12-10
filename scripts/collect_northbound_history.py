"""采集沪深港通（北向）个股持股历史，落 northbound 表。

数据源：东财数据中心 RPT_MUTUAL_STOCK_NORTHSTA。
注意：HOLD_SHARES 单位为「万股」，HOLD_MARKET_CAP 单位为「万元」，入库统一换算为股/元。
2024-08 后交易所停止披露个股日度持股明细，改为季度披露，故日度序列止于 2024-08-16。

用法：python scripts/collect_northbound_history.py 000333.SZ 000858.SZ 600519.SH
"""
from __future__ import annotations

import argparse
import json
import urllib.parse
import urllib.request

from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_BASE = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
_PAGE = 500  # 单页上限保守取 500


def _fetch(code: str) -> list[dict]:
    rows: list[dict] = []
    page = 1
    while True:
        params = {
            "reportName": "RPT_MUTUAL_STOCK_NORTHSTA",
            "columns": "ALL",
            "filter": f'(SECURITY_CODE="{code}")',
            "pageNumber": str(page),
            "pageSize": str(_PAGE),
            "sortColumns": "TRADE_DATE",
            "sortTypes": "-1",
        }
        url = _BASE + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read())
        result = payload.get("result") or {}
        data = result.get("data") or []
        rows.extend(data)
        if not data or page * _PAGE >= (result.get("count") or 0):
            break
        page += 1
    return rows


def collect(symbol: str) -> dict:
    code, market = parse_symbol(symbol)
    if market.value not in ("SZ", "SH"):
        return {"symbol": symbol, "status": "unknown", "reason": "港股无北向持股"}
    rows_raw = _fetch(code)
    if not rows_raw:
        return {"symbol": symbol, "status": "unknown", "reason": "接口无数据"}

    conn = db.connect()
    written = 0
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"{symbol} 未入库，请先跑 scripts/fetch_data.py {symbol}")
        items = []
        seen_dates: set[str] = set()
        for r in rows_raw:
            date = (str(r.get("TRADE_DATE") or ""))[:10]
            shares = r.get("HOLD_SHARES")
            ratio = r.get("HOLD_SHARES_RATIO")
            if not date or shares is None or date in seen_dates:
                continue
            seen_dates.add(date)
            # 万股 -> 股；比率字段已是 %
            items.append((stock_id, date, float(shares) * 1e4, float(ratio) if ratio is not None else None))
        conn.execute("delete from northbound where stock_id=?", (stock_id,))
        conn.executemany(
            "insert into northbound (stock_id,trade_date,hold_shares,hold_ratio) values (?,?,?,?)",
            items,
        )
        conn.commit()
        written = len(items)
        dates = sorted(i[1] for i in items)
    finally:
        conn.close()
    return {"symbol": symbol, "status": "ok", "written": written,
            "date_range": [dates[0], dates[-1]] if dates else None}


def main() -> None:
    parser = argparse.ArgumentParser(description="采集沪深港通个股持股历史")
    parser.add_argument("symbols", nargs="+")
    args = parser.parse_args()
    for symbol in args.symbols:
        print(json.dumps(collect(symbol), ensure_ascii=False))


if __name__ == "__main__":
    main()
