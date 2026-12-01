"""从阿里巴巴最新年度业绩公告解析分部收入 / 经调整 EBITA 的两年序列。

口径背景（关键）：
- 阿里财年截至 3 月 31 日。库内 period 用财年结束年份（FY2026 → "2026"）。
- 2025 年 6 月阿里完成战略重组：淘天 + 饿了么 + 飞猪 合并为「阿里巴巴中国电商集团」，
  菜鸟 / 高德 / 大文娱（虎鲸文娱）重分类至「所有其他」。旧年报（FY2025 及以前）用
  淘天/菜鸟/本地生活/大文娱独立分部口径，与新口径**不可比**。
- 因此只用最新年报（FY2026）披露的新架构表，一次拿到 FY2025 + FY2026 两年（同口径）。
  年报注明「上述报告已根据新报告架构作出更新」，即上年列已按新架构重述，可同年比较。

披露口径（比腾讯更细）：
- 阿里披露分部「收入」与分部「经调整 EBITA」（非 GAAP 分部利润），不披露分部毛利。
- 因此利润口径用「经调整 EBITA」，并在 caliber 明确标注其为非 GAAP；
  经调整 EBITA 有负值分部（国际数字商业、所有其他），占比可为负，属真实披露，不截断。

表格版式（annual_report 公告，txt）：
- 全年收入表锚点：「所示期間內我們按分部劃分的收入明細如下表：」后跟「截至3 月31 日止年度」；
  表头两年（如 2025/2026），每个分部名行后跟 4 个数字（上年、当年、美元、%同比）。
- 全年 EBITA 表锚点：「所示期間內我們按分部劃分的經調整EBITA 明細如下表：」，同样版式。
- 只取四个主要分部：中國電商集團合計 / 國際數字商業集團合計 / 雲智能集團 / 所有其他，
  加「合併收入」与「合併經調整EBITA」作合计，用于复算占比。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# 分部 key → 匹配年报里的锚点行（繁体原文，取"合計"行以避免与子项重复）
_SEGMENTS: dict[str, dict[str, Any]] = {
    "china_commerce": {
        "label": "中国电商集团",
        "revenue_anchor": "阿里巴巴中國電商集團合計",
        "ebita_anchor": "阿里巴巴中國電商集團",
    },
    "international": {
        "label": "国际数字商业集团",
        "revenue_anchor": "阿里國際數字商業集團合計",
        "ebita_anchor": "阿里國際數字商業集團",
    },
    "cloud": {
        "label": "云智能集团",
        "revenue_anchor": "雲智能集團",
        "ebita_anchor": "雲智能集團",
    },
    "all_others": {
        "label": "所有其他",
        "revenue_anchor": "所有其他",
        "ebita_anchor": "所有其他",
    },
}
_SEG_ORDER = ["china_commerce", "international", "cloud", "all_others"]
_SEG_CN = {k: v["label"] for k, v in _SEGMENTS.items()}

# 合计行锚点
_TOTAL_REVENUE_ANCHOR = "合併收入"
_TOTAL_EBITA_ANCHOR = "合併經調整EBITA"


def _clean_lines(text: str) -> list[str]:
    return [line.strip() for line in text.replace("\r\n", "\n").split("\n") if line.strip()]


def _number(token: str) -> float | None:
    token = token.strip().replace(",", "")
    if token.startswith("(") and token.endswith(")"):
        token = "-" + token[1:-1]
    if not re.fullmatch(r"-?\d+(\.\d+)?", token):
        return None
    try:
        return float(token)
    except ValueError:
        return None


def _two_year_values(lines: list[str], anchor_idx: int) -> tuple[float | None, float | None]:
    """从锚点行往后收集数字，取前两个（上年、当年人民币百万元）。跳过美元列与 %。"""
    nums: list[float] = []
    for j in range(anchor_idx + 1, min(anchor_idx + 10, len(lines))):
        token = lines[j]
        # 纯数字或括号负数才算（% 行含 % 会被拒）
        value = _number(token)
        if value is not None:
            nums.append(value)
            if len(nums) == 2:
                break
    prev = nums[0] if len(nums) > 0 else None
    curr = nums[1] if len(nums) > 1 else None
    return prev, curr


def _find_anchor(lines: list[str], text: str, after: int = 0, exact: bool = False) -> int | None:
    for i in range(after, len(lines)):
        line = lines[i]
        if (line == text) if exact else (text in line):
            return i
    return None


def _find_section(lines: list[str], header: str, year_marker: str) -> int | None:
    """定位全年表锚点：header 之后紧跟 year_marker（截至3月31日止年度）。"""
    for i, line in enumerate(lines):
        if header in line:
            # 向后看 1~3 行内是否有"止年度"（排除"止三個月"的季度表）
            window = lines[i + 1:i + 4]
            if any(year_marker in w for w in window):
                return i
    return None


def parse_annual(txt_path: Path, period: str) -> dict[str, Any]:
    """解析单份年报公告，返回 {period, segments:{key:{revenue, ebita}}, total}。"""
    raw = txt_path.read_text(encoding="utf-8", errors="ignore")
    lines = _clean_lines(raw)

    rev_start = _find_section(lines, "所示期間內我們按分部劃分的收入明細如下表", "止年度")
    ebita_start = _find_section(lines, "所示期間內我們按分部劃分的經調整EBITA 明細", "止年度")
    if rev_start is None or ebita_start is None:
        return {}

    # 表头年份（如 2025 / 2026），用于把"上年/当年"落到 period
    header_years = [l for l in lines[rev_start + 1: rev_start + 4] if re.fullmatch(r"20\d{2}", l)]
    if len(header_years) < 2:
        return {}
    prev_year, curr_year = header_years[0], header_years[1]

    result: dict[str, Any] = {
        "period": period, "year_map": {"prev": prev_year, "curr": curr_year},
        "segments": {}, "total": {},
    }

    # 收入：各分部锚点（在收入表区间内找）
    rev_end = ebita_start if ebita_start > rev_start else len(lines)
    seg_rev: dict[str, tuple[float | None, float | None]] = {}
    for key, cfg in _SEGMENTS.items():
        idx = _find_anchor(lines, cfg["revenue_anchor"], after=rev_start, exact=False)
        if idx is None or idx >= rev_end:
            continue
        seg_rev[key] = _two_year_values(lines, idx)
    total_rev_idx = _find_anchor(lines, _TOTAL_REVENUE_ANCHOR, after=rev_start)
    total_rev = _two_year_values(lines, total_rev_idx) if total_rev_idx is not None else (None, None)

    # EBITA：各分部锚点（在 EBITA 表区间内找）
    seg_ebita: dict[str, tuple[float | None, float | None]] = {}
    for key, cfg in _SEGMENTS.items():
        idx = _find_anchor(lines, cfg["ebita_anchor"], after=ebita_start, exact=False)
        if idx is None:
            continue
        seg_ebita[key] = _two_year_values(lines, idx)
    total_ebita_idx = _find_anchor(lines, _TOTAL_EBITA_ANCHOR, after=ebita_start)
    total_ebita = _two_year_values(lines, total_ebita_idx) if total_ebita_idx is not None else (None, None)

    # 汇总成按 period 的序列：prev_year 用元组[0]，curr_year 用元组[1]
    for key in _SEG_ORDER:
        rev = seg_rev.get(key, (None, None))
        ebita = seg_ebita.get(key, (None, None))
        result["segments"][key] = {
            prev_year: {"revenue": rev[0], "ebita": ebita[0]},
            curr_year: {"revenue": rev[1], "ebita": ebita[1]},
        }
    result["total"] = {
        prev_year: {"revenue": total_rev[0], "ebita": total_ebita[0]},
        curr_year: {"revenue": total_rev[1], "ebita": total_ebita[1]},
    }
    return result


def collect(latest_txt: Path, period: str) -> dict[str, Any]:
    """主入口：解析最新年报，产出可直接落盘的两年分部序列。"""
    parsed = parse_annual(latest_txt, period)
    if not parsed:
        return {"ok": False, "reason": "未能定位全年分部收入/EBITA表"}

    year_map = parsed["year_map"]
    years = [year_map["prev"], year_map["curr"]]
    series: dict[str, list[dict[str, Any]]] = {}
    for key in _SEG_ORDER:
        points = []
        for year in years:
            data = parsed["segments"].get(key, {}).get(year, {})
            revenue = data.get("revenue")
            ebita = data.get("ebita")
            total_rev = parsed["total"].get(year, {}).get("revenue")
            if revenue is None:
                continue
            points.append({
                "period": year,
                "value": revenue,
                "unit": "百万元",
                "ebita": ebita,
                "ebita_margin": round(ebita / revenue * 100, 1) if (ebita is not None and revenue) else None,
                "revenue_share": round(revenue / total_rev * 100, 1) if total_rev else None,
            })
        if points:
            series[f"{key}_revenue"] = points

    return {
        "ok": True,
        "period": period,
        "years": years,
        "series": series,
        "total": parsed["total"],
        "segment_labels": _SEG_CN,
        "segment_order": _SEG_ORDER,
        "year_map": year_map,
    }
