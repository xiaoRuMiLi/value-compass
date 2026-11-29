"""资产负债表诊断信号：由代码从时点余额算结构与跨表背离，LLM 只做归因。

与 _diagnostic_signals（利润表/现金流）同范式，但资产负债表是时点数据：
* 只做环比/同比，不差分单季；
* 每组信号自带关键数据、候选原因、验证方向，缺数不出信号。
"""

from __future__ import annotations

from typing import Any

_MAX_SIGNALS = 6


def _series(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict) or row.get("值") is None:
            continue
        try:
            out.append({"期": str(row.get("期") or ""), "值": float(row["值"])})
        except (TypeError, ValueError):
            continue
    return out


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


def _evidence(rows: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
    return [{"期": p["期"], "指标": label, "值": p["值"]} for p in rows]


def _last_change(cross: dict[str, Any], key: str) -> tuple[float, float, float] | None:
    """返回 (上期值, 最新值, 变动%)；点数不足或上期为 0 返回 None。"""
    pts = _series(cross.get(key))
    if len(pts) < 2 or pts[-2]["值"] == 0:
        return None
    earlier, latest = pts[-2], pts[-1]
    return earlier["值"], latest["值"], round(
        (latest["值"] - earlier["值"]) / abs(earlier["值"]) * 100, 1
    )


def detect_balance_signals(
    cross: dict[str, Any],
    structure: list[dict[str, Any]],
    *,
    statement: str = "资产负债表",
) -> list[dict[str, Any]]:
    """检测资产负债表结构与跨表背离。全部基于给定序列，不估算、不补零。"""
    cross = cross or {}
    signals: list[dict[str, Any]] = []

    # 规则 1：公允价值投资走平/缩水 + 投资现金流持续流出（用户明确要的交叉验证）
    fair = _series(cross.get("公允价值计量投资亿元"))
    invest = _series(cross.get("投资现金流单季亿元"))
    invest_year = _series(cross.get("投资现金流年度亿元"))
    if len(fair) >= 2 and (len(invest) >= 2 or invest_year):
        base = abs(fair[-2]["值"]) or 1
        change_pct = (fair[-1]["值"] - fair[-2]["值"]) / base * 100
        outflows = invest[-3:]
        persistent = len(outflows) >= 2 and sum(1 for p in outflows if p["值"] < 0) >= 2
        year_out = bool(invest_year) and invest_year[-1]["值"] < 0
        if change_pct <= 1 and (persistent or year_out):
            desc = (
                f"投资现金流单季近 {len(outflows)} 期有 "
                f"{sum(1 for p in outflows if p['值'] < 0)} 期为净流出"
                if persistent else
                f"投资现金流年度净流出 {invest_year[-1]['值']} 亿元"
            )
            signals.append(_signal(
                f"公允价值计量投资由 {fair[-2]['值']} 亿元变为 {fair[-1]['值']} 亿元"
                f"（环比 {round(change_pct, 1)}%），但{desc}：投资资产账面未增而资金仍在流出",
                _evidence(fair[-2:], "公允价值计量投资亿元")
                + _evidence(outflows, "投资现金流单季亿元")
                + _evidence(invest_year[-1:], "投资现金流年度亿元"),
                [
                    "新增资金投向存款、理财或联营/合营，未计入公允价值计量投资科目",
                    "估值下行抵消本期新增投入，账面走平但现金已投出",
                    "购建长期资产的资本开支形成投资现金流但不形成金融资产余额",
                ],
                [
                    "财报附注：投资资产分类与公允价值变动明细",
                    "投资现金流明细：购买理财/存款、投资支付、购建固定资产分别多少",
                    "资产负债表：存款及理财、权益法投资的同期余额变化",
                ],
                strength="高",
            ))

    # 规则 2：现金及等价物下降 + 有息负债上升（融资未沉淀为现金）
    cash_change = _last_change(cross, "现金及等价物亿元")
    debt_change = _last_change(cross, "短期贷款亿元")
    long_change = _last_change(cross, "长期贷款亿元")
    if cash_change and (debt_change or long_change):
        debt_up = [(k, v) for k, v in (("短期贷款", debt_change), ("长期贷款", long_change)) if v and v[2] > 5]
        if cash_change[2] < -5 and debt_up:
            detail = "，".join(f"{name}环比+{v[2]}%" for name, v in debt_up)
            signals.append(_signal(
                f"现金及等价物由 {cash_change[0]} 亿元降至 {cash_change[1]} 亿元"
                f"（环比 {cash_change[2]}%），但{detail}：新增债务未沉淀为账面现金",
                _evidence(_series(cross.get("现金及等价物亿元"))[-2:], "现金及等价物亿元"),
                [
                    "融资用于偿债、分红、回购或资本开支，直接流出而非留存",
                    "经营与投资现金缺口较大，新增债务只是填补流出",
                ],
                ["现金流：筹资活动明细（偿债、分红、购建长期资产）", "财报附注：有息负债期限结构与资金用途"],
                strength="高",
            ))

    # 规则 3：应收+存货增速显著快于收入增速（营运资本占用）
    ar = _last_change(cross, "应收账款亿元")
    inv = _last_change(cross, "存货亿元")
    revenue = _series(cross.get("营业收入单季亿元"))
    rev_change = None
    if len(revenue) >= 2 and revenue[-2]["值"] != 0:
        rev_change = round(
            (revenue[-1]["值"] - revenue[-2]["值"]) / abs(revenue[-2]["值"]) * 100, 1
        )
    if ar and inv and rev_change is not None:
        if ar[2] > rev_change + 10 and inv[2] > rev_change + 10:
            signals.append(_signal(
                f"应收账款环比+{ar[2]}%、存货环比+{inv[2]}%，均显著快于营业收入单季"
                f"{rev_change}%：营运资本占用上升",
                _evidence(_series(cross.get("应收账款亿元"))[-2:], "应收账款亿元")
                + _evidence(_series(cross.get("存货亿元"))[-2:], "存货亿元")
                + _evidence(revenue[-2:], "营业收入单季亿元"),
                [
                    "赊销增加或账期放宽，收入确认早于现金回款",
                    "备货前置（扩产、涨价预期或渠道铺货）",
                    "季节性备货，属正常经营节奏",
                ],
                ["财报附注：贸易应收款项账龄与存货构成", "现金流：销售收现与购买商品支付现金"],
                strength="中",
            ))

    # 规则 4：合同负债（预收）下降但收入上升（渠道打款意愿走弱）
    contract = _last_change(cross, "合同负债亿元")
    if contract and rev_change is not None and rev_change > 0 and contract[2] < -10:
        signals.append(_signal(
            f"合同负债由 {contract[0]} 亿元降至 {contract[1]} 亿元（环比 {contract[2]}%），"
            f"但营业收入单季环比 {rev_change}%：预收蓄水池下降而收入上行",
            _evidence(_series(cross.get("合同负债亿元"))[-2:], "合同负债亿元")
            + _evidence(revenue[-2:], "营业收入单季亿元"),
            [
                "渠道打款意愿减弱，前期预收确认收入后未补充",
                "收入确认节奏与经销商打款时点错配，属季节性",
                "销售政策调整（放宽先款后货）",
            ],
            ["财报附注：合同负债/预收款项变动", "渠道：经销商数量与打款政策"],
            strength="中",
        ))

    # 规则 5：投资资产结构与总资产的相对变化
    for group in structure or []:
        name = str(group.get("组名") or "")
        yoy = group.get("同比%")
        share = group.get("占总资产%")
        if not name or yoy is None:
            continue
        try:
            yoy_val = float(yoy)
        except (TypeError, ValueError):
            continue
        if abs(yoy_val) >= 30:
            direction = "增长" if yoy_val > 0 else "下降"
            signals.append(_signal(
                f"{name}同比{direction} {yoy_val}%（占总资产 {share}%）",
                [{"期": "同比", "指标": name, "值": yoy_val}],
                [
                    "新增投资/处置导致余额变化，需结合投资活动现金流判断",
                    "公允价值变动带来的账面价值波动",
                ],
                ["财报附注：投资资产构成与变动原因", "现金流：投资活动明细"],
                strength="中",
            ))

    order = {"高": 0, "中": 1, "低": 2}
    signals.sort(key=lambda s: order.get(s.get("强度"), 3))
    return signals[:_MAX_SIGNALS]


# 信号 → 财报原文检索词。资产负债表专属口径，固定映射保证可复现。
_TERM_MAP: dict[str, tuple[str, ...]] = {
    "公允价值计量投资": ("公允价值", "金融资产", "理财", "定期存款", "估值"),
    "现金及等价物": ("现金及现金等价物", "货币资金", "存款", "融资", "借款"),
    "应收账款": ("应收账款", "贸易应收款", "账龄", "回款"),
    "合同负债": ("合同负债", "预收款项", "经销商", "打款"),
    "投资资产": ("投资", "金融资产", "联营", "合营", "估值"),
}


def evidence_terms(signals: list[dict[str, Any]]) -> list[str]:
    """按命中的信号确定资产负债表原文检索词，最多 10 个。"""
    terms: list[str] = []
    for sig in signals or []:
        title = str(sig.get("信号") or "")
        for prefix, words in _TERM_MAP.items():
            if prefix in title:
                terms.extend(words)
    terms.extend(("投资资产", "有息负债", "货币资金", "存货"))
    return list(dict.fromkeys(terms))[:10]
