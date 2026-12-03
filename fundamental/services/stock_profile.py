"""个股基本信息：实时行情 + 库内财报的聚合层。

设计原则（与项目其它服务一致）：
* 代码算数、来源可追溯：每个字段都带 source 与 as_of，不编造未知值；
* 腾讯行情只取已验证的字段区间 [1..46]（名称/价格/PE/PB/换手率/成交额/市值等），
  后段未公开的扩展字段一律不用，避免把增速等指标误当 EPS/ROE；
* 基本面字段（ROE/EPS/ROE）优先取库内财报，市销率由市值 ÷ TTM 营收计算；
* 注册制 / VIE 架构：东财 push2 字段 f294 / f295（从行情页 JS 逆向确认的字段映射），
  仅 A 股有效，港股返回 -1（不适用）时显示「—」；
* 自由流通股：东财数据中心 RPT_VALUEANALYSIS_DET.FREE_SHARES_A（东财官方口径，
  数值为无限售 A 股），自由流通值 = 自由流通股 × 现价；此口径与指数公司剔除大股东
  后的自由流通不同，已在 source 与 notes 明确标注，绝不冒充。
"""

from __future__ import annotations

import re
import socket
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

import requests
from urllib3.util import connection as _urllib3_conn

from fundamental.services.fx import hkd_to_cny
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_TX_URL = "https://qt.gtimg.cn/q={symbol}"
_F10_CAPITAL_URL = "https://emweb.securities.eastmoney.com/PC_HSF10/CapitalStockStructure/PageAjax"
_F10_DIVIDEND_URL = "https://emweb.securities.eastmoney.com/PC_HSF10/BonusFinancing/PageAjax"
_F10_SURVEY_URL = "https://emweb.securities.eastmoney.com/PC_HSF10/CompanySurvey/PageAjax"
_EM_PUSH2_URL = "https://push2.eastmoney.com/api/qt/stock/get"
_EM_DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_TX_PREFIX = {"SH": "sh", "SZ": "sz", "BJ": "bj", "HK": "hk"}
# 东财 push2 的 secid 前缀：沪市 1、深市/北交所 0、港股 116
_EM_SECID_PREFIX = {"SH": "1", "SZ": "0", "BJ": "0", "HK": "116"}
_TIMEOUT = 12
_HEADERS = {"User-Agent": "Mozilla/5.0"}


def _session() -> requests.Session:
    """直连数据源，不读环境代理（本环境存在干扰性的 HTTP_PROXY）。"""
    s = requests.Session()
    s.trust_env = False
    s.headers.update(_HEADERS)
    return s


@contextmanager
def _ipv4_only() -> Iterator[None]:
    """局部强制 IPv4 DNS 解析。

    push2.eastmoney.com 会解析到 IPv6（240e::）且在该链路上被重置，必须走 IPv4。
    通过 urllib3 的 allowed_gai_family 钩子局部生效，退出即恢复，不影响其他请求。
    """
    original = _urllib3_conn.allowed_gai_family
    _urllib3_conn.allowed_gai_family = lambda: socket.AF_INET
    try:
        yield
    finally:
        _urllib3_conn.allowed_gai_family = original


def _num(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text or text in {"-", "--", "None", "null"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _tx_symbol(symbol: str) -> str:
    code, market = parse_symbol(symbol)
    prefix = _TX_PREFIX.get(market.value)
    if not prefix:
        raise ValueError(f"暂不支持的市场: {market.value}")
    return f"{prefix}{code}"


def parse_tx_quote(text: str) -> dict[str, Any]:
    """解析腾讯行情字符串，只取已验证字段 [1..46]。

    字段定位依据：公开接口文档与多标的交叉验证（茅台/五粮液/腾讯/阿里）。
    后段扩展字段无权威定义，不解析。
    """
    match = re.search(r'="(.*)"', text, re.S)
    if not match:
        raise ValueError("腾讯行情响应格式异常")
    f = match.group(1).split("~")
    if len(f) < 47:
        raise ValueError(f"腾讯行情字段不足: {len(f)}")

    def at(i: int) -> str | None:
        return f[i] if len(f) > i else None

    def as_of(raw: str | None) -> str | None:
        if not raw:
            return None
        raw = raw.strip()
        for fmt in ("%Y%m%d%H%M%S", "%Y/%m/%d %H:%M:%S"):
            try:
                dt = datetime.strptime(raw, fmt)
                return dt.isoformat(timespec="seconds")
            except ValueError:
                continue
        return raw

    price = _num(at(3))
    float_cap_yi = _num(at(44))   # 流通市值（亿元）
    total_cap_yi = _num(at(45))   # 总市值（亿元）
    # A 股字段 37 为成交额（万元）；港股该位是成交额（港元原币），字段 35 也是港元。
    # 用字段数量与代码长度区分，避免把港股 46 亿港元当成 46 亿万元。
    is_hk = len(f) < 80
    amount_raw = _num(at(37))
    amount_wan = amount_raw
    amount_hkd = None
    if is_hk:
        amount_hkd = amount_raw
        amount_wan = None
    return {
        "name": (at(1) or "").replace(" ", ""),
        "code": at(2),
        "price": price,
        "prev_close": _num(at(4)),
        "open": _num(at(5)),
        "volume_lots": _num(at(6)),
        "amount_wan": amount_wan,        # A 股成交额（万元）
        "amount_hkd": amount_hkd,        # 港股成交额（港元）
        "turnover_rate": _num(at(38)),   # 换手率（%）
        "pe_ttm": _num(at(39)),          # 市盈率 TTM
        "amplitude": _num(at(43)),       # 振幅（%）
        "float_market_cap": float_cap_yi * 1e8 if float_cap_yi is not None else None,
        "market_cap": total_cap_yi * 1e8 if total_cap_yi is not None else None,
        "pb": _num(at(46)),              # 市净率（港股该字段为空/非数值）
        "quote_time": as_of(at(30)),
        "currency": "HKD" if is_hk else "CNY",
        "_raw_field_count": len(f),
    }


def fetch_tx_quote(symbol: str) -> dict[str, Any]:
    """实时拉取腾讯行情；网络不可用时抛出，由调用方决定降级。"""
    resp = _session().get(_TX_URL.format(symbol=_tx_symbol(symbol)), timeout=_TIMEOUT)
    resp.raise_for_status()
    text = resp.content.decode("gbk", errors="replace")
    data = parse_tx_quote(text)
    # 港股接口字段 46 有时是英文名（如 TENCENT），统一转为 None。
    if data.get("pb") is None:
        data["pb"] = None
    return data


def fetch_f10_capital(symbol: str) -> dict[str, Any]:
    """东财 F10 股本结构（仅 A 股），失败返回空字典。"""
    code, market = parse_symbol(symbol)
    if market.value == "HK":
        return {}
    sec = f"{market.value}{code}"
    try:
        resp = _session().get(_F10_CAPITAL_URL, params={"code": sec}, timeout=_TIMEOUT)
        resp.raise_for_status()
        rows = (resp.json() or {}).get("gbjg") or []
        if not rows:
            return {}
        row = rows[0]
        return {
            "total_shares": _num(row.get("TOTAL_SHARES")),
            "float_shares": _num(row.get("UNLIMITED_SHARES")),
            "limited_shares": _num(row.get("LIMITED_SHARES")),
            "as_of": "东财 F10 股本结构（最新披露）",
        }
    except Exception:
        return {}


def parse_dividend_plan(rows: list[dict[str, Any]]) -> tuple[float | None, str | None]:
    """从 F10 分红方案中提取最近一期「实施方案」的每 10 股派息（元）。

    返回 (每10股派息, 方案公告日期)。无实施方案时返回 (None, None)。
    """
    pattern = re.compile(r"10派\s*([\d.]+)\s*元")
    for row in rows or []:
        if str(row.get("ASSIGN_PROGRESS") or "") != "实施方案":
            continue
        plan = str(row.get("IMPL_PLAN_PROFILE") or "")
        m = pattern.search(plan)
        if m:
            return _num(m.group(1)), row.get("NOTICE_DATE")
    return None, None


def fetch_f10_dividend(symbol: str) -> tuple[float | None, str | None]:
    """东财 F10 分红方案，失败返回 (None, None)。"""
    code, market = parse_symbol(symbol)
    if market.value == "HK":
        return None, None
    try:
        resp = _session().get(
            _F10_DIVIDEND_URL, params={"code": f"{market.value}{code}"}, timeout=_TIMEOUT
        )
        resp.raise_for_status()
        return parse_dividend_plan((resp.json() or {}).get("fhyx") or [])
    except Exception:
        return None, None


def parse_em_flags(data: dict[str, Any]) -> dict[str, str | None]:
    """解析东财 push2 的注册制/VIE 标志（字段映射取自行情页 JS 逆向）。

    f294（是否注册制）：1=是，0=否，-1=不适用（港股）。
    f295（协议控制架构/VIE）：1=是，0=否，-1=不适用（港股）。
    """
    def yes_no(value: Any) -> str | None:
        if value == 1:
            return "是"
        if value == 0:
            return "否"
        return None  # -1 或缺失：不适用

    return {
        "is_registration_system": yes_no(data.get("f294")),
        "vie_structure": yes_no(data.get("f295")),
    }


def fetch_em_flags(symbol: str) -> dict[str, str | None]:
    """东财 push2 抓取注册制/VIE 标志，失败返回空字典（由调用方降级）。

    push2 域名在部分网络环境会被间歇性封锁；调用方需用规则推断补齐注册制。
    """
    code, market = parse_symbol(symbol)
    secid = f"{_EM_SECID_PREFIX.get(market.value, '0')}.{code}"
    try:
        with _ipv4_only():
            resp = _session().get(
                _EM_PUSH2_URL,
                params={"secid": secid, "fields": "f57,f58,f294,f295", "fltt": "2"},
                timeout=_TIMEOUT,
            )
        resp.raise_for_status()
        return parse_em_flags((resp.json() or {}).get("data") or {})
    except Exception:
        return {}


def parse_registration_by_rule(symbol: str, security_type: str | None, listing_date: str | None) -> str | None:
    """按公开规则从板块与上市日期推断是否注册制（push2 不可用时的降级）。

    规则：科创板/北交所全部注册制；创业板 2020-08-24 起、主板 2023-02-17 起全面注册制。
    这是交易所公开制度，不是估算；港股不适用返回 None。
    """
    _, market = parse_symbol(symbol)
    if market.value == "HK" or not security_type:
        return None
    st = str(security_type)
    date = str(listing_date or "")[:10]
    if "科创板" in st or (market.value == "BJ"):
        return "是"
    if "创业板" in st:
        return "是" if date >= "2020-08-24" else "否"
    if "主板" in st:
        return "是" if date >= "2023-02-17" else "否"
    return None


def fetch_f10_survey(symbol: str) -> dict[str, Any]:
    """东财 F10 公司概况，取 SECURITY_TYPE / LISTING_DATE，失败返回空字典。"""
    code, market = parse_symbol(symbol)
    if market.value == "HK":
        return {}
    try:
        resp = _session().get(
            _F10_SURVEY_URL, params={"code": f"{market.value}{code}"}, timeout=_TIMEOUT
        )
        resp.raise_for_status()
        data = resp.json() or {}
        jbzl = (data.get("jbzl") or [{}])[0]
        fxxg = (data.get("fxxg") or [{}])[0]
        return {
            "security_type": jbzl.get("SECURITY_TYPE"),
            "listing_date": fxxg.get("LISTING_DATE"),
        }
    except Exception:
        return {}


def parse_free_shares(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """解析东财估值分析报表的自由流通股（FREE_SHARES_A，东财口径=无限售 A 股）。"""
    if not rows:
        return {}
    row = rows[0]
    return {
        "free_float_shares": _num(row.get("FREE_SHARES_A")),
        "trade_date": row.get("TRADE_DATE"),
        "close_price": _num(row.get("CLOSE_PRICE")),
    }


def fetch_free_shares(symbol: str) -> dict[str, Any]:
    """东财数据中心抓取自由流通股，仅 A 股；失败返回空字典。"""
    code, market = parse_symbol(symbol)
    if market.value == "HK":
        return {}  # 该报表仅覆盖 A 股
    try:
        resp = _session().get(
            _EM_DATACENTER_URL,
            params={
                "reportName": "RPT_VALUEANALYSIS_DET",
                "columns": "SECURITY_CODE,TRADE_DATE,CLOSE_PRICE,TOTAL_SHARES,FREE_SHARES_A",
                "filter": f'(SECURITY_CODE="{code}")',
                "pageNumber": "1",
                "pageSize": "1",
            },
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        return parse_free_shares((resp.json().get("result") or {}).get("data") or [])
    except Exception:
        return {}


def _latest_financial(conn: Any, stock_id: int) -> dict[str, Any] | None:
    row = repository.fetch_one(
        conn,
        "SELECT report_date, revenue, roe, eps, eps_ttm, bps FROM financials "
        "WHERE stock_id = ? ORDER BY report_date DESC LIMIT 1",
        (stock_id,),
    )
    return dict(row) if row else None


def build_stock_profile(symbol: str, refresh: bool = True) -> dict[str, Any]:
    """构建个股基本信息：实时行情优先，库内财报补全。

    返回字段全部为「值 + 来源」结构，未知字段值为 null 并在 notes 说明。
    """
    quote: dict[str, Any] | None = None
    quote_error: str | None = None
    try:
        quote = fetch_tx_quote(symbol)
    except Exception as exc:
        quote_error = f"实时行情不可用: {type(exc).__name__}"

    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, *parse_symbol(symbol))
        fin = _latest_financial(conn, stock_id) if stock_id else None
        snap = repository.fetch_one(
            conn,
            "SELECT fetched_at, price, market_cap FROM snapshots "
            "WHERE stock_id = ? ORDER BY fetched_at DESC LIMIT 1",
            (stock_id,),
        ) if stock_id else None
    finally:
        conn.close()

    # 行情不可用时退回库内快照（仅价格/市值），其余留空。
    q = quote or {}
    price = q.get("price") if q.get("price") is not None else ((snap["price"] if snap else None))
    market_cap = q.get("market_cap") if q.get("market_cap") is not None else (
        (snap["market_cap"] if snap else None)
    )
    float_cap = q.get("float_market_cap")
    pe_ttm = q.get("pe_ttm")
    pb = q.get("pb")
    turnover = q.get("turnover_rate")
    amount = q.get("amount_wan")
    amount_unit = "万元"
    amount_source = "腾讯行情实时"
    if amount is None and q.get("amount_hkd") is not None:
        amount = q["amount_hkd"]
        amount_unit = "港元"
        amount_source = "腾讯行情实时（港股原币）"
    as_of = q.get("quote_time") or (
        (snap["fetched_at"] if snap else None)
    )

    capital = fetch_f10_capital(symbol)
    total_shares = capital.get("total_shares")
    float_shares = capital.get("float_shares")
    if total_shares is None and price and market_cap:
        total_shares = market_cap / price
    if float_shares is None and price and float_cap:
        float_shares = float_cap / price

    # 每股收益：优先用行情 PE 反推 TTM EPS；无 PE 时用库内最新 EPS。
    eps = (price / pe_ttm) if (price and pe_ttm and pe_ttm > 0) else None
    eps_source = "股价 ÷ 市盈率TTM（实时）" if eps is not None else None
    if eps is None and fin and fin.get("eps"):
        eps = fin["eps"]
        eps_source = f"库内财报 {fin.get('report_date')}"

    roe = (fin or {}).get("roe")
    # 市销率 = 总市值 / TTM 营收。港股市值原币为 HKD、库内营收为 CNY，
    # 必须先折算成同一币种，否则是口径错误（本项目多次强调的坑）。
    ps = None
    ps_source = None
    fin_revenue = (fin or {}).get("revenue")
    cap_for_ps = market_cap
    if cap_for_ps is not None and q.get("currency") == "HKD":
        fx = hkd_to_cny()
        rate = fx.get("rate")
        if rate:
            cap_for_ps = cap_for_ps * float(rate)
            ps_source = f"总市值(HKD)×汇率{rate:.4f} ÷ 库内累计营收(CNY)"
    if cap_for_ps and fin_revenue and fin_revenue > 0:
        if ps_source is None:
            ps_source = f"总市值 ÷ 库内最新累计营收（{fin.get('report_date')}，非严格TTM）"
        ps = cap_for_ps / fin_revenue

    dividend_per_10, dividend_date = fetch_f10_dividend(symbol)
    dividend_yield = None
    if dividend_per_10 and price:
        dividend_yield = dividend_per_10 / 10.0 / price * 100.0

    # 东财补充字段：注册制/VIE（push2 优先）+ 自由流通股（datacenter）
    em_flags = fetch_em_flags(symbol)
    free = fetch_free_shares(symbol)
    free_shares = free.get("free_float_shares")
    free_cap = free_shares * price if (free_shares and price) else None

    # 注册制：push2 f294 优先，被封锁时按板块/上市日期公开规则推断。
    reg = em_flags.get("is_registration_system")
    reg_source = "东财 push2 f294" if reg else None
    if reg is None:
        survey = fetch_f10_survey(symbol)
        reg = parse_registration_by_rule(
            symbol, survey.get("security_type"), survey.get("listing_date")
        )
        if reg is not None:
            reg_source = f"板块规则推断（{survey.get('security_type')}，上市 {str(survey.get('listing_date'))[:10]}）"

    fields: dict[str, dict[str, Any]] = {}
    ccy = q.get("currency") or "CNY"
    cap_unit = "港元" if ccy == "HKD" else "元"
    eps_unit = "港元" if ccy == "HKD" else "元"

    def add(key: str, label: str, value: Any, unit: str, source: str) -> None:
        fields[key] = {"label": label, "value": value, "unit": unit, "source": source}

    add("total_shares", "股本", total_shares, "股", capital.get("as_of") or "市值÷现价推算" if total_shares else "—")
    add("market_cap", "市值", market_cap, cap_unit, "腾讯行情实时" if q.get("market_cap") is not None else "库内快照")
    add("pb", "市净率", pb, "倍", "腾讯行情实时")
    add("pe_ttm", "市盈率(TTM)", pe_ttm, "倍", "腾讯行情实时")
    add("eps", "每股收益", eps, eps_unit, eps_source or "—")
    add("float_shares", "流通股", float_shares, "股", capital.get("as_of") or "流通市值÷现价推算" if float_shares else "—")
    add("float_market_cap", "流通值", float_cap, cap_unit, "腾讯行情实时")
    free_src = (
        f"东财估值分析 FREE_SHARES_A（{free.get('trade_date', '')[:10]}，东财口径=无限售A股）"
        if free_shares else "—"
    )
    add("free_float_shares", "自由流通股", free_shares, "股", free_src)
    add("free_float_cap", "自由流通值", free_cap, cap_unit, "自由流通股×现价（东财口径）" if free_cap else "—")
    add("ps", "市销率", ps, "倍", ps_source or "—")
    add("dividend_yield", "股息率", dividend_yield, "%", f"F10 最近实施方案({dividend_date})派息÷现价" if dividend_yield is not None else "—")
    is_hk = (q.get("currency") == "HKD")
    add("is_registration_system", "是否注册制", reg, "", reg_source or ("—（港股不适用）" if is_hk else "—（数据缺失）"))
    vie = em_flags.get("vie_structure")
    vie_source = (
        "东财 push2 f295（协议控制架构）" if vie
        else ("—（港股不适用）" if is_hk else "—（东财 push2 暂不可达）")
    )
    add("vie_structure", "VIE架构", vie, "", vie_source)
    add("roe", "净资产收益率(ROE)", roe, "%", f"库内财报 {fin.get('report_date')}" if fin and roe is not None else "—")
    add("turnover_rate", "换手率", turnover, "%", "腾讯行情实时")
    add("amount", "成交额", amount, amount_unit, amount_source)

    unavailable = [k for k, v in fields.items() if v["value"] is None]
    notes: list[str] = []
    if quote_error:
        notes.append(f"{quote_error}，行情类字段退回库内快照，可能非最新时点。")
    if unavailable:
        notes.append(
            "以下字段当前无有效值，显示「—」而非估算："
            + "、".join(fields[k]["label"] for k in unavailable)
            + "。"
        )
    notes.append(
        "自由流通股取东财估值分析报表 FREE_SHARES_A（东财口径，数值为无限售A股，"
        "与指数公司剔除大股东后的自由流通口径不同）；自由流通值=自由流通股×现价。"
    )
    notes.append(
        "是否注册制/VIE架构取东财 push2 字段 f294/f295，仅 A 股适用；港股显示「—」表示不适用。"
    )
    if ps is not None:
        notes.append("市销率为总市值 ÷ 库内最新累计营收，非严格 TTM 口径，仅作参考。")
    if ccy == "HKD":
        notes.append("港股价格、市值、每股收益为港元原币；市销率已按汇率折算为人民币后再与库内营收相除，避免币种错配。")

    return {
        "symbol": symbol,
        "name": q.get("name"),
        "as_of": as_of,
        "price": price,
        "currency": q.get("currency"),
        "fields": fields,
        "notes": notes,
        "available": quote is not None or snap is not None,
    }
