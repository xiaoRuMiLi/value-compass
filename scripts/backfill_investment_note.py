"""把年报附注的公允价值投资细分（上市/非上市股权、理财）按报告期落库。

用法：python scripts/backfill_investment_note.py 00700.HK

抽取逻辑见 services/investment_note_extract.py。落库到 extracted_financial_items
的三个 field_code（FV_LISTED_EQUITY / FV_UNLISTED_EQUITY / FV_WEALTH_OTHER），
单位由原文百万元换算成人民币元，每条带原文引文与来源文档，供前端展示与人工核对。
A 股财报无此附注口径，直接跳过。
"""

from __future__ import annotations

import argparse
import sqlite3

from fundamental.config import paths
from fundamental.services.investment_note_extract import extract_investment_breakdown
from fundamental.utils.symbols import parse_symbol


def main() -> None:
    parser = argparse.ArgumentParser(description="回填年报附注投资细分")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 00700.HK")
    args = parser.parse_args()

    conn = sqlite3.connect(paths.db_path())
    try:
        for symbol in args.symbols:
            code, market = parse_symbol(symbol)
            if market.value != "HK":
                print(f"{symbol}: 该附注为港股年报口径，A 股跳过")
                continue
            row = conn.execute("SELECT id FROM stocks WHERE code = ?", (code,)).fetchone()
            if not row:
                print(f"{symbol}: 库内无此股票，跳过")
                continue
            stock_id = row[0]

            data = extract_investment_breakdown(symbol)
            items = data.get("items") or []
            if not items:
                print(f"{symbol}: {data.get('reason') or '未抽到附注细分'}，跳过")
                continue

            count = 0
            for item in items:
                report_date = item.get("report_date")
                report_type = item.get("report_type")
                value = item.get("value_million")
                if not report_date or not report_type or value is None:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO extracted_financial_items "
                    "(stock_id, field_code, report_date, report_type, value_cny, original_value, "
                    " currency, unit, fx_rate, fx_source, quote, source_doc, source_path, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        stock_id, item["field_code"], report_date, report_type,
                        value * 1e6, value, "CNY", "百万元", 1.0, "财报原文人民币披露",
                        item.get("quote"), item.get("source"), item.get("source_path"),
                        "verified",
                    ),
                )
                count += 1
            conn.commit()
            periods = sorted({i["period"] for i in items})
            print(
                f"{symbol}: 写入 {count} 条附注细分，"
                f"年度 {periods[0]} ~ {periods[-1]}（{', '.join(periods)}）"
            )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
