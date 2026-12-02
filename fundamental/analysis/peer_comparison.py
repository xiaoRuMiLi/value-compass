"""同业对比纯计算：多标的按报告期对齐的序列、增速与估值溢价。

只消费调用方传入的纯 dict，不读文件 / DB / 配置，不调用 LLM。
所有数字由本模块算出；定性判断交给 narrative 层的 LLM，且只能引用这里算出的值。

对齐口径：
- 年度序列取 FY 报告期，按报告年份对齐；跨公司缺失年份留 None，不插值、不编造。
- 增速 = (本期 / 上期 - 1)，上期缺失或 <= 0 时留 None。
- 估值溢价 = 现价 / 内在价值中枢 - 1；为正是溢价（买贵了），为负是安全边际。
  中枢默认取 relative 的 (low+high)/2；其余方法作参考区间一并给出。
"""

from __future__ import annotations

from typing import Any


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def align_yearly(
    series_by_symbol: dict[str, dict[str, float | None]],
) -> dict[str, Any]:
    """把 {symbol: {year: value}} 对齐成 {years, series:{symbol: [..]}}。

    年份取所有标的的并集；单标的缺失年份为 None，前端负责断线而不是补零。
    """

    years = sorted(
        {str(year) for series in series_by_symbol.values() for year in series},
        key=lambda item: int(item) if item.isdigit() else 9999,
    )
    series: dict[str, list[float | None]] = {}
    for symbol, points in series_by_symbol.items():
        normalized = {str(year): _as_float(value) for year, value in points.items()}
        series[symbol] = [normalized.get(year) for year in years]
    return {"years": years, "series": series}


def growth_rates(values: list[float | None]) -> list[float | None]:
    """逐期同比：上期缺失或 <= 0 时留 None，避免负基数产生误导性增速。"""

    result: list[float | None] = []
    for idx, value in enumerate(values):
        if idx == 0:
            result.append(None)
            continue
        previous = values[idx - 1]
        if value is None or previous is None or previous <= 0:
            result.append(None)
            continue
        result.append(value / previous - 1.0)
    return result


def build_metric_panel(
    metric_by_symbol: dict[str, dict[str, dict[str, float | None]]],
    metrics: list[str],
) -> dict[str, Any]:
    """构建「指标 × 公司 × 年份」的对齐面板，并为流量指标附增速。

    metric_by_symbol: {symbol: {metric: {year: value}}}
    返回 {years, metrics: {metric: {values:{symbol:[..]}, growth:{symbol:[..]}}}}
    """

    years = sorted(
        {
            str(year)
            for per_symbol in metric_by_symbol.values()
            for per_metric in per_symbol.values()
            for year in per_metric
        },
        key=lambda item: int(item) if item.isdigit() else 9999,
    )
    panel: dict[str, Any] = {}
    for metric in metrics:
        values: dict[str, list[float | None]] = {}
        growth: dict[str, list[float | None]] = {}
        for symbol, per_metric in metric_by_symbol.items():
            points = per_metric.get(metric) or {}
            normalized = {str(year): _as_float(value) for year, value in points.items()}
            seq = [normalized.get(year) for year in years]
            values[symbol] = seq
            growth[symbol] = growth_rates(seq)
        panel[metric] = {"values": values, "growth": growth}
    return {"years": years, "metrics": panel}


def sample_series(
    dates: list[str],
    values: list[float | None],
    max_points: int = 240,
) -> dict[str, list[Any]]:
    """等距抽样长序列，控制前端数据量；None 保留为断点。"""

    size = len(dates)
    if size <= max_points:
        return {"dates": list(dates), "values": [ _as_float(v) for v in values ]}
    step = size / max_points
    picked = [min(size - 1, int(i * step)) for i in range(max_points)]
    if picked[-1] != size - 1:
        picked.append(size - 1)
    return {
        "dates": [dates[i] for i in picked],
        "values": [_as_float(values[i]) if i < len(values) else None for i in picked],
    }


def compute_premium(
    price: float | None,
    valuations: list[dict[str, Any]],
    primary_method: str = "relative",
) -> dict[str, Any]:
    """算单一标的的买入溢价 / 安全边际。

    valuations 每项含 method / fair_value_low / fair_value_high / margin_of_safety。
    中枢默认用 primary_method 的区间中点；缺失时回退到有区间的第一套方法。
    """

    price_f = _as_float(price)
    methods: dict[str, dict[str, Any]] = {}
    for item in valuations or []:
        if not isinstance(item, dict):
            continue
        method = str(item.get("method") or "")
        low = _as_float(item.get("fair_value_low"))
        high = _as_float(item.get("fair_value_high"))
        methods[method] = {
            "low": low,
            "high": high,
            "mid": (low + high) / 2 if low is not None and high is not None else None,
            "margin_of_safety": _as_float(item.get("margin_of_safety")),
        }

    primary = methods.get(primary_method) or next(
        (item for item in methods.values() if item["mid"] is not None), None
    )
    primary = primary or {}
    mid = primary.get("mid")
    premium = None
    if price_f and mid and mid > 0:
        premium = price_f / mid - 1.0

    return {
        "price": price_f,
        "method": primary_method if primary_method in methods else None,
        "fair_value_low": primary.get("low"),
        "fair_value_high": primary.get("high"),
        "fair_value_mid": mid,
        "premium": premium,
        "margin_of_safety": -premium if premium is not None else None,
        "methods": methods,
    }


def normalize_price(values: list[float | None], base: float = 100.0) -> list[float | None]:
    """股价归一化：首个有效值为基准，便于跨价格量级对比。"""

    first = next((v for v in values if v is not None and v > 0), None)
    if first is None:
        return [None] * len(values)
    return [base * v / first if v is not None else None for v in values]


def summarize(series: list[float | None]) -> dict[str, float | None]:
    """给一组序列算首末值、累计变化与 CAGR（按年数），供结论卡引用。"""

    valid = [(idx, v) for idx, v in enumerate(series) if v is not None]
    if not valid:
        return {"first": None, "last": None, "total_change": None, "cagr": None}
    first_idx, first = valid[0]
    last_idx, last = valid[-1]
    total = last / first - 1.0 if first > 0 else None
    periods = max(1, last_idx - first_idx)
    cagr = None
    if first > 0 and last > 0 and periods > 0:
        cagr = (last / first) ** (1.0 / periods) - 1.0
    return {
        "first": first,
        "last": last,
        "total_change": total,
        "cagr": cagr,
    }
