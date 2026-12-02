"""同业对比结论：事实构建、LLM 增强与本地缓存。

严格遵守「LLM 出解释、代码出数字」：输入给 LLM 的 JSON 里所有指标已由
services.peer_comparison / analysis.peer_comparison 算好，LLM 只写文字判断。
缓存按标的集合 + 主估值口径的指纹命名，任一变化都会失效重算。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from fundamental.models import ChatMessage
from fundamental.services.llm import chat_json, has_live_llm
from fundamental.services.peer_comparison import build_peer_comparison
from fundamental.utils.prompts import load_prompt

from ._common import _build_prompt, _max_tokens, _now, _read_cache, _write_cache, forbidden_refs


def _fingerprint(symbols: list[str], primary_method: str) -> str:
    payload = json.dumps(
        {"schema": 3, "symbols": sorted(symbols), "primary_method": primary_method},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _cache_path(symbols: list[str], primary_method: str) -> Path:
    from fundamental.utils.paths import cache_dir

    directory = cache_dir() / "narrative"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"peer_comparison_{_fingerprint(symbols, primary_method)}.json"


def _compact_number(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 4)
    return value


def _build_facts(payload: dict[str, Any]) -> dict[str, Any]:
    """把对比 payload 压成 LLM 可读的事实，全部为已算好的数字。"""

    symbols = payload.get("symbols") or []
    meta = payload.get("meta") or {}
    forbidden = forbidden_refs(payload.get("known_names") or {}, symbols)
    facts: dict[str, Any] = {
        "instruction": (
            "以下数字均由代码算好，直接引用，禁止自行计算或换算。"
            "只允许提及 symbols 里的公司，禁止提及 forbidden_refs 中的任何其他公司。"
        ),
        "symbols": symbols,
        "forbidden_refs": forbidden,
        "companies": {
            symbol: {
                "name": meta.get(symbol, {}).get("name"),
                "industry": meta.get(symbol, {}).get("industry"),
                "composite_score": meta.get(symbol, {}).get("score"),
                "rating": meta.get(symbol, {}).get("rating"),
                "moat": meta.get(symbol, {}).get("moat"),
                "moat_evidence": meta.get(symbol, {}).get("moat_evidence") or [],
                "cycle": meta.get(symbol, {}).get("cycle"),
            }
            for symbol in symbols
        },
        "years": payload.get("years") or [],
        "metrics": {},
        "summary": {},
        "premium": {},
        "valuation_method": payload.get("primary_method"),
        "notes": payload.get("notes") or [],
        "data_gaps_hint": [],
    }

    for metric, panel in (payload.get("metrics") or {}).items():
        facts["metrics"][metric] = {
            "values": {
                symbol: [_compact_number(v) for v in seq]
                for symbol, seq in (panel.get("values") or {}).items()
            },
            "growth": {
                symbol: [_compact_number(v) for v in seq]
                for symbol, seq in (panel.get("growth") or {}).items()
            },
        }
        facts["summary"][metric] = {
            symbol: {k: _compact_number(v) for k, v in item.items()}
            for symbol, item in (payload.get("summary", {}).get(metric) or {}).items()
        }

    for symbol, item in (payload.get("premium") or {}).items():
        facts["premium"][symbol] = {
            "price": _compact_number(item.get("price")),
            "method": item.get("method"),
            "fair_value_low": _compact_number(item.get("fair_value_low")),
            "fair_value_high": _compact_number(item.get("fair_value_high")),
            "fair_value_mid": _compact_number(item.get("fair_value_mid")),
            "premium": _compact_number(item.get("premium")),
            "methods": {
                method: {k: _compact_number(v) for k, v in values.items()}
                for method, values in (item.get("methods") or {}).items()
            },
        }
        if item.get("fair_value_mid") is None:
            facts["data_gaps_hint"].append(f"{symbol}：内在价值数据缺失，无法判断溢价。")

    # 代码按 moat 评级（宽>中>窄）给出顺序，LLM 的护城河维度必须与此一致。
    moat_rank = {"宽": 3, "中": 2, "窄": 1}
    facts["moat_ranking"] = sorted(
        symbols,
        key=lambda s: moat_rank.get(str((meta.get(s) or {}).get("moat") or ""), 0),
        reverse=True,
    )
    facts["data_gaps_hint"].append(
        "本次数据未提供分产品/分业务结构，差异化维度只能基于盈利能力与估值间接判断。"
    )
    return facts


def _has_forbidden(text: Any, refs: list[str]) -> bool:
    flat = str(text or "").replace(" ", "")
    return any(ref and ref.replace(" ", "") in flat for ref in refs)


def _parse_result(data: Any, facts: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if not isinstance(data, dict) or not data.get("one_liner"):
        return None
    winner = data.get("winner") or {}
    if not isinstance(winner, dict) or not winner.get("symbol"):
        return None
    if facts:
        symbols = set(facts.get("symbols") or [])
        refs = [str(x) for x in (facts.get("forbidden_refs") or [])]
        if str(winner.get("symbol")) not in symbols:
            return None
        texts = [data.get("one_liner"), winner.get("reason"), (data.get("valuation_view") or {}).get("comment")]
        for item in (data.get("dimensions") or []):
            if not isinstance(item, dict):
                continue
            if str(item.get("best") or "") not in symbols:
                return None
            texts.extend([item.get("comment"), str(item.get("dimension"))])
        for item in (data.get("risks") or []):
            if isinstance(item, dict):
                texts.extend([item.get("point"), item.get("evidence")])
        if any(_has_forbidden(text, refs) for text in texts):
            return None
    dimensions = data.get("dimensions") or []
    if not isinstance(dimensions, list):
        dimensions = []
    risks = data.get("risks") or []
    if not isinstance(risks, list):
        risks = []
    result: dict[str, Any] = {
        "one_liner": str(data.get("one_liner") or ""),
        "winner": {
            "symbol": str(winner.get("symbol") or ""),
            "name": str(winner.get("name") or ""),
            "reason": str(winner.get("reason") or ""),
            "evidence": [str(x) for x in (winner.get("evidence") or []) if x],
        },
        "dimensions": [
            {
                "dimension": str(item.get("dimension") or ""),
                "best": str(item.get("best") or ""),
                "comment": str(item.get("comment") or ""),
                "evidence": [str(x) for x in (item.get("evidence") or []) if x],
            }
            for item in dimensions
            if isinstance(item, dict)
        ],
        "valuation_view": {
            "comment": str((data.get("valuation_view") or {}).get("comment") or ""),
            "evidence": [
                str(x) for x in ((data.get("valuation_view") or {}).get("evidence") or []) if x
            ],
        },
        "risks": [
            {
                "point": str(item.get("point") or ""),
                "evidence": str(item.get("evidence") or ""),
            }
            for item in risks
            if isinstance(item, dict)
        ],
        "data_gaps": [str(x) for x in (data.get("data_gaps") or []) if x],
    }
    # 护城河是代码按毛利率稳定性 + ROE 评级算出的结论，LLM 不得改写领先者。
    if facts and result["dimensions"]:
        ranking = facts.get("moat_ranking") or []
        if ranking:
            companies = facts.get("companies") or {}
            ratings = "，".join(
                f"{(companies.get(s) or {}).get('name') or s} moat="
                f"{(companies.get(s) or {}).get('moat') or '未知'}"
                for s in ranking
            )
            for item in result["dimensions"]:
                if "护城河" not in str(item.get("dimension") or ""):
                    continue
                item["best"] = ranking[0]
                item["comment"] = (
                    "以代码判定为准：" + (item.get("comment") or "")
                    + f"（代码评级：{ratings}）"
                )
    return result


def _fallback(facts: dict[str, Any]) -> dict[str, Any]:
    """LLM 不可用时的确定性降级：只用代码算出的数字，不做定性判断。"""

    symbols = facts.get("symbols") or []
    highest = None
    for symbol in symbols:
        score = (facts.get("companies") or {}).get(symbol, {}).get("composite_score")
        if score is None:
            continue
        if highest is None or score > highest[1]:
            highest = (symbol, score)
    winner_symbol = highest[0] if highest else (symbols[0] if symbols else "")
    meta = facts.get("companies") or {}
    ranking = facts.get("moat_ranking") or []
    rating_text = "；".join(
        f"{(meta.get(s) or {}).get('name') or s} moat={(meta.get(s) or {}).get('moat') or '未知'}"
        for s in ranking
    )
    moat_dimensions: list[dict[str, Any]] = []
    if ranking:
        moat_dimensions.append({
            "dimension": "护城河",
            "best": ranking[0],
            "comment": "LLM 未生成解读；代码按毛利率稳定性与 ROE 评级：" + rating_text
                       + "。综合评分不改变护城河评级。",
            "evidence": [f"companies.{s}.moat / moat_evidence" for s in ranking],
        })
    gaps = list(facts.get("data_gaps_hint") or [])
    gaps.append("LLM 未启用或调用失败，本次只返回代码计算的对比数据，不生成定性结论。")
    one_liner = "模型未生成定性结论；代码评级：" + rating_text + "。"
    if winner_symbol:
        one_liner += f"综合评分临时领先：{(meta.get(winner_symbol) or {}).get('name') or winner_symbol}。"
    return {
        "one_liner": one_liner,
        "winner": {
            "symbol": winner_symbol,
            "name": (meta.get(winner_symbol) or {}).get("name") or winner_symbol,
            "reason": "按综合评分（代码计算）临时排序，未做经营逻辑与护城河的定性解读；护城河以代码评级为准。",
            "evidence": ["composite_score 来自 analysis.score", "moat 来自 analysis.moat"],
        },
        "dimensions": moat_dimensions,
        "valuation_view": {"comment": "估值溢价见对比数据区，LLM 解读暂不可用。", "evidence": []},
        "risks": [],
        "data_gaps": gaps,
    }


def generate_peer_comparison(
    symbols: list[str],
    primary_method: str = "relative",
    refresh: bool = False,
) -> dict[str, Any]:
    """生成同业对比结论；先读缓存，LLM 失败时降级为确定性结果。"""

    unique = list(dict.fromkeys(s.strip() for s in symbols if s and s.strip()))
    path = _cache_path(unique, primary_method)
    cached = _read_cache(path, ttl_days=30)
    if cached and not refresh:
        return {"available": True, "from_cache": True, **cached}

    payload = build_peer_comparison(unique, primary_method=primary_method)
    if not payload.get("available"):
        return {"available": False, "from_cache": False, "error": payload.get("error")}
    facts = _build_facts(payload)

    result: dict[str, Any] | None = None
    if has_live_llm():
        import logging
        logger = logging.getLogger(__name__)
        messages = [
            ChatMessage("system", load_prompt("peer_comparison")),
            ChatMessage("user", _build_prompt(facts)),
        ]
        # 同一事实契约下模型偶发返回非法 JSON（已知现象），有限重试而非直接降级。
        for attempt in range(1, 4):
            try:
                data = chat_json(messages, max_tokens=_max_tokens("peer_comparison", 4096))
                result = _parse_result(data, facts)
                if result is not None:
                    break
                logger.warning(
                    "同业对比 LLM 第 %d 次返回结构不符合预期（keys=%s），重试",
                    attempt,
                    list(data.keys()) if isinstance(data, dict) else type(data).__name__,
                )
            except Exception as exc:
                logger.warning("同业对比 LLM 第 %d 次调用失败：%s，重试", attempt, exc)
            result = None
        if result is None:
            logger.warning("同业对比 LLM 三次均失败，降级为代码计算结果")

    fallback_used = result is None
    if fallback_used:
        result = _fallback(facts)

    body = {
        "generated_at": _now(),
        "symbols": unique,
        "primary_method": primary_method,
        "fallback": fallback_used,
        "verdict": result,
    }
    _write_cache(path, body)
    return {"available": True, "from_cache": False, **body}
