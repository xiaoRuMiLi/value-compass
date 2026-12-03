# 数据抓取与抽取完整指南

本文是 value-compass 数据侧的唯一操作手册：如何把一只股票从「空库」变成「全套可分析数据」，以及如何适配 A 股 / 港股 / 3 月财年港股（阿里巴巴）的差异。

- 架构与数据源：[ARCHITECTURE.md](ARCHITECTURE.md)
- 数据库表结构：[SCHEMA.md](SCHEMA.md)
- 字段口径约定：[CONVENTIONS.md](CONVENTIONS.md)
- 开发与扩展：[EXTENDING.md](EXTENDING.md)
- 财报之外的互联网研究数据（产品/行业页）：[RESEARCH_SOURCES.md](RESEARCH_SOURCES.md)

---

## 0. 先给结论：一次性全套命令

> 在项目根目录执行；Windows 用 Git Bash，Python 路径按系统二选一。
> `PY=.venv/Scripts/python.exe`（Windows） / `PY=.venv/bin/python`（macOS/Linux）

**A 股**（贵州茅台 / 五粮液 / 美的，可一次传多只）：

```bash
PY=.venv/Scripts/python.exe
$PY scripts/fetch_data.py 600519.SH 000858.SZ 000333.SZ --docs --docs-per-type 8
$PY scripts/backfill_kline.py 600519.SH 000858.SZ 000333.SZ
$PY scripts/backfill_statements.py 600519.SH 000858.SZ 000333.SZ
$PY scripts/backfill_fcf_a_share.py 600519.SH 000858.SZ 000333.SZ
$PY scripts/backfill_bond_yields.py
$PY scripts/backfill_extracted_fields.py 600519.SH 000858.SZ 000333.SZ   # 可选：需可用 LLM
```

**港股 · 腾讯口径**（00700.HK；繁体披露、12 月财年）：

```bash
PY=.venv/Scripts/python.exe
$PY scripts/fetch_data.py 00700.HK --docs --docs-per-type 8
$PY scripts/backfill_kline.py 00700.HK
$PY scripts/backfill_statements.py 00700.HK
$PY scripts/backfill_fcf_history.py 00700.HK
$PY scripts/backfill_hk_income_metrics.py 00700.HK
$PY scripts/backfill_hk_cashflow_statements.py 00700.HK
$PY scripts/backfill_hk_cashflow.py 00700.HK
$PY scripts/backfill_investment_note.py 00700.HK
$PY scripts/backfill_extracted_fields.py 00700.HK                        # 可选：需可用 LLM
```

**港股 · 阿里巴巴**（09988.HK；简体披露、3 月财年，有专用脚本）：

```bash
PY=.venv/Scripts/python.exe
$PY scripts/fetch_data.py 09988.HK --docs --docs-per-type 8
$PY scripts/backfill_kline.py 09988.HK
$PY scripts/backfill_statements.py 09988.HK
$PY scripts/backfill_ali_cashflow.py 09988.HK
$PY scripts/backfill_ali_fcf.py 09988.HK
$PY scripts/backfill_ali_annual_full.py 09988.HK                          # 必须先做：完整年报
$PY scripts/backfill_ali_investment_note.py 09988.HK                      # 依赖 annual_full
$PY scripts/backfill_extracted_fields.py 09988.HK                          # 可选：需可用 LLM
```

**历史年份补档**（`fetch_data --docs` 默认每类只下最近几份；需要更早原文时）：

```bash
$PY scripts/backfill_report_year.py 00700.HK 2021 2022 2023 --doc-types annual_report,semi_report
```

上述命令全部幂等（重复执行不产生重复数据），可随时整段重跑。

---

## 1. 环境准备

| 项 | 说明 |
|---|---|
| Python | 3.11，项目根目录有 `.venv`；所有脚本用虚拟环境解释器执行 |
| 网络 | 东财主源 + Tushare 行情 fallback；港股公告走披露易，A 股公告走巨潮 |
| `.env` | 需要 `TUSHARE_TOKEN`（行情 fallback 与探测脚本用）；LLM 抽取另需对应模型配置 |
| 数据库 | SQLite，路径由 `fundamental.utils.paths.db_path()` 统一给出，脚本自动 `init_db` |
| 财报原文 | 本地 `data/documents/{code}/{year}/` 下的 PDF + 同名 `.txt`；由归档步骤产生 |

探测 Tushare  token / 积分权限（只读，不写库）：`python scripts/probe_tushare.py`（硬编码测试标的 000858.SZ）。

---

## 2. 数据流分层与执行顺序

数据分四层，下层是上层的前置。核心分水岭是 **PDF 归档**：只有结构化入库不代表能做原文抽取和诊断式解读。

```
[0] 环境/探测（可选）
    probe_tushare.py

[1] 结构化全量入库  ← 一切的前提，所有 backfill 都要 stocks 表先有该股
    fetch_data.py <SYMBOL...> [--docs]
      └─ sync_stock(): 行情/K线/估值/财务/三大报表/分红/股东/研报/宏观/公告/情绪…
      └─ [--docs] archive_documents(): 财报 PDF + TXT 归档

[2] 结构化补齐（不依赖 PDF，依赖 [1]）
    backfill_kline.py              K 线全历史（幂等回补早期缺口）
    backfill_statements.py         三大报表覆盖重拉（补新字段、修漏年）
    backfill_bond_yields.py        中美国债收益率（宏观，全市场共用，可独立跑）

[3] 原文归档（[4] 的前置）
    fetch_data.py --docs           最近 N 份（默认每类 3）
    backfill_report_year.py        指定年份/类型补档
    backfill_ali_annual_full.py    阿里专用：完整年报存为 annual_full

[4] 原文抽取落库（依赖 [3] 的 documents + 本地 txt）
    通用：backfill_extracted_fields.py（需 LLM）
    港股：backfill_fcf_history.py / backfill_hk_income_metrics.py
          backfill_hk_cashflow_statements.py / backfill_hk_cashflow.py
          backfill_investment_note.py
    A 股：backfill_fcf_a_share.py（不读 PDF，读 statement_items 推导）
    阿里：backfill_ali_cashflow.py / backfill_ali_fcf.py
          backfill_ali_investment_note.py（强依赖 annual_full）
```

**关键依赖坑位**

1. 所有 `backfill_*.py` 第一步都查 `stocks` 表；库内无此股票会直接跳过 —— 必须先 `fetch_data.py`。
2. `backfill_fcf_a_share.py` 依赖 `statement_items` 里的 `NETCASH_OPERATE` 与 `CONSTRUCT_LONG_ASSET`；后者由 `backfill_statements.py` 补齐。
3. `backfill_ali_investment_note.py` 只认 `doc_type='annual_full'`；该类型只有 `backfill_ali_annual_full.py` 产生，常规归档只有业绩公告（无财报附注）。
4. 原文抽取器统一经 `narrative/_evidence.py` 的 `_load_documents()` 读归档，并用 `is_garbled_text` 守卫；无可用原文就跳过，不会写假数据。

---

## 3. 港股 / A 股适配矩阵（最重要）

| 脚本 | A 股 | 港股（腾讯口径） | 港股（阿里 3 月财年） | 市场判定 / 说明 |
|---|:---:|:---:|:---:|---|
| `fetch_data.py` | ✅ | ✅ | ✅ | 通用，由代码后缀决定市场 |
| `backfill_kline.py` | ✅ | ✅ | ✅ | 通用 |
| `backfill_statements.py` | ✅ | ✅ | ✅ | 通用，直连东财财务源 |
| `backfill_bond_yields.py` | ✅ | ✅ | ✅ | 宏观，与个股无关 |
| `backfill_report_year.py` | ✅ | ✅ | ✅ | 通用归档（巨潮/披露易） |
| `backfill_extracted_fields.py` | ✅ | ✅ | ✅ | 通用 LLM 抽取，需可用模型 |
| `backfill_fcf_a_share.py` | ✅ | ❌ | ❌ | **仅 A 股**；港股提示改用对应脚本 |
| `backfill_fcf_history.py` | ❌ | ✅ | ⚠️ | **仅港股**；句式针对腾讯繁体披露，阿里请用 `backfill_ali_fcf.py` |
| `backfill_hk_income_metrics.py` | ❌ | ✅ | ⚠️ | **仅港股**；腾讯调节表口径，阿里抽取器未命中 |
| `backfill_hk_cashflow_statements.py` | ❌ | ✅ | ⚠️ | **仅港股**；腾讯简表口径，阿里用 `backfill_ali_cashflow.py` |
| `backfill_hk_cashflow.py` | ❌ | ✅ | ⚠️ | 港股 TTM 拆分，写 `statement_items`；腾讯句式 |
| `backfill_investment_note.py` | ❌ | ✅ | ⚠️ | **仅港股**；腾讯年报附注 9/10；阿里用 `backfill_ali_investment_note.py` |
| `backfill_ali_annual_full.py` | ❌ | ❌ | ✅ | 阿里专用，按标题「報告」且非「業績」筛完整年报 |
| `backfill_ali_cashflow.py` | ❌ | ❌ | ✅ | **硬编码仅 09988.HK** |
| `backfill_ali_fcf.py` | ❌ | ❌ | ✅ | **硬编码仅 09988.HK** |
| `backfill_ali_investment_note.py` | ❌ | ❌ | ✅ | 阿里专用，依赖 `annual_full` |

> ⚠️ = 脚本不会报错，但抽取器句式/财年不匹配，抽不到有效数据；务必走阿里专用链条。

**三类港股为什么不能混用**

| 维度 | 腾讯 00700.HK | 阿里 09988.HK |
|---|---|---|
| 披露语言 | 繁体「經營活動所得現金流量淨額」 | 简体「經營活動產生的現金流量淨額」 |
| 年份表述 | 中文数字「二零二五」 | 阿拉伯数字「2025」 |
| 财年 | 12 月止，库内自然季度对齐 | 3 月止，库内映射到**上一自然年末**（年报 FY2026 截至 2026-03-31 → 库内 `2025-12-31`） |
| 年报归档 | 业绩公告即含完整附注 | 业绩公告（`results`）无附注，须另归档完整年报（`annual_full`） |
| FCF | 正文句式「第 N 季的自由现金流为…」 | 非 GAAP 调节表；半年报为六个月累计，需按同年 Q1 单季差分 |

---

## 4. 脚本逐个说明

所有脚本位置：`D:/value-compass/scripts/`；除单独标注外，股票代码参数均为 `nargs="+"`，可一次传多只。

### 4.1 `fetch_data.py` —— 主流程入口

```
python scripts/fetch_data.py 600519.SH [--kline-start 1990-01-01] [--docs] [--docs-per-type 3]
```

| 参数 | 默认 | 含义 |
|---|---|---|
| `symbols`（位置，必填） | — | 股票代码，可多只 |
| `--kline-start` | `1990-01-01` | K 线起始日期 |
| `--docs` | 关 | 同时归档财报 PDF/TXT |
| `--docs-per-type` | `3` | 每类财报下载份数 |

调用 `sync_stock()` 写入约 30 张表：`stocks`/`industries`/`snapshots`/`kline`/`valuations`/`financials`/`statement_items`/`revenue_composition`/`dividends`/`circulating_holders`/`integrity_records`/`research_reports`/`macro_indicators`/`announcements`/`sentiment` 等。行情走 provider 链（东财→Tushare fallback），财务走东财。软失败段（行业/资金流/北向/热点）不阻断主流程。

### 4.2 `backfill_kline.py` —— K 线全历史补齐

```
python scripts/backfill_kline.py 00700.HK [--start 1990-01-01]
```

背景：早期降级源单次上限 1000 条，K 线只剩近端窗口，早期报告期无股价。本脚本用当前 provider 链重拉全区间，`INSERT OR IGNORE` 幂等回写 `kline` 表，前后打印覆盖区间对比。

### 4.3 `backfill_statements.py` —— 三大报表覆盖重拉

```
python scripts/backfill_statements.py 000333.SZ 600519.SH
```

覆盖写 `statement_items`（`INSERT OR REPLACE`，按 `(stock_id,report_date,report_type,statement_type,item_code)`）。修分块漏年、补新增字段（如 `CONSTRUCT_LONG_ASSET` 资本开支、`TOTAL_OPERATE_COST` 等）。直连东财财务 provider，不走 fallback。

### 4.4 `backfill_bond_yields.py` —— 中美国债收益率

```
python scripts/backfill_bond_yields.py
```

无参数。写 `macro_indicators`（`cn10y`/`us10y`），供 FCFF/WACC 无风险利率锚点。`INSERT OR IGNORE` 幂等。`sync_stock` 也会拉 `cpi/pmi/cn10y/us10y`，此脚本是独立刷新入口。

### 4.5 `backfill_report_year.py` —— 指定年份原文补档

```
python scripts/backfill_report_year.py 00700.HK 2021 2022 --doc-types annual_report,semi_report
```

| 参数 | 默认 | 含义 |
|---|---|---|
| `symbol`（位置） | — | 单个股票代码 |
| `years`（位置） | — | 报告期年份，可多个 |
| `--doc-types` | `annual_report` | 逗号分隔，`annual_report`/`semi_report`/`q1_report`/`q3_report` |
| `--start` / `--end` | `None` | 公告发布日区间 `YYYY-MM-DD` |

归档服务先提取文本并校验通过才落盘，`per_type=10`。

### 4.6 `backfill_extracted_fields.py` —— 通用非标准口径抽取（需 LLM）

```
python scripts/backfill_extracted_fields.py 00700.HK [--dry-run] [--annual-only] [--max-docs 2] [--max-chars N]
```

从财报原文抽标准三表没有的桥接口径：公允价值类金融资产、权益类投资、长短期存款理财、资本开支、利息收支、FCF。写 `extracted_financial_items`（`status='verified'`）。`--annual-only` 只读年报，`--include-interim` 覆盖配置允许中报；需要 `has_live_llm()` 为真。

### 4.7 `backfill_fcf_history.py` —— 港股单季 FCF（仅港股）

```
python scripts/backfill_fcf_history.py 00700.HK
```

从归档原文逐季抽「第 N 季的自由现金流为人民币 X 亿元」，排除「若剔除…」调整口径，不经 TTM 截断。写 `FCF_DISCLOSED`（`unit='亿元'`）。A 股会提示跳过。

### 4.8 `backfill_fcf_a_share.py` —— A 股推导 FCF（仅 A 股）

```
python scripts/backfill_fcf_a_share.py 000858.SZ 000333.SZ
```

口径：`FCF = 经营活动现金流量净额 − 购建长期资产支付的现金`。A 股 OCF/CapEx 均为年初至今累计，先各自差分得单季（Q1=H1，依此类推），任一依赖期缺失则留空，**不硬凑、不写 0 冒充**。不读 PDF，只读 `statement_items` 的 `NETCASH_OPERATE` / `CONSTRUCT_LONG_ASSET`。写 `FCF_DISCLOSED`，`status='derived'`，`quote` 标注「推导」。

### 4.9 `backfill_hk_income_metrics.py` —— 港股利润表原文口径（仅港股）

```
python scripts/backfill_hk_income_metrics.py 00700.HK
```

解析「经营盈利与 EBITDA 调节表」「非国际财务报告准则调节表」及研发开支附注。单季列与年初至今列用 `report_type` 区分，绝不把单季值覆盖到年报口径。写 12 个 `HK_*` 字段（见 §6）。

### 4.10 `backfill_hk_cashflow_statements.py` —— 港股简明现金流量表（仅港股）

```
python scripts/backfill_hk_cashflow_statements.py 00700.HK
```

与 TTM 拆分不同：按报告期落三大现金流净额、现金净增加额、汇率影响、期初/期末现金，保留单季/累计口径。流量字段按 `report_type` 区分单季/累计；`BEGIN_CCE`/`END_CCE` 为时点余额不做差分。写 8 个字段（见 §6）。

### 4.11 `backfill_hk_cashflow.py` —— 港股 TTM 现金流拆分（仅港股，写 statement_items）

```
python scripts/backfill_hk_cashflow.py 00700.HK
```

从腾讯原文四季汇总拆 OCF / 资本开支 / 利息收支，以 `report_date='TTM'` 写入 `statement_items` 的 `NETCASH_OPERATE`/`CONSTRUCT_LONG_ASSET`/`RECEIVE_INTEREST_COMMISSION`/`PAY_INTEREST_COMMISSION`，供估值校准追溯。未取到的字段不写 0。

### 4.12 `backfill_investment_note.py` —— 港股年报附注投资细分（仅港股）

```
python scripts/backfill_investment_note.py 00700.HK
```

只处理 `annual_report` 文档，解析附注 9/10 的 FVTPL/FVOCI 段，写 `FV_LISTED_EQUITY`/`FV_UNLISTED_EQUITY`/`FV_WEALTH_OTHER`，每条带引文。季报无此附注。

### 4.13 ~ 4.16 阿里巴巴专用（09988.HK）

```bash
python scripts/backfill_ali_annual_full.py 09988.HK        # ① 完整年报归档 annual_full
python scripts/backfill_ali_cashflow.py 09988.HK           # ② 现金流量表（硬编码 09988.HK）
python scripts/backfill_ali_fcf.py 09988.HK                # ③ 单季 FCF（硬编码 09988.HK）
python scripts/backfill_ali_investment_note.py 09988.HK    # ④ 投资附注（依赖 ①）
```

- `ali_annual_full`：按标题含「報告」且不含「業績」筛完整年报，存为 `doc_type='annual_full'`，与业绩公告并存互不覆盖。
- `ali_cashflow`：解析简体「未經審計簡明合併現金流量表」，取本期单季人民币列；期初/期末为时点余额取单季列。写 7 个现金流字段。
- `ali_fcf`：解析非 GAAP 调节表；半年报「六个月」为累计，用同年 Q1 单季差分出 Q3 单季，缺对应单季则留空。只写 `FCF_DISCLOSED`。
- `ali_investment_note`：解析附注 12 公允价值层级表，「上市公司股權證券」→`FV_LISTED_EQUITY`、「理財產品」→`FV_WEALTH_OTHER`，取总计列（校验第1+2+3级=总计）；财年映射 `{财年-1}-12-31`。「權益法核算的投資」不重复抽（主表已有）。

---

## 5. 写入表与字段对照

### 5.1 写入目标速查

| 写入目标 | 脚本 |
|---|---|
| 约 30 张结构化表 | `fetch_data.py`（sync_stock） |
| `kline` | `fetch_data.py`、`backfill_kline.py` |
| `statement_items` | `fetch_data.py`、`backfill_statements.py`、`backfill_hk_cashflow.py` |
| `macro_indicators` | `fetch_data.py`、`backfill_bond_yields.py` |
| `documents` + 本地 PDF/TXT | `fetch_data.py --docs`、`backfill_report_year.py`、`backfill_ali_annual_full.py` |
| `extracted_financial_items` | 其余所有 `backfill_extracted_fields` / `backfill_fcf_*` / `backfill_hk_*` / `backfill_investment_note` / `backfill_ali_*` |

### 5.2 `extracted_financial_items.field_code` 全表

`value_cny` 统一存**人民币元**；`status` 区分来源：`verified`=财报原文披露，`derived`=代码推导。

| field_code | 含义 | 写入脚本 |
|---|---|---|
| `FCF_DISCLOSED` | 单季自由现金流 | `backfill_extracted_fields`、`backfill_fcf_history`(港股原文)、`backfill_fcf_a_share`(A股推导)、`backfill_hk_cashflow_statements`、`backfill_ali_fcf` |
| `FAIR_VALUE_FIN_ASSETS` | 公允价值类金融资产合计 | `backfill_extracted_fields` |
| `EQUITY_INVEST_TOTAL` | 权益类投资合计 | 同上 |
| `INVESTMENT_PORTFOLIO_TOTAL` | 投资组合总额 | 同上 |
| `SHORT_TERM_DEPOSIT` / `LONG_TERM_DEPOSIT` | 短期 / 中长期存款理财 | 同上 |
| `CAPEX_CASH_PAID` | 资本开支（FCF 公式项） | 同上 |
| `INTEREST_EXPENSE_DETAIL` / `INTEREST_INCOME_DETAIL` | 利息支出 / 收入 | 同上 |
| `HK_OPERATING_PROFIT` | 经营盈利（IFRS） | `backfill_hk_income_metrics` |
| `HK_EBITDA` / `HK_ADJUSTED_EBITDA` | EBITDA / 经调整 EBITDA | 同上 |
| `HK_DEPRECIATION_PPE` / `HK_DEPRECIATION_ROU` / `HK_DEPRECIATION` | 折旧分项与合计 | 同上 |
| `HK_AMORTIZATION` | 摊销 | 同上 |
| `HK_RND_EXPENSE` | 研发开支 | 同上 |
| `HK_SHARE_ASSOCIATES_JV_NET` | 分占联营合营净额 | 同上 |
| `HK_NON_IFRS_OPERATING_PROFIT` / `HK_NON_IFRS_PERIOD_PROFIT` / `HK_NON_IFRS_PARENT_PROFIT` | 非 IFRS 经营/期内/归母盈利 | 同上 |
| `NETCASH_OPERATE` / `NETCASH_INVEST` / `NETCASH_FINANCE` | 三大现金流净额 | `backfill_hk_cashflow_statements`、`backfill_ali_cashflow` |
| `CCE_ADD` | 现金净增加额 | 同上两个 |
| `FX_EFFECT` | 汇率影响 | 同上两个 |
| `BEGIN_CCE` / `END_CCE` | 期初 / 期末现金 | 同上两个 |
| `FV_LISTED_EQUITY` | 上市企业/上市股权投资 | `backfill_investment_note`、`backfill_ali_investment_note` |
| `FV_UNLISTED_EQUITY` | 非上市企业/非上市股权投资 | `backfill_investment_note`（阿里不抽） |
| `FV_WEALTH_OTHER` | 理财投资及其他 | `backfill_investment_note`、`backfill_ali_investment_note` |

### 5.3 单位约定（易错）

| 来源 | `original_value` 单位 | `unit` 字段 | 换算 |
|---|---|---|---|
| 港股/阿里现金流、利润表抽取 | 百万元 | `百万元` | `value_cny = million × 1e6` |
| 港股 FCF history | 亿元 | `亿元` | `value_cny = yi × 1e8` |
| 阿里 FCF | 百万元 | `百万元` | 同上 |
| A 股推导 FCF | 亿元 | — | `value_cny = 元`，`status=derived` |

---

## 6. 验证数据是否齐全

**① 各表覆盖**（把 `000333` 换成目标 code）：

```bash
PY=.venv/Scripts/python.exe
$PY -c "
from fundamental.utils.paths import db_path
from fundamental.storage import db
conn=db.init_db(db_path())
sid=conn.execute(\"SELECT id FROM stocks WHERE code='000333'\").fetchone()[0]
for t in ['kline','financials','statement_items','extracted_financial_items','documents']:
    print(t, conn.execute(f'SELECT COUNT(*) FROM {t} WHERE stock_id=?',(sid,)).fetchone()[0])
conn.close()"
```

**② 关键字段覆盖**（投资构成 / FCF 是否落库）：

```bash
$PY -c "
from fundamental.utils.paths import db_path
from fundamental.storage import db
conn=db.init_db(db_path())
for r in conn.execute(\"SELECT field_code, COUNT(*), MIN(report_date), MAX(report_date) FROM extracted_financial_items WHERE stock_id=(SELECT id FROM stocks WHERE code='09988') GROUP BY field_code ORDER BY field_code\"):
    print(tuple(r))
conn.close()"
```

**③ 分析接口健康检查**（服务需先 `python scripts/serve.py`）：

```bash
for ep in financial-dashboard income-breakdown cashflow-breakdown balance-breakdown \
          income-narrative cashflow-narrative balance-narrative; do
  code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 90 \
    "http://127.0.0.1:8000/api/stock/09988.HK/$ep")
  printf "%-22s %s\n" "$ep" "$code"
done
```

全部返回 `200` 且字段覆盖符合预期，即表示全套数据可用。

---

## 7. 口径与坑位（务必遵守）

1. **缺数不写 0**：任何抽取/推导脚本在依赖期缺失时都留空。前端对空值显示 `-`，不足 0.5 亿显示 `≈0`；禁止用 0 冒充真实披露。
2. **单季 vs 累计**：利润表/现金流为累计数，差分得单季；期初/期末现金是时点余额不做差分；A 股 FCF 用 OCF−CapEx 各自差分；阿里半年报 FCF 是六个月累计需减去 Q1 单季。
3. **3 月财年映射**：阿里年报 FY2026 截至 2026-03-31，库内标 `2025-12-31`（上一自然年末）；库内按自然季度标注（03-31=Q1 / 06-30=H1 / 09-30=Q3 / 12-31=FY），与阿里自己的财年序号不同，解读时勿混淆。
4. **`report_type` 区分口径**：同一 `field_code` 下，单季列与年初至今列用 `report_type` 区分，禁止互相覆盖。
5. **阿里 2026-09-30 FCF**：已落库但要等该期财报进 `financials` 表后，图表才会显示对应点。
6. **幂等性**：`backfill_*` 多为 `INSERT OR REPLACE`，K 线与债券收益率为 `INSERT OR IGNORE`，可整段重跑。
7. **服务重启**：Python 模块改动需重启 `scripts/serve.py` 才生效（前端 JS 改动刷新即可）；重启后旧后台任务会报 exit 127，属预期，可忽略。
8. **验证口径**：`status=verified` 是财报原文披露，`status=derived` 是代码推导；解读时按此区分证据强度。

---

## 8. 对比页每股资产价值（格雷厄姆式资产法）

对比页 `pages/compare.html` 的「每股资产价值与溢价明细」表**固定采用资产法**，
不受上方「估值口径」下拉影响；下拉只作用于 PE/PB 图与 LLM 对比结论。

* **口径定位**：这是**调整后净资产价值（Adjusted NAV）/ 烟蒂式资产下限**，
  不是 Damodaran / CFA 意义上的 DCF 内在价值。它不给品牌、渠道、技术与成长付钱，
  因此高 ROE 轻资产公司（白酒、互联网）的资产法价值会显著低于市价，属正常现象。
* **公式**：
  `其他资产残差 = 官方总资产 −（现金 + 上市股权/公允价值金融资产 + 联营合营 + 存货 + 固定资产）`；
  `调整后总资产 = Σ(各类资产账面 × 计入系数)`；
  `归母调整后净资产 = 调整后总资产 − 总负债 − 少数股东权益`；
  `每股价值 = 归母调整后净资产 / 总股本`。
* **计入系数**：1.0 = 按账面全额计入、0.8 = 八折。
  现金固定 1.0，不交给 LLM 定参；其余五类由 LLM 按资产质地给定，
  代码按 `config/default.toml` 的 `[valuation.asset_value]` 边界钳制，
  模型不可用时回退配置默认值并在 `discounts.source` 标注。
  LLM 提示词 `prompts/asset_value_discounts.md`，定参服务
  `fundamental/services/narrative/_asset_value.py`，按资产指纹缓存。
* **缺数诚实**：具体资产科目未取到时不写假 0，而是并入「其他资产」残差按更重折扣计入，
  并在 `computed.missing` 与前端系数行披露。残差以官方总资产为锚点，
  使折前账面合计恒等于总资产；若明细合计超过总资产，标记 `residual_negative` 并提示核对。
  负债与少数股东权益按账面刚性扣减、不打折；归母净资产 ≤ 0 时每股价值留空、不硬算溢价。
* **区间**：保守/乐观档把每类资产的计入系数上下浮动 `scenario_band`（默认 10 个百分点），
  现金仍不打折。区间只反映折价假设敏感性，不是概率区间。
* **币种**：A 股现价与财报同为 CNY；港股现价 HKD、财报多为 CNY，
  先按 `hkd_to_cny()` 把现价折算到财报币种再算溢价，股本由市值÷现价反推不受影响。
* **股本来源**：先取 `snapshots.market_cap / price` 反推，再回退 `company_profile.total_shares`；
  与最新公告股本可能有差异，属已知局限。
* **数据链路**：纯计算 `fundamental/analysis/graham_asset.py`；
  取数编排 `fundamental/services/asset_value.py`；
  API `GET /api/compare/asset-value?symbols=...&refresh=true`；
  测试 `tests/test_graham_asset.py`。

---

## 9. 对比页 Adjusted NAV（公允价值口径）

对比页「每股资产价值与溢价明细」**固定采用 Adjusted NAV**；
下方折叠区保留第 8 节的账面分类折价法作对照。本节口径与第 8 节是两套不同定义，
不要混为一谈：第 8 节是账面打折（烟蒂式下限），本节是把资产重估到公允价值（可上可下）。

* **口径定位**：国际惯例的 **Adjusted NAV / Revalued NAV**——资产按公允价值、
  负债按公允价值近似，减少数股东权益。它与 DCF 内在价值不同：不为品牌/渠道/盈利能力付钱，
  是**资产价值口径**，不是持续经营价值。
* **公式**：
  `重估后资产 = Σ 各类资产公允价值`；
  `重估增值 = max(0, 重估后资产 − 账面资产)`；
  `递延税负债 = 重估增值 × 税率`（`[valuation.adjusted_nav].tax_rate`，默认 0.25）；
  `归母 Adjusted NAV = 重估后资产 − 递延税 − 总负债 − 少数股东权益`；
  `每股价值 = 归母 Adjusted NAV / 总股本`。
  按国际惯例对重估增值计提递延税，否则高估 NAV；账面已按公允价值计量的金融资产
  不重复上调、不重复计税。
* **证据等级**（逐项输出 `lines[].evidence` 与原文摘录 `lines[].quote`）：
  - **A 财报直接披露公允价值**：阿里 `FV_LISTED_EQUITY` 层级表（Level 1/2/3）、
    腾讯联营公司投资公允价值（`research_facts` A 级引文）、现金与已按 FVTPL/FVOCI 计量的金融资产。
    **只在披露公允价值 > 账面时向上覆盖**：披露值口径窄于账面科目时（如腾讯
    `FV_LISTED_EQUITY` 仅覆盖非流动 FVTPL 上市企业投资，账面 `listed_equity` 为多科目加总）
    保留账面并显式标注，不静默下调资产。账面科目缺失但有 A 级披露值时，
    以披露值作为账面近似并从「其他资产残差」中扣除，避免重复计入。
  - **B 代理重估**：存货 `公允价值 = 账面 × (1 + 毛利率 × 变现系数)`，
    毛利率取最近完整年度营业收入/营业成本；固定资产 `公允价值 = 账面 × 重置系数`。
    两个系数由 LLM 按财报原文（存货构成、累计折旧、成本模式等）给定，代码按配置边界钳制
    （变现系数 0~1、重置系数 0.5~2.0），模型不可用时回退中性值（存货 0、固定资产 1.0）
    即**不重估**，绝不编造市价或评估值。
  - **C 保留账面**：投资物业（成本模式、无公开评估值）、其他资产残差
    （含应收/无形/商誉/递延税/在建工程）、联营权益法账面（未披露可核对公允价值时）。
* **缺数诚实**：毛利率缺失则存货按账面、不重估，并在 `missing` 中列出；
  总资产/总负债/总股本缺失直接留空；归母 NAV ≤ 0 时每股价值留空、不硬算溢价；
  少数股东权益缺失按 0 处理并标注可能高估归母价值。
* **负债与少数股东权益**：短期负债按账面近似公允价值；长期有息负债缺折现数据时保留账面，
  少数股东权益按账面扣减——两项均未重估，口径上偏保守，已在输出 `notes` 中说明。
* **区间**：保守/乐观档把 B 级代理系数上下浮动 `scenario_band`（默认 10 个百分点），
  A/C 级不变；只反映代理假设敏感性，不是概率区间。
* **币种与股本**：与第 8 节一致——港股现价与总市值先按 `hkd_to_cny()` 折算到财报币种
  再算溢价与市值对比，股本由 `snapshots.market_cap / price` 反推。
* **市值口径**：`computed.market_cap` 同时给出下限/中枢/上限各档对应市值
  （= 该档每股价值 × 总股本，等价于该档归母 NAV），以及当前市值相对中枢市值的
  `premium_vs_base`（元）与 `premium_rate_vs_base`（溢价率，与每股溢价率一致）；
  另附相对下限/上限市值的差额。当前市值缺省时用 `price × shares` 反推。
* **已知局限**：A 级披露值与资产负债表报告期可能错配（如腾讯披露为 2025 年末、
  资产负债表为 2026Q3），跨期覆盖有噪音；实物资产缺公开评估值，B 级代理只反映
  毛利与重置假设，不是逐项盯市；C 级资产占比大的公司，Adjusted NAV 接近账面净资产。
* **数据链路**：纯计算 `fundamental/analysis/adjusted_nav.py`；
  取数编排 `fundamental/services/adjusted_nav.py`；
  LLM 定参 `prompts/adjusted_nav_factors.md` +
  `fundamental/services/narrative/_adjusted_nav.py`；
  API `GET /api/compare/adjusted-nav?symbols=...&refresh=true`；
  测试 `tests/test_adjusted_nav.py`。

## 10. 毛估估的 TTM 口径与 PE 对照

* **为什么改**：此前「当前口径」直接取最近完整财年（FY2025）的所有者收益 586.9 亿元，
  其中营运资本变动 −248.7 亿元是单年波动；而市值对应的是当前时点，两者期间错配。
  现在「当前口径」优先用 TTM。
* **TTM 构造**：`FY(Y) + 本期累计(Y+1) − 上年同期累计(Y)`，优先取 Q3，其次 H1/Q1。
  茅台为 `FY2025 + 2026Q3 − 2025Q3 = 821.6 亿元`（2025Q4~2026Q3）。
  只处理利润表/现金流量表流量科目；货币资金、总负债等存量科目不做相减。
* **TTM 所有者收益**：TTM 归母净利润 + D&A − 维持性资本开支 + 营运资本变动。
  季报不披露 D&A 调节项时沿用最近完整财年 D&A 并标注为近似；营运资本变动不用年度值冒充，
  而是用「本期末 − 上年同期期末」的资产负债表余额差重建：
  `−(存货增加) −(经营性应收增加) +(经营性应付增加)`，
  其中应收含应收票据/账款、预付款、其他应收，应付含应付票据/账款、合同负债、应交税费、
  应付职工薪酬、其他应付款。茅台 TTM 重建值约 −41.1 亿元，与现金流量表调节项可能有小差异，
  叙述层必须写明这是余额差重建口径。
  中位数/峰值/近 10 年增速仍只用完整年度序列，避免把 TTM 混进年度统计。
* **回本年数 ≠ PE**：回本分子是核心生意价格（标准 EV：市值 − 超额现金 + 有息负债 − 非经营投资资产），
  分母是所有者收益；PE 分子是市值、分母是净利润。两者不必相等。
  `ttm.pe` 给出 TTM 市盈率对照（茅台当前 22.6 倍），叙述层必须引用并解释差异。
* **维持性资本开支**：仍取近 10 年最低年度资本开支（茅台 10.2 亿元），
  可能低于资产规模增长后的真实维持性开支，倾向于高估所有者收益，已在 `notes` 中提示。
* **数据链路**：`fundamental/services/rough_valuation.py` 的 `_ttm_row()` 构造 TTM 行；
  `fundamental/analysis/rough_valuation.py` 的 `analyze_owner_earnings()` /
  `analyze_free_cash_flow()` 接受 `latest_row` 覆盖最新值；
  `prompts/rough_valuation.md` 约束 LLM 写明 TTM 期间与 PE 对照；
  测试 `tests/test_rough_valuation_ttm.py`。

### 10.1 腾讯口径核对发现的修正（港股通用）
* **币种**：快照市值为报价币种（港股 HKD），财报科目为 CNY。此前直接相减属口径错误；
  现在 `market_cap` 先按 `hkd_to_cny()` 折算为财报币种并保留 `market_cap_quote`/`quote_currency`/`fx`。
  腾讯 31,060.5 亿港元 × 0.85033 = **26,411.7 亿元人民币**，PE(TTM) 从错误的 13.2 倍修正为 **11.2 倍**。
* **现金一致性**：超额现金此前用 FY2025 现金 1,410.4 亿，而叙述里的账面现金是 2026Q3 的 2,317.2 亿；
  现在 `analyze_operating_cash()` 用最新资产负债表现金 + TTM 营收计算，腾讯超额现金由 294.9 亿修正为 **1,127.2 亿**。
* **资本开支**：港股财报原文四季汇总存在 `report_date='TTM'` 的补充行，腾讯有 1,838 亿资本开支；
  此前只扫带日期的年度/季度行，capex 被当 0。现在 TTM 补充行优先覆盖现金流量表流量，
  FCF 从错误的 2,231.9 亿修正为 **394.0 亿**。年度资本开支全缺时，TTM 全额 capex 仅作为
  最新值的保守代理，**不污染年度中位数/峰值/增速**。
* **买价改为标准 EV 单口径**（用户 2026-12-02 决定，移除「承接全部负债」口径）：
  `core_business_price` = 市值 − 超额现金 + 有息负债 − 非经营资产，只加有息负债、不加总负债。
  总负债里的经营性应付/合同负债由经营资产匹配、已在经营现金流体现，全部加回会重复计价、放大买价。
  腾讯约 **2.7 万亿**（旧「承接全部负债」口径约 3.2 万亿，差额约 4,947 亿经营性负债；
  精确值随 LLM 留存比例刷新略变）。
  有息负债或非经营资产科目缺失时按 0 计并在 `ev_data_gaps` 标注，不使核心价格整体失效（阿里此前非经营资产缺失会让 EV 为 None）。
  回本情景全部基于这一 EV 核心价格；`core_business_price_ev` 字段已删除。
* **回本变化**：腾讯 TTM 所有者收益从 3,085.3 亿（漏扣 capex、WC 全额释放）修正为 **1,247.3 亿**，
  EV 口径下当前回本约 **22 年**；常态口径中位数仍 1,940.7 亿、增速 20.78%、8 年。

## 11. 个股基本信息的补充字段（自由流通股 / 注册制 / VIE）

* **自由流通股 / 自由流通值**：取东财数据中心 `RPT_VALUEANALYSIS_DET.FREE_SHARES_A`
  （datacenter-web 域名本地稳定可达），逐日更新（茅台 2026-12-03 为 12.50 亿股）。
  **口径提醒**：这是东财官方命名的"自由流通股"，数值等于无限售 A 股（与 push2 的
  `f85` 流通股本一致），**不是**指数公司剔除大股东/高管后的自由流通口径。
  自由流通值 = 自由流通股 × 现价。该报表仅覆盖 A 股，港股返回空。
* **是否注册制**：优先用东财 push2 的 `f294`（1=是、0=否、-1=不适用）；
  push2 域名会被本地网络间歇性封锁，`f294` 拿不到时按**公开规则**从 F10 的板块与
  上市日期推断：科创板/北交所全部注册制，创业板 2020-08-24 起、主板 2023-02-17 起
  全面注册制。这是交易所制度、不是估算，source 会标注是 push2 还是规则推断。
* **VIE 架构（协议控制架构）**：东财 push2 的 `f295`（1=是、0=否、-1=无数据）。
  这是行情页"创业板特色指标"字段，**多数公司本就是 -1（无数据/不适用）**，
  港股同样不适用。push2 不可达时显示"—（东财 push2 暂不可达）"，不猜测。
* **字段映射来源**：`f294`/`f295` 是从东财行情页 `quote.eastmoney.com/newstatic/build/
  vendor.js` 的字段映射表逆向确认（索引 330/332 → fid f294/f295），并用科创板
  中芯国际（f294=1）、主板茅台（f294=0）、港股腾讯（f294=-1）交叉验证。
* **网络注意**：push2.eastmoney.com 解析到 IPv6 时连接被重置，需强制 IPv4；
  且本地网络会间歇性封锁该域名（WebFetch 服务端网络可达但本地不可达），
  因此必须带降级路径，不能强依赖。
* **代码位置**：`fundamental/services/stock_profile.py` 的 `fetch_em_flags()` /
  `fetch_free_shares()` / `parse_registration_by_rule()`；测试 `tests/test_stock_profile.py`。
