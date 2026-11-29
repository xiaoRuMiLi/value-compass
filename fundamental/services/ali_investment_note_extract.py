"""从阿里完整年报（annual_full）的公允价值层级表抽取投资资产细分。

背景：阿里的业绩公告（annual_report）没有财报附注，只有完整年报（annual_full，
由 scripts/backfill_ali_annual_full.py 归档）里附注 12「公允价值计量」给出了按
层级列示的投资构成，可按科目拆出上市公司股权证券、理财产品等，供投资资产构成
表作年报附注子项展示。

口径与映射（已按年报原文逐项核对）：
- 「上市公司股權證券」总计列 → FV_LISTED_EQUITY（上市企业投资/上市股权投资）。
- 「理財產品」总计列 → FV_WEALTH_OTHER（理财投资及其他）。
- 「權益法核算的投資」因主表已用「其他投资」单列，附注不再重复抽取。
- 财年 3 月止：年报 period=2026（截至 2026-03-31）对应库内 report_date=2025-12-31
  （东财把 3 月财年数据标在上一自然年末，已核对证券投资 4499.4 亿一致）。

只抽取、不写库、不下结论；每条带原文引文与来源文档，抽不到明确留空并给原因。
"""

from __future__ import annotations

import re
from typing import Any

from fundamental.utils.pdf import is_garbled_text

from .hk_financial_supplement import _load_report_texts
from .investment_note_extract import FIELD_LABELS

# 公允价值层级表标题
_TABLE_MARK = "按公允價值計量且持續重估的資產及負債的公允價值層級歸類"
# 期内日期段落（如「於2026年3月31日」）
_DATE_MARK = re.compile(r"於(20\d{2})年3月31日")

# 要抽取的科目 → 字段。科目名在表中可能被 PDF 换行/标注打断，用前缀匹配。
_ROW_TARGETS = (
    ("上市公司股權證券", "FV_LISTED_EQUITY"),
    ("理財產品", "FV_WEALTH_OTHER"),
)


def _clean_number(token: str) -> float | None:
    """「95,318(v)」「1,234」「－」→ 数值 / None；破折号表示零。"""
    if token in ("－", "—", "–", "-", "―", "—", "–"):
        return 0.0
    body = token.split("(")[0].split("（")[0].strip()
    if not re.match(r"^[\d,]+$", body):
        return None
    try:
        return float(body.replace(",", ""))
    except ValueError:
        return None


def _parse_section(seg: str, fiscal_year: int) -> list[dict[str, Any]]:
    """解析单个年度的层级表段，返回目标科目的抽取结果。

    表结构：科目名独占一行，其后依次是第1级/第2级/第3级/总计四个数值行；
    数值可能是「―」（零）或带脚注标注（如 95,318(v)）。取第 4 个数值（总计）。
    """
    lines = [ln.strip() for ln in seg.splitlines() if ln.strip()]
    out: list[dict[str, Any]] = []
    for idx, line in enumerate(lines):
        for prefix, field in _ROW_TARGETS:
            if not line.startswith(prefix):
                continue
            nums: list[float] = []
            for nxt in lines[idx + 1: idx + 8]:
                # 遇到下一个科目行（含中文括号注释且非纯数值）就停，防止串行
                if re.search(r"[\u4e00-\u9fff]", nxt):
                    break
                val = _clean_number(nxt)
                if val is not None:
                    nums.append(val)
                    if len(nums) == 4:
                        break
            if len(nums) < 4:
                continue
            total = nums[3]
            # 层级表总计 = 第1+2+3级；不符说明串行，丢弃
            if abs(sum(nums[:3]) - total) > 1:
                continue
            # 财年 FY 对应库内上一自然年末（东财标注口径）
            report_date = f"{fiscal_year - 1}-12-31"
            out.append({
                "field_code": field,
                "name": FIELD_LABELS[field],
                "report_date": report_date,
                "report_type": "FY",
                "value_million": total,
                "tiers": nums[:3],
                "quote": f"{line}：" + "/".join(
                    f"{n:,.0f}" for n in nums
                ) + f"（截至 {fiscal_year}-03-31，总计 {total:,.0f} 百万元）",
            })
            break
    return out


def extract_ali_investment_breakdown(symbol: str) -> dict[str, Any]:
    """从阿里完整年报附注抽取投资资产细分（上市股权、理财产品）。"""
    empty = {
        "available": False, "items": [], "note": "",
        "method": "完整年报附注12公允价值层级表总计列（人民币百万元）",
    }
    docs = _load_report_texts(symbol)
    fulls = [d for d in docs if str(d.get("doc_type") or "") == "annual_full"]
    if not fulls:
        return {**empty, "reason": "无可用完整年报（annual_full）"}

    fulls.sort(key=lambda d: str(d.get("period") or ""), reverse=True)
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for doc in fulls:
        raw = doc["text"]
        if is_garbled_text(raw):
            continue
        compact = re.sub(r"[ \t]+", "", raw)
        table_at = compact.find(_TABLE_MARK)
        if table_at < 0:
            continue
        # 表后取足够长度，覆盖两个年度段落
        table = compact[table_at: table_at + 3500]
        # 只保留层级表的日期段：其后须紧跟「第1級…第3級…總計」表头，
        # 排除后面第3级变动表复用的「於YYYY年3月31日」标记。
        marks = [
            m for m in _DATE_MARK.finditer(table)
            if re.match(r"於20\d{2}年3月31日\s*第1級\s*第2級\s*第3級\s*總計", table[m.start(): m.start() + 60])
        ]
        for i, mark in enumerate(marks):
            fiscal_year = int(mark.group(1))
            end = marks[i + 1].start() if i + 1 < len(marks) else len(table)
            seg = table[mark.start(): end]
            for item in _parse_section(seg, fiscal_year):
                key = (item["report_date"], item["field_code"])
                if key in seen:
                    continue
                seen.add(key)
                items.append({
                    **item,
                    "source": str(doc.get("title") or ""),
                    "source_path": str(doc.get("path") or ""),
                })

    if not items:
        return {**empty, "reason": "完整年报附注未找到公允价值层级表目标科目"}

    items.sort(key=lambda x: (x["report_date"], x["field_code"]), reverse=True)
    note = (
        "细分取自阿里完整年报附注12「公允价值计量」的层级表总计列，单位人民币百万元；"
        "财年3月止，库内报告期按上一自然年末（12-31）标注。"
        "上市公司股权证券=FV_LISTED_EQUITY，理财产品=FV_WEALTH_OTHER；"
        "权益法投资已由主表「其他投资」单列，此处不重复。"
        "仅年报披露，季报无对应附注。"
    )
    return {**empty, "available": True, "items": items, "note": note}
