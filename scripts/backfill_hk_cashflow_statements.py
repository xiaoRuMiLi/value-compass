"""把港股财报原文的简明现金流量表按报告期落库。

用法：python scripts/backfill_hk_cashflow_statements.py 00700.HK

与 `backfill_hk_cashflow.py` 的 TTM 拆分不同：本脚本落的是三大现金流净额、
现金净增加额、期初/期末现金及汇率影响，保留单季/累计口径，供现金流拆解视图使用。
"""

from __future__ import annotations

import argparse
import sqlite3

from fundamental.config import paths
from fundamental.utils.symbols import parse_symbol


def main() -> None:
    parser = argparse.ArgumentParser(description="回填港股现金流量表原文口径")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 00700.HK")
    args = parser.parse_args()

    conn = sqlite3.connect(paths.db_path())
    try:
        from fundamental.services.hk_cashflow_extract import extract_hk_cashflow

        for symbol in args.symbols:
            code, market = parse_symbol(symbol)
            if market.value != "HK":
                print(f"{symbol}: 仅港股支持原文口径回填，跳过")
                continue
            row = conn.execute("SELECT id FROM stocks WHERE code = ?", (code,)).fetchone()
            if not row:
                print(f"{symbol}: 库内无此股票，跳过")
                continue
            stock_id = row[0]
            data = extract_hk_cashflow(symbol)
            items = data.get("items") or []
            if not items:
                print(f"{symbol}: {data.get('reason') or '未抽到数据'}，跳过")
                continue

            count = 0
            for item in items:
                million = item["value_million"]
                if million is None:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO extracted_financial_items "
                    "(stock_id, field_code, report_date, report_type, value_cny, original_value, "
                    " currency, unit, fx_rate, fx_source, quote, source_doc, source_path, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        stock_id, item["field_code"], item["report_date"], item["report_type"],
                        round(million * 1e6, 2), million, "CNY", "百万元", 1.0,
                        item.get("method"), item.get("quote"),
                        item.get("source"), item.get("source_path"), "verified",
                    ),
                )
                count += 1
            conn.commit()
            print(
                f"{symbol}: 写入 {count} 条现金流原文口径，"
                f"区间 {items[0]['report_date']} ~ {items[-1]['report_date']}"
            )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
