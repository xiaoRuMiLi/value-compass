"""段永平式毛估估取数编排：DB → analysis 纯计算 → 前端可消费 payload。

遵守 Ports & Adapters：本层只负责从库内取数与编排，不产生投资结论、不调 LLM。
金额单位统一为元，回本年数由 analysis.rough_valuation 计算。
"""

from __future__ import annotations

from typing import Any

from fundamental.analysis import rough_valuation
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

# 有息负债口径：短期借款 + 长期借款 + 应付债券 + 一年内到期非流动负债
# + 租赁负债 + 短期应付债券。银行业的存款/同业负债不适用此框架，会在 notes 标注。
_DEBT_CODES = (
    "SHORT_LOAN",
    "LONG_LOAN",
    "BOND_PAYABLE",
    "NONCURRENT_LIAB_1YEAR",
    "LEASE_LIAB",
    "SHORT_BOND_PAYABLE",
)


def _stock_id(conn: Any, symbol: str) -> int | None:
    try:
        code, market = parse_symbol(symbol)
    except ValueError:
        return None
    return repository.get_stock_id(conn, code, market)


def _latest_balance(conn: Any, stock_id: int) -> tuple[str | None, dict[str, float]]:
    """取最近一期资产负债表（balance）的全部科目值，返回报告期与 {code: value}。"""

    row = repository.fetch_one(
        conn,
        "SELECT report_date FROM statement_items WHERE stock_id = ? AND statement_type = 'balance' "
        "ORDER BY report_date DESC LIMIT 1",
        (stock_id,),
    )
    if not row:
        return None, {}
    report_date = str(row["report_date"])
    rows = repository.fetch_all(
        conn,
        "SELECT item_code, item_value FROM statement_items "
        "WHERE stock_id = ? AND report_date = ? AND statement_type = 'balance'",
        (stock_id, report_date),
    )
    values: dict[str, float] = {}
    for item in rows:
        if item["item_value"] is None:
            continue
        try:
            values[str(item["item_code"])] = float(item["item_value"])
        except (TypeError, ValueError):
            continue
    return report_date, values


def _market_cap(conn: Any, stock_id: int) -> float | None:
    row = repository.fetch_one(
        conn,
        "SELECT market_cap FROM snapshots WHERE stock_id = ? AND market_cap IS NOT NULL "
        "ORDER BY fetched_at DESC LIMIT 1",
        (stock_id,),
    )
    if row and row["market_cap"]:
        return float(row["market_cap"])
    row = repository.fetch_one(
        conn,
        "SELECT total_market_cap FROM valuations WHERE stock_id = ? AND total_market_cap IS NOT NULL "
        "ORDER BY trade_date DESC LIMIT 1",
        (stock_id,),
    )
    return float(row["total_market_cap"]) if row and row["total_market_cap"] else None


def _fy_profits(conn: Any, stock_id: int) -> list[tuple[str, float]]:
    rows = repository.fetch_all(
        conn,
        "SELECT report_date, item_value FROM statement_items "
        "WHERE stock_id = ? AND report_type = 'FY' AND item_code = 'PARENT_NETPROFIT' "
        "AND item_value IS NOT NULL ORDER BY report_date ASC",
        (stock_id,),
    )
    result: list[tuple[str, float]] = []
    for row in rows:
        try:
            result.append((str(row["report_date"])[:4], float(row["item_value"])))
        except (TypeError, ValueError):
            continue
    if result:
        return result
    rows = repository.fetch_all(
        conn,
        "SELECT report_date, net_profit FROM financials "
        "WHERE stock_id = ? AND report_type = 'FY' AND net_profit IS NOT NULL ORDER BY report_date ASC",
        (stock_id,),
    )
    return [
        (str(row["report_date"])[:4], float(row["net_profit"]))
        for row in rows
    ]


def _fy_history(conn: Any, stock_id: int) -> list[dict[str, Any]]:
    """取近 10 个年度的现金/营收/经营现金流/资本开支/总负债，按年份升序。"""

    rows = repository.fetch_all(
        conn,
        "SELECT report_date, item_code, item_name, item_value FROM statement_items "
        "WHERE stock_id = ? AND report_type = 'FY' AND item_value IS NOT NULL "
        "AND item_code IN ('MONETARYFUNDS','OPERATINGREVENUE','TOTAL_OPERATE_INCOME',"
        "'BUSINESS_REVENUE','REVENUE','NETCASH_OPERATE','CONSTRUCT_LONG_ASSET','TOTAL_LIABILITIES',"
        "'PARENT_NETPROFIT','FA_IR_DEPR','IA_AMORTIZE','LPE_AMORTIZE','USERIGHT_ASSET_AMORTIZE',"
        "'INVENTORY_REDUCE','OPERATE_RECE_REDUCE','OPERATE_PAYABLE_ADD') "
        "ORDER BY report_date ASC",
        (stock_id,),
    )
    buckets: dict[str, dict[str, Any]] = {}
    revenue_codes = {"OPERATINGREVENUE", "TOTAL_OPERATE_INCOME", "BUSINESS_REVENUE", "REVENUE"}
    # A 股叫「货币资金」，港股叫「现金及等价物」；两种口径都认，优先前者。
    cash_names = {"货币资金", "现金及等价物", "现金及现金等价物", "现金及银行存款"}
    direct_codes = {
        "NETCASH_OPERATE": "ocf",
        "CONSTRUCT_LONG_ASSET": "capex",
        "TOTAL_LIABILITIES": "liabilities",
        "PARENT_NETPROFIT": "profit",
        "FA_IR_DEPR": "depr",
        "IA_AMORTIZE": "ia_amortize",
        "LPE_AMORTIZE": "lpe_amortize",
        "USERIGHT_ASSET_AMORTIZE": "use_amortize",
        "INVENTORY_REDUCE": "inv_change",
        "OPERATE_RECE_REDUCE": "rece_change",
        "OPERATE_PAYABLE_ADD": "pay_change",
    }
    for row in rows:
        report_date = str(row["report_date"])
        if not report_date[:4].isdigit() or "-" not in report_date:  # 排除 TTM 等非年度期
            continue
        year = report_date[:4]
        code = str(row["item_code"])
        item = buckets.setdefault(year, {"year": year})
        try:
            value = float(row["item_value"])
        except (TypeError, ValueError):
            continue
        if code == "MONETARYFUNDS":
            name = str(row["item_name"] or "")
            if name in cash_names:
                item.setdefault("cash_by_name", {})[name] = value
        elif code in revenue_codes:
            item["revenue"] = value
        elif code in direct_codes:
            item[direct_codes[code]] = value
    for item in buckets.values():
        candidates = item.pop("cash_by_name", {})
        for name in ("货币资金", "现金及等价物", "现金及现金等价物", "现金及银行存款"):
            if name in candidates:
                item["cash"] = candidates[name]
                break
    return [buckets[year] for year in sorted(buckets)]


def _latest_metrics(conn: Any, stock_id: int) -> dict[str, Any]:
    """取最近一期年度的 ROE/ROIC/毛利率/负债率（质量维度）。"""

    row = repository.fetch_one(
        conn,
        "SELECT roe, roic, gross_margin, net_margin, debt_ratio FROM financials "
        "WHERE stock_id = ? AND report_type = 'FY' ORDER BY report_date DESC LIMIT 1",
        (stock_id,),
    )
    if not row:
        return {}
    return {key: row[key] for key in ("roe", "roic", "gross_margin", "net_margin", "debt_ratio")}


def build_rough_valuation(symbols: list[str]) -> dict[str, Any]:
    """构建多个标的的毛估估 payload；未知标的跳过并在 notes 说明。"""

    unique = list(dict.fromkeys(s.strip() for s in symbols if s and s.strip()))
    if not unique:
        return {"available": False, "symbols": [], "notes": ["未选择任何标的。"], "error": "empty_symbols"}

    conn = db.init_db()
    notes: list[str] = []
    items: dict[str, dict[str, Any]] = {}
    try:
        for symbol in unique:
            stock_id = _stock_id(conn, symbol)
            if stock_id is None:
                notes.append(f"{symbol}：库内无此标的，已跳过。")
                continue
            stock = repository.fetch_one(
                conn, "SELECT name, industry FROM stocks WHERE id = ?", (stock_id,)
            )
            name = (stock["name"] if stock else symbol).replace(" ", "")
            industry = stock["industry"] if stock else None

            report_date, balance = _latest_balance(conn, stock_id)
            cash = balance.get("MONETARYFUNDS")
            debt_codes = [code for code in _DEBT_CODES if code in balance]
            debt = sum(balance[code] for code in debt_codes) if debt_codes else None

            profits = _fy_profits(conn, stock_id)
            annual_profit = profits[-1][1] if profits else None
            profit_year = profits[-1][0] if profits else None
            growth = rough_valuation.growth_rate_from_profits([v for _, v in profits[-6:]])
            assets = rough_valuation.analyze_assets(balance)
            cycle = rough_valuation.analyze_profit_cycle(profits)

            annual_history = _fy_history(conn, stock_id)
            recent_history = annual_history[-10:]
            operating_cash = rough_valuation.analyze_operating_cash(recent_history)
            free_cash_flow = rough_valuation.analyze_free_cash_flow(recent_history)
            owner_earnings = rough_valuation.analyze_owner_earnings(recent_history)
            asset_quality = rough_valuation.analyze_asset_quality(balance, _latest_metrics(conn, stock_id))
            total_liabilities = assets.get("total_liabilities")

            result = rough_valuation.compute_rough_valuation(
                _market_cap(conn, stock_id), cash, debt, annual_profit, growth,
                assets=assets, profit_cycle=cycle,
                operating_cash=operating_cash, free_cash_flow=free_cash_flow,
                owner_earnings=owner_earnings, asset_quality=asset_quality,
                total_liabilities=total_liabilities,
            )
            result["asset_quality"] = asset_quality
            result["owner_earnings"] = owner_earnings
            result["cash_history"] = (operating_cash or {}).get("history") or []
            result["name"] = name
            result["industry"] = industry
            result["balance_date"] = report_date
            result["debt_codes"] = debt_codes
            result["profit_year"] = profit_year
            result["profit_history"] = [
                {"year": year, "value": value} for year, value in profits[-10:]
            ]
            if industry and ("银行" in industry or "保险" in industry or "证券" in industry):
                result["caveat"] = "金融企业的存款/同业负债与一般企业有息负债口径不同，本框架不适合直接套用。"
            items[symbol] = result
        known_names = {
            f"{row['code']}.{row['market']}": str(row["name"] or "").replace(" ", "")
            for row in repository.fetch_all(conn, "SELECT code, market, name FROM stocks")
        }
    finally:
        conn.close()

    active = list(items)
    if not active:
        return {"available": False, "symbols": [], "notes": notes, "error": "no_valid_symbols"}

    notes.append(
        "经营必需现金 = 留存比例 × 最近年度营收，比例由 LLM 参考历年现金/营收估计；"
        "只有超额现金（账上现金 − 经营必需现金）从买价中扣除；"
        "企业价格 = 市值 − 超额现金 + 总负债；核心生意价格 = 企业价格 − 非经营性投资资产。"
    )
    notes.append(
        "流动资产、固定资产、存货是经营必需资产，留在生意里、不从买价扣除；"
        "其占比与 ROE/毛利率作为质量维度，用来校验回本假设是否成立。"
    )
    notes.append(
        "主口径用所有者收益（归母净利润 + 折旧摊销 − 维持性资本开支 + 营运资本变动），"
        "维持性资本开支按近 10 年最低年度资本开支近似；自由现金流（经营现金流 − 资本开支）作对照。"
        "当前口径用最近年度值，常态口径用近 5 年中位数 + 近 10 年增速；"
        "近 3 年资本开支达前 3 年 1.2 倍时，额外给投资放量口径（回到历史峰值）。"
    )
    notes.append(
        "经营必需现金占营收比例由 LLM 参考历年现金/营收数据估计，代码只按该比例算钱；"
        "模型不可用时回退历史最低比率。"
    )
    notes.append("回本年数均不折现，不等于真实投资回收期，仅为毛估估口径。")
    return {
        "available": True,
        "symbols": active,
        "items": items,
        "known_names": known_names,
        "notes": notes,
    }
