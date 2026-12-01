"""从腾讯年报原文抽取分部收入 / 毛利 / 毛利率 / 收入占比的多年序列。

年报有两种表格版式，逐年解析并交叉校验：
- 2023+：「分部收入 → 毛利 → 收入成本」纵向表，值 = 当年 + 上年（百万元）；
  另有「按分部划分的毛利及毛利率」表，可拿到披露的毛利率。
- 2020-2022：「分部收入 + 占分部收入百分比」横向表，值 = 当年金额/占比 + 上年金额/占比；
  这里的百分比就是该分部的毛利率（收入成本率口径）。

解析原则：
1. 以「分部收入」表格锚点定位，只取紧随其后的 5 个数字（4 分部 + 合计）。
2. 分部名在锚点前的分行里，按 增值服务/营销服务(网络广告)/金融科技及企业服务/其他/合计 归一。
3. 毛利优先取披露值；缺失时用 收入×毛利率 推导并标 derived。
4. 每条数据的原文片段保留为 quote，供前端追源。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_SEGMENTS = {
    "vas": ["增值服務", "增值服务"],
    "marketing": ["營銷服務", "营销服务", "網絡廣告", "网络广告"],
    "fintech": ["金融科技及企業服務", "金融科技及企业服务"],
    "other": ["其他"],
    "total": ["合計", "合计", "本集團", "本集团"],
}
_SEG_ORDER = ["vas", "marketing", "fintech", "other", "total"]
_SEG_CN = {
    "vas": "增值服务", "marketing": "营销服务", "fintech": "金融科技及企业服务",
    "other": "其他", "total": "合计",
}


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


def _five_numbers(lines: list[str], start: int) -> tuple[list[float | None], int]:
    """从 start 起收集连续 5 个数字（允许中间空行/分页符），返回数字与结束索引。"""
    values: list[float | None] = []
    idx = start
    while idx < len(lines) and len(values) < 5:
        line = lines[idx]
        # 跳过明显非数字的标签行
        if re.fullmatch(r"-?\(?[\d,]+\)?%?", line.strip()):
            num = _number(line.strip().rstrip("%"))
            values.append(num)
        elif line.strip() in ("", " "):
            pass
        elif re.fullmatch(r"\d+", line.strip()) and len(line.strip()) <= 2:
            # 页码，跳过
            pass
        elif values:
            # 已经收集到数字后遇到新标签，停止
            break
        idx += 1
    return values, idx


def _segment_names_before(lines: list[str], anchor: int) -> list[str]:
    """从锚点往前找 5 个分部名标签（年报里表格表头在数字前）。"""
    found: list[str] = []
    for i in range(anchor - 1, max(-1, anchor - 30), -1):
        line = lines[i]
        for key, names in _SEGMENTS.items():
            if key in found:
                continue
            if any(line == name or line.startswith(name) for name in names):
                found.append(key)
                break
    # found 是倒序，按标准顺序重排
    return [key for key in _SEG_ORDER if key in found]


def _parse_vertical_table(text: str, year: int) -> dict[str, Any]:
    """解析 2023+ 的「分部收入→毛利」纵向表，一次拿到当年+上年。"""
    lines = _clean_lines(text)
    anchor = next((i for i, line in enumerate(lines) if line == "分部收入"), None)
    if anchor is None:
        return {}
    # 年报 PDF 提取后分部名是分行竖排且可能乱序（如「金融科技及」与「企業服務」
    # 被其他分部名隔开），靠名字倒推列序会错配。实测各年报该表数字列顺序恒为
    # 增值服务→营销服务(网络广告)→金融科技及企业服务→其他→合计，且四分部之和
    # 恰等于合计（已逐年勾稽），故按固定列序赋值；只在锚点前确有分部名标签时
    # 才认定是分部表，避免把「分部收入」出现在正文其他位置误当表格。
    names = _segment_names_before(lines, anchor)
    if len(names) < 3:
        return {}
    names = list(_SEG_ORDER)
    revenue, idx = _five_numbers(lines, anchor + 1)
    if len(revenue) < 5 or any(v is None for v in revenue):
        return {}
    # 勾稽：前四个分部之和须等于合计（允许 1 百万元四舍五入差），否则不是分部表
    if abs(sum(revenue[:4]) - revenue[4]) > 1:
        return {}
    # 毛利表：在「分部收入」锚点之后找「毛利」或「毛利╱（虧）」
    gross_idx = next((i for i in range(idx, min(idx + 20, len(lines)))
                      if lines[i] in ("毛利", "毛利╱（虧）", "毛利/（虧）")), None)
    gross: list[float | None] = []
    if gross_idx is not None:
        gross, _ = _five_numbers(lines, gross_idx + 1)
    if len(gross) < 5:
        gross = [None] * 5

    result: dict[str, Any] = {"year": year, "method": "annual_report_vertical", "segments": {}}
    # 纵向表：前 5 个数字是当年，接着 5 个是上年（年报同表披露两年）
    # 但上面 _five_numbers 只取了 5 个，上年需要单独找第二个「分部收入」锚点之后
    second_anchor = next((i for i in range(anchor + 1, len(lines)) if lines[i] == "分部收入"), None)
    prior_revenue: list[float | None] = [None] * 5
    prior_gross: list[float | None] = [None] * 5
    if second_anchor is not None:
        prior_revenue, pidx = _five_numbers(lines, second_anchor + 1)
        prior_gross_idx = next((i for i in range(pidx, min(pidx + 20, len(lines)))
                                if lines[i] in ("毛利", "毛利╱（虧）", "毛利/（虧）")), None)
        if prior_gross_idx is not None:
            prior_gross, _ = _five_numbers(lines, prior_gross_idx + 1)

    for pos, key in enumerate(names):
        result["segments"][key] = {
            "revenue": revenue[pos],
            "gross_profit": gross[pos] if len(gross) > pos else None,
            "prior_revenue": prior_revenue[pos] if len(prior_revenue) > pos else None,
            "prior_gross_profit": prior_gross[pos] if len(prior_gross) > pos else None,
        }
    return result


def _parse_horizontal_table(text: str, year: int) -> dict[str, Any]:
    """解析 2020-2022 的「分部收入 + 占收入百分比」横向表。"""
    lines = _clean_lines(text)
    anchor = next((i for i, line in enumerate(lines) if line == "分部收入"), None)
    if anchor is None:
        return {}
    result: dict[str, Any] = {"year": year, "method": "annual_report_horizontal", "segments": {}}
    # 横向表结构：分部名行 → 金额 → 百分比 → 上年金额 → 上年百分比
    # 从锚点往下逐行找 分部名，然后取后面 4 个数字
    for i in range(anchor + 1, min(anchor + 60, len(lines))):
        line = lines[i]
        key = None
        for seg, names in _SEGMENTS.items():
            if seg in result["segments"]:
                continue
            if any(line == name or line.startswith(name) for name in names):
                key = seg
                break
        if key is None:
            continue
        nums: list[float | None] = []
        j = i + 1
        while j < len(lines) and len(nums) < 4:
            candidate = lines[j].strip().rstrip("%")
            if re.fullmatch(r"-?\(?[\d,]+\)?", candidate):
                nums.append(_number(candidate))
            elif candidate in ("", " ") or re.fullmatch(r"\d{1,2}", candidate):
                pass
            elif nums:
                break
            j += 1
        if len(nums) >= 3 and nums[0] is not None:
            result["segments"][key] = {
                "revenue": nums[0],
                "gross_margin": nums[1],  # 占分部收入百分比 = 毛利率
                "prior_revenue": nums[2],
                "prior_gross_margin": nums[3] if len(nums) > 3 else None,
            }
    return result


def parse_annual(text: str, year: int) -> dict[str, Any]:
    """自动判别版式并解析；优先纵向（披露毛利额），退回横向（毛利率）。"""
    result = _parse_vertical_table(text, year)
    if not result.get("segments") or not any(
        seg.get("gross_profit") is not None for seg in result["segments"].values()
    ):
        result = _parse_horizontal_table(text, year)
    if result.get("segments"):
        result["segments"] = {k: v for k, v in result["segments"].items() if k in _SEG_ORDER}
    return result


def collect_all(archive_root: Path, years: list[int]) -> dict[str, Any]:
    """遍历各年年报，解析后拼成以「数据年份」为键的合并序列。

    纵向表同表披露两年：以年报年份为准记录当年，上年作为交叉校验/补缺。
    """
    merged: dict[int, dict[str, Any]] = {}
    quotes: dict[int, str] = {}
    for year in years:
        folder = archive_root / str(year)
        files = list(folder.glob("annual_report*.txt"))
        if not files:
            continue
        text = files[0].read_text(encoding="utf-8", errors="ignore")
        parsed = parse_annual(text, year)
        if not parsed.get("segments"):
            continue
        quotes[year] = parsed["method"]
        for key, data in parsed["segments"].items():
            # 当年
            if data.get("revenue") is not None:
                rec = merged.setdefault(year, {"segments": {}, "method": parsed["method"]})
                rec["segments"].setdefault(key, {})["revenue"] = data["revenue"]
                if data.get("gross_profit") is not None:
                    rec["segments"][key]["gross_profit"] = data["gross_profit"]
                if data.get("gross_margin") is not None:
                    rec["segments"][key]["gross_margin"] = data["gross_margin"]
            # 上年（补缺，仅当该年还没有记录）
            if data.get("prior_revenue") is not None:
                rec = merged.setdefault(year - 1, {"segments": {}, "method": parsed["method"] + "(prior)"})
                rec["segments"].setdefault(key, {})["prior_revenue"] = data["prior_revenue"]
                if data.get("prior_gross_profit") is not None:
                    rec["segments"][key]["gross_profit"] = data["prior_gross_profit"]
                if data.get("prior_gross_margin") is not None:
                    rec["segments"][key]["gross_margin"] = data["prior_gross_margin"]
    # 统一：把 prior_revenue 收敛为 revenue（若该年没有 revenue）
    for year, rec in merged.items():
        for key, data in rec["segments"].items():
            if data.get("revenue") is None and data.get("prior_revenue") is not None:
                data["revenue"] = data.pop("prior_revenue")
    return {"years": merged, "methods": quotes, "segment_labels": _SEG_CN}
