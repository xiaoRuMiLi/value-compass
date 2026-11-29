"""把阿里（3 月财年港股）的完整年报（财务年度报告）单独归档为 annual_full。

背景：披露易同期的「财务年度业绩公告」（results）与「财务年度报告」（完整年报，
含经审计财报附注）会按 (stock_id, doc_type, period) 去重，常规归档只留下前者。
但投资资产细分（公允价值层级表、权益法投资附注）只在完整年报里，业绩公告没有。
本脚本把完整年报以独立 doc_type=annual_full 落库，与业绩公告并存，互不覆盖。

用法：python scripts/backfill_ali_annual_full.py 09988.HK
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from fundamental.config import paths
from fundamental.providers.announcement.hkex import HkexAnnouncementProvider
from fundamental.storage import db, repository
from fundamental.utils.pdf import extract_pdf_text, is_source_text_usable
from fundamental.utils.symbols import parse_symbol

FULL_TYPE = "annual_full"


def main() -> None:
    parser = argparse.ArgumentParser(description="归档港股完整年报（annual_full）")
    parser.add_argument("symbols", nargs="+", help="股票代码，如 09988.HK")
    args = parser.parse_args()

    for symbol in args.symbols:
        code, market = parse_symbol(symbol)
        provider = HkexAnnouncementProvider()
        # 年报完整版标题形如「2026財務年度報告」，业绩公告含「業績」，必须排除。
        candidates = [
            d for d in provider.list_documents(symbol, "annual_report")
            if "報告" in d.title and "業績" not in d.title and d.period
        ]
        if not candidates:
            print(f"{symbol}: 未找到完整年报（财务年度报告）")
            continue

        conn = db.init_db()
        stock_id = repository.get_stock_id(conn, code, market)
        if stock_id is None:
            print(f"{symbol}: 库内无此股票")
            conn.close()
            continue

        saved = 0
        for doc in candidates:
            year = doc.period
            dest_dir = paths.documents_dir() / code / year
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / f"{FULL_TYPE}_{year}_report.pdf"
            txt = dest.with_suffix(".txt")
            if txt.exists() and txt.stat().st_size > 0:
                # 已有正文且库内已登记则跳过
                row = repository.fetch_one(
                    conn,
                    "SELECT id FROM documents WHERE stock_id=? AND doc_type=? AND period=?",
                    (stock_id, FULL_TYPE, year),
                )
                if row:
                    continue
            try:
                content = provider.client.get(doc.source_url).content
                # extract_pdf_text 接收路径而非字节：先写临时文件再抽取
                tmp = dest.with_name(dest.stem + ".tmp.pdf")
                tmp.write_bytes(content)
                text = extract_pdf_text(tmp)
                if not is_source_text_usable(text, doc.title):
                    tmp.unlink(missing_ok=True)
                    continue
                tmp.replace(dest)
                txt.write_text(text, encoding="utf-8")
                conn.execute(
                    "INSERT OR REPLACE INTO documents "
                    "(stock_id, doc_type, period, title, source_url, local_path, file_size, sha256, status) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (stock_id, FULL_TYPE, year, doc.title, doc.source_url, str(dest),
                     len(content), hashlib.sha256(content).hexdigest(), "downloaded"),
                )
                saved += 1
            except Exception as exc:  # noqa: BLE001
                print(f"{symbol} {year}: 下载失败 {exc}")
        conn.commit()
        conn.close()
        print(f"{symbol}: 归档完整年报 {saved} 份（共 {len(candidates)} 份候选）")


if __name__ == "__main__":
    main()
