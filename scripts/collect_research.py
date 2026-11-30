"""把 data/research/<code>/*.json 的研究事实导入 research_facts 表。

用法：
    .venv/Scripts/python.exe scripts/collect_research.py --symbol 00700.HK --topic user_metrics_history

设计约束（见 RESEARCH_SOURCES.md §5）：
- 只导入 JSON 中已登记来源的事实；无出处的数字一律跳过，绝不写 0 或推测值。
- 历史值与模型预测分开：kind=observed / forecast，预测再按 scenario 分列。
- 幂等：按 (stock_id, topic, metric, period, source_url, scenario) 覆盖，不新增重复行。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from fundamental.models import ResearchConfidence, ResearchFact, ResearchFactKind
from fundamental.storage import db, repository
from fundamental.utils import paths
from fundamental.utils.symbols import parse_symbol

# 主题 → 结构化文件名；新增主题时在此登记，避免调用方猜路径。
TOPIC_FILES = {
    "user_metrics_history": "mau_history.json",
    "business_model": "business_model.json",
    "ecosystem": "ecosystem.json",
    "competition": "competition.json",
    "industry_trend": "industry_trend.json",
    "policy_tech": "policy_tech.json",
}

CONFIDENCE_BY_TIER = {
    "A": ResearchConfidence.HIGH,
    "B": ResearchConfidence.MEDIUM_HIGH,
    "C": ResearchConfidence.MEDIUM,
}


def _period_in_covers(period: str, covers: str) -> bool:
    """判断期次是否落在来源覆盖范围。

    支持三种写法：YYYYQn 区间（2021Q1-2026Q2）、单点（2026Q3）、
    年份前缀（2025，可匹配 2025 / 2025Q4 / 2025-12-31）。
    """
    if not covers:
        return False
    for token in covers.split(","):
        token = token.strip()
        if "Q" in token and "-" in token:
            start, end = token.split("-", 1)
            # YYYYQn 的字典序与时序一致，可直接比较。
            if start <= period <= end:
                return True
        elif token == period or token in period:
            return True
    return False


def _pick_source(
    payload: dict, period: str, tier: str | None = None, name: str | None = None
) -> dict:
    """按 指定名称 → 期次覆盖 → 级别 的优先级选来源；选不到直接抛错。"""
    sources = payload.get("sources", [])
    if name:
        for source in sources:
            if source["name"] == name:
                return source
        raise ValueError(f"JSON 中没有登记来源「{name}」")
    matched = [s for s in sources if _period_in_covers(period, s.get("covers", ""))]
    if tier:
        by_tier = [s for s in matched if s.get("tier") == tier]
        if by_tier:
            return by_tier[0]
        by_tier = [s for s in sources if s.get("tier") == tier]
        if by_tier:
            return by_tier[0]
        raise ValueError(f"JSON 中没有 tier={tier} 的来源")
    if matched:
        return matched[0]
    raise ValueError(f"期次 {period} 没有登记来源，按铁律跳过入库")


def build_facts(payload: dict, stock_id: int) -> list[ResearchFact]:
    """把结构化研究 payload 展开为逐条事实；不做任何数值推测。"""
    topic = payload["topic"]
    unit = payload.get("unit")
    caliber = payload.get("caliber_note", "")
    captured_at = payload["captured_at"]
    facts: list[ResearchFact] = []

    meta_by_metric = payload.get("metric_meta", {})
    for metric, points in payload.get("series", {}).items():
        meta = meta_by_metric.get(metric, {})
        for point in points:
            period = point["period"]
            source = _pick_source(
                payload, period,
                name=point.get("source") or meta.get("source"),
            )
            value = float(point["value"])
            tier = point.get("tier") or source["tier"]
            facts.append(
                ResearchFact(
                    stock_id=stock_id,
                    topic=topic,
                    metric=metric,
                    value=str(point["value"]),
                    value_num=value,
                    unit=point.get("unit") or meta.get("unit") or unit,
                    period=period,
                    caliber=point.get("caliber") or meta.get("caliber") or caliber,
                    kind=ResearchFactKind.OBSERVED,
                    scenario="",
                    source_name=source["name"],
                    source_url=source["url"],
                    source_tier=tier,
                    confidence=CONFIDENCE_BY_TIER[tier],
                    captured_at=captured_at,
                )
            )

    forecast = payload.get("forecast") or {}
    target = forecast.get("target")
    if target:
        source = _pick_source(payload, "", tier="A")  # 预测基于 A 级官方序列
        method = forecast.get("method", "")
        for scenario in ("logistic", "linear"):
            for point in forecast.get("points", []):
                if scenario not in point:
                    continue
                value = float(point[scenario])
                facts.append(
                    ResearchFact(
                        stock_id=stock_id,
                        topic=topic,
                        metric=target,
                        value=str(value),
                        value_num=value,
                        unit=unit,
                        period=point["period"],
                        caliber=(
                            f"模型预测（{method}），非已披露事实；不确定性随预测期延长而放大。"
                            + caliber
                        ),
                        kind=ResearchFactKind.FORECAST,
                        scenario=scenario,
                        source_name=source["name"],
                        source_url=source["url"],
                        source_tier=source["tier"],
                        # 预测确定性低于已披露事实，按 medium 标记（源本身仍是 A 级）。
                        confidence=ResearchConfidence.MEDIUM,
                        captured_at=captured_at,
                    )
                )

    derived = payload.get("derived") or {}
    if derived.get("computed"):
        try:
            source = _pick_source(payload, "", tier="A")
        except ValueError:
            source = _pick_source(payload, "")
        for item in derived["computed"]:
            meta = meta_by_metric.get(item["metric"], {})
            from_expr = " / ".join(item.get("from", []))
            facts.append(
                ResearchFact(
                    stock_id=stock_id,
                    topic=topic,
                    metric=item["metric"],
                    value=str(item["value"]),
                    value_num=float(item["value"]),
                    unit=meta.get("unit") or unit,
                    period=str(item.get("period") or payload.get("series", {}).get("revenue_total", [{}])[0].get("period", "")),
                    caliber=f"由 {from_expr} 计算；{derived.get('note', '')}",
                    kind=ResearchFactKind.DERIVED,
                    source_name=source["name"],
                    source_url=source["url"],
                    source_tier=source["tier"],
                    confidence=ResearchConfidence.MEDIUM,
                    captured_at=captured_at,
                )
            )

    # 渗透率比值暂不入库：JSON 的 sources 未登记分母（人口/网民）出处，
    # 且该比值因口径含多账户而 >100%，不满足「出处三要素」。详见 mau_history.md §六。
    return facts


def import_topic(symbol: str, topic: str, json_path: Path | None = None) -> int:
    code, market = parse_symbol(symbol)
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"股票 {symbol} 不在库中，请先运行 fetch_data")
        path = json_path or (
            paths.project_root() / "data" / "research" / code / TOPIC_FILES[topic]
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        facts = build_facts(payload, stock_id)
        if not facts:
            raise SystemExit(f"{path} 没有可入库的事实")
        for fact in facts:
            repository.save_research_fact(conn, fact)
        conn.commit()
        return len(facts)
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="导入互联网研究事实到 research_facts")
    parser.add_argument("--symbol", default="00700.HK", help="股票代码，如 00700.HK")
    parser.add_argument("--topic", default="user_metrics_history", choices=list(TOPIC_FILES))
    parser.add_argument("--all", action="store_true", help="导入全部已登记主题")
    parser.add_argument("--json", type=Path, default=None, help="覆盖默认 JSON 路径")
    args = parser.parse_args()
    topics = list(TOPIC_FILES) if args.all else [args.topic]
    for topic in topics:
        count = import_topic(args.symbol, topic, args.json if len(topics) == 1 else None)
        print(f"已导入 research_facts：{args.symbol} / {topic} 共 {count} 条")


if __name__ == "__main__":
    main()
