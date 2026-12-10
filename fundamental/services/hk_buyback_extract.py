"""港交所「翌日披露報表」解析：从 PDF 原文抽取回购股数/金额/价格/拟注销情况。

与 A 股巨潮回购公告的关键差异：
- 港股是**逐日**披露：每份报表的「合共」就是该交易日的回购，不是方案累计值。
  因此跨报表应当按交易日相加（去重后），而不是按方案归并取最新一份。
  A 股那套「同一方案进展公告绝不相加」的铁律在这里不适用，但去重仍然必须。
- 表单版本多，字段名不同，必须同时兼容：
    新版（FF305）：「合共購回股份總數」「合共付出的價格總額」「購回股份（擬註銷）數目」
    旧版（FF304）：「合共購回證券總數」「合共付出總額」，且**没有**拟注销字段。
- 旧版只写「購回股份但沒有註銷」，不表达注销意图。此时 cancelled_shares 留 None，
  不拿累计股数冒充（会高估注销规模）。实际注销以股本变动表的总股本下降为准。
- 金额币种为报表披露的 HKD/RMB，必须带币种落库，不能与人民币混存。

口径铁律：数字缺失一律 None，不写 0；无第二章節的报表（当日无回购）返回
has_chapter2=False，由调用方跳过，不入库占位。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

# 数字允许千分位逗号。
# 负向前瞻 `(?!\))` 是必需的：PDF 去空白后，下一节的编号会紧贴数字
# （如「…(a)119,832,6002).自決議案…」），贪婪匹配会把编号的「2」吞进数值，
# 使 119,832,600 变成 1,198,326,002。回溯到不被 `)` 跟随的最长匹配即真实值。
_NUM = r"([\d,]+(?:\.\d+)?)(?!\))"

# 无第二章節 = 当日无回购（只有期权行权等股本变动），不是解析失败。
# 早期表单（2018 年前后）章节写作「I 部 / II 部」而非「第一章節 / 第二章節」，
# 必须同时识别，否则 2009-2020 的回购会被整体漏掉（实测早期报表全部被误判为无回购）。
_RE_CHAPTER2 = re.compile(r"第二章節|II部")
_RE_SUBMIT_DATE = re.compile(r"呈交日期[：:]?(\d{4})年(\d{1,2})月(\d{1,2})日")
# 新旧版字段名不同，兩種都要匹配。
_RE_TOTAL_SHARES = re.compile(rf"合共購回(?:股份|證券)總數{_NUM}")
_RE_TOTAL_AMOUNT = re.compile(rf"合共付出(?:的價格)?總額\(元\)(?:HKD|RMB|USD)?{_NUM}")
# 擬註銷 / 擬持作庫存：僅新版有。舊版缺失時留 None，不回退到累計股數。
_RE_CANCEL_SHARES = re.compile(rf"購回股份（擬註銷）數目{_NUM}")
_RE_TREASURY_SHARES = re.compile(rf"購回股份（擬持作庫存股份）數目{_NUM}")
# 購回授權決議日 = 方案基準日，對應 buyback_records.plan_board_date。
_RE_AUTH_DATE = re.compile(r"購回授權的決議獲通過的日期(\d{4})年(\d{1,2})月(\d{1,2})日")
# 授權下累計購回股數（跨報表累計，僅作交叉校驗，不與逐日金額相加）。
_RE_AUTH_CUMULATIVE = re.compile(
    rf"(?:根據購回授權在本交易所或其他證券交易所購回股份的數目"
    rf"|本年內至今天為止\(自普通決議案通過以來\)在貴交易所購回該等證券的數目)"
    rf"\(a\){_NUM}"
)
# A 部逐筆行：交易日 + 股數 + 最高價 + 最低價 + 付出總額。
_RE_ROW = re.compile(
    rf"(\d{{4}})年(\d{{1,2}})月(\d{{1,2}})日{_NUM}於本交易所進行"
    rf"(?:HKD|RMB|USD)?{_NUM}(?:HKD|RMB|USD)?{_NUM}(?:HKD|RMB|USD)?{_NUM}"
)
# 早期表单（2018 年前后）的 A 部行：購回方式寫「在貴交易所」而非「於本交易所進行」，
# 且「合共」後面沒有字段標籤，無法用合共標籤取值，只能從行結構取。
# 价格与总额必须约束为「恰好两位小数」：去空白后数字紧邻（如 289.00273.20），
# 用宽松的 [\d,]+(?:\.\d+)? 会把两个价格粘成 289.00273，金额被截成 82954.6。
# 早期表单港币报价恒为两位小数，这是可验证的版式特征。
_RE_ROW_LEGACY = re.compile(
    r"(\d{4})年(\d{1,2})月(\d{1,2})日([\d,]+)在貴交易所"
    r"(\d+\.\d{2})(\d+\.\d{2})([\d,]+\.\d{2})"
)
# 幣種：報表以 HKD 為主，雙櫃檯標的可能出現 RMB。
_RE_CURRENCY = re.compile(r"合共付出(?:的價格)?總額\(元\)(HKD|RMB|USD)")
# 舊版「沒有註銷」措辭：只說明尚未註銷，不代表擬註銷，不可當作擬註銷證據。
_RE_NOT_YET_CANCELLED = re.compile(r"購回股份\(或其他證券\)但沒有註銷")


def _to_float(raw: Optional[str]) -> Optional[float]:
    if not raw:
        return None
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def _iso(y: str, m: str, d: str) -> str:
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


@dataclass
class HkBuybackExtract:
    """单份翌日披露报表的解析结果。缺失一律 None，不写 0。"""

    has_chapter2: bool = False          # 无第二章節 = 当日无回购
    submit_date: Optional[str] = None   # 呈交日期
    trade_date: Optional[str] = None    # 交易日
    total_shares: Optional[float] = None      # 合共回购股数（股）
    total_amount: Optional[float] = None      # 合共付出总额（报表币种）
    currency: Optional[str] = None            # 币种 HKD/RMB/USD
    max_price: Optional[float] = None
    min_price: Optional[float] = None
    cancelled_shares: Optional[float] = None   # 拟注销股数（仅新版披露）
    treasury_shares: Optional[float] = None    # 拟持作库存股数（仅新版披露）
    plan_board_date: Optional[str] = None      # 回购授权决议日
    auth_cumulative_shares: Optional[float] = None  # 授权下累计股数（交叉校验用）
    not_yet_cancelled_note: bool = False  # 旧版「但沒有註銷」措辞
    legacy_form: bool = False              # 早期表单（I 部/II 部，无合共标签）
    quotes: dict[str, str] = field(default_factory=dict)

    @property
    def avg_price(self) -> Optional[float]:
        """成交均价 = 付出总额 / 回购股数。两者缺一则 None（不估算）。"""
        if self.total_amount and self.total_shares:
            return self.total_amount / self.total_shares
        return None


def _quote(text: str, match: Optional[re.Match]) -> Optional[str]:
    if not match:
        return None
    start = max(0, match.start() - 40)
    end = min(len(text), match.end() + 40)
    return re.sub(r"\s+", " ", text[start:end]).strip()


def parse_hk_buyback_text(text: str) -> HkBuybackExtract:
    out = HkBuybackExtract()
    # PDF 换行会把标签与数字切断，去空白后再匹配。
    normalized = re.sub(r"\s+", "", text)

    out.has_chapter2 = bool(_RE_CHAPTER2.search(normalized))
    if not out.has_chapter2:
        # 当日无回购（只有期权行权等），不算解析失败。
        return out

    m = _RE_SUBMIT_DATE.search(normalized)
    if m:
        out.submit_date = _iso(*m.groups())
        out.quotes["submit_date"] = _quote(normalized, m) or ""

    def grab(pattern: re.Pattern, attr: str, key: str) -> None:
        mm = pattern.search(normalized)
        if mm:
            setattr(out, attr, _to_float(mm.group(1)))
            q = _quote(normalized, mm)
            if q:
                out.quotes[key] = q

    grab(_RE_TOTAL_SHARES, "total_shares", "total_shares")
    grab(_RE_TOTAL_AMOUNT, "total_amount", "total_amount")
    grab(_RE_CANCEL_SHARES, "cancelled_shares", "cancelled_shares")
    grab(_RE_TREASURY_SHARES, "treasury_shares", "treasury_shares")
    grab(_RE_AUTH_CUMULATIVE, "auth_cumulative_shares", "auth_cumulative_shares")

    m = _RE_CURRENCY.search(normalized)
    if m:
        out.currency = m.group(1)

    m = _RE_AUTH_DATE.search(normalized)
    if m:
        out.plan_board_date = _iso(*m.groups())
        out.quotes["plan_board_date"] = _quote(normalized, m) or ""

    # 交易日与最高/最低价取 A 部第一笔；合共金额仍是权威总额。
    m = _RE_ROW.search(normalized)
    if m:
        out.trade_date = _iso(m.group(1), m.group(2), m.group(3))
        out.max_price = _to_float(m.group(5))
        out.min_price = _to_float(m.group(6))
        out.quotes["row"] = _quote(normalized, m) or ""

    # 早期表单兜底：合共字段没有标签，只能从 A 部行结构取值。
    # 行结构为「交易日 + 股数 + 最高价 + 最低价 + 付出总额」，多行则相加。
    if out.total_shares is None and out.total_amount is None:
        legacy_rows = _RE_ROW_LEGACY.findall(normalized)
        if legacy_rows:
            # 分组顺序：0=年 1=月 2=日 3=股数 4=最高价 5=最低价 6=付出总额
            shares_sum = sum(_to_float(r[3]) or 0.0 for r in legacy_rows)
            amount_sum = sum(_to_float(r[6]) or 0.0 for r in legacy_rows)
            # 合理性校验：早期表单无字段标签，解析错位时均价会明显异常
            # （实测错位时均价 0.57 / 8.33，真实应在数百港元）。
            # 校验不过宁可留空，也不能把错位数写进股东回报。
            plausible = (
                shares_sum > 0 and amount_sum > 0
                and 1.0 < amount_sum / shares_sum < 100_000.0
            )
            if plausible:
                first = legacy_rows[0]
                out.trade_date = out.trade_date or _iso(first[0], first[1], first[2])
                out.max_price = _to_float(first[4])
                out.min_price = _to_float(first[5])
                out.total_shares = shares_sum
                out.total_amount = amount_sum
                # 早期表单无币种标注，港股主板回购以港元计价。
                out.currency = out.currency or "HKD"
                out.legacy_form = True
                mm = _RE_ROW_LEGACY.search(normalized)
                if mm:
                    out.quotes["legacy_row"] = _quote(normalized, mm) or ""

    m = _RE_NOT_YET_CANCELLED.search(normalized)
    if m:
        out.not_yet_cancelled_note = True
        out.quotes["not_yet_cancelled"] = _quote(normalized, m) or ""

    return out
