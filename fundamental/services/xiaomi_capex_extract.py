"""从小米集团业绩公告 MD&A「资本开支」表抽取单季资本开支。

小米财报不披露「自由现金流」句式（腾讯会写「本季自由现金流 X 亿元」），
因此需要按国际惯例 FCF = 经营现金流 − 资本开支 逐期推导。本模块只负责
从财报原文抽出**资本开支**这一半，OCF 差分与相减由回填脚本/analysis 完成。

资本开支表有两种列结构：
- 业绩公告（annual/q1/q3）：含「截至…止三个月」，第一列为当季单季值，
  第二列为上一季单季值。年报从 2024 起另附「止年度」全年列（取前两列即可）。
- 中期报告（semi）：含「截至…止六个月」，第一列为本半年累计值。

口径注意：2021-2023 年「總計」含「長期投資的支出」，2024 起改为纯分部
资本开支（手机×AIoT + 智能电动汽车）。按各期披露的「總計」原样取，不调整；
口径差异在回填脚本的 caliber 说明里标注。

解析原则（与 segment_extract_xiaomi 一致）：
1. 只认 MD&A 里后接「總計」的资本开支表，避开附注的「資本承擔」。
2. 数字取「總計」行后的连续百万元数值，单位 ×1e6 转元。
3. 只读 text，不读文件 / DB / 配置，不调 LLM。
"""

from __future__ import annotations

import re
from typing import Any

# 「總計」行后连续数字（百万元，允许千分位与小数）
_RE_TOTAL_NUM = re.compile(r"^[\d,]+(?:\.\d+)?$")
_RE_CAPEX_ANCHOR = re.compile(r"(?:^|\n)\s*資本開支\s*\n")


def _clean_lines(text: str) -> list[str]:
    return [line.strip() for line in text.replace("\r\n", "\n").split("\n")]


def _unit_multiplier(head_text: str) -> float:
    """表头单位 → 元的乘数：2018-2019 用「人民幣千元」，2020 起「人民幣百萬元」。"""
    if "千元" in head_text:
        return 1_000.0
    return 1_000_000.0  # 默认百万元


def _to_yuan(token: str, multiplier: float = 1_000_000.0) -> float | None:
    """原文数值 → 元（按表头单位归一化）。失败返回 None，不返回 0。"""
    try:
        return float(token.replace(",", "")) * multiplier
    except (ValueError, TypeError):
        return None


def parse_capex_table(raw: str, doc_type: str) -> dict[str, Any]:
    """解析单份财报原文的资本开支表。

    Args:
        raw: 财报 txt 全文。
        doc_type: annual_report / q1_report / q3_report / semi_report。

    Returns:
        {
          "available": bool,
          "kind": "quarter" | "half",   # 单季表 / 半年累计表
          "values_yuan": [float | None, ...],  # 按列序，第一列=当期，第二列=上期
          "quote": str,   # 用于溯源的原文片段
          "note": str,
        }
    """
    out: dict[str, Any] = {
        "available": False, "kind": "", "values_yuan": [], "quote": "", "note": "",
    }
    lines = _clean_lines(raw)

    # 定位 MD&A 资本开支表：逐行找「資本開支」锚点，在其后若干行内找「總計」
    anchor_idxs = [i for i, ln in enumerate(lines) if ln == "資本開支"]
    if not anchor_idxs:
        out["note"] = "未找到资本开支表锚点"
        return out

    chosen: list[str] | None = None
    for idx in anchor_idxs:
        chunk = lines[idx : idx + 60]
        try:
            total_idx = next(i for i, ln in enumerate(chunk) if ln == "總計")
        except StopIteration:
            continue
        head = "\n".join(chunk[: total_idx + 1])
        # 排除附注中的「資本承擔」表：其表头多为「已訂約但尚未產生的資本開支」
        if "資本承擔" in head or "已訂約" in head:
            continue
        chosen = chunk
        break

    if chosen is None:
        out["note"] = "未找到含總計的资本开支表"
        return out

    total_idx = next(i for i, ln in enumerate(chosen) if ln == "總計")
    # 「總計」后紧跟的数字行（跳过空行由 _clean_lines 已处理）
    nums: list[str] = []
    for ln in chosen[total_idx + 1 : total_idx + 8]:
        if _RE_TOTAL_NUM.match(ln):
            nums.append(ln)
        elif nums:
            break  # 数字段结束

    # 判别单季/半年口径与单位：早年（2018-2019）资本开支表用「人民幣千元」，
    # 2020 起用「人民幣百萬元」，不区分会把千元放大 1000 倍。
    head_text = "\n".join(chosen[: total_idx + 1])
    is_half = "止六個月" in head_text or "止六个月" in head_text
    kind = "half" if (doc_type == "semi_report" or is_half) else "quarter"
    multiplier = _unit_multiplier(head_text)

    out["values_yuan"] = [_to_yuan(n, multiplier) for n in nums[:4]]
    out["kind"] = kind
    out["quote"] = "\n".join(chosen[total_idx : total_idx + 1 + len(nums)])
    out["available"] = any(v is not None for v in out["values_yuan"])
    if not out["available"]:
        out["note"] = "總計行后未取到数字"
    return out


def parse_all_capex(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """把多份文档的资本开支表汇总为按报告期的单季 CapEx 映射（元）。

    Args:
        docs: 每项含 doc_type / period / raw / source_url。

    Returns:
        {
          "single_quarter": {"YYYY-MM-DD": yuan, ...},
          "half_cumulative": {"YYYY-MM-DD": yuan, ...},
          "sources": {"YYYY-MM-DD": source_url, ...},
          "quotes": {"YYYY-MM-DD": quote, ...},
          "notes": [str, ...],
        }
    """
    single: dict[str, float] = {}
    half: dict[str, float] = {}
    sources: dict[str, str] = {}
    quotes: dict[str, str] = {}
    notes: list[str] = []

    def put(target: dict[str, float], date: str, value: float | None, doc: dict[str, Any]) -> None:
        if value is None:
            return
        # 同一报告期多来源时保留先到者（正文业绩公告优先），并记录冲突
        if date in target and abs(target[date] - value) > 1:
            notes.append(f"{date} 资本开支多来源不一致：{target[date]:.0f} vs {value:.0f}，保留先到者")
            return
        target[date] = value
        url = doc.get("source_url")
        if url:
            sources[date] = url
        q = doc.get("_quote")
        if q:
            quotes[date] = q

    for doc in docs:
        doc_type = str(doc.get("doc_type", ""))
        period = str(doc.get("period", ""))
        raw = doc.get("raw", "")
        if not period.isdigit() or not raw:
            continue
        year = int(period)
        parsed = parse_capex_table(raw, doc_type)
        if not parsed["available"]:
            notes.append(f"{doc_type} {year}: {parsed['note']}")
            continue
        vals = parsed["values_yuan"]
        enriched = dict(doc)
        enriched["_quote"] = parsed["quote"]

        if parsed["kind"] == "half":
            # 半年报：第一列=本半年累计（如 2026H1）
            put(half, f"{year}-06-30", vals[0] if vals else None, enriched)
            continue

        # 业绩公告：第一列=当季单季
        mmdd = {"annual_report": "12-31", "q1_report": "03-31", "q3_report": "09-30"}.get(doc_type)
        if mmdd:
            put(single, f"{year}-{mmdd}", vals[0] if vals else None, enriched)
        # 第二列=上一季单季（q3 公告的第二列即 Q2，年报第二列即 Q3）
        if len(vals) > 1 and vals[1] is not None:
            if doc_type == "q3_report":
                put(single, f"{year}-06-30", vals[1], enriched)
            elif doc_type == "annual_report":
                put(single, f"{year}-09-30", vals[1], enriched)

    # 用半年累计回退补 Q1/Q2：已知其中一个单季时，另一个 = 半年累计 − 已知单季
    for date, cum in half.items():
        year, mm = date[:4], date[5:7]
        q1_key, q2_key = f"{year}-03-31", f"{year}-06-30"
        if q1_key in single and q2_key not in single:
            put(single, q2_key, round(cum - single[q1_key], 2), {"source_url": sources.get(date, "")})
        elif q2_key in single and q1_key not in single:
            put(single, q1_key, round(cum - single[q2_key], 2), {"source_url": sources.get(date, "")})

    return {
        "single_quarter": single,
        "half_cumulative": half,
        "sources": sources,
        "quotes": quotes,
        "notes": notes,
    }
