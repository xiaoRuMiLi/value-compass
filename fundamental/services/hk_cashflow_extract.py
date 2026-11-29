"""从港股财报原文抽取现金流量表口径（腾讯口径）。

东财港股长表不存在，结构化库里只有三大现金流净额。腾讯业绩公告的「简明综合
现金流量表」逐期披露经营/投资/筹资净额、现金净增加额、期初/期末现金及汇率
影响，本模块按报告期抽出，补齐 A 股已有的现金桥字段。

口径要点：
1. 同一份公告同时列出本期与上年比较列，只取第一列（本期），不拿比较数覆盖历史。
2. 流量字段按 report_type 区分单季 *_SINGLE 与累计 H1/Q3/FY；Q1 单季等于年初至今。
3. BEGIN_CCE / END_CCE 是时点余额，不生成单季差分；只落累计期次。
4. 早期公告单位为人民币千元，按表头换算成百万元后再落库，避免量级错误。
5. 抽不到就留空，不用 0 补数。
"""

from __future__ import annotations

import re
from typing import Any

from .hk_financial_supplement import _load_report_texts
from .hk_income_metrics_extract import (
    _GROUP_MONTHS,
    _cn_int,
    _cn_year,
    _number,
    _valid_period,
)

FIELD_LABELS = {
    "NETCASH_OPERATE": "经营活动现金流量净额",
    "NETCASH_INVEST": "投资活动现金流量净额",
    "NETCASH_FINANCE": "筹资活动现金流量净额",
    "CCE_ADD": "现金及现金等价物净增加额",
    "FX_EFFECT": "汇率变动对现金的影响",
    "BEGIN_CCE": "期初现金及现金等价物余额",
    "END_CCE": "期末现金及现金等价物余额",
    "FCF_DISCLOSED": "自由现金流（公司披露）",
}

_RE_TABLE_START = "簡明綜合現金流量表"
_RE_HEAD = re.compile(
    r"截至([二零〇一二三四五六七八九十]{4})年"
    r"([一二三四五六七八九十]{1,3})月([一二三四五六七八九十]{1,3})日"
    r"止(三個月|六個月|九個月|年度)"
)
_RE_NUMBER = re.compile(r"\(?\d[\d,]*(?:\.\d+)?\)?")

# 行标签变体来自归档原文实测；括号内的比较列不参与解析。
_ROW_PATTERNS = {
    "NETCASH_OPERATE": r"經營活動(?:所得|所產生的)?的?現金流量淨額",
    "NETCASH_INVEST": r"投資活動(?:所得|耗用)?現金流量淨額",
    "NETCASH_FINANCE": (
        r"融資活動(?:所得|耗用|所得╱（耗用）|（耗用）╱所得|（耗用）／所得)?現金流量淨額"
    ),
    "CCE_ADD": r"現金及現金等價物(?:增加|（減少）╱增加|增加╱（減少）|減少)淨額",
    "FX_EFFECT": (
        r"現金及現金等價物的[滙匯]兌"
        r"(?:（虧損）╱收益|收益╱（虧損）|虧損|收益|（損失）╱收益|收益╱（損失）|損失)"
    ),
    "BEGIN_CCE": r"(?:年初|期初)的現金及現金等價物",
    "END_CCE": r"(?:年末|期末)的現金及現金等價物",
}
_BALANCE_FIELDS = {"BEGIN_CCE", "END_CCE"}
_UNIT_TO_MILLION = {"百萬元": 1.0, "千元": 0.001, "元": 0.000001}


def _unit_factor(flat: str) -> float | None:
    """从表头单位换算为百万元；不认识的单位直接跳过，不猜量级。"""
    for unit, factor in _UNIT_TO_MILLION.items():
        if f"人民幣{unit}" in flat[:600]:
            return factor
    return None


def _extract_one_table(doc: dict[str, Any], raw: str, start: int) -> list[dict[str, Any]]:
    # 只去空格，不吞换行：相邻两列数字靠换行分隔，吞掉后会粘连成一个数。
    flat = re.sub(r"[ \t]+", "", raw[start:start + 3500])
    head = _RE_HEAD.search(flat)
    if not head:
        return []
    factor = _unit_factor(flat[head.end():head.end() + 200])
    if factor is None:
        return []
    months = _GROUP_MONTHS[head.group(4)]
    month, dom = _cn_int(head.group(2)), _cn_int(head.group(3))
    if not _valid_period(months, month, dom):
        return []
    report_date = f"{_cn_year(head.group(1))}-{month:02d}-{dom:02d}"
    cumulative_type = (
        f"Q{month // 3}_SINGLE" if months == 3
        else {6: "H1", 9: "Q3", 12: "FY"}[months]
    )
    quote = re.sub(r"\s+", " ", flat[head.start():head.start() + 120]).strip()
    out: list[dict[str, Any]] = []
    for field, pattern in _ROW_PATTERNS.items():
        match = re.search(pattern, flat[head.end():])
        if not match:
            continue
        tail = flat[head.end() + match.end(): head.end() + match.end() + 90]
        tokens = _RE_NUMBER.findall(tail)
        value = _number(tokens[0]) if tokens else None
        if value is None:
            continue
        value_million = round(value * factor, 2)
        types = [cumulative_type]
        if field in _BALANCE_FIELDS:
            # 时点余额不差分；三個月文档只可能是 Q1 末。
            types = [] if months == 3 and month != 3 else (
                ["Q1"] if months == 3 else [cumulative_type]
            )
        elif months == 3 and month == 3:
            # Q1 单季值等于年初至今累计值，两种口径都落一份。
            types = ["Q1_SINGLE", "Q1"]
        for report_type in types:
            out.append({
                "field_code": field,
                "name": FIELD_LABELS[field],
                "report_date": report_date,
                "report_type": report_type,
                "value_million": value_million,
                "quote": quote,
                "source": str(doc.get("title") or doc.get("period") or ""),
                "source_path": str(doc.get("path") or ""),
                "method": "财报原文简明综合现金流量表（本期列）",
            })
    return out


def extract_hk_cashflow(symbol: str) -> dict[str, Any]:
    """抽取港股现金流量表原文口径；同一期不同报告口径分别保留。"""
    empty = {
        "available": False, "items": [], "note": "",
        "method": "财报原文简明综合现金流量表抽取（人民币百万元）",
    }
    docs = _load_report_texts(symbol)
    if not docs:
        return {**empty, "reason": "无可用财报原文"}

    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for doc in docs:
        raw = doc["text"]
        for table in re.finditer(_RE_TABLE_START, raw):
            parsed = _extract_one_table(doc, raw, table.start())
            for item in parsed:
                key = (item["field_code"], item["report_date"], item["report_type"])
                if key in seen:
                    continue
                seen.add(key)
                items.append(item)
            # 一份公告可能有目录页与正文页两处标题；第一个解析成功的即为正文。
            if parsed:
                break
    if not items:
        return {**empty, "reason": "财报原文未找到简明综合现金流量表"}
    return {
        **empty,
        "available": True,
        "items": sorted(items, key=lambda x: (x["report_date"], x["report_type"], x["field_code"])),
        "note": (
            f"从 {len(docs)} 份归档原文抽取 {len(items)} 条现金流口径；"
            "流量按 *_SINGLE / H1/Q3/FY 分列，期初/期末现金为时点余额不差分。"
        ),
    }
