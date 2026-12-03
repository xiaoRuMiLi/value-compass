"""段永平式毛估估叙述：代码算数、LLM 把数字写成白话，结果本地缓存。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from fundamental.analysis import rough_valuation as rough_calc
from fundamental.models import ChatMessage
from fundamental.services.llm import chat_json, has_live_llm
from fundamental.services.rough_valuation import build_rough_valuation
from fundamental.utils.prompts import load_prompt

from ._cash_retention import estimate_cash_retention
from ._common import _build_prompt, _max_tokens, _now, _read_cache, _write_cache, forbidden_refs


def _fingerprint(symbols: list[str]) -> str:
    payload = json.dumps({"schema": 12, "symbols": sorted(symbols)}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _cache_path(symbols: list[str]) -> Path:
    from fundamental.utils.paths import cache_dir

    directory = cache_dir() / "narrative"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"rough_valuation_{_fingerprint(symbols)}.json"


def _yi(value: Any) -> str:
    if value is None:
        return "数据缺失"
    return f"{float(value) / 1e8:.1f} 亿元"


def _pct(value: Any) -> str:
    if value is None:
        return "数据缺失"
    return f"{float(value) * 100:.2f}%"


def _pct_point(value: Any) -> str:
    """财报里的 ROE/毛利率/负债率本身已是百分数数值（32.5 即 32.5%）。"""

    if value is None:
        return "数据缺失"
    return f"{float(value):.2f}%"


def _years(value: Any) -> str:
    if value is None:
        return "数据缺失"
    return f"{value} 年"


def _history_yi(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for point in points:
        try:
            result.append({
                "year": point.get("year"),
                "cash_yi": round(float(point["cash"]) / 1e8, 1),
                "revenue_yi": round(float(point["revenue"]) / 1e8, 1),
                "cash_to_revenue_pct": round(float(point["ratio"]) * 100, 2),
            })
        except (KeyError, TypeError, ValueError):
            continue
    return result


def _build_facts(payload: dict[str, Any]) -> dict[str, Any]:
    """把代码算好的数字与口径交给 LLM，禁止 LLM 自己计算。"""

    active = list(payload.get("symbols") or [])
    forbidden = forbidden_refs(payload.get("known_names") or {}, active)
    facts: dict[str, Any] = {
        "instruction": (
            "以下金额单位均为亿元，数字由代码算好，直接引用，禁止自行计算或换算。"
            "只允许提及 symbols 列表里的公司，禁止提及 forbidden_refs 中的任何其他公司。"
        ),
        "symbols": active,
        "forbidden_refs": forbidden,
        "companies": {},
        "notes": payload.get("notes") or [],
    }
    for symbol, item in (payload.get("items") or {}).items():
        assets = item.get("assets") or {}
        cycle = item.get("profit_cycle") or {}
        operating = item.get("operating_cash") or {}
        fcf = item.get("free_cash_flow") or {}
        owner = item.get("owner_earnings") or {}
        quality = item.get("asset_quality") or {}
        quote = item.get("quote") or {}
        quote_currency = quote.get("quote_currency") or "CNY"
        currency_label = "港元" if quote_currency == "HKD" else "人民币"
        market_cap_original = _yi(quote.get("market_cap_original"))
        if quote_currency == "HKD":
            market_cap_original = market_cap_original.replace("亿元", "亿港元")
        fx_rate = quote.get("fx_rate")
        company = {
            "name": item.get("name"),
            "industry": item.get("industry"),
            "balance_date": item.get("balance_date"),
            "profit_year": item.get("profit_year"),
            "quote_timing": {
                "as_of": quote.get("quote_as_of") or "时间未知",
                "source": quote.get("quote_source") or "数据缺失",
                "is_stale": bool(quote.get("quote_is_stale")),
                "price": (
                    f"{float(quote['price']):.2f} {currency_label}"
                    if quote.get("price") is not None else "数据缺失"
                ),
                "market_cap_original": f"{market_cap_original}{currency_label}",
                "fx_rate": (
                    f"1 港元 = {float(fx_rate):.5f} 人民币" if quote_currency == "HKD" and fx_rate else "无需换算"
                ),
                "fx_date": quote.get("fx_date") or "日期未知",
                "fx_source": quote.get("fx_source") or "来源未知",
                "fx_is_fallback": bool(quote.get("fx_is_fallback")),
                "market_cap_cny": _yi(item.get("market_cap")),
            },
            "market_cap": _yi(item.get("market_cap")),
            "cash": _yi(item.get("cash")),
            "operating_cash": {
                "ratio": _pct(operating.get("ratio")),
                "ratio_source": operating.get("ratio_source") or "数据缺失",
                "sample_years": operating.get("sample_years"),
                "history": _history_yi(operating.get("history") or []),
                "operating_cash_need": _yi(operating.get("operating_cash_need")),
                "excess_cash": _yi(operating.get("excess_cash")),
            },
            "interest_bearing_debt": _yi(item.get("interest_bearing_debt")),
            "total_liabilities": _yi(item.get("total_liabilities")),
            "pricing_basis": item.get("pricing_basis") or "数据缺失",
            "enterprise_price": _yi(item.get("enterprise_price")),
            "core_business_price": _yi(item.get("core_business_price")),
            "enterprise_price_stress": _yi(item.get("enterprise_price_stress")),
            "core_business_price_stress": _yi(item.get("core_business_price_stress")),
            "assets": {
                "total_assets": _yi(assets.get("total_assets")),
                "current_assets": _yi(assets.get("current_assets")),
                "fixed_assets": _yi(assets.get("fixed_assets")),
                "equity_investments": _yi(assets.get("equity_investments")),
                "financial_investments": _yi(assets.get("financial_investments")),
                "non_operating_assets": _yi(assets.get("non_operating_assets")),
                "parent_equity": _yi(assets.get("parent_equity")),
            },
            "free_cash_flow": {
                "latest_year": fcf.get("latest_year"),
                "latest_fcf": _yi(fcf.get("latest_fcf")),
                "latest_ocf": _yi(fcf.get("latest_ocf")),
                "latest_capex": _yi(fcf.get("latest_capex")),
                "median_5y_fcf": _yi(fcf.get("median_5y_fcf")),
                "peak_fcf": _yi(fcf.get("peak_fcf")),
                "peak_year": fcf.get("peak_year"),
                "fcf_growth": _pct(fcf.get("fcf_growth")),
                "capex_trend": (
                    "数据缺失" if fcf.get("capex_trend") is None
                    else f"{float(fcf['capex_trend']):.2f} 倍"
                ),
                "capex_status": fcf.get("capex_status") or "数据缺失，无法判定是否加大",
                "capex_expansion": (
                    "数据不足，无法判定是否加大" if fcf.get("capex_expansion") is None
                    else ("已识别近 3 年资本开支加大" if fcf.get("capex_expansion") else "有可比数据但未加大")
                ),
                "latest_capex_source": fcf.get("latest_capex_source") or "数据缺失",
            },
            "profit_cycle": {
                "cycle_position": cycle.get("cycle_position") or "数据缺失",
                "peak_year": cycle.get("peak_year"),
                "peak_profit": _yi(cycle.get("peak_profit")),
                "current_vs_peak": _pct(cycle.get("current_vs_peak")),
                "annual_profit": _yi(item.get("annual_profit")),
                "growth": _pct(item.get("growth")),
            },
            "owner_earnings": {
                "latest_year": owner.get("latest_year"),
                "latest_owner_earnings": _yi(owner.get("latest_owner_earnings")),
                "latest_profit": _yi(owner.get("latest_profit")),
                "depreciation_amortization": _yi(owner.get("latest_depreciation_amortization")),
                "maintenance_capex": _yi(owner.get("maintenance_capex")),
                "working_capital_change": _yi(owner.get("latest_working_capital_change")),
                "median_5y_owner_earnings": _yi(owner.get("median_5y_owner_earnings")),
                "peak_owner_earnings": _yi(owner.get("peak_owner_earnings")),
                "peak_year": owner.get("peak_year"),
                "growth": _pct(owner.get("owner_growth")),
                "interest_expense": _yi(owner.get("latest_interest_expense")),
                "effective_tax_rate": _pct(owner.get("latest_tax_rate")),
                "after_tax_interest_addback": _yi(owner.get("latest_after_tax_interest")),
                "unlevered_owner_earnings": _yi(owner.get("latest_unlevered_owner_earnings")),
                "median_5y_unlevered_owner_earnings": _yi(owner.get("median_5y_unlevered_owner_earnings")),
                "peak_unlevered_owner_earnings": _yi(owner.get("peak_unlevered_owner_earnings")),
                "tax_rate_missing_years": owner.get("tax_rate_missing_years"),
                "investment_income": _yi(owner.get("latest_investment_income")),
                "after_tax_investment_income": _yi(owner.get("latest_after_tax_investment_income")),
                "owner_earnings_ex_investments": _yi(owner.get("latest_owner_earnings_ex_investments")),
                "median_5y_owner_earnings_ex_investments": _yi(
                    owner.get("median_5y_owner_earnings_ex_investments")
                ),
                "peak_owner_earnings_ex_investments": _yi(
                    owner.get("peak_owner_earnings_ex_investments")
                ),
            },
            "asset_quality": {
                "fixed_assets": _yi(quality.get("fixed_assets")),
                "fixed_asset_pct": _pct(quality.get("fixed_asset_pct")),
                "inventory": _yi(quality.get("inventory")),
                "inventory_pct": _pct(quality.get("inventory_pct")),
                "goodwill": _yi(quality.get("goodwill")),
                "minority_equity": _yi(quality.get("minority_equity")),
                "roe": _pct_point(quality.get("roe")),
                "roic": _pct_point(quality.get("roic")),
                "gross_margin": _pct_point(quality.get("gross_margin")),
                "debt_ratio": _pct_point(quality.get("debt_ratio")),
            },
            "payback_scenarios": [
                {
                    "label": scenario.get("label"),
                    "basis": scenario.get("basis"),
                    "cash_flow": _yi(scenario.get("cash_flow")),
                    "growth": _pct(scenario.get("growth")),
                    "years": _years(scenario.get("years")),
                }
                for scenario in (item.get("payback_scenarios") or [])
            ],
            "payback_scenarios_stress": [
                {
                    "label": scenario.get("label"),
                    "basis": scenario.get("basis"),
                    "cash_flow": _yi(scenario.get("cash_flow")),
                    "growth": _pct(scenario.get("growth")),
                    "years": _years(scenario.get("years")),
                }
                for scenario in (item.get("payback_scenarios_stress") or [])
            ],
            "payback_scenarios_fcf": [
                {
                    "label": scenario.get("label"),
                    "cash_flow": _yi(scenario.get("cash_flow")),
                    "years": _years(scenario.get("years")),
                }
                for scenario in (item.get("payback_scenarios_fcf") or [])
            ],
            "primary_flow": item.get("primary_flow") or "所有者收益",
        }
        if item.get("caveat"):
            company["caveat"] = item["caveat"]
        facts["companies"][symbol] = company
    return facts


def _has_forbidden(text: str, refs: list[str]) -> bool:
    flat = str(text or "").replace(" ", "")
    return any(ref and ref.replace(" ", "") in flat for ref in refs)


def _parse_result(data: Any, facts: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return None
    symbols = facts.get("symbols") or []
    refs = [str(x) for x in (facts.get("forbidden_refs") or [])]
    items: dict[str, dict[str, str]] = {}
    for symbol in symbols:
        entry = data["items"].get(symbol) or {}
        paragraph = str(entry.get("paragraph") or "").strip() if isinstance(entry, dict) else ""
        if paragraph and not _has_forbidden(paragraph, refs):
            items[symbol] = {"paragraph": paragraph}
    if not items:
        return None
    summary = str(data.get("summary") or "")
    if not summary or _has_forbidden(summary, refs):
        summary = str(_fallback(facts).get("summary") or "")
    gaps = [str(x) for x in (data.get("data_gaps") or []) if x]
    if refs:
        gaps.append("叙述中只允许出现本次选中的标的，其他公司的文字已按代码数字重写。")
    return {
        "items": items,
        "summary": summary,
        "data_gaps": gaps,
    }


def _scenario_sentence(scenario: dict[str, Any], flow_name: str = "现金流") -> str:
    label = scenario.get("label") or "该口径"
    basis = scenario.get("basis") or ""
    cash_flow = scenario.get("cash_flow") or "数据缺失"
    growth = scenario.get("growth") or "数据缺失"
    years = scenario.get("years") or "数据缺失"
    if years == "数据缺失":
        return (
            f"{label}（{basis}）：{flow_name} {cash_flow}、增速 {growth}，"
            "按该现金流无法在有限年内覆盖核心生意价格。"
        )
    return f"{label}（{basis}）：{flow_name} {cash_flow}、增速 {growth}，约 {years} 可覆盖核心生意价格。"


def _fallback(facts: dict[str, Any]) -> dict[str, Any]:
    """LLM 不可用时的确定性降级：仍用代码算出的数字，不写定性判断。"""

    items: dict[str, dict[str, str]] = {}
    for symbol, company in (facts.get("companies") or {}).items():
        name = company.get("name") or symbol
        assets = company.get("assets") or {}
        operating = company.get("operating_cash") or {}
        fcf = company.get("free_cash_flow") or {}
        owner = company.get("owner_earnings") or {}
        quality = company.get("asset_quality") or {}
        cycle = company.get("profit_cycle") or {}
        timing = company.get("quote_timing") or {}
        fx_note = (
            f"{timing.get('fx_rate', '数据缺失')}（{timing.get('fx_source', '来源未知')}，"
            f"汇率日期 {timing.get('fx_date', '日期未知')}），换算后人民币市值 {timing.get('market_cap_cny', '数据缺失')}"
            if timing.get("fx_rate") not in (None, "无需换算")
            else "行情与财报同为人民币，无需换算"
        )
        pieces = [
            f"口径时点：财报数据截止 {company.get('balance_date') or '数据缺失'}"
            f"（最近年度利润 {company.get('profit_year') or '数据缺失'}）；"
            f"股价与市值截止 {timing.get('as_of', '时间未知')}（{timing.get('source', '数据缺失')}），"
            f"股价 {timing.get('price', '数据缺失')}，原币市值 {timing.get('market_cap_original', '数据缺失')}，{fx_note}。"
            + ("该行情为库内旧快照，不代表当前价格。" if timing.get("is_stale") else ""),
            f"{name}当前人民币市值 {company['market_cap']}；账上现金 {company['cash']}，"
            f"其中经营必需现金 {operating.get('operating_cash_need', '数据缺失')}"
            f"（留存比例 {operating.get('ratio', '数据缺失')}，"
            f"来源：{operating.get('ratio_source', '数据缺失')}），"
            f"超额现金 {operating.get('excess_cash', '数据缺失')}。",
            f"买下公司需承担有息负债 {company['interest_bearing_debt']}"
            f"（总负债 {company['total_liabilities']}，其中应付/预收等无息经营负债不进主口径买价）；"
            f"主口径企业价值 = 市值 + 有息负债 − 超额现金 = {company['enterprise_price']}；"
            f"再全额扣除非经营性投资资产（公允价值投资、权益法/联营合营、短期投资、投资物业）"
            f" {assets.get('non_operating_assets', '数据缺失')}后，"
            f"核心生意价格 {company['core_business_price']}；"
            f"总负债压力测试口径核心价 {company['core_business_price_stress']}，仅作保守校验。",
            f"经营资产留在生意里：固定资产 {quality.get('fixed_assets', '数据缺失')}"
            f"（占总资产 {quality.get('fixed_asset_pct', '数据缺失')}）、"
            f"存货 {quality.get('inventory', '数据缺失')}（占 {quality.get('inventory_pct', '数据缺失')}）、"
            f"少数股东权益 {quality.get('minority_equity', '数据缺失')}、"
            f"商誉 {quality.get('goodwill', '数据缺失')}；"
            f"ROE {quality.get('roe', '数据缺失')}、毛利率 {quality.get('gross_margin', '数据缺失')}、"
            f"资产负债率 {quality.get('debt_ratio', '数据缺失')}。",
            f"{owner.get('latest_year', '最近年度')} 年所有者收益 {owner.get('latest_owner_earnings', '数据缺失')}"
            f" = 归母净利润 {owner.get('latest_profit', '数据缺失')}"
            f" + 折旧摊销 {owner.get('depreciation_amortization', '数据缺失')}"
            f" − 维持性资本开支 {owner.get('maintenance_capex', '数据缺失')}"
            f" + 营运资本变动 {owner.get('latest_working_capital_change', '数据缺失')}；"
            f"利息费用 {owner.get('interest_expense', '数据缺失')}、"
            f"所得税率 {owner.get('effective_tax_rate', '数据缺失')}，"
            f"税后利息加回 {owner.get('after_tax_interest_addback', '数据缺失')}，"
            f"与买价匹配的未扣息所有者收益 {owner.get('unlevered_owner_earnings', '数据缺失')}；"
            f"投资收益 {owner.get('investment_income', '数据缺失')}、"
            f"税后投资收益 {owner.get('after_tax_investment_income', '数据缺失')} 已从现金流剔除，"
            f"剔除投资后所有者收益 {owner.get('owner_earnings_ex_investments', '数据缺失')}；"
            f"近 5 年中位数 {owner.get('median_5y_owner_earnings', '数据缺失')}、"
            f"近 10 年增速 {owner.get('growth', '数据缺失')}、"
            f"峰值 {owner.get('peak_owner_earnings', '数据缺失')}（{owner.get('peak_year', '-')} 年）。",
            f"对照口径 FCF {fcf.get('latest_fcf', '数据缺失')}"
            f"（经营现金流 {fcf.get('latest_ocf', '数据缺失')} − 资本开支 {fcf.get('latest_capex', '数据缺失')}）；"
            f"净利润周期位置 {cycle.get('cycle_position', '数据缺失')}，"
            f"近 10 年峰值 {cycle.get('peak_profit', '数据缺失')}（{cycle.get('peak_year', '-')} 年）。",
        ]
        capex_state = fcf.get("capex_expansion")
        if capex_state == "已识别近 3 年资本开支加大":
            pieces.append(
                f"近 3 年资本开支为上期的 {fcf.get('capex_trend', '数据缺失')}，"
                "已按投资放量假设纳入峰值 FCF 口径。"
            )
        elif capex_state in (None, "数据不足，无法判定是否加大", "数据缺失"):
            pieces.append(
                "资本开支缺少近 3 年与前 3 年的可比年度数据，无法判定是否加大；"
                "不得据此写成「资本开支未加大」。"
                + (f"最近年度资本开支 {fcf.get('latest_capex', '数据缺失')}"
                   f"（来源：{fcf.get('latest_capex_source', '数据缺失')}）仅供 FCF 对照。" if fcf.get("latest_capex") else "")
            )
        if company.get("caveat"):
            pieces.append(company["caveat"])
        else:
            for scenario in company.get("payback_scenarios") or []:
                pieces.append(_scenario_sentence(scenario, "剔除投资后所有者收益"))
            stress = [
                f"{s.get('label')} {s.get('years') or '不成立'}"
                for s in (company.get("payback_scenarios_stress") or [])
            ]
            if stress:
                pieces.append("总负债压力测试口径：" + " · ".join(stress) + "。")
            pieces.append(
                "以上回本年数均不折现，仅为毛估估口径，不等于真实投资回收期。"
            )
        items[symbol] = {"paragraph": "".join(pieces)}
    return {
        "items": items,
        "summary": "以上为代码按经营现金、负债与自由现金流多口径计算的回本年数，模型解读暂不可用。",
        "data_gaps": list(facts.get("notes") or []),
    }


def generate_rough_valuation(symbols: list[str], refresh: bool = False) -> dict[str, Any]:
    """生成毛估估白话；先读缓存，LLM 失败时降级为代码数字叙述。"""

    unique = list(dict.fromkeys(s.strip() for s in symbols if s and s.strip()))
    if not unique:
        return {"available": False, "verdict": None, "error": "empty_symbols"}

    path = _cache_path(unique)
    cached = _read_cache(path, ttl_days=30)
    if cached and not refresh:
        return {"available": True, "from_cache": True, **cached}

    payload = build_rough_valuation(unique)
    if not payload.get("available"):
        return {"available": False, "from_cache": False, "error": payload.get("error")}

    # LLM 只出留存比例参数，所有金额与回本仍由代码重算。
    retentions = estimate_cash_retention(payload)
    for symbol, item in list((payload.get("items") or {}).items()):
        info = retentions.get(symbol) or {}
        ratio = info.get("ratio")
        if isinstance(ratio, (int, float)):
            payload["items"][symbol] = rough_calc.recompute_with_cash_ratio(
                item, float(ratio), str(info.get("source") or "LLM 估计")
            )
            payload["items"][symbol]["cash_retention"] = info
    facts = _build_facts(payload)

    result: dict[str, Any] | None = None
    if has_live_llm():
        import logging

        logger = logging.getLogger(__name__)
        messages = [
            ChatMessage("system", load_prompt("rough_valuation")),
            ChatMessage("user", _build_prompt(facts)),
        ]
        for attempt in range(1, 4):
            try:
                data = chat_json(messages, max_tokens=_max_tokens("rough_valuation", 4000))
                result = _parse_result(data, facts)
                if result is not None:
                    break
                logger.warning("毛估估 LLM 第 %d 次返回结构不符合预期", attempt)
            except Exception as exc:
                logger.warning("毛估估 LLM 第 %d 次调用失败：%s", attempt, exc)
            result = None
        if result is None:
            logger.warning("毛估估 LLM 三次均失败，降级为代码数字叙述")

    fallback_used = result is None
    if fallback_used:
        result = _fallback(facts)

    body = {
        "generated_at": _now(),
        "symbols": unique,
        "fallback": fallback_used,
        "narrative": result,
        "data": payload,
        "cash_retention": {
            symbol: (item.get("cash_retention") or {}) for symbol, item in (payload.get("items") or {}).items()
        },
    }
    _write_cache(path, body)
    return {"available": True, "from_cache": False, **body}
