"""段永平式毛估估：经营现金/负债/自由现金流调整后的买价与回本年数（纯计算）。

问法：
    市值是多少？账上现金里有多少是维持经营必须留的、多少是多余能拿走的？
    买下公司要承接多少负债？除开多余现金、算上负债，实际为生意付了多少钱？
    公司每年能拿出多少自由现金流？按当前/常态/投资放量口径各几年赚回？

口径（v3，主口径对齐国际 EV / FCFF）：
- 经营必需现金率由 LLM 参考历年「现金 / 营收」估计；超额现金 = max(0, 现金 − 经营必需现金)
- 主口径企业价值 = 市值 + 有息负债 − 超额现金；有息负债只含借款、债券、租赁等需付息/需清偿的债务
- 主口径核心生意价格 = 企业价值 − 非经营性投资资产（权益投资 + 金融资产 + 投资性房地产）
- 压力测试口径 = 市值 − 超额现金 + 总负债 − 非经营性投资资产；经营负债已体现在营运资本里，
  再加进买价属于双重保守，只作清算/压力测试，不作主结论
- 分母匹配：主口径回本用「未扣息所有者收益」= 归母净利润 + 折旧摊销 − 维持性资本开支
  + 营运资本变动 + 税后利息加回；税后利息 = 利息费用 × (1 − 所得税费用/利润总额)
- 自由现金流 FCF = 经营活动现金流净额 − 资本开支；作对照（国内现金流量表中利息多在筹资端）
- 近 3 年资本开支 ≥ 前 3 年 1.2 倍视为扩张期，额外给「投资放量口径」（现金流回到历史峰值）

不折现、不做 DCF；所有结论由代码算出，LLM 只负责写成白话。
"""

from __future__ import annotations

from typing import Any

_EQUITY_INVEST_CODES = (
    "LONG_EQUITY_INVEST",       # 长期股权投资 / 联营公司权益
    "OTHER_EQUITY_INVEST",      # 其他权益工具投资
    "JOINT_VENTURE_INVEST",     # 合营公司权益
    "004001019",                # 港股「其他投资」（权益法核算）
    "004001017",                # 港股「长期投资」
)
_FINANCIAL_INVEST_CODES = (
    "TRADE_FINASSET",           # 交易性金融资产 / 流动公允价值金融资产
    "FVTPL_FINASSET",           # FVTPL（新）
    "FVTOCI_FINASSET",          # FVTOCI（新）
    "TRADE_FINASSET_NOTFVTPL",  # FVTOCI（旧口径）
    "HOLD_MATURITY_INVEST",     # 持有至到期投资
    "NONCURRENT_FINASSET",      # 港股「指定以公允价值记账之金融资产（非流动）」
    "OTHER_CURRENT_FINASSET",   # 港股「其他金融资产（流动）」
    "OTHER_NONCURRENT_FINASSET",  # 其他非流动金融资产
    "004002008",                # 港股「短期投资」
    "INVEST_REALESTATE",        # 投资性房地产
)


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    count = len(ordered)
    return (
        ordered[count // 2]
        if count % 2 == 1
        else (ordered[count // 2 - 1] + ordered[count // 2]) / 2.0
    )


def growth_rate_from_profits(profits: list[float | None]) -> float | None:
    """按首末有效年度净利润算 CAGR；要求首值 > 0、末值 > 0、跨度 >= 1 年。"""

    valid = [(idx, _num(v)) for idx, v in enumerate(profits) if _num(v) is not None and _num(v) > 0]
    if len(valid) < 2:
        return None
    first_idx, first = valid[0]
    last_idx, last = valid[-1]
    years = last_idx - first_idx
    if years <= 0:
        return None
    return (last / first) ** (1.0 / years) - 1.0


def payback_years(
    price: float | None,
    cash_flow: float | None,
    growth: float | None = None,
    max_years: int = 50,
) -> int | None:
    """现金流逐年按增速累加，累计覆盖价格所需年数；不成立返回 None。"""

    target = _num(price)
    base = _num(cash_flow)
    rate = _num(growth)
    if target is None or base is None or target <= 0 or base <= 0:
        return None
    rate = 0.0 if rate is None else max(-0.95, rate)
    cumulative = 0.0
    current = base
    for year in range(1, max(1, int(max_years)) + 1):
        cumulative += current
        if cumulative >= target:
            return year
        current *= 1.0 + rate
    return None


def analyze_assets(balance: dict[str, Any]) -> dict[str, Any]:
    """从资产负债表取资产结构；缺失科目为 None，不补零、不做推测。"""

    def get(code: str) -> float | None:
        return _num(balance.get(code))

    def subtotal(codes: tuple[str, ...]) -> tuple[float | None, list[str]]:
        pairs = [(code, get(code)) for code in codes]
        present = [(code, value) for code, value in pairs if value is not None]
        if not present:
            return None, []
        return sum(value for _, value in present), [code for code, _ in present]

    equity, equity_codes = subtotal(_EQUITY_INVEST_CODES)
    financial, financial_codes = subtotal(_FINANCIAL_INVEST_CODES)
    non_operating = None if equity is None and financial is None else (equity or 0.0) + (financial or 0.0)

    return {
        "total_assets": get("TOTAL_ASSETS"),
        "current_assets": get("TOTAL_CURRENT_ASSETS"),
        # 油气开采企业 A 股把 PP&E 拆成固定资产 + 油气资产，不能只看固定资产。
        "fixed_assets": subtotal(("FIXED_ASSET", "OIL_GAS_ASSET"))[0],
        "intangible_assets": get("INTANGIBLE_ASSET"),
        "equity_investments": equity,
        "financial_investments": financial,
        "non_operating_assets": non_operating,
        "total_liabilities": get("TOTAL_LIABILITIES"),
        "parent_equity": get("TOTAL_PARENT_EQUITY"),
        "equity_codes": equity_codes,
        "financial_codes": financial_codes,
    }


def analyze_operating_cash(
    history: list[dict[str, Any]],
    ratio_override: float | None = None,
    ratio_source: str | None = None,
) -> dict[str, Any] | None:
    """估算经营必需现金占营收比例，默认取历史最低值；可传入 LLM 给出的比例覆盖。

    历年现金/营收序列同时返回，供叙述层交给 LLM 自己估计留存比例。
    """

    if not history:
        return None
    ratios: list[float] = []
    points: list[dict[str, Any]] = []
    for row in history:
        cash = _num(row.get("cash"))
        revenue = _num(row.get("revenue"))
        if cash is None or revenue is None or revenue <= 0 or cash < 0:
            continue
        ratio = cash / revenue
        points.append({"year": row.get("year"), "cash": cash, "revenue": revenue, "ratio": ratio})
        if 0.03 <= ratio <= 2.0:  # 剔除异常堆积或口径混杂的年份
            ratios.append(ratio)
    floor_ratio = min(ratios) if ratios else None
    ratio = floor_ratio if ratio_override is None else _num(ratio_override)
    latest_cash = _num(history[-1].get("cash"))
    latest_revenue = _num(history[-1].get("revenue"))
    need = (
        ratio * latest_revenue
        if ratio is not None and latest_revenue is not None and latest_revenue > 0
        else None
    )
    excess = None if latest_cash is None or need is None else max(0.0, latest_cash - need)
    return {
        "ratio": ratio,
        "ratio_source": ratio_source or ("代码规则：历史最低现金收入比" if ratio_override is None else "外部给定"),
        "floor_ratio": floor_ratio,
        "history": points,
        "sample_years": len(ratios),
        "latest_revenue": latest_revenue,
        "latest_cash": latest_cash,
        "operating_cash_need": need,
        "excess_cash": excess,
        "note": (
            "经营必需现金 = 留存比例 × 最近年度营收；只有超额现金才从买价中扣除。"
            "留存比例由 LLM 参考历年现金/营收估计，模型不可用时回退历史最低比率。"
        ),
    }


def recompute_with_cash_ratio(item: dict[str, Any], ratio: float, source: str) -> dict[str, Any]:
    """按给定留存比例重算买价与回本情景（纯计算，不修改入参）。"""

    result = dict(item)
    operating = dict((item.get("operating_cash") or {}))
    history = operating.get("history") or []
    latest_cash = operating.get("latest_cash")
    latest_revenue = operating.get("latest_revenue")
    need = (
        ratio * latest_revenue
        if latest_revenue is not None and latest_revenue > 0
        else None
    )
    excess = None if latest_cash is None or need is None else max(0.0, latest_cash - need)
    operating.update({
        "ratio": ratio,
        "ratio_source": source,
        "operating_cash_need": need,
        "excess_cash": excess,
    })
    recomputed = compute_rough_valuation(
        item.get("market_cap"),
        item.get("cash"),
        item.get("interest_bearing_debt"),
        item.get("annual_profit"),
        item.get("growth"),
        assets=item.get("assets"),
        profit_cycle=item.get("profit_cycle"),
        operating_cash=operating,
        free_cash_flow=item.get("free_cash_flow"),
        owner_earnings=item.get("owner_earnings"),
        asset_quality=item.get("asset_quality"),
        total_liabilities=item.get("total_liabilities"),
    )
    for key, value in recomputed.items():
        result[key] = value
    result["cash_retention_source"] = source
    return result


def analyze_free_cash_flow(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    """FCF = 经营现金流净额 − 资本开支；识别常态水平、峰值与资本开支扩张。"""

    series: list[dict[str, Any]] = []
    for row in history:
        ocf = _num(row.get("ocf"))
        # FCF 专用资本开支可用 TTM 四季汇总补齐；它不参与所有者收益的「维持性资本开支」估计。
        fcf_capex = _num(row.get("fcf_capex"))
        capex = fcf_capex if fcf_capex is not None else _num(row.get("capex"))
        capex_source = (
            row.get("fcf_capex_source") or ("年报资本开支" if capex is not None else "数据缺失")
        )
        year = row.get("year")
        if ocf is None:
            continue
        series.append({
            "year": year,
            "ocf": ocf,
            "capex": capex,
            "capex_source": capex_source,
            "fcf": ocf - (capex or 0.0),
        })
    if not series:
        return None

    values = [item["fcf"] for item in series]
    latest = series[-1]
    last_five = sorted(values[-5:])
    count = len(last_five)
    median = (
        last_five[count // 2]
        if count % 2 == 1
        else (last_five[count // 2 - 1] + last_five[count // 2]) / 2.0
    )
    peak_item = max(series, key=lambda item: item["fcf"])

    capex_trend = None
    if len(values) >= 6:
        recent = [item["capex"] for item in series[-3:] if item["capex"] is not None]
        prior = [item["capex"] for item in series[-6:-3] if item["capex"] is not None]
        if recent and prior and sum(prior) > 0:
            capex_trend = (sum(recent) / len(recent)) / (sum(prior) / len(prior))
    # 数据不足时必须返回 None（未知），不能返回 False（未加大）：
    # 否则叙述层会把「没有可比数据」误写成「资本开支未加大」。
    expansion = None if capex_trend is None else capex_trend >= 1.2
    capex_status = (
        "数据不足，无法判定是否加大" if expansion is None
        else ("近 3 年资本开支加大" if expansion else "有可比数据但未加大")
    )

    return {
        "series": series,
        "latest_fcf": latest["fcf"],
        "latest_year": latest["year"],
        "latest_ocf": latest["ocf"],
        "latest_capex": latest["capex"],
        "latest_capex_source": latest["capex_source"],
        "median_5y_fcf": median,
        "peak_fcf": peak_item["fcf"],
        "peak_year": peak_item["year"],
        "fcf_growth": growth_rate_from_profits(values[-10:]),
        "capex_trend": capex_trend,
        "capex_expansion": expansion,
        "capex_status": capex_status,
        "note": (
            "FCF = 经营活动现金流量净额 − 购建固定资产无形资产和其他长期资产支付的现金"
            "（港股若年报只给 TTM 四季汇总，则用该值补齐 FCF，不拿它估计维持性资本开支）；"
            "近 3 年资本开支达到前 3 年 1.2 倍视为扩张期，额外给投资放量口径。"
            "缺少可比年度资本开支时 capex_expansion 为 null，表示无法判定，绝非「未加大」。"
        ),
    }


def analyze_owner_earnings(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    """巴菲特所有者收益：净利润 + 折旧摊销 − 维持性资本开支 ± 营运资本变动。

    维持性资本开支用近 10 年最低资本开支近似（保守口径，扩张性开支不扣）；
    营运资本变动 = 存货的减少 + 经营性应收项目的减少 + 经营性应付项目的增加。
    现金流量的调节项带符号：减少为负表示占用现金，故直接相加即为现金影响。
    """

    if not history:
        return None
    series: list[dict[str, Any]] = []
    for row in history:
        profit = _num(row.get("profit"))
        ocf = _num(row.get("ocf"))
        if profit is None or ocf is None:
            continue
        depr = sum(
            value
            for value in (
                _num(row.get("depr")),
                _num(row.get("ia_amortize")),
                _num(row.get("lpe_amortize")),
                _num(row.get("use_amortize")),
            )
            if value is not None
        ) or None
        inv_chg = _num(row.get("inv_change"))
        rece_chg = _num(row.get("rece_change"))
        pay_chg = _num(row.get("pay_change"))
        wc_parts = [value for value in (inv_chg, rece_chg, pay_chg) if value is not None]
        wc_change = sum(wc_parts) if wc_parts else None
        capex = _num(row.get("capex"))
        interest = _num(row.get("interest"))
        income_tax = _num(row.get("income_tax"))
        pretax_profit = _num(row.get("total_profit"))
        tax_rate = None
        if income_tax is not None and pretax_profit is not None and pretax_profit > 0:
            tax_rate = min(1.0, max(0.0, income_tax / pretax_profit))
        # 税率缺失时按税前金额处理并标记，避免用假设税率编造数字。
        after_tax_interest = None if interest is None else interest * (1.0 - (tax_rate or 0.0))
        investment_income = _num(row.get("investment_income"))
        after_tax_investment_income = (
            None if investment_income is None
            else investment_income * (1.0 - (tax_rate or 0.0))
        )
        series.append({
            "year": row.get("year"),
            "profit": profit,
            "ocf": ocf,
            "depreciation_amortization": depr,
            "capex": capex,
            "working_capital_change": wc_change,
            "interest_expense": interest,
            "tax_rate": tax_rate,
            "after_tax_interest": after_tax_interest,
            "investment_income": investment_income,
            "after_tax_investment_income": after_tax_investment_income,
        })

    # 维持性资本开支 = 近 10 年最低年度资本开支（不含缺失年）
    capex_values = [item["capex"] for item in series if item["capex"] is not None]
    maintenance = min(capex_values) if capex_values else None
    for item in series:
        owner = item["profit"]
        if item["depreciation_amortization"] is not None:
            owner += item["depreciation_amortization"]
        if maintenance is not None:
            owner -= maintenance
        if item["working_capital_change"] is not None:
            owner += item["working_capital_change"]
        item["owner_earnings"] = owner
        item["owner_earnings_unlevered"] = owner + (item["after_tax_interest"] or 0.0)
        # 非经营投资资产已全额从买价扣除，其收益必须从分母剔除，避免双重计算。
        item["owner_earnings_ex_investments"] = (
            item["owner_earnings_unlevered"] - (item["after_tax_investment_income"] or 0.0)
        )
        item["maintenance_capex"] = maintenance

    values = [item["owner_earnings"] for item in series]
    unlevered_values = [item["owner_earnings_unlevered"] for item in series]
    ex_investment_values = [item["owner_earnings_ex_investments"] for item in series]
    latest = series[-1] if series else None
    peak = max(series, key=lambda item: item["owner_earnings"]) if series else None
    unlevered_peak = max(series, key=lambda item: item["owner_earnings_unlevered"]) if series else None
    ex_investment_peak = max(series, key=lambda item: item["owner_earnings_ex_investments"]) if series else None
    tax_missing = sum(
        1 for item in series
        if (item["interest_expense"] is not None or item["investment_income"] is not None)
        and item["tax_rate"] is None
    )
    return {
        "series": series,
        "maintenance_capex": maintenance,
        "latest_year": latest["year"] if latest else None,
        "latest_owner_earnings": latest["owner_earnings"] if latest else None,
        "latest_profit": latest["profit"] if latest else None,
        "latest_depreciation_amortization": latest["depreciation_amortization"] if latest else None,
        "latest_working_capital_change": latest["working_capital_change"] if latest else None,
        "median_5y_owner_earnings": _median(values[-5:]),
        "peak_owner_earnings": peak["owner_earnings"] if peak else None,
        "peak_year": peak["year"] if peak else None,
        "owner_growth": growth_rate_from_profits(values[-10:]),
        "latest_interest_expense": latest["interest_expense"] if latest else None,
        "latest_tax_rate": latest["tax_rate"] if latest else None,
        "latest_after_tax_interest": latest["after_tax_interest"] if latest else None,
        "latest_unlevered_owner_earnings": latest["owner_earnings_unlevered"] if latest else None,
        "median_5y_unlevered_owner_earnings": _median(unlevered_values[-5:]),
        "peak_unlevered_owner_earnings": (
            unlevered_peak["owner_earnings_unlevered"] if unlevered_peak else None
        ),
        "peak_unlevered_year": unlevered_peak["year"] if unlevered_peak else None,
        "unlevered_growth": growth_rate_from_profits(unlevered_values[-10:]),
        "latest_investment_income": latest["investment_income"] if latest else None,
        "latest_after_tax_investment_income": (
            latest["after_tax_investment_income"] if latest else None
        ),
        "latest_owner_earnings_ex_investments": (
            latest["owner_earnings_ex_investments"] if latest else None
        ),
        "median_5y_owner_earnings_ex_investments": _median(ex_investment_values[-5:]),
        "peak_owner_earnings_ex_investments": (
            ex_investment_peak["owner_earnings_ex_investments"] if ex_investment_peak else None
        ),
        "peak_ex_investments_year": ex_investment_peak["year"] if ex_investment_peak else None,
        "ex_investments_growth": growth_rate_from_profits(ex_investment_values[-10:]),
        "tax_rate_missing_years": tax_missing,
        "note": (
            "含息所有者收益 = 归母净利润 + 折旧摊销 − 维持性资本开支（近 10 年最低资本开支近似）"
            " + 营运资本变动（存货的减少 + 经营性应收的减少 + 经营性应付的增加）；"
            "未扣息所有者收益 = 含息所有者收益 + 税后利息（利息费用 × (1 − 所得税费用/利润总额)），"
            "用于匹配市值 + 有息负债的买价口径；"
            "剔除投资后所有者收益 = 未扣息所有者收益 − 税后投资收益（联营/合营溢利、投资收益、"
            "公允价值变动收益、利息收入），因为对应投资资产已全额从买价扣除；"
            "税率缺失年份按税前金额处理并在 tax_rate_missing_years 标记。"
        ),
    }


def analyze_asset_quality(
    balance: dict[str, Any],
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """资产质量维度：固定资产/存货/商誉/少数股东权益/ROE/负债率（不进买价，用于校验回本假设）。"""

    metrics = metrics or {}
    total_assets = _num(balance.get("TOTAL_ASSETS"))
    fixed = _num(balance.get("FIXED_ASSET"))
    inventory = _num(balance.get("INVENTORY"))
    goodwill = _num(balance.get("GOODWILL"))
    minority = _num(balance.get("MINORITY_EQUITY"))
    return {
        "fixed_assets": fixed,
        "inventory": inventory,
        "goodwill": goodwill,
        "minority_equity": minority,
        "total_assets": total_assets,
        "fixed_asset_pct": fixed / total_assets if fixed is not None and total_assets else None,
        "inventory_pct": inventory / total_assets if inventory is not None and total_assets else None,
        "roe": _num(metrics.get("roe")),
        "roic": _num(metrics.get("roic")),
        "gross_margin": _num(metrics.get("gross_margin")),
        "debt_ratio": _num(metrics.get("debt_ratio")),
        "note": (
            "固定资产、存货是经营必需资产，留在生意里、不从买价扣除；"
            "其占比与 ROE/毛利率决定回本假设是否成立，商誉提示并购减值风险。"
        ),
    }


def analyze_profit_cycle(profits: list[tuple[str, float]]) -> dict[str, Any] | None:
    """从近 10 年年度利润识别峰值、谷值、常态利润与历史增速（净利润仅作参照）。"""

    pairs: list[tuple[int, float]] = []
    for year, value in profits:
        amount = _num(value)
        try:
            y = int(str(year)[:4])
        except (TypeError, ValueError):
            continue
        if amount is None or amount <= 0:
            continue
        pairs.append((y, amount))
    pairs.sort()
    if len(pairs) < 2:
        return None

    window = pairs[-10:]
    first_year, first = window[0]
    last_year, last = window[-1]
    peak_year, peak = max(window, key=lambda item: item[1])
    trough_year, trough = min(window, key=lambda item: item[1])

    last_five = sorted(value for _, value in pairs[-5:])
    count = len(last_five)
    median = (
        last_five[count // 2]
        if count % 2 == 1
        else (last_five[count // 2 - 1] + last_five[count // 2]) / 2.0
    )
    history_growth = (last / first) ** (1.0 / (last_year - first_year)) - 1.0
    position_ratio = last / peak if peak > 0 else None
    if position_ratio is None:
        position = None
    elif position_ratio >= 0.95:
        position = "周期高位"
    elif position_ratio >= 0.70:
        position = "周期中高位"
    elif position_ratio >= 0.45:
        position = "周期中低位"
    else:
        position = "周期底部"

    return {
        "first_year": first_year,
        "first_profit": first,
        "last_year": last_year,
        "last_profit": last,
        "peak_year": peak_year,
        "peak_profit": peak,
        "trough_year": trough_year,
        "trough_profit": trough,
        "current_vs_peak": position_ratio - 1.0 if position_ratio is not None else None,
        "cycle_position": position,
        "median_5y_profit": median,
        "history_growth": history_growth,
    }


def compute_rough_valuation(
    market_cap: float | None,
    cash: float | None,
    interest_bearing_debt: float | None,
    annual_profit: float | None,
    growth: float | None = None,
    *,
    assets: dict[str, Any] | None = None,
    profit_cycle: dict[str, Any] | None = None,
    operating_cash: dict[str, Any] | None = None,
    free_cash_flow: dict[str, Any] | None = None,
    owner_earnings: dict[str, Any] | None = None,
    asset_quality: dict[str, Any] | None = None,
    total_liabilities: float | None = None,
    max_years: int = 50,
) -> dict[str, Any]:
    """返回毛估估结果，金额单位与输入一致（元）；输入缺失时对应字段为 None。"""

    cap = _num(market_cap)
    money = _num(cash)
    debt = _num(interest_bearing_debt)
    profit = _num(annual_profit)
    rate = _num(growth)

    net_cash = None if money is None or debt is None else money - debt
    excess = (operating_cash or {}).get("excess_cash")
    liabilities = _num(total_liabilities)
    # 主口径：国际通行 EV 思路，只把需要付息/清偿的有息负债计入买价。
    enterprise_price = (
        cap + float(debt) - float(excess)
        if cap is not None and excess is not None and debt is not None
        else None
    )
    # 压力测试：旧的宽口径，总负债含应付/预收等无息经营负债，会与营运资本重复计算。
    stress_enterprise_price = (
        cap - float(excess) + liabilities
        if cap is not None and excess is not None and liabilities is not None
        else None
    )
    non_operating = (assets or {}).get("non_operating_assets")

    def after_non_operating(value: float | None) -> float | None:
        if value is None:
            return None
        result = value - float(non_operating) if non_operating is not None else value
        return result if result > 0 else None

    core_price = after_non_operating(enterprise_price)
    stress_price = after_non_operating(stress_enterprise_price)

    fcf = free_cash_flow or {}
    owner = owner_earnings or {}

    def build_scenarios(
        cash_flows: dict[str, Any],
        flow_name: str,
        price: float | None = None,
    ) -> list[dict[str, Any]]:
        """按同一套三口径生成回本情景；price 缺省用主口径核心买价。"""

        target = core_price if price is None else price
        latest = _num(cash_flows.get("latest_value"))
        median = _num(cash_flows.get("median_5y_value"))
        peak = _num(cash_flows.get("peak_value"))
        rate_value = _num(cash_flows.get("growth"))
        result: list[dict[str, Any]] = []
        if target is None:
            return result
        if latest is not None:
            result.append({
                "label": "当前口径",
                "basis": f"{cash_flows.get('latest_year')} 年{flow_name}",
                "cash_flow": latest,
                "growth": 0.0,
                "years": payback_years(target, latest, 0.0, max_years),
            })
        if median is not None:
            result.append({
                "label": "常态口径（周期调整）",
                "basis": f"近 5 年{flow_name}中位数 + 近 10 年增速",
                "cash_flow": median,
                "growth": rate_value,
                "years": payback_years(target, median, rate_value, max_years),
            })
        if fcf.get("capex_expansion") and peak is not None:
            result.append({
                "label": "投资放量口径",
                "basis": (
                    f"近 3 年资本开支为前 3 年的 {float(fcf['capex_trend']):.1f} 倍，"
                    f"假设放量后{flow_name}回到 {cash_flows.get('peak_year')} 年峰值"
                ),
                "cash_flow": peak,
                "growth": 0.0,
                "years": payback_years(target, peak, 0.0, max_years),
            })
        return result

    # 分母与买价匹配：买价含利息债务且已扣投资资产，现金流需加回税后利息、剔除投资收益。
    def pick(*keys: str) -> Any:
        for key in keys:
            if owner.get(key) is not None:
                return owner.get(key)
        return None

    owner_flow = {
        "latest_year": owner.get("latest_year"),
        "latest_value": pick(
            "latest_owner_earnings_ex_investments",
            "latest_unlevered_owner_earnings",
            "latest_owner_earnings",
        ),
        "median_5y_value": pick(
            "median_5y_owner_earnings_ex_investments",
            "median_5y_unlevered_owner_earnings",
            "median_5y_owner_earnings",
        ),
        "peak_value": pick(
            "peak_owner_earnings_ex_investments",
            "peak_unlevered_owner_earnings",
            "peak_owner_earnings",
        ),
        "peak_year": pick("peak_ex_investments_year", "peak_unlevered_year", "peak_year"),
        "growth": pick("ex_investments_growth", "unlevered_growth", "owner_growth"),
    }
    fcf_flow = {
        "latest_year": fcf.get("latest_year"),
        "latest_value": fcf.get("latest_fcf"),
        "median_5y_value": fcf.get("median_5y_fcf"),
        "peak_value": fcf.get("peak_fcf"),
        "peak_year": fcf.get("peak_year"),
        "growth": fcf.get("fcf_growth"),
    }
    owner_scenarios = build_scenarios(owner_flow, "剔除投资后所有者收益", core_price)
    stress_scenarios = build_scenarios(owner_flow, "剔除投资后所有者收益", stress_price)
    fcf_scenarios = build_scenarios(fcf_flow, "FCF", core_price)
    scenarios = owner_scenarios or fcf_scenarios  # 主口径：剔除投资后所有者收益；缺失时回退 FCF

    static_years = (
        owner_scenarios[0]["years"]
        if owner_scenarios
        else (fcf_scenarios[0]["years"] if fcf_scenarios else None)
    )

    return {
        "market_cap": cap,
        "cash": money,
        "interest_bearing_debt": debt,
        "net_cash": net_cash,  # 旧口径，仅作参照
        "operating_cash": operating_cash,
        "excess_cash": excess,
        "total_liabilities": liabilities,
        "enterprise_price": enterprise_price,
        "enterprise_price_stress": stress_enterprise_price,
        "assets": assets,
        "non_operating_assets": non_operating,
        "core_business_price": core_price,
        "core_business_price_stress": stress_price,
        "pricing_basis": (
            "主口径：市值 + 有息负债 − 超额现金 − 非经营投资资产（公允价值投资/权益法投资/短期投资全扣，匹配剔除投资收益的现金流）；"
            "压力测试：市值 − 超额现金 + 总负债 − 非经营投资资产（经营负债与营运资本重复计入，仅作保守校验）"
        ),
        "annual_profit": profit,
        "growth": rate,
        "static_payback_years": static_years,
        "growth_payback_years": static_years,
        "profit_cycle": profit_cycle,
        "free_cash_flow": fcf,
        "owner_earnings": owner,
        "asset_quality": asset_quality,
        "payback_scenarios": scenarios,
        "payback_scenarios_stress": stress_scenarios,
        "payback_scenarios_fcf": fcf_scenarios,
        "primary_flow": "剔除投资后所有者收益" if owner_scenarios else "FCF",
        "note": (
            "主口径企业价值 = 市值 + 有息负债 − 超额现金；核心生意价格 = 企业价值 − 非经营投资资产"
            "（公允价值投资、权益法投资、短期投资、投资物业全额扣除）。"
            "有息负债只含借款/债券/租赁等需付息或清偿的债务，应付/预收等无息经营负债已体现在营运资本变动里，"
            "不进主口径买价；总负债版本只作清算/压力测试。"
            "主口径回本按剔除投资后所有者收益（净利润 + 折旧摊销 − 维持性资本开支 ± 营运资本变动"
            " + 税后利息加回 − 税后投资收益）累计覆盖核心生意价格，FCF 作对照；"
            "均不折现，不等于真实投资回收期。"
        ),
    }
