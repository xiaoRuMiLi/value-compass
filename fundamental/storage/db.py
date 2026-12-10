"""SQLite 连接与建库迁移。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fundamental.utils import paths

SCHEMA_VERSION = 18  # 17→18: hk_raising_check（港股融资额检索覆盖，区分「已核查未见」与「没查」）

_EXTRACTED_FINANCIAL_DDL = """
CREATE TABLE IF NOT EXISTS extracted_financial_items (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  field_code TEXT NOT NULL,
  report_date TEXT NOT NULL,
  report_type TEXT NOT NULL,
  value_cny REAL NOT NULL,
  original_value REAL NOT NULL,
  currency TEXT NOT NULL,
  unit TEXT NOT NULL,
  fx_rate REAL NOT NULL DEFAULT 1.0,
  fx_source TEXT,
  quote TEXT,
  source_doc TEXT,
  source_path TEXT,
  status TEXT NOT NULL DEFAULT 'verified',
  fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(stock_id, field_code, report_date, report_type)
);
CREATE INDEX IF NOT EXISTS idx_extracted_financial_lookup
  ON extracted_financial_items(stock_id, field_code, report_date);
"""

_METRIC_EXPLANATION_CACHE_DDL = """
CREATE TABLE IF NOT EXISTS metric_explanation_cache (
  id INTEGER PRIMARY KEY,
  cache_key TEXT NOT NULL UNIQUE,
  symbol TEXT NOT NULL,
  period TEXT NOT NULL,
  scope TEXT NOT NULL,
  stmt_type TEXT NOT NULL DEFAULT '',
  keys_json TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  version INTEGER NOT NULL,
  summary TEXT NOT NULL DEFAULT '',
  payload TEXT NOT NULL,
  generated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_metric_expl_cache_symbol
  ON metric_explanation_cache(symbol, scope, stmt_type);
"""

_REPORT_DIGEST_DDL = """
CREATE TABLE IF NOT EXISTS report_digest (
  id INTEGER PRIMARY KEY,
  symbol TEXT NOT NULL,
  period TEXT NOT NULL,
  focus_key TEXT NOT NULL,
  doc_fingerprint TEXT NOT NULL,
  version INTEGER NOT NULL,
  summary TEXT NOT NULL DEFAULT '',
  payload TEXT NOT NULL,
  segment_count INTEGER NOT NULL DEFAULT 0,
  failed_segments INTEGER NOT NULL DEFAULT 0,
  generated_at TEXT NOT NULL,
  UNIQUE(symbol, period, focus_key)
);
CREATE INDEX IF NOT EXISTS idx_report_digest_lookup
  ON report_digest(symbol, period);
"""

_RESEARCH_FACTS_DDL = """
CREATE TABLE IF NOT EXISTS research_facts (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER REFERENCES stocks(id) ON DELETE CASCADE,
  topic TEXT NOT NULL,
  metric TEXT NOT NULL,
  value TEXT,
  value_num REAL,
  unit TEXT,
  period TEXT,
  caliber TEXT,
  kind TEXT NOT NULL DEFAULT 'observed',
  scenario TEXT NOT NULL DEFAULT '',
  source_name TEXT NOT NULL,
  source_url TEXT NOT NULL,
  source_tier TEXT NOT NULL,
  quote TEXT,
  confidence TEXT NOT NULL,
  captured_at TEXT NOT NULL,
  schema_version INTEGER NOT NULL DEFAULT 1,
  UNIQUE (stock_id, topic, metric, period, source_url, scenario)
);
CREATE INDEX IF NOT EXISTS idx_research_facts_stock_topic
  ON research_facts (stock_id, topic, period);
"""

_SHAREHOLDER_RESEARCH_DDL = """
-- 十大股东（总股本口径）。与 circulating_holders（十大流通股东）口径不同：
-- 流通股东只统计无限售条件股份，总股本口径含限售股，且包含「香港中央结算有限公司」
-- （沪港通）与 HKSCC NOMINEES（港股通名义持有人）。两个口径不可混用。
CREATE TABLE IF NOT EXISTS top_holders (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  report_date TEXT NOT NULL,
  rank INTEGER NOT NULL,
  holder_name TEXT NOT NULL,
  holder_code TEXT,
  shares_type TEXT,
  is_holdorg INTEGER,
  hold_num REAL,
  hold_ratio REAL,
  change_num REAL,
  change_ratio REAL,
  is_new INTEGER NOT NULL DEFAULT 0,
  market_value REAL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(stock_id, report_date, rank)
);
CREATE INDEX IF NOT EXISTS idx_top_holders_name
  ON top_holders(holder_name, report_date);

-- 股东户数历年序列。shareholder_count 只存户数，本表补齐户均持股/户均市值/
-- 筹码集中度/区间股价，用于「股东人数 vs 股价」对照。
CREATE TABLE IF NOT EXISTS holder_number_history (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  end_date TEXT NOT NULL,
  holder_total_num REAL,
  total_num_ratio REAL,
  holder_a_num REAL,
  holder_b_num REAL,
  avg_free_shares REAL,
  avg_freeshares_ratio REAL,
  price REAL,
  avg_hold_amt REAL,
  hold_focus TEXT,
  hold_ratio_total REAL,
  freehold_ratio_total REAL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(stock_id, end_date)
);

-- 回购与注销明细。corporate_actions 的 buyback 行 amount/shares/price/status 全为 NULL，
-- 只能作为公告索引；实际金额与注销情况从巨潮公告解析后落到本表。
CREATE TABLE IF NOT EXISTS buyback_records (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  announce_date TEXT,
  action_type TEXT NOT NULL,
  shares REAL,
  amount REAL,
  avg_price REAL,
  cancelled_shares REAL,
  cancelled_amount REAL,
  progress TEXT,
  source_url TEXT,
  source_quote TEXT,
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(stock_id, action_type, announce_date)
);

-- 股市融资（IPO 募资 / 增发 / 配股 / 可转债），用于「从股市融资金额」与累计回报对比。
CREATE TABLE IF NOT EXISTS equity_raising (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  raise_date TEXT,
  raise_type TEXT NOT NULL,
  shares REAL,
  amount REAL,
  price REAL,
  currency TEXT DEFAULT 'CNY',
  source_url TEXT,
  source_quote TEXT,
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(stock_id, raise_type, raise_date)
);
"""

_SHARE_CAPITAL_DDL = """
-- 港股股本变动序列（东财港股 F10 RPT_HKF10_INFO_EQUITY）。
-- 港股不披露「十大股东/股东户数」，但股本变动是回购注销的硬证据：
-- change_reason 含「购回股份」即为回购，总股本逐期下降即为注销生效。
-- 注意拆股会造成总股本跳变（如腾讯 2014 年 1:5 拆股，+403%），不可当回购解读。
CREATE TABLE IF NOT EXISTS share_capital_history (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  notice_date TEXT NOT NULL,
  change_date TEXT NOT NULL,
  total_shares REAL,
  hk_shares REAL,
  unhk_shares REAL,
  change_reason TEXT,
  source TEXT NOT NULL DEFAULT 'eastmoney_hkf10',
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(stock_id, notice_date, change_date)
);
CREATE INDEX IF NOT EXISTS idx_share_capital_date
  ON share_capital_history(stock_id, change_date);
"""

_HK_BUYBACK_COVERAGE_DDL = """
-- 港交所「翌日披露報表」按年检索覆盖记录。
-- 区分「检索过、报表 II 部合共为空（当年确实没回购）」与「根本没采到」：
-- 前者金额应显示 0（已核查），后者必须留空（缺数不补 0）。
CREATE TABLE IF NOT EXISTS hk_buyback_coverage (
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  year INTEGER NOT NULL,
  announcements INTEGER NOT NULL DEFAULT 0,
  with_buyback INTEGER NOT NULL DEFAULT 0,
  empty_reports INTEGER NOT NULL DEFAULT 0,
  no_chapter2 INTEGER NOT NULL DEFAULT 0,
  parse_failed INTEGER NOT NULL DEFAULT 0,
  checked_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (stock_id, year)
);
"""

_SOUTHBOUND_HOLDINGS_DDL = """
-- 港股通（南向）个股持股日序列。东财 RPT_MUTUAL_STOCK_HOLDRANKS，
-- 底层是港交所 CCASS 参与者持股。沪/深两个通道返回的是同一份合并数，
-- 必须按交易日去重，不能相加（否则翻倍）。免费接口只保留近端约两年，
-- 覆盖范围要显式告诉用户，不伪造更早数据。
CREATE TABLE IF NOT EXISTS southbound_holdings (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  trade_date TEXT NOT NULL,
  hold_shares REAL,
  hold_market_cap REAL,
  hold_shares_ratio REAL,
  close_price REAL,
  participant_num INTEGER,
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(stock_id, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_southbound_date
  ON southbound_holdings(stock_id, trade_date);
"""

_HK_MAJOR_HOLDERS_DDL = """
-- 港股主要股东权益披露（东财港股 F10 转载港交所权益披露，带报告期）。
-- 港股没有 A 股式十大股东表，这是最接近的替代口径；不得与 A 股 top_holders 混用。
-- 接口不返回占比，占比由报告期总股本折算，并标明是折算值。
CREATE TABLE IF NOT EXISTS hk_major_holders (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  report_date TEXT NOT NULL,
  holder_name TEXT NOT NULL,
  hold_shares REAL,
  share_type TEXT,
  source TEXT NOT NULL DEFAULT 'eastmoney_hkf10',
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(stock_id, report_date, holder_name)
);
CREATE INDEX IF NOT EXISTS idx_hk_major_holders_date
  ON hk_major_holders(stock_id, report_date);
"""

_HK_RAISING_CHECK_DDL = """
-- 港股融资额「已核查未见」的证据表：记录检索关键词、命中数与样例标题。
-- 腾讯实测：配售/供股/招股章程/全球發售均 0 条；認購是对外投资、
-- 發行新股多为股份奖励计划，均不算股权融资。不能因为没有数字就写 0。
CREATE TABLE IF NOT EXISTS hk_raising_check (
  stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
  keyword TEXT NOT NULL,
  announcement_count INTEGER NOT NULL DEFAULT 0,
  sample_titles TEXT,
  checked_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (stock_id, keyword)
);
"""

_MIGRATIONS = {    1: ["ALTER TABLE snapshots ADD COLUMN pct_change REAL;"],
    2: [
        "CREATE TABLE industries ("
        "id INTEGER PRIMARY KEY, code TEXT, name TEXT NOT NULL, "
        "source TEXT NOT NULL DEFAULT 'eastmoney', UNIQUE(name, source));",
        "ALTER TABLE stocks ADD COLUMN industry_id INTEGER REFERENCES industries(id);",
    ],
    3: [
        "ALTER TABLE financials ADD COLUMN operating_profit REAL;",
        "ALTER TABLE financials ADD COLUMN pretax_profit REAL;",
    ],
    4: [
        # 港股分红以港币计价，需记录币种以免 DDM 把港币 DPS 当成人民币。
        "ALTER TABLE dividends ADD COLUMN currency TEXT DEFAULT 'CNY';",
    ],
    5: [
        # 港股 F10 直接披露 EPS_TTM；用它替代累计 EPS 推导，避免拆股前后口径混用。
        "ALTER TABLE financials ADD COLUMN eps_ttm REAL;",
    ],
    6: [
        # 原文抽取口径单独建表，不写进 statement_items：标准科目优先，缺项才回退。
        _EXTRACTED_FINANCIAL_DDL,
    ],
    7: [_METRIC_EXPLANATION_CACHE_DDL],
    8: [_REPORT_DIGEST_DDL],
    9: [_RESEARCH_FACTS_DDL],
    10: [_SHAREHOLDER_RESEARCH_DDL],
    11: [
        # 回购进展公告的累计口径截止日与公告日常常跨年（2024 年公告披露的是
        # 「截至 2021-04-02 累计回购」），按公告日归属年度会把回购算错年份。
        "ALTER TABLE buyback_records ADD COLUMN as_of_date TEXT;",
        "ALTER TABLE buyback_records ADD COLUMN announce_no TEXT;",
        "ALTER TABLE buyback_records ADD COLUMN plan_board_date TEXT;",
    ],
    12: [_SHARE_CAPITAL_DDL],
    13: [
        # 港股回购金额以港币计价。A 股回购金额是人民币，两者混存会让「累计股东回报」
        # 把港币当人民币直接相加，必须带币种。
        "ALTER TABLE buyback_records ADD COLUMN currency TEXT DEFAULT 'CNY';",
    ],
    14: [_HK_BUYBACK_COVERAGE_DDL],
    15: [_SOUTHBOUND_HOLDINGS_DDL],
    16: [_HK_MAJOR_HOLDERS_DDL],
    17: [_HK_RAISING_CHECK_DDL],
}


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or paths.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path | None = None) -> sqlite3.Connection:
    """按 schema.sql 建库；用 PRAGMA user_version 做轻量迁移。

    整个迁移过程包在显式事务中：建表/迁移语句与版本号更新要么一起生效，
    要么一起回滚，避免中途失败留下"表已建、版本号未更新"的半迁移库。
    """
    conn = connect(db_path)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= SCHEMA_VERSION:
        return conn

    # executescript 会先隐式提交已开启的事务，因此把 BEGIN 一并放进脚本，
    # 保证脚本内所有语句与 version 更新处于同一事务。
    script_parts = ["BEGIN IMMEDIATE;"]
    if version == 0:
        schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
        script_parts.append(schema)
    else:
        for current in range(version, SCHEMA_VERSION):
            script_parts.extend(_MIGRATIONS.get(current, []))
    script_parts.append(f"PRAGMA user_version = {SCHEMA_VERSION};")
    script_parts.append("COMMIT;")

    try:
        conn.executescript("\n".join(script_parts))
    except Exception:
        # 迁移失败：回滚并关闭连接（连接所有权未转移给调用方）
        conn.rollback()
        conn.close()
        raise
    return conn
