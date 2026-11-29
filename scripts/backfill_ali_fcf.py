"""把阿里巴巴财报原文的单季自由现金流回填到 extracted_financial_items。

用法：python scripts/backfill_ali_fcf.py 09988.HK

阿里 3 月财年制、调节表口径与腾讯不同，用专用抽取器 ali_fcf_extract。
只写 FCF_DISCLOSED 字段，不碰其它科目；INSERT OR REPLACE 幂等。
"""

from __future__ import annotations

import argparse
import sqlite3

from fundamental.config import paths
from fundamental.utils.symbols import parse_symbol


def main() -> None:
    parser = argparse.ArgumentParser(description="回填阿里原文单季自由现金流")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 09988.HK")
    args = parser.parse_args()

    conn = sqlite3.connect(paths.db_path())
    try:
        from fundamental.services.ali_fcf_extract import extract_ali_fcf

        for symbol in args.symbols:
            code, market = parse_symbol(symbol)
            if code != "09988" or market.value != "HK":
                print(f"{symbol}: 本脚本仅适用于阿里巴巴 09988.HK，跳过")
                continue
            row = conn.execute(
                "SELECT id FROM stocks WHERE code = ? AND market = 'HK'", (code,)
            ).fetchone()
            if not row:
                print(f"{symbol}: 库内无此股票，跳过")
                continue
            stock_id = row[0]
            data = extract_ali_fcf(symbol)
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
                f"{symbol}: 写入 {count} 条单季 FCF，"
                f"区间 {items[0]['report_date']} ~ {items[-1]['report_date']}"
            )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
