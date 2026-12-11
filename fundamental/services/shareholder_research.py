"""股东研究页数据编排：股东结构、股东户数、北向、基金、回报与 TSR。

口径铁律：
- 回购只有「注销减少注册资本」才是股东回报；股权激励/员工持股不是。
- 进展公告是累计口径，同一方案（董事会日期/方案标识）只取最新一份，严禁相加。
- 分红复投 TSR：用除权日收盘价把现金分红换成股份再投入（真实复投）；
  「回购注销」不产生现金，不应作为现金再投入重复计算，只在另一口径单独展示。
- 数字缺失一律 None，不写 0；港股融资额无数据源则明确标「不明」。
"""

from __future__ import annotations

import json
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


# ---------- 1b. 港股主要股东权益披露 ----------

def hk_major_holders_series(conn, stock_id: int) -> dict[str, Any]:
    """港股主要股东权益（东财 F10 转载港交所披露，带报告期）。

    接口不返回占比，用报告期当时的总股本折算；报告期总股本取股本变动表中
    变动日不晚于报告期的最新一期，缺股本则占比留 None，不拿当前股本倒推。
    """
    has_table = conn.execute(
        "select 1 from sqlite_master where type='table' and name='hk_major_holders'"
    ).fetchone()
    rows = _rows(
        conn,
        "select report_date, holder_name, hold_shares, share_type, source "
        "from hk_major_holders where stock_id=? order by report_date desc, hold_shares desc",
        (stock_id,),
    ) if has_table else []
    by_period: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_period.setdefault(r["report_date"], []).append(r)
    periods = []
    for report_date, holders in sorted(by_period.items(), reverse=True):
        cap_row = conn.execute(
            "select total_shares from share_capital_history where stock_id=? "
            "and change_date<=? and total_shares>0 order by change_date desc limit 1",
            (stock_id, report_date),
        ).fetchone()
        total = float(cap_row[0]) if cap_row and cap_row[0] else None
        items = []
        for h in holders:
            shares = h.get("hold_shares")
            items.append({
                "holder_name": h["holder_name"],
                "hold_shares": shares,
                "share_type": h.get("share_type"),
                "ratio_pct": round(shares / total * 100, 4) if shares and total else None,
            })
        periods.append({"report_date": report_date, "total_shares": total, "holders": items})
    return {
        "rows": rows,
        "periods": periods,
        "count": len(rows),
        "note": (
            "港股无 A 股式十大股东表；这里展示港交所权益披露的主要股东（东财港股 F10 转载），"
            "带报告期。接口不提供占比，占比按报告期当时总股本折算；"
            "报告期总股本缺失时占比留空，不拿当前股本倒推。"
            + ("" if periods else " 暂无数据，不补 0。")
        ),
    }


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


# ---------- 3b. 港股通（南向）持股 ----------

def southbound_series(conn, stock_id: int) -> dict[str, Any]:
    """港股通南向持股日序列（底层港交所 CCASS）。

    沪深通道在东财报表里是同一份合并持股数，采集时已按交易日去重。
    免费接口只保留近端约两年，覆盖区间必须显式带出，不伪造更早数据。
    """
    has_table = conn.execute(
        "select 1 from sqlite_master where type='table' and name='southbound_holdings'"
    ).fetchone()
    rows = _rows(
        conn,
        "select trade_date, hold_shares, hold_market_cap, hold_shares_ratio, "
        "close_price, participant_num from southbound_holdings "
        "where stock_id=? order by trade_date",
        (stock_id,),
    ) if has_table else []
    return {
        "rows": rows,
        "count": len(rows),
        "coverage": {
            "start": rows[0]["trade_date"] if rows else None,
            "end": rows[-1]["trade_date"] if rows else None,
        },
        "note": (
            "港股通（南向）持股来自港交所 CCASS 参与者持股，经东财免费接口获取；"
            "港股通(沪)/(深)为同一份合并持股数，按交易日去重未相加。"
            + (f" 实际覆盖 {rows[0]['trade_date']} ~ {rows[-1]['trade_date']}，"
               "免费接口不保留更早数据，故不展示更早区间。" if rows else " 暂无数据。")
        ),
    }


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


# ---------- 分红/回购按年金额对照（同量纲） ----------

def dividend_amount_by_year(
    dividends: list[dict[str, Any]],
    capital_rows: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """按除权日当时的总股本，把每股现金分红折算成现金总额。

    股本取 share_capital_history 中变动日不晚于除权日的最新一期。没有当时股本
    一律不补 0、也不拿最新股本倒推：该年金额留 None 并标记不完整。
    """
    caps = sorted(
        (r for r in capital_rows if r.get("change_date") and r.get("total_shares")),
        key=lambda r: str(r["change_date"]),
    )
    out: dict[str, dict[str, Any]] = {}
    unknown_dates: list[str] = []
    for d in dividends:
        ex = str(d.get("ex_date") or "")
        cps = d.get("cash_per_share")
        if not ex or not cps:
            continue
        year = ex[:4]
        entry = out.setdefault(
            year, {"dividend_per_share": 0.0, "dividend_amount": 0.0, "amount_complete": True}
        )
        entry["dividend_per_share"] += float(cps)
        applicable = [r for r in caps if str(r["change_date"]) <= ex]
        if applicable:
            entry["dividend_amount"] += float(cps) * float(applicable[-1]["total_shares"])
        else:
            entry["amount_complete"] = False
            unknown_dates.append(ex)
    for entry in out.values():
        entry["dividend_per_share"] = round(entry["dividend_per_share"], 6)
        entry["dividend_amount"] = (
            round(entry["dividend_amount"], 2) if entry["amount_complete"] else None
        )
    return out, unknown_dates


def close_on_or_before(
    price_by_date: dict[str, float], target: str, not_before: str | None = None
) -> tuple[float | None, str | None]:
    """取不晚于 target 的最近交易日收盘价；可设下界 not_before。"""
    candidates = [
        d for d in price_by_date
        if d <= target and (not_before is None or d >= not_before)
    ]
    if not candidates:
        return None, None
    d = max(candidates)
    return price_by_date[d], d


def _shares_at_year_end(capital_rows: list[dict[str, Any]], year: str) -> tuple[float | None, str | None]:
    """取该年末（变动日不晚于 YYYY-12-31）的最新一期总股本。

    股本变动稀疏（如茅台 2014→2025 无变动），必须向后继承最近一期，不能因当年
    无变动就留空；也不能拿未来股本倒推历史（会严重高估早期每股回报）。
    """
    cutoff = f"{year}-12-31"
    applicable = [
        r for r in capital_rows
        if r.get("change_date") and str(r["change_date"]) <= cutoff and r.get("total_shares")
    ]
    if not applicable:
        return None, None
    latest = max(applicable, key=lambda r: str(r["change_date"]))
    return float(latest["total_shares"]), str(latest["change_date"])


def shareholder_return_summary(
    dividends: list[dict[str, Any]],
    capital_rows: list[dict[str, Any]],
    buyback: dict[str, Any],
    current_shares: float | None,
    latest_close: float | None,
    buyback_coverage: dict[int, dict[str, Any]] | None = None,
    buyback_checked: bool = False,
    year_end_prices: dict[str, tuple[float, str]] | None = None,
    dividend_ex_prices: dict[str, tuple[float, str]] | None = None,
    year_start_prices: dict[str, tuple[float, str]] | None = None,
) -> dict[str, Any]:
    """分红总额与回购金额按年并列；派生每股回报与回报率。

    主口径「当期股息率」= 当年每股现金分红 ÷ 除权日收盘价（用户选定：分红发生
    当时的股价）；「当期回报率」= 当年合计金额 ÷ 当期股本 ÷ 该参考价。
    另提供年初/年末收盘价供图表叠加与对照。旧的「按当前股本/股价折算」字段
    保留兼容，只表示历史累计回报相对今天市值的比例。

    合计只用于派生口径：历年名义金额未折现、未复投，不等于年化收益率。
    注销是否真正生效仍以总股本变动为准，不由回购金额推断。
    """
    year_end_prices = year_end_prices or {}
    dividend_ex_prices = dividend_ex_prices or {}
    year_start_prices = year_start_prices or {}
    div_ccys = {
        d.get("currency") for d in dividends
        if d.get("ex_date") and d.get("cash_per_share") and d.get("currency")
    }
    bb_ccy = buyback.get("currency")
    currency = bb_ccy or (next(iter(div_ccys)) if len(div_ccys) == 1 else None)
    if len(div_ccys) > 1 or (div_ccys and bb_ccy and div_ccys != {bb_ccy}):
        return {
            "rows": [], "currency": currency,
            "totals": {"dividend_amount": None, "buyback_amount": None, "combined_amount": None,
                      "common_start": None, "common_end": None, "common_years_count": 0,
                      "excluded_years": [], "buyback_years_count": 0,
                      "buyback_first_year": None, "buyback_last_year": None},
            "current": {"shares": current_shares, "price": latest_close,
                        "dividend_per_share": None, "buyback_per_share": None,
                        "combined_per_share": None, "yield_on_price": None},
            "note": "分红与回购币种不一致，金额不相加，也不折算每股回报。",
        }

    div_by_year, unknown = dividend_amount_by_year(dividends, capital_rows)
    buyback_by_year: dict[str, float] = {}
    is_hk = bool(buyback.get("is_hk_daily"))
    for s in buyback.get("by_scheme") or []:
        year = str(s.get("as_of_date") or s.get("announce_date") or "")[:4]
        if not year:
            continue
        # 港股逐日金额直接相加；A 股只取明确披露的注销金额。
        amount = s.get("amount") if is_hk else s.get("cancelled_amount")
        if amount is None:
            continue
        buyback_by_year[year] = buyback_by_year.get(year, 0.0) + float(amount)

    coverage = buyback_coverage or {}
    years = sorted(set(div_by_year) | set(buyback_by_year))
    rows: list[dict[str, Any]] = []
    for y in years:
        d = div_by_year.get(y, {})
        div_amt = d.get("dividend_amount")
        bb_amt = buyback_by_year.get(y)
        status = "reported" if bb_amt is not None else "no_disclosure"
        if bb_amt is None and y.isdigit() and int(y) in coverage:
            cov = coverage[int(y)]
            # 检索到报表、解析无失败、但没有任何一份含回购 → 已核查确认当年无回购，
            # 金额记 0；「0 份报表」只说明没查到披露，不能当零回购。
            if (cov.get("announcements") or 0) > 0 and (cov.get("parse_failed") or 0) == 0 \
                    and (cov.get("with_buyback") or 0) == 0:
                bb_amt = 0.0
                status = "checked_no_buyback"
            elif cov.get("parse_failed"):
                status = "incomplete"
        elif bb_amt is None and buyback_checked:
            # A 股：已对该股跑过巨潮回购公告全量采集（关键词「回购」，覆盖历年），
            # 该分红年份无任何回购方案/注销记录 → 已核查确认当年无回购注销，
            # 金额记 0 并参与合计。未采集过的股票绝不走这里（缺数仍留 None）。
            bb_amt = 0.0
            status = "checked_no_buyback"
        combined = (
            round(div_amt + bb_amt, 2)
            if div_amt is not None and bb_amt is not None else None
        )
        # 旧口径（保留兼容）：该年合计金额 ÷ 末期总股本 ÷ 末期股价。
        per_share_now = combined / current_shares if combined is not None and current_shares else None
        # 当期股本（变动日不晚于该年末的最近一期）
        period_shares, shares_date = _shares_at_year_end(capital_rows, y)
        per_share_period = combined / period_shares if combined is not None and period_shares else None
        # 三个价格时点：除权日（主口径）、年末收盘（对照）、年初收盘（对照）
        ex = dividend_ex_prices.get(y)
        ex_close, ex_date = (ex[0], ex[1]) if ex else (None, None)
        ye = year_end_prices.get(y)
        year_end_close, year_end_date = (ye[0], ye[1]) if ye else (None, None)
        ys = year_start_prices.get(y)
        year_start_close, year_start_date = (ys[0], ys[1]) if ys else (None, None)
        # 股息率 = 当年每股分红 ÷ 除权日收盘价（分红发生当时的股价）
        dps = d.get("dividend_per_share")
        dividend_yield = (
            round(dps / ex_close, 6)
            if dps is not None and ex_close else None
        )
        # 当期回报率 = 合计每股回报 ÷ 除权日价（无分红年份退化为年末收盘价）
        ref_close, ref_date = (ex_close, ex_date) if ex_close else (year_end_close, year_end_date)
        rows.append({
            "year": y,
            "dividend_per_share": dps,
            "dividend_amount": div_amt,
            "buyback_amount": round(bb_amt, 2) if bb_amt is not None else None,
            "combined_amount": combined,
            "buyback_status": status,
            # 旧字段：末期口径，勿再用于展示
            "combined_per_share_current": round(per_share_now, 4) if per_share_now is not None else None,
            "yield_on_current_price": (
                round(per_share_now / latest_close, 6)
                if per_share_now is not None and latest_close else None
            ),
            # 当期股本
            "period_shares": period_shares,
            "period_shares_date": shares_date,
            # 价格：除权日（主口径）/ 年末 / 年初
            "ex_date_close": ex_close,
            "ex_date": ex_date,
            "year_end_close": year_end_close,
            "year_end_date": year_end_date,
            "year_start_close": year_start_close,
            "year_start_date": year_start_date,
            "ref_close": ref_close,
            "ref_close_date": ref_date,
            # 旧字段名保留（= 年末收盘价），兼容旧缓存
            "period_close": year_end_close,
            "period_close_date": year_end_date,
            "combined_per_share": round(per_share_period, 4) if per_share_period is not None else None,
            "dividend_yield": dividend_yield,
            "yield_on_period_price": (
                round(per_share_period / ref_close, 6)
                if per_share_period is not None and ref_close else None
            ),
            "amount_complete": bool(d.get("amount_complete", True)),
        })

    all_div = (
        round(sum(r["dividend_amount"] for r in rows if r["dividend_amount"] is not None), 2)
        if all(r["dividend_amount"] is not None for r in rows) and rows else None
    )
    # 回购累计按「有披露的年份」相加；中间年份无记录不等于没有回购数据可加，
    # 不能因此把整列标成不明，但必须写明覆盖了多少年。
    bb_years = [r["year"] for r in rows if r["buyback_amount"] is not None]
    all_bb = (
        round(sum(r["buyback_amount"] for r in rows if r["buyback_amount"] is not None), 2)
        if bb_years else None
    )
    # 两套数据覆盖年份不同（腾讯分红 2005 起、回购披露 2009 起且中间有断档），
    # 合计只能取两边都有数的年份，否则会把「无披露」当成「没回购」而低估每股回报。
    common = [r for r in rows if r["combined_amount"] is not None]
    excluded = [r["year"] for r in rows if r["combined_amount"] is None]
    common_div = round(sum(r["dividend_amount"] for r in common), 2) if common else None
    common_bb = round(sum(r["buyback_amount"] for r in common), 2) if common else None
    combined = round(common_div + common_bb, 2) if common_div is not None else None
    div_ps = combined / current_shares if combined is not None and current_shares else None
    bb_ps = common_bb / current_shares if common_bb is not None and current_shares else None
    dvd_ps = common_div / current_shares if common_div is not None and current_shares else None
    return {
        "rows": rows,
        "currency": currency,
        "totals": {
            "dividend_amount": all_div, "buyback_amount": all_bb,
            "combined_amount": combined,
            "common_start": min((r["year"] for r in common), default=None),
            "common_end": max((r["year"] for r in common), default=None),
            "common_years_count": len(common),
            "excluded_years": excluded,
            "buyback_years_count": len(bb_years),
            "buyback_first_year": min(bb_years, default=None),
            "buyback_last_year": max(bb_years, default=None),
        },
        "current": {
            "shares": current_shares,
            "price": latest_close,
            "dividend_per_share": round(dvd_ps, 4) if dvd_ps is not None else None,
            "buyback_per_share": round(bb_ps, 4) if bb_ps is not None else None,
            "combined_per_share": round(div_ps, 4) if div_ps is not None else None,
            "yield_on_price": round(div_ps / latest_close, 6)
            if div_ps is not None and latest_close else None,
        },
        "note": (
            "分红总金额 = 每年每股现金 × 除权日当时总股本；回购金额按交易日相加"
            "（港股逐日披露）/ 按方案归并取注销金额（A 股）。"
            + ("A 股已跑过巨潮回购公告全量采集，无回购方案的年份记 0（已核查无回购）；"
               if buyback_checked else
               "A 股尚未采集回购公告，无回购数据的年份留空不补 0（需先跑 collect_buybacks.py）；")
            + "港股有翌日披露报表但 II 部「合共」为空的年份记 0；完全查不到报表的年份留空。"
            + (f"合计与每股回报只取两套数据都有数的 {len(common)} 个年份（{min(r['year'] for r in common)}–"
               f"{max(r['year'] for r in common)}），{len(excluded)} 个单侧缺数年份未计入"
               f"（如 {'、'.join(excluded[:5])}），不把无披露年份当成零回购。" if common else "")
            + "合计为历年名义金额，未折现、未复投；「当期股息率」= 当年每股分红 ÷ 除权日收盘价；"
            "「当期回报率」= 当年合计 ÷ 当期股本（变动日不晚于该年末的最近一期、向后继承）"
            "÷ 参考股价（有分红用除权日收盘价，无分红用年末收盘价），非年化收益率；"
            "股本或股价无当期数据时留空不补 0。年内股价走势与年初/年末收盘价单独列出供对照。"
            "回购是否真正注销仍以总股本变动为准。"
            + (f" {len(unknown)} 个除权日无当时股本，相关年份金额留空不补 0。" if unknown else "")
        ),
    }


def _hk_buyback_summary(conn, stock_id: int) -> dict[str, Any]:
    """港股回购汇总：逐日披露，按交易日相加（与 A 股按方案归并取最新相反）。

    港股每份「翌日披露报表」是该交易日回购，不是方案累计值。若套用 A 股
    「同一方案只取最新一份」的归并逻辑，会把每天的回购压成一条、严重低估。
    因此这里按交易日去重后相加；去重仍必需（同一交易日可能有更正公告）。

    币种不一致时不相加：港股为 HKD，混币种直接求和会把股东回报算错。
    拟注销只累加明确披露的记录，并标注覆盖度——旧版表单不披露拟注销，
    覆盖不全时不能声称「累计注销 X 股」。
    """
    rows = _rows(
        conn,
        "select id, announce_date, action_type, shares, amount, avg_price, "
        "cancelled_shares, cancelled_amount, progress, source_url, source_quote, "
        "as_of_date, plan_board_date, currency "
        "from buyback_records where stock_id=? order by as_of_date, announce_date",
        (stock_id,),
    )
    # 按交易日去重，保留呈交日更晚的那份（更正公告）。
    by_date: dict[str, dict[str, Any]] = {}
    for r in rows:
        key = r.get("as_of_date") or r.get("announce_date") or f"noid-{r['id']}"
        prev = by_date.get(key)
        if prev is None or (r.get("announce_date") or "") >= (prev.get("announce_date") or ""):
            by_date[key] = r
    records = sorted(by_date.values(), key=lambda x: x.get("as_of_date") or x.get("announce_date") or "")

    currencies = {r.get("currency") or "CNY" for r in records if r.get("amount") is not None}
    single_currency = next(iter(currencies)) if len(currencies) == 1 else None

    total_shares = sum(r["shares"] for r in records if r.get("shares") is not None) or None
    total_amount = (
        sum(r["amount"] for r in records if r.get("amount") is not None)
        if single_currency else None
    )

    # 拟注销：只累加明确披露的记录；覆盖率不足时不能当成全量注销。
    with_cancel = [r for r in records if r.get("cancelled_shares") is not None]
    cancel_shares = sum(r["cancelled_shares"] for r in with_cancel) or None
    cancel_amount = (
        sum(r["cancelled_amount"] for r in with_cancel if r.get("cancelled_amount") is not None)
        if single_currency else None
    )
    coverage = len(with_cancel) / len(records) if records else 0.0

    return {
        "by_scheme": records,
        "scheme_count": len(records),
        "cancellation_schemes": len(with_cancel),
        "incentive_schemes": 0,
        "total_cancelled_amount_yi": round(cancel_amount / 1e8, 2) if cancel_amount is not None else None,
        "total_cancelled_shares_yi_shares": round(cancel_shares / 1e8, 4) if cancel_shares is not None else None,
        "total_shares_yi": round(total_shares / 1e8, 4) if total_shares is not None else None,
        "total_amount_yi": round(total_amount / 1e8, 2) if total_amount is not None else None,
        "currency": single_currency,
        "mixed_currency": len(currencies) > 1,
        "cancel_disclosure_coverage": round(coverage, 4),
        "is_hk_daily": True,
        "note": (
            "港股逐日披露：每份翌日披露报表是该交易日回购，按交易日去重后相加"
            "（不套用 A 股「同一方案只取最新累计」的口径）。"
            f"共 {len(records)} 个回购交易日。"
            + (f"金额单位 {single_currency}。" if single_currency else "")
            + (" 存在多币种记录，金额未相加。" if len(currencies) > 1 else "")
            + (
                f" 拟注销仅 {len(with_cancel)}/{len(records)} 份报表明确披露"
                "（旧版表单无该字段），未披露部分不计入注销口径。"
                if 0 < coverage < 1 else ""
            )
            + (
                " 所有报表均未披露拟注销，注销口径以股本变动表的总股本下降为准。"
                if records and not with_cancel else ""
            )
        ),
    }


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
    splits: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """分红复投总回报：每次除权日用当日收盘价把现金股利买入股票。

    日线是未复权价。区间一旦跨过拆股/合股，价格序列会出现与基本面无关的跳变，
    算出来的回报是假的（腾讯 2014-05-15 1 拆 5 会把长期回报压成约 -80%）。
    这类区间宁可不给数，也不给一个看起来精确的错误结论。
    """
    price_by_date = {p["trade_date"]: p["close"] for p in prices if p.get("close")}
    dates = sorted(d for d in price_by_date if start <= d <= end)
    if len(dates) < 2:
        return {"start": start, "end": end, "tsr": None,
                "note": "区间内交易日不足 2 天，无法计算"}
    start_d, end_d = dates[0], dates[-1]
    p0, p1 = price_by_date[start_d], price_by_date[end_d]
    if not p0 or not p1:
        return {"start": start, "end": end, "tsr": None, "note": "价格缺失"}

    crossed = [
        s for s in (splits or [])
        if s.get("date") and start_d < str(s["date"])[:10] <= end_d
    ]
    if crossed:
        detail = "、".join(
            f"{str(s['date'])[:10]}（{float(s.get('change_ratio') or 0) * 100:+.0f}%）"
            for s in crossed
        )
        return {
            "start": start_d, "end": end_d, "tsr": None, "tsr_reinvested": None,
            "price_return": None, "cagr": None,
            "split_blocked": True, "splits": crossed,
            "note": (
                f"区间跨越拆股/合股：{detail}。日线为未复权价，跨拆股计算会把股本结构调整"
                "误算成价格亏损，故不给数。请把起点设在拆股日之后，或改用复权价数据。"
            ),
        }

    # 复投：持有 1 股起，遇除权日现金分红按当日收盘价折算增持
    shares = 1.0
    cash_dividend = 0.0
    div_events: list[dict[str, Any]] = []
    for div in dividends:
        ex = div.get("ex_date")
        cps = div.get("cash_per_share")
        if not ex or not cps or not (start_d <= ex <= end_d):
            continue
        # 除权日若非交易日，用最近的前一交易日收盘价
        px = price_by_date.get(ex)
        ex_is_trading = px is not None
        if px is None:
            earlier = [d for d in price_by_date if start_d <= d <= ex]
            px = price_by_date[earlier[-1]] if earlier else None
        if not px:
            continue
        cash = shares * cps
        cash_dividend += cash
        shares += cash / px
        div_events.append({
            "ex_date": ex, "dps": float(cps), "price": float(px),
            "price_date": ex if ex_is_trading else (earlier[-1] if earlier else ex),
            "shares_before": shares - (cash / px), "cash_received": cash,
        })

    # 各年份股息率：当年每股现金分红 / 当期股价（该年末收盘价，与「当期回报率」口径一致）。
    # 股息率是每股口径，不含复投股数增长；「总体收到分红」另给复投现金口径。
    year_end_px: dict[str, tuple[float, str]] = {}
    for d in dates:
        year_end_px[d[:4]] = (price_by_date[d], d)
    dps_by_year: dict[str, float] = {}
    for ev in div_events:
        y = ev["ex_date"][:4]
        dps_by_year[y] = dps_by_year.get(y, 0.0) + ev["dps"]
    dividend_yields: list[dict[str, Any]] = []
    for y in sorted(dps_by_year):
        yep = year_end_px.get(y)
        y_px, y_px_date = (yep[0], yep[1]) if yep else (None, None)
        dps = round(dps_by_year[y], 6)
        dividend_yields.append({
            "year": y,
            "cash_per_share": dps,
            "price": round(y_px, 4) if y_px else None,
            "price_date": y_px_date,
            "dividend_yield": round(dps / y_px, 6) if y_px else None,
        })
    final_value = shares * p1
    tsr = final_value / p0 - 1.0
    # 逐日累计复投净值曲线：每个交易日的「持有市值 / 期初投入 - 1」。
    # 分红事件按其复投价对应交易日（price_date）生效，保证曲线末点与 tsr_reinvested 完全一致。
    tsr_curve: list[dict[str, Any]] = []
    events_by_date = sorted(div_events, key=lambda e: e["price_date"])
    ev_i = 0
    curve_shares = 1.0
    for d in dates:
        while ev_i < len(events_by_date) and events_by_date[ev_i]["price_date"] <= d:
            ev = events_by_date[ev_i]
            curve_shares += ev["shares_before"] * ev["dps"] / ev["price"]
            ev_i += 1
        tsr_curve.append({
            "date": d,
            "value": round(curve_shares * price_by_date[d] / p0 - 1.0, 6),
        })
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
        "dividend_events": div_events,
        "dividend_yields": dividend_yields,
        "tsr_curve": tsr_curve,
        "total_dps": round(sum(dps_by_year.values()), 6) if dps_by_year else None,
        "note": (
            "TSR = 分红按除权日收盘价复投后的期末市值 / 期初投入 - 1；回购注销为现金回报以外的口径，不重复计入复投。"
            "「区间累计收到分红」按每期初 1 股、复投后股数增长计（真实到账现金）；"
            "「每股分红合计」是每股口径不乘股数。各年股息率 = 当年每股分红 ÷ 该年最后交易日收盘价（不含复投）。"
            "红线为逐日累计复投收益率，除权日因分红再投入而跳升。"
        ),
    }


# ---------- 6. 融资额 ----------

def share_capital_series(conn, stock_id: int) -> dict[str, Any]:
    """港股股本变动序列：总股本趋势 + 回购注销的净效果。

    总股本下降是注销生效的硬证据，比「拟注销」意图更可靠（拟注销只是计划，
    旧版表单甚至不披露）。但拆股会造成总股本跳变（腾讯 2014 年 1:5 拆股，
    单期 +403%），绝不能当回购解读，因此单独标记拆分事件。
    """
    rows = _rows(
        conn,
        "select notice_date, change_date, total_shares, change_reason "
        "from share_capital_history where stock_id=? order by change_date, notice_date",
        (stock_id,),
    )
    if not rows:
        return {"rows": [], "count": 0, "buyback_periods": 0, "splits": [],
                "inferred_cancellations": [], "inferred_cancelled_shares": None,
                "note": "无股本变动数据。"}
    by_date: dict[str, dict[str, Any]] = {}
    for r in rows:
        by_date[r["change_date"]] = r
    ordered = [by_date[d] for d in sorted(by_date)]

    # 单期变动超过 50% 视为拆股/合股，不是回购（回购单日降幅远小于此）。
    splits = []
    for prev, cur in zip(ordered, ordered[1:]):
        p, c = prev.get("total_shares"), cur.get("total_shares")
        if p and c and p > 0:
            ratio = c / p - 1.0
            if abs(ratio) > 0.5:
                splits.append({
                    "date": cur["change_date"], "prev_shares": p, "new_shares": c,
                    "change_ratio": round(ratio, 4), "reason": cur.get("change_reason"),
                })
    buyback_periods = sum(1 for r in ordered if "购回" in (r.get("change_reason") or ""))
    # 注销生效的推断口径：同期既有「购回」原因、总股本又下降，且不是拆股/合股。
    # 这是从股本变动反推的，不是公告明确披露的「拟注销」，必须单独标注。
    inferred_cancellations = []
    split_dates = {s["date"] for s in splits}
    for prev, cur in zip(ordered, ordered[1:]):
        p, c = prev.get("total_shares"), cur.get("total_shares")
        reason = cur.get("change_reason") or ""
        if not p or not c or cur["change_date"] in split_dates:
            continue
        if "购回" in reason and c < p:
            inferred_cancellations.append({
                "date": cur["change_date"],
                "shares_reduced": p - c,
                "reason": reason,
            })
    inferred_total = sum(x["shares_reduced"] for x in inferred_cancellations) or None
    peak = max((r["total_shares"] for r in ordered if r.get("total_shares")), default=None)
    latest = ordered[-1].get("total_shares")
    net_reduction = (peak - latest) if (peak and latest) else None
    return {
        "rows": ordered,
        "count": len(ordered),
        "buyback_periods": buyback_periods,
        "splits": splits,
        "inferred_cancellations": inferred_cancellations,
        "inferred_cancelled_shares": inferred_total,
        "peak_shares": peak,
        "latest_shares": latest,
        "net_reduction_from_peak": net_reduction,
        "note": (
            f"股本变动 {len(ordered)} 期，其中 {buyback_periods} 期含「购回股份」。"
            + (f" 峰值 {peak:,.0f} 股 → 最新 {latest:,.0f} 股，净减少 {net_reduction:,.0f} 股。"
               if peak and latest and net_reduction else "")
            + (f" 检测到 {len(splits)} 次拆股/合股（单期变动 >50%），"
               "这类跳变是股本结构调整，不是回购注销，已单独标记。"
               if splits else "")
            + (f" 另有 {len(inferred_cancellations)} 期同时出现「购回」原因与总股本下降，"
               f"推断注销 {inferred_total:,.0f} 股——这是从股本变动反推的口径，"
               "不是公告明确披露的拟注销数。"
               if inferred_total else "")
        ),
    }


def equity_raising_summary(conn, stock_id: int, is_hk: bool) -> dict[str, Any]:
    if is_hk:
        has_check = conn.execute(
            "select 1 from sqlite_master where type='table' and name='hk_raising_check'"
        ).fetchone()
        checks = _rows(
            conn,
            "select keyword, announcement_count, sample_titles from hk_raising_check "
            "where stock_id=? order by keyword",
            (stock_id,),
        ) if has_check else []
        financing_keywords = {"配售", "供股", "招股章程", "全球發售"}
        check_items = [
            {
                "keyword": c["keyword"],
                "count": c["announcement_count"],
                "sample": (
                    (json.loads(c["sample_titles"]) or [None])[0]
                    if c["sample_titles"] else None
                ),
            }
            for c in checks
        ]
        direct = [c for c in check_items if c["keyword"] in financing_keywords]
        direct_hits = sum(c["count"] for c in direct)
        direct_samples = [
            ((c["sample"] or {}).get("title") or "") for c in direct
        ]
        # 命中「招股章程/全球發售」可能是子公司分拆上市，不是公司自身融资。
        # 0 条的关键词没有样例标题，不能因此否定「其余命中均为分拆」的结论。
        nonempty_samples = [t for t in direct_samples if t]
        only_spinoff = bool(nonempty_samples) and all(
            "分拆" in t for t in nonempty_samples
        ) and not any(
            c["count"] > 0 and not ((c["sample"] or {}).get("title") or "")
            for c in direct
        )
        sample_text = "；".join(f"{c['keyword']} {c['count']} 条" for c in check_items)
        note = (
            "已检索港交所披露易（2004 年至今）核查股权融资："
            + (sample_text + "。" if check_items else "尚无检索记录。")
            + ("命中项经抽样为分拆上市、对外投资（認購）与股份奖励计划（發行新股），"
               "均非公司自身股权融资。" if check_items else "")
            + ("未见公司自身配售/供股融资（命中项均为分拆上市），故不写融资额 0；"
               if check_items and (direct_hits == 0 or only_spinoff) else "")
            + "2004 年 IPO 募资不在披露易检索范围，本页不估算。"
        )
        return {
            "known": False, "total_yi": None, "items": [],
            "checked": bool(check_items),
            "direct_hits": direct_hits if check_items else None,
            "checks": check_items,
            "note": note,
        }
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

def _total_shares_info(conn, stock_id: int) -> tuple[float | None, str | None, str | None]:
    """总股本及其时点、来源：(股数, 时点日期, 来源说明)。

    港股没有 company_profile 也没有十大股东，反推路径拿不到数。
    股本变动表（东财港股 F10）是港股总股本的权威来源，且能直接反映回购注销。
    时点必须一起带出：市值是「收盘价 × 总股本」，两者时点不同就不能假装是同一时点。
    """
    row = conn.execute(
        "select total_shares, updated_at from company_profile where stock_id=? and total_shares>0 "
        "order by updated_at desc limit 1", (stock_id,)
    ).fetchone()
    if row and row[0]:
        return float(row[0]), (str(row[1])[:10] if row[1] else None), "公司概况"
    # 港股：股本变动表按变动日取最新一期。
    row = conn.execute(
        "select total_shares, change_date from share_capital_history where stock_id=? and total_shares>0 "
        "order by change_date desc, notice_date desc limit 1", (stock_id,)
    ).fetchone()
    if row and row[0]:
        return float(row[0]), (str(row[1])[:10] if row[1] else None), "股本变动表"
    row = conn.execute(
        "select hold_num, hold_ratio, report_date from top_holders where stock_id=? and rank=1 "
        "order by report_date desc limit 1", (stock_id,)
    ).fetchone()
    if row and row[0] and row[1]:
        return float(row[0]) / (float(row[1]) / 100.0), (str(row[2])[:10] if row[2] else None), "第一大股东反推"
    return None, None, None


def _total_shares(conn, stock_id: int) -> float | None:
    return _total_shares_info(conn, stock_id)[0]


def headline(conn, stock_id: int, symbol: str, market_value: float | None) -> dict[str, Any]:
    nb = _rows(conn, "select hold_shares, hold_ratio, trade_date from northbound where stock_id=? "
                     "order by trade_date desc limit 1", (stock_id,))
    fund = _rows(conn, "select sum(hold_num) as total, sum(hold_market_value) as mv, max(end_date) as d "
                       "from fund_holdings where stock_id=?", (stock_id,))
    divs = dividend_series(conn, stock_id)
    # 当前股息率 = 最近 12 个月每股现金分红 / 最新收盘价
    last_px_row = conn.execute(
        "select close, trade_date from kline where stock_id=? order by trade_date desc limit 1", (stock_id,)
    ).fetchone()
    last_px = last_px_row[0] if last_px_row else None
    last_px_date = str(last_px_row[1])[:10] if last_px_row and last_px_row[1] else None
    today = date.today().isoformat()
    one_year_ago = f"{int(today[:4]) - 1}{today[4:]}"
    trailing = 0.0
    for d in divs:
        ex = d.get("ex_date") or ""
        if one_year_ago <= ex <= today and d.get("cash_per_share"):
            trailing += d["cash_per_share"]
    div_yield = round(trailing / last_px, 6) if last_px and trailing else None
    # 市值与股价币种必须显式带出：港股是港元，字段名里的 _yi 不代表人民币，
    # 前端标「亿元」会把 3.1 万亿港元误读成 3.1 万亿元人民币。
    code, market = parse_symbol(symbol)
    currency = "HKD" if market.value == "HK" else "CNY"
    sb = []
    if market.value == "HK" and conn.execute(
        "select 1 from sqlite_master where type='table' and name='southbound_holdings'"
    ).fetchone():
        sb = _rows(
            conn,
            "select hold_shares, hold_shares_ratio, hold_market_cap, trade_date "
            "from southbound_holdings where stock_id=? order by trade_date desc limit 1",
            (stock_id,),
        )
    shares, shares_date, shares_source = _total_shares_info(conn, stock_id)
    today_date = date.today()
    stale_days = None
    if last_px_date:
        try:
            stale_days = (today_date - date.fromisoformat(last_px_date)).days
        except ValueError:
            stale_days = None
    return {
        "currency": currency,
        "market_value_yi": round(market_value / 1e8, 2) if market_value else None,
        "market_value_price_date": last_px_date,
        "market_value_shares_date": shares_date,
        "market_value_shares_source": shares_source,
        "total_shares": shares,
        "price_stale_days": stale_days,
        "northbound_shares": nb[0]["hold_shares"] if nb else None,
        "northbound_ratio": nb[0]["hold_ratio"] if nb else None,
        "northbound_date": nb[0]["trade_date"] if nb else None,
        # 港股的对应口径是南向（港股通）持股，不是北向；沪深通道已按交易日去重。
        "southbound_shares": sb[0]["hold_shares"] if sb else None,
        "southbound_ratio": sb[0]["hold_shares_ratio"] if sb else None,
        "southbound_market_cap": sb[0]["hold_market_cap"] if sb else None,
        "southbound_date": sb[0]["trade_date"] if sb else None,
        "fund_holdings_total": fund[0]["total"] if fund else None,
        "fund_holdings_market_value": fund[0]["mv"] if fund else None,
        "fund_holdings_date": fund[0]["d"] if fund else None,
        "dividend_yield_ttm": div_yield,
        "trailing_cash_dividend_per_share": round(trailing, 4) if trailing else None,
        "dividend_yield_price_date": last_px_date,
        "latest_close": last_px,
        "latest_close_date": last_px_date,
    }


# ---------- 主入口 ----------

def shareholder_commitments(conn, stock_id: int) -> dict[str, Any]:
    """读取从财报原文抽取的分红/回购承诺，供 LLM 叙述使用。

    只做读取和结构化，不改写原文；commitment（未来承诺）与 observed（已实施历史）分开，
    这样 LLM 不会把「已实施的分红」说成「未来承诺」，也不会把「规划」说成「已兑现」。
    """
    has = conn.execute(
        "select 1 from sqlite_master where type='table' and name='research_facts'"
    ).fetchone()
    if not has:
        return {"commitments": [], "observed": [], "note": "承诺事实表不存在"}
    rows = _rows(
        conn,
        "select period, metric, scenario, quote, source_name, source_url, captured_at "
        "from research_facts where stock_id=? and topic='shareholder_commitment' "
        "order by period desc, scenario, metric",
        (stock_id,),
    )
    commitments = [r for r in rows if r.get("scenario") == "commitment"]
    observed = [r for r in rows if r.get("scenario") == "observed"]
    return {
        "commitments": commitments,
        "observed": observed,
        "note": (
            "承诺/政策原文由财报 PDF 抽取，未改写；commitment 为未来规划/预案/尚需批准事项，"
            "observed 为已实施历史。原文措辞即为准，不得外推为确定性承诺。"
        ),
    }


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
        # 三个价格时点：年末收盘（柱状图叠加走势）、年初收盘（对照）、除权日收盘（股息率主口径）。
        year_end_prices: dict[str, tuple[float, str]] = {}
        year_start_prices: dict[str, tuple[float, str]] = {}
        for pr in prices:
            td = str(pr.get("trade_date") or "")
            if td and pr.get("close"):
                year_end_prices[td[:4]] = (float(pr["close"]), td)
                year_start_prices.setdefault(td[:4], (float(pr["close"]), td))
        price_by_date = {
            str(pr["trade_date"]): float(pr["close"])
            for pr in prices if pr.get("trade_date") and pr.get("close")
        }
        divs = dividend_series(conn, stock_id)
        # 除权日收盘价：除权日若非交易日，取不晚于该日的最近交易日。
        dividend_ex_prices: dict[str, tuple[float, str]] = {}
        for d in divs:
            ex = str(d.get("ex_date") or "")[:10]
            if not ex:
                continue
            px, px_date = close_on_or_before(price_by_date, ex)
            if px:
                dividend_ex_prices[ex[:4]] = (px, px_date or ex)
        # 默认 TSR 区间：近 5 年
        s = start or (f"{date.today().year - 5}-01-01")
        e = end or date.today().isoformat()

        # 港股回购是逐日披露，必须走相加口径；A 股是累计公告，走按方案归并。
        buyback = _hk_buyback_summary(conn, stock_id) if is_hk else buyback_summary(conn, stock_id)
        capital = share_capital_series(conn, stock_id)
        has_coverage = conn.execute(
            "select 1 from sqlite_master where type='table' and name='hk_buyback_coverage'"
        ).fetchone()
        coverage_rows = _rows(
            conn,
            "select year, announcements, with_buyback, empty_reports, no_chapter2, parse_failed "
            "from hk_buyback_coverage where stock_id=?",
            (stock_id,),
        ) if has_coverage else []
        coverage = {int(r["year"]): r for r in coverage_rows} if is_hk else {}
        # A 股：是否已跑过巨潮回购公告采集。采过才把「无回购年份」当 0，
        # 否则那些年份只是没采数据，不能伪装成零回购。
        bb_checked = False
        if not is_hk:
            # 优先用采集脚本写入的「已核查」标记：跑过巨潮搜索但确实无回购的股票，
            # buyback_records 是空的，若只看表是否有记录会把「确实没回购」误判成「没采」。
            has_sync = conn.execute(
                "select 1 from sqlite_master where type='table' and name='sync_state'"
            ).fetchone()
            checked_row = None
            if has_sync:
                checked_row = conn.execute(
                    "select 1 from sync_state where stock_id=? and provider='cninfo' "
                    "and capability='buyback_check' limit 1", (stock_id,)
                ).fetchone()
            bb_checked = bool(checked_row) or bool(
                conn.execute(
                    "select 1 from buyback_records where stock_id=? limit 1", (stock_id,)
                ).fetchone()
            )

        return {
            "symbol": symbol, "code": code, "name": name,
            "is_hk": is_hk,
            "headline": headline(conn, stock_id, symbol, market_value),
            "top_holders": top_holders_history(conn, stock_id),
            "hk_major_holders": hk_major_holders_series(conn, stock_id) if is_hk else None,
            "holder_count": holder_count_series(conn, stock_id),
            "northbound": northbound_series(conn, stock_id),
            "southbound": southbound_series(conn, stock_id) if is_hk else None,
            "buyback": buyback,
            "share_capital": capital,
            "dividends": divs,
            "equity_raising": equity_raising_summary(conn, stock_id, is_hk),
            "commitments": shareholder_commitments(conn, stock_id),
            "prices": prices,
            "annual_returns": shareholder_return_summary(
                divs, capital.get("rows") or [], buyback, total_shares,
                float(last_px_row[0]) if last_px_row and last_px_row[0] else None,
                buyback_coverage=coverage,
                buyback_checked=bb_checked,
                year_end_prices=year_end_prices,
                dividend_ex_prices=dividend_ex_prices,
                year_start_prices=year_start_prices,
            ),
            "tsr": compute_tsr(prices, divs, s, e, splits=capital.get("splits")),
            "tsr_range": {"start": s, "end": e},
            "data_note": (
                "港股不披露 A 股式十大股东与股东户数；主要股东已用港交所权益披露替代，"
                "股东户数确无数据源（非漏采）；北向持股是 A 股（陆股通）口径，"
                "港股适用南向口径，已在「港股通（南向）持股」面板按港交所 CCASS 展示。"
                "回购金额取港交所「翌日披露报表」逐日数据，按交易日去重后相加；"
                "注销以股本变动的总股本下降为准。"
                "融资额无可靠港股一手来源，标「不明」不写 0。"
                if is_hk else
                "港股无北向持股与 A 股回购公告，相关图表会标注不适用；融资额不明不写 0。"
            ),
        }
    finally:
        conn.close()
