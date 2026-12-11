"""利润表拆解的纯计算：科目分组、单季/累计口径、年度聚合、利润桥、构成饼图。

本模块只消费普通 dict，不读文件/DB、不调 LLM。所有金额、比率、差额均由代码计算。

口径要点（与资产负债表不同，务必区分）：
1. 利润表是「期间流量」，A 股与港股季度披露均为年初至今累计值。直接把累计值
   当单季画柱状图会得到阶梯上升的假象，因此 values 为原始累计值，single_values
   为差分出的单季值；依赖期缺失时留 None，不硬凑。
2. 年度值是全年累计（取该年最后一个已披露报告期），不是四个单季再相加——
   两者在四期齐全时相等，但港股只有 H1/FY 时后者会丢数。用 yearly_quarters
   标注该年实际披露期数，不足 4 期显式提示。
3. A 股不披露毛利字段，用「营业收入 − 营业成本」计算；港股直接披露毛利。
4. 利润桥按市场走两套科目：A 股走营业总成本，港股走毛利→经营溢利。
   每一步都与财报官方小计对账，差额暴露缺科目或口径差异。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fundamental.analysis.balance_breakdown import (
    _rule_series,
    _value_index,
    aggregate_item_yearly,
    cumulative_to_single_quarter,
    yearly_labels_from,
)

# 单季差分只在同一自然年内有效：Q1 用累计，Q2/H1、Q3、Q4/FY 依次相减。
_BASE_PERIOD = {"03-31": None, "06-30": "03-31", "09-30": "06-30", "12-31": "09-30"}

# 只有这些核心科目异常时才禁用整条单季桥。投资收益/公允价值/减值等科目本身
# 允许正负变号，历史数据里的符号翻转不应让整张利润桥消失；异常仍逐项标注。
BRIDGE_BLOCKING_ITEMS = frozenset({
    "营业收入", "营业成本", "营业总收入", "营业总成本", "毛利",
    "销售费用", "管理费用", "财务费用", "所得税费用", "少数股东损益",
    "利息收入", "联营合营投资收益", "其他经营项目",
})


def _source_aware_series(
    rule: IncomeRule, index: dict[str, dict[str, float]], labels: list[str]
) -> tuple[list[float | None], list[str | None]]:
    """与 _rule_series 同规则取数，但额外记录每期实际命中的别名。

    别名切换（如 H1 取「溢利其他项目」、Q3 取「非运算项目」）会让差分把两个
    不同科目相减；必须显式记录，不能只留下数值。
    """
    series: list[float | None] = []
    sources: list[str | None] = []
    for label in labels:
        value: float | None = None
        source: str | None = None
        for name in rule.names:
            candidate = index.get(name, {}).get(label)
            if candidate is not None:
                value, source = candidate, name
                break
        series.append(value)
        sources.append(source)
    return series, sources


def _single_diff_issue(
    labels: list[str],
    series: list[float | None],
    sources: list[str | None] | None = None,
) -> str | None:
    """检查同一自然年内的累计序列能否安全差分出单季值。

    两类不可比：一是年内累计值下降（通常意味着中途换了列报科目/准则），
    二是相邻期取到了不同别名（两个字段被当成同义科目）。返回首个问题说明。
    """
    by_year: dict[str, list[tuple[str, float | None, str | None]]] = {}
    for i, label in enumerate(labels):
        date = str(label)[:10]
        if date[5:] not in _BASE_PERIOD:
            continue
        by_year.setdefault(date[:4], []).append((date, series[i], sources[i] if sources else None))
    for points in by_year.values():
        points.sort(key=lambda item: item[0])
        for (d0, v0, s0), (d1, v1, s1) in zip(points, points[1:]):
            if v0 is None or v1 is None:
                continue
            if sources is not None and s0 is not None and s1 is not None and s0 != s1:
                return f"{d0}→{d1} 累计来源科目变更（{s0}→{s1}）"
            if v0 == 0:
                direction = 1 if v1 >= 0 else -1
            else:
                direction = 1 if v0 > 0 else -1
            tolerance = max(1.0, abs(v0) * 1e-6)
            if v1 * direction < v0 * direction - tolerance:
                return f"{d0}→{d1} 同年内累计值下降（{round(v0, 2)}→{round(v1, 2)}）"
    return None


@dataclass(frozen=True)
class IncomeRule:
    """一个利润表展示项。names 同时收港股中文名、A股中文名与标准码，按序取首个有值者。"""

    display: str
    names: tuple[str, ...]
    section: str
    subgroup: str
    sign: int = 1  # 在利润桥中的方向：收入/收益 +1，成本/费用/税 -1
    kind: str = "statement"  # statement / computed_gross_profit / nonrecurring / eps / computed_da
    hk_only: bool = False
    a_only: bool = False
    statement: str = "income"  # income / cashflow / extracted（原文抽取表）
    field: str = ""  # statement=extracted 时的 field_code
    source_label: str = ""  # 覆盖默认来源文案
    note: str = ""  # 口径提示（如非 IFRS、代码加总）


# 官方小计：利润桥锚点 + 占比/比率分母，不进明细分组。
TOTAL_RULES: tuple[IncomeRule, ...] = (
    IncomeRule("营业总收入", ("营业总收入", "营业额", "TOTAL_OPERATE_INCOME"), "totals", "收入"),
    IncomeRule("营业收入", ("营业收入", "营运收入", "OPERATE_INCOME"), "totals", "收入"),
    IncomeRule("营业总成本", ("营业总成本", "TOTAL_OPERATE_COST"), "totals", "成本"),
    IncomeRule("营业成本", ("营业成本", "营运支出", "OPERATE_COST"), "totals", "成本"),
    IncomeRule("毛利", ("毛利", "GROSS_PROFIT", "004007999"), "totals", "利润"),
    IncomeRule("营业利润", ("营业利润", "经营溢利", "OPERATE_PROFIT", "004010999"), "totals", "利润"),
    IncomeRule("利润总额", ("利润总额", "除税前溢利", "TOTAL_PROFIT", "004011999"), "totals", "利润"),
    IncomeRule("净利润", ("净利润", "除税后溢利", "NETPROFIT", "004012999"), "totals", "利润"),
    IncomeRule("归母净利润", ("归母净利润", "股东应占溢利", "PARENT_NETPROFIT", "004025002"), "totals", "利润"),
)

SECTION_NAMES = {
    "revenue": "收入与毛利",
    "operating_expense": "期间费用",
    "other_income": "其他经营收益与减值",
    "operating_profit": "营业利润与营业外",
    "tax_profit": "所得税与净利润",
    "comprehensive": "综合收益与每股收益",
    "supplement": "补充口径：折旧摊销 / EBITDA / 非IFRS / 研发开支",
}

# 明细项：sign 表示该项在利润桥里的方向（成本费用为负）。
ITEM_RULES: tuple[IncomeRule, ...] = (
    # 收入与毛利
    IncomeRule("营业总收入", ("营业总收入", "营业额", "TOTAL_OPERATE_INCOME"), "revenue", "收入", 1),
    IncomeRule("营业收入", ("营业收入", "营运收入", "OPERATE_INCOME"), "revenue", "收入", 1),
    IncomeRule("其他业务收入", ("其他业务收入", "OTHER_BUSINESS_INCOME"), "revenue", "收入", 1),
    IncomeRule("营业成本", ("营业成本", "营运支出", "OPERATE_COST"), "revenue", "毛利计算", -1),
    IncomeRule("其他业务成本", ("其他业务成本", "OTHER_BUSINESS_COST"), "revenue", "毛利计算", -1),
    IncomeRule("税金及附加", ("税金及附加", "OPERATE_TAX_ADD"), "revenue", "毛利计算", -1),
    IncomeRule("毛利", ("毛利", "GROSS_PROFIT", "004007999"), "revenue", "毛利计算", 1,
               kind="computed_gross_profit"),
    # 期间费用
    IncomeRule("销售费用", ("销售及分销费用", "销售费用", "SALE_EXPENSE", "004010003"),
               "operating_expense", "期间费用", -1),
    IncomeRule("管理费用", ("行政开支", "管理费用", "MANAGE_EXPENSE", "004010004"),
               "operating_expense", "期间费用", -1),
    IncomeRule("研发费用", ("研发费用", "RESEARCH_EXPENSE"), "operating_expense", "期间费用", -1),
    IncomeRule("财务费用", ("融资成本", "财务费用", "FINANCE_EXPENSE", "004011201"),
               "operating_expense", "期间费用", -1),
    IncomeRule("利息费用", ("利息费用", "利息费用（财务费用明细）", "INTEREST_EXPENSE",
                        "FE_INTEREST_EXPENSE"), "operating_expense", "财务费用明细", -1),
    IncomeRule("利息收入", ("利息收入", "利息收入（财务费用明细）", "INTEREST_INCOME",
                        "FE_INTEREST_INCOME"), "operating_expense", "财务费用明细", 1),
    # 其他经营收益与减值
    IncomeRule("其他收益", ("其他收益", "OTHER_INCOME", "004010002"), "other_income", "经营收益", 1),
    IncomeRule("投资收益", ("投资收益", "INVEST_INCOME"), "other_income", "经营收益", 1),
    IncomeRule("联营合营投资收益", ("应占联营公司溢利", "对联营合营企业投资收益",
                            "INVEST_JOINT_INCOME", "004011202"), "other_income", "经营收益", 1),
    IncomeRule("公允价值变动收益", ("公允价值变动收益", "FAIRVALUE_CHANGE_INCOME"),
               "other_income", "经营收益", 1),
    IncomeRule("资产处置收益", ("资产处置收益", "ASSET_DISPOSAL_INCOME"),
               "other_income", "经营收益", 1),
    IncomeRule("信用减值损失", ("信用减值损失", "CREDIT_IMPAIRMENT_INCOME"),
               "other_income", "减值", 1),
    IncomeRule("资产减值损失", ("资产减值损失", "ASSET_IMPAIRMENT_LOSS", "ASSET_IMPAIRMENT_INCOME"),
               "other_income", "减值", 1),
    # 「非运算项目」是东财的勾稽平衡项，与「溢利其他项目」不是同一科目；
    # 早期把两者当别名会让历史差分把两条不同列报线的数字相减，已拆开且不再进利润桥。
    IncomeRule("其他经营项目", ("溢利其他项目", "004011997"),
               "other_income", "经营收益", 1),
    # 营业利润与营业外
    IncomeRule("营业利润", ("经营溢利", "营业利润", "OPERATE_PROFIT", "004010999"),
               "operating_profit", "利润小计", 1),
    IncomeRule("营业外收入", ("营业外收入", "NONBUSINESS_INCOME"), "operating_profit", "营业外", 1),
    IncomeRule("营业外支出", ("营业外支出", "NONBUSINESS_EXPENSE"), "operating_profit", "营业外", -1),
    IncomeRule("利润总额", ("除税前溢利", "利润总额", "TOTAL_PROFIT", "004011999"),
               "operating_profit", "利润小计", 1),
    # 所得税与净利润
    IncomeRule("所得税费用", ("税项", "所得税费用", "INCOME_TAX", "004012001"),
               "tax_profit", "税负", -1),
    IncomeRule("净利润", ("除税后溢利", "净利润", "NETPROFIT", "004012999"),
               "tax_profit", "利润小计", 1),
    IncomeRule("少数股东损益", ("少数股东损益", "MINORITY_INTEREST", "004025001"),
               "tax_profit", "归属", -1),
    IncomeRule("归母净利润", ("股东应占溢利", "归母净利润", "PARENT_NETPROFIT", "004025002"),
               "tax_profit", "利润小计", 1),
    IncomeRule("扣非归母净利润", ("扣非归母净利润", "DEDUCT_PARENT_NETPROFIT"),
               "tax_profit", "归属", 1, a_only=True),
    IncomeRule("非经常性损益", ("非经常性损益",), "tax_profit", "归属", 1,
               kind="nonrecurring", a_only=True),
    # 综合收益与每股
    IncomeRule("综合收益总额", ("全面收益总额", "综合收益总额", "TOTAL_COMPRE_INCOME", "004039999"),
               "comprehensive", "综合收益", 1),
    IncomeRule("归母综合收益", ("本公司拥有人应占全面收益总额", "归母综合收益总额",
                          "PARENT_TCI", "004040002"), "comprehensive", "综合收益", 1),
    IncomeRule("少数股东综合收益", ("非控股权益应占全面收益总额", "少数股东综合收益",
                            "MINORITY_TCI", "004040001"), "comprehensive", "综合收益", 1),
    IncomeRule("基本每股收益", ("每股基本盈利", "基本每股收益", "BASIC_EPS", "004027002"),
               "comprehensive", "每股", 1, kind="eps"),
    IncomeRule("稀释每股收益", ("每股摊薄盈利", "稀释每股收益", "DILUTED_EPS", "004027003"),
               "comprehensive", "每股", 1, kind="eps"),
    # 补充口径 A：A 股利润表无折旧摊销行，原文从现金流量表「资产减值准备」之后的分项取；
    # 严格标注来源，不冒充利润表科目，也不和港股 EBITDA 调节表口径混用。
    IncomeRule("固定资产折旧", ("固定资产/油气资产/生产性生物资产折旧", "FA_IR_DEPR"),
               "supplement", "折旧与摊销", 1, statement="cashflow", a_only=True,
               source_label="现金流量表科目"),
    IncomeRule("无形资产摊销", ("无形资产摊销", "IA_AMORTIZE"),
               "supplement", "折旧与摊销", 1, statement="cashflow", a_only=True,
               source_label="现金流量表科目"),
    IncomeRule("长期待摊费用摊销", ("长期待摊费用摊销", "LPE_AMORTIZE"),
               "supplement", "折旧与摊销", 1, statement="cashflow", a_only=True,
               source_label="现金流量表科目"),
    IncomeRule("使用权资产折旧（现金流）", ("使用权资产折旧", "USERIGHT_ASSET_AMORTIZE"),
               "supplement", "折旧与摊销", 1, statement="cashflow", a_only=True,
               source_label="现金流量表科目"),
    IncomeRule("折旧与摊销合计（现金流）", (), "supplement", "折旧与摊销", 1,
               kind="computed_da", a_only=True, source_label="代码加总（现金流量表分项）",
               note="四个现金流量表分项同期加总；缺项期留空，不用 0 补数。"),
    # 补充口径 B：港股主表已有的 IFRS 经营盈利/期内盈利（换用港股译名呈现）。
    IncomeRule("经营盈利（IFRS）", ("经营溢利", "OPERATE_PROFIT", "004010999"),
               "supplement", "港股盈利口径", 1, hk_only=True, source_label="财报主表科目"),
    IncomeRule("期内盈利（IFRS）", ("除税后溢利", "NETPROFIT", "004012999"),
               "supplement", "港股盈利口径", 1, hk_only=True, source_label="财报主表科目"),
    IncomeRule("研发开支（财报附注披露）", ("HK_RND_EXPENSE",),
               "supplement", "研发开支", -1, hk_only=True, statement="extracted",
               field="HK_RND_EXPENSE", source_label="财报附注原文披露",
               note="腾讯利润表不单列研发费用；该项为附注披露的研发产生开支，含雇员福利等，不参与利润桥。"),
    IncomeRule("分占联营及合营公司盈利/(亏损)净额", ("HK_SHARE_ASSOCIATES_JV_NET",),
               "supplement", "港股盈利口径", 1, hk_only=True, statement="extracted",
               field="HK_SHARE_ASSOCIATES_JV_NET", source_label="财报原文非IFRS调节表·已报告列"),
    IncomeRule("非IFRS经营盈利", ("HK_NON_IFRS_OPERATING_PROFIT",),
               "supplement", "港股盈利口径", 1, hk_only=True, statement="extracted",
               field="HK_NON_IFRS_OPERATING_PROFIT", source_label="财报原文非IFRS调节表·末列",
               note="公司披露的非国际财务报告准则口径，不等同于 IFRS 经营溢利。"),
    IncomeRule("非IFRS期内盈利", ("HK_NON_IFRS_PERIOD_PROFIT",),
               "supplement", "港股盈利口径", 1, hk_only=True, statement="extracted",
               field="HK_NON_IFRS_PERIOD_PROFIT", source_label="财报原文非IFRS调节表·末列",
               note="公司披露的非国际财务报告准则口径，不等同于 IFRS 期内盈利。"),
    IncomeRule("非IFRS归母盈利", ("HK_NON_IFRS_PARENT_PROFIT",),
               "supplement", "港股盈利口径", 1, hk_only=True, statement="extracted",
               field="HK_NON_IFRS_PARENT_PROFIT", source_label="财报原文非IFRS调节表·末列",
               note="公司披露的非国际财务报告准则口径，不等同于 IFRS 股东应占溢利。"),
    # 补充口径 C：港股 EBITDA 与折旧摊销来自 EBITDA 调节表，单季/累计按 report_type 区分。
    IncomeRule("EBITDA", ("HK_EBITDA",), "supplement", "EBITDA 与折旧摊销", 1,
               hk_only=True, statement="extracted", field="HK_EBITDA",
               source_label="财报原文 EBITDA 调节表"),
    IncomeRule("经调整EBITDA", ("HK_ADJUSTED_EBITDA",), "supplement", "EBITDA 与折旧摊销", 1,
               hk_only=True, statement="extracted", field="HK_ADJUSTED_EBITDA",
               source_label="财报原文 EBITDA 调节表",
               note="公司口径：EBITDA 加回按权益结算的股份酬金，属非 IFRS 指标。"),
    IncomeRule("物业设备等折旧", ("HK_DEPRECIATION_PPE",), "supplement", "EBITDA 与折旧摊销", 1,
               hk_only=True, statement="extracted", field="HK_DEPRECIATION_PPE",
               source_label="财报原文 EBITDA 调节表"),
    IncomeRule("使用权资产折旧", ("HK_DEPRECIATION_ROU",), "supplement", "EBITDA 与折旧摊销", 1,
               hk_only=True, statement="extracted", field="HK_DEPRECIATION_ROU",
               source_label="财报原文 EBITDA 调节表"),
    IncomeRule("无形资产及土地使用权摊销", ("HK_AMORTIZATION",),
               "supplement", "EBITDA 与折旧摊销", 1, hk_only=True,
               statement="extracted", field="HK_AMORTIZATION",
               source_label="财报原文 EBITDA 调节表"),
    IncomeRule("折旧合计（EBITDA调节）", ("HK_DEPRECIATION",), "supplement", "EBITDA 与折旧摊销", 1,
               hk_only=True, statement="extracted", field="HK_DEPRECIATION",
               source_label="代码加总（原文两个折旧分项）"),
    # 海油口径：DD&A 来自现金流量表附註调节表（非腾讯 EBITDA 调节表），仅年度 FY。
    IncomeRule("折旧、折耗和摊销（现金流量表附註）", ("HK_DDA_TOTAL",),
               "supplement", "折旧与摊销", 1, hk_only=True, statement="extracted",
               field="HK_DDA_TOTAL", source_label="现金流量表附註调节表·年度 FY",
               note="海油年报现金流量表附註「税前利润与经营业务现金流入净额的调节」DD&A 加回行，"
                    "年度 FY 值，无单季披露；与 EBITDA 调节表口径不同，不混用。"),
)


def _yearly_quarters(labels: list[str], series: list[float | None], year_labels: list[str]) -> list[int]:
    """该年实际有值的报告期数，用于标注年度值是全年还是不足 4 季。"""
    counts: dict[str, int] = {}
    for label, value in zip(labels, series):
        year = str(label)[:4]
        if value is not None and year.isdigit():
            counts[year] = counts.get(year, 0) + 1
    return [counts.get(str(y)[:4], 0) for y in year_labels]


def _latest_index(series: list[float | None]) -> int | None:
    return next((i for i in range(len(series) - 1, -1, -1) if series[i] is not None), None)


def _yoy_single(series: list[float | None], single: list[float | None], labels: list[str]) -> float | None:
    """最新单季相对上年同期单季的变化率；缺任一期则留空。"""
    if not labels or single[-1] is None:
        return None
    year = int(labels[-1][:4])
    prior_label = f"{year - 1}{labels[-1][4:]}"
    if prior_label not in labels:
        return None
    prior = single[labels.index(prior_label)]
    if prior in (None, 0):
        return None
    return round((single[-1] - prior) / abs(prior) * 100, 2)


def build_income_breakdown(
    statement_rows: list[dict[str, Any]],
    *,
    currency: str = "CNY",
    statement_currency: str | None = None,
    extracted_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """把利润表原始科目行拆解为前端可展示结构；纯计算，不读库、不调 LLM。"""
    is_hk = currency == "HKD"
    income_rows = [row for row in statement_rows if str(row.get("statement_type")) == "income"]
    cashflow_rows = [row for row in statement_rows if str(row.get("statement_type")) == "cashflow"]
    index = _value_index(income_rows)
    cashflow_index = _value_index(cashflow_rows)

    # 原文抽取口径：同一报告期可能同时有单季（*_SINGLE）与年初至今（FY/Q3/H1）两种值。
    # 分别存列，避免单季值覆盖年报值后被差分出假数据。
    extracted: dict[str, dict[str, dict[str, float]]] = {}
    for row in extracted_rows or []:
        code = str(row.get("field_code") or "")
        date = str(row.get("report_date") or "")[:10]
        report_type = str(row.get("report_type") or "")
        try:
            value = float(row.get("value_cny"))
        except (TypeError, ValueError):
            continue
        if code and len(date) == 10 and report_type and value == value:
            extracted.setdefault(code, {}).setdefault(date, {})[report_type] = value

    def extracted_series(code: str) -> tuple[list[float | None], list[float | None], list[float | None]]:
        """返回 (累计值, 单季值, 年度值)；年度只认原文 FY 列，缺则留空。"""
        by_date = extracted.get(code, {})
        cumulative: list[float | None] = []
        for label in labels:
            cols = by_date.get(label, {})
            value = next(
                (cols[key] for key in ("FY", "Q3", "H1", "Q1")
                 if cols.get(key) is not None),
                None,
            )
            if value is None:
                # 只有单季披露的期次保留单季值；年度聚合仍只认 FY 列，不冒充全年。
                value = next(
                    (cols[key] for key in sorted(cols, reverse=True) if key.endswith("_SINGLE")),
                    None,
                )
            cumulative.append(value)
        derived = cumulative_to_single_quarter(labels, cumulative)
        single: list[float | None] = []
        for i, label in enumerate(labels):
            cols = by_date.get(label, {})
            explicit = next(
                (cols[key] for key in sorted(cols, reverse=True) if key.endswith("_SINGLE")),
                None,
            )
            single.append(explicit if explicit is not None else derived[i])
        yearly = [
            by_date.get(f"{year[:4]}-12-31", {}).get("FY") for year in year_labels
        ]
        return cumulative, single, yearly

    dates: set[str] = set()
    for by_date in index.values():
        dates.update(by_date)
    labels = sorted(dates)
    year_labels = yearly_labels_from(labels)
    current_period = labels[-1] if labels else ""

    primary = {rule.display: _rule_series(rule, index, labels) for rule in TOTAL_RULES}

    # 毛利：A 股东财不披露该字段，用营业收入 − 营业成本；港股有直接披露值。
    gross_rule = next(r for r in TOTAL_RULES if r.display == "毛利")
    gross = list(primary["毛利"])
    for i in range(len(labels)):
        if gross[i] is None:
            revenue = primary["营业收入"][i]
            cost = primary["营业成本"][i]
            gross[i] = round(revenue - cost, 2) if revenue is not None and cost is not None else None
    primary["毛利"] = gross

    # 扣非归母 → 非经常性损益（A 股独有）：归母 − 扣非归母。
    parent = primary["归母净利润"]
    deduct = _rule_series(
        next(r for r in ITEM_RULES if r.display == "扣非归母净利润"), index, labels
    )
    nonrecurring = [
        round(p - d, 2) if p is not None and d is not None else None
        for p, d in zip(parent, deduct)
    ]

    latest_revenue = next((v for v in reversed(primary["营业总收入"] if is_hk else primary["营业收入"])
                           if v is not None), None)

    def item_payload(rule: IncomeRule) -> dict[str, Any]:
        item_source = "statement"
        item_note = rule.note
        source_series: list[str | None] | None = None
        if rule.kind == "computed_gross_profit":
            series = list(gross)
        elif rule.kind == "nonrecurring":
            series = list(nonrecurring)
        elif rule.kind == "computed_da":
            components = [
                _rule_series(r, cashflow_index, labels) for r in ITEM_RULES
                if r.section == "supplement" and r.statement == "cashflow"
            ]
            series = []
            for i in range(len(labels)):
                present = [row[i] for row in components if row[i] is not None]
                series.append(round(sum(present), 2) if present else None)
        elif rule.statement == "extracted":
            series, extracted_single, extracted_yearly = extracted_series(rule.field)
            single = list(extracted_single)
            yearly = list(extracted_yearly)
            item_source = "extracted"
        elif rule.statement == "cashflow":
            series = _rule_series(rule, cashflow_index, labels)
            item_source = "cashflow"
        else:
            series, source_series = _source_aware_series(rule, index, labels)
        # EPS 本身是每期披露值，累计口径下差分没有经济含义，保留原值。
        if rule.statement != "extracted":
            single = list(series) if rule.kind == "eps" else cumulative_to_single_quarter(labels, series)
            # 年度值取该年最后一个已披露报告期的累计数（四期齐全时等于全年），
            # 不把单季再相加：港股只有 H1/FY 时相加会丢掉上半年。
            yearly = aggregate_item_yearly(labels, series, year_labels)
        idx = _latest_index(series)
        sidx = _latest_index(single)
        latest = series[idx] if idx is not None else None
        latest_single = single[sidx] if sidx is not None else None
        # 仅年度披露的原文口径（只有 FY、无单季列）：差分不出单季值，
        # 不能让前端在单季口径下拿年度值冒充单季，需显式标记按年度展示。
        annual_only = bool(
            rule.statement == "extracted"
            and any(v is not None for v in series)
            and not any(v is not None for v in single)
        )
        ratio = (
            round(abs(latest) / latest_revenue * 100, 2)
            if latest is not None and latest_revenue and rule.kind != "eps"
            else None
        )
        source_label = rule.source_label or {
            "statement": "财报主表科目", "cashflow": "现金流量表科目",
            "extracted": "财报原文抽取", "computed": "代码计算值",
        }[item_source if rule.kind == "statement" else "computed"]
        diff_issue = None
        if rule.statement != "extracted" and rule.kind != "eps":
            diff_issue = _single_diff_issue(labels, series, source_series)
        blocking = diff_issue is not None and (
            rule.display in BRIDGE_BLOCKING_ITEMS or rule.kind == "computed_gross_profit"
        )
        return {
            "name": rule.display,
            "subgroup": rule.subgroup,
            "section": rule.section,
            "sign": rule.sign,
            "kind": rule.kind,
            "values": series,                    # 财报原始累计值
            "single_values": single,              # 差分单季值
            "yearly_values": yearly,              # 年度累计值
            "yearly_quarters": _yearly_quarters(labels, series, year_labels),
            "latest": latest,
            "latest_date": labels[idx] if idx is not None else None,
            "latest_single": latest_single,
            "latest_single_date": labels[sidx] if sidx is not None else None,
            "yoy": _yoy_single(series, single, labels),
            "share_of_revenue": ratio,
            "source": item_source,
            "source_label": source_label,
            "note": item_note,
            "single_reliable": not blocking,
            "single_blocking": blocking,
            "single_reliability_note": diff_issue,
            "annual_only": annual_only,
        }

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
        # 补充口径混有 EBITDA、折旧、非IFRS 等不可相加的指标，合计无经济含义，显式留空。
        summable = section_key != "supplement"
        sections[section_key] = {
            "name": section_name,
            "items": items,
            "summable": summable,
            "total": [
                sum(it["values"][i] for it in items if it["values"][i] is not None) or None
                if summable else None
                for i in range(len(labels))
            ],
        }

    def total_payload(rule: IncomeRule) -> dict[str, Any]:
        series = gross if rule.display == "毛利" else primary[rule.display]
        single = cumulative_to_single_quarter(labels, series)
        idx = _latest_index(series)
        sidx = _latest_index(single)
        diff_issue = _single_diff_issue(labels, series)
        return {
            "name": rule.display,
            "values": series,
            "single_values": single,
            "yearly_values": aggregate_item_yearly(labels, series, year_labels),
            "yearly_quarters": _yearly_quarters(labels, series, year_labels),
            "latest": series[idx] if idx is not None else None,
            "latest_date": labels[idx] if idx is not None else None,
            "latest_single": single[sidx] if sidx is not None else None,
            "latest_single_date": labels[sidx] if sidx is not None else None,
            "yoy": _yoy_single(series, single, labels),
            "single_reliable": diff_issue is None,
            "single_blocking": True,
            "single_reliability_note": diff_issue,
        }

    totals = [total_payload(rule) for rule in TOTAL_RULES]

    # 利润桥：按市场选科目，每一步带官方小计对照。values 来自同一口径（累计或单季）。
    def build_bridge(use_single: bool) -> dict[str, Any]:
        unreliable: set[str] = set()

        def pick(name: str) -> float | None:
            payload = payloads[name]
            if use_single and not payload.get("single_reliable", True):
                unreliable.add(name)
                return None
            series = payload["single_values"] if use_single else payload["values"]
            return series[-1] if series else None

        def official(name: str) -> float | None:
            total = next(t for t in totals if t["name"] == name)
            if use_single and not total.get("single_reliable", True):
                unreliable.add(name)
                return None
            series = total["single_values"] if use_single else total["values"]
            return series[-1] if series else None

        steps: list[dict[str, Any]] = []
        if is_hk:
            steps = [
                {"name": "营运收入", "value": pick("营业收入"), "sign": 1, "kind": "start"},
                {"name": "营运支出", "value": pick("营业成本"), "sign": -1, "kind": "flow"},
                {"name": "销售及分销费用", "value": pick("销售费用"), "sign": -1, "kind": "flow"},
                {"name": "行政开支", "value": pick("管理费用"), "sign": -1, "kind": "flow"},
                {"name": "其他收益", "value": pick("其他收益"), "sign": 1, "kind": "flow"},
                {"name": "经营溢利", "value": official("营业利润"), "sign": 1, "kind": "check"},
                {"name": "利息收入", "value": pick("利息收入"), "sign": 1, "kind": "flow"},
                {"name": "融资成本", "value": pick("财务费用"), "sign": -1, "kind": "flow"},
                {"name": "联营合营损益", "value": pick("联营合营投资收益"), "sign": 1, "kind": "flow"},
                {"name": "其他经营项目", "value": pick("其他经营项目"), "sign": 1, "kind": "flow"},
                {"name": "除税前溢利", "value": official("利润总额"), "sign": 1, "kind": "check"},
                {"name": "税项", "value": pick("所得税费用"), "sign": -1, "kind": "flow"},
                {"name": "除税后溢利", "value": official("净利润"), "sign": 1, "kind": "check"},
                {"name": "少数股东损益", "value": pick("少数股东损益"), "sign": -1, "kind": "flow"},
                {"name": "股东应占溢利", "value": official("归母净利润"), "sign": 1, "kind": "check"},
            ]
        else:
            steps = [
                {"name": "营业总收入", "value": official("营业总收入"), "sign": 1, "kind": "start"},
                {"name": "营业总成本", "value": official("营业总成本"), "sign": -1, "kind": "flow"},
                {"name": "其他收益", "value": pick("其他收益"), "sign": 1, "kind": "flow"},
                {"name": "投资收益", "value": pick("投资收益"), "sign": 1, "kind": "flow"},
                # A 股「对联营合营企业投资收益」是「投资收益」的其中项（东财两字段同值），
                # 已在明细分组展示，利润桥不再重复计入。
                {"name": "公允价值变动", "value": pick("公允价值变动收益"), "sign": 1, "kind": "flow"},
                {"name": "资产处置收益", "value": pick("资产处置收益"), "sign": 1, "kind": "flow"},
                {"name": "信用减值损失", "value": pick("信用减值损失"), "sign": 1, "kind": "flow"},
                {"name": "资产减值损失", "value": pick("资产减值损失"), "sign": 1, "kind": "flow"},
                {"name": "营业利润", "value": official("营业利润"), "sign": 1, "kind": "check"},
                {"name": "营业外收入", "value": pick("营业外收入"), "sign": 1, "kind": "flow"},
                {"name": "营业外支出", "value": pick("营业外支出"), "sign": -1, "kind": "flow"},
                {"name": "利润总额", "value": official("利润总额"), "sign": 1, "kind": "check"},
                {"name": "所得税费用", "value": pick("所得税费用"), "sign": -1, "kind": "flow"},
                {"name": "净利润", "value": official("净利润"), "sign": 1, "kind": "check"},
                {"name": "少数股东损益", "value": pick("少数股东损益"), "sign": -1, "kind": "flow"},
                {"name": "归母净利润", "value": official("归母净利润"), "sign": 1, "kind": "check"},
            ]
        # 逐级累加，检查每个锚点与官方小计的差额（亿元）。
        running: float | None = None
        for step in steps:
            value = step["value"]
            if step["kind"] == "check":
                if running is not None and value is not None:
                    step["diff"] = round(running - value, 2)
                running = value
                continue
            if value is not None:
                running = (running or 0) + value * step["sign"]
            step["diff"] = None
        return {
            "period": current_period,
            "steps": steps,
            "basis": "单季值" if use_single else "年初至今累计值",
            "available": not (use_single and unreliable),
            "unreliable_steps": sorted(unreliable),
            "reason": "单季差分口径不可比：" + "、".join(sorted(unreliable)) if unreliable else "",
        }

    # 饼图：净利润归属 + 期间费用结构。累计/单季严格分开，由前端按当前口径选择；
    # 不再隐式优先取单季——否则单季桥被禁用、表格回退累计时，饼图仍停在单季值，
    # 同一页两个数字互相矛盾。缺值直接留空，不跨口径回退、不补 0。
    def build_pie(use_single: bool) -> dict[str, Any]:
        def value_of(name: str) -> float | None:
            p = payloads.get(name)
            if not p:
                return None
            series = p["single_values"] if use_single else p["values"]
            return series[-1] if series else None

        attribution = [
            {"name": "归母净利润", "value": value_of("归母净利润")},
            {"name": "少数股东损益", "value": value_of("少数股东损益")},
        ]
        # 饼图只能表达正向构成：财务费用为负时是净利息收入（收益），不塞进费用饼图，
        # 明细表仍如实显示负值。
        expense = [
            {"name": name, "value": value_of(name)}
            for name in ("销售费用", "管理费用", "研发费用", "财务费用")
            if value_of(name) is not None and value_of(name) > 0
        ]
        return {
            "netprofit_attribution": [x for x in attribution if x["value"] is not None],
            "expense_structure": expense,
        }

    # 对账：利润桥锚点 + 毛利率/净利率，供前端自动暴露缺口。
    reconciliation = []
    for name in ("营业利润", "利润总额", "净利润", "归母净利润"):
        row = next(t for t in totals if t["name"] == name)
        reconciliation.append({
            "name": name,
            "latest": row["latest"],
            "latest_single": row["latest_single"],
            "yoy": row["yoy"],
        })

    profit_bridge = build_bridge(False)
    single_bridge = build_bridge(True)

    # 两套饼图值口径完全分离，并各自带报告期与口径标签，供前端严格按当前口径取用。
    pie_cumulative = build_pie(False)
    pie_single = build_pie(True)
    pie_cumulative.update({"basis": "年初至今累计值", "period": current_period})
    parent_single = payloads.get("归母净利润", {}).get("latest_single_date")
    pie_single.update({
        "basis": "差分单季值",
        "period": parent_single or current_period,
        # 单季不可比时，饼图也不得出数（与表格/利润桥同一判定）。
        "available": bool(single_bridge["available"]),
    })

    notes: list[str] = []
    if not income_rows:
        notes.append("当前标的利润表科目尚未入库。")
    else:
        notes.append(
            "values 为财报原始累计值（年初至今），single_values 为差分单季值；"
            + ("默认展示累计口径。" if not single_bridge["available"] else "默认展示单季。")
        )
        notes.append("年度值取该年最后一个已披露报告期的累计数，yearly_quarters 标注披露期数。")
        if not single_bridge["available"]:
            notes.append(
                "单季利润桥已停用：" + single_bridge["reason"]
                + "；这些科目的年内累计值下降或来源科目变更，差分会把不同列报口径相减。"
            )
        if not is_hk:
            notes.append("A 股毛利为「营业收入 − 营业成本」计算值；东财原表不披露毛利字段。")
            notes.append("A 股折旧摊销从现金流量表分项取数，单季值由年初至今累计差分，非利润表原科目。")
        else:
            notes.append("港股「营业额」与「营运收入」口径不同（后者含其他营业收入），利润桥以营运收入为起点。")
            notes.append("EBITDA/非IFRS/折旧摊销取自财报原文调节表，单季与年初至今列严格按 report_type 区分；非IFRS 不等于 IFRS 主表口径。")

    return {
        "labels": labels,
        "year_labels": year_labels,
        "current_period": current_period,
        "currency": currency,
        "statement_currency": statement_currency or currency,
        "totals": totals,
        "sections": sections,
        "profit_bridge": profit_bridge,
        "single_profit_bridge": single_bridge,
        "pie": {
            # 兼容旧字段：累计口径（页面默认/单季不可用时的回退口径）。
            "netprofit_attribution": pie_cumulative["netprofit_attribution"],
            "expense_structure": pie_cumulative["expense_structure"],
            # 两套口径严格分离，前端按当前口径选择并展示标签。
            "cumulative": pie_cumulative,
            "single": pie_single,
        },
        "reconciliation": reconciliation,
        "notes": notes,
    }
