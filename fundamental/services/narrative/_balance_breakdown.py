"""资产负债表分组解读：诊断信号 + 跨表验证 + 当期原文，LLM 只做归因。

与利润表/现金流量表解读同架构：
* 数字、趋势、背离判定由代码算好，LLM 不得自行计算；
* 当期财报要点全读分段抽取，原文证据逐字核验；
* 输出「财报原文摘录」供前端展开核对；模板回退与本地缓存保证可用。
"""

from __future__ import annotations

import json
from typing import Any

from fundamental.config import load_settings
from fundamental.models import ChatMessage
from fundamental.providers.llm.port import LlmConfigError, LlmError
from fundamental.services.llm import chat, has_live_llm
from fundamental.utils.prompts import load_prompt

from ._balance_signals import detect_balance_signals, evidence_terms
from ._common import (
    _balance_breakdown_cache_path,
    _max_tokens,
    _now,
    _read_cache,
    _write_cache,
)
from ._quality import excerpt_quality
from ._statement_group_narrative import (
    _balance_cross,
    _cash_cross,
    _evidence_excerpts,
    _income_cross,
    _item_view,
    _recent,
)

# 事实包升级后单独失效缓存。
_SCHEMA = "balance-diagnostic-v2-deep"
_RECENT = 8

# 资产负债表解读关注的当期原文口径：解释投资资产、现金/负债、营运资本的变化。
_BALANCE_DIGEST_FOCUS = (
    "投资资产", "公允价值", "金融资产", "理财", "定期存款",
    "联营公司", "合营公司", "货币资金", "现金及现金等价物",
    "有息负债", "借款", "应收账款", "存货", "合同负债",
    "商誉", "减值", "资本开支", "股东权益", "分红",
)


def _yi(value: float | None) -> float | None:
    """拆解数据为元，转亿元。"""
    return round(value / 1e8, 2) if value is not None else None


def _index_items(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        it["name"]: it
        for section in (view.get("sections") or {}).values()
        for it in section.get("items") or []
    }


def _build_facts(symbol: str) -> dict[str, Any]:
    # 延迟导入，避免与 services.balance_breakdown 形成模块级循环导入
    from fundamental.services.balance_breakdown import build_balance_view
    from fundamental.services.cashflow_breakdown import build_cashflow_view
    from fundamental.services.income_breakdown import build_income_view

    view = build_balance_view(symbol)
    labels = view.get("labels") or []
    latest = labels[-1] if labels else ""
    items = _index_items(view)

    totals = {t["name"]: t for t in view.get("totals") or []}
    assets = _yi(totals.get("总资产", {}).get("latest"))

    groups: list[dict[str, Any]] = []
    for cls in view.get("investment_classes") or []:
        groups.append({
            "组名": cls["name"],
            "最新金额亿元": _yi(cls.get("latest")),
            "占总资产%": cls.get("share_of_assets"),
            "同比%": cls.get("yoy"),
            "最近亿元": _recent(labels, cls.get("values") or []),
        })

    note_children = [
        child
        for cls in view.get("investment_classes") or []
        for child in cls.get("children") or []
        if child.get("source") == "annual_note"
    ]

    # 关键科目带历史序列：解释结构变化必须看趋势，不能只看最新时点。
    key_names = [
        "现金及等价物", "应收账款", "存货", "合同负债", "应付账款",
        "短期贷款", "长期贷款", "物业厂房及设备", "在建工程",
        "无形资产", "商誉", "联营公司权益", "合营公司权益",
        "保留溢利", "股本", "储备",
    ]
    key_items = [
        _item_view(items[name], labels, flow=False)
        for name in key_names
        if name in items and items[name].get("latest") is not None
    ]

    fcf = view.get("fcf_history") or {}
    fcf_recent = [
        {"期": label, "自由现金流亿元": fcf["values"][i]}
        for i, label in enumerate(labels[-8:], start=max(0, len(labels) - 8))
        if i < len(fcf.get("values") or []) and fcf["values"][i] is not None
    ]

    facts: dict[str, Any] = {
        "标的": symbol,
        "报表": "资产负债表",
        "币种": view.get("currency"),
        "报告期": latest,
        "总资产亿元": assets,
        "投资资产结构": groups,
        "公允价值附注细分": [
            {
                "子项": c["name"],
                "最新亿元": _yi(c.get("latest")),
                "期次": c.get("latest_date"),
                "来源": c.get("source_label"),
            }
            for c in note_children
        ],
        "关键科目": key_items,
        "有息负债": [
            {"科目": it["name"], "最新亿元": _yi(it.get("latest")), "同比%": it.get("yoy")}
            for it in items.values()
            if it.get("invest_class") == "interest_bearing" and it.get("latest") is not None
        ],
        "现金及存款": [
            {"科目": it["name"], "最新亿元": _yi(it.get("latest"))}
            for it in (view.get("sections") or {}).get("assets_current", {}).get("items", [])
            if it.get("subgroup") == "现金及存款" and it.get("latest") is not None
        ],
        "历史自由现金流": fcf_recent,
        "跨表验证": {},
        "口径说明": list(view.get("notes") or []),
    }

    # 跨表验证：现金流的投资/筹资/FCF，利润表的收入/利润/EBITDA。
    cash = build_cashflow_view(symbol)
    income = build_income_view(symbol)
    facts["跨表验证"] = {
        **_cash_cross(cash),
        **_income_cross(income),
        **_balance_cross(view),
    }
    _attach_balance_evidence(facts, symbol)
    # 深度事实：全科目 + 16 期历史 + 全文审计 + 疑点扫描
    from ._deep_facts import all_items_view, attach_audit

    facts["全科目历史"] = all_items_view(view, flow=False)
    attach_audit(facts, symbol)
    return facts


def _attach_balance_evidence(facts: dict[str, Any], symbol: str) -> None:
    """代码先算信号、再取当期原文；任何一步失败都降级但不阻断结构化事实。"""
    signals = detect_balance_signals(
        facts.get("跨表验证") or {},
        facts.get("投资资产结构") or [],
    )
    facts["异常信号"] = signals
    period = str(facts.get("报告期") or "")
    facts["当期财报要点"] = {"available": False, "原因": "未执行抽取"}
    facts["财报原文证据"] = []
    facts["原文检索词"] = []
    if not period:
        facts["说明"] = "报告期缺失，未检索当期财报原文，不得对变化原因作推测。"
        return

    try:
        from ._report_digest import ensure_report_digest

        facts["当期财报要点"] = ensure_report_digest(
            symbol, period, list(_BALANCE_DIGEST_FOCUS), refresh=False
        )
    except Exception:  # noqa: BLE001
        facts["当期财报要点"] = {
            "available": False, "原因": "当期财报要点抽取失败，未取得原文佐证。",
            "要点": [], "原文引文": [],
        }

    terms = evidence_terms(signals)
    facts["原文检索词"] = terms
    if terms:
        try:
            from ._evidence import retrieve_for_terms

            snippets = retrieve_for_terms(
                symbol, terms, period, max_snippets=10, max_chars=460
            )
            facts["财报原文证据"] = sorted(
                snippets,
                key=lambda row: -excerpt_quality(str(row.get("text") or "")),
            )[:8]
        except Exception:  # noqa: BLE001
            facts["财报原文证据"] = []

    facts["说明"] = (
        "「异常信号」由代码从资产负债表与跨表序列计算，可原样引用；"
        "「当期财报要点」「财报原文证据」是逐字核验过的当期原文，引用时须注明来源与报告期；"
        "原文没有解释的变化，只能标注为推断，不得写成公司口径或既定事实。"
    )


def _template(facts: dict[str, Any]) -> str:
    """LLM 不可用时的诊断式回退。"""
    parts = [f"截至 {facts.get('报告期')}，资产负债表跨表诊断（{facts.get('币种') or '-'}）："]
    signals = facts.get("异常信号") or []
    if signals:
        for sig in signals[:4]:
            causes = "；".join(str(c) for c in (sig.get("可能原因") or [])[:2])
            checks = "、".join(str(c) for c in (sig.get("验证方向") or [])[:2])
            parts.append(
                f"【跨表验证·{sig.get('强度') or '中'}信号】{sig.get('信号')}。"
                f"可能原因：{causes}。需核对：{checks}。"
            )
    else:
        parts.append("【跨表验证】现有序列未检测到方向背离，无法给出归因线索。")
    digest = facts.get("当期财报要点") or {}
    quotes = digest.get("原文引文") or []
    if quotes:
        parts.append(
            "【当期原文】"
            + "；".join(
                f"{q.get('报告期') or ''}：{str(q.get('原文') or '')[:110]}"
                for q in quotes[:3]
            )
        )
    else:
        parts.append("【当期原文】未取得可核验的当期原文，以上原因判断仅为数据推断。")
    parts.append("以上为数据层面的推断，不构成投资建议。")
    return "\n\n".join(parts)


def _finalize(facts: dict[str, Any]) -> dict[str, Any]:
    template = _template(facts)
    excerpts = _evidence_excerpts(facts)
    if not has_live_llm():
        return {"text": template, "source": "template", "财报原文摘录": excerpts}
    system = load_prompt("balance_breakdown_narrative")
    # 与利润表/现金流共用深度 payload 构建，保证三表口径一致
    from ._statement_group_narrative import _deep_payload

    payload = json.dumps(_deep_payload(facts), ensure_ascii=False, default=str)
    try:
        result = chat(
            [ChatMessage("system", system), ChatMessage("user", payload)],
            max_tokens=_max_tokens("balance_breakdown", 3600),
        )
        text = result.content.strip()
    except (LlmError, LlmConfigError):
        text = ""
    return (
        {"text": text, "source": "llm", "财报原文摘录": excerpts}
        if text else
        {"text": template, "source": "template", "财报原文摘录": excerpts}
    )


def generate_balance_breakdown_narrative(
    symbol: str, refresh: bool = False
) -> dict[str, Any]:
    """生成资产负债表分组解读；LLM 优先、模板回退，带本地缓存。"""
    ttl_days = float(load_settings().get("narrative.cache_ttl_days", 10))
    cache_path = _balance_breakdown_cache_path(symbol)
    if not refresh:
        cached = _read_cache(cache_path, ttl_days)
        if cached and cached.get("schema") == _SCHEMA:
            return cached

    facts = _build_facts(symbol)
    if not facts.get("总资产亿元"):
        return {
            "symbol": symbol,
            "text": "暂无足够的资产负债表数据生成解读，请先同步财报数据。",
            "source": "template",
            "generated_at": _now(),
            "schema": _SCHEMA,
        }
    output = _finalize(facts)
    output["symbol"] = symbol
    output["generated_at"] = _now()
    output["schema"] = _SCHEMA
    _write_cache(cache_path, output)
    return output
