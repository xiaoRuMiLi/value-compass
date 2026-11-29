"""深度事实包：全科目历史序列 + 原文审计 + 疑点扫描。

面向用户诉求「LLM 掌握数据多一点、分析深一点，尤其是识别公司淡化不利信息」：
* 不再只给 top3 科目，而是给出三张表**所有有值科目**的完整历史；
* 历史窗口从 8 期扩到 16 期（约 4 年），让 LLM 判断拐点与季节性；
* 代码扫描「变动大但原文没解释」的科目，列为审计疑点；
* 同一期全文审计结果三表共享，口径一致。
"""

from __future__ import annotations

from typing import Any

from ._common import _max_tokens
from ._quality import excerpt_quality
from ._statement_group_narrative import _item_view, _recent

# 深度解读的历史窗口：16 期约 4 年，足以看拐点/季节性/周期。
DEEP_RECENT = 16
# 疑点扫描阈值：环比绝对变化超过该比例，且原文摘录未提及科目名。
_SUSPICIOUS_PCT = 20.0
_MAX_SUSPICIOUS = 8


def _index_items(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        it["name"]: it
        for section in (view.get("sections") or {}).values()
        for it in section.get("items") or []
    }


def all_items_view(
    view: dict[str, Any], *, flow: bool, top: int | None = None
) -> list[dict[str, Any]]:
    """返回全部有值科目（而非 top N），历史窗口拉长到 DEEP_RECENT。"""
    labels = view.get("labels") or []
    items = [
        it for section in (view.get("sections") or {}).values()
        for it in section.get("items") or []
        if it.get("latest") is not None or it.get("latest_single") is not None
    ]
    items.sort(key=lambda it: (it.get("latest") is None, -abs(it.get("latest") or 0)))
    if top is not None:
        items = items[:top]
    out: list[dict[str, Any]] = []
    for it in items:
        row = _item_view(it, labels, flow=flow)
        # 覆盖 _item_view 默认的 8 期窗口
        row["最近累计亿元"] = _recent(labels, it.get("values") or [], count=DEEP_RECENT)
        if flow:
            row["最近单季亿元"] = _recent(
                labels, it.get("single_values") or [], count=DEEP_RECENT
            )
        group = next(
            (
                name for name, section in (view.get("sections") or {}).items()
                if it in section.get("items") or []
            ),
            None,
        )
        row["分组"] = group
        out.append(row)
    return out


def attach_audit(facts: dict[str, Any], symbol: str) -> None:
    """把全文审计结果挂到事实包；失败降级为空，不阻断结构化事实。"""
    facts["全文审计"] = {"available": False, "原因": "未执行"}
    facts["审计疑点"] = []
    period = str(facts.get("报告期") or "")
    if not period:
        return
    try:
        from ._report_full_audit import ensure_full_audit

        audit = ensure_full_audit(symbol, period, refresh=False)
    except Exception:  # noqa: BLE001
        audit = {"available": False, "原因": "全文审计执行失败"}
    facts["全文审计"] = audit

    if not audit.get("available"):
        return

    excerpts = audit.get("原文摘录") or []
    audit_text = " ".join(str(row.get("原文") or "") for row in excerpts)
    suspicious: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in facts.get("关键科目") or []:
        name = str(item.get("科目") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        trend = None
        for series_key in ("最近单季亿元", "最近累计亿元"):
            series = item.get(series_key) or []
            non_null = [p for p in series if p.get("值") is not None]
            if len(non_null) >= 2:
                prev, last = non_null[-2]["值"], non_null[-1]["值"]
                if prev:
                    pct = round((last - prev) / abs(prev) * 100, 1)
                    trend = {
                        "口径": "单季" if "单季" in series_key else "累计",
                        "上期": prev, "最新": last, "环比%": pct,
                        "期次": non_null[-1].get("期"),
                    }
                break
        if not trend or abs(trend["环比%"]) < _SUSPICIOUS_PCT:
            continue
        # 原文是否提及该科目：中文科目名常被财报用别名，取 2 字以上核心词匹配。
        core = name.replace("（", "").replace("）", "").split("（")[0]
        mentioned = core in audit_text or name in audit_text
        suspicious.append({
            "科目": name,
            "变动": trend,
            "原文是否提及": mentioned,
            "提示": (
                "该科目变动显著但全文审计未摘到公司解释，需重点追查"
                if not mentioned else
                "该科目有原文提及，核对原文解释是否与数据方向一致"
            ),
        })
    suspicious.sort(
        key=lambda row: (row["原文是否提及"], -abs(row["变动"]["环比%"]))
    )
    facts["审计疑点"] = suspicious[:_MAX_SUSPICIOUS]
    facts["说明"] = (
        "「全科目历史」覆盖该表所有有值科目、最近 16 期；「全文审计」是当期财报全文"
        "分段抽取的所有解释性内容（带立场标记，不利信息优先）；「审计疑点」由代码扫描"
        "「变动大但原文未提及」的科目，是追查线索而非结论。引用原文须注明来源与期次，"
        "原文没解释的变化只能标注为推断。"
    )


def audit_brief(audit: dict[str, Any], *, limit: int = 24) -> dict[str, Any]:
    """压缩全文审计给 LLM：负面/前瞻全留，其它按信息密度取。"""
    excerpts = (audit.get("原文摘录") or [])
    negative = [row for row in excerpts if row.get("立场") == "negative"]
    forward = [row for row in excerpts if row.get("立场") == "forward"]
    others = [row for row in excerpts if row.get("立场") not in ("negative", "forward")]
    others.sort(key=lambda row: -excerpt_quality(str(row.get("原文") or "")))
    chosen = (negative + forward + others)[:limit]
    return {
        "available": audit.get("available"),
        "报告期": audit.get("报告期"),
        "分段数": audit.get("分段数"),
        "立场分布": audit.get("立场分布"),
        "要点": (audit.get("要点") or [])[:10],
        "原文摘录": [
            {
                "原文": row.get("原文"), "章节": row.get("章节"),
                "科目": row.get("科目"), "立场": row.get("立场"),
                "说明": row.get("说明"), "报告期": row.get("报告期"),
            }
            for row in chosen
        ],
    }


def deep_token_key(base: str) -> str:
    """深度解读用更大的输出预算。"""
    return base + "_deep"


def deep_max_tokens(token_key: str) -> int:
    return _max_tokens(token_key, 3600)
