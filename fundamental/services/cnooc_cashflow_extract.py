"""从中海油（00883.HK）年报原文抽取合并现金流量表口径（供 FCFE/FCFF 估值用）。

中海油港股财报以**人民币百万元**披露，合并现金流量表用繁体中文、数字表头
（「截至二零二五年十二月三十一日止年度」），列结构为「本期 / 上期」两列，
本期（本年）在前。东财长表只有 OCF/投资/筹资净额，缺资本开支与利息明细，
导致 DCF 把资本开支当 0、估值虚高数倍。本抽取器补的正是这两个缺口。

字段代码沿用 analyze.py 已识别的回退字段：
  CAPEX_CASH_PAID       购建固定资产等支付的现金（资本开支）
  INTEREST_EXPENSE_DETAIL 支付利息
  INTEREST_INCOME_DETAIL  收取利息（只作披露，不进 FCFE 公式）
  NETCASH_OPERATE       经营活动现金流量净额（核对用，库内已有）

抽不到就留空，不用 0 补数；每条带引文（quote）与来源路径，可追溯。
"""

from __future__ import annotations

import re
from typing import Any

from .hk_financial_supplement import _load_report_texts

# 输出 field_code -> (中文标签, 表内行标签正则，取第一个匹配变体)
# 科目措辞跨年有变体：OCF「流入的現金淨額」/「的淨現金收入」，
# CAPEX「資本支出」/「增加物業、廠房及設備」/「增加物業廠房及設備」。
_FIELD_ROWS = {
    "NETCASH_OPERATE": (
        "经营活动现金流量净额",
        (r"經營活動流入的現金淨額", r"經營活動的淨現金收入", r"經營活動所產生的現金淨額"),
    ),
    "CAPEX_CASH_PAID": (
        "资本开支（购建长期资产支付的现金）",
        (r"資本支出", r"增加物業、廠房及設備", r"增加物業廠房及設備"),
    ),
    "INTEREST_INCOME_DETAIL": ("收取利息", (r"收取利息",)),
    "INTEREST_EXPENSE_DETAIL": ("支付利息", (r"支付利息",)),
}

_RE_TABLE_MODERN = re.compile(
    r"合併現金流量表\s+截至[二零零〇一二三四五六七八九十]+年"
    r"十二月三十一日止年度\s*（所有金額均以人民幣百萬元為單位）"
)
_RE_TABLE_LEGACY = re.compile(
    r"合併現金流量表\s+附註\s+[二零零〇一二三四五六七八九十]+年\s+"
    r"[二零零〇一二三四五六七八九十]+年"
)
_RE_TABLE_SIMPLE = re.compile("合併現金流量表")
_RE_YEAR_PAIR = re.compile(r"[二零零〇一二三四五六七八九十]{4}年\s+[二零零〇一二三四五六七八九十]{4}年")
_RE_NUMBER = re.compile(r"\(?-?[\d,]+\)?")


def _find_table(flat: str) -> int | None:
    """定位正文现金流量表，返回字符下标；依次尝试三种表头措辞。

    新表头（约 2020 起）与旧表头（2019 附註紧邻）直接命中；更早年（2007-2017）
    表头夹页码/公司名，改用「合併現金流量表 后 400 字内同时出现经营活动与年份对」定位。
    """
    for pattern in (_RE_TABLE_MODERN, _RE_TABLE_LEGACY):
        m = pattern.search(flat)
        if m:
            return m.start()
    for m in _RE_TABLE_SIMPLE.finditer(flat):
        seg = flat[m.start(): m.start() + 400]
        if "經營活動" in seg and _RE_YEAR_PAIR.search(seg):
            return m.start()
    return None


def _unit_divisor(flat: str, head: int) -> float:
    """原文单位 -> 百万元的除数：千元 /1000，百万元 /1（默认百万元）。"""
    context = flat[max(0, head - 150): head + 200]
    if "人民幣千元" in context or "以人民幣千元為單位" in context:
        return 1000.0
    return 1.0


def _to_million(token: str, divisor: float = 1.0) -> float | None:
    token = token.strip().replace("(", "-").replace(")", "").replace(",", "")
    if not token or token in ("–", "—", "-"):
        return None
    try:
        return float(token) / divisor
    except ValueError:
        return None


def _extract_one(doc: dict[str, Any]) -> list[dict[str, Any]]:
    period = str(doc.get("period") or "")
    if not period.isdigit():
        return []
    text = doc.get("text") or ""
    flat = re.sub(r"\s+", " ", text)
    head = _find_table(flat)
    if head is None:
        return []
    # 主表内容：从表头到「籌資活動/融資活動…淨額」之后，取 2600 字符覆盖全部科目
    seg = flat[head: head + 2600]
    divisor = _unit_divisor(flat, head)
    report_date = f"{period}-12-31"
    out: list[dict[str, Any]] = []
    for field, (_label, row_variants) in _FIELD_ROWS.items():
        matched = None
        for variant in row_variants:
            m = re.search(variant, seg)
            if m is not None:
                matched = m
                break
        if matched is None:
            continue
        # 跳过附註编号（行标签与首个金额之间可能出现「35」「4 (i)」等附注号）
        tail = seg[matched.end(): matched.end() + 90]
        tokens = _RE_NUMBER.findall(tail)
        if not tokens:
            continue
        value = _to_million(tokens[0], divisor)
        if value is None:
            continue
        # FCFE = OCF − capex − interest；capex/利息按括号负数披露，取绝对值（OCF 为正）。
        if field in ("CAPEX_CASH_PAID", "INTEREST_EXPENSE_DETAIL"):
            value = abs(value)
        quote = (seg[matched.start(): matched.end()] + " " + tokens[0]).strip()
        unit_label = "百万元" if divisor == 1.0 else "千元"
        out.append({
            "field_code": field,
            "report_date": report_date,
            "report_type": "FY",
            "value_million": value,
            "quote": quote,
            "source": str(doc.get("title") or period),
            "source_path": str(doc.get("path") or ""),
            "method": f"中海油年报合并现金流量表（本期人民币{unit_label}列，归一到百万元）",
        })
    return out


def extract_cnooc_cashflow(symbol: str) -> dict[str, Any]:
    """抽取中海油各年年报现金流口径；同一 field+report_date 只保留一份（年报优先）。"""
    result: dict[str, Any] = {
        "available": False, "items": [],
        "method": "中海油年报合并现金流量表抽取（人民币百万元）",
    }
    docs = _load_report_texts(symbol)
    if not docs:
        return {**result, "reason": "无可用财报原文"}

    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for doc in docs:
        if str(doc.get("doc_type") or "") != "annual_report":
            continue
        for item in _extract_one(doc):
            key = (item["field_code"], item["report_date"])
            if key in seen:
                continue
            seen.add(key)
            items.append(item)
    if not items:
        return {**result, "reason": "未找到合并现金流量表明细"}

    items.sort(key=lambda x: (x["report_date"], x["field_code"]), reverse=True)
    return {
        **result,
        "available": True,
        "items": items,
        "note": f"从中海油年报原文抽出 {len(items)} 条现金流口径，按报告期落库（人民币百万元）。",
    }
