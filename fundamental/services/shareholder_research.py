"""股东研究页数据编排：股东结构、股东户数、北向、基金、回报与 TSR。

口径铁律：
- 回购只有「注销减少注册资本」才是股东回报；股权激励/员工持股不是。
- 进展公告是累计口径，同一方案（董事会日期/方案标识）只取最新一份，严禁相加。
- 分红复投 TSR：用除权日收盘价把现金分红换成股份再投入（真实复投）；
  「回购注销」不产生现金，不应作为现金再投入重复计算，只在另一口径单独展示。
- 数字缺失一律 None，不写 0；港股融资额无数据源则明确标「不明」。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from fundamental.storage import db
from fundamental.utils.symbols import parse_symbol

# 回购用途 → 是否算股东回报
_CANCEL = "cancellation"


def _rows(conn, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    conn.row_factory = None
    cur = conn.execute(sql, params)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _stock(conn, symbol: str) -> tuple[int, str]:
    code, market = parse_symbol(symbol)
    row = conn.execute(
        "select id, name from stocks where code=? and market=?", (code, market.value)
    ).fetchone()
    if not row:
        raise LookupError(f"股票未入库: {symbol}")
    return row[0], row[1]


def _latest_date(conn, table: str, stock_id: int, col: str = "end_date") -> str | None:
    row = conn.execute(f"select max({col}) from {table} where stock_id=?", (stock_id,)).fetchone()
    return row[0] if row else None


# ---------- 1. 十大股东历年变化 ----------

def top_holders_history(conn, stock_id: int) -> dict[str, Any]:
    rows = _rows(
        conn,
        "select report_date, rank, holder_name, hold_num, hold_ratio, is_new, change_num, "
        "change_ratio, shares_type, is_holdorg from top_holders where stock_id=? "
        "order by report_date, rank",
        (stock_id,),
    )
    periods = sorted({r["report_date"] for r in rows}, reverse=True)
    # 按股东名做时间序列（多个报告期持仓变化），供折线叠加
    by_holder: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_holder.setdefault(r["holder_name"], []).append(
            {"date": r["report_date"], "shares": r["hold_num"],
             "ratio": r["hold_ratio"], "rank": r["rank"], "is_new": r["is_new"]}
        )
    series = [
        {"name": name, "points": sorted(points, key=lambda p: p["date"])}
        for name, points in by_holder.items()
    ]
    # 每期新进 / 退出（对比上一期）
    turns: dict[str, dict[str, list[str]]] = {}
    sets = {
        d: {r["holder_name"] for r in rows if r["report_date"] == d} for d in periods
    }
    for i, d in enumerate(periods):
        prev = sets[periods[i + 1]] if i + 1 < len(periods) else set()
        cur = sets[d]
        turns[d] = {"entered": sorted(cur - prev), "exited": sorted(prev - cur)}
    # 自然人（is_holdorg=0）足迹：跨报告期持仓变化，不臆测买卖价位（无成交数据）
    person_rows = [r for r in rows if r.get("is_holdorg") == 0]
    persons: dict[str, list[dict[str, Any]]] = {}
    for r in person_rows:
        persons.setdefault(r["holder_name"], []).append({
            "date": r["report_date"], "shares": r["hold_num"], "ratio": r["hold_ratio"],
            "rank": r["rank"], "is_new": r["is_new"],
        })
    footprints = []
    for name, pts in persons.items():
        pts.sort(key=lambda p: p["date"])
        if len(pts) < 2:
            continue  # 只出现一期的无法构成「足迹」
        first, last = pts[0], pts[-1]
        delta = (last["shares"] or 0) - (first["shares"] or 0)
        footprints.append({
            "name": name, "first_date": first["date"], "last_date": last["date"],
            "first_shares": first["shares"], "last_shares": last["shares"],
            "change_shares": delta, "appearances": len(pts), "points": pts,
        })
    footprints.sort(key=lambda f: abs(f["change_shares"]), reverse=True)

    return {"periods": periods, "series": series, "turnover": turns,
            "total_records": len(rows), "individual_footprints": footprints,
            "individual_note": "自然人股东由「是否机构=否」识别；仅记录各期披露持股，未披露的买卖价位不臆测。"}


# ---------- 2. 股东户数 + 股价 ----------

def holder_count_series(conn, stock_id: int) -> list[dict[str, Any]]:
    rows = _rows(
        conn,
        "select end_date, holder_total_num, total_num_ratio, avg_free_shares, "
        "price, avg_hold_amt from holder_number_history where stock_id=? order by end_date",
        (stock_id,),
    )
    return rows


def price_series(conn, stock_id: int, start: str | None = None) -> list[dict[str, Any]]:
    sql = "select trade_date, close from kline where stock_id=?"
    params: list[Any] = [stock_id]
    if start:
        sql += " and trade_date>=?"
        params.append(start)
    sql += " order by trade_date"
    return _rows(conn, sql, tuple(params))


# ---------- 3. 北向持股 ----------

def northbound_series(conn, stock_id: int) -> dict[str, Any]:
    rows = _rows(
        conn,
        "select trade_date, hold_shares, hold_ratio from northbound "
        "where stock_id=? order by trade_date",
        (stock_id,),
    )
    # 北向接口只保留近期日度快照，明确标注覆盖范围，不伪装成全历史
    return {"rows": rows, "coverage": (
        f"{rows[0]['trade_date']} 至 {rows[-1]['trade_date']}" if rows else "无数据"
    ), "count": len(rows)}


# ---------- 4. 股东回报：分红 + 回购注销 ----------

def _dedup_dividends(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple] = set()
    out = []
    for r in rows:
        key = (r.get("ex_date"), r.get("cash_per_share"), r.get("bonus_ratio"), r.get("transfer_ratio"))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return sorted(out, key=lambda x: x.get("ex_date") or "")


def dividend_series(conn, stock_id: int) -> list[dict[str, Any]]:
    rows = _rows(
        conn,
        "select plan_notice_date, ex_date, cash_per_share, bonus_ratio, transfer_ratio, currency "
        "from dividends where stock_id=?",
        (stock_id,),
    )
    return _dedup_dividends(rows)


def buyback_summary(conn, stock_id: int) -> dict[str, Any]:
    """按方案归并回购，只取每个方案最新累计值；区分注销/激励。

    归并键 = plan_board_date（方案董事会日期），同一方案的多份进展公告只保留
    as_of_date 最新的一份。按 as_of_date 归并会把同一方案的不同截止日当成多个方案累加，
    导致注销金额虚增数倍——必须按方案归并且不相加。
    """
    rows = _rows(
        conn,
        "select id, announce_date, announce_no, action_type, progress, shares, amount, "
        "cancelled_shares, cancelled_amount, as_of_date, plan_board_date, source_url, source_quote "
        "from buyback_records where stock_id=? order by announce_date",
        (stock_id,),
    )
    # 按方案（董事会日期）分组，组内取累计截止日最新的一份
    by_scheme: dict[str, dict[str, Any]] = {}
    for r in rows:
        # 同一方案内，按 as_of_date 排序后取最新；as_of_date 缺失时用公告日期兜底
        key = r.get("plan_board_date") or f"nodate-{r['id']}"
        progress_key = (r.get("progress") or "unknown", key)
        full_key = f"{progress_key[0]}|{key}"
        prev = by_scheme.get(full_key)
        cur_sort = (r.get("as_of_date") or r["announce_date"] or "")
        if prev is None or cur_sort >= (prev.get("as_of_date") or prev["announce_date"] or ""):
            by_scheme[full_key] = r
    merged = sorted(
        by_scheme.values(),
        key=lambda x: x.get("as_of_date") or x["announce_date"] or "",
    )
    cancellations = [r for r in merged if r.get("progress") == _CANCEL]
    incentives = [r for r in merged if r.get("progress") == "incentive"]
    # 注销金额：只在公告明确披露 cancelled_amount 时计入；NULL 不补 0、不拿累计额代替。
    cancel_amounts = [r["cancelled_amount"] for r in cancellations if r.get("cancelled_amount") is not None]
    cancel_shares = [r["cancelled_shares"] for r in cancellations if r.get("cancelled_shares") is not None]
    total_cancel_amount = sum(cancel_amounts) if cancel_amounts else None
    total_cancel_shares = sum(cancel_shares) if cancel_shares else None
    return {
        "by_scheme": merged,
        "scheme_count": len(merged),
        "cancellation_schemes": len(cancellations),
        "incentive_schemes": len(incentives),
        "total_cancelled_amount_yi": round(total_cancel_amount / 1e8, 2) if total_cancel_amount is not None else None,
        "total_cancelled_shares_yi_shares": round(total_cancel_shares / 1e8, 4) if total_cancel_shares is not None else None,
        "note": "按方案董事会日期归并，同一方案只取最新累计公告（绝不相加）；只有明确披露注销金额的公告计入注销回报，缺失不补 0；激励/员工持股不计。",
    }


# ---------- 5. TSR（分红复投，区间可精确复利） ----------

def compute_tsr(
    prices: list[dict[str, Any]],
    dividends: list[dict[str, Any]],
    start: str,
    end: str,
) -> dict[str, Any]:
    """分红复投总回报：每次除权日用当日收盘价把现金股利买入股票。"""
    price_by_date = {p["trade_date"]: p["close"] for p in prices if p.get("close")}
    dates = sorted(d for d in price_by_date if start <= d <= end)
    if len(dates) < 2:
        return {"start": start, "end": end, "tsr": None,
                "note": "区间内交易日不足 2 天，无法计算"}
    start_d, end_d = dates[0], dates[-1]
    p0, p1 = price_by_date[start_d], price_by_date[end_d]
    if not p0 or not p1:
        return {"start": start, "end": end, "tsr": None, "note": "价格缺失"}

    # 复投：持有 1 股起，遇除权日现金分红按当日收盘价折算增持
    shares = 1.0
    cash_dividend = 0.0
    for div in dividends:
        ex = div.get("ex_date")
        cps = div.get("cash_per_share")
        if not ex or not cps or not (start_d <= ex <= end_d):
            continue
        # 除权日若非交易日，用最近的前一交易日收盘价
        px = price_by_date.get(ex)
        if px is None:
            earlier = [d for d in price_by_date if start_d <= d <= ex]
            px = price_by_date[earlier[-1]] if earlier else None
        if not px:
            continue
        cash = shares * cps
        cash_dividend += cash
        shares += cash / px
    final_value = shares * p1
    tsr = final_value / p0 - 1.0
    days = (date.fromisoformat(end_d) - date.fromisoformat(start_d)).days
    years = days / 365.25
    cagr = (1 + tsr) ** (1 / years) - 1 if years > 0 and tsr > -1 else None
    price_only = p1 / p0 - 1
    return {
        "start": start_d, "end": end_d,
        "price_return": round(price_only, 6),
        "tsr_reinvested": round(tsr, 6),
        "cagr": round(cagr, 6) if cagr is not None else None,
        "cumulative_cash_dividend_per_initial_share": round(cash_dividend, 4),
        "final_shares_after_reinvest": round(shares, 6),
        "note": "TSR = 分红按除权日收盘价复投后的期末市值 / 期初投入 - 1；回购注销为现金回报以外的口径，不重复计入复投。",
    }


# ---------- 6. 融资额 ----------

def equity_raising_summary(conn, stock_id: int, is_hk: bool) -> dict[str, Any]:
    if is_hk:
        return {"known": False, "total_yi": None, "items": [],
                "note": "融资额不明：东财 A 股筹资分布接口不覆盖港股，未找到可靠一手来源。"}
    rows = _rows(
        conn,
        "select raise_date, raise_type, amount, currency, source_url, source_quote "
        "from equity_raising where stock_id=? order by raise_date",
        (stock_id,),
    )
    if not rows:
        return {"known": False, "total_yi": None, "items": [],
                "note": "融资额不明：数据源未返回该股票的筹资记录。"}
    total = sum(r["amount"] or 0 for r in rows if r["currency"] == "CNY")
    return {"known": True, "total_yi": round(total / 1e8, 2), "items": rows,
            "note": "累计净募资额（首发+增发+配股），来自东财 F10 筹资分布原始表。"}


# ---------- 7. 页首指标 ----------

def _total_shares(conn, stock_id: int) -> float | None:
    """反推总股本：company_profile 优先；否则用第一大股东持股/占比。"""
    row = conn.execute(
        "select total_shares from company_profile where stock_id=? and total_shares>0 "
        "order by updated_at desc limit 1", (stock_id,)
    ).fetchone()
    if row and row[0]:
        return float(row[0])
    row = conn.execute(
        "select hold_num, hold_ratio from top_holders where stock_id=? and rank=1 "
        "order by report_date desc limit 1", (stock_id,)
    ).fetchone()
    if row and row[0] and row[1]:
        return float(row[0]) / (float(row[1]) / 100.0)
    return None


def headline(conn, stock_id: int, symbol: str, market_value: float | None) -> dict[str, Any]:
    nb = _rows(conn, "select hold_shares, hold_ratio, trade_date from northbound where stock_id=? "
                     "order by trade_date desc limit 1", (stock_id,))
    fund = _rows(conn, "select sum(hold_num) as total, sum(hold_market_value) as mv, max(end_date) as d "
                       "from fund_holdings where stock_id=?", (stock_id,))
    divs = dividend_series(conn, stock_id)
    # 当前股息率 = 最近 12 个月每股现金分红 / 最新收盘价
    last_px_row = conn.execute(
        "select close from kline where stock_id=? order by trade_date desc limit 1", (stock_id,)
    ).fetchone()
    last_px = last_px_row[0] if last_px_row else None
    today = date.today().isoformat()
    one_year_ago = f"{int(today[:4]) - 1}{today[4:]}"
    trailing = 0.0
    for d in divs:
        ex = d.get("ex_date") or ""
        if one_year_ago <= ex <= today and d.get("cash_per_share"):
            trailing += d["cash_per_share"]
    div_yield = round(trailing / last_px, 6) if last_px and trailing else None
    return {
        "market_value_yi": round(market_value / 1e8, 2) if market_value else None,
        "northbound_shares": nb[0]["hold_shares"] if nb else None,
        "northbound_ratio": nb[0]["hold_ratio"] if nb else None,
        "northbound_date": nb[0]["trade_date"] if nb else None,
        "fund_holdings_total": fund[0]["total"] if fund else None,
        "fund_holdings_market_value": fund[0]["mv"] if fund else None,
        "fund_holdings_date": fund[0]["d"] if fund else None,
        "dividend_yield_ttm": div_yield,
        "trailing_cash_dividend_per_share": round(trailing, 4) if trailing else None,
        "latest_close": last_px,
    }


# ---------- 主入口 ----------

def build_shareholder_research(symbol: str, start: str | None = None, end: str | None = None) -> dict[str, Any]:
    conn = db.connect()
    try:
        stock_id, name = _stock(conn, symbol)
        code, market = parse_symbol(symbol)
        is_hk = market.value == "HK"
        # 市值：最新股本 × 最新收盘价（股本取 northbound/TopHolders 之外，用 stocks.shares 若有）
        total_shares = _total_shares(conn, stock_id)
        market_value = None
        last_px_row = conn.execute(
            "select close from kline where stock_id=? order by trade_date desc limit 1", (stock_id,)
        ).fetchone()
        if total_shares and last_px_row and last_px_row[0]:
            market_value = total_shares * float(last_px_row[0])

        prices = price_series(conn, stock_id)
        divs = dividend_series(conn, stock_id)
        # 默认 TSR 区间：近 5 年
        s = start or (f"{date.today().year - 5}-01-01")
        e = end or date.today().isoformat()

        return {
            "symbol": symbol, "code": code, "name": name,
            "headline": headline(conn, stock_id, symbol, market_value),
            "top_holders": top_holders_history(conn, stock_id),
            "holder_count": holder_count_series(conn, stock_id),
            "northbound": northbound_series(conn, stock_id),
            "buyback": buyback_summary(conn, stock_id),
            "dividends": divs,
            "equity_raising": equity_raising_summary(conn, stock_id, is_hk),
            "prices": prices,
            "tsr": compute_tsr(prices, divs, s, e),
            "tsr_range": {"start": s, "end": e},
            "data_note": "港股无北向持股与 A 股回购公告，相关图表会标注不适用；融资额不明不写 0。",
        }
    finally:
        conn.close()
