"""经营必需现金留存比例：LLM 只出参数，代码拿它去算钱。

输入是历年现金/营收序列（代码取数），输出是 0.01~1.00 的比例与理由。
结果与历史数据指纹绑定缓存；模型不可用时回退历史最低比率。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from fundamental.models import ChatMessage
from fundamental.services.llm import chat_json, has_live_llm
from fundamental.utils.prompts import load_prompt

from ._common import _build_prompt, _max_tokens, _now, _read_cache, _write_cache

_FALLBACK_RATIO = 0.10
_CODE_SOURCE = "代码规则：历史最低现金收入比"


def _fingerprint(histories: dict[str, Any]) -> str:
    payload = json.dumps({"schema": 2, "items": histories}, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _cache_path(histories: dict[str, Any]) -> Path:
    from fundamental.utils.paths import cache_dir

    directory = cache_dir() / "narrative"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"cash_retention_{_fingerprint(histories)}.json"


def _history_yi(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """元 → 亿元，保留 1 位；比例保留 2 位百分数，方便模型读懂。"""

    result: list[dict[str, Any]] = []
    for point in points:
        try:
            cash = round(float(point["cash"]) / 1e8, 1)
            revenue = round(float(point["revenue"]) / 1e8, 1)
            ratio = round(float(point["ratio"]) * 100, 2)
        except (KeyError, TypeError, ValueError):
            continue
        result.append({"year": point.get("year"), "cash_yi": cash, "revenue_yi": revenue, "cash_to_revenue_pct": ratio})
    return result


def _parse(data: Any, symbols: list[str]) -> dict[str, dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        entry = data["items"].get(symbol)
        if not isinstance(entry, dict):
            continue
        try:
            ratio = float(entry.get("ratio"))
        except (TypeError, ValueError):
            continue
        if 0.01 <= ratio <= 1.0:
            result[symbol] = {
                "ratio": ratio,
                "reason": str(entry.get("reason") or "").strip(),
                "source": "LLM 根据历史现金/营收估计",
            }
    return result


def estimate_cash_retention(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """返回 {symbol: {ratio, reason, source}}；缺失或失败时用代码规则。"""

    items = payload.get("items") or {}
    histories: dict[str, Any] = {}
    fallback: dict[str, dict[str, Any]] = {}
    for symbol, item in items.items():
        points = (item.get("cash_history") or [])
        history = _history_yi(points)
        if history:
            histories[symbol] = history
        operating = item.get("operating_cash") or {}
        ratio = operating.get("ratio")
        fallback[symbol] = {
            "ratio": float(ratio) if isinstance(ratio, (int, float)) else _FALLBACK_RATIO,
            "reason": "历史数据不足或模型不可用，回退代码规则。",
            "source": _CODE_SOURCE if ratio is not None else "代码默认：10%",
        }
    if not histories:
        return fallback

    path = _cache_path(histories)
    cached = _read_cache(path, ttl_days=30)
    if cached and isinstance(cached.get("ratios"), dict):
        return {**fallback, **cached["ratios"]}

    def stats(history: list[dict[str, Any]]) -> dict[str, Any]:
        values = sorted(point["cash_to_revenue_pct"] for point in history)
        count = len(values)
        median = (
            values[count // 2]
            if count % 2 == 1
            else (values[count // 2 - 1] + values[count // 2]) / 2.0
        )
        return {
            "min_pct": values[0],
            "median_pct": round(median, 2),
            "max_pct": values[-1],
            "latest_pct": history[-1]["cash_to_revenue_pct"],
        }

    facts = {
        "instruction": "以下金额为亿元，比例是百分数；只输出每个 symbol 的留存比例（小数，0.01~1.00）与理由。",
        "symbols": list(histories),
        "items": {
            symbol: {
                "name": (items.get(symbol) or {}).get("name"),
                "history": history,
                "stats": stats(history),
                "latest_cash_yi": history[-1]["cash_yi"],
                "latest_revenue_yi": history[-1]["revenue_yi"],
            }
            for symbol, history in histories.items()
        },
    }
    result: dict[str, dict[str, Any]] = {}
    if has_live_llm():
        import logging

        logger = logging.getLogger(__name__)
        messages = [
            ChatMessage("system", load_prompt("cash_retention")),
            ChatMessage("user", _build_prompt(facts)),
        ]
        for attempt in range(1, 4):
            try:
                data = chat_json(messages, max_tokens=_max_tokens("cash_retention", 1200))
                parsed = _parse(data, list(histories))
                if parsed:
                    result = parsed
                    break
                logger.warning("现金留存比例 LLM 第 %d 次返回结构不符合预期", attempt)
            except Exception as exc:
                logger.warning("现金留存比例 LLM 第 %d 次调用失败：%s", attempt, exc)
    if not result:
        result = {symbol: fallback[symbol] for symbol in histories}

    combined = {**fallback, **result}
    _write_cache(path, {"generated_at": _now(), "symbols": sorted(histories), "ratios": result})
    return combined
