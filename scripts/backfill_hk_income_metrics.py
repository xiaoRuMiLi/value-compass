"""把港股财报原文的 EBITDA / 非IFRS / 折旧摊销按报告期落库。

用法：python scripts/backfill_hk_income_metrics.py 00700.HK

落库到 extracted_financial_items；单季列与年初至今列用 report_type 区分，
绝不把单季值覆盖到年报口径。A 股无此类原文披露，直接跳过。
"""

from __future__ import annotations

import argparse
import sqlite3

from fundamental.config import paths
from fundamental.utils.symbols import parse_symbol


def main() -> None:
    parser = argparse.ArgumentParser(description="回填港股利润表原文补充口径")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 00700.HK")
    args = parser.parse_args()

    conn = sqlite3.connect(paths.db_path())
    try:
        from fundamental.services.hk_income_metrics_extract import extract_hk_income_metrics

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
            data = extract_hk_income_metrics(symbol)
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
                f"{symbol}: 写入 {count} 条原文口径，"
                f"区间 {items[0]['report_date']} ~ {items[-1]['report_date']}"
            )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
