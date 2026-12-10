"""生意模式拆解：把公司业务拆成「分部 → 子业务 → 生意模式/发展势头」的树。

与 research_interpret（产品与行业综合解读）互补：
- research_interpret 输出 6 大块综合判断（产品竞争力/行业/风险）。
- 本链路专做「公司靠什么挣钱」的结构化拆解，逐个子业务写清变现方式与势头。

可靠性设计（对齐项目铁律）：
1. 每个数值指标、每条财报引文在上下文里有稳定编号（M1../F1..），
   LLM 的 evidence 只能引用这些编号——白名单校验，编造的编号一律剔除。
2. 引文逐字来自 report_facts（抽取时已核验），并携带 doc_id 供前端跳财报高亮。
3. 不造数：prompt 铁律 + 引用白名单；无 live LLM 或失败时降级返回 note，不阻断页面。
4. 缓存按 dashboard 内容指纹失效；数据不变则复用，不重复消耗 token。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from fundamental.models import ChatMessage
from fundamental.services.llm import chat_json, has_live_llm
from fundamental.services.research_dashboard import build_research_dashboard
from fundamental.utils import paths
from fundamental.utils.prompts import load_prompt

_VERSION = 2  # v2：分部单位改为按 segment_profile 动态标注（此前写死「百万元」，会误导模型换算）
_MAX_TOKENS = 7000  # 业务树节点多、字段长，给足输出预算，避免 JSON 截断

_TOPIC_LABELS = {
    "business_model": "生意模式与收入结构",
    "user_metrics_history": "用户规模与生态入口",
    "ecosystem": "生态与变现场景",
    "competition": "竞争格局",
    "industry_trend": "行业趋势与空间",
    "policy_tech": "政策环境与技术实力",
}


def _cache_path(code: str) -> Path:
    directory = paths.cache_dir() / "business_tree"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{code}.json"


def _fingerprint(dashboard: dict[str, Any]) -> str:
    """指纹包含业务树依赖的全部数据（去掉抓取时间），数据不变则命中缓存。"""
    payload = {
        "topics": dashboard.get("topics", {}),
        "segment_history": dashboard.get("segment_history", []),
        "report_facts": [
            [f.get("period"), f.get("dimension"), f.get("claim"), f.get("quote")]
            for f in dashboard.get("report_facts", [])
        ],
        "cross_checks": dashboard.get("cross_checks", []),
        "conflicts": dashboard.get("conflicts", []),
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def _num(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, (int, float)):
        if abs(value) >= 1e8:
            return f"{value / 1e8:.2f}亿"
        if abs(value) >= 1e4:
            return f"{value / 1e4:.1f}万"
        return f"{value:g}"
    return str(value)


def build_context(dashboard: dict[str, Any]) -> tuple[str, dict[str, dict[str, Any]]]:
    """渲染带编号的上下文，返回 (上下文文本, 编号→源数据映射)。

    编号映射用于：① LLM evidence 白名单校验；② 前端把编号还原成引文/指标，
    并提供「跳到财报阅读」高亮链接。
    """
    lines: list[str] = []
    refs: dict[str, dict[str, Any]] = {}

    # 1) 数值指标 → M1..Mn
    lines.append("【数值指标（引用编号 M<n>）】")
    lines.append("格式：编号 指标名: 值 单位 | 期次 | 来源(级别) | 口径")
    metric_no = 0
    for topic, bucket in dashboard.get("topics", {}).items():
        label = _TOPIC_LABELS.get(topic, topic)
        for key, m in (bucket.get("metrics") or {}).items():
            metric_no += 1
            ref = f"M{metric_no}"
            caliber = (m.get("caliber") or "").strip()[:60]
            value_text = m.get("text") or _num(m.get("value"))
            line = (
                f"{ref} [{label}] {key}: {value_text}{m.get('unit') or ''} "
                f"| 期次={m.get('period') or '-'} | 来源={m.get('source') or '-'}({m.get('tier') or '-'})"
            )
            if caliber:
                line += f" | 口径={caliber}"
            lines.append(line)
            refs[ref] = {
                "kind": "metric", "label": key, "topic": label,
                "value": m.get("value"), "text": value_text, "unit": m.get("unit"),
                "period": m.get("period"), "source": m.get("source"),
                "url": m.get("url"), "tier": m.get("tier"), "caliber": caliber,
            }

    # 2) 财报原文事实 → F1..Fn（公司自述，引文已逐字核验）
    lines.append("")
    lines.append("【财报原文事实（引用编号 F<n>，公司自述，逐字引文已核验）】")
    lines.append("格式：编号 [维度] 报告期 可信度 claim | 引文: ...")
    fact_no = 0
    for f in dashboard.get("report_facts", []):
        fact_no += 1
        ref = f"F{fact_no}"
        quote = (f.get("quote") or "").replace("\n", " ")
        lines.append(
            f"{ref} [{f.get('dimension')}] {f.get('period')} 可信度={f.get('confidence')} "
            f"{f.get('claim')} | 引文: {quote}"
        )
        refs[ref] = {
            "kind": "fact", "dimension": f.get("dimension"), "claim": f.get("claim"),
            "quote": f.get("quote"), "period": f.get("period"),
            "confidence": f.get("confidence"), "source": f.get("source"),
            "url": f.get("url"), "doc_id": f.get("doc_id"),
        }

    # 3) 分部历史（年报分部报告原文表格，无独立编号，作为拆分骨架的硬数据）
    seg = dashboard.get("segment_history") or []
    profile = dashboard.get("segment_profile") or {}
    years = sorted({r["period"] for r in seg})
    if years:
        # 单位必须取自 segment_profile，不能写死：A 股年报有「元/千元/万元」多种口径，
        # 写错单位会让模型按错误量级换算（曾导致千元被当成百万元）。
        unit = profile.get("revenue_unit") or "百万元"
        scale = profile.get("scale_to_yi") or 100.0
        lines.append("")
        lines.append("【产品线分部历史（年报「分部报告」原文表格解析）】")
        lines.append(
            f"字段: 收入({unit})/收入占比%/毛利率%/毛利占比%(利润贡献近似口径)。"
            f"原始单位为{unit}，1 {unit} = {1 / scale:.8g} 亿元；"
            "下方已同时给出亿元值，直接引用即可，不要自行换算单位。"
        )
        for y in years:
            parts = []
            for r in seg:
                if r["period"] != y or r["segment"] == "total_revenue":
                    continue
                name = r["segment"].replace("_revenue", "")
                revenue = r.get("revenue")
                if isinstance(revenue, (int, float)):
                    # 原始数字不带「万/亿」中文数量级：叠加单位后会出现「万千元」这种
                    # 歧义写法，模型曾据此把 27,232,432 千元误读成「2723.2 万元」。
                    raw = f"{revenue:,.0f}"
                    yi = f"（={revenue / scale:.2f}亿元）"
                else:
                    raw, yi = "-", ""
                parts.append(
                    f"{name}: 收入{raw}{unit}{yi} 占比{r.get('revenue_share')}% "
                    f"毛利率{r.get('gross_margin')}% 毛利占比{r.get('gross_share')}%"
                )
            lines.append(f"- {y}年 " + "；".join(parts))

    # 4) 交叉验证 / 冲突 / 口径说明
    cc = dashboard.get("cross_checks") or []
    if cc:
        lines.append("")
        lines.append("【可复算交叉验证】")
        for c in cc[:20]:
            lines.append(f"- {c.get('title')}: {c.get('verdict')} {str(c.get('detail', ''))[:120]}")

    note = dashboard.get("segment_note") or ""
    if note:
        lines.append("")
        lines.append(f"【口径说明】{note}")

    return "\n".join(lines), refs


def _sanitize_content(content: Any, refs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """引用编号白名单过滤：只保留真实存在的 M/F 编号，剔除模型编造的编号。"""
    if not isinstance(content, dict):
        return {}

    def clean_evidence(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        valid = []
        for item in value:
            ref = str(item).strip().upper()
            if ref in refs and ref not in valid:
                valid.append(ref)
        return valid

    segments = []
    for seg in content.get("segments") or []:
        if not isinstance(seg, dict):
            continue
        children = []
        for child in seg.get("children") or []:
            if not isinstance(child, dict):
                continue
            children.append({
                "name": str(child.get("name", "")).strip(),
                "business_model": str(child.get("business_model", "")).strip(),
                "momentum": str(child.get("momentum", "")).strip(),
                "evidence": clean_evidence(child.get("evidence")),
                "confidence": str(child.get("confidence", "medium")).strip().lower(),
            })
        segments.append({
            "name": str(seg.get("name", "")).strip(),
            "revenue_share": seg.get("revenue_share"),
            "summary": str(seg.get("summary", "")).strip(),
            "evidence": clean_evidence(seg.get("evidence")),
            "children": children,
        })

    def clean_point_list(key: str) -> list[dict[str, Any]]:
        out = []
        for item in content.get(key) or []:
            if isinstance(item, dict):
                out.append({
                    "point": str(item.get("point", "")).strip(),
                    "evidence": clean_evidence(item.get("evidence")),
                })
        return out

    return {
        "one_liner": str(content.get("one_liner", "")).strip(),
        "segments": segments,
        "cross_checks": clean_point_list("cross_checks"),
        "sharp_risks": clean_point_list("sharp_risks"),
        "data_gaps": [str(x).strip() for x in (content.get("data_gaps") or []) if str(x).strip()],
    }


def breakdown(symbol: str, *, force: bool = False) -> dict[str, Any]:
    """生成生意模式业务树。返回 available/content/refs/note/from_cache。"""
    code = symbol.split(".")[0]
    dashboard = build_research_dashboard(symbol)
    fingerprint = _fingerprint(dashboard)
    cache = _cache_path(code)

    if not force and cache.exists():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            if cached.get("version") == _VERSION and cached.get("fingerprint") == fingerprint:
                cached["from_cache"] = True
                return cached
        except (OSError, json.JSONDecodeError):
            pass

    note_parts: list[str] = []
    if not has_live_llm():
        note_parts.append("未配置可用的 LLM，无法生成业务拆解（数据面板不受影响）。")
    context, refs = build_context(dashboard)
    if len(context) < 500 or not refs:
        note_parts.append("研究数据不足，暂无法生成业务拆解。")

    result: dict[str, Any] = {
        "symbol": symbol,
        "version": _VERSION,
        "fingerprint": fingerprint,
        "available": False,
        "content": None,
        "refs": refs,
        "note": "；".join(note_parts),
        "from_cache": False,
    }

    if not note_parts:
        system = load_prompt("business_tree")
        messages = [
            ChatMessage("system", system),
            ChatMessage(
                "user",
                f"公司：{symbol}\n\n【给定数据】\n{context}\n\n"
                "请严格按 JSON 格式输出业务树拆解；evidence 只能使用上面出现的引用编号。\n"
                "硬性要求：\n"
                "1. 数值只能来自【给定数据】。给定数据没有的指标（尤其是未披露的毛利率、"
                "分部净利润、分品类收入）一律不要写，也不要估算或用「约」含糊带过；"
                "若确实需要提及，只能说「未披露」。\n"
                "2. 单位直接沿用给定数据标注的单位，不要自行换算；分部历史已附亿元值，"
                "引用亿元值即可。\n"
                "3. revenue_share 必须写明期次与分母口径，例如「65.71%（2025，营业收入构成）」；"
                "不要把分部收入除以营业总收入这类跨口径比值当作收入占比。",
            ),
        ]
        try:
            raw = chat_json(messages, temperature=0.2, max_tokens=_MAX_TOKENS)
            if isinstance(raw, dict) and raw.get("segments"):
                content = _sanitize_content(raw, refs)
                # 至少要有子业务，否则视为不合格输出，避免展示空树。
                if any(seg.get("children") for seg in content["segments"]):
                    result["content"] = content
                    result["available"] = True
                else:
                    result["note"] = "LLM 输出未拆出子业务，已跳过。"
            else:
                result["note"] = "LLM 返回结构不符合预期，已跳过拆解。"
        except Exception as exc:  # 降级：不因拆解失败阻断页面
            result["note"] = f"业务拆解生成失败（{type(exc).__name__}），数据面板不受影响。"

    try:
        cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return result


def load_cached(symbol: str) -> dict[str, Any] | None:
    """只读取缓存，不触发 LLM（供页面首屏快速返回）。"""
    cache = _cache_path(symbol.split(".")[0])
    if not cache.exists():
        return None
    try:
        return json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
