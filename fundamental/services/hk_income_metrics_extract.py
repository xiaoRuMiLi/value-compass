"""从港股财报原文抽取结构化利润表缺失的口径（腾讯口径）。

东财标准利润表不含 EBITDA、经调整 EBITDA、非 IFRS 盈利、折旧摊销明细，
但公司业绩公告的「经营盈利与 EBITDA 调节表」和「非国际财务报告准则财务计量
调节表」逐列披露了这些数字。本模块按报告期把原文数字拆出来，供落库与展示。

口径要点：
1. EBITDA 调节表既有「三个月」单季列，也有「六个月/九个月/年度」年初至今列。
   同一报告期可能同时出现两种口径，必须用 report_type 区分（*_SINGLE / H1/Q3/FY），
   否则单季值会被当成累计值参与差分，得到完全错误的历史序列。
2. 非 IFRS 调节表按列给出「已报告 → 各项调整 → 非 IFRS」。分占联营合营净额取
   「已报告」列（与 IFRS 利润表可比）；非 IFRS 经营盈利/期内盈利/归母盈利取末列，
   并显式标注非 IFRS，绝不与 IFRS 主表科目混用。
3. 折旧合计为原文两个分项（物业设备等折旧 + 使用权资产折旧）的代码加总，
   算术来自原文，标注 computed，不冒充财报原表科目。
4. 研发开支来自财报附注「就研发产生的开支」披露句；腾讯利润表不单列研发费用，
   该项只能作为补充口径。「三个月及六个月/九个月」分别给出单季与年初至今两列，
   年度句给出 FY 列；括号里的上年比较数不重复抽取。
5. 原文金额单位：调节表为人民币百万元，研发附注为人民币亿元；统一折算成
   百万元存入 value_million，落库时再换算为元。抽不到就留空，不用 0 补数。
"""

from __future__ import annotations

import re
from typing import Any

from .hk_financial_supplement import _load_report_texts

# 输出字段（与 extracted_financial_items.field_code 对应）
FIELD_LABELS = {
    "HK_OPERATING_PROFIT": "经营盈利（IFRS）",
    "HK_EBITDA": "EBITDA",
    "HK_ADJUSTED_EBITDA": "经调整EBITDA",
    "HK_DEPRECIATION_PPE": "物业、设备及投资物业折旧",
    "HK_DEPRECIATION_ROU": "使用权资产折旧",
    "HK_DEPRECIATION": "折旧合计（原文分项加总）",
    "HK_AMORTIZATION": "无形资产及土地使用权摊销",
    "HK_RND_EXPENSE": "研发开支（财报附注披露）",
    "HK_SHARE_ASSOCIATES_JV_NET": "分占联营及合营公司盈利/(亏损)净额（已报告）",
    "HK_NON_IFRS_OPERATING_PROFIT": "非IFRS经营盈利",
    "HK_NON_IFRS_PERIOD_PROFIT": "非IFRS期内盈利",
    "HK_NON_IFRS_PARENT_PROFIT": "非IFRS归母盈利",
}

_RE_TABLE_START = re.compile(r"下表載列本集團所示期間經營盈利與\s*EBITDA")
_RE_TABLE_END = "非國際財務報告準則財務計量"
_RE_HEADER_YEAR = re.compile(r"([二零〇一二三四五六七八九十]{4})年")
_RE_HEADER_DAY = re.compile(r"[一二三四五六七八九十]{1,3}月[一二三四五六七八九十]{1,3}日")
_RE_GROUP = re.compile(r"止(三個月|六個月|九個月|年度)")
_RE_NUMBER = re.compile(r"\(?\d[\d,]*(?:\.\d+)?\)?")

# 研发开支附注：腾讯利润表不单列该科目，只在财报附注「就研发产生的开支」披露。
_RE_RND_HEAD = re.compile(
    r"截至([二零〇一二三四五六七八九十]{4})年"
    r"([一二三四五六七八九十]{1,3})月([一二三四五六七八九十]{1,3})日"
    r"止(?:三個月及)?(三個月|六個月|九個月|年度)"
)
_RE_RND_MARK = re.compile(r"就(?:研究及開發|研發)產生的開支")
_RE_RND_AMOUNT = re.compile(r"人民幣([\d,]+(?:\.\d+)?)億元")

# EBITDA 调节表行标签；顺序不重要，位置用于切分每行的数字区间
_EBITDA_ROWS = {
    "HK_OPERATING_PROFIT": r"經營盈利",
    "HK_EBITDA": r"(?<!的)\bEBITDA(?![比])",
    "HK_ADJUSTED_EBITDA": r"經調整的?\s*EBITDA(?![比])",
    "HK_DEPRECIATION_PPE": r"物業、設備及器材以及\s*投資物業的\s*折舊",
    "HK_DEPRECIATION_ROU": r"使用權資產\s*(?:的)?\s*折舊",
    "HK_AMORTIZATION": r"無形資產(?:及土地使用權)?\s*(?:的)?\s*攤銷",
}

# 非 IFRS 调节表：每个小表以「未經審核截至<日期>止<期间>」开头
_RE_NON_IFRS_HEAD = re.compile(
    r"未經審核截至\s*([二零〇一二三四五六七八九十]{4})年\s*"
    r"([一二三四五六七八九十]{1,3})月\s*([一二三四五六七八九十]{1,3})日\s*"
    r"止(三個月|六個月|九個月|年度)"
)
_NON_IFRS_ROWS = {
    # 已报告列（第一个数）与 IFRS 主表可比；非 IFRS 列（最后一个数）单独落库
    "HK_SHARE_ASSOCIATES_JV_NET": (
        r"分(?:佔|占)聯營公司及\s*合營公司\s*盈利\s*[╱／/]\s*[（(]虧損[）)]\s*淨額", "first"
    ),
    "HK_NON_IFRS_OPERATING_PROFIT": (r"經營盈利", "last"),
    "HK_NON_IFRS_PERIOD_PROFIT": (r"期內盈利", "last"),
    "HK_NON_IFRS_PARENT_PROFIT": (r"本公司權益持有人\s*應佔盈利", "last"),
}
_NON_IFRS_STOP = ("每股盈利", "經營利潤率", "每股基本", "每股攤薄")

_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_GROUP_MONTHS = {"三個月": 3, "六個月": 6, "九個月": 9, "年度": 12}
_QUARTER_END = {3: "03-31", 6: "06-30", 9: "09-30", 12: "12-31"}


def _cn_int(text: str) -> int:
    """中文数字（十/十一/二十/三十一）转整数。"""
    if text.isdigit():
        return int(text)
    if "十" in text:
        head, tail = text.split("十", 1)
        return (_DIGITS.get(head, 1) if head else 1) * 10 + (_DIGITS.get(tail, 0) if tail else 0)
    return _DIGITS.get(text, 0)


def _cn_year(text: str) -> int:
    return int("".join(str(_DIGITS.get(ch, 0)) for ch in text))


def _number(token: str) -> float | None:
    token = token.strip()
    if not token or token.startswith("–") or token.startswith("—"):
        return None
    negative = token.startswith("(") and token.endswith(")")
    value = token.strip("()").replace(",", "")
    try:
        result = float(value)
    except ValueError:
        return None
    return -result if negative else result


def _numbers(text: str) -> list[float]:
    out: list[float] = []
    for token in _RE_NUMBER.findall(text):
        value = _number(token)
        if value is not None:
            out.append(value)
    return out


def _period_columns(flat_header: str) -> list[tuple[str, str, str]]:
    """返回 [(report_date, report_type, source_group), ...] 与表列一一对应。"""
    years = [m.group(1) for m in _RE_HEADER_YEAR.finditer(flat_header)]
    days = _RE_HEADER_DAY.findall(flat_header)
    groups = _RE_GROUP.findall(flat_header)
    if not years or not groups or len(days) > len(years):
        return []
    # 部分旧版公告的年度列把「十二月三十一日」写在组标题里，日期块比年份少一个。
    if len(days) == len(years) - 1 and groups[-1] == "年度":
        days.append("十二月三十一日")
    if len(days) != len(years):
        return []

    # 观察到的公告均为「三个月」3 列 + 一个年初至今组（其余列）；
    # 只用可核对的列数规则，不猜测其它布局。
    first_count = len(years) if len(groups) == 1 else 3
    if len(groups) > 1 and len(years) <= first_count:
        return []
    columns: list[tuple[str, str, str]] = []
    for i, (year, day) in enumerate(zip(years, days)):
        group = groups[0] if i < first_count else groups[1]
        months = _GROUP_MONTHS.get(group)
        if not months:
            return []
        m = re.match(r"([一二三四五六七八九十]{1,3})月([一二三四五六七八九十]{1,3})日", day)
        if not m:
            return []
        month, dom = _cn_int(m.group(1)), _cn_int(m.group(2))
        report_date = f"{_cn_year(year)}-{month:02d}-{dom:02d}"
        if months == 3:
            # 单季列：Q1 的单季值等于年初至今值，两种口径都落一份。
            columns.append((report_date, f"Q{month // 3}_SINGLE", group))
        else:
            columns.append((report_date, {6: "H1", 9: "Q3", 12: "FY"}[months], group))
    return columns


def _rows_by_label(flat: str, patterns: dict[str, str]) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    for key, pattern in patterns.items():
        for match in re.finditer(pattern, flat):
            found.append((match.start(), match.end(), key))
    found.sort()
    return found


def _row_numbers(flat: str, rows: list[tuple[int, int, str]], idx: int, limit: int) -> list[float]:
    start = rows[idx][1]
    end = min([r[0] for r in rows if r[0] >= start] or [start + 240])
    return _numbers(flat[start:end])[:limit]


def _extract_ebitda_table(doc: dict[str, Any], seg: str) -> list[dict[str, Any]]:
    flat_all = re.sub(r"[ \t]+", "", seg)
    header = flat_all.split("（人民幣百萬元")[0]
    columns = _period_columns(re.sub(r"\s+", "", header))
    if not columns:
        return []
    rows = _rows_by_label(flat_all, _EBITDA_ROWS)
    out: list[dict[str, Any]] = []
    quote = re.sub(r"\s+", " ", seg[:160]).strip()
    for idx, (start, end, key) in enumerate(rows):
        values = _row_numbers(flat_all, rows, idx, len(columns))
        if len(values) != len(columns):
            continue
        for (report_date, report_type, _group), value in zip(columns, values):
            out.append({
                "field_code": key,
                "name": FIELD_LABELS[key],
                "report_date": report_date,
                "report_type": report_type,
                "value_million": value,
                "quote": quote,
                "source": str(doc.get("title") or doc.get("period") or ""),
                "source_path": str(doc.get("path") or ""),
                "method": "财报原文 EBITDA 调节表",
            })
    # 折旧合计由原文两个分项相加，标明是代码计算，不冒充财表原科目。
    ppe = {(x["report_date"], x["report_type"]): x for x in out
           if x["field_code"] == "HK_DEPRECIATION_PPE"}
    rou = {(x["report_date"], x["report_type"]): x for x in out
           if x["field_code"] == "HK_DEPRECIATION_ROU"}
    for key in ppe.keys() & rou.keys():
        out.append({
            "field_code": "HK_DEPRECIATION",
            "name": FIELD_LABELS["HK_DEPRECIATION"],
            "report_date": key[0],
            "report_type": key[1],
            "value_million": round(ppe[key]["value_million"] + rou[key]["value_million"], 2),
            "quote": "物业设备等折旧 + 使用权资产折旧（EBITDA 调节表两个原文分项）",
            "source": ppe[key]["source"],
            "source_path": ppe[key]["source_path"],
            "method": "代码加总（原文分项）",
        })
    return out


def _extract_non_ifrs_tables(doc: dict[str, Any], seg: str) -> list[dict[str, Any]]:
    flat = re.sub(r"[ \t]+", "", seg)
    heads = list(_RE_NON_IFRS_HEAD.finditer(flat))
    out: list[dict[str, Any]] = []
    for i, head in enumerate(heads):
        months = _GROUP_MONTHS[head.group(4)]
        month, dom = _cn_int(head.group(2)), _cn_int(head.group(3))
        report_date = f"{_cn_year(head.group(1))}-{month:02d}-{dom:02d}"
        if not _valid_period(months, month, dom):
            continue
        report_type = (
            f"Q{month // 3}_SINGLE" if months == 3
            else {6: "H1", 9: "Q3", 12: "FY"}[months]
        )
        end = heads[i + 1].start() if i + 1 < len(heads) else head.end() + 1500
        sub = flat[head.end():end]
        rows = _rows_by_label(sub, {key: pattern for key, (pattern, _) in _NON_IFRS_ROWS.items()})
        rows += [(m.start(), m.end(), "_stop") for stop in _NON_IFRS_STOP
                 for m in re.finditer(stop, sub)]
        rows.sort()
        for idx, (start, _end, key) in enumerate(rows):
            if key == "_stop":
                continue
            values = _row_numbers(sub, rows, idx, 16)
            if len(values) < 2:
                continue
            value = values[0] if _NON_IFRS_ROWS[key][1] == "first" else values[-1]
            out.append({
                "field_code": key,
                "name": FIELD_LABELS[key],
                "report_date": report_date,
                "report_type": report_type,
                "value_million": value,
                "quote": re.sub(r"\s+", " ", flat[head.start():start])[-180:] + " " + sub[start:start + 60],
                "source": str(doc.get("title") or doc.get("period") or ""),
                "source_path": str(doc.get("path") or ""),
                "method": "财报原文非IFRS调节表（已报告列或非IFRS列）",
            })
    return out


def _extract_rnd_expense(doc: dict[str, Any], raw: str) -> list[dict[str, Any]]:
    """从财报附注抽取研发开支；单季/年初至今/年度分开落库。"""
    flat = re.sub(r"\s+", "", raw)
    out: list[dict[str, Any]] = []
    for head in _RE_RND_HEAD.finditer(flat):
        mark = _RE_RND_MARK.search(flat, head.end(), head.end() + 120)
        if not mark:
            continue
        months = _GROUP_MONTHS[head.group(4)]
        month, dom = _cn_int(head.group(2)), _cn_int(head.group(3))
        if not _valid_period(months, month, dom):
            continue
        expected = 2 if "三個月及" in head.group(0) else 1
        tokens = _RE_RND_AMOUNT.findall(flat[mark.end():mark.end() + 200])[:expected]
        if len(tokens) < expected:
            continue
        # 原文单位是亿元，统一折算为调节表使用的百万元。
        values = [round(float(token.replace(",", "")) * 100, 2) for token in tokens]
        report_date = f"{_cn_year(head.group(1))}-{month:02d}-{dom:02d}"
        quote = re.sub(r"\s+", " ", flat[head.start():mark.end() + 120])[:220]
        base = {
            "field_code": "HK_RND_EXPENSE",
            "name": FIELD_LABELS["HK_RND_EXPENSE"],
            "report_date": report_date,
            "quote": quote,
            "source": str(doc.get("title") or doc.get("period") or ""),
            "source_path": str(doc.get("path") or ""),
            "method": "财报附注披露（研发产生的开支，人民币亿元折算百万元）",
        }
        entries: list[tuple[str, float]] = []
        if head.group(4) == "三個月":
            quarter = f"Q{month // 3}_SINGLE"
            entries.append((quarter, values[0]))
            # 一季度单季值等于年初至今值，补一份 Q1 供累计口径使用。
            if month == 3:
                entries.append(("Q1", values[0]))
        elif head.group(4) == "六個月":
            entries = [("Q2_SINGLE", values[0]), ("H1", values[1])]
        elif head.group(4) == "九個月":
            entries = [("Q3_SINGLE", values[0]), ("Q3", values[1])]
        else:
            entries = [("FY", values[0])]
        out.extend({**base, "report_type": kind, "value_million": value}
                   for kind, value in entries)
    return out


def _valid_period(months: int, month: int, dom: int) -> bool:
    """期间长度与期末日必须一致（三个月可落任一季末），防止误配表头。"""
    if months == 3:
        return (month, dom) in {(3, 31), (6, 30), (9, 30), (12, 31)}
    expected_month, expected_dom = _QUARTER_END[months].split("-")
    return (month, dom) == (int(expected_month), int(expected_dom))


def extract_hk_income_metrics(symbol: str) -> dict[str, Any]:
    """抽取港股利润表补充口径；同一期不同报告口径分别保留，不覆盖。"""
    empty = {
        "available": False, "items": [], "note": "",
        "method": "财报原文 EBITDA / 非IFRS 调节表 + 研发开支附注抽取（人民币百万元）",
    }
    docs = _load_report_texts(symbol)
    if not docs:
        return {**empty, "reason": "无可用财报原文"}

    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for doc in docs:
        raw = doc["text"]
        parsed = _extract_rnd_expense(doc, raw)
        table = _RE_TABLE_START.search(raw)
        if table:
            end = raw.find(_RE_TABLE_END, table.end())
            segment = raw[table.start(): end if end > 0 else table.start() + 4000]
            parsed += _extract_ebitda_table(doc, segment)
            if end > 0:
                non_ifrs_end = raw.find("下表載列本集團所示期間經營盈利與", end)
                parsed += _extract_non_ifrs_tables(
                    doc, raw[end: non_ifrs_end if non_ifrs_end > 0 else end + 12000]
                )
        for item in parsed:
            key = (item["field_code"], item["report_date"], item["report_type"])
            if key in seen or item["value_million"] is None:
                continue
            seen.add(key)
            items.append(item)

    if not items:
        return {**empty, "reason": "财报原文未找到 EBITDA / 非IFRS 调节表或研发开支附注"}
    return {
        **empty,
        "available": True,
        "items": sorted(items, key=lambda x: (x["report_date"], x["report_type"], x["field_code"])),
        "note": (
            f"从 {len(docs)} 份归档原文抽取 {len(items)} 条口径；单季列标 *_SINGLE，"
            "年初至今列标 H1/Q3/FY，非IFRS 指标按原文末列，研发开支按附注单季/累计分列，不跨期填充。"
        ),
    }
