"""把中海油（00883.HK）财报原文的合并现金流量表口径回填到 extracted_financial_items。

用法：python scripts/backfill_cnooc_cashflow.py 00883.HK

中海油财报以人民币百万元披露、繁体数字表头，东财长表缺资本开支与利息明细，
导致 DCF 把资本开支当 0、估值虚高数倍。用专用抽取器 cnooc_cashflow_extract
补 CAPEX_CASH_PAID / INTEREST_EXPENSE_DETAIL / INTEREST_INCOME_DETAIL / NETCASH_OPERATE。
INSERT OR REPLACE 幂等，unit 标「百万元」、value_cny 存元。

字段代码与 analyze._resolve_fcf_components 的原文回退一致，报告期必须 == FCF 基准期
（年报 12-31）才会被采用，否则只展示不进公式。
"""

from __future__ import annotations

import argparse
import sqlite3

from fundamental.config import paths
from fundamental.utils.symbols import parse_symbol


def main() -> None:
    parser = argparse.ArgumentParser(description="回填中海油原文合并现金流量表口径")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 00883.HK")
    args = parser.parse_args()

    conn = sqlite3.connect(paths.db_path())
    try:
        from fundamental.services.cnooc_cashflow_extract import extract_cnooc_cashflow

        for symbol in args.symbols:
            code, market = parse_symbol(symbol)
            if code != "00883" or market.value != "HK":
                print(f"{symbol}: 本脚本仅适用于中海油 00883.HK，跳过")
                continue
            row = conn.execute(
                "SELECT id FROM stocks WHERE code = ? AND market = 'HK'", (code,)
            ).fetchone()
            if not row:
                print(f"{symbol}: 库内无此股票，跳过")
                continue
            stock_id = row[0]
            data = extract_cnooc_cashflow(symbol)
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

            # 中海油只披露年度现金流，按 FCF = OCF − 资本开支推导全年 FCF，
            # 落 FCF_DISCLOSED 供财务页 FCF 图使用。status=derived_annual 让读取层
            # 知道这是全年值（非单季），单季序列留空、年度图标为完整年度，避免误导。
            by_year: dict[str, dict[str, float]] = {}
            for item in items:
                million = item.get("value_million")
                if million is None:
                    continue
                year = str(item["report_date"])[:4]
                by_year.setdefault(year, {})[item["field_code"]] = million
            fcf_count = 0
            for year, vals in sorted(by_year.items()):
                ocf, capex = vals.get("NETCASH_OPERATE"), vals.get("CAPEX_CASH_PAID")
                if ocf is None or capex is None:
                    continue
                fcf = ocf - capex  # 百万元
                quote = (
                    f"推导（全年口径）：经营活动现金净额 {ocf:,.0f} 百万元 − "
                    f"资本支出 {capex:,.0f} 百万元 = {fcf:,.0f} 百万元，"
                    f"均取该年年报合并现金流量表本期列（人民币）"
                )
                conn.execute(
                    "INSERT OR REPLACE INTO extracted_financial_items "
                    "(stock_id, field_code, report_date, report_type, value_cny, original_value, "
                    " currency, unit, fx_rate, fx_source, quote, source_doc, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        stock_id, "FCF_DISCLOSED", f"{year}-12-31", "FY",
                        round(fcf * 1e6, 2), round(fcf, 2), "CNY", "百万元", 1.0,
                        "中海油年报原文现金流量表 OCF−资本支出推导（全年）",
                        quote, f"中海油 {year} 年年报合并现金流量表", "derived_annual",
                    ),
                )
                fcf_count += 1
            conn.commit()
            print(
                f"{symbol}: 写入 {count} 条现金流原文口径，"
                f"{fcf_count} 条全年 FCF（derived_annual）"
            )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
