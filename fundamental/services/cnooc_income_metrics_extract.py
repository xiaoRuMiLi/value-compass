"""从中海油（00883.HK）年报原文抽取利润表补充口径。

东财标准利润表与腾讯式 EBITDA / 非IFRS 调节表都不适用于海油。海油的
折旧、折耗和摊销（DD&A）披露在现金流量表附註「税前利润与经营业务现金
流入净额的调节」表内，研发开支披露在合并财务报表附註「研究及开发费用」
行。两者都是**年度（FY）值**，没有单季披露，落库时标 report_type=FY，
不差分出假单季，也不冒充 EBITDA 调节表口径。

口径要点：
1. DD&A 行在调节表内为加回项（正数），本期列在前、上期列在后；取第一个数。
2. 研发开支在附註费用明细内，本期列在前；取第一个数。
3. 单位跨年切换：2007-2010 为人民币千元，2011 起为人民币百万元。统一折算
   成百万元存入 value_million，落库时再换算为元；单位由表头/段内文字判定，
   判不出则整期留空，不用猜测的数字补数。
4. EBITDA / 非IFRS / 研发单季：海油财报不披露，字段保持留空，不补数。
"""

from __future__ import annotations

import re
from typing import Any

from .hk_financial_supplement import _load_report_texts

# 输出字段 -> 中文标签（沿用 extracted_financial_items.field_code）
FIELD_LABELS = {
    "HK_DDA_TOTAL": "折旧、折耗和摊销（现金流量表附註）",
    "HK_RND_EXPENSE": "研发开支（财报附註披露）",
}

# 现金流量表附註调节表锚点（含 2016/2017 的「税前（损失）/利润」变体）
_RE_RECON_ANCHOR = re.compile(
    r"現金流量表附註[^（]{0,12}稅前[（(]?[^\n]{0,8}[）)]?╱?[^\n]{0,3}利潤"
    r"|稅前[（(]?[^\n]{0,8}[）)]?╱?利潤[^\n]{0,20}經營業務現金流入淨額的調節"
)
_RE_RECON_FALLBACK = re.compile(r"稅前[^\n]{0,10}與經營業務現金流入淨額的調節")
_RE_DDA_ROW = re.compile(r"折舊[、，,]\s*折耗[及和]\s*攤銷")
_RE_RD_ROW = re.compile(r"研究及開發費用")
_RE_NUMBER = re.compile(r"\(?-?[\d,]+\)?")
_RE_YEAR = re.compile(r"[二零〇一二三四五六七八九十]{4}年")


def _cn_year(text: str) -> int | None:
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if len(text) != 4 or any(ch not in digits for ch in text):
        return None
    return int("".join(str(digits[ch]) for ch in text))


def _to_million(token: str, unit_divisor: float) -> float | None:
    token = token.strip()
    negative = token.startswith("(") and token.endswith(")")
    value = token.strip("()").replace(",", "")
    try:
        result = float(value)
    except ValueError:
        return None
    return round(result / unit_divisor, 2)


def _unit_divisor(seg: str, period: str) -> float | None:
    """判定金额单位：返回换算为百万元的除数（千元=1000，百万元=1）。"""
    if "人民幣千元" in seg or "人民幣千" in seg:
        return 1000.0
    if "人民幣百萬元" in seg or "人民幣百萬" in seg:
        return 1.0
    # 段内没写单位时，用已知切换年份兜底（2011 起改百万元）；仍判不出才留空。
    try:
        return 1.0 if int(period) >= 2011 else 1000.0
    except (TypeError, ValueError):
        return None


def _first_number(tail: str, divisor: float) -> float | None:
    for token in _RE_NUMBER.findall(tail[:80]):
        value = _to_million(token, divisor)
        if value is not None:
            return abs(value)
    return None


def _period_year(doc: dict[str, Any]) -> str | None:
    """只处理年报（period 四位年份）；半年报/季报无年度 DD&A，跳过。

    个别公告 doc_type 被错标为 annual_report（如「海外監管公告 2026年半年度報告」），
    故同时看标题，命中半年度/中期/季度字样即跳过，防止把 H1 的 DD&A 当全年。
    """
    period = str(doc.get("period") or "")
    if not re.fullmatch(r"\d{4}", period):
        return None
    title = str(doc.get("title") or "")
    if re.search(r"半年度|中期|第一季度|第三季度|季度報告|半年度報告", title):
        return None
    return period


def _extract_dda(doc: dict[str, Any], raw: str, period: str) -> list[dict[str, Any]]:
    flat = re.sub(r"\s+", " ", raw)
    anchor = _RE_RECON_ANCHOR.search(flat) or _RE_RECON_FALLBACK.search(flat)
    if anchor is None:
        return []
    # 调节表正文：从锚点到下一个附註标题或页眉，控制长度避免串到下一段。
    end_candidates = [
        flat.find("融資活動產生負債的調節", anchor.end()),
        flat.find("合併現金流量表附註（續）", anchor.end()),
        anchor.end() + 1600,
    ]
    ends = [x for x in end_candidates if x > 0]
    seg = flat[anchor.start(): min(ends)]
    divisor = _unit_divisor(seg, period)
    if divisor is None:
        return []
    year_match = _RE_YEAR.search(seg)
    year = _cn_year(year_match.group(0).rstrip("年")) if year_match else None
    # 表头年份必须与报告期一致，防止把上期列当本期。
    if year is not None and year != int(period):
        return []
    row = _RE_DDA_ROW.search(seg)
    if row is None:
        return []
    value = _first_number(seg[row.end():], divisor)
    if value is None:
        return []
    return [{
        "field_code": "HK_DDA_TOTAL",
        "report_date": f"{period}-12-31",
        "report_type": "FY",
        "value_million": value,
        "quote": re.sub(r"\s+", " ", flat[anchor.start(): row.end() + 40]).strip()[:240],
        "source": str(doc.get("title") or period),
        "source_path": str(doc.get("path") or ""),
        "method": "现金流量表附註「税前利润与经营业务现金流入净额的调节」DD&A 加回行（本期列）",
    }]


def _extract_rnd(doc: dict[str, Any], raw: str, period: str) -> list[dict[str, Any]]:
    flat = re.sub(r"\s+", " ", raw)
    row = _RE_RD_ROW.search(flat)
    if row is None:
        return []
    # 研发行在附註费用明细内：从行前后一小段判定单位，避免跨到别的报表。
    seg = flat[max(0, row.start() - 600): row.end() + 120]
    divisor = _unit_divisor(seg, period)
    if divisor is None:
        return []
    value = _first_number(flat[row.end():], divisor)
    if value is None:
        return []
    return [{
        "field_code": "HK_RND_EXPENSE",
        "report_date": f"{period}-12-31",
        "report_type": "FY",
        "value_million": value,
        "quote": re.sub(r"\s+", " ", flat[row.start(): row.end() + 60]).strip()[:160],
        "source": str(doc.get("title") or period),
        "source_path": str(doc.get("path") or ""),
        "method": "合并财务报表附註「研究及开发费用」明细行（本期列，年度值）",
    }]


def extract_cnooc_income_metrics(symbol: str) -> dict[str, Any]:
    """抽取海油利润表补充口径；年度 FY，缺则留空，不补数。"""
    empty = {
        "available": False, "items": [], "note": "",
        "method": "海油年报原文：现金流量表附註 DD&A + 财报附註研发开支（人民币百万元）",
    }
    docs = _load_report_texts(symbol)
    if not docs:
        return {**empty, "reason": "无可用财报原文"}

    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for doc in docs:
        period = _period_year(doc)
        if period is None:
            continue  # 半年度/季报无年度 DD&A，跳过
        raw = doc.get("text") or ""
        parsed = _extract_dda(doc, raw, period) + _extract_rnd(doc, raw, period)
        for item in parsed:
            key = (item["field_code"], item["report_date"], item["report_type"])
            if key in seen or item["value_million"] is None:
                continue
            seen.add(key)
            items.append(item)

    if not items:
        return {**empty, "reason": "财报原文未找到 DD&A 调节表或研发开支附註"}
    return {
        **empty,
        "available": True,
        "items": sorted(items, key=lambda x: (x["report_date"], x["field_code"])),
        "note": (
            f"从 {len(docs)} 份归档原文抽取 {len(items)} 条年度补充口径；全部为 FY 值，"
            "无单季披露故不差分。EBITDA / 非IFRS 海油未披露，保持留空。"
        ),
    }
