"""分组解读的诊断信号：由代码算趋势与跨表背离，LLM 只做归因。

设计原则：

* 数字、方向、连续期数、背离判定全部在这里用结构化数据算好，LLM 不得自行计算；
* 只输出有足够数据支撑的信号（至少两期非空），缺数不补 0、不猜；
* 每条信号自带「可能原因」与「验证方向」，供 LLM 结合财报原文取舍，
  而不是让模型凭空编原因。
"""

from __future__ import annotations

import re
from typing import Any

# 信号最多输出条数，避免把上下文塞满后模型反而抓不住重点。
_MAX_SIGNALS = 6


def _series(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """规整 [[{"期":..., "值":...}]]，丢掉空值，保持时间正序。"""
    out: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if row.get("值") is None:
            continue
        out.append({"期": str(row.get("期") or ""), "值": float(row["值"])})
    return out


def trend(rows: list[dict[str, Any]] | None, name: str) -> dict[str, Any] | None:
    """单条序列的趋势画像：最新环比、连续方向/期数、同比、区间高低点。"""
    pts = _series(rows)
    if len(pts) < 2:
        return None
    last, prev = pts[-1], pts[-2]
    delta = round(last["值"] - prev["值"], 2)
    pct = round(delta / abs(prev["值"]) * 100, 1) if prev["值"] else None

    direction: str | None = None
    streak = 0
    for i in range(len(pts) - 1, 0, -1):
        step = pts[i]["值"] - pts[i - 1]["值"]
        step_dir = "上升" if step > 0 else ("下降" if step < 0 else "持平")
        if step_dir == "持平":
            break
        if direction is None:
            direction, streak = step_dir, 1
        elif step_dir == direction:
            streak += 1
        else:
            break

    match = re.search(r"(20\d{2})", last["期"])
    yoy_value: float | None = None
    yoy_label: str | None = None
    if match:
        year_ago = last["期"].replace(match.group(1), str(int(match.group(1)) - 1), 1)
        hit = next((p for p in pts if p["期"] == year_ago), None)
        if hit:
            yoy_value, yoy_label = hit["值"], hit["期"]

    return {
        "指标": name,
        "最近期": last["期"],
        "最近值": last["值"],
        "上期": prev["期"],
        "上期值": prev["值"],
        "环比变化额": delta,
        "环比%": pct,
        "同比%": (
            round((last["值"] - yoy_value) / abs(yoy_value) * 100, 1)
            if yoy_value is not None and yoy_value else None
        ),
        "同比对照期": yoy_label,
        "连续方向": direction,
        "连续期数": streak,
        "区间最高": round(max(p["值"] for p in pts), 2),
        "区间最低": round(min(p["值"] for p in pts), 2),
        "点数": len(pts),
    }


def trend_facts(key_items: list[dict[str, Any]], *, limit: int = 8) -> list[dict[str, Any]]:
    """关键科目的趋势画像，只保留有方向或同比/波动可用的。"""
    out: list[dict[str, Any]] = []
    for item in key_items or []:
        name = item.get("科目")
        if not name:
            continue
        # 单季优先：流量表科目累计数会天然逐季走高，趋势会失真。
        series = item.get("最近单季亿元") or item.get("最近累计亿元") or []
        item_trend = trend(series, str(name))
        if not item_trend:
            continue
        if item_trend["连续期数"] < 2 and item_trend["同比%"] is None and item_trend["环比%"] is None:
            continue
        out.append(item_trend)
        if len(out) >= limit:
            break
    return out


def _pts(cross: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return _series((cross or {}).get(key))


def _tail(rows: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    return rows[-n:] if len(rows) > n else rows


def _evidence(rows: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
    return [{"期": p["期"], "指标": label, "值": p["值"]} for p in rows]


def _signal(
    title: str,
    evidence: list[dict[str, Any]],
    causes: list[str],
    checks: list[str],
    *,
    strength: str = "中",
) -> dict[str, Any]:
    return {
        "信号": title,
        "关键数据": evidence,
        "可能原因": causes,
        "验证方向": checks,
        "强度": strength,
    }


def detect_divergences(
    cross: dict[str, Any],
    key_items: list[dict[str, Any]],
    *,
    statement: str,
) -> list[dict[str, Any]]:
    """检测跨表背离。全部基于给定序列，不做估算、不补零。"""
    cross = cross or {}
    signals: list[dict[str, Any]] = []
    by_name = {str(it.get("科目")): it for it in key_items or []}

    def series_of(name: str) -> list[dict[str, Any]]:
        item = by_name.get(name) or {}
        return _series(item.get("最近单季亿元") or item.get("最近累计亿元") or [])

    profit = _pts(cross, "净利润单季亿元")
    ocf = _pts(cross, "经营现金流单季亿元")
    # 规则 1：利润向上、经营现金流向下（盈利未落到现金）。
    if len(profit) >= 2 and len(ocf) >= 2:
        p_tail, o_tail = _tail(profit, 3), _tail(ocf, 3)
        p_up = p_tail[-1]["值"] > p_tail[0]["值"]
        o_down = o_tail[-1]["值"] < o_tail[0]["值"]
        o_weak = all(p["值"] < 0 for p in o_tail) and p_tail[-1]["值"] > 0
        if p_up and (o_down or o_weak):
            title = (
                f"净利润单季由 {p_tail[0]['值']} 亿元升至 {p_tail[-1]['值']} 亿元，"
                f"同期经营现金流单季由 {o_tail[0]['值']} 亿元变为 {o_tail[-1]['值']} 亿元：盈利与回款方向背离"
            )
            evidence = (
                _evidence(p_tail, "净利润单季亿元")
                + _evidence(o_tail, "经营现金流单季亿元")
            )
            causes = [
                "贸易应收款项增加，收入确认早于现金回款",
                "存货或预付款占用现金，采购付款快于销售回款",
                "供应商结算时点提前，应付账款/票据减少",
                "非现金收益（公允价值变动、投资收益）抬高利润但不产生现金流",
            ]
            # 把营运资本的实际历史变化直接写进信号，避免 LLM 只说「数据缺失」。
            notes: list[str] = []
            for key, label in (
                ("应收账款亿元", "应收账款"),
                ("存货亿元", "存货"),
                ("合同负债亿元", "合同负债"),
                ("应付账款亿元", "应付账款"),
            ):
                rows = _pts(cross, key)
                if len(rows) >= 2:
                    earlier, latest = rows[-2], rows[-1]
                    notes.append(f"{label}由 {earlier['值']} 亿元变为 {latest['值']} 亿元")
                    evidence.extend(_evidence(rows[-2:], key))
            if notes:
                title += "；同期" + "，".join(notes)
                causes.insert(0, "营运资本占用变化：" + "，".join(notes))
            signals.append(_signal(
                title, evidence, causes,
                [
                    "资产负债表：应收账款、存货、合同负债的同期变化",
                    "财报附注：将净利润调节为经营现金流的调节表",
                    "利润表：投资收益与公允价值变动损益的占比",
                ],
                strength="高",
            ))

    # 规则 2：公允价值投资走平/缩水，但投资现金流持续流出。
    fair = _pts(cross, "公允价值计量投资亿元")
    invest = _pts(cross, "投资现金流单季亿元")
    invest_year = _pts(cross, "投资现金流年度亿元")
    if len(fair) >= 2 and (len(invest) >= 2 or len(invest_year) >= 1):
        f_tail = _tail(fair, 3)
        base = abs(f_tail[0]["值"]) or 1
        change_pct = (f_tail[-1]["值"] - f_tail[0]["值"]) / base * 100
        flat_or_down = change_pct <= 1.0
        outflows = invest[-3:] if invest else []
        persistent_out = len(outflows) >= 2 and sum(1 for p in outflows if p["值"] < 0) >= 2
        year_out = bool(invest_year) and invest_year[-1]["值"] < 0
        if flat_or_down and (persistent_out or year_out):
            tail_desc = (
                f"投资现金流单季连续净流出（最近 {len(outflows)} 期中 "
                f"{sum(1 for p in outflows if p['值'] < 0)} 期为负）"
                if persistent_out else
                f"投资现金流年度净流出 {invest_year[-1]['值']} 亿元"
            )
            signals.append(_signal(
                f"公允价值计量投资由 {f_tail[0]['值']} 亿元变为 {f_tail[-1]['值']} 亿元"
                f"（区间变动 {round(change_pct, 1)}%），但{tail_desc}：投资资产账面未增长而资金仍在流出",
                _evidence(f_tail, "公允价值计量投资亿元")
                + _evidence(outflows, "投资现金流单季亿元")
                + _evidence(invest_year[-1:], "投资现金流年度亿元"),
                [
                    "新增资金投向存款、理财或联营/合营，未计入公允价值计量投资科目",
                    "估值下行抵消了本期新增投入，账面走平但现金已投出",
                    "购建长期资产的资本开支增加，属投资现金流但不形成金融资产余额",
                    "两科目口径不同：市值为时点余额、现金流为期间流量，期间内申赎会相互抵消",
                ],
                [
                    "财报附注：投资资产分类与公允价值变动明细",
                    "投资现金流明细：购买理财/存款、投资支付、购建固定资产分别多少",
                    "资产负债表：存款及理财、权益法投资的同期余额变化",
                ],
                strength="高",
            ))

    # 规则 3：EBITDA 高位但自由现金流为负。
    ebitda = _pts(cross, "EBITDA单季亿元")
    fcf = _pts(cross, "自由现金流亿元")
    if ebitda and fcf and ebitda[-1]["期"] == fcf[-1]["期"]:
        if ebitda[-1]["值"] > 0 and fcf[-1]["值"] < 0:
            signals.append(_signal(
                f"最近一期 EBITDA {ebitda[-1]['值']} 亿元为正，但自由现金流 {fcf[-1]['值']} 亿元为负："
                "经营利润未转化为可自由支配现金",
                _evidence(ebitda[-1:], "EBITDA单季亿元") + _evidence(fcf[-1:], "自由现金流亿元"),
                [
                    "资本开支集中投放，购建长期资产现金支出超过经营现金流",
                    "营运资本占用上升（应收、存货增加或应付减少）",
                    "利息、税项等现金支出高于会计口径扣除额",
                ],
                [
                    "现金流：购建长期资产支付的现金与经营活动净额的比值",
                    "资产负债表：应收与存货的环比变化",
                ],
                strength="高",
            ))

    # 规则 4：收入回升但销售收现走弱。
    revenue = series_of("营业总收入") or series_of("营业收入")
    cash_sales = series_of("销售商品提供劳务收到现金")
    if len(revenue) >= 2 and len(cash_sales) >= 2:
        r_tail, c_tail = _tail(revenue, 3), _tail(cash_sales, 3)
        r_up = r_tail[-1]["值"] > r_tail[0]["值"]
        c_down = c_tail[-1]["值"] < c_tail[0]["值"]
        if r_up and c_down:
            signals.append(_signal(
                f"营业总收入单季由 {r_tail[0]['值']} 亿元升至 {r_tail[-1]['值']} 亿元，"
                f"但销售收现由 {c_tail[0]['值']} 亿元降至 {c_tail[-1]['值']} 亿元：收入质量需核对",
                _evidence(r_tail, "营业收入单季亿元") + _evidence(c_tail, "销售商品提供劳务收到现金亿元"),
                [
                    "赊销比例上升或账期放宽，形成新增应收",
                    "票据结算替代现金结算，回款体现在应收票据而非现金",
                    "收入确认时点与收款时点错配，属正常季节性",
                ],
                ["资产负债表：应收账款与应收票据", "财报附注：收入确认与贸易应收款项账龄"],
                strength="中",
            ))

    # 规则 5：筹资持续流入但现金余额下降。
    finance = _pts(cross, "筹资现金流单季亿元")
    cash_end = _pts(cross, "期末现金亿元")
    if len(finance) >= 2 and len(cash_end) >= 2:
        f_tail, c_tail = _tail(finance, 3), _tail(cash_end, 3)
        f_in = sum(1 for p in f_tail if p["值"] > 0) >= 2
        c_down = c_tail[-1]["值"] < c_tail[0]["值"]
        if f_in and c_down:
            title = (
                f"筹资现金流单季近 {len(f_tail)} 期多数为净流入，但期末现金由 "
                f"{c_tail[0]['值']} 亿元降至 {c_tail[-1]['值']} 亿元：融资未沉淀为现金"
            )
            evidence = (
                _evidence(f_tail, "筹资现金流单季亿元")
                + _evidence(c_tail, "期末现金亿元")
            )
            causes = [
                "融资用于偿债、分红或回购，直接流出筹资活动",
                "经营与投资现金缺口较大，融资只是填补流出",
                "汇率变动对现金余额产生负面影响",
            ]
            debt_notes: list[str] = []
            for key, label in (
                ("短期贷款亿元", "短期贷款"),
                ("长期贷款亿元", "长期贷款"),
            ):
                rows = _pts(cross, key)
                if len(rows) >= 2:
                    earlier, latest = rows[-2], rows[-1]
                    debt_notes.append(f"{label}由 {earlier['值']} 亿元变为 {latest['值']} 亿元")
                    evidence.extend(_evidence(rows[-2:], key))
            if debt_notes:
                title += "；" + "，".join(debt_notes)
                causes.insert(0, "有息负债变化：" + "，".join(debt_notes))
            signals.append(_signal(
                title, evidence, causes,
                ["现金流：偿还债务、分配股利支付的现金", "资产负债表：有息负债与货币资金"],
                strength="中",
            ))

    # 规则 6：资本开支超过经营现金流。
    capex = series_of("购建长期资产支付的现金")
    if capex and len(capex) >= 2 and len(ocf) >= 2:
        c_tail, o_tail = _tail(capex, 3), _tail(ocf, 3)
        common = {p["期"]: p["值"] for p in o_tail}
        covered = [(p["期"], p["值"], common[p["期"]]) for p in c_tail if p["期"] in common]
        if len(covered) >= 2 and all(x[1] > x[2] and x[2] >= 0 for x in covered):
            last = covered[-1]
            signals.append(_signal(
                f"最近一期购建长期资产现金支出 {last[1]} 亿元高于经营现金流 {last[2]} 亿元，"
                f"且已连续 {len(covered)} 期如此：扩张依赖外部资金或存量现金",
                [{"期": p[0], "指标": "购建长期资产支付的现金亿元", "值": p[1]} for p in covered]
                + [{"期": p[0], "指标": "经营现金流单季亿元", "值": p[2]} for p in covered],
                ["扩产/建厂等资本开支周期前置，短期现金承压", "经营现金流季节性偏弱"],
                ["财报附注：资本开支计划与在建工程", "筹资现金流是否同步增加"],
                strength="中",
            ))

    order = {"高": 0, "中": 1, "低": 2}
    signals.sort(key=lambda s: order.get(s["强度"], 3))
    return signals[:_MAX_SIGNALS]


# 信号 → 财报原文检索词。用固定映射，避免模型自由发挥检索到无关段落。
_TERM_MAP: dict[str, tuple[str, ...]] = {
    "净利润单季": ("应收账款", "贸易应收款", "经营活动现金流", "营运资金"),
    "公允价值计量投资": ("公允价值", "投资现金流", "金融资产", "理财", "定期存款"),
    "EBITDA": ("资本开支", "自由现金流", "购建", "资本性支出"),
    "营业总收入单季": ("收入", "应收账款", "回款", "贸易应收款"),
    "筹资现金流单季": ("融资", "借款", "偿债", "股息", "现金及现金等价物"),
    "购建长期资产": ("资本开支", "购建", "在建工程", "产能"),
    # 趋势画像里出现、但没触发背离的科目也要能检索原文，避免「有变化却没证据」。
    "营业成本": ("营业成本", "毛利率", "成本", "产品结构"),
    "销售费用": ("销售费用", "营销", "市场推广", "费用"),
    "管理费用": ("管理费用", "行政开支", "研发", "费用"),
    "财务费用": ("财务费用", "汇兑", "利息", "费用"),
    "研发开支": ("研发", "开发开支", "雇员福利"),
    "毛利": ("毛利", "毛利率", "业务收入", "驱动"),
    "所得税": ("所得税", "税率", "税务"),
    "投资收益": ("投资收益", "处置", "联营", "合营"),
}


def evidence_terms(signals: list[dict[str, Any]], *, statement: str) -> list[str]:
    """按命中的信号确定原文检索词，最多 12 个，稳定可复现。

    除信号映射外，再按表别补一组基础词，覆盖「未触发背离但值得解释」的科目；
    基础词排在信号词之后，保证信号命中词优先进入检索结果。
    """
    terms: list[str] = []
    for sig in signals or []:
        title = str(sig.get("信号") or "")
        for prefix, words in _TERM_MAP.items():
            if prefix in title:
                terms.extend(words)
    if statement == "利润表":
        terms.extend((
            "毛利率", "研发", "经营盈利", "营业收入", "营业成本",
            "销售费用", "管理费用", "分业务收入", "主要原因",
        ))
    else:
        terms.extend((
            "经营活动", "投资活动", "筹资活动", "现金及现金等价物",
            "资本开支", "理财", "分红", "回购", "主要原因",
        ))
    return list(dict.fromkeys(terms))[:12]
