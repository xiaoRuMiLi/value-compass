"""采集十大流通股东历年序列（含临时公告披露期次）。

用法：python scripts/collect_holders.py 000333.SZ [600519.SH ...]

与 sync_stock 的区别：sync 只拉 F10 PageAjax 的最近一期；本脚本走 datacenter
报表回溯到上市首期，用于股东研究页的「历年持仓变化」。
"""

from __future__ import annotations

import argparse
from pathlib import Path

from fundamental.providers.holding.eastmoney import EastmoneyHoldingProvider
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_COLUMNS = [
    "stock_id", "report_date", "rank", "holder_name", "holder_category",
    "hold_num", "hold_ratio", "change_num", "change_ratio", "is_new", "market_value",
]
_TOP_COLUMNS = [
    "stock_id", "report_date", "rank", "holder_name", "holder_code", "shares_type",
    "is_holdorg", "hold_num", "hold_ratio", "change_num", "change_ratio", "is_new",
    "market_value",
]
_HOLDER_NUM_COLUMNS = [
    "stock_id", "end_date", "holder_total_num", "total_num_ratio", "holder_a_num",
    "holder_b_num", "avg_free_shares", "avg_freeshares_ratio", "price", "avg_hold_amt",
    "hold_focus", "hold_ratio_total", "freehold_ratio_total",
]
_FUND_COLUMNS = [
    "stock_id", "end_date", "fund_code", "fund_name", "hold_num",
    "hold_market_value", "change_num",
]
_SHARE_CAPITAL_COLUMNS = [
    "stock_id", "notice_date", "change_date", "total_shares", "hk_shares",
    "unhk_shares", "change_reason",
]
_HK_MAJOR_COLUMNS = [
    "stock_id", "report_date", "holder_name", "hold_shares", "share_type", "source",
]


def _replace_many(conn, table: str, columns: list[str], rows: list[tuple]) -> int:
    """OR REPLACE 幂等写入。

    不用 repository.insert_many（OR IGNORE）：同一报告期可能已被 sync_stock 走
    F10 PageAjax 写过，那条路径拿不到 change_num / market_value 等字段，
    IGNORE 会让旧的不完整行挡住新数据。
    """
    col_sql = ", ".join(columns)
    placeholder_sql = ", ".join("?" for _ in columns)
    conn.executemany(
        f"INSERT OR REPLACE INTO {table} ({col_sql}) VALUES ({placeholder_sql})", rows
    )
    return len(rows)


def _collect_hk(
    conn, provider: EastmoneyHoldingProvider, symbol: str, stock_id: int,
    stats: dict[str, object], start: str | None, end: str | None,
) -> dict[str, object]:
    """港股分支：只采股本变动，明确标注 A 股专用表不适用。"""
    rows = provider.fetch_share_capital_history(symbol, start=start, end=end)
    payload = [
        (
            stock_id, r["notice_date"], r["change_date"], r["total_shares"],
            r["hk_shares"], r["unhk_shares"], r["change_reason"],
        )
        for r in rows
    ]
    stats["share_capital"] = {
        "written": _replace_many(conn, "share_capital_history", _SHARE_CAPITAL_COLUMNS, payload),
        "periods": len({r["change_date"] for r in rows}),
        "buyback_periods": sum(1 for r in rows if "购回" in (r["change_reason"] or "")),
    }
    # 主要股东权益披露：港交所 DI 站点无凭证访问返回 403，走东财港股 F10 转载口径。
    major = provider.fetch_hk_major_holders(symbol)
    major_payload = [
        (stock_id, r["report_date"], r["holder_name"], r["hold_shares"],
         r["share_type"], "eastmoney_hkf10")
        for r in major
    ]
    stats["hk_major_holders"] = {
        "written": _replace_many(conn, "hk_major_holders", _HK_MAJOR_COLUMNS, major_payload),
        "report_dates": sorted({r["report_date"] for r in major}),
        "note": "东财港股 F10 转载港交所权益披露；接口占比字段恒为 0，页面用报告期总股本折算占比。",
    }
    stats["not_applicable"] = (
        "港股不披露十大股东/十大流通股东/股东户数，东财 A 股 F10 报表对港股返回空；"
        "基金持股 jjcg 同样不覆盖港股。这些表对港股保持为空是数据源限制，不是漏采；"
        "主要股东已单独落在 hk_major_holders。"
    )
    conn.commit()
    return stats


def collect(symbol: str, start: str | None = None, end: str | None = None) -> dict[str, object]:
    provider = EastmoneyHoldingProvider()
    code, market = parse_symbol(symbol)
    conn = db.init_db()
    stats: dict[str, object] = {}
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"{symbol} 未入库，请先跑 scripts/fetch_data.py {symbol}")

        # 港股走独立分支：东财 A 股 F10 报表（十大股东/股东户数/基金持股）对港股
        # 全部返回空，强行写入只会得到 0 行并让人误以为「港股无股东」。
        # 港股可取的是股本变动，它是回购注销的硬证据。
        if market.value == "HK":
            return _collect_hk(conn, provider, symbol, stock_id, stats, start, end)

        # 1) 十大流通股东（无限售口径）
        rows = provider.fetch_circulating_holders_history(symbol, start=start, end=end)
        payload = [
            (
                stock_id, r.report_date, r.rank, r.holder_name,
                r.holder_category.value if r.holder_category else None,
                r.hold_num, r.hold_ratio, r.change_num, r.change_ratio,
                1 if r.is_new else 0, r.market_value,
            )
            for r in rows if r.rank is not None
        ]
        # rank 为空的行无法定位（UNIQUE 依赖 rank），丢弃而不是编序号污染排名口径。
        stats["circulating"] = {
            "written": _replace_many(conn, "circulating_holders", _COLUMNS, payload),
            "periods": len({r.report_date for r in rows}),
        }

        # 2) 十大股东（总股本口径，含沪港通/港股通名义持有人）
        top = provider.fetch_top_holders_history(symbol, start=start, end=end)
        top_payload = [
            (
                stock_id, r["report_date"], r["rank"], r["holder_name"], r["holder_code"],
                r["shares_type"], r["is_holdorg"], r["hold_num"], r["hold_ratio"],
                r["change_num"], r["change_ratio"], 1 if r["is_new"] else 0,
                r["market_value"],
            )
            for r in top if r["rank"] is not None
        ]
        stats["top_holders"] = {
            "written": _replace_many(conn, "top_holders", _TOP_COLUMNS, top_payload),
            "periods": len({r["report_date"] for r in top}),
        }

        # 3) 股东户数历年
        hn = provider.fetch_holder_number_history(symbol, start=start, end=end)
        hn_payload = [
            (
                stock_id, r["end_date"], r["holder_total_num"], r["total_num_ratio"],
                r["holder_a_num"], r["holder_b_num"], r["avg_free_shares"],
                r["avg_freeshares_ratio"], r["price"], r["avg_hold_amt"], r["hold_focus"],
                r["hold_ratio_total"], r["freehold_ratio_total"],
            )
            for r in hn
        ]
        stats["holder_number"] = {
            "written": _replace_many(conn, "holder_number_history", _HOLDER_NUM_COLUMNS, hn_payload),
            "periods": len({r["end_date"] for r in hn}),
        }

        # 4) 基金持股（最近一期，页首卡片用）
        funds = provider.fetch_fund_holdings_top(symbol)
        fund_payload = [
            (
                stock_id, r["end_date"], r["fund_code"], r["fund_name"],
                r["hold_num"], r["hold_market_value"], None,
            )
            for r in funds if r["fund_code"]
        ]
        stats["fund_holdings"] = {
            "written": _replace_many(conn, "fund_holdings", _FUND_COLUMNS, fund_payload),
            "periods": len({r["end_date"] for r in funds}),
        }
        conn.commit()
    finally:
        conn.close()
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="采集十大流通股东历年序列")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 000333.SZ")
    parser.add_argument("--start", help="起始报告期 YYYY-MM-DD")
    parser.add_argument("--end", help="结束报告期 YYYY-MM-DD")
    args = parser.parse_args()
    for symbol in args.symbols:
        print(f"{symbol}: {collect(symbol, start=args.start, end=args.end)}")


if __name__ == "__main__":
    main()
