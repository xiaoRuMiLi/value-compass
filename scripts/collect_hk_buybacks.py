"""采集港交所「翌日披露报表」并解析回购金额，落 buyback_records。

用法：python scripts/collect_hk_buybacks.py 00700.HK [--start 2018-01-01] [--end 2026-12-31]

数据流：hkex 公告搜索（繁体关键词）→ 下载 PDF（本地缓存）→ hk_buyback_extract 解析 → 入库。

口径要点：
- 港股逐日披露，每份报表的「合共」是该交易日回购，跨报表应按交易日相加；
  但同一交易日可能被更正公告覆盖，必须按 trade_date 去重并保留最新呈交日那份。
- 无第二章節的报表（当日只有期权行权等）跳过，不入库占位。
- 旧版表单不披露「拟注销」，cancelled_shares 留 None，不拿累计股数冒充。
- 金额带币种落库（港股为 HKD），避免与人民币回购金额混存。

关键词必须用繁体：港交所标题是「翌日披露報表」，简体「翌日披露报表」检索返回 0 条。
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from datetime import date
from pathlib import Path

import pymupdf

from fundamental.providers.announcement.hkex import HkexAnnouncementProvider
from fundamental.services.hk_buyback_extract import parse_hk_buyback_text
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

_COLUMNS = [
    "stock_id", "announce_date", "action_type", "shares", "amount", "avg_price",
    "cancelled_shares", "cancelled_amount", "progress", "source_url", "source_quote",
    "as_of_date", "announce_no", "plan_board_date", "currency",
]

# 港交所标题为繁体，简体关键词检索不到（实测简体返回 0 条）。
_KEYWORD = "翌日披露報表"


def _pdf_text(url: str, cache_dir: Path) -> str | None:
    """下载 PDF 并抽文本。本地缓存避免重复下载（同一 URL 内容不变）。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / url.rsplit("/", 1)[-1]
    if not path.exists():
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                if resp.status != 200:
                    return None
                path.write_bytes(resp.read())
        except Exception:
            return None
        # 礼貌抓取：港交所是公开披露平台，不做高频压测。
        time.sleep(0.15)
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
    start: str | None = None,
    end: str | None = None,
    verbose: bool = True,
) -> dict[str, object]:
    code, market = parse_symbol(symbol)
    if market.value != "HK":
        raise SystemExit(f"{symbol} 不是港股，港交所翌日披露报表只适用于港股。")

    provider = HkexAnnouncementProvider()
    start = start or "2004-01-01"
    end = end or date.today().isoformat()
    cache_dir = Path("scratch/hk_buyback") / code

    # 按年检索：rowRange 有上限，跨年一次拉会截断早期报表。
    announcements = []
    seen_urls: set[str] = set()
    # 每年检索覆盖统计：区分「有报表但 II 部无回购」与「根本没检索到」。
    year_stats: dict[int, dict[str, int]] = {}
    for year in range(int(start[:4]), int(end[:4]) + 1):
        # 即使该年检索到 0 份，也要记一条覆盖记录：这是「已核查无披露」，
        # 不能和「压根没采过」混为一谈。
        year_stats[year] = {
            "announcements": 0, "with_buyback": 0, "empty_reports": 0,
            "no_chapter2": 0, "parse_failed": 0,
        }
        y_start = max(start, f"{year}-01-01")
        y_end = min(end, f"{year}-12-31")
        page = provider.search_announcements(
            symbol, keyword=_KEYWORD, start=y_start, end=y_end, size=2000
        )
        for ann in page.items:
            url = ann.pdf_url or ann.source_url
            if url and url not in seen_urls:
                seen_urls.add(url)
                announcements.append(ann)
        if verbose:
            print(f"  {year}: 累计 {len(announcements)} 份公告")

    # init_db 会按 SCHEMA_VERSION 补建 hk_buyback_coverage 表（connect 不会迁移）。
    conn = db.init_db()
    stats: dict[str, object] = {
        "found": len(announcements), "no_chapter2": 0, "parsed": 0,
        "deduped": 0, "written": 0, "skipped": [],
    }
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"{symbol} 未入库，请先跑 scripts/fetch_data.py {symbol}")

        # 按交易日去重：同一交易日若有更正公告，保留呈交日最新的那份。
        by_trade_date: dict[str, tuple] = {}
        for ann in announcements:
            stat_year = int((ann.publish_date or start)[:4])
            ys = year_stats.setdefault(stat_year, {
                "announcements": 0, "with_buyback": 0, "empty_reports": 0,
                "no_chapter2": 0, "parse_failed": 0,
            })
            ys["announcements"] += 1
            url = ann.pdf_url or ann.source_url
            if not url:
                stats["skipped"].append(f"{ann.publish_date} 无 URL")
                ys["parse_failed"] += 1
                continue
            text = _pdf_text(url, cache_dir)
            if not text:
                stats["skipped"].append(f"{ann.publish_date} PDF 读取失败")
                ys["parse_failed"] += 1
                continue
            ex = parse_hk_buyback_text(text)
            if not ex.has_chapter2:
                # 当日无回购（只有期权行权等股本变动），不算失败。
                stats["no_chapter2"] += 1
                ys["no_chapter2"] += 1
                continue
            if ex.total_shares is None and ex.total_amount is None:
                # II 部存在但「合共」为空：已核查，当年该日无回购。不是解析失败。
                ys["empty_reports"] += 1
                continue
            stats["parsed"] += 1
            ys["with_buyback"] += 1

            # 拟注销金额：只有「拟注销股数 == 回购股数」时才能确认全部金额用于注销；
            # 部分注销无法拆分金额，留 None 不按比例估算。
            cancelled_amount = None
            if ex.cancelled_shares is not None and ex.total_shares and ex.cancelled_shares > 0:
                if abs(ex.cancelled_shares - ex.total_shares) < 1:
                    cancelled_amount = ex.total_amount
            progress = "cancellation" if (ex.cancelled_shares or 0) > 0 else None
            action_type = "buyback_cancel" if progress == "cancellation" else "buyback"

            row = (
                stock_id, ex.submit_date or ann.publish_date, action_type,
                ex.total_shares, ex.total_amount, ex.avg_price,
                ex.cancelled_shares, cancelled_amount, progress,
                url, json.dumps(ex.quotes, ensure_ascii=False),
                ex.trade_date or ex.submit_date or ann.publish_date,
                None, ex.plan_board_date, ex.currency or "HKD",
            )
            key = ex.trade_date or ex.submit_date or ann.publish_date
            prev = by_trade_date.get(key)
            if prev is not None:
                stats["deduped"] += 1
                # 保留呈交日更晚的那份（更正公告）。
                if (row[1] or "") >= (prev[1] or ""):
                    by_trade_date[key] = row
            else:
                by_trade_date[key] = row

        rows = list(by_trade_date.values())
        col_sql = ", ".join(_COLUMNS)
        placeholder_sql = ", ".join("?" for _ in _COLUMNS)
        conn.executemany(
            f"INSERT OR REPLACE INTO buyback_records ({col_sql}) VALUES ({placeholder_sql})",
            rows,
        )
        conn.commit()
        stats["written"] = len(rows)
        coverage_rows = [
            (stock_id, year, v["announcements"], v["with_buyback"], v["empty_reports"],
             v["no_chapter2"], v["parse_failed"])
            for year, v in sorted(year_stats.items())
        ]
        conn.executemany(
            "INSERT OR REPLACE INTO hk_buyback_coverage "
            "(stock_id, year, announcements, with_buyback, empty_reports, no_chapter2, parse_failed) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            coverage_rows,
        )
        conn.commit()
        stats["coverage_years"] = len(coverage_rows)
    finally:
        conn.close()
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="采集港交所翌日披露报表回购数据")
    parser.add_argument("symbols", nargs="+")
    parser.add_argument("--start", help="起始日期 YYYY-MM-DD")
    parser.add_argument("--end", help="结束日期 YYYY-MM-DD")
    args = parser.parse_args()
    for symbol in args.symbols:
        print(f"{symbol}:")
        print(f"  {collect(symbol, start=args.start, end=args.end)}")


if __name__ == "__main__":
    main()
