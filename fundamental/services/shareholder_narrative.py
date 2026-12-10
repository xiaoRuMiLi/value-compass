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

_VERSION = 2  # v2：承诺原文 + 行业/估值情景分析口径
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
        # 承诺/行业研判变了必须让缓存失效，否则叙述停留在旧口径
        "commitments": d.get("commitments"),
        "industry": d.get("industry_context"),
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


def _industry_context(symbol: str) -> dict[str, Any]:
    """行业研判 + 估值/股价趋势，作为「未来回报率情景分析」的依据。

    只取库里已有的事实与行情，不联网、不外推。数据缺失则返回空，
    让 LLM 如实说明缺少依据，而不是编造行业景气判断。
    """
    from fundamental.storage import db
    from fundamental.utils.symbols import parse_symbol

    code, market = parse_symbol(symbol)
    conn = db.connect()
    try:
        sid = conn.execute(
            "select id from stocks where code=? and market=?", (code, market.value)
        ).fetchone()
        if not sid:
            return {}
        sid = sid[0]
        facts = conn.execute(
            "select topic, metric, value, unit, period, source_name "
            "from research_facts where stock_id=? and topic in "
            "('industry_trend','competition','policy_tech','business_model') "
            "order by topic, metric limit 24",
            (sid,),
        ).fetchall()
        val = conn.execute(
            "select trade_date, close_price, pe_ttm, pb_mrq from valuations "
            "where stock_id=? and pe_ttm is not null order by trade_date desc limit 1",
            (sid,),
        ).fetchone()
        # 股价走势：近 1 年区间涨跌幅与当前价相对 250 日均线的位置
        klines = conn.execute(
            "select trade_date, close from kline where stock_id=? and close is not null "
            "order by trade_date desc limit 250",
            (sid,),
        ).fetchall()
        trend = {}
        if len(klines) >= 2:
            last = klines[0][1]
            year_ago = klines[-1]
            closes = [k[1] for k in klines]
            trend = {
                "as_of": klines[0][0],
                "close": round(last, 3),
                "ret_approx_1y": round(last / year_ago[1] - 1, 4) if year_ago[1] else None,
                "ma250": round(sum(closes) / len(closes), 3),
                "vs_ma250": round(last / (sum(closes) / len(closes)) - 1, 4),
                "window": f"{klines[-1][0]}~{klines[0][0]}（约250交易日）",
            }
        return {
            "facts": [dict(f) for f in facts],
            "valuation": ({
                "date": val[0], "close": round(val[1], 3) if val[1] else None,
                "pe_ttm": round(val[2], 2) if val[2] else None,
                "pb_mrq": round(val[3], 2) if val[3] else None,
            } if val else None),
            "trend": trend,
        }
    finally:
        conn.close()


def _context(d: dict[str, Any], symbol: str) -> str:
    h = d.get("headline") or {}
    raise_ = d.get("equity_raising") or {}
    bb = d.get("buyback") or {}
    tsr = d.get("tsr") or {}
    ar = d.get("annual_returns") or {}
    tot = ar.get("totals") or {}
    cm = d.get("commitments") or {}
    ind = d.get("industry_context") or {}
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
        "【上市以来累计股东回报（分红 + 回购注销）】",
        f"合计：{_num(round(tot['combined_amount']/1e8, 2)) if tot.get('combined_amount') is not None else '不明'} 亿元",
        f"其中分红：{_num(round(tot['dividend_amount']/1e8, 2)) if tot.get('dividend_amount') is not None else '不明'} 亿元；"
        f"回购注销：{_num(round(tot['buyback_amount']/1e8, 2)) if tot.get('buyback_amount') is not None else '不明'} 亿元",
        f"双口径可对照年份：{_num(tot.get('common_start'))}–{_num(tot.get('common_end'))}，共 {_num(tot.get('common_years_count'))} 年",
        "",
        "【未来分红/回购承诺原文（财报 PDF 逐字抽取，未改写）】",
    ]
    commits = cm.get("commitments") or []
    if commits:
        for c in commits[:6]:
            lines.append(f"- [{c.get('period')} {c.get('source_name')}] {c.get('quote')}")
    else:
        lines.append("- 未见明确的未来分红/回购承诺原文。")
    obs = cm.get("observed") or []
    if obs:
        lines.append("（已实施历史，勿当作未来承诺）")
        for c in obs[:3]:
            lines.append(f"- [{c.get('period')}] {c.get('quote')}")
    # 行业研判与股价走势：作为未来回报率情景分析的依据，不允许凭空外推
    lines += ["", "【行业研判与估值/股价走势（情景分析依据）】"]
    facts = ind.get("facts") or []
    if facts:
        for f in facts[:16]:
            lines.append(f"- {f.get('topic')}/{f.get('metric')}：{_num(f.get('value'))}{f.get('unit') or ''}（{f.get('period') or ''}，{f.get('source_name') or ''}）")
    else:
        lines.append("- 无行业研判事实。")
    val = ind.get("valuation") or {}
    if val:
        lines.append(f"- 最新估值({val.get('date')})：PE-TTM {_num(val.get('pe_ttm'))}，PB {_num(val.get('pb_mrq'))}，收盘 {_num(val.get('close'))}")
    tr = ind.get("trend") or {}
    if tr:
        lines.append(f"- 股价走势({tr.get('window')})：现价 {_num(tr.get('close'))}，近约一年涨跌 {_num(tr.get('ret_approx_1y'))}，相对250日均线 {_num(tr.get('vs_ma250'))}")
    if not facts and not val and not tr:
        lines.append("- 缺少行业与估值数据，未来情景只能标注数据不足，不得臆测。")
    return "\n".join(lines)


def narrative(symbol: str, *, force: bool = False) -> dict[str, Any]:
    code = symbol.split(".")[0]
    data = build_shareholder_research(symbol)
    data["industry_context"] = _industry_context(symbol)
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
                 ChatMessage("user", _context(data, symbol) + "\n\n请严格按 JSON 输出。")],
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
