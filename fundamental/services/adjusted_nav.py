"""对比页 Adjusted NAV 取数编排：DB → 纯计算 → LLM 定代理系数 → 前端 payload。

本层不产生投资结论：资产金额、股本、现价、财报披露的公允价值全部来自库内；
LLM 只给存货变现系数与固定资产重置系数两个代理参数，并必须引用输入证据。
金额单位统一为元。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from fundamental.analysis.adjusted_nav import BUCKET_LABELS, evaluate_adjusted_nav
from fundamental.config import load_settings
from fundamental.services.asset_value import (
    _extract_assets,
    _quote,
    _report_currency,
    _shares,
    _stock_id,
)
from fundamental.services.balance_breakdown import build_balance_view
from fundamental.services.fx import hkd_to_cny
from fundamental.services.narrative import estimate_revaluation_factors
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

# 财报直接披露公允价值的字段代码（extracted_financial_items.field_code）
_FV_CODES = ("FV_LISTED_EQUITY", "FV_UNLISTED_EQUITY", "FV_WEALTH_OTHER")

# 联营公司公允价值事实的 metric 前缀（research_facts）
_ASSOC_FV_METRIC_PREFIX = "business_model_daf17a77"


def _fv_yi_to_yuan(text: str) -> float | None:
    """从 '约人民币3,493.13 亿元' / '約為人民幣3,493.13 億元' 中提取亿元数值。"""

    match = re.search(r"([\d,]+(?:\.\d+)?)\s*[亿億]元", text)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", "")) * 1e8
    except ValueError:
        return None


def _reported_fv(conn: Any, stock_id: int, symbol: str) -> dict[str, dict[str, Any]]:
    """从库内取财报直接披露的公允价值，按最新报告期。"""

    out: dict[str, dict[str, Any]] = {}
    try:
        rows = repository.fetch_all(
            conn,
            "SELECT field_code, report_date, value_cny, quote, source_path "
            "FROM extracted_financial_items WHERE stock_id = ? AND field_code IN "
            "('FV_LISTED_EQUITY','FV_UNLISTED_EQUITY','FV_WEALTH_OTHER') "
            "ORDER BY report_date DESC",
            (stock_id,),
        )
    except Exception:  # noqa: BLE001 - 表结构变更时跳过
        rows = []
    seen: set[str] = set()
    for row in rows or []:
        code = str(row["field_code"])
        if code in seen:
            continue
        value = row["value_cny"]
        if value is None:
            continue
        seen.add(code)
        bucket = "listed_equity"
        out[bucket] = {
            "value": float(value),
            "source": f"财报公允价值附注 {code}（{row['report_date']}）",
            "quote": str(row["quote"] or "")[:300],
            "period": str(row["report_date"]),
            "grade": "A",
        }

    # 联营公司公允价值：research_facts 里 A 级引文
    try:
        facts = repository.fetch_all(
            conn,
            "SELECT metric, period, value_num, value, quote, source_tier "
            "FROM research_facts WHERE stock_id = ? AND metric LIKE ? "
            "AND quote LIKE '%公允價值%' ORDER BY period DESC LIMIT 3",
            (stock_id, _ASSOC_FV_METRIC_PREFIX + "%"),
        )
    except Exception:  # noqa: BLE001
        facts = []
    for fact in facts or []:
        text = str(fact["quote"] or "") + str(fact["value"] or "")
        value = fact["value_num"]
        amount = float(value) if value is not None else _fv_yi_to_yuan(text)
        if amount is None or amount <= 0:
            continue
        out["associates_jv"] = {
            "value": amount,
            "source": f"财报原文披露联营公司投资公允价值（{fact['period']}，{fact['source_tier']} 级引文）",
            "quote": str(fact["quote"] or "")[:300],
            "period": str(fact["period"]),
            "grade": "A",
        }
        break
    return out


def _gross_margin(conn: Any, stock_id: int) -> tuple[float | None, dict[str, Any]]:
    """从最近一个完整年度算毛利率：营业收入与营业成本。"""

    try:
        rows = repository.fetch_all(
            conn,
            "SELECT report_date, item_code, item_value FROM statement_items "
            "WHERE stock_id = ? AND item_code IN "
            "('OPERATE_INCOME','TOTAL_OPERATE_INCOME','OPERATE_COST') "
            "AND statement_type = 'income' ORDER BY report_date DESC",
            (stock_id,),
        )
    except Exception:  # noqa: BLE001
        rows = []
    by_date: dict[str, dict[str, float]] = {}
    for row in rows or []:
        date = str(row["report_date"])
        value = row["item_value"]
        if value is None:
            continue
        by_date.setdefault(date, {})[str(row["item_code"])] = float(value)
    for date in sorted(by_date, reverse=True):
        values = by_date[date]
        revenue = values.get("OPERATE_INCOME") or values.get("TOTAL_OPERATE_INCOME")
        cost = values.get("OPERATE_COST")
        if revenue and cost and revenue > 0 and cost > 0 and cost < revenue:
            return (revenue - cost) / revenue, {
                "period": date,
                "revenue": revenue,
                "cost": cost,
                "source": f"statement_items {date} 营业收入/营业成本",
            }
    return None, {"available": False}


def _proxy_evidence(conn: Any, symbol: str) -> list[dict[str, str]]:
    """取存货构成与固定资产原值/折旧的财报原文摘录，作为 LLM 定参证据。"""

    try:
        from fundamental.services.narrative._evidence import retrieve_for_terms
    except Exception:  # noqa: BLE001
        return []
    try:
        snippets = retrieve_for_terms(
            symbol,
            ["存货", "原材料", "自制半成品", "库存商品", "固定资产", "累计折旧", "重置"],
            max_snippets=6,
            max_chars=420,
        )
    except Exception:  # noqa: BLE001
        return []
    return [
        {
            "text": str(row.get("text") or "")[:420],
            "source": str(row.get("source") or ""),
            "keywords": str(row.get("keywords") or ""),
        }
        for row in snippets[:6]
    ]


def build_adjusted_nav(symbols: list[str], refresh: bool = False) -> dict[str, Any]:
    """构建多标的 Adjusted NAV payload。"""

    unique = list(dict.fromkeys(s.strip() for s in symbols if s and s.strip()))
    if not unique:
        return {"available": False, "symbols": [], "items": {}, "notes": ["未选择任何标的。"]}

    conn = db.init_db()
    notes: list[str] = []
    items: dict[str, Any] = {}
    known_names: dict[str, str] = {}
    facts_for_llm: dict[str, Any] = {}
    try:
        for symbol in unique:
            stock_id = _stock_id(conn, symbol)
            if stock_id is None:
                notes.append(f"{symbol}：库内无此标的，已跳过。")
                continue
            stock = repository.fetch_one(
                conn, "SELECT name, market FROM stocks WHERE id = ?", (stock_id,)
            )
            name = str((stock["name"] if stock else symbol) or symbol).replace(" ", "")
            known_names[symbol] = name
            market = str((stock["market"] if stock else "") or "")
            report_ccy = _report_currency(conn, stock_id, market)
            quote = _quote(conn, stock_id)
            price = quote.get("price")
            market_cap = quote.get("market_cap")
            shares = _shares(conn, stock_id, price, market_cap)

            try:
                view = build_balance_view(symbol)
            except Exception as exc:  # noqa: BLE001
                notes.append(f"{symbol}：资产负债表拆解失败（{type(exc).__name__}），Adjusted NAV 留空。")
                continue
            values = _extract_assets(view)
            period = str(view.get("current_period") or view.get("报告期") or "")
            reported = _reported_fv(conn, stock_id, symbol)
            margin, margin_info = _gross_margin(conn, stock_id)

            price_in_report_ccy = price
            market_cap_in_report_ccy = market_cap
            fx: dict[str, Any] | None = None
            if price is not None and market == "HK" and report_ccy == "CNY":
                fx = hkd_to_cny()
                if fx.get("rate"):
                    rate = float(fx["rate"])
                    price_in_report_ccy = price * rate
                    if market_cap is not None:
                        market_cap_in_report_ccy = float(market_cap) * rate

            book_assets = {
                key: values.get(key)
                for key in ("cash", "listed_equity", "associates_jv", "inventory", "fixed_assets")
            }
            book_assets["_total_assets"] = values.get("total_assets")

            evidence = _proxy_evidence(conn, symbol)
            facts_for_llm[symbol] = {
                "name": name,
                "period": period,
                "book_yi": {
                    BUCKET_LABELS[key]: round(values[key] / 1e8, 2)
                    for key in ("cash", "listed_equity", "associates_jv", "inventory", "fixed_assets")
                    if values.get(key) is not None
                },
                "gross_margin": None if margin is None else round(margin, 4),
                "gross_margin_period": margin_info.get("period"),
                "reported_fair_value_yi": {
                    BUCKET_LABELS[key]: round(row["value"] / 1e8, 2)
                    for key, row in reported.items()
                },
                "proxy_evidence": evidence,
            }
            items[symbol] = {
                "name": name,
                "period": period,
                "currency": report_ccy,
                "quote_currency": "HKD" if market == "HK" else "CNY",
                "quote_time": quote.get("fetched_at"),
                "price": price,
                "price_in_report_ccy": price_in_report_ccy,
                "market_cap": market_cap,
                "market_cap_in_report_ccy": market_cap_in_report_ccy,
                "shares": shares,
                "fx": fx,
                "book_assets": book_assets,
                "values": values,
                "reported_fv": reported,
                "gross_margin": margin,
                "gross_margin_info": margin_info,
                "proxy_evidence": evidence,
            }
    finally:
        conn.close()

    factors = estimate_revaluation_factors(facts_for_llm, refresh=refresh)
    try:
        settings = load_settings()
        tax_rate = float(settings.get("valuation.adjusted_nav.tax_rate", 0.25))
        band = float(settings.get("valuation.adjusted_nav.scenario_band", 0.10))
    except (TypeError, ValueError):
        tax_rate, band = 0.25, 0.10

    for symbol, item in items.items():
        entry = factors.get(symbol) or {}
        item["factors"] = entry
        item["computed"] = evaluate_adjusted_nav(
            book_assets=item["book_assets"],
            total_liabilities=item["values"].get("total_liabilities"),
            minority_equity=item["values"].get("minority_equity"),
            shares=item["shares"],
            price=item["price_in_report_ccy"],
            market_cap=item["market_cap_in_report_ccy"],
            reported_fv=item["reported_fv"],
            gross_margin=item["gross_margin"],
            factors=entry.get("factors"),
            tax_rate=tax_rate,
            scenario_band=band,
            report_period=item["period"],
            currency=item["currency"],
        )

    notes.append(
        "Adjusted NAV =（现金 + 公允价值金融资产 + 联营合营公允价值 + 存货可变现净值 "
        "+ 固定资产重置值 + 其他资产账面 − 重估增值递延税 − 总负债 − 少数股东权益）/ 总股本；"
        "资产可上可下重估，不是账面打折，也不是 DCF 内在价值。"
    )
    notes.append("证据等级 A=财报直接披露公允价值、B=代理重估（LLM 定系数）、C=保留账面未重估；逐项在 lines 中标注。")
    notes.append("重估增值按配置税率计提递延税负债；账面已按公允价值计量的金融资产不重复上调、不重复计税。")
    notes.append("负债与少数股东权益按账面刚性扣减未重估；股本由市值÷现价反推，可能与最新公告股本有差异。")

    return {
        "available": bool(items),
        "symbols": list(items),
        "known_names": known_names,
        "items": items,
        "notes": notes,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
