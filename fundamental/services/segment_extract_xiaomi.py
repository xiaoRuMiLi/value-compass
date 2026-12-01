"""从小米集团年报「分部資料」附注抽取分部收入 / 毛利多年序列。

小米分部口径在 2024 年发生变更，需兼容两套表：
- 2021-2023：4 分部（智能手機 / IoT與生活消費產品 / 互聯網服務 / 其他）+ 總計；
- 2024-2025：手机×AIoT（智能手機 / IoT / 互聯網服務 / 其他相關業務 / 小計）
  + 智能電動汽車及AI等創新業務 + 總計。

两套表结构一致（纵向）：「分部收入」锚点后紧跟各分部收入数字，随后
「銷售成本」「毛利╱（損）」各一组同序数字；同表披露当年 + 上年两列。

解析原则（与 segment_extract / segment_extract_cn 一致）：
1. 锚点取分部附注标题后的「分部收入」，只认附注区内的表，避免正文叙述干扰。
2. 数字列序由附注的分部列表判别（老年份 5 列、新年份 7 列）。
3. 勾稽：各分部之和须等于总计，否则不认定为分部表。
4. 只读 text，不读文件 / DB / 配置，不调 LLM。
"""

from __future__ import annotations

import re
from typing import Any

_OLD_KEYS = ["phone", "iot", "internet", "other", "total"]
_NEW_KEYS = ["phone", "iot", "internet", "other", "subtotal", "auto", "total"]

_SEG_CN = {
    "phone": "智能手机", "iot": "IoT与生活消费产品", "internet": "互联网服务",
    "other": "其他相关业务", "subtotal": "手机×AIoT小计",
    "auto": "智能电动汽车及AI等创新业务", "total": "合计",
}
# 对外暴露的业务线（不含 subtotal/total 汇总项）
_SEG_ORDER = ["phone", "iot", "internet", "other", "auto"]

_GROSS_LABELS = ("毛利╱（虧損）", "毛利╱（損）", "毛利/(虧損)", "毛利/(損)",
                 "毛利╱（虧）", "毛利/(虧)", "毛利")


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


def _is_amount(token: str) -> bool:
    return bool(re.fullmatch(r"-?\(?[\d,]+\)?", token.strip()))


def _take_numbers(lines: list[str], start: int, count: int) -> tuple[list[float | None], int]:
    """从 start 起取连续 count 个数字（一行可能有多个空格分隔数字）。"""
    values: list[float | None] = []
    idx = start
    while idx < len(lines) and len(values) < count:
        tokens = lines[idx].strip().split()
        if tokens and all(_is_amount(t) for t in tokens):
            for t in tokens:
                if len(values) >= count:
                    break
                values.append(_number(t))
        elif tokens and len(tokens) == 1 and re.fullmatch(
            r"人民幣千元|人民币千元|人民幣百萬元|人民币百万元|%", tokens[0]
        ):
            pass
        elif values:
            break
        elif tokens and re.fullmatch(r"\d{1,3}", tokens[0]):
            pass  # 页码
        idx += 1
    return values, idx


def _find_note_range(text: str) -> tuple[int, int] | None:
    """定位分部附注区间：标题行 -> 下一个『存貨資料』或表格结束。"""
    lines = _clean_lines(text)
    titles = [i for i, line in enumerate(lines)
              if line in ("分部資料及收入", "分部資料", "分部资料及收入", "分部资料")]
    if not titles:
        return None
    start = titles[-1]
    end = next((i for i in range(start, min(start + 200, len(lines)))
                if "存貨資料" in lines[i] or "存货资料" in lines[i]), min(start + 120, len(lines)))
    return start, end


def _parse_one_table(lines: list[str], anchor: int, keys: list[str]) -> dict[str, Any] | None:
    """解析单张分部表（当年或上年），返回以 keys 为序的收入/毛利（千元原值）。"""
    count = len(keys)
    revenue, idx = _take_numbers(lines, anchor + 1, count)
    if len(revenue) < count or any(v is None for v in revenue):
        return None
    gross_anchor = next((i for i in range(idx, min(idx + count + 15, len(lines)))
                         if lines[i] in _GROSS_LABELS), None)
    gross: list[float | None] = [None] * count
    if gross_anchor is not None:
        gross, _ = _take_numbers(lines, gross_anchor + 1, count)
    return {"revenue": revenue, "gross_profit": gross}


def _reconciles(rev: list[float | None], keys: list[str]) -> bool:
    """勾稽：各分部之和 = 总计（新口径还要 小计+汽车=总计）。"""
    if any(v is None for v in rev):
        return False
    tol_old = max(2, abs(rev[-1]) * 0.00001)
    if keys == _OLD_KEYS:
        return abs(sum(rev[:4]) - rev[4]) <= tol_old
    return (abs(sum(rev[:4]) - rev[4]) <= tol_old
            and abs(rev[4] + rev[5] - rev[6]) <= max(2, abs(rev[6]) * 0.00001))


def parse_annual(text: str, year: int) -> dict[str, Any]:
    """解析某年年报，返回当年 + 上年两套分部数据。金额单位：百万元。"""
    lines = _clean_lines(text)
    rng = _find_note_range(text)
    if rng is None:
        return {}
    start, end = rng
    note = " ".join(lines[start:end + 1])
    keys = _NEW_KEYS if "智能電動汽車" in note or "智能电动汽车" in note else _OLD_KEYS
    anchors = [i for i in range(start, min(end, len(lines))) if lines[i] == "分部收入"]
    if not anchors:
        return {}
    result = {"year": year, "method": "annual_report_segment_note", "keys": keys, "tables": []}
    for anchor in anchors[:2]:  # 当年 + 上年
        table = _parse_one_table(lines, anchor, keys)
        if not table or not _reconciles(table["revenue"], keys):
            continue
        # 千元 -> 百万元
        table["revenue"] = [v / 1000 for v in table["revenue"]]
        table["gross_profit"] = [None if v is None else v / 1000 for v in table["gross_profit"]]
        result["tables"].append(table)
    return result if result["tables"] else {}


def collect_all(archive_root: Any, years: list[int]) -> dict[str, Any]:
    """遍历各年年报，按数据年份合并；同表上年数据用于补缺。"""
    from pathlib import Path

    merged: dict[int, dict[str, Any]] = {}
    methods: dict[int, str] = {}
    for year in years:
        folder = Path(archive_root) / str(year)
        files = list(folder.glob("annual_report*.txt"))
        if not files:
            continue
        text = files[0].read_text(encoding="utf-8", errors="ignore")
        parsed = parse_annual(text, year)
        if not parsed.get("tables"):
            continue
        methods[year] = parsed["method"]
        keys = parsed["keys"]
        for offset, table in enumerate(parsed["tables"][:2]):
            data_year = year - offset
            rec = merged.setdefault(data_year, {"segments": {}, "method": parsed["method"]})
            for pos, key in enumerate(keys):
                if key in ("subtotal", "total") or pos >= len(table["revenue"]):
                    continue
                rev = table["revenue"][pos]
                if rev is None:
                    continue
                gross = table["gross_profit"][pos] if pos < len(table["gross_profit"]) else None
                seg = rec["segments"].setdefault(key, {})
                if offset == 0 or seg.get("revenue") is None:
                    seg["revenue"] = rev
                if gross is not None and (offset == 0 or seg.get("gross_profit") is None):
                    seg["gross_profit"] = gross
            if "total" in keys:
                tpos = keys.index("total")
                if tpos < len(table["revenue"]):
                    rec["total_revenue"] = table["revenue"][tpos]
                if tpos < len(table["gross_profit"]) and table["gross_profit"][tpos] is not None:
                    rec["total_gross_profit"] = table["gross_profit"][tpos]
    return {"years": merged, "methods": methods, "segment_labels": _SEG_CN, "segment_order": _SEG_ORDER}
