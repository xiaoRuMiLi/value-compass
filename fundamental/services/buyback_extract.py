"""巨潮回购公告解析：从 PDF 原文抽取回购股数/金额/用途/注销情况。

口径要点（直接影响股东回报计算）：
- 回购用途分两类：①「用于实施股权激励计划及/或员工持股计划」——股份不注销，
  不是股东回报；②「用于依法注销减少注册资本」——才是真股东回报。
- 只有 ② 计入「回购注销」口径的股东回报；① 只能作为公司行为展示。
- 进展公告披露的是「累计」口径（截至某日累计回购），不是单次增量，
  因此同一方案的多份进展公告要按方案归并，不能直接相加。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

# 数字允许千分位逗号
_NUM = r"([\d,]+(?:\.\d+)?)"

_RE_ANNOUNCE_NO = re.compile(r"公告编号[：:]\s*([0-9\-]+)")
# 累计回购股数：两种常见写法——「累计回购股份数量为 X 股」（美的）与
# 「累计回购股份 X 股 / 已累计回购股份 X 股」（五粮液 2026 回购）。
# 用 search 取第一处「当月」数偏小；进展公告中真正的「累计」是「截至某日」那一处，
# 由调用方按 as_of_date 归并取最新一份，这里取文本中第一处匹配即可。
# 优先匹配「截至某日...已累计回购股份 X 股」的累计口径句（进展公告有两段：
# 当月 + 截至某日累计，必须取后者）；退化到普通累计句。
_RE_TOTAL_SHARES_ASOF = re.compile(
    rf"截至[^。]{{0,40}}?已累计回购(?:公司)?股份(?:数量为)?\s*{_NUM}\s*股"
)
_RE_TOTAL_SHARES = re.compile(
    rf"(?:已)?累计回购(?:公司)?股份(?:数量为)?\s*{_NUM}\s*股"
)
# 支付总金额：「支付的总金额为 X 元」（美的）与「已支付的总金额为人民币 X 元」（五粮液）。
# 同样优先取「截至某日」那一段的累计金额。
_RE_TOTAL_AMOUNT_ASOF = re.compile(
    rf"截至[^。]{{0,120}}?已支付的总金额为(?:人民币)?\s*{_NUM}\s*元"
)
_RE_TOTAL_AMOUNT = re.compile(rf"(?:已)?支付的总金额为(?:人民币)?\s*{_NUM}\s*元")
_RE_RATIO = re.compile(rf"占公司[^。；]{{0,12}}?总股本的\s*{_NUM}\s*%")
_RE_MAX_PRICE = re.compile(rf"最高成交价为\s*{_NUM}\s*元")
_RE_MIN_PRICE = re.compile(rf"最低成交价为\s*{_NUM}\s*元")
_RE_PLAN_CAP = re.compile(rf"回购金额为不超过\s*{_NUM}\s*亿元")
_RE_PLAN_FLOOR = re.compile(rf"不低于\s*{_NUM}\s*亿元")
_RE_PRICE_CAP = re.compile(rf"回购价格为不超过人民币\s*{_NUM}\s*元/股")
_RE_AS_OF = re.compile(r"截至\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_RE_BOARD_DATE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日召开[^。]{0,30}董事会")
# 注销股数：变更用途公告常只注销方案中的「剩余」部分，不能用累计回购股数代替。
_RE_REMAINING_CANCEL = re.compile(rf"剩余回购股份数量为\s*{_NUM}\s*股")
_RE_CANCEL_SHARES = re.compile(rf"(?:注销|拟注销)[^。；]{{0,30}}?股份数量为\s*{_NUM}\s*股")

# 用途判定：注销优先（一份公告可能同时提到历史激励用途与变更后的注销用途）
# 注销用途：除常见「依法注销减少注册资本」外，五粮液 2026 方案写「用于减少注册资本」，
# 法律含义相同（注销股本），必须纳入，否则注销金额会被漏掉。
_RE_USE_CANCEL = re.compile(
    r"用于依法注销减少注册资本|依法注销减少注册资本|用于注销|用于减少注册资本"
)
_RE_USE_INCENTIVE = re.compile(r"用于实施股权激励计划|员工持股计划")
# 用途变更语义：一份进展公告常同时出现「原用途=激励」与「变更为注销」，
# 直接 OR 会把两者都判真，必须识别变更方向才能得到最终用途。
_RE_USE_CHANGED_TO_CANCEL = re.compile(r"用途从[^。]{0,40}?变更为[^。]{0,20}?(?:依法注销减少注册资本|注销)")
_RE_USE_CHANGED_TO_INCENTIVE = re.compile(r"用途从[^。]{0,40}?变更为[^。]{0,20}?(?:股权激励|员工持股)")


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
class BuybackExtract:
    """单份回购公告的解析结果。字段缺失一律为 None，不写 0。"""

    announce_no: Optional[str] = None
    as_of_date: Optional[str] = None          # 累计口径的截止日
    plan_board_date: Optional[str] = None     # 方案董事会日期
    total_shares: Optional[float] = None      # 累计回购股数（股）
    total_amount: Optional[float] = None      # 累计支付金额（元，不含交易费用）
    ratio_of_total: Optional[float] = None    # 占总股本比例（%）
    max_price: Optional[float] = None
    min_price: Optional[float] = None
    plan_amount_cap_yi: Optional[float] = None     # 方案金额上限（亿元）
    plan_amount_floor_yi: Optional[float] = None   # 方案金额下限（亿元）
    plan_price_cap: Optional[float] = None         # 方案价格上限（元/股）
    use_for_cancellation: bool = False       # 文本是否提到注销用途
    use_for_incentive: bool = False          # 文本是否提到激励用途
    final_use: Optional[str] = None          # "cancellation" / "incentive" / None（判不出）
    use_changed: bool = False                # 公告是否披露了用途变更
    cancelled_shares: Optional[float] = None  # 明确披露的注销股数（部分注销时小于累计）
    quotes: dict[str, str] = field(default_factory=dict)

    @property
    def avg_price(self) -> Optional[float]:
        """实际成交均价 = 支付总金额 / 累计股数。两者缺一则 None（不估算）。"""
        if self.total_amount and self.total_shares:
            return self.total_amount / self.total_shares
        return None


def _quote(text: str, match: Optional[re.Match]) -> Optional[str]:
    """取引文：向前后各取一段，去掉换行，供前端展示出处。"""
    if not match:
        return None
    start = max(0, match.start() - 40)
    end = min(len(text), match.end() + 40)
    return re.sub(r"\s+", " ", text[start:end]).strip()


def parse_buyback_text(text: str) -> BuybackExtract:
    out = BuybackExtract()
    normalized = re.sub(r"\s+", "", text)  # PDF 换行会把句子切断，去空白后再匹配

    def grab(pattern: re.Pattern, attr: str, key: str,
             prefer: re.Pattern | None = None) -> None:
        # prefer：先试更明确的「截至某日累计」句，命中则用；否则回退到宽松句。
        m = (prefer.search(normalized) if prefer else None) or pattern.search(normalized)
        if m:
            setattr(out, attr, _to_float(m.group(1)))
            q = _quote(normalized, m)
            if q:
                out.quotes[key] = q

    m = _RE_ANNOUNCE_NO.search(normalized)
    if m:
        out.announce_no = m.group(1)
    grab(_RE_TOTAL_SHARES, "total_shares", "total_shares", prefer=_RE_TOTAL_SHARES_ASOF)
    grab(_RE_TOTAL_AMOUNT, "total_amount", "total_amount", prefer=_RE_TOTAL_AMOUNT_ASOF)
    grab(_RE_RATIO, "ratio_of_total", "ratio_of_total")
    grab(_RE_MAX_PRICE, "max_price", "max_price")
    grab(_RE_MIN_PRICE, "min_price", "min_price")
    grab(_RE_PLAN_CAP, "plan_amount_cap_yi", "plan_amount_cap")
    grab(_RE_PLAN_FLOOR, "plan_amount_floor_yi", "plan_amount_floor")
    grab(_RE_PRICE_CAP, "plan_price_cap", "plan_price_cap")
    # 注销股数优先取「剩余回购股份数量」（部分注销），其次取明确写的注销股数；
    # 都没有则留 None，由调用方决定是否回退到累计股数（回退会高估注销规模）。
    for pattern, key in ((_RE_REMAINING_CANCEL, "remaining_cancel"), (_RE_CANCEL_SHARES, "cancel_shares")):
        m = pattern.search(normalized)
        if m:
            out.cancelled_shares = _to_float(m.group(1))
            q = _quote(normalized, m)
            if q:
                out.quotes[key] = q
            break

    m = _RE_AS_OF.search(normalized)
    if m:
        out.as_of_date = _iso(*m.groups())
    m = _RE_BOARD_DATE.search(normalized)
    if m:
        out.plan_board_date = _iso(*m.groups())

    out.use_for_cancellation = bool(_RE_USE_CANCEL.search(normalized))
    out.use_for_incentive = bool(_RE_USE_INCENTIVE.search(normalized))
    # 最终用途：变更方向优先；无变更则按文本出现的用途定；两者都出现且无变更语义 → 判不出。
    m_to_cancel = _RE_USE_CHANGED_TO_CANCEL.search(normalized)
    m_to_incentive = _RE_USE_CHANGED_TO_INCENTIVE.search(normalized)
    if m_to_cancel:
        out.final_use = "cancellation"
        out.use_changed = True
    elif m_to_incentive:
        out.final_use = "incentive"
        out.use_changed = True
    elif out.use_for_cancellation and not out.use_for_incentive:
        out.final_use = "cancellation"
    elif out.use_for_incentive and not out.use_for_cancellation:
        out.final_use = "incentive"
    for key, pattern in (("use_cancellation", _RE_USE_CANCEL), ("use_incentive", _RE_USE_INCENTIVE)):
        m = pattern.search(normalized)
        if m:
            out.quotes[key] = _quote(normalized, m) or ""
    if m_to_cancel:
        out.quotes["use_changed"] = _quote(normalized, m_to_cancel) or ""
    return out
