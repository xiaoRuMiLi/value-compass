"""核查港股股权融资公告，落检索证据表 hk_raising_check。

用法：python scripts/collect_hk_raising_check.py 00700.HK

这里不做「找到金额就加总」：港股融资公告的标题口径与 A 股不同，
「認購」多为对外投资、「發行新股」多为股份奖励计划，都不是公司融资。
本脚本只记录关键词命中数与样例标题，供页面给出有依据的结论；
没有可量化融资额时明确写「未发现」，不补 0。
"""

from __future__ import annotations

import argparse
import json

from fundamental.providers.announcement.hkex import HkexAnnouncementProvider
from fundamental.storage import db, repository
from fundamental.utils.symbols import parse_symbol

# 融资类关键词（前三）+ 易混淆关键词（后二，用于说明为何不算融资）。
KEYWORDS = ("配售", "供股", "招股章程", "全球發售", "認購", "發行新股")
_FINANCING_KEYWORDS = {"配售", "供股", "招股章程", "全球發售"}


def collect(symbol: str, start: str = "2004-01-01", end: str | None = None) -> dict:
    code, market = parse_symbol(symbol)
    if market.value != "HK":
        raise SystemExit(f"{symbol} 不是港股，港交所融资公告核查只适用于港股。")
    end = end or __import__("datetime").date.today().isoformat()
    provider = HkexAnnouncementProvider()
    conn = db.init_db()
    try:
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            raise SystemExit(f"{symbol} 未入库，请先跑 scripts/fetch_data.py {symbol}")
        results = {}
        for keyword in KEYWORDS:
            page = provider.search_announcements(
                symbol, keyword=keyword, start=start, end=end, size=2000
            )
            samples = [
                {"date": a.publish_date, "title": a.title}
                for a in page.items[:3]
            ]
            conn.execute(
                "INSERT OR REPLACE INTO hk_raising_check "
                "(stock_id, keyword, announcement_count, sample_titles) VALUES (?, ?, ?, ?)",
                (stock_id, keyword, page.total, json.dumps(samples, ensure_ascii=False)),
            )
            results[keyword] = {"count": page.total, "financing": keyword in _FINANCING_KEYWORDS}
        conn.commit()
        return results
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="核查港股股权融资公告")
    parser.add_argument("symbols", nargs="+")
    parser.add_argument("--start", default="2004-01-01")
    parser.add_argument("--end")
    args = parser.parse_args()
    for symbol in args.symbols:
        print(f"{symbol}: {json.dumps(collect(symbol, args.start, args.end), ensure_ascii=False)}")


if __name__ == "__main__":
    main()
