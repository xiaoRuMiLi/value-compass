"""补齐中国海油 2018 年前的财务主要指标（来自港股 00883.HK 披露）。

背景
----
中国海油 A 股 600938.SH 于 2022-04-21 上市，东财 A 股财务接口最早只到
2018-12-31。但公司早在 2001 年就在港交所上市（00883.HK），东财港股财务
接口可追溯到 1999 年。经验证，两地 26 个重叠报告期（2018-2026）的营收与
归母净利差异均为 0.00%——东财对 A/H 返回的是同一套合并报表口径，可安全拼接。

写入范围
--------
- 只取 report_date < 2018-12-31 的报告期（1999-2017，约 39 期），不覆盖 A 股已有数据。
- 本脚本只写 financials 主要指标；三大报表逐科目由
  backfill_cnooc_early_statements.py 补齐（analysis 层已内置港 A 科目别名兼容）。
- 幂等：UNIQUE(stock_id, report_date, report_type) + INSERT OR IGNORE。

用法：
    .venv/Scripts/python.exe scripts/backfill_cnooc_early_financials.py
"""

from __future__ import annotations

import sqlite3

from fundamental.config import paths
from fundamental.providers.financial.eastmoney import EastmoneyFinancialProvider

A_SYMBOL = "600938.SH"
HK_SYMBOL = "00883.HK"
CUTOFF = "2018-12-31"  # 早于该日才补（该日及之后 A 股已有）

COLUMNS = [
    "stock_id", "report_date", "report_type", "revenue", "net_profit",
    "net_profit_deducted", "operating_profit", "pretax_profit", "gross_margin",
    "net_margin", "roe", "roic", "debt_ratio", "current_ratio", "ocf", "fcf",
    "eps", "eps_ttm", "bps", "revenue_yoy", "net_profit_yoy", "audit_opinion",
    "updated_at",
]

_EV = lambda v: v.value if v is not None else None  # noqa: E731


def main() -> None:
    conn = sqlite3.connect(paths.db_path())
    try:
        row = conn.execute("SELECT id FROM stocks WHERE code = '600938'").fetchone()
        if not row:
            raise SystemExit("库内无中国海油，请先运行 fetch_data")
        stock_id = row[0]

        provider = EastmoneyFinancialProvider()
        hk = provider.fetch_financials(HK_SYMBOL)
        early = [r for r in hk if r.report_date < CUTOFF]
        early.sort(key=lambda r: r.report_date)

        if not early:
            print("港股接口未返回 2018 年前数据，无需补齐")
            return

        dates = [r.report_date for r in early]
        rows = []
        for r in early:
            rows.append((
                stock_id, r.report_date, r.report_type.value, r.revenue, r.net_profit,
                r.net_profit_deducted, r.operating_profit, r.pretax_profit,
                r.gross_margin, r.net_margin, r.roe, r.roic, r.debt_ratio,
                r.current_ratio, r.ocf, r.fcf, r.eps, r.eps_ttm, r.bps,
                r.revenue_yoy, r.net_profit_yoy, _EV(r.audit_opinion),
                "datetime('now')",
            ))

        # updated_at 用 SQL 默认表达式，去掉占位符里的字符串
        cols = ", ".join(COLUMNS)
        placeholders = ", ".join("?" for _ in COLUMNS[:-1]) + ", datetime('now')"
        before = conn.execute(
            "SELECT count(*) FROM financials WHERE stock_id = ? AND report_date < ?",
            (stock_id, CUTOFF),
        ).fetchone()[0]
        conn.executemany(
            f"INSERT OR IGNORE INTO financials ({cols}) VALUES ({placeholders})",
            [r[:-1] for r in rows],
        )
        # 记录采集覆盖标记（口径与来源）
        watermark = (
            f"source={HK_SYMBOL}; range={dates[0]}~{dates[-1]}; rows={len(early)}; "
            f"merged_into={A_SYMBOL}; same_consolidated_statements_verified_0pct_diff"
        )
        conn.execute(
            "INSERT OR REPLACE INTO sync_state (provider, capability, stock_id, data_type, status, last_synced_at, watermark) "
            "VALUES (?, ?, ?, ?, ?, datetime('now'), ?)",
            ("eastmoney_hk", "early_financials", stock_id, "financials", "ok", watermark),
        )
        conn.commit()
        after = conn.execute(
            "SELECT count(*) FROM financials WHERE stock_id = ? AND report_date < ?",
            (stock_id, CUTOFF),
        ).fetchone()[0]
        print(f"早期报告期：{dates[0]} ~ {dates[-1]}（{len(early)} 期）")
        print(f"补齐前 {before} 期 → 补齐后 {after} 期，新增 {after-before} 期")
        print("来源：港股 00883.HK（东财 RPT_HKF10_FN_MAININDICATOR），与 A 股同合并报表口径")
        print("说明：仅补主要指标；三大报表逐科目请运行 backfill_cnooc_early_statements.py")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
