"""现金流量表拆解的纯计算：三大活动分组、单季/累计、现金桥、趋势与对账。

不读库、不调 LLM。所有金额沿用财报原始单位（元），前端自行换算亿元。
A 股主表是年初至今累计，单季值按相邻报告期差分；时点余额（期初/期末现金）
不参与差分。港股补充口径来自原文简明现金流量表，按 report_type 严格分列。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .balance_breakdown import (
    _rule_series,
    _value_index,
    _yoy,
    aggregate_item_yearly,
    annualize_flow_by_year,
    cumulative_to_single_quarter,
    yearly_labels_from,
)


@dataclass(frozen=True)
class CashflowRule:
    display: str
    names: tuple[str, ...]
    section: str
    subgroup: str
    sign: int = 1
    kind: str = "statement"  # statement / extracted / computed_fcf / computed_fx
    balance: bool = False  # 时点余额，不做单季差分
    a_only: bool = False
    hk_only: bool = False
    statement: str = "cashflow"
    field: str = ""
    source_label: str = ""
    note: str = ""
    single_quarter: bool = False  # 原文逐季披露；FY 行不代表全年


SECTION_NAMES = {
    "operating": "经营活动现金流",
    "investing": "投资活动现金流",
    "financing": "筹资活动现金流",
    "cash": "现金及现金等价物变动",
    "supplement": "自由现金流与补充指标",
}

ITEM_RULES: tuple[CashflowRule, ...] = (
    # 经营活动：流入/流出小计与主要收付现项目
    CashflowRule("销售商品提供劳务收到现金", ("SALES_SERVICES",), "operating", "经营流入", 1),
    CashflowRule("经营活动现金流入小计", ("TOTAL_OPERATE_INFLOW",), "operating", "经营流入", 1),
    CashflowRule("购买商品接受劳务支付现金", ("BUY_SERVICES",), "operating", "经营流出", -1),
    CashflowRule("支付给职工支付的现金", ("PAY_STAFF_CASH",), "operating", "经营流出", -1),
    CashflowRule("支付的各项税费", ("PAY_ALL_TAX",), "operating", "经营流出", -1),
    CashflowRule("收取利息手续费及佣金的现金", ("RECEIVE_INTEREST_COMMISSION",),
                 "operating", "经营流入", 1),
    CashflowRule("支付利息手续费及佣金的现金", ("PAY_INTEREST_COMMISSION",),
                 "operating", "经营流出", -1),
    CashflowRule("经营活动现金流出小计", ("TOTAL_OPERATE_OUTFLOW",), "operating", "经营流出", -1),
    CashflowRule("经营活动现金流量净额", ("NETCASH_OPERATE", "经营活动现金流量净额"),
                 "operating", "现金流净额", 1, source_label="财报现金流主表·官方小计"),
    # 投资活动
    CashflowRule("购建长期资产支付的现金", ("CONSTRUCT_LONG_ASSET",),
                 "investing", "资本开支", -1, source_label="财报现金流主表科目"),
    CashflowRule("投资活动现金流量净额", ("NETCASH_INVEST", "投资活动现金流量净额"),
                 "investing", "现金流净额", 1, source_label="财报现金流主表·官方小计"),
    # 筹资活动
    CashflowRule("筹资活动现金流量净额", ("NETCASH_FINANCE", "筹资活动现金流量净额"),
                 "financing", "现金流净额", 1, source_label="财报现金流主表·官方小计"),
    # 现金余额桥：A 股主表与港股原文均已覆盖
    CashflowRule("现金及现金等价物净增加额", ("CCE_ADD", "现金及现金等价物净增加额"),
                 "cash", "现金变动", 1, a_only=True, source_label="财报现金流主表·官方小计"),
    CashflowRule("现金及现金等价物净增加额", ("CCE_ADD",), "cash", "现金变动", 1,
                 hk_only=True, statement="extracted", field="CCE_ADD",
                 source_label="财报原文简明现金流量表"),
    CashflowRule("汇率变动对现金的影响", ("FX_EFFECT",), "cash", "现金变动", 1,
                 kind="computed_fx", a_only=True,
                 source_label="代码推导（净增加额−经营−投资−筹资）",
                 note="A 股净增加额通常已含汇率影响；该项按官方净增加额倒推，不用 0 冒充。"),
    CashflowRule("汇率变动对现金的影响", ("FX_EFFECT",), "cash", "现金变动", 1,
                 hk_only=True, statement="extracted", field="FX_EFFECT",
                 source_label="财报原文简明现金流量表",
                 note="腾讯口径的净增加额不含汇率影响，期末−期初＝净增加额＋汇率影响。"),
    CashflowRule("期初现金及现金等价物余额", ("BEGIN_CCE", "期初现金及现金等价物余额"),
                 "cash", "时点余额", 1, a_only=True, balance=True,
                 source_label="财报现金流主表·时点余额"),
    CashflowRule("期初现金及现金等价物余额", ("BEGIN_CCE",), "cash", "时点余额", 1,
                 hk_only=True, balance=True, statement="extracted", field="BEGIN_CCE",
                 source_label="财报原文简明现金流量表·时点余额"),
    CashflowRule("期末现金及现金等价物余额", ("END_CCE", "期末现金及现金等价物余额"),
                 "cash", "时点余额", 1, a_only=True, balance=True,
                 source_label="财报现金流主表·时点余额"),
    CashflowRule("期末现金及现金等价物余额", ("END_CCE",), "cash", "时点余额", 1,
                 hk_only=True, balance=True, statement="extracted", field="END_CCE",
                 source_label="财报原文简明现金流量表·时点余额"),
    # 自由现金流：A 股用 OCF−资本开支推导；港股用公司披露口径，绝不混算。
    CashflowRule("自由现金流（OCF−资本开支）", (), "supplement", "自由现金流", 1,
                 kind="computed_fcf", a_only=True, source_label="代码计算（OCF−资本开支）",
                 note="国际通用简化口径；与港股公司披露的自由现金流定义不同，不可直接横比。"),
    CashflowRule("自由现金流（公司披露）", ("FCF_DISCLOSED",), "supplement", "自由现金流", 1,
                 hk_only=True, statement="extracted", field="FCF_DISCLOSED",
                 source_label="财报原文披露",
                 note="公司自定义非 IFRS 口径，逐季披露；FY 行是第四季单季值，"
                      "年度值由已披露季度合计，缺季不补零。",
                 single_quarter=True),
)

_BRIDGE_NAMES = (
    "经营活动现金流量净额", "投资活动现金流量净额", "筹资活动现金流量净额",
    "汇率变动对现金的影响", "现金及现金等价物净增加额",
    "期初现金及现金等价物余额", "期末现金及现金等价物余额",
)


def _latest_index(series: list[float | None]) -> int | None:
    for index in range(len(series) - 1, -1, -1):
        if series[index] is not None:
            return index
    return None


def build_cashflow_breakdown(
    statement_rows: list[dict[str, Any]],
    *,
    currency: str = "CNY",
    extracted_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """把现金流原始行拆解为前端结构；纯计算，不读库、不调 LLM。"""
    is_hk = currency == "HKD"
    rows = [row for row in statement_rows if str(row.get("statement_type")) == "cashflow"]
    index = _value_index(rows)
    extracted: dict[str, dict[str, dict[str, float]]] = {}
    for row in extracted_rows or []:
        field = str(row.get("field_code") or "")
        date = str(row.get("report_date") or "")[:10]
        report_type = str(row.get("report_type") or "")
        value = row.get("value_cny")
        if not field or len(date) < 10 or value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        extracted.setdefault(field, {}).setdefault(date, {})[report_type] = number

    dates: set[str] = set(index.get("NETCASH_OPERATE", {}))
    for by_date in index.values():
        dates.update(by_date)
    for by_date in extracted.values():
        dates.update(by_date)
    labels = sorted(date for date in dates if len(date) == 10 and date[4:5] == "-")
    year_labels = yearly_labels_from(labels)
    current_period = labels[-1] if labels else ""

    def extracted_series(
        field: str, balance: bool, single_quarter: bool = False
    ) -> tuple[list[float | None], list[float | None], list[float | None], list[int | None]]:
        """返回 (期值, 单季值, 年度值, 年度已披露季度数)；时点余额不生成单季值。"""
        by_date = extracted.get(field, {})
        cumulative: list[float | None] = []
        for label in labels:
            cols = by_date.get(label, {})
            value = next((cols[key] for key in ("FY", "Q3", "H1", "Q1")
                          if cols.get(key) is not None), None)
            if value is None and not balance:
                value = next((cols[key] for key in sorted(cols, reverse=True)
                              if key.endswith("_SINGLE")), None)
            cumulative.append(value)
        yearly: list[float | None] = []
        yearly_quarters: list[int | None] = [None] * len(year_labels)
        if single_quarter and not balance:
            # 腾讯 FCF 虽按 Q1/H1/Q3/FY 标注 report_type，原文给的是「第 N 季」
            # 单季值，FY 行只是 Q4；不能把 FY 行当全年，也不能再差分一次。
            single = list(cumulative)
            annualized = annualize_flow_by_year(labels, cumulative)
            for i, year in enumerate(year_labels):
                bucket = annualized.get(str(year)[:4]) or {}
                yearly.append(bucket.get("value"))
                yearly_quarters[i] = bucket.get("quarters")
        elif balance:
            single = [None] * len(labels)
            yearly = [by_date.get(f"{str(year)[:4]}-12-31", {}).get("FY")
                      for year in year_labels]
        else:
            single = list(cumulative_to_single_quarter(labels, cumulative))
            for i, label in enumerate(labels):
                cols = by_date.get(label, {})
                explicit = next((cols[key] for key in sorted(cols, reverse=True)
                                 if key.endswith("_SINGLE")), None)
                if explicit is not None:
                    single[i] = explicit
            yearly = [by_date.get(f"{str(year)[:4]}-12-31", {}).get("FY")
                      for year in year_labels]
        return cumulative, single, yearly, yearly_quarters

    def series_for(rule: CashflowRule) -> tuple[
        list[float | None], list[float | None], list[float | None], list[int | None]
    ]:
        if rule.kind == "computed_fcf":
            ocf = _rule_series(
                CashflowRule("ocf", ("NETCASH_OPERATE",), "", ""), index, labels)
            capex = _rule_series(
                CashflowRule("capex", ("CONSTRUCT_LONG_ASSET",), "", ""), index, labels)
            cumulative = [
                round(o - c, 2) if o is not None and c is not None else None
                for o, c in zip(ocf, capex)
            ]
            single = cumulative_to_single_quarter(labels, cumulative)
            yearly = aggregate_item_yearly(labels, cumulative, year_labels)
            return cumulative, single, yearly, [None] * len(year_labels)
        if rule.kind == "computed_fx":
            ocf = _rule_series(
                CashflowRule("ocf", ("NETCASH_OPERATE",), "", ""), index, labels)
            invest = _rule_series(
                CashflowRule("invest", ("NETCASH_INVEST",), "", ""), index, labels)
            finance = _rule_series(
                CashflowRule("finance", ("NETCASH_FINANCE",), "", ""), index, labels)
            change = _rule_series(CashflowRule("change", ("CCE_ADD",), "", ""), index, labels)
            # 东财「现金及现金等价物净增加额」通常已含汇率影响，正确拆分为：
            # 净增加额 = 经营净额 + 投资净额 + 筹资净额 + 汇率影响。
            # 不能用「期末−期初−净增加额」——若净增加额本身等于期末−期初，它恒为 0。
            cumulative = [
                round(c - o - i - f, 2)
                if None not in (c, o, i, f) else None
                for c, o, i, f in zip(change, ocf, invest, finance)
            ]
            single = cumulative_to_single_quarter(labels, cumulative)
            yearly = aggregate_item_yearly(labels, cumulative, year_labels)
            return cumulative, single, yearly, [None] * len(year_labels)
        if rule.statement == "extracted":
            return extracted_series(rule.field, rule.balance, rule.single_quarter)
        cumulative = _rule_series(rule, index, labels)
        if rule.balance:
            single = [None] * len(labels)
        else:
            single = cumulative_to_single_quarter(labels, cumulative)
        yearly = aggregate_item_yearly(labels, cumulative, year_labels)
        return cumulative, single, yearly, [None] * len(year_labels)

    def item_payload(rule: CashflowRule) -> dict[str, Any]:
        values, single, yearly, yearly_quarters = series_for(rule)
        idx = _latest_index(values)
        sidx = _latest_index(single)
        latest = values[idx] if idx is not None else None
        latest_single = single[sidx] if sidx is not None else None
        return {
            "name": rule.display,
            "subgroup": rule.subgroup,
            "section": rule.section,
            "sign": rule.sign,
            "kind": rule.kind,
            "balance": rule.balance,
            "values": values,
            "single_values": single,
            "yearly_values": yearly,
            "yearly_quarters": yearly_quarters,
            "latest": latest,
            "latest_date": labels[idx] if idx is not None else None,
            "latest_single": latest_single,
            "latest_single_date": labels[sidx] if sidx is not None else None,
            "yoy": _yoy(values, labels),
            "share_of_ocf": (
                round(abs(latest) / ocf_latest * 100, 2)
                if latest is not None and ocf_latest and rule.display != "经营活动现金流量净额"
                else None
            ),
            "source": rule.statement if rule.kind == "statement" else "computed",
            "source_label": rule.source_label or {
                "statement": "财报现金流主表科目", "extracted": "财报原文抽取",
                "computed": "代码计算值",
            }.get(rule.statement if rule.kind == "statement" else "computed", "代码计算值"),
            "note": rule.note,
        }

    ocf_series = _rule_series(CashflowRule("ocf", ("NETCASH_OPERATE",), "", ""), index, labels)
    ocf_idx = _latest_index(ocf_series)
    ocf_latest = ocf_series[ocf_idx] if ocf_idx is not None else None

    sections: dict[str, Any] = {}
    payloads: dict[str, dict[str, Any]] = {}
    for section_key, section_name in SECTION_NAMES.items():
        items: list[dict[str, Any]] = []
        for rule in ITEM_RULES:
            if rule.section != section_key:
                continue
            if rule.hk_only and not is_hk:
                continue
            if rule.a_only and is_hk:
                continue
            payload = item_payload(rule)
            payloads[rule.display] = payload
            items.append(payload)
        items.sort(key=lambda it: (it["latest"] is None, -(it["latest"] or 0)))
        sections[section_key] = {
            "name": section_name,
            "items": items,
            "summable": False,  # 现金流净额、时点余额、FCF 不可相加
            "total": [None] * len(labels),
        }

    def pick(name: str, use_single: bool) -> float | None:
        payload = payloads.get(name)
        if not payload:
            return None
        series = payload["single_values"] if use_single else payload["values"]
        if not series:
            return None
        idx = _latest_index(series)
        return series[idx] if idx is not None else None

    def build_bridge(use_single: bool) -> dict[str, Any]:
        steps: list[dict[str, Any]] = []
        begin = None if use_single else pick("期初现金及现金等价物余额", False)
        end = None if use_single else pick("期末现金及现金等价物余额", False)
        flows = [
            ("经营活动现金流量净额", "经营现金流"),
            ("投资活动现金流量净额", "投资现金流"),
            ("筹资活动现金流量净额", "筹资现金流"),
        ]
        # 腾讯的净增加额不含汇率影响，单季桥不能以它校验含汇率的流量和；
        # 累计桥用「期末−期初」校验时才把汇率影响计入。
        if not is_hk or begin is not None:
            flows.append(("汇率变动对现金的影响", "汇率影响"))
        if begin is not None and end is not None:
            steps.append({"name": "期初现金", "value": begin, "sign": 1, "kind": "start"})
        for name, label in flows:
            value = pick(name, use_single)
            if value is None:
                continue
            steps.append({"name": label, "value": value, "sign": 1, "kind": "flow"})
        if begin is not None and end is not None:
            check_name, check_value = "期末现金", end
        else:
            check_name = "现金净增加额"
            check_value = pick("现金及现金等价物净增加额", use_single)
            if check_value is None:
                check_value = next((step["value"] for step in steps[::-1]
                                    if step["kind"] == "flow"), None)
        steps.append({"name": check_name, "value": check_value, "sign": 1, "kind": "check"})
        running = begin if begin is not None else 0
        for step in steps:
            if step["kind"] in ("start", "check"):
                continue
            running += step["value"] or 0
        check = steps[-1]
        if check["value"] is not None and running is not None:
            check["diff"] = round(running - check["value"], 2)
        return {"steps": steps, "unit": "元"}

    def build_trend(use_single: bool) -> dict[str, Any]:
        size = min(12, len(labels))
        win = labels[len(labels) - size:] if size else []
        key = "single_values" if use_single else "values"
        def series(name: str) -> list[float | None]:
            payload = payloads.get(name)
            if not payload:
                return [None] * len(win)
            values = payload[key]
            return values[len(values) - size:] if size else []
        balance = payloads.get("期末现金及现金等价物余额", {}).get("values", [])
        return {
            "labels": win,
            "operating": series("经营活动现金流量净额"),
            "investing": series("投资活动现金流量净额"),
            "financing": series("筹资活动现金流量净额"),
            "balance": balance[len(balance) - size:] if size and balance else [],
        }

    def reconciliation(section: str, detail: float | None, official: float | None,
                       official_name: str) -> dict[str, Any]:
        diff = round(detail - official, 2) if detail is not None and official is not None else None
        return {
            "section": section, "detail": detail, "official": official,
            "official_name": official_name, "diff": diff,
            "aligned": (
                diff is not None
                and abs(diff) <= max(1.0, abs(official or 0) * 1e-4)
            ),
        }

    ocf = pick("经营活动现金流量净额", False)
    inflow = pick("经营活动现金流入小计", False)
    outflow = pick("经营活动现金流出小计", False)
    incf = pick("投资活动现金流量净额", False)
    fincf = pick("筹资活动现金流量净额", False)
    fx = pick("汇率变动对现金的影响", False)
    begin = pick("期初现金及现金等价物余额", False)
    end = pick("期末现金及现金等价物余额", False)
    net_change = pick("现金及现金等价物净增加额", False)

    recon: list[dict[str, Any]] = []
    if inflow is not None and outflow is not None and ocf is not None:
        recon.append(reconciliation(
            "operating", round(inflow - outflow, 2), ocf, "经营活动现金流量净额"))
    cash_detail = None
    if None not in (ocf, incf, fincf):
        cash_detail = round(ocf + incf + fincf + (fx or 0), 2)
    cash_official = end - begin if end is not None and begin is not None else net_change
    if cash_detail is not None and cash_official is not None:
        recon.append(reconciliation("cash", cash_detail, cash_official, "期末−期初现金"))

    notes = [
        "A 股主表为年初至今累计，单季值由相邻报告期差分；期初/期末现金为时点余额，不做差分。"
        if not is_hk else
        "港股现金流来自财报原文简明现金流量表；单季/累计按 report_type 分列，期初/期末现金不做差分。",
        "腾讯自由现金流按季披露，FY 行只是第四季单季值；年度值由已披露季度合计，"
        "缺季不补零并标注已披露季度数。" if is_hk else
        "A 股自由现金流为代码按单季 OCF−资本开支推导，年度值按四季合计。",
        "腾讯口径的现金净增加额不含汇率影响，桥接以期末−期初现金校验；"
        "A 股净增加额通常已含汇率影响，倒推的汇率项接近 0 属正常。" if is_hk else
        "A 股汇率影响＝净增加额−经营净额−投资净额−筹资净额，为代码倒推值，不冒充财报披露科目。",
    ]

    return {
        "symbol": "",
        "labels": labels,
        "year_labels": year_labels,
        "current_period": current_period,
        "currency": currency,
        "sections": sections,
        "section_reconciliation": recon,
        "cash_bridge": build_bridge(False),
        "single_cash_bridge": build_bridge(True),
        "cash_trend": build_trend(False),
        "single_cash_trend": build_trend(True),
        "notes": notes,
        "bridge_names": list(_BRIDGE_NAMES),
    }
