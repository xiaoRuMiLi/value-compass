"""东方财富持仓数据源（F10 股东研究）。"""

from __future__ import annotations

from fundamental.models import CirculatingHolder, FundHolding, HolderCategory
from fundamental.providers import ProviderNotImplementedError
from fundamental.providers._shared import HttpClient, RateLimiter, ResponseCache
from fundamental.providers._shared.convert import to_float
from fundamental.providers.registry import register
from fundamental.utils.symbols import parse_symbol

_URL = "https://emweb.securities.eastmoney.com/PC_HSF10/ShareholderResearch/PageAjax"
# 十大流通股东历史报表：PageAjax 的 sdltgd 只返回最近一期，历年变化要靠这个报表。
# 实测美的 000333.SZ 可取 64 期（2013-09-30 上市首期 ~ 2026-09-30），含临时公告披露期次。
_DC_URL = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
_REPORT_FREEHOLDERS = "RPT_F10_EH_FREEHOLDERS"
# 十大股东（总股本口径）。实测美的可取 50 期（2017-12-31 ~ 2026-09-30），比流通股东浅。
_REPORT_TOP_HOLDERS = "RPT_F10_EH_HOLDERS"
# 股东户数历年。实测美的可取 63 期（2013-09-18 ~ 2026-09-30），PageAjax 的 gdrs 只有 10 期。
_REPORT_HOLDER_NUM = "RPT_F10_EH_HOLDERNUM"
# 港股股本变动。实测腾讯可取 636 条（2004-06-07 ~ 2026-12-04），
# change_reason 含「购回股份」即回购；总股本逐期下降即注销生效。
# 港股不披露十大股东/股东户数，股本变动是回购注销的硬证据。
_REPORT_HK_EQUITY = "RPT_HKF10_INFO_EQUITY"
# A 股股本变动（东财 F10 权益变动报表）。实测五粮液可取 42 条（1998 上市前 ~ 2025），
# 覆盖历次送转/增发/配股的股本跳变，日期与分红除权日对齐，
# 用于「分红总金额 = 每股现金 × 除权日当时总股本」取当时股本。
_REPORT_A_EQUITY = "RPT_F10_EH_EQUITY"
# 港股通（南向）个股持股。底层是港交所 CCASS 参与者持股，免费接口只保留近端约两年。
# MUTUAL_TYPE 002（港股通沪）与 004（港股通深）返回的是同一份合并持股数，
# 必须按交易日去重，绝不能相加（否则翻倍）。
_REPORT_SOUTHBOUND = "RPT_MUTUAL_STOCK_HOLDRANKS"
# 港股 F10 核心速览：zygd 是「主要股东权益」（转载港交所权益披露，带报告期）。
# 港交所 DI 站点当前对无凭证请求返回 403，因此走 F10 可落地口径，并标明来源。
_HK_CORE_URL = "https://emweb.securities.eastmoney.com/PC_HKF10/CoreReading/PageAjax"


def _map_holder_category(raw: object) -> HolderCategory:
    if not raw:
        return HolderCategory.OTHER
    text = str(raw)
    if "基金" in text:
        return HolderCategory.FUND
    if "社保" in text:
        return HolderCategory.SOCIAL_SECURITY
    if "保险" in text:
        return HolderCategory.INSURANCE
    if "QFII" in text.upper():
        return HolderCategory.QFII
    if "个人" in text:
        return HolderCategory.INDIVIDUAL
    return HolderCategory.OTHER


@register("holding", "eastmoney")
class EastmoneyHoldingProvider:
    def __init__(self, client: HttpClient | None = None) -> None:
        self.client = client or HttpClient(
            cache=ResponseCache(), rate_limiter=RateLimiter(min_interval=0.1)
        )

    def fetch_circulating_holders(
        self, symbol: str, report_date: str | None = None
    ) -> list[CirculatingHolder]:
        code, market = parse_symbol(symbol)
        payload = self.client.get_json(
            _URL, params={"code": f"{market.value}{code}"}, ttl=3600
        )
        results: list[CirculatingHolder] = []
        for row in payload.get("sdltgd") or []:
            end_date = (str(row.get("END_DATE") or "") or "")[:10]
            if report_date and end_date != report_date:
                continue
            results.append(
                CirculatingHolder(
                    report_date=end_date,
                    rank=int(row["HOLDER_RANK"]) if row.get("HOLDER_RANK") is not None else None,
                    holder_name=str(row.get("HOLDER_NAME") or ""),
                    holder_category=_map_holder_category(row.get("HOLDER_TYPE")),
                    hold_num=to_float(row.get("HOLD_NUM")),
                    hold_ratio=to_float(row.get("FREE_HOLDNUM_RATIO")),
                    is_new=str(row.get("HOLD_NUM_CHANGE") or "") == "新进",
                )
            )
        return results

    def fetch_fund_holdings(self, symbol: str, end_date: str | None = None) -> list[FundHolding]:
        raise ProviderNotImplementedError("基金持仓需解析天天基金 HTML 或 F10 jjcg，待后续实现")

    def fetch_circulating_holders_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> list[CirculatingHolder]:
        """十大流通股东历年序列（含临时公告披露期次）。

        与 `fetch_circulating_holders` 的区别：后者走 F10 PageAjax，只返回最近一期；
        本方法走 datacenter 报表，可回溯到上市首期，用于「历年持仓变化」折线图。
        """
        code, market = parse_symbol(symbol)
        secucode = f"{code}.{market.value}"
        results: list[CirculatingHolder] = []
        page = 1
        while True:
            payload = self.client.get_json(
                _DC_URL,
                params={
                    "reportName": _REPORT_FREEHOLDERS,
                    "columns": "ALL",
                    "filter": f'(SECUCODE="{secucode}")',
                    "pageNumber": str(page),
                    "pageSize": "500",
                    "sortTypes": "-1",
                    "sortColumns": "END_DATE",
                },
                ttl=3600,
            )
            rows = (payload.get("result") or {}).get("data") or []
            if not rows:
                break
            for row in rows:
                report_date = (str(row.get("END_DATE") or "") or "")[:10]
                if not report_date:
                    continue
                if start and report_date < start:
                    continue
                if end and report_date > end:
                    continue
                # HOLD_NUM_CHANGE 是文本（"新进"/"不变"/"增"/"减"），不是股数。
                # 实际增减持股数用 HOLD_CHANGE / CHANGE_RATIO，缺则留 None（不写 0）。
                change_text = str(row.get("HOLD_NUM_CHANGE") or "")
                results.append(
                    CirculatingHolder(
                        report_date=report_date,
                        rank=int(row["HOLDER_RANK"]) if row.get("HOLDER_RANK") is not None else None,
                        holder_name=str(row.get("HOLDER_NAME") or ""),
                        holder_category=_map_holder_category(row.get("HOLDER_TYPE")),
                        hold_num=to_float(row.get("HOLD_NUM")),
                        # FREE_HOLDNUM_RATIO 是占流通股比例，HOLD_RATIO 是占总股本比例。
                        hold_ratio=to_float(row.get("HOLD_RATIO")) or to_float(row.get("FREE_HOLDNUM_RATIO")),
                        change_num=to_float(row.get("HOLD_CHANGE")),
                        change_ratio=to_float(row.get("HOLD_RATIO_CHANGE")),
                        is_new=change_text == "新进",
                        market_value=to_float(row.get("HOLDER_MARKET_CAP")),
                    )
                )
            if len(rows) < 500:
                break
            page += 1
        return results

    def _fetch_dc_pages(self, report_name: str, secucode: str, sort_col: str) -> list[dict]:
        """datacenter 报表分页拉全量。"""
        rows: list[dict] = []
        page = 1
        while True:
            payload = self.client.get_json(
                _DC_URL,
                params={
                    "reportName": report_name,
                    "columns": "ALL",
                    "filter": f'(SECUCODE="{secucode}")',
                    "pageNumber": str(page),
                    "pageSize": "500",
                    "sortTypes": "-1",
                    "sortColumns": sort_col,
                },
                ttl=3600,
            )
            batch = (payload.get("result") or {}).get("data") or []
            if not batch:
                break
            rows.extend(batch)
            if len(batch) < 500:
                break
            page += 1
        return rows

    def fetch_top_holders_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> list[dict]:
        """十大股东（总股本口径）历年序列。

        与十大流通股东的区别：含限售股，且包含「香港中央结算有限公司」（沪港通）与
        「HKSCC NOMINEES LIMITED」（港股通名义持有人），因此可用于沪港通持仓历年追踪。
        返回原始 dict（含 shares_type / holder_code / is_holdorg），由调用方决定落表字段。
        """
        code, market = parse_symbol(symbol)
        secucode = f"{code}.{market.value}"
        results: list[dict] = []
        for row in self._fetch_dc_pages(_REPORT_TOP_HOLDERS, secucode, "END_DATE"):
            report_date = (str(row.get("END_DATE") or "") or "")[:10]
            if not report_date:
                continue
            if start and report_date < start:
                continue
            if end and report_date > end:
                continue
            results.append({
                "report_date": report_date,
                "rank": int(row["HOLDER_RANK"]) if row.get("HOLDER_RANK") is not None else None,
                "holder_name": str(row.get("HOLDER_NAME") or ""),
                "holder_code": (str(row.get("HOLDER_CODE") or "") or None),
                "shares_type": (str(row.get("SHARES_TYPE") or "") or None),
                "is_holdorg": to_float(row.get("IS_HOLDORG")),
                "hold_num": to_float(row.get("HOLD_NUM")),
                "hold_ratio": to_float(row.get("HOLD_NUM_RATIO")),
                "change_num": to_float(row.get("HOLD_CHANGE")),
                "change_ratio": to_float(row.get("CHANGE_RATIO")),
                "is_new": str(row.get("HOLD_NUM_CHANGE") or "") == "新进",
                "market_value": to_float(row.get("HOLDER_MARKET_CAP")),
            })
        return results

    def fetch_holder_number_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> list[dict]:
        """股东户数历年序列（含户均持股、户均市值、筹码集中度、区间股价）。"""
        code, market = parse_symbol(symbol)
        secucode = f"{code}.{market.value}"
        results: list[dict] = []
        for row in self._fetch_dc_pages(_REPORT_HOLDER_NUM, secucode, "END_DATE"):
            end_date = (str(row.get("END_DATE") or "") or "")[:10]
            if not end_date:
                continue
            if start and end_date < start:
                continue
            if end and end_date > end:
                continue
            results.append({
                "end_date": end_date,
                "holder_total_num": to_float(row.get("HOLDER_TOTAL_NUM")),
                "total_num_ratio": to_float(row.get("TOTAL_NUM_RATIO")),
                "holder_a_num": to_float(row.get("HOLDER_A_NUM")),
                "holder_b_num": to_float(row.get("HOLDER_B_NUM")),
                "avg_free_shares": to_float(row.get("AVG_FREE_SHARES")),
                "avg_freeshares_ratio": to_float(row.get("AVG_FREESHARES_RATIO")),
                "price": to_float(row.get("PRICE")),
                "avg_hold_amt": to_float(row.get("AVG_HOLD_AMT")),
                "hold_focus": (str(row.get("HOLD_FOCUS") or "") or None),
                "hold_ratio_total": to_float(row.get("HOLD_RATIO_TOTAL")),
                "freehold_ratio_total": to_float(row.get("FREEHOLD_RATIO_TOTAL")),
            })
        return results

    def fetch_fund_holdings_top(self, symbol: str) -> list[dict]:
        """基金持股（PageAjax 的 jjcg）。只返回最近一期，页首卡片用。

        原来的 fetch_fund_holdings 未实现；jjcg 字段已够卡片展示：
        基金代码/名称/持股数/持股市值/占总股本与流通股本比例。
        """
        code, market = parse_symbol(symbol)
        payload = self.client.get_json(
            _URL, params={"code": f"{market.value}{code}"}, ttl=3600
        )
        results: list[dict] = []
        for row in payload.get("jjcg") or []:
            report_date = (str(row.get("REPORT_DATE") or "") or "")[:10]
            if not report_date:
                continue
            results.append({
                "end_date": report_date,
                "fund_code": str(row.get("HOLDER_CODE") or ""),
                "fund_name": (str(row.get("HOLDER_NAME") or "") or None),
                "hold_num": to_float(row.get("TOTAL_SHARES")),
                "hold_market_value": to_float(row.get("HOLD_VALUE")),
                "total_shares_ratio": to_float(row.get("TOTALSHARES_RATIO")),
                "free_shares_ratio": to_float(row.get("FREESHARES_RATIO")),
                "org_type": (str(row.get("ORG_TYPE") or "") or None),
            })
        return results

    def fetch_a_share_capital_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> list[dict]:
        """A 股股本变动历年序列（东财 F10 权益变动 RPT_F10_EH_EQUITY）。

        与港股股本变动分开：A 股用「权益变动」报表，字段 END_DATE/CHANGE_REASON/
        TOTAL_SHARES，覆盖上市以来历次送转/增发/配股。除权日当时的总股本是
        「分红总金额 = 每股现金 × 当时股本」的必备输入；不能用最新股本倒推。

        归属日期用 END_DATE（股本变动生效日），notice_date 也用它兜底：
        该报表不提供独立公告日，UNIQUE(stock_id, notice_date, change_date) 需要非空。
        """
        code, market = parse_symbol(symbol)
        if market.value == "HK":
            return []
        secucode = f"{code}.{market.value}"
        results: list[dict] = []
        for row in self._fetch_dc_pages(_REPORT_A_EQUITY, secucode, "END_DATE"):
            change_date = (str(row.get("END_DATE") or "") or "")[:10]
            if not change_date:
                continue
            if start and change_date < start:
                continue
            if end and change_date > end:
                continue
            results.append({
                "notice_date": change_date,
                "change_date": change_date,
                "total_shares": to_float(row.get("TOTAL_SHARES")),
                "hk_shares": None,
                "unhk_shares": None,
                "change_reason": (str(row.get("CHANGE_REASON") or "") or None),
            })
        return results

    def fetch_share_capital_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> list[dict]:
        """港股股本变动历年序列。

        港股不披露「十大股东」与「股东户数」（A 股 F10 报表对港股全部返回空），
        但股本变动能直接反映回购与注销：change_reason 含「购回股份」即当期有回购，
        总股本逐期下降即注销生效。返回 notice_date/change_date/total_shares/
        change_reason 等原始字段，由调用方决定落表。

        拆股会造成总股本跳变（如腾讯 2014 年 1:5 拆股，+403%），不可当回购解读。
        """
        code, market = parse_symbol(symbol)
        secucode = f"{code}.{market.value}"
        results: list[dict] = []
        for row in self._fetch_dc_pages(_REPORT_HK_EQUITY, secucode, "NOTICE_DATE"):
            notice_date = (str(row.get("NOTICE_DATE") or "") or "")[:10]
            if not notice_date:
                continue
            # change_date 偶尔为空，用公告日兜底：UNIQUE 依赖它，NULL 会让去重失效。
            change_date = (str(row.get("CHANGE_DATE") or "") or "")[:10] or notice_date
            if start and change_date < start:
                continue
            if end and change_date > end:
                continue
            results.append({
                "notice_date": notice_date,
                "change_date": change_date,
                "total_shares": to_float(row.get("TOTAL_SHARES")),
                "hk_shares": to_float(row.get("HK_SHARES")),
                "unhk_shares": to_float(row.get("UNHK_SHARES")),
                "change_reason": (str(row.get("CHANGE_REASON") or "") or None),
            })
        return results

    def fetch_southbound_holdings(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> list[dict]:
        """港股通（南向）个股持股日序列，来自港交所 CCASS。

        沪深两个通道的报表行是同一份合并持股数，按交易日去重取一条。
        免费接口只覆盖近端约两年；覆盖范围要显式展示，不能伪造更早数据。
        """
        code, market = parse_symbol(symbol)
        if market.value != "HK":
            return []
        secucode = f"{code}.{market.value}"
        results: list[dict] = []
        seen_dates: set[str] = set()
        for row in self._fetch_dc_pages(_REPORT_SOUTHBOUND, secucode, "TRADE_DATE"):
            trade_date = (str(row.get("TRADE_DATE") or "") or "")[:10]
            if not trade_date or trade_date in seen_dates:
                continue
            if start and trade_date < start:
                continue
            if end and trade_date > end:
                continue
            seen_dates.add(trade_date)
            results.append({
                "trade_date": trade_date,
                "hold_shares": to_float(row.get("HOLD_SHARES")),
                "hold_market_cap": to_float(row.get("HOLD_MARKET_CAP")),
                "hold_shares_ratio": to_float(row.get("HOLD_SHARES_RATIO")),
                "close_price": to_float(row.get("CLOSE_PRICE")),
                "participant_num": to_float(row.get("PARTICIPANT_NUM")),
            })
        return results

    def fetch_hk_major_holders(self, symbol: str) -> list[dict]:
        """港股主要股东权益披露（东财 F10 转载港交所披露，带报告期）。

        接口只给持股数与股份类型，占比字段恒为 0（不可用）；由调用方用
        报告期总股本折算，不能直接用 0 当占比。
        """
        code, market = parse_symbol(symbol)
        if market.value != "HK":
            return []
        payload = self.client.get_json(_HK_CORE_URL, params={"code": code}, ttl=3600)
        results: list[dict] = []
        for row in payload.get("zygd") or []:
            report_date = (str(row.get("bgrq") or "") or "").replace("/", "-")[:10]
            holder = str(row.get("cgr") or "").strip()
            if not report_date or not holder:
                continue
            results.append({
                "report_date": report_date,
                "holder_name": holder,
                "hold_shares": to_float(row.get("zjcgsl")),
                "share_type": str(row.get("gflx") or "").strip() or None,
            })
        return results

