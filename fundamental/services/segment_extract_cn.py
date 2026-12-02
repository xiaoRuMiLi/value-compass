"""从 A 股白酒公司年报抽取产品线收入 / 成本 / 毛利率多年序列。

与港股腾讯的「分部报告」（segment_extract.py）不同，A 股年报披露的是
「主营业务分产品情况」营业收入构成表：
- 五粮液：酒类 → 五粮液产品 / 其他酒产品；
- 贵州茅台：酒类 → 茅台酒 / 其他系列酒。
并给出营业收入、营业成本、毛利率（占收入 10% 以上明细表）。

解析原则（与 segment_extract.py 一致）：
1. 锚点取最后一个「主营业务分产品情况」/「分产品」/「By product category」。
2. 产品名可能拆行（英文尤甚），累积标签行直到遇到金额行再归一；
   部分年报（茅台 2025）为「一行多列」排版，需按行内数字串解析。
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
    ("maotai", ("茅台酒", "moutai")),
    ("series_liquor", ("其他系列酒", "系列酒", "其他系列", "series liquor")),
    ("liquor", ("酒类", "liquor products")),
]
_CNY_KEYS = ("wly", "other_liquor", "maotai", "series_liquor", "liquor")
_STOP_LINES = {
    "分地区", "分销售模式", "分行业", "By operating segment", "By region",
    "By sales model", "主营业务分行业", "主营业务分地区情况", "主营业务分销售模式情况",
    "2、经销商数量情况", "3、经销客户的主要结算方式",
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


# 一行多列排版：标签 + 连续金额/百分比 token（金额可带千分位与小数）
_INLINE_TOKEN = re.compile(r"-?\(?[\d,]+(?:\.\d+)?\)?%?")


def _inline_numbers(line: str) -> list[str]:
    """从「茅台酒 146,499,906,480.49 9,484,757,825.54 93.53 0.39 ...」提取数字串。"""
    return [m.group(0) for m in _INLINE_TOKEN.finditer(line)]


def _match_key(parts: list[str]) -> str | None:
    """把可能拆行的标签归一到产品线 key（兼容中文拆行中间的空格）。"""
    joined = " ".join(parts).lower()
    compact = joined.replace(" ", "")
    for key, needles in _LABEL_KEYS:
        if any(n.lower() in joined or n.lower().replace(" ", "") in compact for n in needles):
            return key
    return None


def parse_product_lines(text: str, year: int) -> dict[str, Any]:
    """解析带成本毛利率的「分产品」明细表，返回当年各产品线收入/毛利/毛利率。

    兼容三种排版：
    - 五粮液竖排（标签 + 独占行的数字串，数字带 % 后缀）；
    - 茅台 2021–2024 竖排（数字独占行、毛利率为纯数字）；
    - 茅台 2025 一行多列（标签 + 同一行数字串）。

    返回 {"year": int, "method": str, "segments": {key: {...}}}；
    key 取 wly / other_liquor / maotai / series_liquor / liquor；金额单位：元。
    """
    lines = _clean_lines(text)
    # 锚点候选：独立「分产品」/「主营业务分产品情况」/英文表头；
    # 须选「含产品标签」的那一段，跳过成本构成表等后续「分产品」标题。
    anchors: list[int] = []
    for i, line in enumerate(lines):
        if line == "分产品" or "By product category" in line or line == "主营业务分产品情况":
            anchors.append(i)
    if not anchors:
        return {}

    def _harvest(start: int, limit: int) -> dict[str, dict[str, float | None]]:
        found: dict[str, dict[str, float | None]] = {}
        pending: list[str] = []
        idx = start
        while idx < len(lines) and idx < start + limit:
            line = lines[idx]
            if line in _STOP_LINES:
                # 「主营业务分地区情况」等是表结束标志；但「酒类」「分行业」可能只是表内表头
                break
            nums_inline = _inline_numbers(line)
            # 一行多列：标签与数字同一行（排除独占一行的纯数字）
            if (len(nums_inline) >= 3 and not _is_amount(line)
                    and not _is_percent(line)):
                label = re.sub(r"-?\(?[\d,]+(?:\.\d+)?\)?%?", "", line).strip()
                key = _match_key([label] if label else pending)
                if key and _is_amount(nums_inline[0]) and _is_amount(nums_inline[1]):
                    revenue = _number(nums_inline[0])
                    cost = _number(nums_inline[1])
                    margin = _number(nums_inline[2].rstrip("%")) if len(nums_inline) > 2 else None
                    if revenue is not None and key not in found:
                        found[key] = {
                            "revenue": revenue, "cost": cost,
                            "gross_profit": revenue - cost if cost is not None else None,
                            "gross_margin": margin,
                        }
                pending = []
                idx += 1
                continue
            # 竖排数字：连续金额/百分比行归为一组
            if _is_amount(line) or _is_percent(line):
                nums: list[str] = []
                j = idx
                while j < len(lines) and len(nums) < 6:
                    ln = lines[j]
                    inline = _inline_numbers(ln)
                    # 独占一行的纯金额/百分比；或一行多列（如 2023 酒类 收入+成本同行）
                    if _is_amount(ln) or _is_percent(ln):
                        nums.append(ln)
                    elif len(inline) >= 2 and _is_amount(inline[0]) and _is_amount(inline[1]):
                        nums.extend(inline[:4])
                    else:
                        break
                    j += 1
                key = _match_key(pending)
                if key and len(nums) >= 3 and _is_amount(nums[0]) and _is_amount(nums[1]):
                    revenue = _number(nums[0])
                    cost = _number(nums[1])
                    # 毛利率优先取带 % 的单元格；否则取第三个数字（表头已标%）
                    margin = next((_number(n.rstrip("%")) for n in nums if _is_percent(n)), None)
                    if margin is None:
                        margin = _number(nums[2]) if len(nums) > 2 else None
                    if revenue is not None and key not in found:
                        found[key] = {
                            "revenue": revenue, "cost": cost,
                            "gross_profit": revenue - cost if cost is not None else None,
                            "gross_margin": margin,
                        }
                    pending = []
                idx = j
                continue
            # 标签行（排除纯页码、yyy 年年度报告、x / yyy 页码）
            if line and not re.fullmatch(r"\d{1,3}", line) and not re.match(r"^\d{4}\s*年年度报告$", line):
                pending.append(line)
                if len(pending) > 5:
                    pending = pending[-5:]
            idx += 1
        return found

    # 选解析产品线最多的锚点段（避开「成本构成」等假表）
    best: dict[str, dict[str, float | None]] = {}
    for anchor in anchors:
        found = _harvest(anchor + 1, 95)
        if len(found) > len(best):
            best = found
    if not best:
        return {}
    return {"year": year, "method": "annual_report_product_detail", "segments": best}


def _total_revenue(text: str) -> float | None:
    """取营业总收入：优先利润表「一、营业总收入」，再退分行业/英文口径。"""
    lines = _clean_lines(text)
    # 第一轮：利润表主表（最权威，取本期列）
    for i, line in enumerate(lines):
        if line.startswith("一、营业总收入"):
            nums = _inline_numbers(line)
            if nums and _is_amount(nums[0]) and _number(nums[0]) and _number(nums[0]) > 1e8:
                return _number(nums[0])  # 第一列为本期，第二列为上年同期
            if line == "一、营业总收入":
                for j in range(i + 1, min(i + 8, len(lines))):
                    nums = _inline_numbers(lines[j])
                    if nums and _is_amount(nums[0]) and _number(nums[0]) and _number(nums[0]) > 1e8:
                        return _number(nums[0])
    # 第二轮：英文 Operating revenue / 中文营业总收入独占行
    for i, line in enumerate(lines):
        if "Operating revenue (RMB)" in line or line == "营业总收入":
            for j in range(i + 1, min(i + 6, len(lines))):
                if _is_amount(lines[j]) and _number(lines[j]) and _number(lines[j]) > 1e8:
                    return _number(lines[j])
    # 第三轮兜底：分行业表（五粮液）
    for i, line in enumerate(lines):
        if line == "分行业" or line == "By operating segment":
            for j in range(i + 1, min(i + 8, len(lines))):
                if _is_amount(lines[j]) and _number(lines[j]) and _number(lines[j]) > 1e8:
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
        segments = parsed["segments"]
        # 酒类汇总：优先用年报披露值；茅台部分年份分产品表无酒类汇总行，
        # 用两个子项之和代码算出（标 derived），供前端占比分母与勾稽使用。
        if "liquor" not in segments:
            subs = [segments[k]["revenue"] for k in ("maotai", "series_liquor") if k in segments]
            if len(subs) == 2:
                segments["liquor"] = {
                    "revenue": sum(subs),
                    "cost": None, "gross_profit": None, "gross_margin": None,
                }
        elif "maotai" in segments and "series_liquor" in segments:
            liquor_rev = segments["liquor"].get("revenue") or 0
            sub_sum = segments["maotai"]["revenue"] + segments["series_liquor"]["revenue"]
            if liquor_rev <= 0 or abs(liquor_rev - sub_sum) > sub_sum * 0.02:
                # 解析到的酒类汇总异常（如误抓成本行），以子项之和为准
                segments["liquor"]["revenue"] = sub_sum
        merged[year] = {
            "segments": segments,
            "total_revenue": total,
            "method": parsed["method"],
        }
    return {"years": merged}
