"""从阿里 FY2023–FY2026 四份年报解析 FY2022–FY2026 全部分部收入 / 经调整 EBITA。

为什么要做血缘归并（关键口径说明）：
- 阿里财年截至 3 月 31 日，库内 period 用财年结束年份（FY2026 → "2026"）。
- 这 5 年阿里改过三次分部架构：
    1) FY2022–FY2023「旧架构」：中国商业 / 国际商业 / 云业务 / 本地生活 / 菜鸟 /
       数字媒体及娱乐 / 创新业务及其他；
    2) FY2023–FY2025「过渡架构」：淘天 / 国际数字商业 / 云智能 / 菜鸟 / 本地生活 /
       大文娱 / 所有其他（2023 年 6 月从"中国商业"改名淘天并重组）；
    3) FY2025–FY2026「新架构」：中国电商集团 / 国际数字商业 / 云智能 / 所有其他
       （2025 年 6 月淘天+饿了么+飞猪合并为中国电商集团，菜鸟/高德/大文娱并入所有其他）。
- 三套架构**不可直接比较**（例：中国商业 FY2023 582,731 → 淘天 FY2023 413,206，
  差额是盒马/高鑫等被移入"所有其他"，不是业务萎缩）。

本模块的诚实做法：
1. 金额一律取该年年报公告的**披露原值**，不改写、不重述、不插值；
2. 只做「业务血缘归并」：把旧分部归到 4 个业务群（中国电商/国际/云/其他），
   每个数据点记录 `original_parts`（原始分部名+金额）与 `arch` 架构标签；
3. 同一财年若两份年报都披露，**优先取较新年报的重述列**（与最新架构更接近）；
4. 额外输出 `total_revenue`（合并收入）——这是唯一完全可比、不受重组影响的线；
5. 前端在架构切换年份画断点标注，禁止把跨架构变化解读为业务增长。

表格版式（annual_report 公告 txt）：
- 收入表锚点：「所示期間內我們按分部劃分的收入明細如下表」，表头两年；
  每个分部锚点行后跟数字（人民币上年、人民币当年、美元、%同比）。
  FY2023 版式在人民币数之间夹「%佔收入比例」行，`_two_year_values` 会自动跳过非纯数字行。
- EBITA 表锚点：「所示期間內我們按分部劃分的經調整EBITA 明細」。
  FY2023 年报无汇总 EBITA 表（正文叙述中有分部 EBITA，本模块不强行拼凑）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# 4 个业务群（新架构口径），用于跨架构血缘归并
GROUPS = ("china_commerce", "international", "cloud", "all_others")
GROUP_LABELS = {
    "china_commerce": "中国电商",
    "international": "国际数字商业",
    "cloud": "云智能",
    "all_others": "其他业务",
}

# 每份年报的解析配置，按 doc_period 升序（旧→新）。较新的快照覆盖较旧的同一财年。
_SNAPSHOTS: list[dict[str, Any]] = [
    {
        "doc_period": "2023",
        "arch": "legacy",
        "arch_label": "旧架构（中国商业/国际商业/云业务）",
        "revenue": {
            "china_commerce": ["中國商業合計"],
            "international": ["國際商業合計"],
            "cloud": ["雲業務"],
            # 这四个旧分部合并为「其他业务群」，属现算归并，非公司披露原值
            "all_others": ["本地生活服務", "菜鳥", "數字媒體及娛樂", "創新業務及其他"],
        },
        "ebita": {},
        "total_revenue": "總計",
        "total_ebita": None,
    },
    {
        "doc_period": "2024",
        "arch": "transitional",
        "arch_label": "过渡架构（淘天/菜鸟/本地生活/大文娱）",
        "revenue": {
            "china_commerce": ["淘天集團合計"],
            "international": ["阿里國際數字商業集團合計"],
            "cloud": ["雲智能集團"],
            "all_others": ["菜鳥集團", "本地生活集團", "大文娛集團", "所有其他"],
        },
        "ebita": {
            "china_commerce": ["淘天集團"],
            "international": ["阿里國際數字商業集團"],
            "cloud": ["雲智能集團"],
            "all_others": ["菜鳥集團", "本地生活集團", "大文娛集團", "所有其他"],
        },
        "total_revenue": "合併收入",
        "total_ebita": "合併經調整EBITA",
    },
    {
        "doc_period": "2025",
        "arch": "transitional",
        "arch_label": "过渡架构（淘天/菜鸟/本地生活/大文娱）",
        "revenue": {
            "china_commerce": ["淘天集團合計"],
            "international": ["阿里國際數字商業集團合計"],
            "cloud": ["雲智能集團"],
            "all_others": ["菜鳥集團", "本地生活集團", "大文娛集團", "所有其他"],
        },
        "ebita": {
            "china_commerce": ["淘天集團"],
            "international": ["阿里國際數字商業集團"],
            "cloud": ["雲智能集團"],
            "all_others": ["菜鳥集團", "本地生活集團", "大文娛集團", "所有其他"],
        },
        "total_revenue": "合併收入",
        "total_ebita": "合併經調整EBITA",
    },
    {
        "doc_period": "2026",
        "arch": "current",
        "arch_label": "新架构（中国电商集团/国际数字商业/云智能/所有其他）",
        "revenue": {
            "china_commerce": ["阿里巴巴中國電商集團合計"],
            "international": ["阿里國際數字商業集團合計"],
            "cloud": ["雲智能集團"],
            "all_others": ["所有其他"],
        },
        "ebita": {
            "china_commerce": ["阿里巴巴中國電商集團"],
            "international": ["阿里國際數字商業集團"],
            "cloud": ["雲智能集團"],
            "all_others": ["所有其他"],
        },
        "total_revenue": "合併收入",
        "total_ebita": "合併經調整EBITA",
    },
]

# 架构切换点：这些财年起披露口径与上一财年不同（前端画断点）
ARCH_BREAKS = {"2023": "2023 年 6 月：中国商业→淘天，盒马/高鑫等移出至「所有其他」",
               "2025": "2025 年 6 月：淘天+饿了么+飞猪→中国电商集团，菜鸟/高德/大文娱并入「所有其他」"}


def _clean_lines(text: str) -> list[str]:
    return [line.strip() for line in text.replace("\r\n", "\n").split("\n") if line.strip()]


def _number(token: str) -> float | None:
    token = token.strip().replace(",", "")
    if token.startswith("(") and token.endswith(")"):
        token = "-" + token[1:-1]
    if not re.fullmatch(r"-?\d+(\.\d+)?", token):
        return None
    try:
        return float(token)
    except ValueError:
        return None


def _two_year_values(lines: list[str], anchor_idx: int, before: int | None = None) -> tuple[float | None, float | None]:
    """从锚点行往后取前两个纯数字（人民币上年、人民币当年）。

    跳过「%佔收入比例」「美元」「%同比」等非纯数字 token。FY2023 版式的人民币-百分比
    交错列也由此自动兼容。
    """
    nums: list[float] = []
    end = before if before is not None else min(anchor_idx + 12, len(lines))
    for j in range(anchor_idx + 1, min(end, len(lines))):
        value = _number(lines[j])
        if value is not None:
            nums.append(value)
            if len(nums) == 2:
                break
    return (nums[0] if len(nums) > 0 else None, nums[1] if len(nums) > 1 else None)


def _find_table(lines: list[str], header: str) -> int | None:
    """定位**全年**表锚点：header 后 1~3 行内须有「止年度」，排除「止三個月」季度表。"""
    for i, line in enumerate(lines):
        if header not in line:
            continue
        window = lines[i + 1:i + 4]
        if any("止年度" in w for w in window) and any(re.fullmatch(r"20\d{2}", w) for w in window):
            return i
    return None


def _table_years(lines: list[str], start: int) -> tuple[str, str] | None:
    years = [l for l in lines[start + 1:start + 5] if re.fullmatch(r"20\d{2}", l)]
    if len(years) < 2:
        return None
    return years[0], years[1]


def _find_anchor(lines: list[str], prefix: str, after: int, before: int) -> int | None:
    for i in range(after, before):
        if lines[i].startswith(prefix):
            return i
    return None


def _parse_snapshot(lines: list[str], cfg: dict[str, Any]) -> dict[str, Any] | None:
    """解析单份年报，返回 {year: {group: {'value':..., 'ebita':..., 'parts':[...]}}}。"""
    rev_start = _find_table(lines, "所示期間內我們按分部劃分的收入明細如下表")
    if rev_start is None:
        return None
    years = _table_years(lines, rev_start)
    if years is None:
        return None
    prev_year, curr_year = years

    ebita_start = _find_table(lines, "所示期間內我們按分部劃分的經調整EBITA 明細")
    # 收入表尾：EBITA 表之前（若存在），否则往后扫 130 行。
    # 精确截断到「合併收入」行（含该行，供合计取值）——它是分部表的最后一行；
    # FY2024 的「分部收入合計」是分部加总（未抵消），不能当合并收入，故跳过。
    rev_end = ebita_start if (ebita_start is not None and ebita_start > rev_start) else min(rev_start + 130, len(lines))
    total_anchor_idx: int | None = None
    for i in range(rev_start, rev_end):
        if lines[i].startswith("合併收入"):
            total_anchor_idx = i
            rev_end = i
            break
        if lines[i].startswith("總計"):  # FY2023 版式用「總計」作合并收入
            total_anchor_idx = i
            rev_end = i
            break

    result: dict[str, dict[str, Any]] = {prev_year: {}, curr_year: {}}

    # 收入：每个业务群可能由多个旧分部归并
    for group in GROUPS:
        anchors = cfg["revenue"].get(group, [])
        parts_prev: list[dict[str, Any]] = []
        parts_curr: list[dict[str, Any]] = []
        for anchor in anchors:
            idx = _find_anchor(lines, anchor, rev_start + 1, rev_end)
            if idx is None:
                continue
            prev, curr = _two_year_values(lines, idx, before=rev_end)
            if prev is not None:
                parts_prev.append({"name": anchor, "value": prev})
            if curr is not None:
                parts_curr.append({"name": anchor, "value": curr})
        for year, parts in ((prev_year, parts_prev), (curr_year, parts_curr)):
            if not parts:
                continue
            result[year][group] = {
                "value": round(sum(p["value"] for p in parts), 3),
                "parts": parts,
                # 单一分部=披露原值；多分部归并=现算，必须标注
                "is_merged": len(parts) > 1,
            }

    # 合并收入（完全可比）；total_anchor_idx 在截断循环里已定位
    total_rev = (None, None)
    if total_anchor_idx is not None:
        total_rev = _two_year_values(lines, total_anchor_idx, before=min(total_anchor_idx + 8, len(lines)))

    # EBITA（FY2023 年报无汇总表）
    if ebita_start is not None:
        ebita_end = min(ebita_start + 90, len(lines))
        # 优先用「合併經調整EBITA」（已抵消），找不到才退到「分部經調整EBITA 合計」
        total_ebita_idx: int | None = None
        for i in range(ebita_start, ebita_end):
            if lines[i].startswith("合併經調整EBITA"):
                total_ebita_idx = i
                ebita_end = i
                break
        if total_ebita_idx is None:
            for i in range(ebita_start, ebita_end):
                if lines[i].startswith("分部經調整EBITA 合計"):
                    total_ebita_idx = i
                    ebita_end = i
                    break
        for group in GROUPS:
            anchors = cfg["ebita"].get(group, [])
            parts_prev, parts_curr = [], []
            for anchor in anchors:
                idx = _find_anchor(lines, anchor, ebita_start + 1, ebita_end)
                if idx is None:
                    continue
                prev, curr = _two_year_values(lines, idx, before=ebita_end)
                if prev is not None:
                    parts_prev.append({"name": anchor, "value": prev})
                if curr is not None:
                    parts_curr.append({"name": anchor, "value": curr})
            for year, parts in ((prev_year, parts_prev), (curr_year, parts_curr)):
                if not parts:
                    continue
                result[year].setdefault(group, {"value": None, "parts": [], "is_merged": False})
                result[year][group]["ebita"] = round(sum(p["value"] for p in parts), 3)
                result[year][group]["ebita_parts"] = parts

        total_ebita = (None, None)
        if total_ebita_idx is not None:
            total_ebita = _two_year_values(lines, total_ebita_idx, before=min(total_ebita_idx + 8, len(lines)))
    else:
        total_ebita = (None, None)

    result[prev_year]["__total_revenue__"] = total_rev[0]
    result[curr_year]["__total_revenue__"] = total_rev[1]
    result[prev_year]["__total_ebita__"] = total_ebita[0]
    result[curr_year]["__total_ebita__"] = total_ebita[1]
    return result


def parse_all(docs: dict[str, Path]) -> dict[str, Any]:
    """主入口。docs: {doc_period: txt_path}。返回多年序列 + 口径元数据。"""
    by_year: dict[str, dict[str, Any]] = {}
    sources: list[dict[str, Any]] = []
    for cfg in _SNAPSHOTS:  # 旧→新，较新快照覆盖较旧同一财年
        doc_period = cfg["doc_period"]
        txt = docs.get(doc_period)
        if txt is None or not Path(txt).is_file():
            continue
        lines = _clean_lines(Path(txt).read_text(encoding="utf-8", errors="ignore"))
        snap = _parse_snapshot(lines, cfg)
        if not snap:
            continue
        for year, groups in snap.items():
            totals = {
                "revenue": groups.get("__total_revenue__"),
                "ebita": groups.get("__total_ebita__"),
            }
            clean = {g: v for g, v in groups.items() if not g.startswith("__")}
            # 合并收入缺失的年份不强行入库（FY2022/FY2023 版式不同时可能为 None）
            by_year[year] = {
                "arch": cfg["arch"],
                "arch_label": cfg["arch_label"],
                "source_doc_period": doc_period,
                "groups": clean,
                "totals": totals,
            }
        sources.append({
            "period": doc_period, "arch": cfg["arch"], "arch_label": cfg["arch_label"],
            "text": f"阿里 FY{doc_period} 财年业绩公告分部报告（{cfg['arch_label']}）",
        })

    years = sorted(by_year)
    series: dict[str, list[dict[str, Any]]] = {f"{g}_revenue": [] for g in GROUPS}
    totals_series: list[dict[str, Any]] = []
    for year in years:
        info = by_year[year]
        total_rev = info["totals"]["revenue"]
        total_ebita = info["totals"]["ebita"]
        if total_rev is not None:
            totals_series.append({
                "period": year, "value": total_rev, "ebita": total_ebita,
                "arch": info["arch"], "arch_label": info["arch_label"],
                "is_break": year in ARCH_BREAKS, "break_note": ARCH_BREAKS.get(year, ""),
                "source_doc_period": info["source_doc_period"],
            })
        for group in GROUPS:
            g = info["groups"].get(group)
            if not g or g.get("value") is None:
                continue
            value = g["value"]
            ebita = g.get("ebita")
            series[f"{group}_revenue"].append({
                "period": year, "value": value, "unit": "百万元",
                "ebita": ebita,
                "ebita_margin": round(ebita / value * 100, 1) if (ebita is not None and value) else None,
                "revenue_share": round(value / total_rev * 100, 1) if total_rev else None,
                "arch": info["arch"], "arch_label": info["arch_label"],
                "original_parts": g.get("parts", []),
                "ebita_parts": g.get("ebita_parts", []),
                "is_merged": g.get("is_merged", False),
                "is_break": year in ARCH_BREAKS, "break_note": ARCH_BREAKS.get(year, ""),
                "source_doc_period": info["source_doc_period"],
            })

    return {
        "ok": bool(years),
        "years": years,
        "series": series,
        "total_revenue": totals_series,
        "segment_labels": GROUP_LABELS,
        "segment_order": list(GROUPS),
        "arch_breaks": ARCH_BREAKS,
        "sources": sources,
    }
