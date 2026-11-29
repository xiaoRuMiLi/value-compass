"""从阿里巴巴财报原文抽取现金流量表口径（供现金桥使用）。

阿里 3 月财年制、业绩公告用简体「未經審計簡明合併現金流量表」，表头是
阿拉伯数字年份（2025/2026）且一份公告同时给「截至3月31日止三個月」与
「截至3月31日止年度」两组列。腾讯那套 hk_cashflow_extract 只认繁体中文
数字表头，套在阿里原文上会全空，故单独适配。

列结构（实测 2023~2026）：
  经营/投资/筹资净额、汇率影响：6 列 = [单季上年, 单季本期, 单季美元,
                                    全年上年, 全年本期, 全年美元]
  期初/期末现金：同为时点余额，取「单季本期」列（不是差分对象）。

库内报告期按自然季度标注：3月=Q1、6月=H1、9月=Q3、12月=FY；
文档 period（「2026財務年度」即截至 2026-03-31）直接拼接月末日。
抽不到就留空，不用 0 补数。
"""

from __future__ import annotations

import re
from typing import Any

from .hk_financial_supplement import _load_report_texts

FIELD_LABELS = {
    "NETCASH_OPERATE": "经营活动现金流量净额",
    "NETCASH_INVEST": "投资活动现金流量净额",
    "NETCASH_FINANCE": "筹资活动现金流量净额",
    "CCE_ADD": "现金及现金等价物净增加额",
    "FX_EFFECT": "汇率变动对现金的影响",
    "BEGIN_CCE": "期初现金及现金等价物余额",
    "END_CCE": "期末现金及现金等价物余额",
}

_RE_TABLE_START = re.compile(r"未經審計簡明合併現金流量表")
_RE_NUMBER = re.compile(r"\(?-?[\d,]+\)?")
# 行标签变体：阿里简体「產生/所用」，兼容繁体写法
_ROW_PATTERNS = {
    "NETCASH_OPERATE": r"經營活動(?:所得|所產生|產生)?\s*的?\s*現金流量淨額",
    "NETCASH_INVEST": r"投資活動[（(]?所用[）)]?[產生]*\s*的?\s*現金流量淨\s*額",
    "NETCASH_FINANCE": r"融資活動(?:所用|耗用)\s*的?\s*現金流量淨額",
    "FX_EFFECT": r"匯率變動對現金及現金等價物\s*[、，]?\s*受限\s*制?\s*現金",
    "CCE_ADD": r"現金及現金等價物\s*[、，]?\s*受限制現金\s*及應\s*收託管資金\s*的\s*[（(]?減少[）)]?增加",
    "BEGIN_CCE": r"期初現金及現金等價物\s*[、，]?\s*受限制現金",
    "END_CCE": r"期末現金及現金等價物\s*[、，]?\s*受限制現金",
}
# 文档类型 -> (月末日, 库内 report_type)
_DOC_PERIOD = {
    "annual_report": ("-03-31", "Q1"),
    "q1_report": ("-06-30", "H1"),
    "semi_report": ("-09-30", "Q3"),
    "q3_report": ("-12-31", "FY"),
}


def _to_million(token: str) -> float | None:
    token = token.strip().replace("(", "-").replace(")", "").replace(",", "")
    if not token or token in ("–", "—", "-"):
        return None
    try:
        return float(token)
    except ValueError:
        return None


def _extract_one_document(doc: dict[str, Any]) -> list[dict[str, Any]]:
    doc_type = str(doc.get("doc_type") or "")
    period = str(doc.get("period") or "")
    if doc_type not in _DOC_PERIOD or not period.isdigit():
        return []
    text = doc["text"]
    table = _RE_TABLE_START.search(text)
    if table is None:
        return []
    # 去空格保留换行：相邻列数字靠换行分隔。行标签可能被 PDF 换行切断
    # （如「應」/「收託管資金」），因此把所有正则的相邻字之间允许换行。
    flat = re.sub(r"[ \t]+", "", text[table.start(): table.start() + 2600])
    suffix, report_type = _DOC_PERIOD[doc_type]
    report_date = period + suffix

    out: list[dict[str, Any]] = []
    for field, pattern in _ROW_PATTERNS.items():
        # 标签里的 \s* 允许 PDF 断行（如「應\n收託管資金」）；数字区在换行后。
        match = re.search(pattern, flat)
        if not match:
            continue
        tail = flat[match.end(): match.end() + 120]
        tokens = _RE_NUMBER.findall(tail)
        # 第 2 个数字 = 本期单季人民币列（第 1 个=上年同期，第 3 个=美元）
        if len(tokens) < 2:
            continue
        value = _to_million(tokens[1])
        if value is None:
            continue
        out.append({
            "field_code": field,
            "name": FIELD_LABELS[field],
            "report_date": report_date,
            "report_type": report_type,
            "value_million": value,
            "quote": re.sub(r"\s+", " ", flat[match.start(): match.end()]).strip() + f" {tokens[1]}",
            "source": str(doc.get("title") or period),
            "source_path": str(doc.get("path") or ""),
            "method": "阿里财报原文简明合并现金流量表（本期单季人民币列，百万元）",
        })
    return out


def extract_ali_cashflow(symbol: str) -> dict[str, Any]:
    empty = {
        "available": False, "items": [], "note": "",
        "method": "阿里财报原文简明合并现金流量表抽取（人民币百万元）",
    }
    docs = _load_report_texts(symbol)
    if not docs:
        return {**empty, "reason": "无可用财报原文"}

    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for doc in docs:
        for item in _extract_one_document(doc):
            key = (item["field_code"], item["report_date"], item["report_type"])
            if key in seen:
                continue
            seen.add(key)
            items.append(item)

    if not items:
        return {**empty, "reason": "未找到简明合并现金流量表明细"}

    items.sort(key=lambda x: (x["report_date"], x["field_code"]))
    return {
        "available": True,
        "items": items,
        "method": "阿里财报原文简明合并现金流量表抽取（人民币百万元）",
        "note": (
            f"从阿里归档财报原文抽出 {len(items)} 条现金流量表口径，"
            "按库内报告期落库（3月财年->自然季度标注），单季本期人民币列。"
        ),
    }
