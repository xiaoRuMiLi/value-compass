"""从归档财报原文用 LLM 抽取研究事实，落盘并导入 research_facts（第二条数据链路）。

用法：
    # 抽取并导入最近 3 份年报 + 最新年度全部季报（Q1/H1/Q3）
    .venv/Scripts/python.exe scripts/extract_report_research.py --symbol 00700.HK

    # 只用已缓存的抽取结果重新导入（不再调 LLM）
    .venv/Scripts/python.exe scripts/extract_report_research.py --symbol 00700.HK --from-cache

设计约束：
- 与 collect_research.py 的互联网采集分 topic=report_extracted 存储，互不覆盖。
- source_tier 固定 A（一手财报原文），confidence 用 LLM 分级（high/medium-high/medium），
  二者解耦：来源权威 ≠ 该条抽取确定。
- metric 用「维度 + 引文指纹」保证幂等；重跑覆盖同一条，不新增重复行。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from fundamental.models import ResearchConfidence, ResearchFact, ResearchFactKind, ResearchSourceTier
from fundamental.services.research_report_extract import extract_report_facts, load_cached
from fundamental.storage import db, repository
from fundamental.utils import paths
from fundamental.utils.symbols import parse_symbol

_CONF_MAP = {
    "high": ResearchConfidence.HIGH,
    "medium-high": ResearchConfidence.MEDIUM_HIGH,
    "medium": ResearchConfidence.MEDIUM,
}


def _metric_id(dimension: str, quote: str) -> str:
    digest = hashlib.sha1(quote.encode("utf-8")).hexdigest()[:8]
    return f"{dimension}_{digest}"


def import_extracted(symbol: str, payload: dict) -> int:
    if not payload.get("facts"):
        return 0
    code, market = parse_symbol(symbol)
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"股票 {symbol} 不在库中，请先运行 fetch_data")
        # 快照型数据：先清空旧事实再导入。口径收紧后，旧规则抽出的无关条目不会残留。
        removed = repository.delete_research_facts_by_topic(conn, stock_id, "report_extracted")
        if removed:
            print(f"已清理该标的旧抽取事实 {removed} 条")
        captured_at = payload["captured_at"]
        count = 0
        for fact in payload["facts"]:
            url = fact.get("source_url") or f"local://archive/{code}/{fact.get('doc_title', '')}"
            caliber = (
                f"LLM 从财报原文抽取；引文已逐字核验，claim 数字校验通过。"
                f"可信度 {fact['confidence']}：{fact.get('reason', '')}"
            )
            row = ResearchFact(
                stock_id=stock_id,
                topic="report_extracted",
                metric=_metric_id(fact["dimension"], fact["quote"]),
                value=fact["claim"],
                value_num=None,  # 叙述型事实，不是可比较数值，不进绘图
                unit="",
                period=fact["period"],
                caliber=caliber,
                kind=ResearchFactKind.OBSERVED,
                scenario=fact["dimension"],  # 用 scenario 承载维度， Unique 键的一部分
                source_name=f"财报原文：{fact.get('doc_title', '')}",
                source_url=url,
                source_tier=ResearchSourceTier.A,
                confidence=_CONF_MAP.get(fact["confidence"], ResearchConfidence.MEDIUM),
                captured_at=captured_at,
                quote=fact["quote"],
            )
            repository.save_research_fact(conn, row)
            count += 1
        conn.commit()
        return count
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="LLM 从财报原文抽取研究事实并入库")
    parser.add_argument("--symbol", default="00700.HK")
    parser.add_argument("--max-docs", type=int, default=3,
                        help="年报份数（默认 3）；最新年度季报 Q1/H1/Q3 固定全部纳入")
    parser.add_argument("--force", action="store_true", help="忽略缓存重新抽取")
    parser.add_argument("--from-cache", action="store_true", help="只用已缓存结果，不调 LLM")
    args = parser.parse_args()

    if args.from_cache:
        payload = load_cached(args.symbol)
        if not payload:
            raise SystemExit("无缓存结果，请先不带 --from-cache 运行一次")
    else:
        payload = extract_report_facts(args.symbol, max_docs=args.max_docs, force=args.force)
        out = paths.project_root() / "data" / "research" / args.symbol.split(".")[0] / "report_extracted.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"抽取完成：{len(payload.get('facts', []))} 条，已落盘 {out}")
        if not payload.get("available"):
            print("提示：", payload.get("note", "抽取未成功"))

    count = import_extracted(args.symbol, payload)
    print(f"已导入 research_facts：{args.symbol} / report_extracted 共 {count} 条")


if __name__ == "__main__":
    main()
