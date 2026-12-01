"""为小米集团从财报原文推导单季自由现金流并落库。

用法：python scripts/backfill_fcf_xiaomi.py 01810.HK

小米财报不披露「自由现金流」句式（腾讯会直接写「本季自由现金流 X 亿元」），
但每期都披露「资本开支」表，且现金流表含经营活动现金净额（累计）。因此按
国际惯例推导：

    FCF 单季 = OCF 单季 − 资本开支单季

- OCF：statement_items 的 NETCASH_OPERATE（年内累计），用纯函数差分出单季；
  已与财报原文逐季核对（2025Q4 差分 6.1 亿 = 原文「人民币 6 亿元」）。
- 资本开支：xiaomi_capex_extract 从各期财报 MD&A「總計」行抽取的单季值；
  2021-2023 总计含长期投资支出，2024 起为纯分部资本开支，按披露原样取。
- 任一依赖期缺失则该季留空（不硬凑、不用 0 冒充）。

落库到 extracted_financial_items 的 FCF_DISCLOSED 字段，供财务页历史 FCF 图。
quote 明确标注「推导」而非公司原文披露，status=derived，source_doc 记录取数口径。
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from fundamental.analysis.balance_breakdown import cumulative_to_single_quarter
from fundamental.config import paths
from fundamental.services.xiaomi_capex_extract import parse_all_capex
from fundamental.utils.symbols import parse_symbol

OCF_CODE = "NETCASH_OPERATE"


def _report_type(report_date: str) -> str:
    return {
        "03-31": "Q1", "06-30": "H1", "09-30": "Q3", "12-31": "FY",
    }.get(str(report_date)[5:], "Q1")


def main() -> None:
    parser = argparse.ArgumentParser(description="小米自由现金流推导回填")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 01810.HK")
    args = parser.parse_args()

    conn = sqlite3.connect(paths.db_path())
    try:
        for symbol in args.symbols:
            code, market = parse_symbol(symbol)
            if market.value != "HK" or code != "01810":
                print(f"{symbol}: 本脚本仅用于小米 01810.HK，跳过")
                continue
            row = conn.execute("SELECT id FROM stocks WHERE code = ?", (code,)).fetchone()
            if not row:
                print(f"{symbol}: 库内无此股票，跳过")
                continue
            stock_id = row[0]

            # 1. 读归档原文（DB 的 local_path 是 pdf，改用同名 txt）
            docs = []
            doc_rows = conn.execute(
                "SELECT doc_type, period, source_url, local_path FROM documents "
                "WHERE stock_id = ? AND period >= '2021' ORDER BY period, doc_type",
                (stock_id,),
            ).fetchall()
            for doc_type, period, url, local_path in doc_rows:
                txt = Path(str(local_path).replace(".pdf", ".txt"))
                if not txt.exists():
                    continue
                docs.append({
                    "doc_type": doc_type, "period": period, "source_url": url,
                    "raw": txt.read_text(encoding="utf-8", errors="ignore"),
                })
            if not docs:
                print(f"{symbol}: 无可用财报原文，跳过")
                continue

            capex = parse_all_capex(docs)
            capex_by_date = capex["single_quarter"]
            if not capex_by_date:
                print(f"{symbol}: 未抽到资本开支，跳过")
                continue

            # 2. OCF 累计 → 单季（纯计算）
            ocf_rows = conn.execute(
                "SELECT report_date, item_value FROM statement_items "
                "WHERE stock_id = ? AND statement_type = 'cashflow' "
                "AND item_code = ? ORDER BY report_date",
                (stock_id, OCF_CODE),
            ).fetchall()
            labels = [str(r[0])[:10] for r in ocf_rows]
            ocf_cumulative = [float(r[1]) if r[1] is not None else None for r in ocf_rows]
            ocf_single = cumulative_to_single_quarter(labels, ocf_cumulative)
            ocf_by_date = {d: v for d, v in zip(labels, ocf_single)}

            # 3. 逐期相减落库（只写 OCF 与 CapEx 都齐全的季度）
            count = 0
            written: list[str] = []
            for date in sorted(set(capex_by_date) & set(ocf_by_date)):
                ocf = ocf_by_date[date]
                cap = capex_by_date[date]
                if ocf is None or cap is None:
                    continue
                fcf = round(ocf - cap, 2)  # 元
                url = capex["sources"].get(date, "")
                quote = (
                    f"推导：经营活动所得现金净额(单季 {ocf / 1e8:.2f} 亿元，"
                    f"财报累计差分) − 资本开支(单季 {cap / 1e8:.2f} 亿元，"
                    f"财报「资本开支」表總計行) = {fcf / 1e8:.2f} 亿元"
                )
                conn.execute(
                    "INSERT OR REPLACE INTO extracted_financial_items "
                    "(stock_id, field_code, report_date, report_type, value_cny, original_value, "
                    " currency, unit, fx_rate, fx_source, quote, source_doc, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        stock_id, "FCF_DISCLOSED", date, _report_type(date),
                        fcf, round(fcf / 1e8, 2), "CNY", "亿元", 1.0,
                        "财报原文资本开支 + 现金流表差分（推导）",
                        quote, url or "小米集团财报原文（资本开支表 + 现金流量表）", "derived",
                    ),
                )
                count += 1
                written.append(date)

            conn.commit()
            if written:
                print(
                    f"{symbol}: 写入 {count} 个季度推导 FCF，"
                    f"区间 {written[0]} ~ {written[-1]}"
                )
                for note in capex["notes"]:
                    print(f"  提示: {note}")
            else:
                print(f"{symbol}: 无完整 OCF+CapEx 依赖期，未写入")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
