"""利润表拆解编排：取数 → 纯计算 → 组织前端结构。

web 层只透传本服务返回值；这里不产生投资结论，也不调 LLM（解释在 narrative 层）。
"""

from __future__ import annotations

from typing import Any

from fundamental.analysis.income_breakdown import build_income_breakdown
from fundamental.analysis.kline_periods import align_kline_to_periods
from fundamental.services.hk_income_metrics_extract import FIELD_LABELS
from fundamental.services.cnooc_income_metrics_extract import (
    FIELD_LABELS as CNOOC_FIELD_LABELS,
)
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol


def build_income_view(symbol: str) -> dict[str, Any]:
    """返回利润表拆解视图；纯取数与编排，不含投资结论。"""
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
        # 港股补充口径（EBITDA/非IFRS/折旧摊销）在原文抽取表，不与标准科目表混写。
        extracted_rows: list[dict[str, Any]] = []
        if market.value == "HK":
            # 腾讯口径 + 海油口径（DD&A）共用同一张抽取表；按标的取各自字段，
            # 两者都读进来也互不影响（analysis 层按 field_code 分列，不会串口径）。
            all_fields = list(dict.fromkeys([*FIELD_LABELS, *CNOOC_FIELD_LABELS]))
            placeholders = ",".join("?" for _ in all_fields)
            extracted_rows = [
                dict(row)
                for row in repository.fetch_all(
                    conn,
                    "SELECT field_code, report_date, report_type, value_cny, quote, source_doc "
                    f"FROM extracted_financial_items WHERE stock_id = ? AND field_code IN ({placeholders}) "
                    "ORDER BY report_date ASC",
                    (stock_id, *all_fields),
                )
            ]
        # currency 作为「港股科目规则」开关保留 HKD；财报金额本身按东财人民币口径列报，
        # 单独传给前端展示，避免把行情币种 HKD 误标成利润表币种。
        currency = "HKD" if market.value == "HK" else "CNY"
        statement_currency = "CNY"
        result = build_income_breakdown(
            statement_rows,
            currency=currency,
            statement_currency=statement_currency,
            extracted_rows=extracted_rows,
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
        # 弹窗大图：季度/年度两套报告期 K 线，与科目 single_values / yearly_values 共用 x 轴。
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
