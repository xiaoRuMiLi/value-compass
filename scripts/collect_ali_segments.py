"""采集阿里 FY2022–FY2026 分部收入 / 经调整 EBITA 历史，落盘并入库 research_facts。

数据源：库内 FY2023–FY2026 四份年度业绩公告的「分部收入」与「按分部划分的
经调整 EBITA」原文表格（一手，A 级）。每份年报给当年+上年，共覆盖 5 个财年。

口径铁律（详见 fundamental/services/ali_segment_history.py）：
- 金额一律取该年年报披露原值，不改写/不重述/不插值；旧分部按业务血缘归到 4 大业务群。
- 三套架构（旧/过渡/新）不可直接比较：每个数据点带 arch 架构标签、original_parts 原始分部名，
  前端在架构切换年（FY2023/FY2025）画断点，禁止把跨架构变化解读为业务增长。
- 同一财年两份年报都披露时，优先取较新年报的重述列（更接近当前架构）。
- 合并收入（total_revenue）是唯一完全可比线，不受重组影响，单独成序列。
- 阿里披露「经调整 EBITA」（非 GAAP），不披露分部毛利，EBITA 负值属真实披露不截断。

用法：
    .venv/Scripts/python.exe scripts/collect_ali_segments.py --symbol 09988.HK
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from fundamental.models import ResearchConfidence, ResearchFact, ResearchFactKind, ResearchSourceTier
from fundamental.services.ali_segment_history import GROUP_LABELS, GROUPS, parse_all
from fundamental.storage import db, repository
from fundamental.utils import paths
from fundamental.utils.symbols import parse_symbol

_TOPIC = "segment_history"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _all_annuals(symbol: str) -> list[dict]:
    conn = db.init_db()
    try:
        code, market = parse_symbol(symbol)
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            return []
        rows = conn.execute(
            "SELECT id, period, local_path, source_url, title FROM documents "
            "WHERE stock_id = ? AND doc_type = 'annual_report' "
            "ORDER BY period DESC, id DESC", (stock_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def build_payload(symbol: str) -> dict:
    docs = _all_annuals(symbol)
    if not docs:
        raise SystemExit("未找到阿里年度业绩公告（含 txt），请先归档年报")
    txt_map = {str(d["period"]): Path(d["local_path"][:-4] + ".txt") for d in docs
               if d.get("local_path")}
    res = parse_all(txt_map)
    if not res.get("ok"):
        raise SystemExit("分部解析失败：未能从年报定位全年分部收入表")

    years = res["years"]
    newest = docs[0]
    source_url = newest.get("source_url") or "https://www.alibabagroup.com/en-US/ir-financial-reports"
    caliber_note = (
        "收入为阿里 FY2023–FY2026 年报分部报告披露原值（百万元），覆盖 FY2022–FY2026；"
        "旧分部按业务血缘归到 4 大业务群（中国电商/国际/云/其他），"
        "每个数据点标注 arch 架构与 original_parts 原始分部名，FY2023/FY2025 为口径断点。"
        "利润口径为「经调整 EBITA」（非 GAAP，阿里不披露分部毛利），EBITA 利润率与收入占比均现算。"
        "合并收入（total_revenue）为唯一完全可比序列。" 
        "EBITA 有负值分部，占比可为负属真实披露；分部收入含分部间交易，收入占比合计可能 >100%。"
    )
    series: dict[str, list[dict]] = {}
    for seg in GROUPS:
        pts = res["series"].get(f"{seg}_revenue", [])
        if pts:
            series[f"{seg}_revenue"] = pts

    return {
        "topic": _TOPIC,
        "symbol": symbol,
        "captured_at": _now(),
        "unit": "百万元",
        "caliber_note": caliber_note,
        "segment_labels": GROUP_LABELS,
        "segment_order": list(GROUPS),
        "profit_label": "经调整 EBITA",
        "profit_is_gaap": False,
        "years": years,
        "total": {p["period"]: {"revenue": p["value"], "ebita": p["ebita"]}
                  for p in res["total_revenue"]},
        "total_revenue": res["total_revenue"],
        "arch_breaks": res["arch_breaks"],
        "sources": [{
            "tier": "A", "name": "阿里 FY2023–FY2026 财年业绩公告分部报告",
            "url": source_url, "covers": ",".join(years), "confidence": "high",
        }],
        "series": series,
        "note": "5 年跨三套架构，跨断点年份不可直接比较；利润口径为经调整 EBITA（非 GAAP）。",
    }


def _write_md(payload: dict, out_dir: Path) -> None:
    labels = payload["segment_labels"]
    lines = [
        "# 阿里分部收入 / 经调整 EBITA 历史（FY2022–FY2026，跨三套架构）", "",
        "数据来源：阿里 FY2023–FY2026 年度业绩公告「分部报告」原文表格（一手，A 级）。", "",
        payload["caliber_note"], "",
        "## 口径断点（跨年不可直接比较）", "",
    ]
    for year, note in payload["arch_breaks"].items():
        lines.append(f"- **FY{year}**：{note}")
    lines += ["", "## 分部收入（百万元）与占比", "",
              "| 财年 | 架构 | " + " | ".join(f"{labels[s]}" for s in payload["segment_order"]) + " | 合并收入 |",
              "|---|---|" + "---|" * (len(payload["segment_order"]) + 1)]
    years = payload["years"]
    rev = payload["series"]
    total = payload["total"]
    arch_by_year = {p["period"]: p["arch"] for p in payload["total_revenue"]}
    for year in years:
        row = [year, arch_by_year.get(year, "-")]
        for seg in payload["segment_order"]:
            pts = {p["period"]: p for p in rev.get(f"{seg}_revenue", [])}
            p = pts.get(year)
            row.append(f"{p['value']:,.0f}" if p and p["value"] is not None else "-")
        t = total.get(year, {}).get("revenue")
        row.append(f"{t:,.0f}" if t else "-")
        lines.append("| " + " | ".join(row) + " |")

    lines += ["", "## 分部经调整 EBITA（百万元，非 GAAP）与利润率", "",
              "| 财年 | 分部 | EBITA | EBITA 利润率 |", "|---|---|---|---|"]
    for year in years:
        for seg in payload["segment_order"]:
            pts = {p["period"]: p for p in rev.get(f"{seg}_revenue", [])}
            p = pts.get(year)
            if not p or p.get("ebita") is None:
                continue
            lines.append(f"| {year} | {labels[seg]} | {p['ebita']:,.0f} | {p.get('ebita_margin')}% |")
    lines += ["", "## 原始分部（血缘归并依据）", "",
              "每个业务群由以下年报原始分部归并；单一分部即披露原值，多分部为现算加总：", ""]
    for seg in payload["segment_order"]:
        pts = {p["period"]: p for p in rev.get(f"{seg}_revenue", [])}
        for year in years:
            p = pts.get(year)
            if not p:
                continue
            parts = " + ".join(f"{x['name']}({x['value']:,.0f})" for x in p.get("original_parts", []))
            lines.append(f"- {labels[seg]} FY{year}：{parts}")
    lines += ["", "## 疑点/口径", "",
              "- 分部收入含分部间交易，加总大于合并收入；收入占比以合并收入为分母，合计 >100% 属真实披露。",
              "- 经调整 EBITA 为非 GAAP 指标，有负值分部；不等于经营利润（经营利润还需扣股权激励、摊销及减值等）。",
              "- 三套架构（旧 FY2022-23 / 过渡 FY2023-25 / 新 FY2025-26）不可比，FY2023/FY2025 画断点。",
              "- 合并收入（total_revenue）为唯一完全可比序列，不受分部重组影响。", ""]
    (out_dir / "segment_history.md").write_text("\n".join(lines), encoding="utf-8")


def import_payload(symbol: str, payload: dict) -> int:
    code, market = parse_symbol(symbol)
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"股票 {symbol} 不在库中")
        source = payload["sources"][0]
        captured = payload["captured_at"]
        count = 0

        def _save(metric: str, point: dict, extras: dict) -> None:
            nonlocal count
            value = json.dumps({"revenue": point["value"], **extras}, ensure_ascii=False)
            fact = ResearchFact(
                stock_id=stock_id, topic=_TOPIC, metric=metric,
                value=value, value_num=point["value"], unit=point.get("unit", "百万元"),
                period=point["period"], caliber=payload["caliber_note"],
                kind=ResearchFactKind.OBSERVED, scenario="",
                source_name=source["name"], source_url=source["url"],
                source_tier=ResearchSourceTier.A,
                confidence=ResearchConfidence.HIGH,
                captured_at=captured, quote="年度业绩公告分部报告表格：分部收入/经调整EBITA",
            )
            repository.save_research_fact(conn, fact)
            count += 1

        # 分部序列：带架构标签、原始分部、断点标注
        for seg, points in payload["series"].items():
            for point in points:
                extras = {
                    "ebita": point.get("ebita"),
                    "ebita_margin": point.get("ebita_margin"),
                    "revenue_share": point.get("revenue_share"),
                    "arch": point.get("arch"), "arch_label": point.get("arch_label"),
                    "original_parts": point.get("original_parts", []),
                    "is_merged": point.get("is_merged", False),
                    "is_break": point.get("is_break", False),
                    "break_note": point.get("break_note", ""),
                    "source_doc_period": point.get("source_doc_period"),
                }
                _save(seg, point, extras)

        # 合并收入：唯一完全可比序列，单独入库（前端画参照线）
        for point in payload.get("total_revenue", []):
            extras = {
                "ebita": point.get("ebita"),
                "arch": point.get("arch"), "arch_label": point.get("arch_label"),
                "is_break": point.get("is_break", False),
                "break_note": point.get("break_note", ""),
                "is_total": True,
            }
            _save("total_revenue", point, extras)

        conn.commit()
        return count
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="采集阿里分部收入/经调整EBITA历史并入库")
    parser.add_argument("--symbol", default="09988.HK")
    parser.add_argument("--no-import", action="store_true", help="只落盘，不入库")
    args = parser.parse_args()

    payload = build_payload(args.symbol)
    code = args.symbol.split(".")[0]
    out_dir = paths.project_root() / "data" / "research" / code
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "segment_history.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_md(payload, out_dir)
    print(f"落盘 {out_dir / 'segment_history.json'}：{len(payload['series'])} 个分部序列")
    if not args.no_import:
        count = import_payload(args.symbol, payload)
        print(f"入库 research_facts / {_TOPIC}：{count} 条")


if __name__ == "__main__":
    main()
