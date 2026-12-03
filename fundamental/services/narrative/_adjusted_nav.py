"""Adjusted NAV 代理重估系数：LLM 只出两个代理参数，代码拿它去算钱。

输入是账面金额、毛利率、财报直接披露公允价值与原文摘录；
输出是存货变现系数（0~1）与固定资产重置系数（0.5~2.0），含逐项理由。
结果按事实指纹缓存，模型不可用时回退中性值（不重估），并在 source 中如实标注。
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from fundamental.config import load_settings
from fundamental.models import ChatMessage
from fundamental.services.llm import chat_json, has_live_llm
from fundamental.utils.prompts import load_prompt

from ._common import _build_prompt, _max_tokens, _now, _read_cache, _write_cache

logger = logging.getLogger(__name__)

_KEYS = ("inventory_realization", "fixed_replacement")
_NEUTRAL = {"inventory_realization": 0.0, "fixed_replacement": 1.0}
_BOUNDS = {"inventory_realization": (0.0, 1.0), "fixed_replacement": (0.5, 2.0)}
_CODE_SOURCE = "代码默认（LLM 不可用，不重估）"


def _setting(key: str, default: float) -> float:
    try:
        return float(load_settings().get(f"valuation.adjusted_nav.{key}", default))
    except (TypeError, ValueError):
        return default


def _fingerprint(items: dict[str, Any]) -> str:
    payload = json.dumps(
        {"schema": 1, "items": items}, ensure_ascii=False, sort_keys=True, default=str
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _cache_path(items: dict[str, Any]) -> Path:
    from fundamental.utils.paths import cache_dir

    directory = cache_dir() / "narrative"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"adjusted_nav_factors_{_fingerprint(items)}.json"


def _parse(data: Any, symbols: list[str]) -> dict[str, dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        entry = data["items"].get(symbol)
        if not isinstance(entry, dict) or not isinstance(entry.get("factors"), dict):
            continue
        factors: dict[str, float] = {}
        why: dict[str, str] = {}
        clamped: list[str] = []
        for key in _KEYS:
            raw = entry["factors"].get(key)
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            low, high = _BOUNDS[key]
            bounded = max(low, min(high, value))
            if abs(bounded - value) > 1e-6:
                clamped.append(f"{key}: {value:.2f} → {bounded:.2f}")
            factors[key] = bounded
            why[key] = str((entry.get("why") or {}).get(key) or "").strip()[:240]
        if len(factors) < len(_KEYS):
            continue
        result[symbol] = {
            "factors": factors,
            "why": why,
            "clamped": clamped,
            "summary": str(entry.get("summary") or "").strip()[:400],
            "source": "LLM 按财报证据给定代理系数",
        }
    return result


def _fallback(symbols: list[str]) -> dict[str, dict[str, Any]]:
    return {
        symbol: {
            "factors": dict(_NEUTRAL),
            "why": {},
            "clamped": [],
            "summary": "模型不可用，按中性值处理：存货不重估、固定资产按账面计入。",
            "source": _CODE_SOURCE,
        }
        for symbol in symbols
    }


def estimate_revaluation_factors(
    items: dict[str, Any], refresh: bool = False
) -> dict[str, dict[str, Any]]:
    """返回 {symbol: {factors, why, clamped, summary, source}}。

    ``items`` 形如 {symbol: {name, period, book_yi, gross_margin,
    reported_fair_value_yi, proxy_evidence}}。refresh=True 忽略缓存重调模型。
    """

    symbols = sorted(str(s) for s in (items or {}))
    if not symbols:
        return {}
    fallback = _fallback(symbols)
    facts = {
        "instruction": "只输出两个代理重估系数与逐项理由；A 级披露公允价值由代码直接采用，不要重复反映。",
        "items": {
            symbol: {
                "name": (items[symbol] or {}).get("name"),
                "period": (items[symbol] or {}).get("period"),
                "book_yi": (items[symbol] or {}).get("book_yi") or {},
                "gross_margin": (items[symbol] or {}).get("gross_margin"),
                "gross_margin_period": (items[symbol] or {}).get("gross_margin_period"),
                "reported_fair_value_yi": (items[symbol] or {}).get("reported_fair_value_yi") or {},
                "proxy_evidence": (items[symbol] or {}).get("proxy_evidence") or [],
            }
            for symbol in symbols
        },
    }

    path = _cache_path(facts["items"])
    if not refresh:
        cached = _read_cache(path, ttl_days=float(load_settings().get("narrative.cache_ttl_days", 10)))
        if cached and isinstance(cached.get("factors"), dict):
            parsed = _parse({"items": cached["factors"]}, symbols)
            if parsed:
                return {**fallback, **parsed}

    result: dict[str, dict[str, Any]] = {}
    if has_live_llm():
        messages = [
            ChatMessage("system", load_prompt("adjusted_nav_factors")),
            ChatMessage("user", _build_prompt(facts)),
        ]
        for attempt in range(1, 4):
            try:
                data = chat_json(messages, max_tokens=_max_tokens("adjusted_nav_factors", 1600))
                result = _parse(data, symbols)
                if result:
                    break
                logger.warning("Adjusted NAV 代理系数 LLM 第 %d 次返回结构不符合预期", attempt)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Adjusted NAV 代理系数 LLM 第 %d 次调用失败：%s", attempt, exc)
    if not result:
        return fallback

    _write_cache(
        path,
        {
            "generated_at": _now(),
            "symbols": symbols,
            "factors": {
                symbol: {
                    "factors": entry["factors"],
                    "why": entry["why"],
                    "summary": entry["summary"],
                }
                for symbol, entry in result.items()
            },
        },
    )
    return {**fallback, **result}
