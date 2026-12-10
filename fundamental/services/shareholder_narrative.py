"""股东研究 LLM 叙述：融资额 / 累计回报 / 未来承诺 / 未来回报率情景。

模板化（prompts/shareholder_narrative.md），数据来自 shareholder_research 的确定性聚合，
缓存按数据指纹失效；无 LLM 或失败时返回明确 note，不阻断页面。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from fundamental.models import ChatMessage
from fundamental.services.llm import chat_json, has_live_llm
from fundamental.services.shareholder_research import build_shareholder_research
from fundamental.utils import paths
from fundamental.utils.prompts import load_prompt

_VERSION = 1
_MAX_TOKENS = 1400


def _cache_path(code: str) -> Path:
    d = paths.cache_dir() / "shareholder_narrative"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{code}.json"


def _fingerprint(d: dict[str, Any]) -> str:
    payload = {
        "raising": d.get("equity_raising"),
        "buyback": {k: v for k, v in (d.get("buyback") or {}).items() if k != "by_scheme"},
        "tsr": d.get("tsr"),
        "headline": d.get("headline"),
    }
    return hashlib.sha1(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:12]


def _num(v: Any) -> str:
    if v is None:
        return "不明"
    if isinstance(v, (int, float)):
        return f"{v:g}"
    return str(v)


def _context(d: dict[str, Any]) -> str:
    h = d.get("headline") or {}
    raise_ = d.get("equity_raising") or {}
    bb = d.get("buyback") or {}
    tsr = d.get("tsr") or {}
    lines = [
        f"公司：{d.get('name')}（{d.get('symbol')}）",
        f"最新股价：{_num(h.get('latest_close'))} 元；总市值：{_num(h.get('market_value_yi'))} 亿元",
        f"当前股息率 TTM：{_num(h.get('dividend_yield_ttm'))}；北向持股日期：{_num(h.get('northbound_date'))}",
        "",
        "【从股市融资】",
        f"是否可查：{'是' if raise_.get('known') else '否（不明）'}；累计净募资：{_num(raise_.get('total_yi'))} 亿元",
        f"口径：{raise_.get('note') or ''}",
    ]
    for it in (raise_.get("items") or [])[:10]:
        lines.append(f"- {it.get('raise_date')} {it.get('raise_type')} 净募资 {_num(round((it.get('amount') or 0)/1e8, 2))} 亿元")
    lines += [
        "",
        "【回购注销（真股东回报）】",
        f"注销方案数：{_num(bb.get('cancellation_schemes'))}；按方案归并后累计注销金额：{_num(bb.get('total_cancelled_amount_yi'))} 亿元",
        f"累计注销股数：{_num(bb.get('total_cancelled_shares_yi_shares'))} 亿股",
        f"口径：{bb.get('note') or ''}",
        f"激励类方案数（不计入回报）：{_num(bb.get('incentive_schemes'))}",
        "",
        "【分红复投 TSR】",
        f"区间：{tsr.get('start') or '-'} 至 {tsr.get('end') or '-'}",
        f"价格涨幅：{_num(tsr.get('price_return'))}；分红复投总回报：{_num(tsr.get('tsr_reinvested'))}",
        f"年化：{_num(tsr.get('cagr'))}；期初 1 股复投后股数：{_num(tsr.get('final_shares_after_reinvest'))}",
        f"口径：{tsr.get('note') or ''}",
        "",
        "【未来分红/回购承诺】给定数据中未提供公告承诺原文，如无则如实说明未见明确承诺。",
    ]
    return "\n".join(lines)


def narrative(symbol: str, *, force: bool = False) -> dict[str, Any]:
    code = symbol.split(".")[0]
    data = build_shareholder_research(symbol)
    fp = _fingerprint(data)
    cache = _cache_path(code)
    if not force and cache.exists():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            if cached.get("version") == _VERSION and cached.get("fingerprint") == fp:
                cached["from_cache"] = True
                return cached
        except (OSError, ValueError):
            pass

    result: dict[str, Any] = {
        "symbol": symbol, "version": _VERSION, "fingerprint": fp,
        "available": False, "content": None, "note": "", "from_cache": False,
    }
    notes: list[str] = []
    if not has_live_llm():
        notes.append("未配置可用的 LLM，无法生成股东回报叙述（数据面板不受影响）。")
    if not notes:
        try:
            raw = chat_json(
                [ChatMessage("system", load_prompt("shareholder_narrative")),
                 ChatMessage("user", _context(data) + "\n\n请严格按 JSON 输出。")],
                temperature=0.2, max_tokens=_MAX_TOKENS,
            )
            if isinstance(raw, dict) and raw.get("one_liner"):
                result["content"] = raw
                result["available"] = True
            else:
                notes.append("LLM 返回结构不符合预期。")
        except Exception as exc:
            notes.append(f"LLM 叙述生成失败（{type(exc).__name__}），数据面板不受影响。")
    result["note"] = "；".join(notes)
    try:
        cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return result


def load_cached(symbol: str) -> dict[str, Any] | None:
    path = _cache_path(symbol.split(".")[0])
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
