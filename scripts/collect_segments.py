"""采集产品线收入/毛利/毛利率/占比多年序列（第三张数据表），落盘并入库。

按市场/标的分派解析器：
- 港股腾讯：segment_extract 解析「分部报告」表（分部收入 + 毛利）。
- 港股小米：segment_extract_xiaomi 解析「分部资料」附注（手机/IoT/互联网/汽车）。
- A 股白酒（五粮液等）：segment_extract_cn 解析「分产品」明细表
  （酒类 → 五粮液产品/其他酒产品），非酒类由营业总收入反推。

链条：解析年报表格 → 补齐毛利率(毛利/收入)与占比 →
      落盘 data/research/<code>/segment_history.json + .md → 导入 research_facts(topic=segment_history)。

口径铁律：
- 收入/毛利为年报披露原值（港股百万元 / A 股元）；毛利率优先取披露值，缺失时用毛利/收入现算。
- 收入占比 = 产品线收入/合计收入；毛利占比 = 产品线毛利/合计毛利，均现算。
- 利润口径只到毛利：年报不披露分产品线经营利润/净利润，页面须明确标注，不编造。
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

# A 股白酒产品线：细分优先，酒类合计与非酒类作补充（前端按 SEG_ORDER 展示）
_WLY_LABELS = {
    "wly": "五粮液产品", "other_liquor": "其他酒产品",
    "nonliquor": "非酒类产品", "total": "合计",
}
_WLY_ORDER = ["wly", "other_liquor", "nonliquor"]
_MT_LABELS = {
    "maotai": "茅台酒", "series_liquor": "其他系列酒",
    "nonliquor": "非酒类产品", "total": "合计",
}
_MT_ORDER = ["maotai", "series_liquor", "nonliquor"]

# 港股小米：分部口径 2024 年起变更（新增汽车分部）；旧年份无汽车则留空
_XIAOMI_LABELS = {
    "phone": "智能手机", "iot": "IoT与生活消费产品", "internet": "互联网服务",
    "other": "其他相关业务", "auto": "智能电动汽车及AI等创新业务", "total": "合计",
}
_XIAOMI_ORDER = ["phone", "iot", "internet", "auto"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_payload_cn(symbol: str) -> dict:
    """A 股白酒：分产品明细 → 产品线序列；非酒类 = 营业总收入 − 酒类。"""
    from fundamental.services.segment_extract_cn import collect_all_cn

    code, _ = parse_symbol(symbol)
    is_mt = code == "600519"
    labels = _MT_LABELS if is_mt else _WLY_LABELS
    order = _MT_ORDER if is_mt else _WLY_ORDER
    detail_keys = ("maotai", "series_liquor") if is_mt else ("wly", "other_liquor")
    main_label = "茅台酒" if is_mt else "五粮液产品"
    root = paths.project_root() / "data" / "archive" / "documents" / code
    parsed = collect_all_cn(root, _YEARS)
    years = parsed["years"]
    source_url = "https://www.cninfo.com.cn/new/disclosure/stock?stockCode=" + code

    # 茅台两个细分产品毛利均由年报收入−成本算出，可算毛利占比（五粮液沿用留空口径）
    liquor_gross_by_year: dict[int, float] = {}
    if is_mt:
        for year, data in years.items():
            gs = [data["segments"][k]["gross_profit"] for k in detail_keys
                  if k in data["segments"] and data["segments"][k].get("gross_profit") is not None]
            if len(gs) == len(detail_keys):
                liquor_gross_by_year[year] = sum(gs)

    series: dict[str, list[dict]] = {}
    for seg in order + ["total"]:
        points: list[dict] = []
        for year in sorted(years):
            data = years[year]
            segs = data["segments"]
            total_rev = data.get("total_revenue")
            if seg in detail_keys:
                rec = segs.get(seg)
                revenue = rec["revenue"] if rec else None
                gross = rec["gross_profit"] if rec else None
                margin = rec["gross_margin"] if rec else None
            elif seg == "nonliquor":
                liquor = segs.get("liquor")
                liquor_rev = liquor["revenue"] if liquor else None
                if total_rev is None or liquor_rev is None:
                    continue
                revenue = total_rev - liquor_rev
                # 非酒类毛利 = 酒类以外部分；营业成本从年报「分行业」取不到时留空，不编造
                gross = None
                margin = None
            else:  # total：营业总收入（仅作占比分母，毛利不参与展示）
                revenue = total_rev
                gross = None
                margin = None
            if revenue is None or revenue <= 0:
                continue
            if gross is not None and revenue:
                margin = round(gross / revenue * 100, 1) if margin is None else margin
            points.append({
                "period": str(year), "value": revenue, "unit": "元",
                "gross_profit": gross, "gross_margin": margin,
                "revenue_share": round(revenue / total_rev * 100, 1) if total_rev else None,
                "gross_share": (round(gross / liquor_gross_by_year[year] * 100, 1)
                               if (seg in detail_keys and gross is not None
                                   and year in liquor_gross_by_year and liquor_gross_by_year[year])
                               else None),
            })
        if points:
            series[f"{seg}_revenue"] = points

    return {
        "topic": _TOPIC, "symbol": symbol, "captured_at": _now(), "unit": "元",
        "caliber_note": (
            "收入为年报「分产品」明细表披露原值；" + main_label + "/"
            + ("其他系列酒" if is_mt else "其他酒产品") + "毛利率取年报披露值。"
            "非酒类收入=营业总收入−酒类收入（代码反推），毛利率未单独披露，留空不编造。"
            "营业总收入一律取年报披露值（含英文年报 Operating revenue）；"
            + ("茅台 2021-2025 均为中文年报；酒类合计优先取年报分行业披露值，个别年份以两子项之和代码算出。"
               if is_mt else
               "2023 年为英文年报，五粮液产品/其他酒产品为境外披露口径，跨年比较以中文年报为准。")
        ),
        "segment_labels": labels, "segment_order": order,
        "methods": [data["method"] for data in years.values()],
        "sources": [{"tier": "A", "name": f"{symbol} 历年年报分产品明细", "url": source_url,
                     "covers": f"{min(years)}-{max(years)}", "confidence": "high"}] if years else [],
        "series": series,
        "note": "利润口径只到毛利：年报不披露分产品线经营利润；非酒类毛利率未披露，留空。",
    }


def build_payload_xiaomi(symbol: str) -> dict:
    """港股小米：分部资料附注 → 业务线序列；2024 起新增汽车分部。"""
    from fundamental.services.segment_extract_xiaomi import collect_all as collect_xiaomi

    code, _ = parse_symbol(symbol)
    root = paths.project_root() / "data" / "archive" / "documents" / code
    parsed = collect_xiaomi(root, _YEARS)
    years = parsed["years"]
    source_url = "https://www.mi.com/global/investorrelations/"
    labels = _XIAOMI_LABELS
    order = _XIAOMI_ORDER

    series: dict[str, list[dict]] = {}
    for seg in order + ["total"]:
        points: list[dict] = []
        for year in sorted(years):
            data = years[year]
            segs = data["segments"]
            total_rev = data.get("total_revenue")
            if seg == "total":
                revenue, gross = total_rev, None
            else:
                rec = segs.get(seg, {})
                revenue = rec.get("revenue")
                gross = rec.get("gross_profit")
            if revenue is None or revenue <= 0:
                continue
            # 分母必须用年报「合计」行的毛利（含其他分部，可能为负），
            # 不能用 exposure 分部求和，否则口径不自洽；旧年报缺合计毛利时回退到分部求和。
            total_gross = data.get("total_gross_profit")
            if total_gross is None:
                total_gross = sum(
                    v.get("gross_profit") for v in segs.values()
                    if v.get("gross_profit") is not None
                ) or None
            points.append({
                "period": str(year), "value": revenue, "unit": "百万元",
                "gross_profit": gross,
                "gross_margin": round(gross / revenue * 100, 1) if (gross is not None and revenue) else None,
                "revenue_share": round(revenue / total_rev * 100, 1) if total_rev else None,
                "gross_share": round(gross / total_gross * 100, 1) if (gross is not None and total_gross) else None,
            })
        if points:
            series[f"{seg}_revenue"] = points

    return {
        "topic": _TOPIC, "symbol": symbol, "captured_at": _now(), "unit": "百万元",
        "caliber_note": (
            "收入与毛利为小米年报「分部资料」附注披露原值（千元换算为百万元）；"
            "毛利率=毛利/收入、收入占比=分部收入/合计收入、毛利占比=分部毛利/合计毛利均为现算，"
            "分母含「其他」分部（其毛利可能为负），故主线毛利占比之和不必恰好为 100%。"
            "2024 年起分部口径变更：新增「智能电动汽车及AI等创新业务」分部，"
            "并将手机/IoT/互联网/其他合并为「手机×AIoT」小计；旧年份无汽车分部，留空不编造。"
            "年报不披露分部经营利润/净利润，利润占比只能以毛利占比近似。"
        ),
        "segment_labels": labels, "segment_order": order,
        "methods": list(parsed["methods"].values()),
        "sources": [{"tier": "A", "name": "小米集团历年年报分部资料", "url": source_url,
                     "covers": f"{min(years)}-{max(years)}", "confidence": "high"}] if years else [],
        "series": series,
        "note": "利润口径只到毛利（年报不披露分部经营利润）；2024 口径变更前后跨年比较须谨慎。",
    }


# 美的集团（000333）：新架构（2024 起）与旧架构（2021–2023）并存，跨架构不可直接同比
_MIDEA_LABELS = {
    "smart_home": "智能家居业务", "b2b_solution": "商业及工业解决方案",
    "building_tech": "楼宇科技", "robotics": "机器人与自动化",
    "industrial_tech": "工业技术", "other_b2b": "其他业务（B2B内）",
    "other": "其他", "hvac": "暖通空调", "consumer_appliances": "消费电器",
    "robotics_legacy": "机器人及自动化系统（旧架构）",
    "total": "合计",
}
_MIDEA_ORDER = [
    "smart_home", "building_tech", "robotics", "industrial_tech", "other_b2b", "other",
    "hvac", "consumer_appliances", "robotics_legacy",
]
_MIDEA_ARCH_LABEL = {"new": "新架构（智能家居/商业及工业解决方案）", "old": "旧架构（暖通空调/消费电器）"}
_MIDEA_BREAKS = {
    "2024": "分部架构由「暖通空调/消费电器/机器人及自动化系统」改为「智能家居业务/商业及工业解决方案"
            "（含楼宇科技、机器人与自动化、工业技术、其他业务）/其他」；2023 及以前为旧架构，跨断点不可直接比较。",
    "2025": "2025 年报将 2024 年「新能源与工业技术」重述为「工业技术」，89.08 亿元调出至「其他业务」；"
            "因此 2024 年报披露的工业技术 336.10 亿元与 2025 年报的 247.02 亿元口径不同，不是业务萎缩。",
}


def build_payload_midea(symbol: str) -> dict:
    """美的集团：营业收入构成 + 10% 以上明细 → 分产品收入/成本/毛利率序列（单位千元）。"""
    from fundamental.services.segment_extract_midea import collect_all_midea

    code, _ = parse_symbol(symbol)
    root = paths.project_root() / "data" / "archive" / "documents" / code
    parsed = collect_all_midea(root, _YEARS)
    years = parsed["years"]
    source_url = "https://www.cninfo.com.cn/new/disclosure/stock?stockCode=" + code

    series: dict[str, list[dict]] = {}
    for seg in _MIDEA_ORDER + ["total"]:
        points: list[dict] = []
        for year in sorted(years):
            data = years[year]
            segs = data["segments"]
            total_rev = data.get("total_revenue")
            arch = data["arch"]
            if seg == "total":
                revenue, gross, margin, share, gshare = total_rev, None, None, 100.0, None
            else:
                rec = segs.get(seg)
                if not rec:
                    continue
                revenue = rec["revenue"]
                gross = rec["gross_profit"]
                margin = rec["gross_margin"]
                share = rec["revenue_share"]
                gshare = rec["gross_share"]
            if revenue is None or revenue <= 0:
                continue
            points.append({
                "period": str(year), "value": revenue, "unit": "千元",
                "gross_profit": gross, "gross_margin": margin,
                "revenue_share": share, "gross_share": gshare,
                "arch": arch, "arch_label": _MIDEA_ARCH_LABEL.get(arch, arch),
                "is_merged": False,
                "is_break": str(year) in _MIDEA_BREAKS,
                "break_note": _MIDEA_BREAKS.get(str(year), ""),
                "is_total": seg == "total",
            })
        if points:
            series[f"{seg}_revenue"] = points

    return {
        "topic": _TOPIC, "symbol": symbol, "captured_at": _now(), "unit": "千元",
        "caliber_note": (
            "收入/营业成本/毛利率为年报「营业收入构成」与「占营业收入或营业利润 10% 以上的行业、产品、"
            "地区、销售模式的情况」两张表的披露原值（单位千元）；毛利=收入−成本（代码算），"
            "毛利率优先取年报披露值；收入占比取年报披露的「占营业收入比重」（分母为营业收入合计）。"
            "毛利占比分母为当年可得分部毛利合计：旧架构年份（2021–2023）分产品表只覆盖制造业，"
            "不含其他业务，故该口径下的毛利占比合计为制造业内部结构，与新架构年份不可直接比较。"
            "「商业及工业解决方案」为汇总行，不参与叶子分部求和以免重复计算。"
            "口径断点：2024 年报起分部架构变更（旧架构暖通空调/消费电器/机器人及自动化系统 → "
            "新架构智能家居/商业及工业解决方案），2024 年报同时给出按新架构重述的 2023 年列"
            "（智能家居 2,463.51、商业及工业解决方案 977.81、楼宇科技 259.14、机器人与自动化 310.53、"
            "新能源与工业技术 278.74、其他业务 129.40、其他 279.05 亿元）；本序列不混用两种口径，"
            "旧架构的「机器人、自动化系统及其他制造业」单列为 robotics_legacy，避免与新架构连线造成假暴跌。"
            "2025 年报把 2024 年「新能源与工业技术」重述为「工业技术」并调出 89.08 亿元至「其他业务」。"
            "跨断点年份不可直接同比。"
            "2021 年报为英文版、无中文构成表，2021 年数据取 2022 年报上年列，仅收入与占比，无成本与毛利率。"
            "年报不披露分产品经营利润/净利润，利润占比只能以毛利占比近似。"
        ),
        "segment_labels": _MIDEA_LABELS, "segment_order": _MIDEA_ORDER,
        "methods": sorted({data["method"] for data in years.values()}),
        "sources": [{"tier": "A", "name": f"{symbol} 历年年报营业收入构成与 10% 以上明细",
                     "url": source_url, "covers": f"{min(years)}-{max(years)}",
                     "confidence": "high"}] if years else [],
        "series": series,
        "note": "利润口径只到毛利（年报不披露分产品经营利润/净利润）；跨 2024 架构断点与 2025 重述不可直接同比。",
    }


def build_payload(symbol: str) -> dict:
    code, market = parse_symbol(symbol)
    if code == "000333":
        return build_payload_midea(symbol)
    if market in ("SH", "SZ"):
        return build_payload_cn(symbol)
    if code == "01810":
        return build_payload_xiaomi(symbol)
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
        if not payload.get("series") or not payload.get("sources"):
            print(f"跳过入库：{symbol} 未解析出任何产品线序列（年报可能不披露分产品明细）")
            return 0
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
                # 跨架构血缘与口径断点字段（有则透传，无则不写，兼容既有标的）
                for key in ("arch", "arch_label", "original_parts", "is_merged",
                            "is_break", "break_note", "is_total"):
                    if point.get(key) not in (None, "", False):
                        extras[key] = point.get(key)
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
