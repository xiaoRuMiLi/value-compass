"""同业对比取数编排：DB → analysis 纯计算 → 前端可直接消费的 payload。

遵守 Ports & Adapters：本层只负责取数与编排，不产生投资结论，不调用 LLM。
所有对比指标交给 analysis.peer_comparison 计算；估值沿用 analyze_stock 的现成结果，
避免同一套估值在两处算出不同数字。

数据口径：
- 营收/净利/ROE：financials 表 FY 报告期。
- OCF：statement_items.NETCASH_OPERATE 的 FY 值（元）。
- FCF：extracted_financial_items.FCF_DISCLOSED 按年内已披露季度合计（元），FY 行不是全年；
  推导口径带 status 与季度数。
- PE/PB/股价：kline + 财报/估值对齐序列，抽样后交前端；港股 PE/PB 不读 F10 快照。
"""

from __future__ import annotations

from typing import Any

from fundamental.analysis import peer_comparison
from fundamental.analysis.balance_breakdown import annualize_flow_by_year
from fundamental.services.analyze import analyze_stock
from fundamental.services.risk_free import resolve_risk_free  # noqa: F401  保留导入一致性
from fundamental.services.valuation_history import build_valuation_history
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_METRICS = ["revenue", "net_profit", "roe", "ocf", "fcf"]
_MAX_SERIES_POINTS = 240


def _symbol_to_id(conn: Any, symbol: str) -> int | None:
    try:
        code, market = parse_symbol(symbol)
    except ValueError:
        return None
    return repository.get_stock_id(conn, code, market)


def _fetch_fy_metrics(conn: Any, stock_id: int) -> dict[str, dict[str, float | None]]:
    """取年度营收/净利/ROE，按年份（YYYY）索引。"""

    rows = repository.fetch_all(
        conn,
        "SELECT report_date, revenue, net_profit, roe FROM financials "
        "WHERE stock_id = ? AND report_type = 'FY' ORDER BY report_date ASC",
        (stock_id,),
    )
    result: dict[str, dict[str, float | None]] = {m: {} for m in ("revenue", "net_profit", "roe")}
    for row in rows:
        year = str(row["report_date"])[:4]
        result["revenue"][year] = row["revenue"]
        result["net_profit"][year] = row["net_profit"]
        result["roe"][year] = row["roe"]
    return result


def _fetch_ocf(conn: Any, stock_id: int) -> dict[str, float | None]:
    rows = repository.fetch_all(
        conn,
        "SELECT report_date, item_value FROM statement_items "
        "WHERE stock_id = ? AND report_type = 'FY' AND item_code = 'NETCASH_OPERATE' "
        "ORDER BY report_date ASC",
        (stock_id,),
    )
    return {str(row["report_date"])[:4]: row["item_value"] for row in rows}


def _fetch_fcf(
    conn: Any, stock_id: int
) -> tuple[dict[str, float | None], dict[str, str], dict[str, int]]:
    """按自然年汇总已披露季度 FCF；FY 行只是 Q4，不能当全年值。"""
    rows = repository.fetch_all(
        conn,
        "SELECT report_date, value_cny, status FROM extracted_financial_items "
        "WHERE stock_id = ? AND field_code = 'FCF_DISCLOSED' "
        "ORDER BY report_date ASC",
        (stock_id,),
    )
    labels: list[str] = []
    values_yi: list[float | None] = []
    for row in rows:
        labels.append(str(row["report_date"])[:10])
        value = row["value_cny"]
        values_yi.append(round(float(value) / 1e8, 2) if value is not None else None)

    annualized = annualize_flow_by_year(labels, values_yi)
    values: dict[str, float | None] = {
        year: bucket["value"] * 1e8 for year, bucket in annualized.items()
    }
    quarters: dict[str, int] = {
        year: bucket["quarters"] for year, bucket in annualized.items()
    }
    statuses: dict[str, str] = {}
    for row in rows:
        year = str(row["report_date"])[:4]
        status = str(row["status"]) if row["status"] else ""
        if not status:
            continue
        if status == "derived" or year not in statuses:
            statuses[year] = status
    return values, statuses, quarters


def _fetch_price_series(conn: Any, stock_id: int) -> tuple[list[str], list[float | None]]:
    rows = repository.fetch_all(
        conn,
        "SELECT trade_date, close FROM kline WHERE stock_id = ? ORDER BY trade_date ASC",
        (stock_id,),
    )
    dates = [str(row["trade_date"])[:10] for row in rows]
    closes = [row["close"] for row in rows]
    return dates, closes


def _snapshot_price(conn: Any, stock_id: int) -> float | None:
    row = repository.fetch_one(
        conn,
        "SELECT price FROM snapshots WHERE stock_id = ? AND price IS NOT NULL "
        "ORDER BY fetched_at DESC LIMIT 1",
        (stock_id,),
    )
    return row["price"] if row else None


def build_peer_comparison(symbols: list[str], primary_method: str = "relative") -> dict[str, Any]:
    """构建多标的同业对比 payload；未知标的跳过并在 notes 说明。"""

    unique = list(dict.fromkeys(s.strip() for s in symbols if s and s.strip()))
    if not unique:
        return {"available": False, "symbols": [], "notes": ["未选择任何标的。"], "error": "empty_symbols"}

    conn = db.init_db()
    notes: list[str] = []
    try:
        meta: dict[str, dict[str, Any]] = {}
        metric_by_symbol: dict[str, dict[str, dict[str, float | None]]] = {}
        fcf_status: dict[str, dict[str, str]] = {}
        fcf_quarters: dict[str, dict[str, int]] = {}
        premium: dict[str, dict[str, Any]] = {}
        prices: dict[str, dict[str, list[Any]]] = {}
        pe_series: dict[str, dict[str, list[Any]]] = {}
        pb_series: dict[str, dict[str, list[Any]]] = {}
        valuation_fx: dict[str, dict[str, Any]] = {}

        for symbol in unique:
            stock_id = _symbol_to_id(conn, symbol)
            if stock_id is None:
                notes.append(f"{symbol}：库内无此标的，已跳过。")
                continue

            stock = repository.fetch_one(
                conn, "SELECT name, industry FROM stocks WHERE id = ?", (stock_id,)
            )
            meta[symbol] = {
                "name": (stock["name"] if stock else symbol).replace(" ", ""),
                "industry": stock["industry"] if stock else None,
            }

            metrics = _fetch_fy_metrics(conn, stock_id)
            metrics["ocf"] = _fetch_ocf(conn, stock_id)
            fcf_values, fcf_status[symbol], fcf_quarters[symbol] = _fetch_fcf(conn, stock_id)
            metrics["fcf"] = fcf_values
            metric_by_symbol[symbol] = metrics

            # 估值与快照：复用 analyze_stock，保证与财务页/报告页口径一致。
            try:
                analysis = analyze_stock(symbol)
                valuations = []
                for item in analysis.get("valuation") or []:
                    valuations.append(
                        {
                            "method": getattr(item, "method", None),
                            "fair_value_low": getattr(item, "fair_value_low", None),
                            "fair_value_high": getattr(item, "fair_value_high", None),
                            "margin_of_safety": getattr(item, "margin_of_safety", None),
                        }
                    )
                price = _snapshot_price(conn, stock_id)
                if price is None and analysis.get("snapshot"):
                    price = getattr(analysis["snapshot"], "price", None)
                premium[symbol] = peer_comparison.compute_premium(price, valuations, primary_method)
                score = analysis.get("score")
                moat = analysis.get("moat")
                cycle = analysis.get("cycle")
                meta[symbol].update(
                    {
                        "score": getattr(score, "total", None) if score else None,
                        "rating": getattr(score, "rating", None) if score else None,
                        "moat": getattr(moat, "rating", None) if moat else None,
                        "moat_evidence": list(getattr(moat, "evidence", []) or []) if moat else [],
                        "cycle": getattr(cycle, "position", None) if cycle else None,
                    }
                )
            except Exception as exc:  # 单标的估值失败不应让整页不可用
                notes.append(f"{symbol}：估值数据获取失败（{type(exc).__name__}），溢价留空。")
                premium[symbol] = peer_comparison.compute_premium(None, [], primary_method)

            dates, closes = _fetch_price_series(conn, stock_id)
            sampled = peer_comparison.sample_series(dates, closes, _MAX_SERIES_POINTS)
            prices[symbol] = {
                "dates": sampled["dates"],
                "values": sampled["values"],
                "normalized": peer_comparison.normalize_price(sampled["values"]),
            }

            # PE/PB 不能直接读 valuations：港股 F10 仅存「当前快照按报告期重复」，
            # 画出来是一条水平线。统一走报告页的对齐口径：A 股优先日频估值，
            # 港股用财报 EPS_TTM/BPS + 日 K 推导，并按 HKD→CNY 换算。
            try:
                aligned = build_valuation_history(conn, symbol)
                if aligned.get("fx"):
                    valuation_fx[symbol] = aligned["fx"]
                val_dates = aligned["dates"]
                pe_values = aligned["pe"]
                pb_values = aligned["pb"]
            except Exception as exc:  # 单标的对齐失败只留空该标的图，不影响整页
                notes.append(f"{symbol}：估值历史对齐失败（{type(exc).__name__}），PE/PB 图留空。")
                val_dates, pe_values, pb_values = [], [], []
            sampled_pe = peer_comparison.sample_series(val_dates, pe_values, _MAX_SERIES_POINTS)
            sampled_pb = peer_comparison.sample_series(val_dates, pb_values, _MAX_SERIES_POINTS)
            pe_series[symbol] = sampled_pe
            pb_series[symbol] = sampled_pb
        known_names = {
            f"{row['code']}.{row['market']}": str(row["name"] or "").replace(" ", "")
            for row in repository.fetch_all(conn, "SELECT code, market, name FROM stocks")
        }
    finally:
        conn.close()

    active = [s for s in unique if s in metric_by_symbol]
    if not active:
        return {"available": False, "symbols": [], "notes": notes, "error": "no_valid_symbols"}

    panel = peer_comparison.build_metric_panel(
        {s: metric_by_symbol[s] for s in active}, _METRICS
    )
    years = panel["years"]

    summary: dict[str, dict[str, dict[str, float | None]]] = {}
    for metric in _METRICS:
        summary[metric] = {
            symbol: peer_comparison.summarize(panel["metrics"][metric]["values"][symbol])
            for symbol in active
        }

    share_years = sorted(
        {str(y) for s in active for y in (fcf_status.get(s) or {})},
        key=lambda item: int(item) if item.isdigit() else 9999,
    )
    notes.append(
        "营收/净利/ROE 取年报披露值；OCF 取现金流量表经营活动净额；"
        "FCF 按年内已披露季度加总，FY 行只是第四季单季值、不再当全年；"
        "status=derived 表示代码推导而非公司直接披露，不足四季的年份不是完整年度。"
    )
    notes.append("增速由代码按 (本期/上期−1) 计算，上期缺失或为负时留空，不以 0 补位。")
    notes.append(
        "PE/PB 历史统一按交易日对齐：A 股优先用日频估值，缺口用财报口径补齐；"
        "港股 F10 只存当期快照，不能当历史序列，改用财报 EPS_TTM/BPS 与日 K 推导。"
    )
    if valuation_fx:
        fx = next(iter(valuation_fx.values()))
        notes.append(
            "港股 PE/PB 推导时收盘价按 HKD→CNY 换算（汇率 "
            + f"{fx.get('rate')}，来源 {fx.get('source')}，日期 {fx.get('date') or '未标注'}"
            + "），与财报人民币口径一致。"
        )
    notes.append(
        "买入溢价 = 现价 / 内在价值中枢 − 1，中枢默认取相对估值（历史 PE 分位）区间中点；"
        "为正表示买贵了，为负表示有安全边际；溢价率不构成买卖建议。"
    )
    if not share_years:
        notes.append("所选标的暂无 FCF 历史记录，自由现金流图留空。")

    return {
        "available": True,
        "symbols": active,
        "known_names": known_names,
        "meta": meta,
        "years": years,
        "metrics": panel["metrics"],
        "summary": summary,
        "premium": premium,
        "prices": prices,
        "pe_history": pe_series,
        "pb_history": pb_series,
        "valuation_fx": valuation_fx,
        "fcf_status": fcf_status,
        "fcf_quarters": fcf_quarters,
        "primary_method": primary_method,
        "notes": notes,
    }
