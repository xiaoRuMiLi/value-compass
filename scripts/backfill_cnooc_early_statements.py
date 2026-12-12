"""补齐中国海油 2018 年前的三大报表逐科目（来自港股 00883.HK 披露）。

背景
----
中国海油 A 股 600938.SH 的东财 statement_items 最早只到 2018-12-31，
导致财务页的利润桥/资产负债/现金流拆解图表在 2018 年前为空，而主要指标
已由 backfill_cnooc_early_financials.py 补到 1999 年。港股 00883.HK 的
三大报表逐科目可追溯到 1999 年。

可行性验证
----------
analysis 层的科目规则（income_breakdown / balance_breakdown）已内置港 A 兼容：
每条规则用「展示项 + 别名」匹配，names 同时收港股中文名、A 股中文名与标准码
（如 TOTAL_ASSETS / NETCASH_OPERATE），index 按 item_name + item_code 双登记。
实测港股 120 个科目名命中规则别名 77 个、code 命中 49 个，可直接对接。
两地 26 个重叠报告期主要指标差异 0.00%，为同一套合并报表口径。

写入范围
--------
- 只取 report_date < 2018-12-31 的报告期，不覆盖 A 股已有的 2018 起数据。
- 写 statement_items 的 income/balance/cashflow 三类逐科目。
- 幂等：UNIQUE(stock_id, report_date, report_type, statement_type, item_code)
  + INSERT OR IGNORE，重复运行不会新增或覆盖。
- report_type 由报告期月日推导（12-31→FY, 06-30→H1, 03-31→Q1, 09-30→Q3），
  与东财口径一致。

用法：
    .venv/Scripts/python.exe scripts/backfill_cnooc_early_statements.py
"""

from __future__ import annotations

import sqlite3

from fundamental.config import paths
from fundamental.models import StatementType
from fundamental.providers.financial.eastmoney import EastmoneyFinancialProvider

A_SYMBOL = "600938.SH"
HK_SYMBOL = "00883.HK"
CUTOFF = "2018-12-31"  # 早于该日才补（该日及之后 A 股已有）

# 报告期月日 → 报告类型（与东财口径一致）
_REPORT_TYPE = {"12-31": "FY", "06-30": "H1", "03-31": "Q1", "09-30": "Q3"}


def _report_type(report_date: str) -> str:
    return _REPORT_TYPE.get(report_date[5:], "FY")


def main() -> None:
    conn = sqlite3.connect(paths.db_path())
    try:
        row = conn.execute("SELECT id FROM stocks WHERE code = '600938'").fetchone()
        if not row:
            raise SystemExit("库内无中国海油，请先运行 fetch_data")
        stock_id = row[0]

        provider = EastmoneyFinancialProvider()
        rows: list[tuple] = []
        per_type: dict[str, int] = {}
        for st in (StatementType.INCOME, StatementType.BALANCE, StatementType.CASHFLOW):
            items = [
                x for x in provider.fetch_statement_items(HK_SYMBOL, st)
                if x.report_date < CUTOFF
            ]
            per_type[st.value] = len(items)
            for x in items:
                rows.append((
                    stock_id, x.report_date, _report_type(x.report_date), st.value,
                    x.item_code, x.item_name, x.item_value, x.item_yoy,
                ))

        if not rows:
            print("港股接口未返回 2018 年前逐科目数据，无需补齐")
            return

        before = conn.execute(
            "SELECT count(*) FROM statement_items WHERE stock_id = ? AND report_date < ?",
            (stock_id, CUTOFF),
        ).fetchone()[0]
        conn.executemany(
            "INSERT OR IGNORE INTO statement_items "
            "(stock_id, report_date, report_type, statement_type, item_code, item_name, item_value, item_yoy) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        # 采集覆盖标记（口径与来源）
        dates = sorted({r[1] for r in rows})
        watermark = (
            f"source={HK_SYMBOL}; range={dates[0]}~{dates[-1]}; rows={len(rows)}; "
            f"merged_into={A_SYMBOL}; income={per_type.get('income', 0)} "
            f"balance={per_type.get('balance', 0)} cashflow={per_type.get('cashflow', 0)}; "
            "analysis_rules_hk_a_alias_compatible"
        )
        conn.execute(
            "INSERT OR REPLACE INTO sync_state "
            "(provider, capability, stock_id, data_type, status, last_synced_at, watermark) "
            "VALUES (?, ?, ?, ?, ?, datetime('now'), ?)",
            ("eastmoney_hk", "early_statements", stock_id, "statement_items", "ok", watermark),
        )
        conn.commit()
        after = conn.execute(
            "SELECT count(*) FROM statement_items WHERE stock_id = ? AND report_date < ?",
            (stock_id, CUTOFF),
        ).fetchone()[0]
        print(f"报告期：{dates[0]} ~ {dates[-1]}")
        print(f"逐科目行数：income={per_type.get('income', 0)} "
              f"balance={per_type.get('balance', 0)} cashflow={per_type.get('cashflow', 0)} "
              f"合计={len(rows)}")
        print(f"补齐前 {before} 行 → 补齐后 {after} 行，新增 {after-before} 行")
        print("来源：港股 00883.HK（东财 RPT_HKF10_FN_*），与 A 股同合并报表口径")
        print("说明：analysis 层按 item_name + item_code 双索引匹配规则别名，港 A 科目自动兼容")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
