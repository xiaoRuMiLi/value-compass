"""从阿里巴巴集团财报原文抽取自由现金流（FCF）单季口径。

阿里是 3 月财年制（财务年度截止 3-31），业绩公告用「非公認會計準則
財務指標與其最接近的可比美國公認會計準則指標之間的調節」披露自由现金流；
腾讯那套 hk_financial_supplement 依赖的繁体句式在阿里原文中不存在。

口径要点（实测阿里 2023~2026 各期财报原文）：
1. 调节表列序为「上年同期 / 本期 / 美元」，人民币百万元。括号为负。
2. 各文档第 2 列（本期）的期间口径不同，必须按表头区分：
   - annual_report  截至3月31日「三個月」 -> 单季（直接取）
   - q1_report      截至6月30日「三個月」 -> 单季（直接取）
   - q3_report      截至12月31日「三個月」 -> 单季（直接取；其后另有九个月累计列）
   - semi_report    截至9月30日「六個月」 -> 半年累计，需差分：
                    单季Q3 = 本年半年累计 - 本年Q1单季（6月三个月）
3. 库内报告期按自然季度标注：03-31=Q1、06-30=H1、09-30=Q3、12-31=FY；
   文档 period（如「2026財務年度」）即该自然年度，直接拼接月末日。
4. 抽不到就留空，不用 0 补数；比较列与美元列绝不落库。
"""

from __future__ import annotations

import re
from typing import Any

from .hk_financial_supplement import _load_report_texts

FIELD_LABELS = {
    "FCF_DISCLOSED": "自由现金流（公司披露）",
}

_RE_TABLE_START = re.compile(r"經營活動產生的現金流量淨額及自由現金流的調節[：:]?")
_RE_FCF_ROW = re.compile(
    r"自由現金流\s*\n((?:\s*[\(（]?-?[\d,]+[\)）]?\s*\n){2,8})"
)
_RE_NUMBER = re.compile(r"\(?-?[\d,]+\)?")
# 表头期间：如「截至9月30日止六個月」
_RE_HEAD = re.compile(
    r"截至\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*止\s*(三個月|六個月|九個月|年度)"
)
# 文档类型 -> (月末日, 库内 report_type, 期间口径)
_DOC_PERIOD = {
    "annual_report": ("-03-31", "Q1", "single"),
    "q1_report": ("-06-30", "H1", "single"),
    "semi_report": ("-09-30", "Q3", "cumulative_h1"),
    "q3_report": ("-12-31", "FY", "single"),
}


def _to_million(token: str) -> float | None:
    token = token.strip().replace("(", "-").replace(")", "").replace(",", "")
    if not token or token in ("–", "—", "-"):
        return None
    try:
        return float(token)
    except ValueError:
        return None


def _first_value(doc: dict[str, Any]) -> tuple[float | None, str]:
    """返回 (本期人民币百万元, 表头期间口径)。"""
    text = doc["text"]
    table = _RE_TABLE_START.search(text)
    if table is None:
        return None, ""
    segment = text[table.end(): table.end() + 2500]
    row = _RE_FCF_ROW.search(segment)
    if row is None:
        return None, ""
    numbers = _RE_NUMBER.findall(row.group(1))
    if len(numbers) < 2:
        return None, ""
    # 表头在调节表标题之后，取第一个期間口径作为本期列口径
    heads = _RE_HEAD.findall(segment)
    kind = heads[0][2] if heads else ""
    return _to_million(numbers[1]), kind


def extract_ali_fcf(symbol: str) -> dict[str, Any]:
    """抽取阿里单季自由现金流；返回与港股回填脚本兼容的 items 列表。"""
    empty = {
        "available": False,
        "items": [],
        "method": "阿里巴巴财报原文非GAAP调节表（单季自由现金流，人民币百万元）",
        "note": "",
    }
    docs = _load_report_texts(symbol)
    if not docs:
        return {**empty, "reason": "无可用财报原文"}

    raw: dict[str, dict[str, Any]] = {}
    for doc in docs:
        doc_type = str(doc.get("doc_type") or "")
        period = str(doc.get("period") or "")
        if doc_type not in _DOC_PERIOD or not period.isdigit():
            continue
        value, kind = _first_value(doc)
        if value is None:
            continue
        suffix, report_type, mode = _DOC_PERIOD[doc_type]
        # 半年报「六個月」为累计，其余文档也用表头二次确认（防止标题措辞变化）
        if kind == "六個月":
            mode = "cumulative_h1"
        elif kind == "三個月":
            mode = "single"
        report_date = period + suffix
        raw[report_date] = {
            "field_code": "FCF_DISCLOSED",
            "report_date": report_date,
            "report_type": report_type,
            "value_million": value,
            "mode": mode,
            "kind": kind,
            "source": str(doc.get("title") or period),
            "source_path": str(doc.get("path") or ""),
        }

    # 半年累计差分出单季：单季Q3 = 本年H1累计 - 本年H1单季(6月)
    for date_h1, item in list(raw.items()):
        if item["mode"] != "cumulative_h1":
            continue
        year = date_h1[:4]
        date_q2 = year + "-06-30"
        q2 = raw.get(date_q2)
        if q2 is None or q2.get("mode") != "single":
            # 没有对应单季可减，宁可留空也不用累计数冒充单季
            raw.pop(date_h1)
            continue
        single = round(item["value_million"] - q2["value_million"], 2)
        item["value_million"] = single
        item["mode"] = "derived_single"
        item["quote"] = (
            f"半年累计 {item['value_million'] + q2['value_million']:.0f} "
            f"- 本年Q1单季 {q2['value_million']:.0f} = {single:.0f}（百万元）"
        )

    items = []
    for date_key in sorted(raw):
        item = raw[date_key]
        if item["mode"] not in ("single", "derived_single"):
            continue
        item.setdefault(
            "quote",
            f"自由現金流 本期 {item['value_million']:.0f} 百万元（{item['kind']}）",
        )
        item["method"] = (
            "阿里财报原文非GAAP调节表单季自由现金流"
            + ("（半年累计差分）" if item["mode"] == "derived_single" else "（本期人民币列）")
        )
        items.append(item)

    if not items:
        return {**empty, "reason": "财报原文未找到自由现金流调节表"}

    return {
        "available": True,
        "items": items,
        "method": "阿里巴巴财报原文非GAAP调节表（单季自由现金流，人民币百万元）",
        "note": (
            f"从阿里归档财报调节表抽出 {len(items)} 个季度单季自由现金流，"
            "半年报累计数已用同年Q1单季差分，按库内报告期落库，单位人民币亿元。"
        ),
    }
