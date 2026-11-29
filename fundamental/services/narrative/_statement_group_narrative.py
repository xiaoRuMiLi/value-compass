"""利润表/现金流量表分组解读：LLM 写文字，数字全部由代码提供。

与资产负债表解读共用「事实包 + 模板回退 + 本地缓存」范式。
事实包除本表组成与历史走势外，还显式携带其它两表的对照序列，
让 LLM 能指出「公允价值投资市值走平/缩水但投资现金流持续流出」这类跨表背离。
"""

from __future__ import annotations

import json
from typing import Any

from fundamental.config import load_settings
from fundamental.models import ChatMessage
from fundamental.providers.llm.port import LlmConfigError, LlmError
from fundamental.services.llm import chat, has_live_llm
from fundamental.utils.prompts import load_prompt

from ._quality import excerpt_quality

from ._common import (
    _cashflow_breakdown_cache_path,
    _income_breakdown_cache_path,
    _max_tokens,
    _now,
    _read_cache,
    _write_cache,
)
from ._diagnostic_signals import detect_divergences, evidence_terms, trend_facts

_RECENT = 8
# 事实包结构升级后单独失效分组解读缓存，不影响其它叙述缓存。
_DIAGNOSTIC_SCHEMA = "diagnostic-v4-deep"

# 当期财报要点的关注科目固定，保证 focus_key 稳定、缓存可复用。
# 覆盖口径按「解释变化所需」扩展：不只列报表主科目，还要覆盖费用、毛利、
# 营运资本、投资分类等财报里真正给出「变动原因说明」的位置。
_INCOME_DIGEST_FOCUS = (
    "营业收入", "营业成本", "毛利", "毛利率", "净利润", "归母净利润",
    "经营现金流", "研发开支", "EBITDA", "公允价值变动",
    "销售费用", "管理费用", "财务费用", "投资收益", "资产减值",
    "信用减值", "所得税", "汇兑损益", "分业务收入",
)
_CASHFLOW_DIGEST_FOCUS = (
    "经营活动现金流量净额", "投资活动现金流量净额", "筹资活动现金流量净额",
    "购建长期资产支付的现金", "销售商品提供劳务收到现金",
    "公允价值计量投资", "存款及理财", "权益法投资",
    "期末现金及现金等价物余额", "汇率变动对现金的影响",
    "分红", "回购", "偿债", "资本开支",
)


def _yi(value: float | None) -> float | None:
    """拆解数据单位为元，统一转亿元；EPS 等非金额字段不走这里。"""
    return round(value / 1e8, 2) if value is not None else None


def _recent(labels: list[str], values: list[Any], count: int = _RECENT,
            scale: float = 1e8) -> list[dict[str, Any]]:
    """按同一时间轴取最近 N 期；保留空值，不拿旧期补当期。"""
    size = min(len(labels), len(values))
    start = max(0, size - count)
    return [
        {
            "期": labels[i],
            "值": round(values[i] / scale, 2) if values[i] is not None else None,
        }
        for i in range(start, size)
    ]


def _item_view(item: dict[str, Any], labels: list[str], *, flow: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "科目": item.get("name"),
        "最新累计亿元": _yi(item.get("latest")),
        "同比%": item.get("yoy"),
        "最近累计亿元": _recent(labels, item.get("values") or []),
        "来源": item.get("source_label"),
    }
    if flow:
        out.update({
            "最新单季亿元": _yi(item.get("latest_single")),
            "占收入%": item.get("share_of_revenue"),
            "占经营现金流%": item.get("share_of_ocf"),
            "最近单季亿元": _recent(labels, item.get("single_values") or []),
        })
    return out


def _sections_view(view: dict[str, Any], *, flow: bool, top: int = 3) -> list[dict[str, Any]]:
    labels = view.get("labels") or []
    out: list[dict[str, Any]] = []
    for section in (view.get("sections") or {}).values():
        items = sorted(
            (it for it in section.get("items") or []),
            key=lambda it: (it.get("latest") is None, -abs(it.get("latest") or 0)),
        )[:top]
        out.append({
            "组名": section.get("name"),
            "主要科目": [_item_view(it, labels, flow=flow) for it in items],
        })
    return out


def _index_items(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        it["name"]: it
        for section in (view.get("sections") or {}).values()
        for it in section.get("items") or []
    }


def _cash_cross(cash: dict[str, Any]) -> dict[str, Any]:
    labels = cash.get("labels") or []
    items = _index_items(cash)
    names = {
        "经营现金流单季亿元": "经营活动现金流量净额",
        "投资现金流单季亿元": "投资活动现金流量净额",
        "筹资现金流单季亿元": "筹资活动现金流量净额",
        "期末现金亿元": "期末现金及现金等价物余额",
    }
    out: dict[str, Any] = {}
    for key, name in names.items():
        item = items.get(name)
        if item:
            series = item.get("single_values") if "单季" in key else item.get("values")
            out[key] = _recent(labels, series or [])
    invest = items.get("投资活动现金流量净额")
    if invest:
        out["投资现金流年度亿元"] = _recent(
            cash.get("year_labels") or [], invest.get("yearly_values") or [], scale=1e8
        )
        out["年度口径说明"] = (
            "年度序列按财报年度归集；最新年份若年报未发布，其值实为年内截至最新报告期的累计，"
            "不可称为完整年度。引用时须写明「截至最新报告期累计」。"
        )
    fcf = cash.get("fcf_history") or {}
    # fcf_history 里的 values 已是亿元，不能重复除以 1e8。
    out["自由现金流亿元"] = _recent(
        fcf.get("labels") or [], fcf.get("values") or [], scale=1
    )
    out["自由现金流年度亿元"] = _recent(
        (fcf.get("yearly") or {}).get("labels") or [],
        (fcf.get("yearly") or {}).get("values") or [],
        scale=1,
    )
    return out


def _income_cross(income: dict[str, Any]) -> dict[str, Any]:
    labels = income.get("labels") or []
    items = _index_items(income)
    out: dict[str, Any] = {}
    for key, name in {
        "营业收入单季亿元": "营业总收入",
        "净利润单季亿元": "净利润",
        "归母净利润单季亿元": "归母净利润",
        "毛利单季亿元": "毛利",
        "EBITDA单季亿元": "EBITDA",
    }.items():
        item = items.get(name)
        if item:
            out[key] = _recent(labels, item.get("single_values") or [])
    return out


def _balance_cross(balance: dict[str, Any]) -> dict[str, Any]:
    labels = balance.get("labels") or []
    classes = {c["name"]: c for c in balance.get("investment_classes") or []}
    out: dict[str, Any] = {}
    for key, name in {
        "公允价值计量投资亿元": "公允价值计量投资",
        "权益法投资亿元": "权益法投资（联营/合营）",
        "存款及理财亿元": "存款及理财",
    }.items():
        cls = classes.get(name)
        if cls:
            out[key] = _recent(labels, cls.get("values") or [])
    totals = {t["name"]: t for t in balance.get("totals") or []}
    assets = totals.get("总资产")
    if assets:
        out["总资产亿元"] = _recent(labels, assets.get("values") or [])
    # 营运资本与有息负债：解释「利润与经营现金流背离」「融资未沉淀为现金」的关键历史数据。
    by_name = {
        it["name"]: it
        for section in (balance.get("sections") or {}).values()
        for it in section.get("items") or []
    }
    for key, name in {
        "应收账款亿元": "应收账款",
        "存货亿元": "存货",
        "合同负债亿元": "合同负债",
        "应付账款亿元": "应付账款",
        "现金及等价物亿元": "现金及等价物",
        "短期贷款亿元": "短期贷款",
        "长期贷款亿元": "长期贷款",
    }.items():
        item = by_name.get(name)
        if item:
            out[key] = _recent(labels, item.get("values") or [])
    return out


def _attach_evidence(
    facts: dict[str, Any],
    symbol: str,
    *,
    statement: str,
    focus: tuple[str, ...],
) -> None:
    """把诊断信号、当期财报要点、原文段落接进事实包。

    这三项都是「代码先算/先检索」，LLM 只做取舍与归因。任何一步失败都降级，
    不阻断结构化事实；原文缺失时明确标注，不允许模型自行脑补原因。
    """
    signals = detect_divergences(
        facts.get("跨表验证") or {},
        facts.get("关键科目") or [],
        statement=statement,
    )
    facts["异常信号"] = signals
    facts["趋势画像"] = trend_facts(facts.get("关键科目") or [])
    facts["当期财报要点"] = {"available": False, "原因": "未执行抽取"}
    facts["财报原文证据"] = []
    facts["原文检索词"] = []
    period = str(facts.get("报告期") or "")
    if not period:
        facts["说明"] = "报告期缺失，未检索当期财报原文，不得对变化原因作推测。"
        return

    try:
        from ._report_digest import ensure_report_digest

        facts["当期财报要点"] = ensure_report_digest(
            symbol, period, list(focus), refresh=False
        )
    except Exception:  # noqa: BLE001 - 原文要点失败不影响结构化事实
        facts["当期财报要点"] = {
            "available": False, "原因": "当期财报要点抽取失败，未取得原文佐证。",
            "要点": [], "原文引文": [],
        }

    terms = evidence_terms(signals, statement=statement)
    facts["原文检索词"] = terms
    if terms:
        try:
            from ._evidence import retrieve_for_terms

            snippets = retrieve_for_terms(
                symbol, terms, period, max_snippets=10, max_chars=460
            )
            # 原因说明类段落优先于裸数字表格行；不改变内容，只改顺序。
            facts["财报原文证据"] = sorted(
                snippets,
                key=lambda row: -excerpt_quality(str(row.get("text") or "")),
            )[:8]
        except Exception:  # noqa: BLE001
            facts["财报原文证据"] = []

    facts["说明"] = (
        "「异常信号」「趋势画像」由代码从结构化数据计算，可原样引用；"
        "「当期财报要点」「财报原文证据」是逐字核验过的当期原文，引用时须注明来源与报告期；"
        "原文没有解释的变化，只能标注为推断，不得写成公司口径或既定事实。"
    )


def _build_income_facts(symbol: str) -> dict[str, Any]:
    from fundamental.services.balance_breakdown import build_balance_view
    from fundamental.services.cashflow_breakdown import build_cashflow_view
    from fundamental.services.income_breakdown import build_income_view

    view = build_income_view(symbol)
    labels = view.get("labels") or []
    items = _index_items(view)
    key_names = [
        "营业总收入", "营业收入", "毛利", "营业成本", "销售费用", "管理费用",
        "研发费用", "财务费用", "营业利润", "利润总额", "净利润", "归母净利润",
        "扣非归母净利润", "所得税费用", "EBITDA", "经调整EBITDA",
        "折旧与摊销合计（现金流）", "研发开支（财报附注披露）",
    ]
    facts: dict[str, Any] = {
        "标的": symbol,
        "报表": "利润表",
        "币种": view.get("currency"),
        "报告期": view.get("current_period"),
        "分组组成": _sections_view(view, flow=True),
        "关键科目": [
            _item_view(items[name], labels, flow=True)
            for name in key_names
            if name in items and (items[name].get("latest") is not None
                                  or items[name].get("latest_single") is not None)
        ],
        "利润桥（单季）": [
            {
                "环节": step.get("name"),
                "金额亿元": _yi(step.get("value")),
                "方向": step.get("sign"),
            }
            for step in (view.get("single_profit_bridge") or {}).get("steps") or []
        ],
        "跨表验证": {},
        "口径说明": list(view.get("notes") or []),
    }
    cash = build_cashflow_view(symbol)
    balance = build_balance_view(symbol)
    # 三表交叉验证必须齐全：漏掉本表自身序列会让「利润 vs 经营现金流」
    # 「EBITDA vs FCF」等背离规则缺少输入而永远不触发（与资产负债表口径对齐）。
    facts["跨表验证"] = {
        **_cash_cross(cash),
        **_income_cross(view),
        **_balance_cross(balance),
    }
    _attach_evidence(
        facts, symbol, statement="利润表", focus=_INCOME_DIGEST_FOCUS
    )
    # 深度事实：全科目 + 16 期历史 + 全文审计 + 疑点扫描（延迟导入避免循环）
    from ._deep_facts import all_items_view, attach_audit

    facts["全科目历史"] = all_items_view(view, flow=True)
    attach_audit(facts, symbol)
    return facts


def _build_cashflow_facts(symbol: str) -> dict[str, Any]:
    from fundamental.services.balance_breakdown import build_balance_view
    from fundamental.services.cashflow_breakdown import build_cashflow_view
    from fundamental.services.income_breakdown import build_income_view

    view = build_cashflow_view(symbol)
    labels = view.get("labels") or []
    items = _index_items(view)
    key_names = [
        "经营活动现金流量净额", "销售商品提供劳务收到现金", "经营活动现金流入小计",
        "经营活动现金流出小计", "购建长期资产支付的现金", "投资活动现金流量净额",
        "筹资活动现金流量净额", "现金及现金等价物净增加额", "汇率变动对现金的影响",
        "期初现金及现金等价物余额", "期末现金及现金等价物余额",
        "自由现金流（OCF−资本开支）", "自由现金流（公司披露）",
    ]
    facts: dict[str, Any] = {
        "标的": symbol,
        "报表": "现金流量表",
        "币种": view.get("currency"),
        "报告期": view.get("current_period"),
        "分组组成": _sections_view(view, flow=True),
        "关键科目": [
            _item_view(items[name], labels, flow=True)
            for name in key_names
            if name in items and (items[name].get("latest") is not None
                                  or items[name].get("latest_single") is not None)
        ],
        "现金桥（单季）": [
            {
                "环节": step.get("name"),
                "金额亿元": _yi(step.get("value")),
                "方向": step.get("sign"),
            }
            for step in (view.get("single_cash_bridge") or {}).get("steps") or []
        ],
        "对账": list(view.get("section_reconciliation") or []),
        "跨表验证": {},
        "口径说明": list(view.get("notes") or []),
    }
    income = build_income_view(symbol)
    balance = build_balance_view(symbol)
    # 与利润表、资产负债表口径对齐：现金流视图自身序列也必须进入跨表验证，
    # 否则「经营现金流骤降 vs 利润」「资本开支超过经营现金流」规则无法触发。
    facts["跨表验证"] = {
        **_cash_cross(view),
        **_income_cross(income),
        **_balance_cross(balance),
    }
    _attach_evidence(
        facts, symbol, statement="现金流量表", focus=_CASHFLOW_DIGEST_FOCUS
    )
    from ._deep_facts import all_items_view, attach_audit

    facts["全科目历史"] = all_items_view(view, flow=True)
    attach_audit(facts, symbol)
    return facts


def _template(facts: dict[str, Any]) -> str:
    """LLM 不可用时的诊断式回退：只报代码算出的信号与逐字原文。"""
    report = facts.get("报告期") or "-"
    parts = [f"截至 {report}，{facts.get('报表')}跨表诊断（{facts.get('币种') or '-'}）："]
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


def _evidence_excerpts(facts: dict[str, Any]) -> list[dict[str, Any]]:
    """归并两类当期原文，供前端「财报原文摘录」展开区逐条展示与跳转。

    * 当期财报要点引文：逐字核验过的短句，带章节/来源/报告期；
    * 原文检索段落：按信号检索词命中的解释性段落。

    两类都锁定当期，缺则不补；去掉重复片段，控制条数。
    """
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(text: str, source: str, period: str, keywords: str, kind: str) -> None:
        text = str(text or "").strip()
        if not text:
            return
        key = text[:60]
        if key in seen:
            return
        seen.add(key)
        out.append({
            "片段": text,
            "来源": str(source or "-"),
            "期次": str(period or "-"),
            "命中词": str(keywords or ""),
            "类别": kind,
        })

    digest = facts.get("当期财报要点") or {}
    for row in (digest.get("原文引文") or [])[:6]:
        add(
            row.get("原文"),
            row.get("来源") or row.get("章节"),
            row.get("报告期") or facts.get("报告期"),
            row.get("关联科目"),
            "当期要点引文",
        )
    for row in (facts.get("财报原文证据") or [])[:6]:
        add(
            row.get("text"), row.get("source"), row.get("period"),
            row.get("keywords"), "原文检索段落",
        )
    # 全文审计里的不利/前瞻摘录：LLM 可能引用，必须让前端能逐条核对。
    audit = facts.get("全文审计") or {}
    for row in (audit.get("原文摘录") or []):
        if row.get("立场") not in ("negative", "forward"):
            continue
        add(
            row.get("原文"), row.get("来源"), row.get("报告期"),
            row.get("科目"), "全文审计·" + str(row.get("立场")),
        )
    return out[:14]


def _deep_payload(facts: dict[str, Any]) -> dict[str, Any]:
    """构建深度解读 payload：全科目历史 + 全文审计 + 疑点，按预算分层保留。

    用户明确接受更长上下文，因此不砍科目数量；只压缩每个序列的表示
    （去掉空值点、保留 16 期）和审计摘录（负面/前瞻优先）。
    """
    from ._deep_facts import DEEP_RECENT, audit_brief

    digest = facts.get("当期财报要点") or {}
    trimmed_digest = {
        "available": digest.get("available"),
        "原因": digest.get("reason") or digest.get("原因"),
        "要点": (digest.get("要点") or [])[:6],
        "原文引文": (digest.get("原文引文") or [])[:6],
    }
    # 全科目历史：丢掉全空序列，压缩每期表示
    all_items: list[dict[str, Any]] = []
    for item in facts.get("全科目历史") or []:
        series = {
            key: [p for p in (item.get(key) or []) if p.get("值") is not None][-DEEP_RECENT:]
            for key in ("最近累计亿元", "最近单季亿元")
            if item.get(key)
        }
        if not any(series.values()):
            continue
        all_items.append({
            "科目": item.get("科目"),
            "分组": item.get("分组"),
            "最新累计亿元": item.get("最新累计亿元"),
            "最新单季亿元": item.get("最新单季亿元"),
            "同比%": item.get("同比%"),
            "来源": item.get("来源"),
            **series,
        })
    return {
        **facts,
        "当期财报要点": trimmed_digest,
        "财报原文证据": (facts.get("财报原文证据") or [])[:8],
        "全文审计": audit_brief(facts.get("全文审计") or {}, limit=24),
        "全科目历史": all_items,
    }


def _finalize(facts: dict[str, Any], prompt_name: str, token_key: str) -> dict[str, Any]:
    template = _template(facts)
    excerpts = _evidence_excerpts(facts)
    if not has_live_llm():
        return {"text": template, "source": "template", "财报原文摘录": excerpts}
    system = load_prompt(prompt_name)
    # 紧凑输出省约 1 万 token，把预算留给分析与原文
    payload = json.dumps(_deep_payload(facts), ensure_ascii=False, default=str)
    try:
        result = chat(
            [ChatMessage("system", system), ChatMessage("user", payload)],
            max_tokens=_max_tokens(token_key, 3600),
        )
        text = result.content.strip()
    except (LlmError, LlmConfigError):
        text = ""
    return (
        {"text": text, "source": "llm", "财报原文摘录": excerpts}
        if text else
        {"text": template, "source": "template", "财报原文摘录": excerpts}
    )


def _generate(symbol: str, refresh: bool, *, builder, cache_path, prompt_name, token_key,
              empty_hint: str) -> dict[str, Any]:
    ttl_days = float(load_settings().get("narrative.cache_ttl_days", 10))
    if not refresh:
        cached = _read_cache(cache_path(symbol), ttl_days)
        if cached and cached.get("schema") == _DIAGNOSTIC_SCHEMA:
            return cached
    facts = builder(symbol)
    if not facts.get("分组组成"):
        return {
            "symbol": symbol,
            "text": empty_hint,
            "source": "template",
            "generated_at": _now(),
            "schema": _DIAGNOSTIC_SCHEMA,
        }
    output = _finalize(facts, prompt_name, token_key)
    output["symbol"] = symbol
    output["generated_at"] = _now()
    output["schema"] = _DIAGNOSTIC_SCHEMA
    _write_cache(cache_path(symbol), output)
    return output


def generate_income_breakdown_narrative(symbol: str, refresh: bool = False) -> dict[str, Any]:
    """利润表分组解读；LLM 优先、模板回退，带本地缓存。"""
    return _generate(
        symbol, refresh,
        builder=_build_income_facts,
        cache_path=_income_breakdown_cache_path,
        prompt_name="income_breakdown_narrative",
        token_key="income_breakdown",
        empty_hint="暂无足够的利润表数据生成解读，请先同步财报数据。",
    )


def generate_cashflow_breakdown_narrative(symbol: str, refresh: bool = False) -> dict[str, Any]:
    """现金流量表分组解读；LLM 优先、模板回退，带本地缓存。"""
    return _generate(
        symbol, refresh,
        builder=_build_cashflow_facts,
        cache_path=_cashflow_breakdown_cache_path,
        prompt_name="cashflow_breakdown_narrative",
        token_key="cashflow_breakdown",
        empty_hint="暂无足够的现金流量表数据生成解读，请先同步财报数据。",
    )
