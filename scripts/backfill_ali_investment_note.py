"""把阿里完整年报附注的投资细分落库到 extracted_financial_items。

用法：python scripts/backfill_ali_investment_note.py 09988.HK

抽取逻辑见 services/ali_investment_note_extract.py。落库字段沿用 FV_LISTED_EQUITY /
FV_WEALTH_OTHER，与腾讯口径共用同一批 FIELD_LABELS，前端投资资产构成表自动展示。
"""

from __future__ import annotations

import argparse
import sqlite3

from fundamental.config import paths
from fundamental.services.ali_investment_note_extract import extract_ali_investment_breakdown
from fundamental.utils.symbols import parse_symbol


def main() -> None:
    parser = argparse.ArgumentParser(description="回填阿里年报附注投资细分")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 09988.HK")
    args = parser.parse_args()

    conn = sqlite3.connect(paths.db_path())
    try:
        for symbol in args.symbols:
            code, market = parse_symbol(symbol)
            row = conn.execute(
                "SELECT id FROM stocks WHERE code = ? AND market = ?", (code, market.value)
            ).fetchone()
            if not row:
                print(f"{symbol}: 库内无此股票")
                continue
            stock_id = row[0]

            data = extract_ali_investment_breakdown(symbol)
            items = data.get("items") or []
            if not items:
                print(f"{symbol}: {data.get('reason') or '未抽到附注细分'}，跳过")
                continue

            count = 0
            for item in items:
                conn.execute(
                    "INSERT OR REPLACE INTO extracted_financial_items "
                    "(stock_id, field_code, report_date, report_type, value_cny, original_value, "
                    " currency, unit, fx_rate, fx_source, quote, source_doc, source_path, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        stock_id, item["field_code"], item["report_date"], item["report_type"],
                        item["value_million"] * 1e6, item["value_million"], "CNY", "百万元", 1.0,
                        item.get("method") or "年报附注公允价值层级表",
                        item.get("quote"), item.get("source"), item.get("source_path"), "verified",
                    ),
                )
                count += 1
            conn.commit()
            periods = sorted({i["report_date"] for i in items})
            print(f"{symbol}: 写入 {count} 条附注细分，期次 {periods[0]} ~ {periods[-1]}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
