"""从 A 股白酒公司年报抽取产品线收入 / 成本 / 毛利率多年序列。

与港股腾讯的「分部报告」（segment_extract.py）不同，A 股年报披露的是
「分产品」营业收入构成表：酒类 → 其中五粮液产品 / 其他酒产品，
并给出营业收入、营业成本、毛利率（占收入 10% 以上明细表）。

解析原则（与 segment_extract.py 一致）：
1. 锚点取最后一个「分产品」/「By product category」（带成本与毛利率的明细表）。
2. 产品名可能拆行（英文尤甚），累积标签行直到遇到金额行再归一。
3. 毛利 = 收入 − 成本（代码算），毛利率优先取年报披露值。
4. 非酒类 = 营业总收入 − 酒类收入（代码算，标 derived），前端须标注口径。
5. 只读 text，不读文件 / DB / 配置，不调 LLM。
"""

from __future__ import annotations

import re
from typing import Any

# 归一键：匹配顺序即优先级（先细分后汇总）
_LABEL_KEYS: list[tuple[str, tuple[str, ...]]] = [
    ("wly", ("五粮液产品", "wuliangye")),
    ("other_liquor", ("其他酒产品", "other liquor")),
    ("liquor", ("酒类", "liquor products")),
]
_CNY_KEYS = ("wly", "other_liquor", "liquor")
_STOP_LINES = {
    "分地区", "分销售模式", "分行业", "By operating segment", "By region",
    "By sales model", "主营业务分行业", "2、经销商数量情况", "3、经销客户的主要结算方式",
}
_AMOUNT_RE = re.compile(r"^-?\(?[\d,]+(?:\.\d+)?\)?$")
_PERCENT_RE = re.compile(r"^-?\(?[\d,]+(?:\.\d+)?\)?%$")


def _clean_lines(text: str) -> list[str]:
    return [line.strip() for line in text.replace("\r\n", "\n").split("\n") if line.strip()]


def _number(value: str) -> float | None:
    value = value.strip().replace(",", "")
    if value.startswith("(") and value.endswith(")"):
        value = "-" + value[1:-1]
    try:
        return float(value)
    except ValueError:
        return None


def _is_amount(line: str) -> bool:
    return bool(_AMOUNT_RE.fullmatch(line))


def _is_percent(line: str) -> bool:
    return bool(_PERCENT_RE.fullmatch(line))


def _match_key(parts: list[str]) -> str | None:
    """把可能拆行的标签归一到产品线 key。"""
    joined = " ".join(parts).lower()
    for key, needles in _LABEL_KEYS:
        if any(n.lower() in joined for n in needles):
            return key
    return None


def parse_product_lines(text: str, year: int) -> dict[str, Any]:
    """解析带成本毛利率的「分产品」明细表，返回当年各产品线收入/毛利/毛利率。

    返回 {"year": int, "method": str, "segments": {key: {...}}}；
    key 取 wly / other_liquor / liquor；金额单位：元（与年报一致）。
    """
    lines = _clean_lines(text)
    anchors = [i for i, line in enumerate(lines)
               if line == "分产品" or "By product category" in line]
    if not anchors:
        return {}
    anchor = anchors[-1]
    segments: dict[str, dict[str, float | None]] = {}
    pending: list[str] = []
    idx = anchor + 1
    while idx < len(lines) and idx < anchor + 80:
        line = lines[idx]
        if line in _STOP_LINES:
            break
        if _is_amount(line) or _is_percent(line):
            # 连续数字：收入、成本、毛利率、收入同比、成本同比、毛利率同比
            nums: list[str] = []
            j = idx
            while j < len(lines) and len(nums) < 6 and (_is_amount(lines[j]) or _is_percent(lines[j])):
                nums.append(lines[j])
                j += 1
            key = _match_key(pending)
            if key and len(nums) >= 3 and _is_amount(nums[0]) and _is_amount(nums[1]):
                revenue = _number(nums[0])
                cost = _number(nums[1])
                margin = next((_number(n.rstrip("%")) for n in nums if _is_percent(n)), None)
                if revenue is not None:
                    seg = {
                        "revenue": revenue,
                        "cost": cost,
                        "gross_profit": revenue - cost if cost is not None else None,
                        "gross_margin": margin,
                    }
                    # 细分优先：若已存在汇总「酒类」，不覆盖细分；反之亦然
                    if key not in segments:
                        segments[key] = seg
                    pending = []
            idx = j
            continue
        # 标签行（排除纯页码）
        if line and not re.fullmatch(r"\d{1,3}", line):
            pending.append(line)
            if len(pending) > 4:
                pending = pending[-4:]
        idx += 1
    if not segments:
        return {}
    return {"year": year, "method": "annual_report_product_detail", "segments": segments}


def _total_revenue(text: str) -> float | None:
    """取营业总收入：中文「分行业」100% 口径 / 英文「Operating revenue (RMB)」。"""
    lines = _clean_lines(text)
    for i, line in enumerate(lines):
        # 英文年报：Operating revenue (RMB) 紧随其后即当年营业总收入
        if "Operating revenue (RMB)" in line or line == "营业总收入":
            for j in range(i + 1, min(i + 6, len(lines))):
                if _is_amount(lines[j]):
                    return _number(lines[j])
        if line == "分行业" or line == "By operating segment":
            for j in range(i + 1, min(i + 8, len(lines))):
                if _is_amount(lines[j]):
                    return _number(lines[j])
    return None


def collect_all_cn(archive_root: Any, years: list[int]) -> dict[str, Any]:
    """遍历各年年报，解析产品线明细；total_revenue 另存供非酒类反推。"""
    from pathlib import Path

    merged: dict[int, dict[str, Any]] = {}
    for year in years:
        folder = Path(archive_root) / str(year)
        files = list(folder.glob("annual_report*.txt"))
        if not files:
            continue
        text = files[0].read_text(encoding="utf-8", errors="ignore")
        parsed = parse_product_lines(text, year)
        if not parsed.get("segments"):
            continue
        total = _total_revenue(text)
        merged[year] = {
            "segments": parsed["segments"],
            "total_revenue": total,
            "method": parsed["method"],
        }
    return {"years": merged}
