"""段永平式毛估估取数编排：DB → analysis 纯计算 → 前端可消费 payload。

遵守 Ports & Adapters：本层只负责从库内取数与编排，不产生投资结论、不调 LLM。
金额单位统一为元，回本年数由 analysis.rough_valuation 计算。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fundamental.analysis import rough_valuation
from fundamental.services import fx
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_BEIJING = timezone(timedelta(hours=8))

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
        "SELECT item_code, item_name, item_value FROM statement_items "
        "WHERE stock_id = ? AND report_date = ? AND statement_type = 'balance'",
        (stock_id, report_date),
    )
    values: dict[str, float] = {}
    names: dict[str, list[str]] = {}
    for item in rows:
        if item["item_value"] is None:
            continue
        try:
            code = str(item["item_code"])
            values[code] = float(item["item_value"])
            names.setdefault(str(item["item_name"] or ""), []).append(code)
        except (TypeError, ValueError):
            continue
    # 同一科目在库里可能同时有数字码和标准码（如 004001022 / NONCURRENT_FINASSET），
    # 只保留标准码，避免把同一笔投资加两遍。
    for codes in names.values():
        standard = [code for code in codes if not code.isdigit()]
        if standard:
            for code in codes:
                if code not in standard:
                    values.pop(code, None)
    return report_date, values


def _beijing_stamp(value: Any) -> str:
    """把 UTC ISO 时间转成北京时间，文案里明确行情时点。"""

    if not value:
        return "时间未知"
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(_BEIJING).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(value)[:16]


def _live_snapshot(symbol: str) -> Any | None:
    """实时行情优先；失败返回 None，由调用方回退库内快照。不写库、不调 LLM。"""

    try:
        from fundamental.config import load_settings
        from fundamental.providers.registry import make_provider_chain
        from fundamental.services.sync import fetch_with_fallback

        chain = make_provider_chain(load_settings(), "quote")
        snap = fetch_with_fallback(chain, "fetch_snapshot", symbol)
        if snap and getattr(snap, "price", None) and getattr(snap, "market_cap", None):
            return snap
    except Exception:  # noqa: BLE001 - 行情不可用必须降级，不能阻断估值
        return None
    return None


def _quote_context(conn: Any, stock_id: int, symbol: str) -> dict[str, Any]:
    """行情时点/币种/汇率：港股股价与市值为港元，统一换算成人民币再进买价。

    财报科目已在取数层按汇率换算成人民币入库；若市值直接用港元与财报相减，
    会低估港股买价约 10%。本函数把换算与时点作为元数据透传，由叙述层写明。
    """

    try:
        _, market = parse_symbol(symbol)
        is_hk = market.value == "HK"
    except ValueError:
        is_hk = False

    snap = _live_snapshot(symbol)
    source = "实时行情"
    if snap is None:
        row = repository.fetch_one(
            conn,
            "SELECT price, market_cap, fetched_at FROM snapshots "
            "WHERE stock_id = ? AND market_cap IS NOT NULL ORDER BY fetched_at DESC LIMIT 1",
            (stock_id,),
        )
        if row and row["market_cap"]:
            snap = row
            source = "库内快照（行情接口不可用）"
        else:
            row = repository.fetch_one(
                conn,
                "SELECT trade_date, close_price, total_market_cap FROM valuations "
                "WHERE stock_id = ? AND total_market_cap IS NOT NULL "
                "ORDER BY trade_date DESC LIMIT 1",
                (stock_id,),
            )
            if row and row["total_market_cap"]:
                snap = {
                    "price": row["close_price"],
                    "market_cap": row["total_market_cap"],
                    "fetched_at": row["trade_date"],
                }
                source = "库内估值序列（行情接口不可用）"

    if not snap:
        return {
            "market_cap": None, "price": None, "quote_currency": "HKD" if is_hk else "CNY",
            "market_cap_original": None, "fx_rate": None, "fx_date": None, "fx_source": None,
            "fx_is_fallback": False, "quote_as_of": "时间未知", "quote_source": "数据缺失",
            "quote_is_stale": True,
        }

    def field(key: str) -> Any:
        if isinstance(snap, dict):
            return snap.get(key)
        return getattr(snap, key, None)

    raw_cap = float(field("market_cap"))
    price_value = field("price")
    price = float(price_value) if price_value is not None else None
    as_of = _beijing_stamp(field("fetched_at"))
    is_stale = source != "实时行情"

    if is_hk:
        fx_info = fx.hkd_to_cny()
        rate = float(fx_info["rate"])
        currency = "HKD"
        fx_meta = {
            "fx_date": fx_info.get("date") or "日期未知",
            "fx_source": fx_info.get("source") or "来源未知",
            "fx_is_fallback": bool(fx_info.get("is_fallback")),
        }
    else:
        rate = 1.0
        currency = "CNY"
        fx_meta = {"fx_date": None, "fx_source": "人民币财报与行情同币种，无需换算", "fx_is_fallback": False}

    return {
        "market_cap": raw_cap * rate,
        "price": price,
        "quote_currency": currency,
        "market_cap_original": raw_cap,
        "fx_rate": rate,
        **fx_meta,
        "quote_as_of": as_of,
        "quote_source": source,
        "quote_is_stale": is_stale,
    }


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
        "'INVENTORY_REDUCE','OPERATE_RECE_REDUCE','OPERATE_PAYABLE_ADD',"
        "'INTEREST_EXPENSE','FE_INTEREST_EXPENSE','PAY_INTEREST_COMMISSION',"
        "'INTEREST_INCOME','FE_INTEREST_INCOME','INVEST_INCOME','INVEST_JOINT_INCOME',"
        "'004011202','004011203','FAIRVALUE_CHANGE_INCOME',"
        "'INCOME_TAX','TOTAL_PROFIT') "
        "ORDER BY report_date ASC",
        (stock_id,),
    )
    # 港股年报常把资本开支只披露为 TTM 四季汇总，单列出来供 FCF 对照使用；
    # 不写进 capex（维持性资本开支口径），避免把扩张性投入当成常年维持开支。
    ttm_capex = repository.fetch_one(
        conn,
        "SELECT item_value FROM statement_items WHERE stock_id = ? AND report_date = 'TTM' "
        "AND item_code = 'CONSTRUCT_LONG_ASSET' AND item_value IS NOT NULL LIMIT 1",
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
        "INCOME_TAX": "income_tax",
        "TOTAL_PROFIT": "total_profit",
    }
    # 同一年度可能有多个利息口径，优先损益表「利息费用/融资成本」，再退财务费用明细与支付利息。
    interest_codes = ("INTEREST_EXPENSE", "FE_INTEREST_EXPENSE", "PAY_INTEREST_COMMISSION")
    # 投资收益按科目名归并：联营/合营溢利优先于通用「投资收益」，避免 A 股口径重复相加。
    invest_names = {
        "投资收益": "other",
        "对联营合营企业投资收益": "joint",
        "应占联营公司溢利": "joint",
        "应占合营公司溢利": "joint",
        "公允价值变动收益": "fair_value",
        "利息收入": "interest",
        "利息收入（财务费用明细）": "interest",
    }
    for row in rows:
        report_date = str(row["report_date"])
        if not report_date[:4].isdigit() or "-" not in report_date:  # 排除 TTM 等非年度期
            continue
        year = report_date[:4]
        code = str(row["item_code"])
        item_name = str(row["item_name"] or "")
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
        elif code in interest_codes:
            item.setdefault("interest_by_code", {})[code] = value
        elif item_name in invest_names:
            item.setdefault("invest_by_name", {})[item_name] = value
        elif code in direct_codes:
            item[direct_codes[code]] = value
    for item in buckets.values():
        candidates = item.pop("cash_by_name", {})
        for name in ("货币资金", "现金及等价物", "现金及现金等价物", "现金及银行存款"):
            if name in candidates:
                item["cash"] = candidates[name]
                break
        interests = item.pop("interest_by_code", {})
        for code in interest_codes:
            if code in interests:
                item["interest"] = interests[code]
                break
        invest = item.pop("invest_by_name", {})
        joint = sum(
            value for name, value in invest.items() if invest_names[name] == "joint"
        ) or None
        fair_value = invest.get("公允价值变动收益")
        interest_income = invest.get("利息收入") or invest.get("利息收入（财务费用明细）")
        other = invest.get("投资收益")
        parts: list[float] = []
        if joint is not None:  # 已有联营/合营明细时不再叠加通用投资收益，避免重复
            parts.append(joint)
        elif other is not None:
            parts.append(other)
        for value in (fair_value, interest_income):
            if value is not None:
                parts.append(value)
        item["investment_income"] = sum(parts) if parts else None
    if ttm_capex and buckets:
        try:
            value = float(ttm_capex["item_value"])
            latest_year = max(buckets)
            if buckets[latest_year].get("capex") is None:
                buckets[latest_year]["fcf_capex"] = value
                buckets[latest_year]["fcf_capex_source"] = "财报原文四季汇总（TTM）"
        except (TypeError, ValueError):
            pass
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
            if balance and not debt_codes:
                debt = 0.0
                notes.append(
                    f"{symbol}：资产负债表未识别到有息负债科目，主口径按 0 处理；"
                    "若存在其他计息口径需人工复核。"
                )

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

            quote = _quote_context(conn, stock_id, symbol)
            result = rough_valuation.compute_rough_valuation(
                quote["market_cap"], cash, debt, annual_profit, growth,
                assets=assets, profit_cycle=cycle,
                operating_cash=operating_cash, free_cash_flow=free_cash_flow,
                owner_earnings=owner_earnings, asset_quality=asset_quality,
                total_liabilities=total_liabilities,
            )
            result["asset_quality"] = asset_quality
            result["owner_earnings"] = owner_earnings
            result["quote"] = quote
            if quote["quote_is_stale"]:
                notes.append(
                    f"{symbol}：实时行情不可用，市值/股价回退至 {quote['quote_as_of']} 的库内记录，"
                    "请勿把该时点当作当前价格。"
                )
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
        "股价与市值按行情时点取数：A 股为人民币；港股价与市值原币为港元，"
        "按 HKD→CNY 汇率换算成人民币后，才与已换算成人民币的财报科目相减。"
        "财报科目以 balance_date/profit_year 为准，行情以 quote.quote_as_of 为准，两者时点不同，不得混为一谈。"
        "资产负债表取最新一期（balance_date，可能含季报），利润与现金流取最近完整年度（profit_year），"
        "两者本来就错配，结论中必须分别写明、不得说成同一份年报。"
    )
    notes.append(
        "经营必需现金 = 留存比例 × 最近年度营收，比例由 LLM 参考历年现金/营收估计；"
        "只有超额现金（账上现金 − 经营必需现金）从买价中扣除。"
        "主口径企业价值 = 市值 + 有息负债 − 超额现金；核心生意价格 = 企业价值 − 非经营性投资资产"
        "（公允价值投资、权益法投资/联营合营、短期投资、投资物业全额扣除），与国际 EV 口径一致"
        "（应付/预收等无息经营负债不进买价）。"
        "投资资产既然全额扣价，其对应收益（联营/合营溢利、投资收益、公允价值变动、利息收入）必须从现金流剔除。"
        "另保留总负债版本作清算/压力测试，仅作对照、不作主结论。"
    )
    notes.append(
        "流动资产、固定资产、存货是经营必需资产，留在生意里、不从买价扣除；"
        "其占比与 ROE/毛利率作为质量维度，用来校验回本假设是否成立。"
    )
    notes.append(
        "主口径用剔除投资后所有者收益（归母净利润 + 折旧摊销 − 维持性资本开支 + 营运资本变动"
        " + 税后利息加回 − 税后投资收益），与「市值 + 有息负债 − 非经营投资资产」买价匹配；"
        "税率按所得税费用/利润总额计算，缺失时按税前金额处理并标记。"
        "维持性资本开支按近 10 年最低年度资本开支近似；自由现金流（经营现金流 − 资本开支）作对照。"
        "当前口径用最近年度值，常态口径用近 5 年中位数 + 近 10 年增速；"
        "近 3 年资本开支达前 3 年 1.2 倍时，额外给投资放量口径（回到历史峰值）。"
    )
    notes.append(
        "经营必需现金占营收比例由 LLM 参考历年现金/营收数据估计，代码只按该比例算钱；"
        "模型不可用时回退历史最低比率。"
    )
    notes.append(
        "资本开支扩张判定需要近 3 年与前 3 年可比的年度资本开支；"
        "数据不足时 capex_expansion 为 null（无法判定），绝不等于「未加大」。"
        "港股只有 TTM 四季汇总资本开支时，只用它修正 FCF 对照，不用于估计维持性资本开支。"
    )
    notes.append("回本年数均不折现，不等于真实投资回收期，仅为毛估估口径。")
    return {
        "available": True,
        "symbols": active,
        "items": items,
        "known_names": known_names,
        "notes": notes,
    }
