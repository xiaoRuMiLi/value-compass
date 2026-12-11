"""采集并解析巨潮回购公告，落 buyback_records。

用法：python scripts/collect_buybacks.py 000333.SZ [--keyword 回购] [--max 40]

数据流：cninfo 公告搜索 → 下载 PDF → buyback_extract 解析 → 入库。
每条记录都带 source_url 与 source_quote（原文引文），金额缺失一律 NULL 不写 0。

口径提醒：进展公告披露的是「累计」口径，同一方案（按方案董事会日期归并）
的多份进展公告不能相加，服务层只取该方案最新一份的累计值。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pymupdf

from fundamental.providers.announcement.cninfo import CninfoAnnouncementProvider
from fundamental.services.buyback_extract import parse_buyback_text
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_COLUMNS = [
    "stock_id", "announce_date", "action_type", "shares", "amount", "avg_price",
    "cancelled_shares", "cancelled_amount", "progress", "source_url", "source_quote",
    "as_of_date", "announce_no", "plan_board_date",
]


def _pdf_text(url: str, cache_dir: Path) -> str | None:
    """下载 PDF 并抽文本。缓存到本地避免重复下载。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    name = url.rsplit("/", 1)[-1]
    path = cache_dir / name
    if not path.exists():
        import urllib.request

        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                if resp.status != 200:
                    return None
                path.write_bytes(resp.read())
        except Exception:
            return None
    try:
        doc = pymupdf.open(path)
    except Exception:
        return None
    try:
        return "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()


def collect(
    symbol: str,
    keyword: str = "回购",
    max_docs: int = 40,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, object]:
    code, market = parse_symbol(symbol)
    provider = CninfoAnnouncementProvider()
    # cninfo 接口 pageSize 硬上限 30，且 size>30 会让 pageNum 失效
    # （实测 size=100 时 page=2 仍返回第一页内容），所以必须用 size=30 逐页翻。
    announcements = []
    page_no = 1
    while len(announcements) < max_docs:
        page = provider.search_announcements(
            symbol, keyword=keyword, start=start, end=end, page=page_no, size=30
        )
        if not page.items:
            break
        announcements.extend(page.items)
        if page_no * 30 >= page.total:
            break
        page_no += 1
    cache_dir = Path("scratch/buyback") / code

    conn = db.connect()
    stats: dict[str, object] = {
        "found": len(announcements), "parsed": 0, "written": 0, "skipped": [],
    }
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"{symbol} 未入库，请先跑 scripts/fetch_data.py {symbol}")
        rows: list[tuple] = []
        for ann in announcements:
            url = ann.pdf_url or ann.source_url
            if not url:
                stats["skipped"].append(f"{ann.publish_date} 无 URL")
                continue
            text = _pdf_text(url, cache_dir)
            if not text:
                stats["skipped"].append(f"{ann.publish_date} PDF 读取失败")
                continue
            ex = parse_buyback_text(text)
            if ex.total_amount is None and ex.total_shares is None:
                # 既无累计金额也无累计股数：多半是方案公告或结果公告的变体，
                # 不入库以免用空值占位（缺数不写 0）。
                stats["skipped"].append(f"{ann.publish_date} 无累计金额/股数")
                continue
            stats["parsed"] += 1
            action_type = "buyback_cancel" if ex.final_use == "cancellation" else "buyback"
            # 注销股数/金额只用公告明确披露的「剩余回购股份数量」等字段。
            # 用途为注销但没写具体注销股数时留 None——回退到累计股数会高估注销规模
            # （部分注销方案里累计回购 ≠ 实际注销）。
            cancelled_shares = ex.cancelled_shares if ex.final_use == "cancellation" else None
            cancelled_amount = ex.total_amount if ex.final_use == "cancellation" else None
            quote = json.dumps(ex.quotes, ensure_ascii=False)
            rows.append((
                stock_id, ann.publish_date, action_type,
                ex.total_shares, ex.total_amount, ex.avg_price,
                cancelled_shares, cancelled_amount,
                # progress 只存用途（cancellation/incentive/None）。
                # 早期版本在用途判不出时退化成公告编号，会让「用途」维度混入编号噪音。
                ex.final_use,
                url, quote,
                ex.as_of_date, ex.announce_no, ex.plan_board_date,
            ))
        col_sql = ", ".join(_COLUMNS)
        placeholder_sql = ", ".join("?" for _ in _COLUMNS)
        conn.executemany(
            f"INSERT OR REPLACE INTO buyback_records ({col_sql}) VALUES ({placeholder_sql})",
            rows,
        )
        # 记录「已跑过巨潮回购公告核查」，即使 found=0 也要落标记。
        # 服务层据此把无回购年份记 0 并参与合计；否则「确实没回购」会被误判成
        # 「没采数据」而让分红+回购合计整列变成不明（见 shareholder_research.buyback_checked）。
        from datetime import datetime
        conn.execute(
            "INSERT OR REPLACE INTO sync_state "
            "(provider, capability, stock_id, data_type, last_synced_at, status) "
            "VALUES (?,?,?,?,?,?)",
            ("cninfo", "buyback_check", stock_id, "buyback_records",
             datetime.now().isoformat(timespec="seconds"), "ok"),
        )
        conn.commit()
        stats["written"] = len(rows)
    finally:
        conn.close()
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="采集并解析巨潮回购公告")
    parser.add_argument("symbols", nargs="+")
    parser.add_argument("--keyword", default="回购")
    parser.add_argument("--max", type=int, default=40)
    parser.add_argument("--start", help="起始日期 YYYY-MM-DD")
    parser.add_argument("--end", help="结束日期 YYYY-MM-DD")
    args = parser.parse_args()
    for symbol in args.symbols:
        print(f"{symbol}: {collect(symbol, keyword=args.keyword, max_docs=args.max, start=args.start, end=args.end)}")


if __name__ == "__main__":
    main()
