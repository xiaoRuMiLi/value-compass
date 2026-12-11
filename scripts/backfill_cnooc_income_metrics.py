"""把中海油（00883.HK）年报原文的 DD&A 与研发开支补充口径落库。

用法：python scripts/backfill_cnooc_income_metrics.py 00883.HK

落库到 extracted_financial_items；两者均为年度 FY 值，report_date=YYYY-12-31，
不差分单季、不与腾讯 EBITDA 调节表口径混写。抽不到的年份留空，不用 0 补数。
"""

from __future__ import annotations

import argparse
import sqlite3

from fundamental.config import paths
from fundamental.utils.symbols import parse_symbol


def main() -> None:
    parser = argparse.ArgumentParser(description="回填中海油利润表原文补充口径")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 00883.HK")
    args = parser.parse_args()

    conn = sqlite3.connect(paths.db_path())
    try:
        from fundamental.services.cnooc_income_metrics_extract import (
            extract_cnooc_income_metrics,
        )

        for symbol in args.symbols:
            code, market = parse_symbol(symbol)
            if market.value != "HK" or code != "00883":
                print(f"{symbol}: 本脚本仅适用于中海油 00883.HK，跳过")
                continue
            row = conn.execute("SELECT id FROM stocks WHERE code = ?", (code,)).fetchone()
            if not row:
                print(f"{symbol}: 库内无此股票，跳过")
                continue
            stock_id = row[0]
            data = extract_cnooc_income_metrics(symbol)
            items = data.get("items") or []
            if not items:
                print(f"{symbol}: {data.get('reason') or '未抽到数据'}，跳过")
                continue

            count = 0
            for item in items:
                million = item.get("value_million")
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
                f"{symbol}: 写入 {count} 条年度补充口径，"
                f"区间 {items[0]['report_date']} ~ {items[-1]['report_date']}"
            )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
