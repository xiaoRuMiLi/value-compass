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

