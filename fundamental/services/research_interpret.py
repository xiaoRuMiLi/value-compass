"""产品与行业 LLM 深度解读：把研究页全量数据喂给模型，输出一针见血的结构化判断。

设计要点：
- 数据尽量全面：六大数值主题 + 产品线分部 + 研报抽取事实 + 交叉验证 + 冲突 + 来源，全部进上下文。
- 不造数：prompt 铁律 + 输出仅作解读，数字来自 dashboard。
- 缓存按 dashboard 数据指纹失效；无 live LLM 或失败时降级返回明确 note，不阻断页面。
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

_VERSION = 1
_MAX_TOKENS = 2400

_TOPIC_LABELS = {
    "business_model": "生意模式与收入结构",
    "user_metrics_history": "用户规模历史与预测",
    "ecosystem": "微信生态与变现场景",
    "competition": "竞争格局",
    "industry_trend": "行业趋势与空间",
    "policy_tech": "政策环境与技术实力",
}


def _cache_path(code: str) -> Path:
    directory = paths.cache_dir() / "research_interpret"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{code}.json"


def _fingerprint(dashboard: dict[str, Any]) -> str:
    """用 dashboard 内容（不含抓取时间）做指纹，数据不变则命中缓存。"""
    payload = {
        "topics": dashboard.get("topics", {}),
        "segment_history": dashboard.get("segment_history", []),
        "report_facts": [
            [f.get("period"), f.get("dimension"), f.get("claim")] for f in dashboard.get("report_facts", [])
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


def _build_context(d: dict[str, Any]) -> str:
    """把 dashboard 全量数据渲染成紧凑文本上下文，尽量全面但控制长度。"""
    lines: list[str] = []

    # 1) 数值主题：每个指标一行（口径/期次/来源级别）
    for topic, bucket in d.get("topics", {}).items():
        label = _TOPIC_LABELS.get(topic, topic)
        items = list((bucket.get("metrics") or {}).items())[:60]  # 防单主题过长
        lines.append(f"【{label}】")
        for key, m in items:
            caliber = (m.get("caliber") or "").strip()
            caliber = caliber[:40] if caliber else ""
            line = (
                f"- {key}: {_num(m.get('value'))}{m.get('unit') or ''} "
                f"期次={m.get('period') or '-'} 来源={m.get('source') or '-'}({m.get('tier') or '-'})"
            )
            if caliber:
                line += f" 口径={caliber}"
            lines.append(line)

    # 2) 产品线分部：7 年 × 5 分部，压缩成每年一行
    seg = d.get("segment_history") or []
    years = sorted({r["period"] for r in seg})
    if years:
        lines.append("【产品线分部历史（年报原文解析）】")
        lines.append("字段: 收入(百万元)/收入占比%/毛利率%/毛利占比%(利润贡献近似口径)")
        for y in years:
            parts = []
            for r in seg:
                if r["period"] != y or r["segment"] == "total_revenue":
                    continue
                name = r["segment"].replace("_revenue", "")
                parts.append(
                    f"{name}: 收入{_num(r.get('revenue'))} 占比{r.get('revenue_share')}% "
                    f"毛利率{r.get('gross_margin')}% 毛利占比{r.get('gross_share')}%"
                )
            lines.append(f"- {y}年 " + "；".join(parts))

    # 3) 财报原文抽取事实：claim + 可信度 + 引文（引文截断防过长）
    rf = d.get("report_facts") or []
    if rf:
        lines.append("【LLM 从财报原文抽取的事实（公司自述，逐字引文已核验）】")
        for f in rf[:50]:
            quote = (f.get("quote") or "").replace("\n", " ")
            quote = quote[:90] + ("…" if len(quote) > 90 else "")
            lines.append(
                f"- [{f.get('dimension')}] {f.get('period')} 可信度={f.get('confidence')} "
                f"{f.get('claim')} | 引文: {quote}"
            )

    # 4) 交叉验证 / 冲突 / 未入库线索
    cc = d.get("cross_checks") or []
    if cc:
        lines.append("【可复算交叉验证】")
        for c in cc[:20]:
            lines.append(f"- {c.get('title')}: 状态={c.get('status')} {str(c.get('detail', ''))[:120]}")

    cf = d.get("conflicts") or []
    if cf:
        lines.append("【同源数字冲突（并列不择一）】")
        for c in cf[:20]:
            lines.append(f"- {c.get('metric') or c.get('title')}: {str(c)[:200]}")

    # 5) 口径说明
    note = d.get("segment_note") or ""
    if note:
        lines.append(f"【口径说明】{note}")

    return "\n".join(lines)


def interpret(symbol: str, *, force: bool = False) -> dict[str, Any]:
    """生成产品与行业解读。返回带 available/note/content/evidence 等字段。"""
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
        note_parts.append("未配置可用的 LLM，无法生成解读（数据面板不受影响）。")
    context = _build_context(dashboard)
    if len(context) < 200:
        note_parts.append("研究数据不足，暂无法生成解读。")

    result: dict[str, Any] = {
        "symbol": symbol,
        "version": _VERSION,
        "fingerprint": fingerprint,
        "available": False,
        "content": None,
        "note": "；".join(note_parts),
        "from_cache": False,
    }

    if not note_parts:
        system = load_prompt("research_interpret")
        messages = [
            ChatMessage("system", system),
            ChatMessage(
                "user",
                f"公司：{symbol}\n\n【给定数据】\n{context}\n\n"
                "请严格按 JSON 格式输出产品与行业解读。",
            ),
        ]
        try:
            raw = chat_json(messages, temperature=0.2, max_tokens=_MAX_TOKENS)
            if isinstance(raw, dict) and raw.get("one_liner"):
                result["content"] = raw
                result["available"] = True
            else:
                result["note"] = "LLM 返回结构不符合预期，已跳过解读。"
        except Exception as exc:  # 降级：不因子解读失败阻断页面
            result["note"] = f"LLM 解读生成失败（{type(exc).__name__}），数据面板不受影响。"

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
