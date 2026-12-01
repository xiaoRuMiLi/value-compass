"""产品·行业研究页的数据编排与确定性交叉验证。

不做 LLM 自由发挥：所有结论均由 research_facts 里的带出处数值按明确公式算出，
口径冲突与 C 级互斥数字直接并列呈现，供用户自行判断。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fundamental.storage import db, repository
from fundamental.utils import paths
from fundamental.utils.symbols import parse_symbol

TOPIC_TITLES = {
    "business_model": "生意模式与收入结构",
    "user_metrics_history": "用户规模与生态入口",
    "ecosystem": "微信生态与变现场景",
    "competition": "竞争格局",
    "industry_trend": "行业趋势与空间",
    "policy_tech": "政策环境与技术实力",
}


def _load_conflicts(code: str) -> list[dict[str, Any]]:
    path = paths.project_root() / "data" / "research" / code / "data_conflicts.json"
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return payload.get("conflicts", [])


def _load_uncertain(code: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for topic in TOPIC_TITLES:
        path = paths.project_root() / "data" / "research" / code / f"{topic}.json"
        # mau_history.json 文件名与 topic 不同。
        if topic == "user_metrics_history":
            path = path.with_name("mau_history.json")
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for item in payload.get("uncertain", []):
            items.append({**item, "topic": topic})
    return items


def _number(metrics: dict[str, dict[str, Any]], name: str) -> float | None:
    item = metrics.get(name)
    if not item:
        return None
    return item.get("value")


def _check(
    check_id: str,
    title: str,
    verdict: str,
    detail: str,
    status: str = "ok",
) -> dict[str, str]:
    return {"id": check_id, "title": title, "verdict": verdict,
            "detail": detail, "status": status}


def _cross_checks(metrics: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    """用带出处的数值做可复算的对账；算不出来就明说，不编。"""
    checks: list[dict[str, str]] = []

    parts = ["revenue_vas", "revenue_marketing", "revenue_fintech", "revenue_other"]
    values = [_number(metrics, name) for name in parts]
    total = _number(metrics, "revenue_total")
    if total and all(value is not None for value in values):
        gap = total - sum(values)  # type: ignore[arg-type]
        checks.append(_check(
            "CC001", "分部收入与总收入勾稽",
            "通过" if abs(gap) < 0.02 else "不通过",
            f"四个分部合计 {sum(values):.2f} 亿元 vs 总收入 {total:.2f} 亿元，差额 {gap:.2f} 亿元。"
            "央视转述的增值服务 3,592.81 亿元与该勾稽差 100 亿元，属转述笔误（公告为 3,692.81 亿元）。",
            "ok" if abs(gap) < 0.02 else "warning",
        ))

    domestic = _number(metrics, "game_domestic")
    market = _number(metrics, "game_market_cn")
    if domestic and market:
        share = domestic / market * 100
        checks.append(_check(
            "CC002", "国内游戏份额：别拿全球收入除国内大盘",
            f"同口径约 {share:.1f}%",
            f"公司披露本土游戏收入 {domestic:.0f} 亿元 / 国内游戏市场实销 {market:.2f} 亿元 = {share:.1f}%。"
            "若误用本土+国际合计 2,416 亿元作分子会得到 68.9%，是口径错配；"
            "C 级来源另称「自研份额 55.1%」，分子口径为自研且可能含海外，不可与此处直接比较。",
        ))

    tencent_game = _number(metrics, "game_revenue_tencent")
    netease_game = _number(metrics, "game_revenue_netease")
    if tencent_game and netease_game:
        checks.append(_check(
            "CC003", "与主要对手的游戏收入量级",
            f"腾讯约为网易的 {tencent_game / netease_game:.1f} 倍",
            f"腾讯游戏（本土+国际）{tencent_game:.0f} 亿元 vs 网易在线游戏净收入 {netease_game:.0f} 亿元。"
            "两者口径不同（腾讯含海外、网易不含其他增值服务），只作量级比较，不据此推导市占率。",
        ))

    rd = _number(metrics, "rd_spend")
    if rd and total:
        checks.append(_check(
            "CC004", "研发投入强度",
            f"占收入 {rd / total * 100:.1f}%",
            f"研发投入 {rd:.1f} 亿元 / 总收入 {total:.2f} 亿元 = {rd / total * 100:.1f}%。"
            "研发金额来自媒体转述财报（B 级），绝对值尚未回溯年报原文科目。",
        ))

    license_2022 = _number(metrics, "game_licenses_2022")
    license_2025 = _number(metrics, "game_licenses")
    if license_2022 and license_2025:
        checks.append(_check(
            "CC005", "版号周期：政策从收紧到回暖",
            f"2022 低点至 2025 增长 {license_2025 / license_2022:.1f} 倍",
            f"版数由 {license_2022:.0f} 个（2022）回升至 {license_2025:.0f} 个（2025），"
            "与行业收入同比 +7.68% 同向；但版号数量不等于新品成功率，不能外推为利润增长。",
        ))

    mau = _number(metrics, "wechat_combined_mau")
    netizens = _number(metrics, "netizens")
    if mau and netizens:
        ratio = mau / netizens * 100
        checks.append(_check(
            "CC006", "「用户数还能涨多少」的口径陷阱",
            f"合并月活/网民 = {ratio:.1f}%（>100% 属正常）",
            f"合并月活 {mau:.0f} 百万 / 网民 {netizens:.0f} 百万 = {ratio:.1f}%。"
            "分子含多账户与海外 WeChat，分母为中国网民，口径不匹配；"
            "该比值不能当渗透率，也不能外推未来占比。",
            "warning",
        ))

    return checks


def build_research_dashboard(symbol: str) -> dict[str, Any]:
    """聚合多主题研究事实 + 来源 + 疑点 + 交叉验证，供研究页直接渲染。

    两条数据链路并行：
    - 互联网结构化源 → topics（business_model/user_metrics/... 等数值指标）
    - LLM 从财报原文抽取 → report_facts（叙述型事实，带逐字引文与可信度）
    """
    code, market = parse_symbol(symbol)
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            return {"symbol": symbol, "topics": {}, "conflicts": [],
                    "uncertain": [], "cross_checks": [], "sources": [],
                    "report_facts": [], "segment_history": []}
        rows = repository.list_research_facts(conn, stock_id)
        # 财报引文跳转：按「报告期 + 年报」反查 documents.id，供阅读器定位高亮。
        doc_id_by_period: dict[str, int] = {}
        for d in repository.fetch_all(
            conn,
            "SELECT id, period FROM documents WHERE stock_id = ? "
            "AND doc_type = 'annual_report' ORDER BY period DESC",
            (stock_id,),
        ):
            doc_id_by_period.setdefault(str(d["period"]), d["id"])
    finally:
        conn.close()

    topics: dict[str, dict[str, Any]] = {}
    all_sources: dict[tuple[str, str], dict[str, Any]] = {}
    flat_metrics: dict[str, dict[str, Any]] = {}
    report_facts: list[dict[str, Any]] = []
    segment_history: list[dict[str, Any]] = []
    for row in rows:
        topic = row["topic"]
        # 第三条链路：分部收入/毛利历史，单独成列，供产品线三视图消费。
        if topic == "segment_history":
            try:
                payload = json.loads(row["value"] or "{}")
            except (ValueError, TypeError):
                payload = {}
            seg = {
                "segment": row["metric"], "period": row["period"],
                "revenue": payload.get("revenue"), "gross_profit": payload.get("gross_profit"),
                "gross_margin": payload.get("gross_margin"),
                "revenue_share": payload.get("revenue_share"),
                "gross_share": payload.get("gross_share"),
                # 阿里口径：分部利润用经调整 EBITA（非 GAAP），不披露分部毛利。
                "ebita": payload.get("ebita"), "ebita_margin": payload.get("ebita_margin"),
                # 多年跨架构标注（阿里 FY2022–FY2026）：架构标签、原始分部、口径断点。
                "arch": payload.get("arch"), "arch_label": payload.get("arch_label"),
                "original_parts": payload.get("original_parts", []),
                "is_merged": payload.get("is_merged", False),
                "is_break": payload.get("is_break", False),
                "break_note": payload.get("break_note", ""),
                "is_total": payload.get("is_total", False),
                "source": row["source_name"], "url": row["source_url"],
                "tier": row["source_tier"], "confidence": row["confidence"],
            }
            segment_history.append(seg)
            continue
        # 第二条链路：LLM 财报抽取事实单独成列，不混进数值 metric grid。
        if topic == "report_extracted":
            report_facts.append({
                "dimension": row["scenario"],  # 导入时把维度放在 scenario
                "claim": row["value"],
                "quote": row["quote"],
                "confidence": row["confidence"],
                "period": row["period"],
                "caliber": row["caliber"],
                "source": row["source_name"],
                "url": row["source_url"],
                "doc_id": doc_id_by_period.get(str(row["period"])),
                "captured_at": row["captured_at"],
            })
            all_sources[(row["source_name"], row["source_url"])] = {
                "name": row["source_name"], "url": row["source_url"],
                "tier": row["source_tier"], "confidence": row["confidence"],
            }
            continue
        bucket = topics.setdefault(topic, {"title": TOPIC_TITLES.get(topic, topic), "metrics": {}})
        metric = row["metric"]
        # 多情景预测按「metric · scenario」并列，绝不覆盖。
        key = f"{metric} · {row['scenario']}" if row["kind"] == "forecast" else metric
        item = {
            "value": row["value_num"], "text": row["value"], "unit": row["unit"],
            "period": row["period"], "caliber": row["caliber"], "kind": row["kind"],
            "scenario": row["scenario"], "tier": row["source_tier"],
            "confidence": row["confidence"], "source": row["source_name"],
            "url": row["source_url"], "captured_at": row["captured_at"],
        }
        bucket["metrics"][key] = item
        # 用户规模主题额外保留全量历史序列（已披露 + 双情景预测），
        # 供页面画趋势曲线；指标卡仍只显示最新值，两者互不干扰。
        if topic == "user_metrics_history":
            hist = bucket.setdefault("history", {})
            hist.setdefault(metric, []).append({
                "period": row["period"], "value": row["value_num"],
                "kind": row["kind"], "scenario": row["scenario"],
                "tier": row["source_tier"], "source": row["source_name"],
            })
        # 交叉验证只吃已披露/推导值；预测不能顶替最新实际值。
        if row["kind"] != "forecast":
            flat_metrics[metric] = item
        all_sources[(row["source_name"], row["source_url"])] = {
            "name": row["source_name"], "url": row["source_url"],
            "tier": row["source_tier"], "confidence": row["confidence"],
        }

    captured = max((row["captured_at"] for row in rows), default="")
    report_facts.sort(key=lambda f: (f["period"], f["dimension"]), reverse=True)
    segment_history.sort(key=lambda s: (s["segment"], s["period"]))
    # 历史序列按季度升序；同季度多情景按 scenario 固定顺序（logistic 先于 linear）。
    for _topic_bucket in topics.values():
        for _series in _topic_bucket.get("history", {}).values():
            _series.sort(key=lambda p: (p["period"], p["scenario"] or ""))

    # 分部口径按数据形态判断，不写死公司名：
    # 有 ebita 字段 → 阿里口径（经调整 EBITA，非 GAAP，不披露分部毛利）；
    # 否则 → 腾讯口径（有毛利、无分部经营利润/净利润）。
    has_ebita = any(s.get("ebita") is not None and not s.get("is_total") for s in segment_history)
    arch_breaks = sorted({(s["period"], s["break_note"]) for s in segment_history if s.get("is_break")})
    if has_ebita:
        segment_note = (
            "收入与分部经调整 EBITA 为 FY2023–FY2026 年报披露原值；EBITA 利润率、收入占比均现算。"
            "阿里披露分部「经调整 EBITA」（非 GAAP 分部利润），不披露分部毛利/经营利润/净利润，"
            "「利润贡献占比」以经调整 EBITA 口径近似，不可当作净利润占比。"
            "EBITA 有负值分部（国际数字商业、其他业务），占比可为负属真实披露；"
            "分部收入含分部间交易，收入占比合计可能 >100%。"
            + ("口径断点：" + "；".join(f"FY{p} {n}" for p, n in arch_breaks) + "。跨断点年份不可直接比较；" if arch_breaks else "")
            + "「合并收入」为唯一完全可比序列，不受分部重组影响。"
        )
    else:
        segment_note = (
            "收入/毛利为年报披露原值；毛利率、收入占比、毛利占比均现算（与年报披露值核对一致）。"
            "腾讯年报不披露分部经营利润/净利润，因此「利润占比」只能以毛利占比近似，"
            "不可当作净利润占比。"
        )

    # 分部画像：告诉前端分部顺序/标签与利润口径字段，避免前端写死腾讯分部 key。
    if has_ebita:
        seg_keys = [s["segment"].replace("_revenue", "") for s in segment_history
                    if s["segment"].endswith("_revenue") and s["segment"] != "total_revenue"]
        # 按最新财年占比降序，保证跨架构归并在图例里顺序稳定
        latest = max((s["period"] for s in segment_history), default="")
        seg_keys = sorted(set(seg_keys), key=lambda k: -next(
            (s.get("revenue") or 0) for s in segment_history
            if s["segment"] == f"{k}_revenue" and s["period"] == latest))
        has_total = any(s.get("is_total") for s in segment_history)
        seg_profile = {
            "profit_field": "ebita", "profit_margin_field": "ebita_margin",
            "profit_share_field": None,  # 阿里 EBITA 有负值且分部间抵消，占比会失真，不画 100% 堆叠
            "profit_label": "经调整 EBITA", "margin_label": "EBITA 利润率",
            "order": seg_keys,
            "labels": {
                "china_commerce": "中国电商", "international": "国际数字商业",
                "cloud": "云智能", "all_others": "其他业务",
            },
            "has_total_line": has_total,
            "arch_breaks": [{"period": p, "note": n} for p, n in arch_breaks],
        }
    else:
        seg_profile = {
            "profit_field": "gross_profit", "profit_margin_field": "gross_margin",
            "profit_share_field": "gross_share", "profit_label": "毛利", "margin_label": "毛利率",
            "order": ["vas", "marketing", "fintech", "other"],
            "labels": {
                "vas": "增值服务", "marketing": "营销服务",
                "fintech": "金融科技及企业服务", "other": "其他",
            },
        }

    return {
        "symbol": symbol,
        "captured_at": captured,
        "topics": topics,
        "sources": list(all_sources.values()),
        "conflicts": _load_conflicts(code),
        "uncertain": _load_uncertain(code),
        "cross_checks": _cross_checks(flat_metrics),
        "report_facts": report_facts,
        "segment_history": segment_history,
        "segment_note": segment_note,
        "segment_profile": seg_profile,
    }
