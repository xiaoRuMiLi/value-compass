"""为 A 股从现金流量表推导单季自由现金流并落库。

用法：python scripts/backfill_fcf_a_share.py 000858.SZ

口径（与用户确认的国际惯例一致）：
  FCF = 经营活动现金流量净额 − 购建长期资产支付的现金（资本开支）
A 股现金流量表 OCF/CapEx 均为「年初至今累计」口径，必须先各自差分出单季值，
再相减，避免用累计数与单季 OCF 并列。差分规则见 cumulative_to_single_quarter：
  Q1 单季 = Q1 累计；H1 单季 = H1 累计 − Q1 累计；依此类推。
任一依赖期缺失则该季留空（不硬凑、不用 0 冒充）。

落库到 extracted_financial_items 的 FCF_DISCLOSED 字段，供财务页历史 FCF 图使用。
quote 明确标注为「推导」而非公司原文披露，status=derived，source_doc 记录取数科目。
"""

from __future__ import annotations

import argparse
import sqlite3

from fundamental.analysis.balance_breakdown import cumulative_to_single_quarter
from fundamental.config import paths
from fundamental.utils.symbols import parse_symbol

# 累计科目标准码
OCF_CODE = "NETCASH_OPERATE"
CAPEX_CODE = "CONSTRUCT_LONG_ASSET"


def _report_type(report_date: str) -> str:
    mmdd = str(report_date)[5:]
    return {
        "03-31": "Q1",
        "06-30": "H1",
        "09-30": "Q3",
        "12-31": "FY",
    }.get(mmdd, "Q1")


def main() -> None:
    parser = argparse.ArgumentParser(description="A 股现金流量表推导单季 FCF 回填")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 000858.SZ")
    args = parser.parse_args()

    conn = sqlite3.connect(paths.db_path())
    try:
        for symbol in args.symbols:
            code, market = parse_symbol(symbol)
            if market.value == "HK":
                print(f"{symbol}: 港股请用 backfill_fcf_history.py 从原文抽取，跳过")
                continue
            row = conn.execute("SELECT id FROM stocks WHERE code = ?", (code,)).fetchone()
            if not row:
                print(f"{symbol}: 库内无此股票，跳过")
                continue
            stock_id = row[0]

            # 按报告期透视 OCF / CapEx 累计数（亿元）
            rows = conn.execute(
                "SELECT report_date, item_code, item_value FROM statement_items "
                "WHERE stock_id = ? AND statement_type = 'cashflow' "
                "AND item_code IN (?, ?)",
                (stock_id, OCF_CODE, CAPEX_CODE),
            ).fetchall()
            by_date: dict[str, dict[str, float]] = {}
            for report_date, item_code, value in rows:
                if value is None:
                    continue
                by_date.setdefault(str(report_date)[:10], {})[item_code] = float(value)
            dates = sorted(by_date)
            if not dates:
                print(f"{symbol}: 现金流表无 OCF/CapEx 科目，跳过")
                continue

            ocf_cumulative = [by_date[d].get(OCF_CODE) for d in dates]
            capex_cumulative = [by_date[d].get(CAPEX_CODE) for d in dates]
            ocf_single = cumulative_to_single_quarter(dates, ocf_cumulative)
            capex_single = cumulative_to_single_quarter(dates, capex_cumulative)

            count = 0
            derived = []
            for i, date in enumerate(dates):
                o, c = ocf_single[i], capex_single[i]
                if o is None or c is None:
                    continue
                fcf = o - c  # 单位：元
                quote = (
                    f"推导：经营活动现金流量净额(单季 {o / 1e8:.2f} 亿元) − "
                    f"购建固定资产无形资产和其他长期资产支付的现金(单季 {c / 1e8:.2f} 亿元)"
                )
                conn.execute(
                    "INSERT OR REPLACE INTO extracted_financial_items "
                    "(stock_id, field_code, report_date, report_type, value_cny, original_value, "
                    " currency, unit, fx_rate, fx_source, quote, source_doc, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        stock_id, "FCF_DISCLOSED", date, _report_type(date),
                        fcf, round(fcf / 1e8, 2), "CNY", "亿元", 1.0,
                        "现金流量表标准科目差分推导",
                        quote, f"现金流量表 {OCF_CODE} − {CAPEX_CODE}", "derived",
                    ),
                )
                count += 1
                derived.append(date)
            conn.commit()
            if derived:
                print(
                    f"{symbol}: 写入 {count} 个季度推导 FCF，"
                    f"区间 {derived[0]} ~ {derived[-1]}"
                )
            else:
                print(f"{symbol}: 无完整 OCF+CapEx 依赖期，未写入")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
