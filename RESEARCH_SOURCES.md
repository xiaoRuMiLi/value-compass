# 互联网研究数据源手册（产品 · 行业研究页）

本文是 value-compass 的**外部互联网研究数据**操作手册：产品页面所需的「生意模式 / 产品结构 / 市场占有率 / 月活下载 / 竞争格局 / 行业趋势 / 国家态度 / 技术专利 / 机构预测」等数据，从哪里取、怎么取、取回后落在哪里、如何标注出处与可信度。

它与现有文档的分工：

- [DATA_PIPELINE.md](DATA_PIPELINE.md)：**结构化财报数据 + PDF 原文归档**的唯一手册（东财 / Tushare / 巨潮 / 披露易）。
- 本文：**财报之外的互联网研究数据**手册（官网 IR、统计部门、数据机构、研报、榜单）。两者互补，不重叠。
- [ARCHITECTURE.md](ARCHITECTURE.md)：分层与 Provider 能力清单（第 6、13 节）。
- [SCHEMA.md](SCHEMA.md)：SQLite 表结构与字段约定。
- [CONVENTIONS.md](CONVENTIONS.md)：命名与开发规范（第 2、3 节）。
- [EXTENDING.md](EXTENDING.md)：4.6 加一张表 / 4.2 加一个新能力。

> 工作约定同全项目：`D:/value-compass`，Windows 用 Git Bash，`PY=.venv/Scripts/python.exe`。
> 数据源 URL 与实证数值采集于 **2026-11-30**，链接可能失效，失效时按本文「采集工作流」重新搜索定位。

---

## 0. 结论先行：落文档还是落数据库

**建议采用「三层分工」，与项目现有的「PDF 原文归档 + 结构化入库 + 缓存摘要」同构，不新造范式：**

| 层 | 落点 | 存什么 | 为什么放这里 | 类比现有机制 |
|---|---|---|---|---|
| ① 目录/手册 | `RESEARCH_SOURCES.md`（本文） | 数据源清单、采集 SOP、可信度规则、目录约定 | 版本可追溯、人可直接审阅、随代码走 | `DATA_PIPELINE.md` |
| ② 证据文档 | `data/research/{code}/{topic}.md` | 整理后的研究摘要 + 原文引文 + 出处 URL + 采集时间 + 可信度 | 内容异构（叙述、口径、政策表述多），关系型列装不下；LLM 需要整段上下文 | `data/documents/` 的 PDF+TXT |
| ③ 结构化事实 | SQLite 新表 `research_facts` | 可比较的**数值/枚举**：MAU、市占率、专利数、行业规模、增速预测……每条带 source_url / source_tier / period / confidence | 要画图、跨公司对比、与财报口径交叉验证；`UNIQUE` 保证幂等 | `extracted_financial_items` |
| ④ 抓取中间态 | `data/cache/research/{code}_{topic}.json` | 搜索结果 / 页面正文原始 payload，带 TTL | 避免反复联网，支持换提示词重抽取而不重爬 | `data/cache/intel/`、`data/cache/research/` |

**一句话**：*目录进 MD，证据进 `data/research/*.md`，可比数值进 `research_facts` 表，原始抓取进 `data/cache/research/`。*

**为什么不全落数据库**：产品/行业研究多为叙述与判断（生意模式、护城河、国家态度），强行塞进关系表会丢掉原文与语境，也不便人工审阅；这与项目「原文落文件、只把归一化事实落库」的既有选择一致。

**为什么不全落文档**：MAU、市占率、行业规模这类数字需要画趋势图、跨公司对比、和财报数据做「质疑式交叉验证」，文档做不到稳定查询。

> ⚠️ 本次先交付①②的**规范 + 手册**，并给出③④的**表结构建议**（见 §6）。`SCHEMA.md` 是封版基线、`research_facts` 属新表，落地前请确认；确认后按 EXTENDING.md 4.6 增表、写 `scripts/collect_research.py`，再跑首批腾讯采集。

---

## 1. 采集工作流（每次执行时按此判定）

### 1.1 先判「搜索」还是「爬取」，默认并行

| 场景 | 方式 | 说明 |
|---|---|---|
| 已知权威静态 URL（公司 IR 年报、统计局公报、伽马/QuestMobile 报告页） | **直接爬取** | 用页面抓取读取正文，命中率最高、可复现 |
| 只知主题不知出处（"腾讯 2025 游戏市占率"） | **互联网搜索** | 先搜索定位候选源，再对 Top 结果逐一抓取正文 |
| 关键指标（市占率、MAU、研发投入） | **搜索 + 爬取并行** | 一路搜索找多方口径，一路抓权威原文；两路结果交叉比对 |
| 同一数字出现多口径 | **以一手源为准** | 优先级见 §1.2，一手与二手冲突时保留两者并标注差异 |

### 1.2 来源权威性分级（决定 confidence）

| 级别 | 来源类型 | 例子 | confidence |
|---|---|---|---|
| A 一手官方 | 公司 IR / 港交所公告 / 政府统计 / 行业协会官方报告 | 腾讯投资者关系页、HKEX 年报、国家统计局公报、中国音数协·伽马数据《中国游戏产业报告》 | `high` |
| B 专业数据机构 | 第三方监测平台，口径透明 | QuestMobile、Sensor Tower、艾瑞咨询、IDC/Canalys | `medium-high` |
| C 二次汇编 | 媒体、报告聚合站转载 | 三个皮匠、网经社、财经媒体转述 | `medium`（须回溯 A/B 源） |
| D 社交/论坛 | 股吧、自媒体 | — | `low`（仅作线索，不落库） |

### 1.3 落地路径与命名

```
data/
  research/
    00700/                      # 股票代码（去后缀）
      business_model.md         # 生意模式与产品
      product_mix.md            # 产品结构 / 地区结构
      competition.md            # 竞争格局与地位
      industry_trend.md         # 行业趋势与空间
      policy_tech.md            # 国家态度 / 技术专利
      _index.md                 # 该股研究索引：各主题更新时间、源清单、缺口
  cache/
    research/
      00700_business_model.json # 原始抓取 payload，带 schema_version/fetched_at/TTL
```

- 每份 `*.md` 顶部用 front-matter 写：`symbol`、`topic`、`captured_at`、`sources`（URL 列表）、`confidence`、`schema_version`。
- 每个数字必须带**出处 URL + 统计口径 + 时间**，无法确认出处的宁可留空并写「未找到可靠来源」，**禁止写 0 或推测值冒充**。
- 同名文件重复采集时覆盖并保留 `captured_at` 历史（追加到文件尾的「更新记录」），与 `backfill_*` 的幂等语义一致。

### 1.4 与财报口径的交叉验证（沿用「反讥/质疑式」方法）

每个第三方数字入库或入文前，做一次对账：

1. **同源对账**：第三方数字与财报原文（已有 `data/documents/` + narrative）是否一致？例：伽马数据称腾讯 2025 游戏收入 2416 亿（本土 1642 亿 +18%、国际 774 亿 +33%），须与腾讯年报分部收入核对。
2. **口径差异标注**：微信「合并月活 14.18 亿」（腾讯 IR，含 WeChat）与「App 独立月活 11.25 亿」（QuestMobile）并不矛盾，是口径不同，必须并列标注，不可取其一。
3. **趋势背离预警**：若第三方称行业高增长而公司财报该分部增长停滞，在摘要里写明「背离」并列出可能原因（份额流失 / 口径差 / 统计滞后）。

---

## 2. 数据源总表（按产品页 16 个关注维度映射）

> 标注：① A 股 ② 港股 ③ 互联网/中概；「已有」= 项目现有 provider 已覆盖，无需互联网补充。

| # | 研究维度 | 首选源 | 备选源 | 方式 | 级别 | 适用 | 可结构化 |
|---|---|---|---|---|---|---|:---:|
| 1 | 生产产品还是服务 / 生意模式 | 公司 IR 年报「业务回顾」、招股书 | 券商研报（已有 research provider） | 爬取 | A | ①②③ | 否 |
| 2 | 如何挣钱 / 对抗竞争 | 财报原文（已有）、机构调研（已有 survey provider） | 行业研报（已有 industry_research provider） | 已有+爬取 | A | ①②③ | 否 |
| 3 | 差异化 / 生态 / 行业地位 | QuestMobile 年度大报告、艾瑞行业报告 | 公司 IR「历史运营数据」 | 爬取 | A/B | ③为主 | 部分 |
| 4 | 营销渠道 / 投入产出 | 财报营销服务收入（已有）、艾瑞《互联网营销市场研究报告》 | QuestMobile 媒介时长榜 | 爬取 | A/B | ③为主 | 是 |
| 5 | 专利墙 | 国家知识产权局、企查查/智慧芽、润桐 RainPat | 全国工商联「民营企业发明专利 500 家」 | 搜索+爬取 | A/B | ①②③ | 是 |
| 6 | 主打产品 / 产品线 / 市占率 | 伽马数据《中国游戏产业报告》、Sensor Tower、公司 IR | IDC / Canalys、App Store 榜单 | 搜索+爬取 | A/B | ①②③ | 是 |
| 7 | 月活 / 下载量 | 公司 IR 经营数据（最权威）、QuestMobile、Sensor Tower | data.ai / 七麦 | 爬取 | A/B | ③为主 | 是 |
| 8 | 竞争对手 / 对比数据 | 各公司财报（已有）、QuestMobile 大厂流量榜 | 行业研报（已有） | 爬取 | A/B | ①②③ | 是 |
| 9 | 财报中的竞争地位表述 | `data/documents/` 财报原文 + narrative | 业绩演示材料（IR PPT） | 已有 | A | ①②③ | 否 |
| 10 | 产品构成 / 占比 / 毛利率 | 东财主营构成（已有 `revenue_composition`）、财报分部 | 艾瑞产品结构图 | 已有+爬取 | A | ①②③ | 是 |
| 11 | 行业结构 / 趋势 / 长坡厚雪 | 艾瑞、伽马数据、中国信通院、国家统计局 | 券商行业研报（已有） | 搜索+爬取 | A/B | ①②③ | 是 |
| 12 | 国家态度 / 官方行业报告 | 国家统计局统计公报、工信部运行报告、行业主管部门 | 新华社/央视政策报道 | 爬取 | A | ①②③ | 部分 |
| 13 | 地区占比 / 国际化进度 | 东财主营构成（region，已有）、财报分部 | 公司 IR 地区披露 | 已有+爬取 | A | ①②③ | 是 |
| 14 | 技术实力 / 不可模仿优势 | 财报研发开支（已有）、专利数据（见 #5） | 全国工商联研发投入榜、WIPO | 爬取 | A/B | ①②③ | 是 |
| 15 | 投研机构增长预测 | 已有 `consensus_estimates` / `earnings_forecasts` + 研报（已有） | 艾瑞/CAGR 预测值 | 已有+爬取 | B | ①②③ | 是 |
| 16 | 受众人群 / 结构 | QuestMobile 用户结构报告、CNNIC 统计报告 | 艾瑞消费者调研 | 爬取 | A/B | ③为主 | 是 |

「已有」类优先复用现有 provider，不重复造源；互联网补充只填现有 provider 覆盖不到的维度。

---

## 3. 已验证源清单（真实 URL + 实证数据点，2026-11-30）

### 3.1 一手官方（A）

| 源 | URL | 提供 | 实证数据点 |
|---|---|---|---|
| 腾讯投资者关系 | https://www.tencent.com/zh-cn/investors.html | 年报 / 中报 / 业绩公告 / 演示 / 历史运营数据 | 2025 年报：微信及 WeChat 合并月活 **1,418 百万**（+2% YoY）、QQ 移动月活 **508 百万**（-3%）、收费增值服务订阅会员 **267 百万**（+2%） |
| 腾讯 2025 年度业绩公告（PDF） | https://static.www.tencent.com/uploads/2026/03/18/559e5d480a4411165e6c7367d61fefbd.pdf | 分部收入、业务回顾、经营数据 | 金融科技及企业服务收入 **2,294 亿元**（+8%）；视频号总用户时长 +20% 以上；国际市场游戏年收入破 **100 亿美元** |
| 腾讯 2025 年报（PDF） | https://static.www.tencent.com/uploads/2026/04/09/5c38a9ec3c5695da42c1534d63e4be0b.pdf | 完整分部、财务、经营数据 | 归母盈利 **2,248.42 亿元**（+16%）；非 IFRS 归母 **2,596.26 亿元**（+17%） |
| 香港交易所披露易 | https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0318/2026031800389_c.pdf | 港股法定公告原文 | 与 IR 业绩一致，可作交叉验证一手源 |
| 国家统计局 2025 统计公报 | https://www.stats.gov.cn/xxgk/sjfb/tjgb2020/202602/t20260228_1962662.html | 行业规模、网民、软件业收入 | 软件业务收入 **154,831 亿元**（+13.2%）；互联网上网人数 **11.25 亿**，普及率 **80.1%** |
| 工信部 / 央视转述 | https://news.cctv.com/2026/01/31/ARTIvZcinspAPBltarsIFjRs260131.shtml | 软件业分领域运行 | 云计算大数据 **16,230 亿元**（+13.6%）；集成电路设计 +18.9% |
| 中国音数协·伽马数据《2025 中国游戏产业报告》 | https://baike.baidu.com/item/2025年中国游戏产业报告/67101368 | 游戏行业规模、用户、出海、格局 | 国内实销 **3,507.89 亿元**（+7.68%）、用户 **6.83 亿**、自研海外 **204.55 亿美元**（+10.23%）、小游戏 **535.35 亿元**（+34.39%） |

### 3.2 专业数据机构（B）

| 源 | URL | 提供 | 实证数据点 |
|---|---|---|---|
| QuestMobile 2025 年度大报告 | https://www.questmobile.com.cn/research/report/2031215896219979777 | 月活、时长、大厂流量、用户结构 | 全网月活 **12.76 亿**；腾讯/抖音/阿里企业流量均超 **12 亿**；腾讯总用户 **12.75 亿**（+1.5%）、抖音 **12.40 亿**（+11.9%）、阿里 **12.38 亿**（+3.7%） |
| QuestMobile 月活 TOP30（新浪转载） | https://www.sina.cn/news/detail/5275421408495804.html | 单 App 月活 | 微信 **11.25 亿**、抖音 **9.74 亿**、支付宝 **9.69 亿**、淘宝 **9.62 亿** |
| Sensor Tower 全球手游榜 | https://sensortower.com/zh-CN/blog/top-10-worldwide-mobile-games-by-revenue-and-downloads-in-april-2025-CN | 手游收入/下载榜、发行商排名 | 《王者荣耀》2025/4 全球手游收入榜首；2025 全年腾讯发行商收入 **87.5 亿美元**、下载 **14.1 亿次**（C 源转述，待回溯官方） |
| 艾瑞咨询《2025 互联网营销市场研究报告》 | https://www.iresearch.com.cn/Detail/report?id=4706&isfree=0 | 广告市场规模、结构、消费者洞察 | 2023 网络广告 **11,317 亿元**（+12.4%）；2019–2026 CAGR 约 **15%/9.7%**（预测，B 级） |
| 润桐 RainPat 专利检索 | https://www.rainpat.com/phbhtml/68e8744b8b2d3c6b984ebf5f.html?t=20251203040616430166 | 企业发明授权量排行 | 2025/8 腾讯科技（深圳）发明授权 **418 件**（第 1，平台估算，标 C 级） |

### 3.3 二次汇编（C，仅作线索，须回溯）

| 源 | URL | 用途 |
|---|---|---|
| 三个皮匠报告 | https://www.sgpjbg.com.cn/searchtag/27330086.html | 快速找报告标题与摘要，再回溯 A/B 原文 |
| 网经社 | https://www.100ec.cn/detail--6648365.html | 艾瑞报告全文转载，供定位 |
| 央广网 / 国际在线（全国工商联榜单转述） | https://www.cnr.cn/tech/techph/20260922/t20260922_527821348.shtml | 腾讯 2025 研发投入 **857.5 亿元**、专利公开 **9.8 万件** / 授权 **5.5 万件**（截至 2026-06） |

> 注：C 源数字**不直接落库**，只作检索线索；落库前必须在 A/B 源找到同一数字并改记 A/B 出处。

---

## 4. 腾讯实证样例（首批采集的示范，已按本文口径整理）

> 采集于 2026-11-30；下面每个数字都带出处与口径，可直接作为 `data/research/00700/*.md` 的内容骨架。

### 4.1 用户规模（口径必须并列，不可取其一）

| 指标 | 数值 | 时点 | 口径 | 出处 |
|---|---|---|---|---|
| 微信及 WeChat 合并月活 | 14.49 亿 | 2026-09-30 | 合并账户，含 WeChat | 腾讯 2026 三季报（A） |
| 微信 App 独立月活 | 11.25 亿 | 2025-12 | QuestMobile 单 App 口径 | QuestMobile TOP30（B） |
| 腾讯集团总用户规模 | 12.75 亿 | 2025-12 | 去重跨 App 企业流量 | QuestMobile 年度大报告（B） |
| QQ 移动月活 | 5.33 亿 | 2026-09-30 | 移动终端 | 腾讯 2026 三季报（A） |

**质疑式结论**：三个月活数字差异源于口径（合并账户 / 单 App / 去重集团），不可直接比较趋势；页面展示时须并列口径标签。

**历史序列与预测（已采集落地）**：合并月活 2018Q1–2026Q3 共 35 个季度、QQ 与付费会员 2021Q1–2026Q3 完整序列，见
`data/research/00700/mau_history.md`（报告）+ `mau_history.json`（结构化数据）+ `scratch/forecast_wechat_mau.py`（可复算）。
Logistic 饱和拟合 K≈16.0 亿（R²=0.9957），2030 年预测区间 15.2–16.0 亿；**用户数已触顶，占比须先定口径——单 App 渗透率已≈100%**。

### 4.2 游戏业务与竞争格局

- 行业：2025 国内游戏实销 3,507.89 亿元（+7.68%），用户 6.83 亿（+1.35%）——伽马数据（A）。
- 公司：腾讯 2025 游戏收入 2,416 亿元（本土 1,642 亿 +18% / 国际 774 亿 +33%），自研份额 55.1%，CR2 76.1%（C 源转述伽马数据，**待与腾讯年报分部核对**）。
- 全球：Sensor Tower 称腾讯 2025 全球手游发行商收入与下载双第一（87.5 亿美元 / 14.1 亿次，C 源，待回溯官方）。

### 4.3 技术 / 专利

- 研发投入 857.5 亿元、资本开支 792 亿元（2025，全国工商联榜单转述，C）。
- 专利申请公开超 9.8 万件、授权超 5.5 万件（截至 2026-06，C）；与腾讯法务公开表述「申请 9.1 万、授权 5 万」（较早时点）并存，标注时点差。

---

## 5. 可信度与写入规则（铁律）

1. **缺数不写 0**：找不到可靠来源就留空，写「未找到可靠来源」，禁止推测值。
2. **出处三要素**：source_url + 统计口径 + 时点，缺一不可；无出处的数字不进 `research_facts`。
3. **级别决定 confidence**：A→`high`，B→`medium-high`，C→`medium` 且必须回溯，D→不落库。
4. **口径并列**：同一指标多口径（如 14.18 亿 vs 11.25 亿）并列展示并标口径，不合并、不覆盖。
5. **幂等**：`research_facts` 用 `UNIQUE(stock_id, topic, metric, period, source_url)`；重复采集覆盖不新增。
6. **交叉验证**：入文/入表前执行 §1.4 三步对账，发现背离写入摘要的「疑点」段。
7. **缓存 TTL**：原始抓取 JSON 带 `fetched_at` 与 TTL（建议研报类 7 天、行业数据 30 天、政策/统计 90 天），过期重取但不丢历史。

---

## 6. `research_facts` 表结构（已落地，schema v10）

已按 SCHEMA.md 通用约定落地，完整字段定义见 [SCHEMA.md](SCHEMA.md) 的 `research_facts` 节。
相对初稿增加三列，均为本批数据所需：

| 新增列 | 用途 |
|---|---|
| `value_num REAL` | `value` 保留原文文本以容纳枚举/口径差异，数值副本供绘图与计算 |
| `kind TEXT` | `observed` / `forecast` / `derived`，预测绝不冒充已披露事实 |
| `scenario TEXT` | Logistic / 线性等多情景并列，纳入唯一键，避免互相覆盖 |

唯一键：`(stock_id, topic, metric, period, source_url, scenario)`。
`stock_id` 允许为空，用于行业/市场级事实；幂等由 repository 的 UPDATE-then-INSERT 保证
（SQLite UNIQUE 不约束 NULL，ON CONFLICT 无法命中）。

已接线的组件：

- `fundamental/storage/db.py`：`SCHEMA_VERSION = 10`，含旧库迁移（9→10）。
- `fundamental/models.py`：`ResearchFact` 数据类 + 来源级别/事实类型/可信度枚举。
- `scripts/collect_research.py`：`--symbol --topic --json`，把结构化 JSON 逐条入库；
  缺失来源直接抛错，不写假值。新增主题时在 `TOPIC_FILES` 登记文件名。
- `fundamental/web/routes/api.py`：`/api/stock/{symbol}/research-facts?topic=`，返回
  历史序列 + 多情景预测 + 出处清单的聚合 DTO。
- `pages/products.html` / `static/js/products.js` / `static/css/research.css`：
  用户规模历史与情景预测图 + 同比卡片 + 来源表；无数据时显示「未找到可靠来源」。

首批已导入：腾讯 `00700.HK` / `user_metrics_history` 共 93 条（81 已披露 + 12 预测）。
随后扩展为多主题批量采集（business_model / ecosystem / competition / industry_trend / policy_tech），
`collect_research.py --all` 一次导入全部主题，共 147 条外部源事实。

---

## 7. 第二条链路：LLM 从财报原文抽取（与互联网源并行）

互联网源给「第三方视角的结构化数值」，但生意模式 / 产品线 / 竞争地位 / 行业展望这类
叙述型事实，公司年报的 MD&A 才是最权威的一手来源。因此新建一条**并行链路**：

| 维度 | 互联网源（链路一） | LLM 财报抽取（链路二） |
|---|---|---|
| 数据来源 | 搜索 / 权威页面爬取 | 已归档的公司年报 PDF→TXT |
| topic | business_model 等 6 个 | `report_extracted` |
| 值形态 | 数值为主，可绘图 | 叙述事实 + 逐字引文，不绘图 |
| source_tier | A/B/C 按来源定 | 固定 A（一手财报） |
| confidence | 由来源级别映射 | LLM 抽取确定度（high/medium-high/medium），与来源级别解耦 |
| 写入脚本 | `scripts/collect_research.py` | `scripts/extract_report_research.py` |

**防幻觉三道闸**（任不过即剔除，绝不写假事实）：
1. 引文逐字核验：模型给的 `quote` 必须忽略空白后能在归档原文原样定位（复用 `_quote_verified`）。
2. claim 数字校验：`claim` 中每个阿拉伯数字都必须在 `quote` 中出现，防模型凭空造数。
3. 维度白名单：`dimension` 必须是 9 个预置维度之一，否则剔除。

实现组件：
- `prompts/research_report_extract.md`：抽取提示词（9 维度 + 可信度三档定义 + 严格 JSON 输出）。
- `fundamental/services/research_report_extract.py`：取近 N 份年报 → 分段 → LLM 逐段抽取 →
  三道闸 → 按「维度+引文指纹」去重 → 按文档指纹缓存。降级不阻断。
- `scripts/extract_report_research.py`：抽取并落盘 `data/research/<code>/report_extracted.json` +
  入库；`--from-cache` 可只重导入不调 LLM。
- `POST /api/stock/{symbol}/research-extract`：`force=false` 缓存优先（年报未变则秒回），
  `force=true` 强制重抽；页面按钮默认走缓存。
- `pages/company-research.html` + `static/js/company-research.js`：独立「产品·行业研究页」，
  两条链路同页分板块展示；研报抽取事实按 9 维度折叠，每条可展开看引文与可信度。

腾讯样板已抽取：3 份年报（2025/2024/2023）→ 74 条事实，9 维度全覆盖，
63 条 high / 11 条 medium。结果在 `data/research/00700/report_extracted.json`。
**A 股同样适用**：把 `symbol` 换成 `600519.SH` 等即可，链路由 `documents` 表驱动，不区分市场。

---

## 8. 第三条链路：产品线分部数据（收入/毛利/占比历史）

用户反馈研究页看不到「各产品线收入占比、历史增长、毛利率与利润占比」。这条链路补上，
数据源是**年报分部报告原文表格**（比 LLM 抽取更确定——直接解析数字，无模型参与）。

**口径铁律（关键）**：腾讯年报只披露分部收入与毛利，**不披露分部经营利润/净利润**
（销售/管理/研发费用不分摊到分部）。因此：
- 收入占比、毛利率 = 年报披露原值或现算，与年报披露值核对一致；
- **「利润占比」只能用毛利占比近似**，页面明确标注，绝不编造分部净利润。

实现组件：
- `fundamental/services/segment_extract.py`：解析两种年报版式——2023+ 纵向表（分部收入→毛利，
  同表披露两年）、2020-2022 横向表（分部收入+占收入百分比即毛利率）；逐年解析并用
  「2025 年报上年列 == 2024 年报当年列」交叉校验。
- `scripts/collect_segments.py`：落盘 `data/research/00700/segment_history.json` + `.md`，
  导入 `research_facts`（topic=`segment_history`，35 条：5 分部 × 7 年）。
- `research_dashboard.py` 新增 `segment_history` + `segment_note` 字段；
  研究页六图：收入占比饼、利润贡献占比饼（毛利口径）、**收入贡献占比历史走势**、
  **利润贡献占比历史走势**（后两者为 100% 堆叠面积图，看各产品线份额此消彼长）、
  收入历史曲线、毛利率走势，带年份切换与来源标注。
  - 措辞口径：页面统一用"利润贡献占比"并在括号标注"毛利口径"，避免用户误以为存在分部净利润口径；
    `segment_note` 明确腾讯不披露分部经营利润/净利润，毛利是最细可得利润口径。

腾讯样板：2019–2025 七年 × 5 分部。洞察——增值服务收入占比 53%→49% 但毛利占比 63%→52.6%，
金融科技及企服毛利占比 16%→27.6%（毛利率 27%→51%），利润结构向金融科技迁移。

---

## 9. 第四条链路：LLM 产品与行业深度解读（数据消费层）

前三条链路负责「采集与抽取」，本链路负责「消费」——把研究页全量数据喂给 LLM，输出一针见血的产品与行业判断。

- `prompts/research_interpret.md`：铁律（只用给定数据、每个判断可回溯到依据、口径诚实、区分公司自述与第三方、敢指出不利信号、不给投资建议）+ 严格 JSON 输出格式（one_liner / product_view / industry_view / sharp_risks / data_gaps）。
- `fundamental/services/research_interpret.py`：
  - `_build_context()` 把 dashboard 全量数据渲染成紧凑上下文——六大数值主题 + 产品线分部 7 年 × 5 分部 + 财报抽取事实（claim + 逐字引文截断）+ 交叉验证 + 数字冲突 + 口径说明，约 1.8 万字符。
  - 缓存按 **dashboard 数据指纹**（内容 SHA1，不含抓取时间）失效，落 `data/cache/research_interpret/`；无 live LLM 或失败时降级返回明确 note，不阻断页面。
  - `GET /api/stock/{symbol}/research-interpret` 只读缓存（首屏不调模型）；`POST ...?force=true` 强制重跑。
- 财报引文跳转：`research_dashboard.py` 按「报告期 + doc_type=annual_report」反查 `documents.id`，给每条 `report_facts` 补 `doc_id`；前端引文展开区生成 `/document?symbol=X&doc=<id>&q=<引文>&mode=pdf`，阅读器精确跳到对应财报并高亮引文。不改数据库 schema。
- **已知数据质量隐患**：部分数值主题（ai_creative_supply / rd_spend / hunyuan_version 等）在导入时共用了同一来源（上海证券报·游戏版号），是 `collect_research.py` 按主题首来源匹配的历史bug。不影响解读（prompt 铁律只用数字），但回溯来源时需修正。

---

## 9.1 第五条链路：LLM 生意模式业务树拆解（「生意模式与收入结构」板块）

用户反馈「公司靠什么挣钱」板块只有收入占比与指标卡，希望用 LLM 把业务拆细——
如企业服务里的腾讯云、商家技术服务费分别怎么挣钱、发展势头如何。本链路与第 9 节
「产品与行业综合解读」互补：后者输出 6 大块综合判断，本链路专做**结构化的业务树**。

- `prompts/business_tree.md`：铁律（只用给定数据、每个子业务的 claim 必须挂引用编号、
  数字必须来自引用、按「分部→子业务→变现方式」拆到最细、区分生意模式与发展势头、
  口径诚实（利润用毛利口径近似）、不给投资建议）+ 严格 JSON 输出（one_liner / segments[].children[] / cross_checks / sharp_risks / data_gaps）。
- `fundamental/services/business_tree.py`：
  - `build_context()` 给每条数值指标编号 `M1..Mn`、每条财报引文编号 `F1..Fn`，并返回
    「编号→源数据」映射（供白名单校验与前端还原引文/指标）；分部历史表与交叉验证作为
    拆分骨架一并进上下文（约 2.2 万字符）。
  - **引用编号白名单**：`_sanitize_content()` 只保留真实存在的 M/F 编号，模型编造的编号
    一律剔除（延续防幻觉三闸思路，业务树的「数字可回溯」由编号+源数据映射保证）。
  - 缓存按 dashboard 内容指纹失效，落 `data/cache/business_tree/`；无 live LLM 或失败降级返回 note，不阻断页面。
  - `GET /api/stock/{symbol}/business-tree` 只读缓存（首屏不调模型）；`POST ...?force=true` 强制重跑。
- 页面：研究页「生意模式与收入结构」板块新增「LLM 业务树拆解」区——分部可折叠，
  每子业务列出生意模式/发展势头；依据编号展开即显示 claim + 逐字引文（财报引文附
  「跳到财报」高亮链接，复用第 9 节 doc_id 反查），风险与数据缺口单独成块。
- 腾讯样板：4 分部、17 子业务（含腾讯云、商家技术服务费、视频号广告、搜一搜广告、
  理财/消费贷/商业支付等），84 个可展开引用；全部数字可溯源（唯一换算项
  4.0 亿 = 400 百万，合法单位换算）。结果缓存于 `data/cache/business_tree/00700.json`。

---

## 10. 待办 / 扩展

- [x] 确认表结构与页面落点（最终：独立 `pages/company-research.html`，两条链路并行）。
- [x] 落地 `research_facts` 表 + `ResearchFact` 模型 + 采集脚本 + API。
- [x] 落地第二条链路：LLM 财报抽取 + 三道闸 + 缓存 + 独立研究页（腾讯样板 74 条）。
- [x] 落地第三条链路：产品线分部数据四视图（腾讯 2019–2025，35 条）。
- [x] 落地第四条链路：LLM 产品与行业解读 + 财报引文跳转阅读器 + 两张堆叠走势图柔和配色。
- [x] 落地第五条链路：LLM 生意模式业务树拆解（分部→子业务，引用编号白名单 + 财报跳转）。
- [ ] 跑首批腾讯全维度采集，产出 `data/research/00700/*.md`（已先完成用户规模一节）。
- [ ] 回溯 §4 中 C 源数字到 A/B 源（游戏份额、研发投入、专利数、Sensor Tower 发行商收入）。
- [ ] 补齐 A 股样例（如贵州茅台：渠道 / 产品结构 / 行业趋势走已有 provider + 统计局 + 艾瑞）。
- [ ] 对同一维度做「财报自述 vs 第三方数据」的自动对立呈现（研究页已有交叉验证框架，可扩展）。
