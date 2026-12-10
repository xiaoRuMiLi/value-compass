"""采集 A 股历次股权融资（首发/增发/配股）净募资额，落 equity_raising。

数据源：东财数据中心 RPT_F10_CAPITAL_RAISE（F10「筹资分布」原始表）。
口径：NET_RAISE_FUNDS 为「净募集金额（元）」，不是发行总额；同表按 NOTICE_DATE 逐笔入库。
港股该报表不支持，明确标「不明」——不写 0，不编造。

用法：python scripts/collect_equity_raising.py 000333.SZ 000858.SZ 600519.SH
"""
from __future__ import annotations

import argparse
import json
import urllib.parse
import urllib.request
from pathlib import Path

from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_DC_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"

# 融资类型中文 → 英文枚举（与 equity_raising.raise_type 对齐）
_TYPE_MAP = {
    "首发新股": "ipo",
    "首发": "ipo",
    "增发新股": "seo",
    "增发": "seo",
    "配股": "rights",
    "可转债": "convertible",
}


def _fetch(code: str) -> list[dict]:
    params = {
        "reportName": "RPT_F10_CAPITAL_RAISE",
        "columns": "ALL",
        "filter": f'(SECURITY_CODE="{code}")',
        "pageNumber": "1",
        "pageSize": "100",
        "sortColumns": "NOTICE_DATE",
        "sortTypes": "-1",
    }
    url = _DC_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read())
    result = payload.get("result") or {}
    if not payload.get("success"):
        return []
    return result.get("data") or []


def collect(symbol: str) -> dict:
    code, market = parse_symbol(symbol)
    if market.value != "SZ" and market.value != "SH":
        return {"symbol": symbol, "status": "unknown", "reason": "港股不支持东财A股融资报表"}
    rows_raw = _fetch(code)
    if not rows_raw:
        return {"symbol": symbol, "status": "unknown", "reason": "接口无数据"}

    conn = db.connect()
    written = 0
    items = []
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"{symbol} 未入库，请先跑 scripts/fetch_data.py {symbol}")
        for r in rows_raw:
            notice = (str(r.get("NOTICE_DATE") or ""))[:10]
            amount = r.get("NET_RAISE_FUNDS")
            if not notice or amount is None:
                continue
            ftype_cn = r.get("FINANCE_TYPEE") or ""
            ftype = _TYPE_MAP.get(ftype_cn, ftype_cn or "unknown")
            quote = f"{notice} {ftype_cn} 净募集金额{float(amount):,.2f}元"
            items.append((stock_id, notice, ftype, None, float(amount), None, "CNY", _DC_URL, quote))
        # 先删该股票旧记录再插入（本表规模小，整表覆盖避免重复）
        conn.execute("delete from equity_raising where stock_id=?", (stock_id,))
        conn.executemany(
            "insert into equity_raising (stock_id,raise_date,raise_type,shares,amount,price,currency,source_url,source_quote) "
            "values (?,?,?,?,?,?,?,?,?)",
            items,
        )
        conn.commit()
        written = len(items)
    finally:
        conn.close()
    return {"symbol": symbol, "status": "ok", "written": written,
            "total_net_yi": round(sum(i[4] for i in items) / 1e8, 2), "items": items and [
                {"date": i[1], "type": i[2], "net_yi": round(i[4] / 1e8, 2)} for i in items]}


def main() -> None:
    parser = argparse.ArgumentParser(description="采集历次股权融资净募资额")
    parser.add_argument("symbols", nargs="+")
    args = parser.parse_args()
    for symbol in args.symbols:
        print(json.dumps(collect(symbol), ensure_ascii=False))


if __name__ == "__main__":
    main()
