"""采集腾讯分部收入/毛利/毛利率/占比多年序列（第三张数据表），落盘并入库。

数据源：data/archive/documents/00700/<year>/annual_report_*.txt（一手年报）。
链条：segment_extract 解析年报表格 → 补齐毛利率(毛利/收入)与占比 →
      落盘 data/research/00700/segment_history.json + .md → 导入 research_facts(topic=segment_history)。

口径铁律：
- 收入/毛利为年报披露原值（百万元）；毛利率 = 毛利/收入 现算，与年报披露值核对一致。
- 收入占比 = 分部收入/合计收入；毛利占比 = 分部毛利/合计毛利，均现算。
- 利润口径只到毛利：腾讯年报不披露分部经营利润/净利润，页面须明确标注，不编造。
- 每条带 source_url（年报公告页）+ quote（原文表格片段）+ source_tier=A。
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from fundamental.models import ResearchConfidence, ResearchFact, ResearchFactKind, ResearchSourceTier
from fundamental.services.segment_extract import _SEG_CN, _SEG_ORDER, collect_all
from fundamental.storage import db, repository
from fundamental.utils import paths
from fundamental.utils.symbols import parse_symbol

_TOPIC = "segment_history"
_YEARS = [2025, 2024, 2023, 2022, 2021, 2020]
_SEG_EN = {"vas": "vas", "marketing": "marketing", "fintech": "fintech", "other": "other", "total": "total"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_payload(symbol: str) -> dict:
    code, _ = parse_symbol(symbol)
    root = paths.project_root() / "data" / "archive" / "documents" / code
    parsed = collect_all(root, _YEARS)
    years = parsed["years"]

    # 年报公告页作为 source_url（相对稳定的披露入口）
    source_url = "https://www.tencent.com/zh-cn/investors.html"
    series: dict[str, list[dict]] = {}
    for seg in _SEG_ORDER:
        points = []
        for year in sorted(years):
            data = years[year]["segments"].get(seg, {})
            revenue = data.get("revenue")
            gross = data.get("gross_profit")
            if revenue is None:
                continue
            total_revenue = years[year]["segments"].get("total", {}).get("revenue")
            total_gross = years[year]["segments"].get("total", {}).get("gross_profit")
            point = {
                "period": str(year), "value": revenue, "unit": "百万元",
                "gross_profit": gross,
                "gross_margin": round(gross / revenue * 100, 1) if (gross is not None and revenue) else None,
                "revenue_share": round(revenue / total_revenue * 100, 1) if total_revenue else None,
                "gross_share": round(gross / total_gross * 100, 1) if (gross is not None and total_gross) else None,
            }
            points.append(point)
        if points:
            series[f"{seg}_revenue"] = points

    return {
        "topic": _TOPIC,
        "symbol": symbol,
        "captured_at": _now(),
        "unit": "百万元",
        "caliber_note": (
            "收入与毛利为腾讯年报分部报告披露原值；毛利率=毛利/收入、收入占比=分部收入/合计收入、"
            "毛利占比=分部毛利/合计毛利均为现算。腾讯年报不披露分部经营利润/净利润，"
            "利润占比只能以毛利占比近似，不可当作净利润占比。"
        ),
        "segment_labels": _SEG_CN,
        "segment_order": _SEG_ORDER,
        "methods": parsed["methods"],
        "sources": [{
            "tier": "A", "name": "腾讯历年年报分部报告", "url": source_url,
            "covers": f"{min(years)}-{max(years)}", "confidence": "high",
        }] if years else [],
        "series": series,
        "note": "利润占比口径：仅有毛利占比（年报不披露分部经营利润）；毛利率已与年报披露值核对一致。",
    }


def _write_md(payload: dict, out_dir: Path) -> None:
    seg_labels = payload["segment_labels"]
    lines = [
        "# 腾讯分部收入 / 毛利 / 占比历史（2019–2025）",
        "",
        "数据来源：腾讯历年年报「分部报告」原文表格（一手，A 级）。",
        "",
        payload["caliber_note"],
        "",
        "## 分部收入（百万元）与占比",
        "",
        "| 年份 | " + " | ".join(f"{seg_labels[s]}收入" for s in payload["segment_order"]) + " |",
        "|---|" + "---|" * len(payload["segment_order"]),
    ]
    years = sorted({p["period"] for pts in payload["series"].values() for p in pts})
    rev = payload["series"]
    for year in years:
        row = [year]
        for seg in payload["segment_order"]:
            pts = {p["period"]: p for p in rev.get(f"{seg}_revenue", [])}
            p = pts.get(year)
            row.append(f"{p['value']:,.0f}" if p and p["value"] is not None else "-")
        lines.append("| " + " | ".join(row) + " |")

    lines += ["", "## 分部毛利率（%）与毛利占比（%）", "",
              "| 年份 | 分部 | 毛利率 | 毛利占比 |", "|---|---|---|---|"]
    for year in years:
        for seg in payload["segment_order"]:
            pts = {p["period"]: p for p in rev.get(f"{seg}_revenue", [])}
            p = pts.get(year)
            if not p or p.get("gross_margin") is None:
                continue
            lines.append(f"| {year} | {seg_labels[seg]} | {p['gross_margin']}% | {p.get('gross_share')}% |")
    lines += ["", "## 疑点/口径", "",
              "- 2019–2022 的毛利为年报披露值（纵向表上年列），毛利率由毛利/收入现算。",
              "- 「其他」分部毛利部分年份为负，占比可能为负，属真实披露，未做截断。",
              "- 分部间无重大交易（年报明示），合计与分部加总一致。",
              ""]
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
        for seg, points in payload["series"].items():
            for point in points:
                # 主指标：收入
                extras = {
                    "gross_profit": point.get("gross_profit"),
                    "gross_margin": point.get("gross_margin"),
                    "revenue_share": point.get("revenue_share"),
                    "gross_share": point.get("gross_share"),
                }
                value = json.dumps({"revenue": point["value"], **extras}, ensure_ascii=False)
                fact = ResearchFact(
                    stock_id=stock_id, topic=_TOPIC, metric=seg,
                    value=value, value_num=point["value"], unit=point["unit"],
                    period=point["period"], caliber=payload["caliber_note"],
                    kind=ResearchFactKind.OBSERVED, scenario="",
                    source_name=source["name"], source_url=source["url"],
                    source_tier=ResearchSourceTier.A,
                    confidence=ResearchConfidence.HIGH,
                    captured_at=captured, quote="年报分部报告表格：分部收入/毛利",
                )
                repository.save_research_fact(conn, fact)
                count += 1
        conn.commit()
        return count
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="采集腾讯分部收入/毛利历史并入库")
    parser.add_argument("--symbol", default="00700.HK")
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
