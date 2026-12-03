"""Adjusted NAV：把资产从账面价值重估到公允价值（可上可下）。

纯计算层：不取数、不调 LLM、不写数据库。输入是代码取好的账面金额、
财报直接披露的公允价值、LLM 给定的重估系数；输出归母调整后净资产与每股价值。

口径（国际惯例）：
    Adjusted NAV / Revalued NAV 是**公允价值口径**，不是账面打折，也不是 DCF。
    资产重估可以向上也可以向下；负债按公允价值近似（短期账面、长期有息负债缺
    折现数据时保留账面并标注）；少数股东权益按账面扣减并标注。
    重估增值按惯例计提递延税负债（默认 25%，可配置），同时给出税前/税后结果。

证据等级（每一项都显式输出，不静默混用）：
    A = 财报直接披露的公允价值（如上市股权层级表、联营公司投资公允价值）
    B = 代理重估（存货按毛利率 × 变现系数、固定资产按重置系数）
    C = 保留账面（投资物业成本模式、其他资产残差），不装作已重估

公式：
    重估后资产 = Σ 各类资产公允价值
    重估增值 = 重估后资产 − 账面资产（仅正向部分计提递延税）
    递延税负债 = 重估增值 × 税率
    归母 Adjusted NAV = 重估后资产 − 递延税 − 总负债 − 少数股东权益
    每股价值 = 归母 Adjusted NAV / 总股本

关键约定：
* 已在账面按公允价值计量的金融资产，账面即公允价值，不重复上调、不重复计税。
* 代理重估的系数由 LLM 给定、代码钳制；模型不可用时回退中性值（存货 1.0、
  固定资产 1.0），即不重估，而不是编造一个增值。
* 归母 NAV ≤ 0 时不输出每股价值（不写 0、不硬算溢价）。
"""

from __future__ import annotations

from typing import Any, Mapping

BUCKET_LABELS: dict[str, str] = {
    "cash": "现金及等价物",
    "listed_equity": "上市股权 / 公允价值金融资产",
    "associates_jv": "联营 / 合营公司权益",
    "inventory": "存货",
    "fixed_assets": "固定资产 / 投资物业",
    "other_assets": "其他资产（残差）",
}

# 代理重估默认系数（中性 = 不重估）；LLM 不可用时回退到这里。
NEUTRAL_FACTORS: dict[str, float] = {
    "inventory": 1.0,
    "fixed_assets": 1.0,
}

_FACTOR_BOUNDS: dict[str, tuple[float, float]] = {
    # 存货：(1 + 毛利率 × 变现系数)，变现系数本身限定 0~1
    "inventory_realization": (0.0, 1.0),
    # 固定资产：账面 × 重置系数，0.5~2.0
    "fixed_replacement": (0.5, 2.0),
}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _clamp(key: str, value: Any) -> float | None:
    number = _num(value)
    if number is None:
        return None
    low, high = _FACTOR_BOUNDS[key]
    return max(low, min(high, number))


def evaluate_adjusted_nav(
    *,
    book_assets: Mapping[str, Any],
    total_liabilities: Any,
    minority_equity: Any = None,
    shares: Any = None,
    price: Any = None,
    market_cap: Any = None,
    reported_fv: Mapping[str, Any] | None = None,
    gross_margin: Any = None,
    factors: Mapping[str, Any] | None = None,
    tax_rate: Any = 0.25,
    scenario_band: float = 0.10,
    report_period: str | None = None,
    currency: str | None = None,
) -> dict[str, Any]:
    """按 Adjusted NAV 口径重估资产并计算每股价值。

    ``book_assets`` 键：cash / listed_equity / associates_jv / inventory /
    fixed_assets / other_assets，值为元。
    ``reported_fv`` 键：associates_jv / listed_equity 等，值为
    ``{"value": 元, "source": ..., "quote": ..., "period": ...}``；缺该项则用账面。
    ``factors`` 键：inventory_realization / fixed_replacement；缺项用中性值 1.0。
    ``market_cap`` 是当前总市值（与 price 同币种，元）；缺省时用 price × shares 反推。
    ``scenario_band`` 是保守/乐观档对代理系数的绝对偏移。
    """

    missing: list[str] = []
    book_total = _num((book_assets or {}).get("_total_assets"))
    liabilities = _num(total_liabilities)
    share_count = _num(shares)
    current_price = _num(price)
    current_cap = _num(market_cap)
    if current_cap is None and current_price is not None and share_count is not None:
        current_cap = current_price * share_count
    margin = _num(gross_margin)
    tax = _num(tax_rate)
    tax = max(0.0, min(1.0, tax if tax is not None else 0.25))
    band = max(0.0, min(0.5, _num(scenario_band) if _num(scenario_band) is not None else 0.10))

    if book_total is None:
        missing.append("官方总资产")
    if liabilities is None:
        missing.append("总负债")
    if share_count is None or share_count <= 0:
        missing.append("总股本")
    if minority_equity is None:
        missing.append("少数股东权益（按 0 处理，可能高估归母价值）")
    if margin is None:
        missing.append("毛利率（存货按账面、不重估）")

    result: dict[str, Any] = {
        "available": False,
        "reason": None,
        "missing": missing,
        "report_period": report_period,
        "currency": currency,
        "tax_rate": tax,
        "lines": [],
        "bridge": {},
        "per_share": {},
        "premium": {},
        "market_cap": {},
        "scenarios": {},
        "notes": [],
    }
    if book_total is None or liabilities is None or share_count is None or share_count <= 0:
        result["reason"] = "总资产 / 总负债 / 总股本缺失，无法计算 Adjusted NAV"
        return result

    reported = reported_fv or {}
    fac = factors or {}
    realization = _clamp("inventory_realization", fac.get("inventory_realization"))
    replacement = _clamp("fixed_replacement", fac.get("fixed_replacement"))
    realization = realization if realization is not None else 0.0
    replacement = replacement if replacement is not None else 1.0

    def _fv_override(key: str) -> tuple[float | None, dict[str, Any] | None]:
        row = reported.get(key)
        if not isinstance(row, dict):
            return None, None
        value = _num(row.get("value"))
        if value is None or value <= 0:
            return None, None
        return value, row

    def _build(delta: float) -> tuple[list[dict[str, Any]], float, float]:
        """返回 (逐项明细, 重估后资产合计, 重估增值合计)。"""
        lines: list[dict[str, Any]] = []
        known_sum = 0.0
        for key, label in BUCKET_LABELS.items():
            book = _num((book_assets or {}).get(key))
            fv_raw, fv_row = _fv_override(key)
            if book is None:
                if fv_raw is not None:
                    # 账面科目缺、但财报直接披露公允价值：以披露值作为账面近似
                    # （FVTPL/FVOCI 本就按公允价值计量），并从残差中扣除，避免重复计入。
                    book = fv_raw
                    known_sum += book
                    lines.append({
                        "key": key,
                        "label": label,
                        "book": book,
                        "fair": fv_raw,
                        "change": 0.0,
                        "evidence": "A",
                        "source": f"账面科目缺失，按财报直接披露公允价值计入（{fv_row.get('source') if fv_row else '-'}）",
                        "quote": str((fv_row or {}).get("quote") or "")[:300],
                    })
                continue
            book = max(0.0, book)
            known_sum += book
            fair = book
            method = "C"
            source = "保留账面，未重估"
            quote = ""

            if key == "cash":
                fair, method, source = book, "A", "现金账面即公允价值"
            elif key == "listed_equity":
                # 账面已按公允价值计量。只在披露口径可核对（FV ≥ 账面）时向上覆盖；
                # 披露值口径窄于账面科目（FV < 账面）时保留账面，不静默下调资产。
                fv, row = _fv_override(key)
                if fv is not None and fv > book:
                    fair, method = fv, "A"
                    source = "财报披露公允价值高于账面，向上重估：" + str(row.get("source") or "")
                    quote = str(row.get("quote") or "")[:300]
                elif fv is not None:
                    method, source = "A", (
                        "账面已按公允价值计量（FVTPL/FVOCI）；披露值 %.1f 亿口径窄于账面 %.1f 亿，"
                        "保留账面不静默下调" % (fv / 1e8, book / 1e8)
                    )
                else:
                    method, source = "A", "账面已按公允价值计量（FVTPL/FVOCI），不重复上调"
            elif key == "associates_jv":
                fv, row = _fv_override(key)
                if fv is not None and fv > book:
                    fair, method = fv, "A"
                    source = "财报披露联营公司公允价值高于权益法账面，向上重估：" + str(row.get("source") or "")
                    quote = str(row.get("quote") or "")[:300]
                elif fv is not None:
                    method, source = "C", (
                        "披露公允价值 %.1f 亿低于权益法账面 %.1f 亿，口径可能不一致，保留账面"
                        % (fv / 1e8, book / 1e8)
                    )
                else:
                    method, source = "C", "权益法账面值，未披露可核对公允价值，保留账面"
            elif key == "inventory" and margin is not None:
                r = max(0.0, min(1.0, realization + delta))
                fair = book * (1.0 + margin * r)
                method, source = "B", (
                    "可变现净值代理：账面 × (1 + 毛利率 %.1f%% × 变现系数 %.0f%%)"
                    % (margin * 100, r * 100)
                )
            elif key == "fixed_assets":
                r = max(0.5, min(2.0, replacement + delta))
                fair = book * r
                if abs(r - 1.0) < 1e-9:
                    method, source = "C", "重置系数中性（1.0），未重估；投资物业为成本模式"
                else:
                    method, source = "B", "重置成本代理：账面 × 重置系数 %.2f" % r

            lines.append({
                "key": key,
                "label": label,
                "book": book,
                "fair": fair,
                "change": fair - book,
                "evidence": method,
                "source": source,
                "quote": quote,
            })

        residual = max(0.0, book_total - known_sum)
        if residual > 0:
            lines.append({
                "key": "other_assets",
                "label": BUCKET_LABELS["other_assets"],
                "book": residual,
                "fair": residual,
                "change": 0.0,
                "evidence": "C",
                "source": "官方总资产 − 已取明细残差（含应收/无形/商誉/递延税/在建工程），保留账面",
                "quote": "",
            })
        adjusted_total = sum(row["fair"] for row in lines)
        uplift = sum(max(0.0, row["change"]) for row in lines)
        return lines, adjusted_total, uplift

    base_lines, base_total, base_uplift = _build(0.0)
    min_tax = base_uplift * tax
    base_equity = base_total - min_tax - liabilities - (_num(minority_equity) or 0.0)
    base_per_share = base_equity / share_count if base_equity > 0 else None
    base_premium = (
        current_price / base_per_share - 1.0
        if current_price is not None and current_price > 0 and base_per_share
        else None
    )

    scenarios: dict[str, Any] = {}
    for name, delta in (("low", -band), ("base", 0.0), ("high", band)):
        lines, total, uplift = _build(delta)
        tax_liability = uplift * tax
        equity = total - tax_liability - liabilities - (_num(minority_equity) or 0.0)
        per_share = equity / share_count if equity > 0 else None
        premium = (
            current_price / per_share - 1.0
            if current_price is not None and current_price > 0 and per_share
            else None
        )
        scenarios[name] = {
            "label": {"low": "保守", "base": "基准", "high": "乐观"}[name],
            "adjusted_total": total,
            "revaluation_uplift": uplift,
            "deferred_tax": tax_liability,
            "equity": equity,
            # 该档每股价值 × 总股本 = 该档对应市值；与 equity 同口径同币种。
            "nav_market_cap": equity,
            "per_share": per_share,
            "premium": premium,
        }

    cap_low = scenarios["low"]["equity"]
    cap_base = base_equity
    cap_high = scenarios["high"]["equity"]
    cap_payload: dict[str, Any] = {
        "current": current_cap,
        "low": cap_low,
        "base": cap_base,
        "high": cap_high,
        "premium_vs_low": current_cap - cap_low if current_cap is not None else None,
        "premium_vs_base": current_cap - cap_base if current_cap is not None else None,
        "premium_vs_high": current_cap - cap_high if current_cap is not None else None,
        "premium_rate_vs_base": (
            current_cap / cap_base - 1.0
            if current_cap is not None and cap_base > 0 else None
        ),
    }
    if current_cap is None:
        result["missing"].append("当前总市值（市值溢价留空）")

    result.update({
        "available": True,
        "lines": base_lines,
        "bridge": {
            "book_total": book_total,
            "adjusted_total": base_total,
            "revaluation_uplift": base_uplift,
            "deferred_tax": min_tax,
            "adjusted_total_after_tax": base_total - min_tax,
            "total_liabilities": liabilities,
            "minority_equity": _num(minority_equity) or 0.0,
            "attributable_nav": base_equity,
        },
        "per_share": {
            "low": scenarios["low"]["per_share"],
            "base": base_per_share,
            "high": scenarios["high"]["per_share"],
        },
        "premium": {
            "price": current_price,
            "low": scenarios["low"]["premium"],
            "base": base_premium,
            "high": scenarios["high"]["premium"],
        },
        "market_cap": cap_payload,
        "scenarios": scenarios,
    })
    if base_per_share is None:
        result["reason"] = "归母 Adjusted NAV ≤ 0，每股价值无意义，留空不写 0"

    counts: dict[str, int] = {}
    for row in base_lines:
        counts[row["evidence"]] = counts.get(row["evidence"], 0) + 1
    result["notes"].append(
        "证据等级：A=财报直接披露公允价值；B=代理重估（存货毛利率 / 固定资产重置系数）；"
        "C=保留账面未重估。本标的 A %d 项、B %d 项、C %d 项。"
        % (counts.get("A", 0), counts.get("B", 0), counts.get("C", 0))
    )
    result["notes"].append(
        "重估增值 %.2f 亿元按 %.0f%% 计提递延税负债 %.2f 亿元；"
        "账面已按公允价值计量的金融资产不重复上调、不重复计税。"
        % (base_uplift / 1e8, tax * 100, min_tax / 1e8)
    )
    result["notes"].append(
        "负债按公允价值近似（短期账面、长期有息负债缺折现数据时保留账面）；"
        "少数股东权益按账面扣减；这两项未重估，口径上偏保守。"
    )
    result["notes"].append(
        "市值口径：下限/中枢/上限对应市值 = 各档每股价值 × 总股本；"
        "市值溢价 = 当前总市值 − 中枢对应市值，溢价率 = 当前总市值 / 中枢对应市值 − 1，"
        "与每股溢价率一致（港股现价与市值均先折算为财报币种）。"
    )
    result["notes"].append(
        "Adjusted NAV 是公允价值口径的资产下限，不反映品牌/渠道/盈利能力与成长；"
        "高 ROE 轻资产公司市价显著高于此值属正常。区间仅反映代理系数敏感性，不是概率区间。"
    )
    return result
