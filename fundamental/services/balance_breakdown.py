"""资产负债表拆解编排：取数 → 纯计算 → 组织前端结构。

web 层只透传本服务返回值；这里不产生投资结论，也不调 LLM（LLM 解读在 narrative 层）。
"""

from __future__ import annotations

from typing import Any

from fundamental.analysis.balance_breakdown import (
    aggregate_fcf_yearly,
    build_balance_breakdown,
    cumulative_to_single_quarter,
)
from fundamental.analysis.kline_periods import align_close_at_period_end, align_kline_to_periods
from fundamental.services.investment_note_extract import FIELD_LABELS
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol


def _fair_value_note_children(
    conn: Any,
    stock_id: int,
    labels: list[str],
    year_labels: list[str],
    latest_assets: float | None,
    current_period: str,
    recent_annual_period: str,
) -> list[dict[str, Any]]:
    """读取年报附注落库的股票/理财细分，作为公允价值类的附加子项。

    附注只在年报披露：values 按报告期严格对齐，季报期为 None（不跨期填充）；
    latest 取最近一个年报值，并显式标注期次与来源，供前端与人工核对。
    金额单位与 statement_items 一致为元，前端统一除以 1e8 展示。
    """
    placeholders = ",".join("?" for _ in FIELD_LABELS)
    rows = repository.fetch_all(
        conn,
        "SELECT field_code, report_date, value_cny, quote, source_doc, source_path "
        f"FROM extracted_financial_items WHERE stock_id = ? AND field_code IN ({placeholders}) "
        "ORDER BY report_date ASC",
        (stock_id, *FIELD_LABELS.keys()),
    )
    by_code: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        code = str(row["field_code"])
        date = str(row["report_date"])[:10]
        by_code.setdefault(code, {})[date] = dict(row)

    out: list[dict[str, Any]] = []
    for code, name in FIELD_LABELS.items():
        by_date = by_code.get(code, {})
        if not by_date:
            continue
        dates = sorted(by_date)
        latest_date = dates[-1]
        latest = round(float(by_date[latest_date]["value_cny"]), 2)
        prior_date = f"{int(latest_date[:4]) - 1}-12-31"
        prior = by_date.get(prior_date)
        yoy = (
            round((latest - float(prior["value_cny"])) / abs(float(prior["value_cny"])) * 100, 2)
            if prior and prior["value_cny"]
            else None
        )
        row = by_date[latest_date]
        out.append({
            "name": name,
            "source": "annual_note",
            "source_label": f"{latest_date[:4]}年报附注",
            "period": latest_date,
            "latest_date": latest_date,
            "values": [
                round(float(by_date[label]["value_cny"]), 2) if label in by_date else None
                for label in labels
            ],
            "yearly_values": [
                round(float(by_date[f"{year[:4]}-12-31"]["value_cny"]), 2)
                if f"{year[:4]}-12-31" in by_date else None
                for year in year_labels
            ],
            "latest": latest,
            "display_latest": latest,
            "display_date": latest_date,
            "display_share_of_assets": (
                round(latest / latest_assets * 100, 2) if latest_assets else None
            ),
            "period_group": (
                "current" if latest_date == current_period
                else "recent_annual" if latest_date == recent_annual_period
                else "older"
            ),
            "yoy": yoy,
            "share_of_assets": (
                round(latest / latest_assets * 100, 2) if latest_assets else None
            ),
            "quote": row.get("quote"),
            "source_doc": row.get("source_doc"),
            "source_path": row.get("source_path"),
            "note": "仅年报披露；季报期次无对应附注，未跨期填充",
        })
    return out


def _fcf_history(
    conn: Any, stock_id: int, labels: list[str], code: str = ""
) -> dict[str, Any]:
    """从抽取表取历史单季 FCF，与报告期对齐；OCF 取财务主表。"""
    fcf_rows = repository.fetch_all(
        conn,
        "SELECT report_date, value_cny, quote, source_doc, status FROM extracted_financial_items "
        "WHERE stock_id = ? AND field_code = 'FCF_DISCLOSED' ORDER BY report_date ASC",
        (stock_id,),
    )
    fcf_by_date = {str(r["report_date"])[:10]: r for r in fcf_rows}
    ocf_rows = repository.fetch_all(
        conn,
        "SELECT report_date, ocf FROM financials WHERE stock_id = ? ORDER BY report_date ASC",
        (stock_id,),
    )
    ocf_by_date = {str(r["report_date"])[:10]: r["ocf"] for r in ocf_rows}
    # financials.ocf 可能整列为空（数据只在 statement_items）；回退到现金流量表标准科目，
    # 否则图上"经营现金流"线会整条消失。
    stmt_ocf = repository.fetch_all(
        conn,
        "SELECT report_date, item_value FROM statement_items "
        "WHERE stock_id = ? AND statement_type = 'cashflow' AND item_code = 'NETCASH_OPERATE'",
        (stock_id,),
    )
    stmt_ocf_by_date = {str(r["report_date"])[:10]: r["item_value"] for r in stmt_ocf}

    values = []
    ocf_values = []
    quotes = []
    annual_full: dict[str, float] = {}  # 全年披露值（只披露年度现金流的标的，如中海油）
    for label in labels:
        fcf = fcf_by_date.get(label)
        is_annual = bool(fcf and fcf["status"] == "derived_annual")
        # 全年值不能塞进单季序列（否则年末柱子被误读成 Q4 单季）；只在年度聚合用。
        if is_annual:
            values.append(None)
            year = str(label)[:4]
            if fcf and fcf["value_cny"] is not None:
                annual_full[year] = round(fcf["value_cny"] / 1e8, 2)
        else:
            values.append(round(fcf["value_cny"] / 1e8, 2) if fcf and fcf["value_cny"] is not None else None)
        ocf = ocf_by_date.get(label)
        if ocf is None:
            ocf = stmt_ocf_by_date.get(label)
        ocf_values.append(round(ocf / 1e8, 2) if ocf is not None else None)
        quotes.append(
            {"report_date": label, "quote": fcf["quote"], "source": fcf["source_doc"]}
            if fcf and fcf["quote"] else None
        )
    # 主表 OCF 是年内累计口径，与单季 FCF 并列会误导；差分出单季值供季度图，
    # 同时保留累计值供年度聚合（年末累计即全年 OCF）。
    ocf_single = cumulative_to_single_quarter(labels, ocf_values)
    derived = any(
        r["status"] == "derived" for r in fcf_rows
    ) if fcf_rows else False
    if annual_full:
        source = (
            "中海油仅披露年度现金流：FCF 为年报原文 OCF−资本开支的全年值（亿元），"
            "无单季披露故单季图留空；"
        )
        source += "OCF 为财报累计口径年末值（亿元）"
    elif derived:
        source = "现金流量表科目差分推导单季 FCF（OCF − 资本开支，单位亿元）；"
        if code == "01810":
            source += (
                "小米资本开支取财报「资本开支」表總計行：2021-2023 含长期投资支出，"
                "2024 起为纯分部口径，跨年不可直接比较；"
            )
        source += "OCF 为累计数差分出的单季值（亿元）"
    else:
        source = "港股财报原文披露单季 FCF（亿元）；OCF 为累计数差分出的单季值（亿元）"
    return {
        "labels": labels,
        "values": values,
        "ocf": ocf_single,
        "ocf_cumulative": ocf_values,
        "quotes": quotes,
        "source": source,
        "available": any(v is not None for v in values) or bool(annual_full),
        "annual_full": annual_full,
        "annual_only": bool(annual_full) and not any(v is not None for v in values),
    }


def _associate_evidence(symbol: str) -> list[dict[str, Any]]:
    """联营/合营公司原文证据片段（只检索不判断，供前端展示与 LLM 解读引用）。"""
    try:
        # 延迟导入，避免 services 与 narrative 包之间的模块级循环导入
        from fundamental.services.narrative._asset_quality import asset_quality_digest

        digest = asset_quality_digest(symbol)
    except (OSError, ValueError, TypeError):
        return []
    out: list[dict[str, Any]] = []
    for item in digest or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        out.append(
            {
                "category": item.get("category"),
                "source": item.get("source"),
                "keywords": item.get("keywords"),
                "text": text[:600],
            }
        )
    return out[:8]


def build_balance_view(symbol: str) -> dict[str, Any]:
    """返回资产负债表拆解视图；纯取数与编排，不含投资结论。"""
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
        currency = "HKD" if market.value == "HK" else "CNY"
        result = build_balance_breakdown(statement_rows, currency=currency)
        # 公允价值类子项补上年报附注的股票/理财拆分（只年报有，严格按期次对齐）
        total_assets = next(
            (t for t in result["totals"] if t["name"] == "总资产"), {}
        )
        note_children = _fair_value_note_children(
            conn, stock_id, result["labels"], result["year_labels"],
            total_assets.get("latest"),
            result["current_period"], result["recent_annual_period"],
        )
        for cls in result["investment_classes"]:
            if cls["key"] == "fair_value":
                cls["children"] = cls["children"] + note_children
        result["investment_note"] = {
            "available": bool(note_children),
            "items": [c["name"] for c in note_children],
            "note": "公允价值细分取自年报附注，仅年报有值并标注期次；季报不跨期填充。",
        }
        # 历史 FCF 用拆解后的报告期对齐（与三大表同一 x 轴）
        fcf_history = _fcf_history(conn, stock_id, result["labels"], code=code)
        fcf_history["yearly"] = aggregate_fcf_yearly(
            fcf_history["labels"], fcf_history["values"], fcf_history["ocf_cumulative"],
            annual_full=fcf_history.get("annual_full"),
        )
        # 现金流图叠加股价折线：季度和年度各自按期末日对齐收盘价（纯计算层完成）
        kline_rows = [
            dict(row)
            for row in repository.fetch_all(
                conn,
                "SELECT trade_date, open, close, low, high FROM kline "
                "WHERE stock_id = ? ORDER BY trade_date ASC",
                (stock_id,),
            )
        ]
        fcf_history["price"] = align_close_at_period_end(kline_rows, fcf_history["labels"])
        fcf_history["yearly"]["price"] = align_close_at_period_end(
            kline_rows, fcf_history["yearly"]["labels"]
        )
        result["fcf_history"] = fcf_history
        # 科目明细弹出层：季度/年度两套报告期 K 线，与科目 values / yearly_values 共用 x 轴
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

    # 对账：各 section 明细合计 vs 财报官方小计。差额非 0 说明有科目未采集或未单列，
    # 前端直接展示，避免靠肉眼比对发现缺口。
    official_by_section = {
        "assets_current": "流动资产合计",
        "assets_noncurrent": "非流动资产合计",
        "liabilities_current": "流动负债合计",
        "liabilities_noncurrent": "非流动负债合计",
        "equity": "股东权益",  # 归母权益；少数股东权益单列，不在明细 section 内
    }
    total_latest = {
        t["name"]: next((v for v in reversed(t["values"]) if v is not None), None)
        for t in result["totals"]
    }
    reconciliation = []
    for key, official_name in official_by_section.items():
        section = result["sections"].get(key, {})
        detail = next((v for v in reversed(section.get("total") or []) if v is not None), None)
        official = total_latest.get(official_name)
        diff = round(detail - official, 2) if detail is not None and official is not None else None
        reconciliation.append({
            "section": key,
            "name": section.get("name", key),
            "detail": detail,
            "official": official,
            "diff": diff,
            "official_name": official_name,
            "aligned": diff is not None and abs(diff) < 1,  # 1 元容差（浮点尾差）
        })
    result["section_reconciliation"] = reconciliation

    result["symbol"] = symbol
    result["associate_evidence"] = _associate_evidence(symbol)
    result["notes"].append(
        "金额单位随币种（港元/人民币）标注；占比以总资产为分母；同比为最新期对上年同期。"
    )
    if not result["fcf_history"]["available"]:
        result["notes"].append(
            "当前标的无可抽取的历史自由现金流：港股需归档财报原文含披露句式，"
            "A 股现金流表分项缺失时无法推导。"
        )
    if note_children:
        result["notes"].append(
            "公允价值子项含年报附注拆分（上市/非上市股权、理财及其他），"
            "仅年报有值且标注期次，季报不跨期填充；附注口径与主表公允价值类不完全一致。"
        )
    return result
