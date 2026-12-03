"""格雷厄姆式资产法：调整后净资产 → 每股价值。

纯计算层：不取数、不调 LLM、不写数据库。输入是代码取好的资产科目金额与
LLM 给出的「计入系数」，输出归母调整后净资产、每股价值区间与相对现价的溢价。

口径（与国际惯例的关系）：
    这是 **调整后净资产价值（Adjusted NAV）** / 烟蒂式资产下限，
    不是 Damodaran / CFA 意义上的 DCF 内在价值；它不给未来成长付钱。

公式：
    其他资产 = 总资产 −（现金 + 上市股权/公允价值金融资产 + 联营合营 + 存货 + 固定资产）
    调整后总资产 = Σ(各类资产账面 × 计入系数)
    归母调整后净资产 = 调整后总资产 − 总负债 − 少数股东权益
    每股价值 = 归母调整后净资产 / 总股本

关键约定：
* 计入系数 1.0 = 不打折，0.8 = 八折；现金固定 1.0，不在 LLM 定参范围。
* 具体资产科目缺失时不写假 0：该科目并入「其他资产」残差，按更重的折扣计入，
  并在 missing 中显式列出。
* 总资产是官方锚点：残差使折前账面合计恒等于总资产，避免漏项导致价值虚低或虚高。
* 负债与少数股东权益按账面刚性扣减，不打折。
* 归母净资产 ≤ 0 时不输出每股价值（不写 0、不硬算溢价）。
"""

from __future__ import annotations

from typing import Any, Mapping

# 计入系数：1.0 = 全额计入，0.8 = 八折。现金固定不折。
DEFAULT_RETENTION: dict[str, float] = {
    "cash": 1.0,
    "listed_equity": 0.85,
    "associates_jv": 0.65,
    "inventory": 0.70,
    "fixed_assets": 0.70,
    "other_assets": 0.45,
}

BUCKET_LABELS: dict[str, str] = {
    "cash": "现金及等价物",
    "listed_equity": "上市股权 / 公允价值金融资产",
    "associates_jv": "联营 / 合营公司权益",
    "inventory": "存货",
    "fixed_assets": "固定资产 / 投资物业",
    "other_assets": "其他资产（残差）",
}

# 直接指定的资产桶；other_assets 由官方总资产倒挤，不接受外部覆盖。
_DIRECT_BUCKETS = ("cash", "listed_equity", "associates_jv", "inventory", "fixed_assets")
_SCENARIO_NAMES = {
    "low": "保守",
    "base": "基准",
    "high": "乐观",
}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _clamp_rate(value: Any, default: float, key: str) -> float:
    if key == "cash":
        return 1.0
    number = _num(value)
    if number is None:
        return default
    return max(0.0, min(1.0, number))


def evaluate_graham_asset(
    *,
    assets: Mapping[str, Any],
    total_assets: Any,
    total_liabilities: Any,
    minority_equity: Any = None,
    shares: Any = None,
    price: Any = None,
    retention: Mapping[str, Any] | None = None,
    scenario_band: float = 0.10,
    report_period: str | None = None,
    currency: str | None = None,
) -> dict[str, Any]:
    """按资产法计算归母调整后净资产与每股价值。

    ``assets`` 接受键：cash / listed_equity / associates_jv / inventory / fixed_assets，
    值为元；缺失的键视为未取到，并入 other_assets 残差。
    ``retention`` 是各桶计入系数（1.0 不打折），缺失用 DEFAULT_RETENTION。
    ``scenario_band`` 是保守/乐观档相对基准系数的绝对偏移（百分点，默认 0.10）。
    """

    asset_total = _num(total_assets)
    liabilities = _num(total_liabilities)
    share_count = _num(shares)
    current_price = _num(price)

    missing: list[str] = []
    if asset_total is None:
        missing.append("总资产")
    if liabilities is None:
        missing.append("总负债")
    if share_count is None or share_count <= 0:
        missing.append("总股本")
    if minority_equity is None:
        missing.append("少数股东权益（按 0 处理，可能高估归母价值）")

    result: dict[str, Any] = {
        "available": False,
        "reason": None,
        "missing": missing,
        "report_period": report_period,
        "currency": currency,
        "buckets": [],
        "anchor": {},
        "bridge": {},
        "per_share": {},
        "premium": {},
        "scenarios": {},
        "notes": [],
    }
    if asset_total is None or liabilities is None or share_count is None or share_count <= 0:
        result["reason"] = "总资产 / 总负债 / 总股本缺失，无法计算每股资产价值"
        return result

    supplied: dict[str, float] = {}
    for key in _DIRECT_BUCKETS:
        value = _num((assets or {}).get(key))
        if value is None:
            missing.append(BUCKET_LABELS[key] + "（科目缺失，并入其他资产残差）")
            continue
        supplied[key] = max(0.0, value)

    known_sum = sum(supplied.values())
    residual = asset_total - known_sum
    residual_negative = residual < -1.0  # 1 元容差，避免浮点尾差误报
    if residual_negative:
        result["notes"].append(
            "已取到的资产明细合计 %.2f 亿元超过官方总资产 %.2f 亿元，"
            "残差为负；已按 0 计入其他资产，请核对科目是否重复或口径不一致。"
            % (known_sum / 1e8, asset_total / 1e8)
        )
    residual = max(0.0, residual)

    rates = {
        key: _clamp_rate((retention or {}).get(key), DEFAULT_RETENTION[key], key)
        for key in DEFAULT_RETENTION
    }
    band = max(0.0, min(0.5, _num(scenario_band) if _num(scenario_band) is not None else 0.10))

    def _scenario_rates(delta: float) -> dict[str, float]:
        return {
            key: (1.0 if key == "cash" else max(0.0, min(1.0, rate + delta)))
            for key, rate in rates.items()
        }

    # 缺失科目本身贡献 0，其金额已被残差吸收；missing 中显式披露，不是写假 0。
    book = {key: supplied.get(key, 0.0) for key in _DIRECT_BUCKETS}
    book["other_assets"] = residual
    scenario_values: dict[str, dict[str, Any]] = {}
    for name, delta in (("low", -band), ("base", 0.0), ("high", band)):
        srates = _scenario_rates(delta)
        adjusted_total = sum(book[key] * srates[key] for key in DEFAULT_RETENTION)
        equity_value = adjusted_total - liabilities - (_num(minority_equity) or 0.0)
        per_share = equity_value / share_count if equity_value > 0 else None
        premium = (
            current_price / per_share - 1.0
            if current_price is not None and current_price > 0 and per_share
            else None
        )
        scenario_values[name] = {
            "label": _SCENARIO_NAMES[name],
            "rates": srates,
            "adjusted_total": adjusted_total,
            "equity_value": equity_value,
            "per_share": per_share,
            "premium": premium,
        }

    base = scenario_values["base"]
    result.update({
        "available": True,
        "buckets": [
            {
                "key": key,
                "label": BUCKET_LABELS[key],
                "book": book[key],
                "retention": rates[key],
                "adjusted": book[key] * rates[key],
                "source": "残差倒挤（官方总资产 − 已取明细）" if key == "other_assets"
                          else ("现金不打折" if key == "cash" else "LLM / 默认计入系数"),
            }
            for key in DEFAULT_RETENTION
        ],
        "anchor": {
            "total_assets": asset_total,
            "known_assets": known_sum,
            "residual": residual,
            "residual_negative": residual_negative,
            "check": "折前账面合计恒等于官方总资产（残差倒挤）",
        },
        "bridge": {
            "adjusted_total": base["adjusted_total"],
            "total_liabilities": liabilities,
            "minority_equity": _num(minority_equity) or 0.0,
            "attributable_equity": base["equity_value"],
        },
        "per_share": {
            "low": scenario_values["low"]["per_share"],
            "base": base["per_share"],
            "high": scenario_values["high"]["per_share"],
        },
        "premium": {
            "price": current_price,
            "low": scenario_values["low"]["premium"],
            "base": base["premium"],
            "high": scenario_values["high"]["premium"],
        },
        "scenarios": scenario_values,
    })
    if base["per_share"] is None:
        result["reason"] = "归母调整后净资产 ≤ 0，每股价值无意义，留空不写 0"
    result["notes"].append(
        "计入系数 1.0 表示按账面全额计入、0.8 表示按八折计入；现金固定全额，"
        "负债与少数股东权益按账面刚性扣减。"
    )
    result["notes"].append(
        "保守/乐观档把每类资产计入系数上下浮动 %.0f 个百分点，现金仍不打折；"
        "区间只反映折价假设敏感性，不是概率区间。" % (band * 100)
    )
    return result
