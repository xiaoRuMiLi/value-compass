"""资产法计入系数：LLM 只出折价参数，代码拿它去算每股资产价值。

输入是各公司资产科目的账面金额（代码取数）与财报原文资产构成摘录；
输出是 0.30~1.00 的计入系数与逐项理由。结果按资产指纹缓存，
模型不可用时回退配置默认值，并在 source 中如实标注。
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
from fundamental.services.narrative._asset_quality import asset_quality_digest
from fundamental.utils.prompts import load_prompt
from fundamental.utils.symbols import parse_symbol

from ._common import _build_prompt, _max_tokens, _now, _read_cache, _write_cache

logger = logging.getLogger(__name__)

_KEYS = ("listed_equity", "associates_jv", "inventory", "fixed_assets", "other_assets")
_FALLBACK = {
    "listed_equity": 0.85,
    "associates_jv": 0.65,
    "inventory": 0.70,
    "fixed_assets": 0.70,
    "other_assets": 0.45,
}
_CODE_SOURCE = "代码默认（LLM 不可用）"


def _setting(key: str, default: float) -> float:
    try:
        return float(load_settings().get(f"valuation.asset_value.{key}", default))
    except (TypeError, ValueError):
        return default


def _bounds(key: str) -> tuple[float, float]:
    low = _setting(f"{key}_min", 0.30)
    high = _setting(f"{key}_max", 1.00)
    if low > high:
        low, high = high, low
    return low, high


def _default(key: str) -> float:
    low, high = _bounds(key)
    return max(low, min(high, _setting(key, _FALLBACK[key])))


def _fingerprint(items: dict[str, Any]) -> str:
    payload = json.dumps(
        {"schema": 1, "items": items}, ensure_ascii=False, sort_keys=True, default=str
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _cache_path(items: dict[str, Any]) -> Path:
    from fundamental.utils.paths import cache_dir

    directory = cache_dir() / "narrative"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"asset_value_discounts_{_fingerprint(items)}.json"


def _evidence(symbol: str) -> list[dict[str, str]]:
    try:
        code, market = parse_symbol(symbol)
        digest = asset_quality_digest(
            f"{code}.{market.value}", max_chars=1200, max_snippets=4
        )
    except Exception:  # noqa: BLE001 - 原文证据缺失不应阻断定参
        return []
    return [
        {
            "category": str(row.get("category") or ""),
            "text": str(row.get("text") or "")[:400],
        }
        for row in digest[:4]
    ]


def _parse(data: Any, symbols: list[str]) -> dict[str, dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        entry = data["items"].get(symbol)
        if not isinstance(entry, dict) or not isinstance(entry.get("rates"), dict):
            continue
        rates: dict[str, float] = {}
        why: dict[str, str] = {}
        clamped: list[str] = []
        for key in _KEYS:
            block = entry["rates"].get(key)
            if not isinstance(block, dict):
                continue
            try:
                raw = float(block.get("rate"))
            except (TypeError, ValueError):
                continue
            low, high = _bounds(key)
            value = max(low, min(high, raw))
            if abs(value - raw) > 1e-6:
                clamped.append(f"{key}: {raw:.2f} → {value:.2f}")
            rates[key] = value
            why[key] = str(block.get("why") or "").strip()[:240]
        if len(rates) < len(_KEYS):
            continue
        result[symbol] = {
            "rates": rates,
            "why": why,
            "clamped": clamped,
            "summary": str(entry.get("summary") or "").strip()[:400],
            "source": "LLM 按资产质地给定",
        }
    return result


def _fallback(symbols: list[str]) -> dict[str, dict[str, Any]]:
    return {
        symbol: {
            "rates": {key: _default(key) for key in _KEYS},
            "why": {},
            "clamped": [],
            "summary": "模型不可用，按配置保守默认值计入；未提供逐项理由。",
            "source": _CODE_SOURCE,
        }
        for symbol in symbols
    }


def estimate_asset_discounts(
    items: dict[str, Any], refresh: bool = False
) -> dict[str, dict[str, Any]]:
    """返回 {symbol: {rates, why, clamped, summary, source}}。

    ``items`` 形如 {symbol: {name, period, assets_yi}}；函数内部补财报原文摘录。
    refresh=True 忽略缓存重新调用模型。
    """

    symbols = sorted(str(s) for s in (items or {}))
    if not symbols:
        return {}
    fallback = _fallback(symbols)
    facts = {
        "instruction": "金额为亿元；只输出每个 symbol 的计入系数与逐项理由，系数 1.0=不打折。",
        "items": {
            symbol: {
                "name": (items[symbol] or {}).get("name"),
                "period": (items[symbol] or {}).get("period"),
                "assets_yi": (items[symbol] or {}).get("assets_yi") or {},
                "asset_evidence": _evidence(symbol),
            }
            for symbol in symbols
        },
    }

    path = _cache_path(facts["items"])
    if not refresh:
        cached = _read_cache(path, ttl_days=float(load_settings().get("narrative.cache_ttl_days", 10)))
        if cached and isinstance(cached.get("rates"), dict):
            parsed = _parse({"items": cached["rates"]}, symbols)
            if parsed:
                return {**fallback, **parsed}

    result: dict[str, dict[str, Any]] = {}
    if has_live_llm():
        messages = [
            ChatMessage("system", load_prompt("asset_value_discounts")),
            ChatMessage("user", _build_prompt(facts)),
        ]
        for attempt in range(1, 4):
            try:
                data = chat_json(messages, max_tokens=_max_tokens("asset_value_discounts", 1600))
                result = _parse(data, symbols)
                if result:
                    break
                logger.warning("资产法计入系数 LLM 第 %d 次返回结构不符合预期", attempt)
            except Exception as exc:  # noqa: BLE001 - 模型不可用时回退代码默认
                logger.warning("资产法计入系数 LLM 第 %d 次调用失败：%s", attempt, exc)
    if not result:
        return fallback

    _write_cache(
        path,
        {
            "generated_at": _now(),
            "symbols": symbols,
            "rates": {
                symbol: {"rates": entry["rates"], "why": entry["why"], "summary": entry["summary"]}
                for symbol, entry in result.items()
            },
        },
    )
    return {**fallback, **result}
