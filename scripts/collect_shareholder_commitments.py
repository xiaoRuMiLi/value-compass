"""从归档财报 PDF 抽取「分红计划 / 回购注销 / 股东回报承诺」原文，入库 research_facts。

用法：
    .venv/Scripts/python.exe scripts/collect_shareholder_commitments.py --symbol 000858.SZ
    .venv/Scripts/python.exe scripts/collect_shareholder_commitments.py --all

设计约束：
- topic=shareholder_commitment，与 report_extracted 分离，互不覆盖。
- 只抽财报原文段落（PDF），不改写、不推算；每条带 source_url / period / quote。
- 幂等：UNIQUE(stock_id, topic, metric, period, source_url, scenario) 由 repository 处理；
  每次采集先清该标的该 topic 旧行再写，口径变化后可干净重跑。
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import fitz

from fundamental.models import ResearchConfidence, ResearchFact, ResearchFactKind, ResearchSourceTier
from fundamental.services.commitment_extract import extract_commitments
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_TOPIC = "shareholder_commitment"


def _metric_id(kind: str, metric: str, quote: str, period: str) -> str:
    digest = hashlib.sha1(f"{period}|{quote}".encode("utf-8")).hexdigest()[:10]
    return f"{kind}_{metric}_{digest}"


def _read_pdf(path: str) -> str:
    doc = fitz.open(path)
    try:
        return "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()


def collect(symbol: str) -> int:
    code, market = parse_symbol(symbol)
    conn = db.connect()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"股票 {symbol} 不在库中，请先 fetch_data")
        docs = conn.execute(
            "select doc_type, period, title, source_url, local_path, status "
            "from documents where stock_id=? and local_path is not null order by period desc",
            (stock_id,),
        ).fetchall()
        # 快照型：先清旧，重跑不残留
        removed = repository.delete_research_facts_by_topic(conn, stock_id, _TOPIC)
        if removed:
            print(f"  清理旧承诺事实 {removed} 条")
        total = 0
        for d in docs:
            path = d["local_path"]
            if not path or not Path(path).exists():
                continue
            try:
                text = _read_pdf(path)
            except Exception as exc:  # 单份 PDF 失败不阻断其它
                print(f"  跳过 {d['period']} {d['doc_type']}：{type(exc).__name__}")
                continue
            facts = extract_commitments(text)
            period = str(d["period"] or "")
            source_url = d["source_url"] or f"local://archive/{code}/{period}/{d['doc_type']}"
            for f in facts:
                row = ResearchFact(
                    stock_id=stock_id,
                    topic=_TOPIC,
                    metric=_metric_id(f["kind"], f["metric"], f["quote"], period),
                    value=f["metric"],
                    value_num=None,
                    unit="",
                    period=period,
                    caliber="PDF 原文抽取；仅规范化空白，未改写数字或语义。kind 区分未来承诺与已实施历史。",
                    kind=ResearchFactKind.OBSERVED,
                    scenario=f["kind"],  # commitment / observed 作为唯一键一部分
                    source_name=f"财报原文：{d['title']}",
                    source_url=source_url,
                    source_tier=ResearchSourceTier.A,
                    confidence=ResearchConfidence.HIGH,
                    captured_at=__import__("datetime").datetime.now().isoformat(timespec="seconds"),
                    quote=f["quote"],
                )
                repository.save_research_fact(conn, row)
                total += 1
            if facts:
                print(f"  {period} {d['doc_type']}：抽出 {len(facts)} 条")
        conn.commit()
        print(f"{symbol} 完成：{total} 条承诺/政策原文入 {_TOPIC}")
        return total
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", help="单个股票代码，如 000858.SZ")
    ap.add_argument("--all", action="store_true", help="处理库中所有股票")
    args = ap.parse_args()
    conn = db.connect()
    try:
        symbols = [f"{r['code']}.{r['market']}" for r in conn.execute("select code,market from stocks")]
    finally:
        conn.close()
    targets = [args.symbol] if args.symbol else symbols if args.all else []
    if not targets:
        raise SystemExit("请指定 --symbol 或 --all")
    for s in targets:
        collect(s)


if __name__ == "__main__":
    main()
