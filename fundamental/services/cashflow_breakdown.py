"""现金流量表拆解编排：取数 → 纯计算 → 组织前端结构。

web 层只透传本服务返回值；这里不产生投资结论，也不调 LLM（解释在 narrative 层）。
"""

from __future__ import annotations

from typing import Any

from fundamental.analysis.balance_breakdown import aggregate_fcf_yearly
from fundamental.analysis.cashflow_breakdown import build_cashflow_breakdown
from fundamental.analysis.kline_periods import align_close_at_period_end, align_kline_to_periods
# 历史 FCF 的组装口径与资产负债表版块完全一致，复用同一实现，避免两处口径漂移。
from fundamental.services.balance_breakdown import _fcf_history as build_fcf_history
from fundamental.services.hk_cashflow_extract import FIELD_LABELS
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol


def build_cashflow_view(symbol: str) -> dict[str, Any]:
    """返回现金流量表拆解视图；纯取数与编排，不含投资结论。"""
    code, market = parse_symbol(symbol)
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise ValueError("股票不存在，请先运行 fetch_data")
        statement_rows = [
            dict(row)
            for row in repository.fetch_all(
                conn,
                "SELECT report_date, report_type, statement_type, item_code, item_name, item_value "
                "FROM statement_items WHERE stock_id = ? ORDER BY report_date ASC",
                (stock_id,),
            )
        ]
        extracted_rows: list[dict[str, Any]] = []
        if market.value == "HK":
            placeholders = ",".join("?" for _ in FIELD_LABELS)
            extracted_rows = [
                dict(row)
                for row in repository.fetch_all(
                    conn,
                    "SELECT field_code, report_date, report_type, value_cny, quote, source_doc "
                    f"FROM extracted_financial_items WHERE stock_id = ? AND field_code IN ({placeholders}) "
                    "ORDER BY report_date ASC",
                    (stock_id, *FIELD_LABELS.keys()),
                )
            ]
        currency = "HKD" if market.value == "HK" else "CNY"
        result = build_cashflow_breakdown(
            statement_rows, currency=currency, extracted_rows=extracted_rows
        )

        kline_rows = [
            dict(row)
            for row in repository.fetch_all(
                conn,
                "SELECT trade_date, open, close, low, high FROM kline "
                "WHERE stock_id = ? ORDER BY trade_date ASC",
                (stock_id,),
            )
        ]
        # FCF 历史图沿用资产负债表的报告期轴，保证迁移前后数据点完全一致；
        # 现金流拆解自身可能因港股原文补充行而多出期次，不能拿来当这张图的 x 轴。
        balance_labels = [
            str(row["report_date"])[:10]
            for row in repository.fetch_all(
                conn,
                "SELECT DISTINCT report_date FROM statement_items "
                "WHERE stock_id = ? AND statement_type = 'balance' AND item_value IS NOT NULL "
                "ORDER BY report_date ASC",
                (stock_id,),
            )
        ]
        fcf_history = build_fcf_history(
            conn, stock_id, balance_labels or result["labels"], code=code
        )
        fcf_history["yearly"] = aggregate_fcf_yearly(
            fcf_history["labels"], fcf_history["values"], fcf_history["ocf_cumulative"],
            annual_full=fcf_history.get("annual_full"),
        )
        fcf_history["price"] = align_close_at_period_end(kline_rows, fcf_history["labels"])
        fcf_history["yearly"]["price"] = align_close_at_period_end(
            kline_rows, fcf_history["yearly"]["labels"]
        )
        result["fcf_history"] = fcf_history
        result["period_kline"] = {
            "quarter": {
                "labels": result["labels"],
                "kline": align_kline_to_periods(kline_rows, result["labels"]),
            },
            "year": {
                "labels": result["year_labels"],
                "kline": align_kline_to_periods(kline_rows, result["year_labels"]),
            },
        }
    finally:
        conn.close()

    result["symbol"] = symbol
    return result
