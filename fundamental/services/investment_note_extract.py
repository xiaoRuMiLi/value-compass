"""从年报附注抽取公允价值投资的股票/理财细分（港股腾讯口径）。

背景：资产负债表主表把「上市/非上市股权、理财」都混在「指定以公允价值记账之
金融资产」一个科目里，结构化科目无法拆出经济含义。但年报附注 9/10 明确列示：

- 以公允价值计量且其变动计入损益的金融资产（FVTPL）：
  于上市企业的投资 / 于非上市企业的投资 / 理财投资及其他（非流动 + 流动）
- 以公允价值计量且其变动计入其他全面收益的金融资产（FVOCI）：
  于上市企业的股权投资 / 于非上市企业的股权投资 / 理财投资（非流动 + 流动）

本模块只做抽取，返回纯 dict，不写库、不下估值结论。每条数字带原文引文与
来源文档，可人工核对。抽不到就明确留空并给原因，绝不猜测或补数。

口径注意：
1. 原文单位为人民币百万元，value_million 保留原单位；落库时换算成元。
2. 该附注只在年报披露，季报无对应细分；本模块只处理 annual_report 文档。
3. FVTPL 的「理财投资及其他」含其他项，归并后沿用原文名称，不简化成「理财」。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fundamental.utils.pdf import is_garbled_text

from .hk_financial_supplement import _load_report_texts

# 附注段标题（归一化去空白后匹配）
_FVTPL_START = "以公允價值計量且其變動計入損益的金融資產包括"
_FVOCI_START = "以公允價值計量且其變動計入其他全面收益的金融資產包括"
_SECTION_END = "變動分析"

# 千分位粘连数字：7,5198,655 → ['7,519', '8,655']
_NUM = re.compile(r"\d{1,3}(?:,\d{3})+|\d+")

# 输出字段（与 extracted_financial_items.field_code 对应）
FIELD_LABELS = {
    "FV_LISTED_EQUITY": "上市企业投资/上市股权投资",
    "FV_UNLISTED_EQUITY": "非上市企业投资/非上市股权投资",
    "FV_WEALTH_OTHER": "理财投资及其他",
}


def _numbers(text: str) -> list[float]:
    """从粘连数字串中拆出各年度金额（单位：百万元）。"""
    return [float(token.replace(",", "")) for token in _NUM.findall(text)]


def _section(raw: str, start_marker: str) -> str | None:
    """切出「XX包括：…变动分析」之间的附注段。"""
    start = raw.find(start_marker)
    if start < 0:
        return None
    end = raw.find(_SECTION_END, start + len(start_marker))
    return raw[start:end if end > 0 else start + 900]


def _items_in_section(seg: str, patterns: tuple[tuple[str, str, bool], ...]) -> list[dict[str, Any]]:
    """按 (归类键, 科目正则, 是否取两处) 抽取分项。

    每个科目行是「科目名 + 当年数 + 上年数」，取第一个数（当年）。
    「理财投资及其他」在非流动/流动各出现一次，需要两处都取。
    """
    out: list[dict[str, Any]] = []
    for key, pattern, twice in patterns:
        matches = list(re.finditer(pattern, seg))
        if not matches:
            continue
        for m in matches[: 2 if twice else 1]:
            nums = _numbers(m.group("nums"))
            if not nums:
                continue
            out.append({
                "key": key,
                "label": m.group(0)[: m.group(0).index(m.group("nums"))],
                "value_million": nums[0],
                "prior_million": nums[1] if len(nums) > 1 else None,
                "quote": seg[max(0, m.start() - 18): m.end() + 18],
            })
    return out


def extract_investment_breakdown(symbol: str) -> dict[str, Any]:
    """从已归档年报附注抽取公允价值投资细分（上市/非上市股权、理财及其他）。

    返回结构：
    {
      "available": bool,
      "items": [{"field_code","name","period","report_date","report_type",
                 "value_million","components","quote","source","source_path"}],
      "note": str,
      "reason": str  # 不可用时说明原因
    }
    """
    empty = {
        "available": False, "items": [], "note": "",
        "method": "年报附注 FVTPL/FVOCI 分项抽取（人民币百万元）",
    }
    docs = _load_report_texts(symbol)
    annuals = [d for d in docs if "annual_report" in str(d.get("doc_type") or "")]
    if not annuals:
        return {**empty, "reason": "无可用年报原文"}

    annuals.sort(key=lambda d: str(d.get("period") or ""), reverse=True)
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for doc in annuals:
        raw = re.sub(r"\s+", "", doc["text"])
        ftpl = _section(raw, _FVTPL_START)
        fvoci = _section(raw, _FVOCI_START)
        if not ftpl and not fvoci:
            continue

        parts: list[dict[str, Any]] = []
        if ftpl:
            parts += _items_in_section(ftpl, (
                ("FV_LISTED_EQUITY", r"於上市企業的投資(?P<nums>[\d,]+)", False),
                ("FV_UNLISTED_EQUITY", r"於非上市企業的投資(?P<nums>[\d,]+)", False),
                ("FV_WEALTH_OTHER", r"理財投資及其他(?P<nums>[\d,]+)", True),
            ))
        if fvoci:
            parts += _items_in_section(fvoci, (
                ("FV_LISTED_EQUITY", r"於上市企業的股權投資(?P<nums>[\d,]+)", False),
                ("FV_UNLISTED_EQUITY", r"於非上市企業的股權投資(?P<nums>[\d,]+)", False),
                ("FV_WEALTH_OTHER", r"理財投資(?P<nums>[\d,]+)", True),
            ))

        period = str(doc.get("period") or "")
        for key, label in FIELD_LABELS.items():
            components = [p for p in parts if p["key"] == key]
            if not components:
                continue
            dedupe = (period, key)
            if dedupe in seen:
                continue
            seen.add(dedupe)
            items.append({
                "field_code": key,
                "name": label,
                "period": period,
                "report_date": f"{period}-12-31" if period else "",
                "report_type": "FY",
                "value_million": round(sum(p["value_million"] for p in components), 2),
                "components": [
                    {
                        "label": p["label"],
                        "value_million": p["value_million"],
                        "prior_million": p["prior_million"],
                        "quote": p["quote"],
                    }
                    for p in components
                ],
                "quote": "；".join(p["quote"] for p in components),
                "source": str(doc.get("title") or period),
                "source_path": str(doc.get("path") or ""),
            })

    if not items:
        return {**empty, "reason": "年报原文未找到 FVTPL/FVOCI 投资分项附注"}

    items.sort(key=lambda x: (x["period"], x["field_code"]), reverse=True)
    note = (
        "上市/非上市股权与理财细分取自年报附注 9/10（FVTPL + FVOCI），"
        "单位人民币百万元；仅年报披露，季报无对应附注。"
        "FVTPL 的「理财投资及其他」含其他项，沿用原文口径。"
        "附注合计与结构化公允价值类相差持有至到期、衍生工具等科目，口径不完全一致。"
    )
    return {**empty, "available": True, "items": items, "note": note}
