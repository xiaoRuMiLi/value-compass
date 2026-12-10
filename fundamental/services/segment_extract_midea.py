"""从美的集团（000333.SZ）年报抽取分产品收入 / 成本 / 毛利率多年序列。

与 A 股白酒（segment_extract_cn.py）不同，美的年报披露的是两张表：

1. 「营业收入构成」：分行业 / 分产品 / 分地区 / 分销售模式，
   每行 5 列——当年金额、当年占营业收入比重、上年金额、上年占比、同比增减。
2. 「占公司营业收入或营业利润 10% 以上的行业、产品、地区、销售模式的情况」：
   每行 6 列——营业收入、营业成本、毛利率、收入同比、成本同比、毛利率同比。

口径断点（必须标注，禁止跨断点强行同比）：
- 2024 年报起分部架构由「暖通空调 / 消费电器 / 机器人及自动化系统」改为
  「智能家居业务 / 商业及工业解决方案（含楼宇科技、机器人与自动化、工业技术、其他业务）/ 其他」，
  2024 年报同时给出按新架构重述的 2023 年列。
- 2025 年报把 2024 年的「新能源与工业技术」重述为「工业技术」，
  89.08 亿元（8,908,362 千元）调出至「其他业务」；因此 2024 年报披露的
  工业技术 336.10 亿元与 2025 年报披露的 247.02 亿元口径不同，不是业务萎缩。
- 2021 年报为英文版，无中文「营业收入构成」表，2021 年数据取 2022 年报的上年列
  （仅收入与占比，无营业成本与毛利率）。

解析原则：
1. 只读 text，不读文件 / DB / 配置，不调 LLM。
2. 金额单位为千元（年报原值），不做换算；毛利率优先取年报披露值。
3. 毛利 = 收入 − 成本（代码算）；毛利占比分母 = 当年可得分部毛利合计，
   旧架构年份分母只覆盖「制造业」（年报分行业表未披露其他业务成本），须在口径说明写明。
4. 收入占比优先取年报披露的「占营业收入比重」，不用自算值覆盖。
"""

from __future__ import annotations

import re
from typing import Any

# 表内分区标记（出现即切换当前分区）
_SECTIONS = ("分行业", "分产品", "分地区", "分销售模式")

# 表头 / 噪声行：不参与标签累积
_HEADER_TOKENS = {
    "金额", "占营业收入比重", "同比增减", "营业收入", "营业成本", "毛利率",
    "营业收入比上年", "同期增减", "营业成本比上年", "毛利率比上年同", "期增减",
    "单位：千元", "单位：元",
}
_HEADER_RE = re.compile(r"^\d{4}\s*年$")
_NOISE_TOKENS = {
    "√ 适用 □ 不适用", "□ 适用 √ 不适用", "适用", "不适用",
}
# 表格结束标志
_STOP_PREFIXES = (
    "备注：", "公司主营业务数据统计口径", "（3）", "（4）", "（5）", "（6）",
)

_AMOUNT_RE = re.compile(r"^-?[\d,]+(?:\.\d+)?$")
_PERCENT_RE = re.compile(r"^-?[\d,]+(?:\.\d+)?%$")
_TOKEN_RE = re.compile(r"-?[\d,]+(?:\.\d+)?%?")

# 分部标签归一：顺序即优先级，先细分后汇总
_LABEL_KEYS: list[tuple[str, tuple[str, ...]]] = [
    ("smart_home", ("智能家居业务", "智能家居")),
    ("b2b_solution", ("商业及工业解决方案",)),
    ("building_tech", ("楼宇科技", "智能建筑科技")),
    ("robotics", ("机器人与自动化", "机器人及自动化系统", "机器人、自动化系统及其他制造业",
                  "机器人、自动化系统", "机器人自动化")),
    ("industrial_tech", ("新能源与工业技术", "工业技术")),
    ("hvac", ("暖通空调",)),
    ("consumer_appliances", ("消费电器",)),
    ("manufacturing", ("制造业",)),
    ("other_b2b", ("其他业务",)),
    ("other", ("其他",)),
]

# 汇总行（不参与叶子分部求和，避免重复计算）
_AGGREGATE_KEYS = {"b2b_solution", "total"}


def _clean_lines(text: str) -> list[str]:
    return [line.strip() for line in text.replace("\r\n", "\n").split("\n") if line.strip()]


def _number(value: str) -> float | None:
    value = value.strip().replace(",", "").rstrip("%")
    try:
        return float(value)
    except ValueError:
        return None


def _tokens(line: str) -> list[str]:
    return [m.group(0) for m in _TOKEN_RE.finditer(line)]


def _is_numeric_line(line: str) -> bool:
    """整行只由金额/百分比 token 构成（可含多个，空格分隔）。"""
    rest = _TOKEN_RE.sub("", line).strip()
    return bool(_tokens(line)) and not rest


def _match_key(label: str) -> str | None:
    compact = label.replace(" ", "").replace("其中：", "").replace("其中:", "")
    for key, needles in _LABEL_KEYS:
        if any(n.replace(" ", "") in compact for n in needles):
            return key
    return None


def _walk_table(lines: list[str], start: int, ncols: int, limit: int = 220) -> list[dict[str, Any]]:
    """从 start 起按「标签行 + 连续数字行」解析表格，返回分区记录。"""
    records: list[dict[str, Any]] = []
    section: str | None = None
    pending: list[str] = []
    idx = start
    end = min(len(lines), start + limit)
    while idx < end:
        line = lines[idx]
        if any(line.startswith(p) for p in _STOP_PREFIXES):
            break
        if line in _SECTIONS:
            section = line
            pending = []
            idx += 1
            continue
        if _is_numeric_line(line):
            buf = _tokens(line)
            j = idx + 1
            while j < end and len(buf) < ncols:
                if _is_numeric_line(lines[j]):
                    buf.extend(_tokens(lines[j]))
                    j += 1
                else:
                    break
            if pending and len(buf) >= ncols:
                label = "".join(pending).replace(" ", "")
                records.append({
                    # 分区标记之前的第一行（营业收入合计）归入「合计」区
                    "section": section or "合计",
                    "label": label,
                    "raw_label": pending[-1],
                    "nums": buf[:ncols],
                    "is_sub": label.startswith("其中：") or label.startswith("其中:"),
                })
                pending = []
            idx = j
            continue
        # 标签行：过滤表头、噪声、页码
        if (line in _HEADER_TOKENS or line in _NOISE_TOKENS
                or _HEADER_RE.match(line) or re.fullmatch(r"\d{1,3}", line)
                or re.match(r"^\d{4}\s*年年度报告", line)):
            idx += 1
            continue
        pending.append(line)
        if len(pending) > 4:
            pending = pending[-4:]
        idx += 1
    return records


def _find_anchor(lines: list[str], keywords: tuple[str, ...]) -> int | None:
    for i, line in enumerate(lines):
        if any(k in line for k in keywords):
            return i
    return None


def parse_annual_report(text: str, year: int) -> dict[str, Any]:
    """解析单份年报，返回当年与上年的分产品收入/占比，以及当年成本/毛利率。

    返回 {"year", "method", "mix": {key: {...}}, "cost": {key: {...}},
          "total_revenue", "total_revenue_prev", "industry": {key: {...}}}
    """
    lines = _clean_lines(text)
    mix_anchor = _find_anchor(lines, ("营业收入构成",))
    cost_anchor = _find_anchor(lines, ("占公司营业收入或营业利润10%", "占公司营业收入或营业利润 10%"))
    if mix_anchor is None:
        return {}

    mix_records = _walk_table(lines, mix_anchor + 1, 5)
    cost_records = _walk_table(lines, cost_anchor + 1, 6) if cost_anchor is not None else []

    def _mix(section: str) -> dict[str, dict[str, float | None]]:
        out: dict[str, dict[str, float | None]] = {}
        for rec in mix_records:
            if rec["section"] != section:
                continue
            key = _match_key(rec["label"])
            if key is None or key in out:
                continue
            nums = rec["nums"]
            out[key] = {
                "revenue": _number(nums[0]),
                "revenue_share": _number(nums[1]),
                "revenue_prev": _number(nums[2]),
                "revenue_share_prev": _number(nums[3]),
                "yoy": _number(nums[4]),
                "label": rec["label"],
            }
        return out

    def _cost(section: str) -> dict[str, dict[str, float | None]]:
        out: dict[str, dict[str, float | None]] = {}
        for rec in cost_records:
            if rec["section"] != section:
                continue
            key = _match_key(rec["label"])
            if key is None or key in out:
                continue
            nums = rec["nums"]
            revenue = _number(nums[0])
            cost = _number(nums[1])
            out[key] = {
                "revenue": revenue,
                "cost": cost,
                "gross_margin": _number(nums[2]),
                "revenue_yoy": _number(nums[3]),
                "cost_yoy": _number(nums[4]),
                "margin_delta": _number(nums[5]),
                "label": rec["label"],
            }
        return out

    product_mix = _mix("分产品")
    product_cost = _cost("分产品")
    industry_mix = _mix("分行业")
    industry_cost = _cost("分行业")

    # 营业收入合计：分行业之前的首行（标签「营业收入合计」）
    total_revenue = None
    total_revenue_prev = None
    for rec in mix_records:
        if "营业收入合计" in rec["label"] or rec["label"] == "合计":
            total_revenue = _number(rec["nums"][0])
            total_revenue_prev = _number(rec["nums"][2])
            break

    return {
        "year": year,
        "method": "annual_report_revenue_mix_and_10pct_detail",
        "mix": product_mix,
        "cost": product_cost,
        "industry_mix": industry_mix,
        "industry_cost": industry_cost,
        "total_revenue": total_revenue,
        "total_revenue_prev": total_revenue_prev,
    }


def _leaf_keys(mix: dict[str, dict[str, Any]]) -> list[str]:
    return [k for k in mix if k not in _AGGREGATE_KEYS]


def collect_all_midea(archive_root: Any, years: list[int]) -> dict[str, Any]:
    """逐年解析年报；某年无中文年报时（2021 英文版）回退到次年年报的上年列。"""
    from pathlib import Path

    root = Path(archive_root)
    parsed_by_year: dict[int, dict[str, Any]] = {}
    for year in years:
        folder = root / str(year)
        files = sorted(folder.glob("annual_report*.txt"))
        if not files:
            continue
        text = files[0].read_text(encoding="utf-8", errors="ignore")
        parsed = parse_annual_report(text, year)
        if parsed.get("mix"):
            parsed_by_year[year] = parsed

    merged: dict[int, dict[str, Any]] = {}
    for year in sorted(parsed_by_year):
        parsed = parsed_by_year[year]
        mix = parsed["mix"]
        cost = parsed["cost"]
        leaves = _leaf_keys(mix)
        # 架构判定：新架构含 smart_home；旧架构含 hvac
        arch = "new" if "smart_home" in mix else ("old" if "hvac" in mix else "unknown")
        segments: dict[str, dict[str, Any]] = {}
        for key in leaves:
            rec = mix[key]
            crec = cost.get(key) or {}
            revenue = rec["revenue"]
            # 成本只接受与收入同一份年报披露的值，避免跨报告混用口径
            cost_value = crec.get("cost") if crec.get("revenue") == revenue else None
            gross = (revenue - cost_value) if (revenue is not None and cost_value is not None) else None
            # 旧架构的「机器人、自动化系统及其他制造业」含其他制造业，与新架构「机器人与自动化」
            # 口径不同（2024 年报把 2023 年 372.58 亿重述为 310.53 亿），拆 key 避免跨口径连线。
            out_key = "robotics_legacy" if (key == "robotics" and arch == "old") else key
            segments[out_key] = {
                "revenue": revenue,
                "cost": cost_value,
                "gross_profit": gross,
                "gross_margin": crec.get("gross_margin") if cost_value is not None else None,
                "revenue_share": rec["revenue_share"],
                "label": rec["label"],
            }
        # 毛利占比分母：当年可得分部毛利合计（旧架构仅覆盖制造业）
        gross_total = sum(s["gross_profit"] for s in segments.values()
                          if s["gross_profit"] is not None) or None
        for seg in segments.values():
            seg["gross_share"] = (
                round(seg["gross_profit"] / gross_total * 100, 1)
                if (seg["gross_profit"] is not None and gross_total) else None
            )
        merged[year] = {
            "arch": arch,
            "segments": segments,
            "prev_mix": mix,
            "total_revenue": parsed["total_revenue"],
            "total_revenue_prev": parsed["total_revenue_prev"],
            "industry_mix": parsed["industry_mix"],
            "industry_cost": parsed["industry_cost"],
            "method": parsed["method"],
            "source_year": year,
        }

    # 回退：缺中文年报的年份（2021 英文版）取次年年报的上年列
    for year in years:
        if year in merged:
            continue
        nxt = merged.get(year + 1)
        if not nxt:
            continue
        prev_segments: dict[str, dict[str, Any]] = {}
        for key, rec in (nxt.get("prev_mix") or {}).items():
            if key in _AGGREGATE_KEYS:
                continue
            out_key = "robotics_legacy" if (key == "robotics" and nxt["arch"] == "old") else key
            prev_segments[out_key] = {
                "revenue": rec["revenue_prev"],
                "cost": None,
                "gross_profit": None,
                "gross_margin": None,
                "revenue_share": rec["revenue_share_prev"],
                "gross_share": None,
                "label": rec["label"],
            }
        if prev_segments:
            merged[year] = {
                "arch": nxt["arch"],
                "segments": prev_segments,
                "total_revenue": nxt["total_revenue_prev"],
                "total_revenue_prev": None,
                "industry_mix": {},
                "industry_cost": {},
                "method": "next_year_report_prior_column",
                "source_year": year + 1,
            }

    return {"years": merged}
