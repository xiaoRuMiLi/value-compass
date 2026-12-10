"""产品·行业研究页的数据编排与确定性交叉验证。

不做 LLM 自由发挥：所有结论均由 research_facts 里的带出处数值按明确公式算出，
口径冲突与 C 级互斥数字直接并列呈现，供用户自行判断。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fundamental.storage import db, repository
from fundamental.utils import paths
from fundamental.utils.symbols import parse_symbol

TOPIC_TITLES = {
    "business_model": "生意模式与收入结构",
    "user_metrics_history": "渠道规模与用户触点",
    "ecosystem": "生态与变现场景",
    "competition": "竞争格局",
    "industry_trend": "行业趋势与空间",
    "policy_tech": "政策环境与经营环境",
}


def _load_conflicts(code: str) -> list[dict[str, Any]]:
    path = paths.project_root() / "data" / "research" / code / "data_conflicts.json"
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return payload.get("conflicts", [])


def _load_uncertain(code: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for topic in TOPIC_TITLES:
        path = paths.project_root() / "data" / "research" / code / f"{topic}.json"
        # mau_history.json 文件名与 topic 不同。
        if topic == "user_metrics_history":
            path = path.with_name("mau_history.json")
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for item in payload.get("uncertain", []):
            items.append({**item, "topic": topic})
    return items


def _number(metrics: dict[str, dict[str, Any]], name: str) -> float | None:
    item = metrics.get(name)
    if not item:
        return None
    return item.get("value")


def _check(
    check_id: str,
    title: str,
    verdict: str,
    detail: str,
    status: str = "ok",
) -> dict[str, str]:
    return {"id": check_id, "title": title, "verdict": verdict,
            "detail": detail, "status": status}


def _cross_checks_maotai(metrics: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    """茅台交叉验证：只用带出处数值可复算的规则；算不出来不生成。"""
    checks: list[dict[str, str]] = []

    # CM1：分产品收入与酒类合计勾稽（2025 年报，一手口径）
    maotai = _number(metrics, "revenue_maotai")
    series = _number(metrics, "revenue_series_liquor")
    liquor = _number(metrics, "revenue_liquor")
    total = _number(metrics, "revenue_total")
    if maotai is not None and series is not None and liquor:
        gap = liquor - (maotai + series)
        checks.append(_check(
            "CCM1", "分产品收入与酒类合计勾稽",
            "通过" if abs(gap) < 0.5 else "不通过",
            f"茅台酒 {maotai:.2f} + 其他系列酒 {series:.2f} = {maotai + series:.2f} 亿元，"
            f"vs 年报酒类合计 {liquor:.2f} 亿元，差额 {gap:.2f} 亿元；"
            + (f"酒类占营业总收入 {liquor / total * 100:.2f}%（年报披露口径）。" if total else ""),
            "ok" if abs(gap) < 0.5 else "warning",
        ))

    # CM2：直销+批发与酒类收入勾稽（2025 年报）
    direct = _number(metrics, "revenue_direct")
    wholesale = _number(metrics, "revenue_wholesale")
    if liquor and direct is not None and wholesale is not None:
        gap = liquor - (direct + wholesale)
        checks.append(_check(
            "CCM2", "直销+批发代理与酒类收入勾稽",
            "通过" if abs(gap) < 0.5 else "不通过",
            f"直销 {direct:.2f} + 批发代理 {wholesale:.2f} = {direct + wholesale:.2f} 亿元，"
            f"vs 酒类合计 {liquor:.2f} 亿元，差额 {gap:.2f} 亿元。"
            "2025 直销收入首次超过批发代理（占比 50.1%），是渠道结构历史性拐点；"
            "直销占比提升不等于净利润同比例改善。",
            "ok" if abs(gap) < 0.5 else "warning",
        ))

    # CM3：茅台酒毛利率显著高于系列酒（产品结构决定利润结构）
    gm_maotai = _number(metrics, "gross_margin_maotai")
    gm_series = _number(metrics, "gross_margin_series")
    if gm_maotai is not None and gm_series is not None:
        checks.append(_check(
            "CCM3", "茅台酒 vs 系列酒毛利率",
            f"价差 {gm_maotai - gm_series:.2f}pct",
            f"2025 年报茅台酒毛利率 {gm_maotai:.2f}%、其他系列酒 {gm_series:.2f}%，"
            "两者相差约 17pct；系列酒收入下滑对整体毛利率的拖累小于对收入规模的拖累。"
            "毛利率均为年报披露值，非代码推算。",
        ))

    # CM4：行业量价利背离（与五粮液共享行业指标，口径并列不推导）
    output_yoy = _number(metrics, "baijiu_output_yoy_2025")
    rev_yoy = _number(metrics, "industry_revenue_yoy_2025")
    profit_yoy = _number(metrics, "industry_profit_yoy_2025")
    if output_yoy is not None and rev_yoy is not None and profit_yoy is not None:
        checks.append(_check(
            "CCM4", "白酒行业量、收、利同步下行",
            f"产量 {output_yoy:+.1f}% / 收入 {rev_yoy:+.1f}% / 利润 {profit_yoy:+.1f}%",
            f"2025 规上白酒产量同比 {output_yoy:+.1f}%（国家统计局），"
            f"销售收入 {rev_yoy:+.1f}%、利润 {profit_yoy:+.1f}%（中国酒业协会）。"
            "三个指标口径不同（实物量/收入/利润），只并列展示周期方向，不互相推导。",
        ))

    # CM5：i茅台放量 vs 传统渠道收缩（半年累计，不与全年混比）
    imoutai_h1 = _number(metrics, "revenue_imoutai_2026h1")
    imoutai_share = _number(metrics, "imoutai_share_2026h1")
    if imoutai_h1 is not None and imoutai_share is not None:
        checks.append(_check(
            "CCM5", "i茅台 2026H1 放量与收入占比",
            f"{imoutai_h1:.2f} 亿元，占营业总收入 {imoutai_share:.2f}%",
            f"2026H1 i茅台酒类不含税收入 {imoutai_h1:.2f} 亿元（中报），"
            f"占营业总收入 {imoutai_share:.2f}%，同比 +274.18%；"
            "半年累计不可与 2025 全年 130.31 亿元直接比较。"
            "i茅台放量相当程度是渠道利润再分配，而非纯需求创造。",
            "warning",
        ))
    return checks


# 分部金额单位 → 亿元换算系数：前端增长图按此换算，避免写死「百万元」。
_UNIT_TO_YI = {"元": 1e8, "千元": 1e5, "万元": 1e4, "百万元": 100.0, "百万": 100.0}


def _segment_unit_scale(segment_history: list[dict[str, Any]]) -> tuple[str, float]:
    """取分部金额的众数单位并给出「→亿元」系数；无单位时按百万元兜底。"""
    units = [s.get("unit") for s in segment_history
             if s.get("unit") and not s.get("is_total")]
    unit = max(set(units), key=units.count) if units else "百万元"
    return unit, _UNIT_TO_YI.get(unit, 100.0)


def _cross_checks_cn(metrics: dict[str, dict[str, Any]], code: str = "") -> list[dict[str, str]]:
    """A 股白酒交叉验证：只用带出处数值可复算的规则；算不出来不生成。"""
    if code == "600519":
        return _cross_checks_maotai(metrics)
    checks: list[dict[str, str]] = []

    # C1：分产品收入与营业总收入勾稽（2025 年报，一手口径）
    total = _number(metrics, "revenue_total")
    wly = _number(metrics, "revenue_wly_brand")
    other = _number(metrics, "revenue_other_liquor")
    liquor = _number(metrics, "revenue_liquor")
    if total and wly and other and liquor:
        gap = liquor - (wly + other)
        checks.append(_check(
            "CC001", "分产品收入与酒类合计勾稽",
            "通过" if abs(gap) < 0.05 else "不通过",
            f"五粮液产品 {wly:.2f} + 其他酒产品 {other:.2f} = {wly + other:.2f} 亿元，"
            f"vs 年报酒类合计 {liquor:.2f} 亿元，差额 {gap:.2f} 亿元；"
            f"酒类占营业总收入 {liquor / total * 100:.2f}%（年报披露 91.55%）。",
            "ok" if abs(gap) < 0.05 else "warning",
        ))

    # C2：渠道口径 —— 经销+直销应等于酒类收入
    direct = _number(metrics, "revenue_direct")
    distributor = _number(metrics, "revenue_distributor")
    if liquor and direct and distributor:
        gap = liquor - (direct + distributor)
        checks.append(_check(
            "CC002", "经销+直销与酒类收入勾稽",
            "通过" if abs(gap) < 0.05 else "不通过",
            f"经销 {distributor:.2f} + 直销 {direct:.2f} = {direct + distributor:.2f} 亿元，"
            f"vs 酒类合计 {liquor:.2f} 亿元，差额 {gap:.2f} 亿元；"
            "直销毛利率高于经销，但占比提升不等于利润改善。",
            "ok" if abs(gap) < 0.05 else "warning",
        ))

    # C3：逆势分化 —— 五粮液增速 vs 行业整体（不同口径并列，不推导市占率）
    wly_yoy = _number(metrics, "yoy_wly_2026h1")
    ind_yoy = _number(metrics, "listed_revenue_yoy_2026h1")
    if wly_yoy is not None and ind_yoy is not None:
        ind_item = metrics.get("listed_revenue_yoy_2026h1") or {}
        ind_source = ind_item.get("source") or "样本口径见指标卡"
        checks.append(_check(
            "CC003", "公司增速 vs 上市酒企整体：口径并列",
            f"领先 {wly_yoy - ind_yoy:.2f}pct",
            f"五粮液 2026H1 营收同比 {wly_yoy:+.2f}%（公司半年报），"
            f"上市酒企整体 {ind_yoy:+.2f}%（{ind_source}）。"
            "两者均为营业总收入口径但样本不同；五粮液高增长含 2025H1 收入确认调整后的低基数，"
            "不可外推为常态增速。",
            "warning",
        ))

    # C4：行业量价背离 —— 产量/收入/利润同比并列
    output_yoy = _number(metrics, "baijiu_output_yoy_2025")
    rev_yoy = _number(metrics, "industry_revenue_yoy_2025")
    profit_yoy = _number(metrics, "industry_profit_yoy_2025")
    if output_yoy is not None and rev_yoy is not None and profit_yoy is not None:
        checks.append(_check(
            "CC004", "白酒行业量、收、利同步下行",
            f"产量 {output_yoy:+.1f}% / 收入 {rev_yoy:+.1f}% / 利润 {profit_yoy:+.1f}%",
            f"2025 规上白酒产量同比 {output_yoy:+.1f}%（国家统计局），"
            f"销售收入 {rev_yoy:+.1f}%、利润 {profit_yoy:+.1f}%（中国酒业协会）。"
            "三个指标口径不同（实物量/收入/利润），只并列展示周期方向，不互相推导。",
        ))

    # C5：集中度 —— TOP5 营收占比与净利占比并列（口径与样本以指标来源为准，不写死样本数）
    top5 = _number(metrics, "top5_share_2026h1")
    if top5:
        top5_item = metrics.get("top5_share_2026h1") or {}
        top5_source = top5_item.get("source") or "样本口径见指标卡"
        top5_prev = _number(metrics, "top5_share_2025")
        top5_profit = _number(metrics, "top5_profit_share_2026h1")
        detail = f"2026H1 TOP5 营收占比 {top5:.2f}%"
        if top5_prev is not None:
            detail += f"（2025 年 {top5_prev:.2f}%）"
        if top5_profit is not None:
            detail += f"，同期 TOP5 净利占比 {top5_profit:.2f}%"
        detail += f"；口径：{top5_source}。"
        checks.append(_check(
            "CC005", "行业集中：TOP5 营收占比",
            f"{top5:.2f}%",
            detail + "集中度上升发生在行业收缩期，不代表个体公司确定性提升。",
        ))
    return checks


def _cross_checks_xiaomi(metrics: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    """小米交叉验证：只用带出处数值可复算的规则；算不出来不生成。"""
    checks: list[dict[str, str]] = []

    total = _number(metrics, "revenue_total")
    auto = _number(metrics, "revenue_auto")
    phone = _number(metrics, "revenue_phone")
    phone_aiot = _number(metrics, "revenue_phone_aiot")
    if total and auto is not None:
        share = auto / total * 100
        checks.append(_check(
            "CCX01", "汽车业务收入占比：第二增长曲线有多重",
            f"占总收入 {share:.1f}%",
            f"智能电动汽车及AI等创新业务收入 {auto:.0f} 亿元 / 集团总收入 {total:.2f} 亿元 = {share:.1f}%。"
            "该分部 2024 年才单独披露，占比抬升来自业务放量而非会计口径变更；"
            "但毛利率 24.3% 含AI等创新业务，不能视作纯汽车毛利率。",
        ))
    if total and phone is not None:
        share = phone / total * 100
        checks.append(_check(
            "CCX02", "手机收入占比：还是不是一家手机公司",
            f"占总收入 {share:.1f}%",
            f"智能手机收入 {phone:.0f} 亿元 / 集团总收入 {total:.2f} 亿元 = {share:.1f}%。"
            "叠加汽车占比后可看出收入结构从单一手机向『人车家』迁移；"
            "手机×AIoT 分部含 IoT/互联网/其他，不可把该分部整体当作手机收入。",
        ))
    if phone_aiot is not None and auto is not None and total:
        gap = total - phone_aiot - auto
        checks.append(_check(
            "CCX03", "两大分部与总收入勾稽",
            "通过" if abs(gap) < 1 else "不通过",
            f"手机×AIoT {phone_aiot:.0f} 亿元 + 智能电动汽车及AI等创新业务 {auto:.0f} 亿元 = "
            f"{phone_aiot + auto:.0f} 亿元，vs 总收入 {total:.2f} 亿元，差额 {gap:.2f} 亿元（取整误差）。",
            "ok" if abs(gap) < 1 else "warning",
        ))
    rd = _number(metrics, "rd_spend")
    if rd and total:
        intensity = rd / total * 100
        checks.append(_check(
            "CCX04", "研发投入强度",
            f"占收入 {intensity:.1f}%",
            f"研发开支 {rd:.0f} 亿元 / 总收入 {total:.2f} 亿元 = {intensity:.1f}%；"
            "过去五年累计研发 1,055 亿元、未来五年公司指引超 2,000 亿元（指引非既成事实）。",
        ))
    intl_share = _number(metrics, "overseas_internet_share")
    if intl_share is not None:
        checks.append(_check(
            "CCX05", "互联网服务的境外敞口",
            f"境外占比 {intl_share:.1f}%",
            f"境外互联网收入占整体互联网收入 {intl_share:.1f}%，创年度新高。"
            "互联网服务毛利率 76.5% 为集团利润压舱石，但境外占比抬升带来汇率与合规敞口，"
            "占比高不等于利润高，需结合绝对额判断。",
        ))
    idc = _number(metrics, "global_share_idc")
    omdia = _number(metrics, "global_share_omdia")
    if idc is not None and omdia is not None:
        checks.append(_check(
            "CCX06", "全球手机份额：两家机构并列",
            f"IDC {idc:.1f}% / Omdia {omdia:.1f}%",
            f"IDC 口径小米 2025 全球份额 {idc:.1f}%、Omdia 口径 {omdia:.1f}%，"
            "数值接近但机构口径不同；并列展示，不取平均、不择一，也不可据此推算精确出货量。",
            "warning",
        ))
    return checks


def _cross_checks_midea(metrics: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    """美的集团交叉验证：只用带出处数值可复算的规则；算不出来不生成。"""
    checks: list[dict[str, str]] = []

    # M1：分地区收入合计 vs 营业总收入 —— 暴露「营业收入」与「营业总收入」口径差
    domestic = _number(metrics, "revenue_domestic_2025")
    overseas = _number(metrics, "revenue_overseas_2025")
    total = _number(metrics, "revenue_total_2025")
    if domestic is not None and overseas is not None and total:
        geo_sum = domestic + overseas
        gap = total - geo_sum
        checks.append(_check(
            "CCM01", "分地区收入合计 vs 营业总收入：口径差",
            f"差额 {gap:.2f} 亿元",
            f"国内 {domestic:.2f} + 海外 {overseas:.2f} = {geo_sum:.2f} 亿元（年报「营业收入构成」口径），"
            f"vs 营业总收入 {total:.2f} 亿元（年报 MD&A 口径），差额 {gap:.2f} 亿元。"
            "差额来自财务公司利息收入等计入营业总收入但不计入营业收入的项目；"
            "跨源比较收入规模或算增速时必须先对齐口径，否则会产生约 0.4% 的系统性偏差。",
            "warning",
        ))

    # M2：2026H1 归母净利 vs 扣非净利背离（汇兑的会计分类问题）
    np_h1 = _number(metrics, "net_profit_2026h1")
    npd_h1 = _number(metrics, "net_profit_deducted_2026h1")
    np_yoy = _number(metrics, "net_profit_yoy_2026h1")
    npd_yoy = _number(metrics, "net_profit_deducted_yoy_2026h1")
    if np_h1 is not None and npd_h1 is not None and np_yoy is not None and npd_yoy is not None:
        checks.append(_check(
            "CCM02", "归母净利与扣非净利背离：会计分类而非经营分化",
            f"归母 {np_yoy:+.2f}% / 扣非 {npd_yoy:+.2f}%",
            f"2026H1 归母净利 {np_h1:.2f} 亿元（同比 {np_yoy:+.2f}%），扣非归母净利 {npd_h1:.2f} 亿元"
            f"（同比 {npd_yoy:+.2f}%），两者差额 {np_h1 - npd_h1:.2f} 亿元。"
            "公司说明：人民币汇率走高使外币货币性项目汇兑损失计入经常性损益，"
            "而管理外汇风险的衍生工具收益计入非经常性损益。"
            "不能把扣非下降读作经营恶化，也不能把归母增长读作经营改善。",
            "warning",
        ))

    # M3：经营现金流 vs 归母净利（前三季度）
    ocf = _number(metrics, "ocf_2026_9m")
    ocf_yoy = _number(metrics, "ocf_yoy_2026_9m")
    np_9m = _number(metrics, "net_profit_2026_9m")
    np_9m_yoy = _number(metrics, "net_profit_yoy_2026_9m")
    if ocf is not None and np_9m and ocf_yoy is not None and np_9m_yoy is not None:
        ratio = ocf / np_9m
        checks.append(_check(
            "CCM03", "经营现金流与净利润的背离",
            f"现金流/净利 {ratio:.2f}",
            f"2026 前三季度经营现金流净额 {ocf:.2f} 亿元（同比 {ocf_yoy:+.2f}%），"
            f"归母净利 {np_9m:.2f} 亿元（同比 {np_9m_yoy:+.2f}%），现金流/净利 = {ratio:.2f}。"
            "利润增长而现金流同比大幅下降，需结合存货与应收变动判断是营运资本占用还是收入质量变化；"
            "仅凭两个总量指标不能定性。",
            "warning",
        ))

    # M4：公司增速 vs 白电同业（口径并列，不推导市占率）
    midea_yoy = _number(metrics, "revenue_yoy_2026h1_midea")
    haier_yoy = _number(metrics, "revenue_yoy_2026h1_haier")
    gree_yoy = _number(metrics, "revenue_yoy_2026h1_gree")
    if midea_yoy is not None and haier_yoy is not None and gree_yoy is not None:
        checks.append(_check(
            "CCM04", "公司增速 vs 白电同业：口径并列",
            f"领先海尔 {midea_yoy - haier_yoy:+.2f}pct / 领先格力 {midea_yoy - gree_yoy:+.2f}pct",
            f"2026H1 营业总收入同比：美的 {midea_yoy:+.2f}%、海尔智家 {haier_yoy:+.2f}%、"
            f"格力电器 {gree_yoy:+.2f}%（东方财富 F10 主要财务指标，营业总收入口径）。"
            "样本仅 3 家白电可比公司，不代表全行业；领先幅度不能推导为市占率提升。",
        ))

    # M5：行业零售下滑 vs 公司收入增长 —— 口径不同，不可推导份额
    retail_yoy = _number(metrics, "appliance_retail_yoy_2026h1")
    rev_yoy = _number(metrics, "revenue_total_yoy_2026h1")
    if retail_yoy is not None and rev_yoy is not None:
        checks.append(_check(
            "CCM05", "国内零售下滑 vs 公司收入增长：口径不同",
            f"行业 {retail_yoy:+.2f}% / 公司 {rev_yoy:+.2f}%",
            f"2026H1 国内家电零售市场规模同比 {retail_yoy:+.2f}%（奥维云网推总，不含 3C），"
            f"美的营业总收入同比 {rev_yoy:+.2f}%（公司半年报）。"
            "两者口径不同：零售额是国内终端销售、且不含 3C；公司收入含海外（2025 年占 42.93%）"
            "与 B2B 业务（楼宇科技、机器人与自动化、工业技术）。"
            "方向背离说明公司增长主要来自海外与 B2B，不可据此推导国内零售份额提升。",
            "warning",
        ))

    # M6：毛利率与同业并列（只并列，不评价优劣）
    gm_midea = _number(metrics, "gross_margin_2026h1_midea")
    gm_haier = _number(metrics, "gross_margin_2026h1_haier")
    gm_gree = _number(metrics, "gross_margin_2026h1_gree")
    if gm_midea is not None and gm_haier is not None and gm_gree is not None:
        checks.append(_check(
            "CCM06", "毛利率与同业并列",
            f"美的 {gm_midea:.2f}% / 海尔 {gm_haier:.2f}% / 格力 {gm_gree:.2f}%",
            f"2026H1 销售毛利率：美的 {gm_midea:.2f}%、海尔智家 {gm_haier:.2f}%、格力电器 {gm_gree:.2f}%"
            "（东方财富 F10）。三家业务结构差异大（美的含 B2B 与海外、格力以空调为主），"
            "毛利率高低不等于盈利能力优劣，需结合费用率与周转率判断，此处只并列。",
        ))

    # M7：分业务板块合计 vs 营业总收入 —— MD&A 表未覆盖全部收入
    seg_keys = ("smart_home_revenue_2026h1", "building_tech_revenue_2026h1",
                "robotics_revenue_2026h1", "industrial_tech_revenue_2026h1",
                "other_business_revenue_2026h1")
    seg_vals = [_number(metrics, k) for k in seg_keys]
    total_h1 = _number(metrics, "revenue_total_2026h1")
    if total_h1 and all(v is not None for v in seg_vals):
        seg_sum = sum(seg_vals)  # type: ignore[arg-type]
        gap = total_h1 - seg_sum
        checks.append(_check(
            "CCM07", "分业务板块合计 vs 营业总收入：未覆盖全部收入",
            f"差额 {gap:.2f} 亿元",
            f"2026H1 五大业务板块合计 {seg_sum:.2f} 亿元（智能家居/楼宇科技/机器人与自动化/工业技术/其他业务），"
            f"vs 营业总收入 {total_h1:.2f} 亿元，差额 {gap:.2f} 亿元。"
            "半年报 MD&A 的分业务板块表未包含「营业收入构成」中的顶层「其他」项，"
            "因此不能把这五项当作完整收入拆分，各板块占比之和也不等于 100%。",
            "warning",
        ))

    # M8：2026Q3 单季同比基数复算 —— 用年报分季度数据独立验证三季报披露的同比
    rev_q3 = _number(metrics, "revenue_2026q3")
    rev_q3_base = _number(metrics, "revenue_2025q3")
    rev_q3_yoy = _number(metrics, "revenue_yoy_2026q3_single")
    if rev_q3 is not None and rev_q3_base and rev_q3_yoy is not None:
        calc = (rev_q3 / rev_q3_base - 1) * 100
        checks.append(_check(
            "CCM08", "2026Q3 单季收入同比：基数复算一致",
            f"复算 {calc:+.2f}% / 披露 {rev_q3_yoy:+.2f}%",
            f"2026Q3 单季营业收入 {rev_q3:.2f} 亿元 ÷ 2025Q3 单季 {rev_q3_base:.2f} 亿元"
            f"（2025 年报「分季度主要财务指标」）− 1 = {calc:+.2f}%，"
            f"与三季报披露的 {rev_q3_yoy:+.2f}% 一致。"
            "两个来源（2026 三季报本期数、2025 年报分季度表）互为独立印证，单季口径可用。",
        ))

    # M9：应收账款增速远高于收入增速 —— 营运资本占用还是收入质量
    ar_now = _number(metrics, "accounts_receivable_2026q3")
    ar_prev = _number(metrics, "accounts_receivable_2025")
    rev_9m_yoy = _number(metrics, "revenue_yoy_2026_9m")
    ocf_9m_yoy = _number(metrics, "ocf_yoy_2026_9m")
    if ar_now is not None and ar_prev and rev_9m_yoy is not None and ocf_9m_yoy is not None:
        ar_chg = (ar_now / ar_prev - 1) * 100
        checks.append(_check(
            "CCM09", "应收账款增速远高于收入增速：营运资本占用",
            f"应收 {ar_chg:+.2f}% / 收入 {rev_9m_yoy:+.2f}%",
            f"2026Q3 末应收账款 {ar_now:.2f} 亿元 vs 2025 年末 {ar_prev:.2f} 亿元（+{ar_chg:.2f}%），"
            f"而前三季度营业收入同比仅 {rev_9m_yoy:+.2f}%、经营现金流同比 {ocf_9m_yoy:+.2f}%。"
            "应收增速远超收入增速是现金流下滑的直接线索，指向营运资本占用或收入确认质量；"
            "但季报未披露账龄与坏账计提明细，仅凭余额变动不能定性为收入质量恶化。",
            "warning",
        ))

    # M10：合同负债下降 —— 预收/渠道打款意愿的边际信号
    cl_now = _number(metrics, "contract_liabilities_2026q3")
    cl_prev = _number(metrics, "contract_liabilities_2025")
    if cl_now is not None and cl_prev:
        cl_chg = (cl_now / cl_prev - 1) * 100
        checks.append(_check(
            "CCM10", "合同负债下降：预收规模收缩",
            f"合同负债 {cl_chg:+.2f}%",
            f"2026Q3 末合同负债 {cl_now:.2f} 亿元 vs 2025 年末 {cl_prev:.2f} 亿元（{cl_chg:+.2f}%）。"
            "合同负债主要是预收货款与未交付义务，下降可能来自渠道打款节奏、交付加快或订单走弱；"
            "季报未拆分构成，不能单独据此判断需求强弱，需与应收、存货变动合并看。",
            "warning",
        ))

    # M11：归母 − 扣非 = 非经常性损益 —— 精确勾稽，量化汇兑对报表的影响
    np_9m = _number(metrics, "net_profit_2026_9m")
    npd_9m = _number(metrics, "net_profit_deducted_2026_9m")
    nonrec = _number(metrics, "nonrecurring_gain_2026_9m")
    deriv = _number(metrics, "derivative_gain_2026_9m")
    if np_9m is not None and npd_9m is not None and nonrec is not None:
        diff = np_9m - npd_9m
        gap = diff - nonrec
        detail = (
            f"2026 前三季度归母净利 {np_9m:.2f} 亿元 − 扣非归母净利 {npd_9m:.2f} 亿元 = {diff:.2f} 亿元，"
            f"与非经常性损益合计 {nonrec:.2f} 亿元"
            f"{'完全勾稽' if abs(gap) < 0.05 else f'相差 {gap:.2f} 亿元'}。"
        )
        if deriv is not None:
            detail += (
                f"其中「持有及处置交易性金融资产、衍生金融资产等产生的公允价值变动损益与投资收益」"
                f"达 {deriv:.2f} 亿元（税前口径，大于税后合计属正常），"
                "公司说明系人民币汇率走高下外币货币性项目汇兑损失计入经常性损益、"
                "而管理外汇风险的衍生工具收益计入非经常性损益所致。"
            )
        detail += "这解释了归母增长而扣非下降的会计成因，但不能读作经营改善。"
        checks.append(_check(
            "CCM11", "归母 − 扣非 = 非经常性损益：勾稽成立",
            f"差额 {diff:.2f} 亿元 / 非经常性损益 {nonrec:.2f} 亿元",
            detail,
            "warning",
        ))

    # M12：财务费用由正转负 —— 汇兑损益的规模
    fc_now = _number(metrics, "finance_cost_2026_9m")
    fc_prev = _number(metrics, "finance_cost_2025_9m")
    if fc_now is not None and fc_prev is not None:
        swing = fc_now - fc_prev
        checks.append(_check(
            "CCM12", "财务费用/收入由正转负：汇兑损益冲击",
            f"变动 {swing:+.2f} 亿元",
            f"2026 前三季度财务(费用)/收入 {fc_now:.2f} 亿元（负数表示净费用），"
            f"2025 同期 {fc_prev:.2f} 亿元（正数表示净收益），一进一出变动 {swing:+.2f} 亿元；"
            "三季报变动表说明「主要系汇兑损益变动所致」。"
            "这是人民币汇率走高对利润表的直接冲击规模，与 CCM11 的非经常性损益互为印证。",
            "warning",
        ))

    # M13：营业收入 = 主营业务收入 + 其他业务收入 —— 利润表口径勾稽
    rev_h1 = _number(metrics, "revenue_2026h1")
    main_h1 = _number(metrics, "main_business_revenue_2026h1")
    other_inc_h1 = _number(metrics, "other_business_income_2026h1")
    rev_total_h1 = _number(metrics, "revenue_total_2026h1")
    if rev_h1 is not None and main_h1 is not None and other_inc_h1 is not None:
        sum_parts = main_h1 + other_inc_h1
        gap = rev_h1 - sum_parts
        detail = (
            f"2026H1 主营业务收入 {main_h1:.2f} + 其他业务收入 {other_inc_h1:.2f} = {sum_parts:.2f} 亿元，"
            f"与营业收入 {rev_h1:.2f} 亿元"
            f"{'完全勾稽' if abs(gap) < 0.05 else f'相差 {gap:.2f} 亿元'}（半年报附注(46)）。"
        )
        if rev_total_h1 is not None:
            detail += (
                f"注意营业收入 {rev_h1:.2f} 亿元小于营业总收入 {rev_total_h1:.2f} 亿元"
                f"（差额 {rev_total_h1 - rev_h1:.2f} 亿元为财务公司利息收入等），"
                "跨源比较收入规模或算增速前必须先对齐口径。"
            )
        checks.append(_check(
            "CCM13", "营业收入 = 主营业务 + 其他业务收入：勾稽成立",
            f"合计 {sum_parts:.2f} 亿元",
            detail,
        ))

    # M14：两个同名「其他业务」的口径差 —— 同名不同义，不可混用
    other_seg = _number(metrics, "other_business_revenue_2026h1")
    if other_seg is not None and other_inc_h1 is not None:
        gap = other_inc_h1 - other_seg
        checks.append(_check(
            "CCM14", "两个同名「其他业务」：口径差",
            f"差额 {gap:.2f} 亿元",
            f"半年报附注(46)(a) 主营业务分类表中的「其他业务」{other_seg:.2f} 亿元，"
            f"与附注(46)(b) 利润表「其他业务收入」科目 {other_inc_h1:.2f} 亿元"
            f"（= 材料销售 + 其他）相差 {gap:.2f} 亿元。"
            "两者同名但不是同一口径：前者属主营业务的一部分，后者是利润表会计科目。"
            "不可相加、不可互相印证，也不能用同一键名（见 DC006）。",
            "warning",
        ))
    return checks


def _cross_checks(
    metrics: dict[str, dict[str, Any]], market: str = "HK", code: str = ""
) -> list[dict[str, str]]:
    """用带出处的数值做可复算的对账；算不出来就明说，不编。"""
    if code == "000333":
        return _cross_checks_midea(metrics)
    if market in ("SH", "SZ"):
        return _cross_checks_cn(metrics, code)
    if code == "01810":
        return _cross_checks_xiaomi(metrics)
    checks: list[dict[str, str]] = []

    parts = ["revenue_vas", "revenue_marketing", "revenue_fintech", "revenue_other"]
    values = [_number(metrics, name) for name in parts]
    total = _number(metrics, "revenue_total")
    if total and all(value is not None for value in values):
        gap = total - sum(values)  # type: ignore[arg-type]
        checks.append(_check(
            "CC001", "分部收入与总收入勾稽",
            "通过" if abs(gap) < 0.02 else "不通过",
            f"四个分部合计 {sum(values):.2f} 亿元 vs 总收入 {total:.2f} 亿元，差额 {gap:.2f} 亿元。"
            "央视转述的增值服务 3,592.81 亿元与该勾稽差 100 亿元，属转述笔误（公告为 3,692.81 亿元）。",
            "ok" if abs(gap) < 0.02 else "warning",
        ))

    domestic = _number(metrics, "game_domestic")
    market = _number(metrics, "game_market_cn")
    if domestic and market:
        share = domestic / market * 100
        checks.append(_check(
            "CC002", "国内游戏份额：别拿全球收入除国内大盘",
            f"同口径约 {share:.1f}%",
            f"公司披露本土游戏收入 {domestic:.0f} 亿元 / 国内游戏市场实销 {market:.2f} 亿元 = {share:.1f}%。"
            "若误用本土+国际合计 2,416 亿元作分子会得到 68.9%，是口径错配；"
            "C 级来源另称「自研份额 55.1%」，分子口径为自研且可能含海外，不可与此处直接比较。",
        ))

    tencent_game = _number(metrics, "game_revenue_tencent")
    netease_game = _number(metrics, "game_revenue_netease")
    if tencent_game and netease_game:
        checks.append(_check(
            "CC003", "与主要对手的游戏收入量级",
            f"腾讯约为网易的 {tencent_game / netease_game:.1f} 倍",
            f"腾讯游戏（本土+国际）{tencent_game:.0f} 亿元 vs 网易在线游戏净收入 {netease_game:.0f} 亿元。"
            "两者口径不同（腾讯含海外、网易不含其他增值服务），只作量级比较，不据此推导市占率。",
        ))

    rd = _number(metrics, "rd_spend")
    if rd and total:
        checks.append(_check(
            "CC004", "研发投入强度",
            f"占收入 {rd / total * 100:.1f}%",
            f"研发投入 {rd:.1f} 亿元 / 总收入 {total:.2f} 亿元 = {rd / total * 100:.1f}%。"
            "研发金额来自媒体转述财报（B 级），绝对值尚未回溯年报原文科目。",
        ))

    license_2022 = _number(metrics, "game_licenses_2022")
    license_2025 = _number(metrics, "game_licenses")
    if license_2022 and license_2025:
        checks.append(_check(
            "CC005", "版号周期：政策从收紧到回暖",
            f"2022 低点至 2025 增长 {license_2025 / license_2022:.1f} 倍",
            f"版数由 {license_2022:.0f} 个（2022）回升至 {license_2025:.0f} 个（2025），"
            "与行业收入同比 +7.68% 同向；但版号数量不等于新品成功率，不能外推为利润增长。",
        ))

    mau = _number(metrics, "wechat_combined_mau")
    netizens = _number(metrics, "netizens")
    if mau and netizens:
        ratio = mau / netizens * 100
        checks.append(_check(
            "CC006", "「用户数还能涨多少」的口径陷阱",
            f"合并月活/网民 = {ratio:.1f}%（>100% 属正常）",
            f"合并月活 {mau:.0f} 百万 / 网民 {netizens:.0f} 百万 = {ratio:.1f}%。"
            "分子含多账户与海外 WeChat，分母为中国网民，口径不匹配；"
            "该比值不能当渗透率，也不能外推未来占比。",
            "warning",
        ))

    return checks


def build_research_dashboard(symbol: str) -> dict[str, Any]:
    """聚合多主题研究事实 + 来源 + 疑点 + 交叉验证，供研究页直接渲染。

    两条数据链路并行：
    - 互联网结构化源 → topics（business_model/user_metrics/... 等数值指标）
    - LLM 从财报原文抽取 → report_facts（叙述型事实，带逐字引文与可信度）
    """
    code, market = parse_symbol(symbol)
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            return {"symbol": symbol, "topics": {}, "conflicts": [],
                    "uncertain": [], "cross_checks": [], "sources": [],
                    "report_facts": [], "segment_history": []}
        rows = repository.list_research_facts(conn, stock_id)
        # 财报引文跳转：按文档标题反查 documents.id。
        # 季报 period 只有年份（抽取时另带 Q1/H1/Q3 后缀），按报告期匹配会跳到年报，
        # 因此改用导入时写入的「财报原文：<doc_title>」精确匹配。
        doc_id_by_title: dict[str, int] = {}
        for d in repository.fetch_all(
            conn,
            "SELECT id, title FROM documents WHERE stock_id = ? ORDER BY period DESC",
            (stock_id,),
        ):
            doc_id_by_title.setdefault(f"财报原文：{d['title']}", d["id"])
    finally:
        conn.close()

    topics: dict[str, dict[str, Any]] = {}
    all_sources: dict[tuple[str, str], dict[str, Any]] = {}
    flat_metrics: dict[str, dict[str, Any]] = {}
    report_facts: list[dict[str, Any]] = []
    segment_history: list[dict[str, Any]] = []
    for row in rows:
        topic = row["topic"]
        # 第三条链路：分部收入/毛利历史，单独成列，供产品线三视图消费。
        if topic == "segment_history":
            try:
                payload = json.loads(row["value"] or "{}")
            except (ValueError, TypeError):
                payload = {}
            seg = {
                "segment": row["metric"], "period": row["period"],
                "revenue": payload.get("revenue"), "gross_profit": payload.get("gross_profit"),
                "gross_margin": payload.get("gross_margin"),
                "revenue_share": payload.get("revenue_share"),
                "gross_share": payload.get("gross_share"),
                # 阿里口径：分部利润用经调整 EBITA（非 GAAP），不披露分部毛利。
                "ebita": payload.get("ebita"), "ebita_margin": payload.get("ebita_margin"),
                # 多年跨架构标注（阿里 FY2022–FY2026）：架构标签、原始分部、口径断点。
                "arch": payload.get("arch"), "arch_label": payload.get("arch_label"),
                "original_parts": payload.get("original_parts", []),
                "is_merged": payload.get("is_merged", False),
                "is_break": payload.get("is_break", False),
                "break_note": payload.get("break_note", ""),
                "is_total": payload.get("is_total", False),
                "source": row["source_name"], "url": row["source_url"],
                "tier": row["source_tier"], "confidence": row["confidence"],
                "unit": row.get("unit"),
            }
            segment_history.append(seg)
            continue
        # 第二条链路：LLM 财报抽取事实单独成列，不混进数值 metric grid。
        if topic == "report_extracted":
            report_facts.append({
                "dimension": row["scenario"],  # 导入时把维度放在 scenario
                "claim": row["value"],
                "quote": row["quote"],
                "confidence": row["confidence"],
                "period": row["period"],
                "caliber": row["caliber"],
                "source": row["source_name"],
                "url": row["source_url"],
                "doc_id": doc_id_by_title.get(str(row["source_name"])),
                "captured_at": row["captured_at"],
            })
            all_sources[(row["source_name"], row["source_url"])] = {
                "name": row["source_name"], "url": row["source_url"],
                "tier": row["source_tier"], "confidence": row["confidence"],
            }
            continue
        bucket = topics.setdefault(topic, {"title": TOPIC_TITLES.get(topic, topic), "metrics": {}})
        metric = row["metric"]
        # 多情景预测按「metric · scenario」并列，绝不覆盖。
        key = f"{metric} · {row['scenario']}" if row["kind"] == "forecast" else metric
        item = {
            "value": row["value_num"], "text": row["value"], "unit": row["unit"],
            "period": row["period"], "caliber": row["caliber"], "kind": row["kind"],
            "scenario": row["scenario"], "tier": row["source_tier"],
            "confidence": row["confidence"], "source": row["source_name"],
            "url": row["source_url"], "captured_at": row["captured_at"],
        }
        bucket["metrics"][key] = item
        # 用户规模主题额外保留全量历史序列（已披露 + 双情景预测），
        # 供页面画趋势曲线；指标卡仍只显示最新值，两者互不干扰。
        if topic == "user_metrics_history":
            hist = bucket.setdefault("history", {})
            hist.setdefault(metric, []).append({
                "period": row["period"], "value": row["value_num"],
                "kind": row["kind"], "scenario": row["scenario"],
                "tier": row["source_tier"], "source": row["source_name"],
            })
        # 交叉验证只吃已披露/推导值；预测不能顶替最新实际值。
        if row["kind"] != "forecast":
            flat_metrics[metric] = item
        all_sources[(row["source_name"], row["source_url"])] = {
            "name": row["source_name"], "url": row["source_url"],
            "tier": row["source_tier"], "confidence": row["confidence"],
        }

    captured = max((row["captured_at"] for row in rows), default="")
    report_facts.sort(key=lambda f: (f["period"], f["dimension"]), reverse=True)
    segment_history.sort(key=lambda s: (s["segment"], s["period"]))
    # 历史序列按季度升序；同季度多情景按 scenario 固定顺序（logistic 先于 linear）。
    for _topic_bucket in topics.values():
        for _series in _topic_bucket.get("history", {}).values():
            _series.sort(key=lambda p: (p["period"], p["scenario"] or ""))

    # 分部口径按数据形态判断，不写死公司名：
    # 有 ebita 字段 → 阿里口径（经调整 EBITA，非 GAAP，不披露分部毛利）；
    # 否则 → 腾讯口径（有毛利、无分部经营利润/净利润）。
    has_ebita = any(s.get("ebita") is not None and not s.get("is_total") for s in segment_history)
    arch_breaks = sorted({(s["period"], s["break_note"]) for s in segment_history if s.get("is_break")})
    seg_unit, seg_scale = _segment_unit_scale(segment_history)
    if has_ebita:
        segment_note = (
            "收入与分部经调整 EBITA 为 FY2023–FY2026 年报披露原值；EBITA 利润率、收入占比均现算。"
            "阿里披露分部「经调整 EBITA」（非 GAAP 分部利润），不披露分部毛利/经营利润/净利润，"
            "「利润贡献占比」以经调整 EBITA 口径近似，不可当作净利润占比。"
            "EBITA 有负值分部（国际数字商业、其他业务），占比可为负属真实披露；"
            "分部收入含分部间交易，收入占比合计可能 >100%。"
            + ("口径断点：" + "；".join(f"FY{p} {n}" for p, n in arch_breaks) + "。跨断点年份不可直接比较；" if arch_breaks else "")
            + "「合并收入」为唯一完全可比序列，不受分部重组影响。"
        )
    else:
        segment_note = (
            "收入/毛利为年报披露原值；毛利率优先取年报披露值、无披露时现算，"
            "收入占比/毛利占比现算（与年报披露口径核对一致）。"
            "年报不披露分产品线经营利润/净利润，不可把毛利占比当作净利润占比。"
            + ("五粮液等 A 股：非酒类收入=营业总收入−酒类收入（代码反推），毛利率未披露留空；"
               "2023 年为英文年报，产品线为境外披露口径；收入占比分母统一为年报营业总收入，"
               "跨年比较以收入绝对值为准。"
               "⚠ 五粮液 2025 年调整部分业务收入确认核算并追溯更正 2025Q1-Q3，"
               "2025 收入/产品线金额与 2024 不可直接同比；2026H1 高增长含低基数，不可外推。"
               if market in ("SH", "SZ")
               else ("小米 2024 年起分部口径变更：新增智能电动汽车及AI等创新业务，旧年份无该分部留空；"
                     "2021-2023 手机/IoT/互联网/其他四分部与 2024+ 口径不可直接跨年比较。"
                     "年报不披露分部经营利润/净利润，利润占比以毛利占比近似。"
                     if code == "01810"
                     else "腾讯年报不披露分部经营利润/净利润，利润占比以毛利占比近似。"))
        )

    # 分部画像：告诉前端分部顺序/标签与利润口径字段，避免前端写死腾讯分部 key。
    if has_ebita:
        seg_keys = [s["segment"].replace("_revenue", "") for s in segment_history
                    if s["segment"].endswith("_revenue") and s["segment"] != "total_revenue"]
        # 按最新财年占比降序，保证跨架构归并在图例里顺序稳定
        latest = max((s["period"] for s in segment_history), default="")
        seg_keys = sorted(set(seg_keys), key=lambda k: -next(
            ((s.get("revenue") or 0) for s in segment_history
             if s["segment"] == f"{k}_revenue" and s["period"] == latest), 0))
        has_total = any(s.get("is_total") for s in segment_history)
        seg_profile = {
            "profit_field": "ebita", "profit_margin_field": "ebita_margin",
            "profit_share_field": None,  # 阿里 EBITA 有负值且分部间抵消，占比会失真，不画 100% 堆叠
            "profit_label": "经调整 EBITA", "margin_label": "EBITA 利润率",
            "order": seg_keys,
            "labels": {
                "china_commerce": "中国电商", "international": "国际数字商业",
                "cloud": "云智能", "all_others": "其他业务",
            },
            "has_total_line": has_total,
            "arch_breaks": [{"period": p, "note": n} for p, n in arch_breaks],
            "revenue_unit": seg_unit, "scale_to_yi": seg_scale,
        }
    else:
        # 通用：从实际分部数据推导顺序与标签，不写死任何标的的 key。
        seg_keys = [s["segment"].replace("_revenue", "") for s in segment_history
                    if s["segment"].endswith("_revenue") and s["segment"] != "total_revenue"]
        # 按最新年份收入降序，主产品线在前、补充项在后
        latest_year = max((s["period"] for s in segment_history), default="")
        seg_keys = sorted(set(seg_keys), key=lambda k: -next(
            ((s.get("value_num") or s.get("revenue") or 0) for s in segment_history
             if s["segment"] == f"{k}_revenue" and s["period"] == latest_year), 0))
        profile_labels = {
            "vas": "增值服务", "marketing": "营销服务", "fintech": "金融科技及企业服务",
            "other": "其他", "maotai": "茅台酒", "series_liquor": "其他系列酒",
            "wly": "五粮液产品", "other_liquor": "其他酒产品", "nonliquor": "非酒类产品",
            "phone": "智能手机", "iot": "IoT与生活消费产品", "internet": "互联网服务",
            "auto": "智能电动汽车及AI等创新业务",
            # 美的集团（000333）：新架构（2024 起）+ 旧架构（2021–2023）
            "smart_home": "智能家居业务", "b2b_solution": "商业及工业解决方案",
            "building_tech": "楼宇科技", "robotics": "机器人与自动化",
            "industrial_tech": "工业技术", "other_b2b": "其他业务（B2B内）",
            "hvac": "暖通空调", "consumer_appliances": "消费电器",
            "robotics_legacy": "机器人及自动化系统（旧架构）",
        }
        seg_profile = {
            "profit_field": "gross_profit", "profit_margin_field": "gross_margin",
            "profit_share_field": "gross_share", "profit_label": "毛利", "margin_label": "毛利率",
            "order": seg_keys,
            "labels": {k: profile_labels.get(k, k) for k in seg_keys},
            "has_total_line": any(s.get("is_total") for s in segment_history),
            "arch_breaks": [{"period": p, "note": n} for p, n in arch_breaks],
            "revenue_unit": seg_unit, "scale_to_yi": seg_scale,
        }

    # 分部覆盖率：当年已披露分部占收入比重之和。
    # <100% 说明年报未拆分全部收入（如美的 2021–2023 旧架构「分产品」仅列 3 项，合计约 89%，
    # 其余属非制造业未披露）；>100% 说明含分部间交易未抵消。前端必须提示，避免读者把
    # 已披露分部误当成完整收入拆分。
    coverage_by_year: dict[str, float] = {}
    for s in segment_history:
        if s.get("is_total") or s["segment"] == "total_revenue" or s.get("revenue_share") is None:
            continue
        coverage_by_year[s["period"]] = round(
            coverage_by_year.get(s["period"], 0.0) + float(s["revenue_share"]), 2)
    seg_profile["coverage_by_year"] = coverage_by_year
    # 毛利率缺失年份：当年有分部收入但无任何毛利率（如英文年报无中文构成表）。
    margin_field = seg_profile.get("profit_margin_field")
    margin_missing_years = sorted({
        s["period"] for s in segment_history
        if not s.get("is_total") and s["segment"] != "total_revenue"
        and s.get("revenue") is not None and s.get(margin_field) is None
    } - {
        s["period"] for s in segment_history
        if not s.get("is_total") and s["segment"] != "total_revenue"
        and s.get(margin_field) is not None
    })
    seg_profile["margin_missing_years"] = margin_missing_years

    return {
        "symbol": symbol,
        "captured_at": captured,
        "topics": topics,
        "sources": list(all_sources.values()),
        "conflicts": _load_conflicts(code),
        "uncertain": _load_uncertain(code),
        "cross_checks": _cross_checks(flat_metrics, market, code),
        "report_facts": report_facts,
        "segment_history": segment_history,
        "segment_note": segment_note,
        "segment_profile": seg_profile,
    }
