"""单独补档历史报告期的财报 PDF/TXT。

用法：
    python scripts/backfill_report_year.py 00700.HK 2022
    python scripts/backfill_report_year.py 00700.HK 2021 2022 --doc-types annual_report

默认只补年报；需要其他类型用 --doc-types 指定（逗号分隔）。
下载走正常归档服务：先提取文本并校验通过才落盘入库。
"""

from __future__ import annotations

import argparse

from fundamental.services.archive import archive_documents


def main() -> None:
    parser = argparse.ArgumentParser(description="补档指定年份的财报原文")
    parser.add_argument("symbol", help="股票代码，如 00700.HK")
    parser.add_argument("years", nargs="+", help="报告期年份，如 2022")
    parser.add_argument(
        "--doc-types",
        default="annual_report",
        help="报告类型，逗号分隔；默认 annual_report",
    )
    parser.add_argument("--start", default=None, help="公告发布起始日期 YYYY-MM-DD")
    parser.add_argument("--end", default=None, help="公告发布截止日期 YYYY-MM-DD")
    args = parser.parse_args()

    doc_types = [item.strip() for item in args.doc_types.split(",") if item.strip()]
    stats = archive_documents(
        args.symbol,
        years=set(args.years),
        doc_types=doc_types,
        start=args.start,
        end=args.end,
        per_type=10,
    )
    print(f"{args.symbol} {','.join(args.years)} 补档结果: {stats}")


if __name__ == "__main__":
    main()
