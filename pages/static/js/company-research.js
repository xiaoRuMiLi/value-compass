(function () {
  const symbol = new URLSearchParams(window.location.search).get("symbol") || "00700.HK";
  const { getJSON, postJSON } = window.VC;

  // metric → 中文标签（未登记的显示原名，不隐藏数据）
  const LABELS = {
    revenue_total: "总收入", revenue_vas: "增值服务收入", revenue_marketing: "营销服务收入",
    revenue_fintech: "金融科技及企业服务收入", revenue_other: "其他收入",
    game_domestic: "本土游戏收入", game_intl: "国际市场游戏收入", game_revenue_tencent: "腾讯游戏收入",
    rd_spend: "研发投入", capex: "资本开支", fcf: "自由现金流", buyback_hkd: "回购金额",
    wechat_combined_mau: "微信及WeChat合并月活", qq_mobile_mau: "QQ移动月活",
    fee_vas_subscriptions: "收费增值服务会员", game_licenses: "游戏版号发放数",
    game_licenses_2022: "版号数(2022)", game_licenses_2024: "版号数(2024)",
    game_licenses_domestic: "国产版号数", game_market_cn: "国内游戏市场规模",
    netizens: "网民规模", license_yoy: "版号同比", rd_efficiency: "研发效率",
    ai_creative_supply: "AI创意供给倍数", hunyuan_version: "混元版本",
    ai_miniapp_devs: "AI小程序开发者", ai_npc_dau: "AI NPC日活", ai_npc_users: "AI NPC用户",
    iaa_game_mau: "IAA小游戏月活", app_mau_wechat: "微信App月活", app_mau_alipay: "支付宝App月活",
    app_mau_douyin: "抖音App月活", app_mau_taobao: "淘宝App月活",
    // 阿里指标
    ali_88vip_members: "88VIP会员数", cloud_share_gartner_iaas: "阿里云IaaS份额(Gartner)",
    cloud_share_omdia_infra: "阿里云基础设施份额(Omdia)", cloud_share_boyan_allcloud: "阿里云全口径份额(博研)",
    ali_ai_product_revenue_quarterly_yi: "AI产品季度收入", ali_ai_revenue_arr_yi: "AI产品年化收入(ARR)",
    ali_cloud_external_growth_q4: "云外部收入增速",
    // 小米：用户规模 / 生态变现
    global_mau: "全球月活", aiot_devices: "AIoT连接设备", five_plus_device_users: "5件及以上设备用户",
    xiaoai_mau: "小爱同学月活", tv_mau: "智能电视月活", mijia_mau: "米家APP月活",
    ad_revenue: "广告收入（全年）", ad_revenue_q3: "广告收入（Q3单季）",
    overseas_internet_revenue: "境外互联网收入（全年）", overseas_internet_revenue_q3: "境外互联网收入（Q3单季）",
    overseas_internet_share: "境外互联网收入占比",
    // 小米：生意模式（年度 / 单季分列，口径不可混）
    revenue_phone_aiot: "手机×AIoT收入（全年）", revenue_auto: "汽车等创新业务收入（全年）",
    revenue_phone: "智能手机收入（全年）", revenue_iot: "IoT收入（全年）",
    revenue_internet: "互联网服务收入（全年）", adj_net_profit: "经调整净利润（全年）",
    gross_margin_total: "整体毛利率",
    revenue_phone_aiot_q3: "手机×AIoT收入（Q3单季）", revenue_auto_q3: "汽车等创新业务收入（Q3单季）",
    adj_net_profit_q3: "经调整净利润（Q3单季）", gross_margin_phone_aiot_q3: "手机×AIoT毛利率（Q3单季）",
    // 小米：竞争 / 研发
    global_share_idc: "IDC全球份额（年度）", global_share_omdia: "Omdia全球份额（年度）",
    global_share_omdia_q3: "Omdia全球份额（Q3单季）", china_share: "中国份额（年度）",
    high_end_share_cn: "国内高端机占比", global_rank: "全球出货排名",
    rd_spend_q3: "研发开支（Q3单季）", rd_9m_2026: "研发开支（前9月累计）",
    // 贵州茅台：产品结构 / 渠道 / i茅台生态
    revenue_maotai: "茅台酒收入（全年）", revenue_series_liquor: "其他系列酒收入（全年）",
    revenue_direct: "直销收入（全年）", revenue_wholesale: "批发代理收入（全年）",
    revenue_imoutai: "i茅台收入（全年）", gross_margin_maotai: "茅台酒毛利率",
    gross_margin_series: "系列酒毛利率", maotai_share_2025: "茅台酒占酒类收入比",
    revenue_maotai_2026q1: "茅台酒收入（Q1单季）", revenue_series_2026q1: "系列酒收入（Q1单季）",
    direct_share_2026q1: "直销占比（Q1）", revenue_imoutai_2026q1: "i茅台收入（Q1单季）",
    revenue_imoutai_2026h1: "i茅台收入（H1半年）", imoutai_share_2026h1: "i茅台收入占比（H1）",
    revenue_direct_2026h1: "直销收入（2026H1）", revenue_wholesale_2026h1: "批发代理收入（H1半年）",
    imoutai_registered_users: "i茅台累计注册用户", imoutai_new_users_2026: "i茅台年内新增用户",
    imoutai_mau: "i茅台月活", imoutai_orders_2026: "i茅台成交订单",
    imoutai_young_share: "i茅台35岁以下用户占比", imoutai_mid_share: "i茅台35-45岁用户占比",
    domestic_dealers: "国内经销商", overseas_dealers: "国外经销商", domestic_dealers_2026q1: "国内经销商（Q1）",
    revenue_overseas: "国外市场收入", countries_covered: "覆盖国家和地区",
    southeast_asia_growth: "东南亚销量增速", duty_free_growth: "免税渠道销量增速",
    revenue_moutai_2025: "茅台营业收入（2025）", listed_revenue_share_2025: "占上市酒企营收比（2025）",
    listed_profit_share_2025: "占上市酒企净利比（2025）", listed_profit_share_2026h1: "占上市酒企净利比（2026H1）",
    top5_revenue_share_2025: "CR5营收占比（2025）", top6_profit_share_2025: "前六酒企利润占比（2025）",
    batch_price_feitian_loose_2026h1: "飞天散瓶批价", batch_price_feitian_box_2026h1: "飞天原箱批价",
    retail_price_feitian_2026: "飞天自营零售价", contract_price_feitian_2026: "飞天销售合同价",
    government_consumption_share_2025: "政务消费占比", gift_scene_weak_share: "礼赠场景减少企业占比",
    rational_consumption_share: "理性消费企业占比", brand_value_usd_2026: "品牌价值（亿美元）",
    export_countries_2026: "出口覆盖国家数",
    baijiu_output_yoy_2025: "产量同比", baijiu_enterprise_count_2025: "规上企业数",
    industry_revenue_2025: "行业销售收入", industry_profit_2025: "行业利润总额",
    industry_revenue_yoy_2025: "行业收入同比",
    industry_profit_yoy_2025: "行业利润同比", listed_revenue_yoy_2025: "上市酒企营收同比",
    listed_profit_yoy_2025: "上市酒企净利同比", output_yoy_2026h1: "产量同比（2026H1）",
    listed_profit_yoy_2026h1: "上市酒企净利同比（2026H1）", inventory_turnover_days_2025: "存货周转天数",
    price_inversion_share_2026h1: "价格倒挂经销商占比", instant_retail_market_2025: "即时零售市场规模",
    // 五粮液：产品 / 渠道 / 产能 / 研发
    revenue_wly_brand: "五粮液产品收入（全年）", revenue_other_liquor: "其他酒产品收入（全年）",
    revenue_liquor: "酒类收入（全年）", revenue_nonliquor: "非酒类产品收入（全年）",
    revenue_distributor: "经销模式收入（全年）",
    gross_margin_wly: "五粮液产品毛利率", gross_margin_other_liquor: "其他酒产品毛利率",
    gross_margin_liquor: "酒类毛利率", gross_margin_distributor: "经销模式毛利率",
    gross_margin_direct: "直销模式毛利率",
    net_profit_2025: "归母净利润（2025）", net_profit_2026h1: "归母净利润（2026H1）",
    net_profit_2026q3: "归母净利润（2026Q3累计）", net_profit_yoy_2026h1: "归母净利同比（2026H1）",
    revenue_total_2026h1: "营业总收入（2026H1）", revenue_total_2026q3: "营业总收入（2026Q3累计）",
    revenue_wly_brand_2026h1: "五粮液产品收入（2026H1）", revenue_other_liquor_2026h1: "其他酒产品收入（2026H1）",
    revenue_liquor_2026h1: "酒类收入（2026H1）", revenue_nonliquor_2026h1: "非酒类产品收入（2026H1）",
    revenue_distributor_2026h1: "经销模式收入（2026H1）",
    gross_margin_wly_2026h1: "五粮液产品毛利率（2026H1）", gross_margin_other_liquor_2026h1: "其他酒产品毛利率（2026H1）",
    gross_margin_liquor_2026h1: "酒类毛利率（2026H1）", gross_margin_distributor_2026h1: "经销模式毛利率（2026H1）",
    gross_margin_direct_2026h1: "直销模式毛利率（2026H1）",
    yoy_wly_2026h1: "营业总收入同比（2026H1）", revenue_yoy_2026q3: "营业总收入同比（2026Q3累计）",
    net_profit_yoy_2026q3: "归母净利同比（2026Q3累计）",
    top5_customer_revenue: "前五大客户销售额（2025）", top5_customer_share: "前五大客户占比（2025）",
    top5_dealer_revenue_2026h1: "前五大经销商销售额（2026H1）", top5_dealer_share_2026h1: "前五大经销商占比（2026H1）",
    top5_dealer_revenue_2024: "前五大经销商销售额（2024）", top5_dealer_share_2024: "前五大经销商占比（2024）",
    rd_intensity: "研发投入占收入比", rd_staff: "研发人员数",
    sales_volume: "酒类销售量", production_volume: "酒类生产量", inventory_finished: "成品酒期末库存",
    capacity_design: "设计年产能", capacity_actual: "全年实际产能", dividend_per_10sh: "每10股现金红利",
    // 五粮液：同业与集中度（19 家 A 股白酒Ⅱ，东财口径现算）
    revenue_2026h1_maotai: "贵州茅台营收（2026H1）", revenue_2026h1_fenjiu: "山西汾酒营收（2026H1）",
    revenue_2026h1_yanghe: "洋河股份营收（2026H1）", revenue_2026h1_luzhou: "泸州老窖营收（2026H1）",
    revenue_2026h1_gujing: "古井贡酒营收（2026H1）",
    listed_revenue_2026h1: "19家上市酒企营收合计（2026H1）", listed_net_profit_2026h1: "19家上市酒企净利合计（2026H1）",
    listed_revenue_yoy_2026h1: "19家上市酒企营收同比（2026H1）", listed_net_profit_yoy_2026h1: "19家上市酒企净利同比（2026H1）",
    listed_revenue_yoy_2026q3: "19家上市酒企营收同比（2026Q3累计）", listed_net_profit_yoy_2026q3: "19家上市酒企净利同比（2026Q3累计）",
    top5_share_2026h1: "TOP5营收占比（2026H1）", top5_profit_share_2026h1: "TOP5净利占比（2026H1）",
    top5_share_2025: "TOP5营收占比（2025）", top5_profit_share_2025: "TOP5净利占比（2025）",
    wly_share_of_listed_2026h1: "五粮液占19家营收比（2026H1）", wly_share_of_listed_2025: "五粮液占19家营收比（2025）",
    wly_profit_share_of_listed_2026h1: "五粮液占19家净利比（2026H1）", wly_profit_share_of_listed_2025: "五粮液占19家净利比（2025）",
    // 行业与政策
    baijiu_output_2025: "规上白酒产量（2025）", baijiu_output_2016: "规上白酒产量（2016峰值）",
    liquor_cpi_yoy_2025: "酒类消费价格指数同比（2025）",
    consumption_tax_ad_valorem: "白酒消费税从价税率", consumption_tax_specific: "白酒消费税从量税额",
    liquor_circulation_enterprises: "酒类流通企业数",
    // 渠道规模
    dealers_wly: "五粮液经销商数", dealers_nongxiang: "五粮浓香经销商数",
    dealers_total: "经销商合计", stores: "专卖店数量",
  };
  const DIM_LABELS = {
    business_model: "生意模式", product_mix: "产品与产品线", ecosystem: "生态与入口",
    channel: "渠道与营销", tech_patent: "技术与专利", competition: "竞争地位",
    industry_trend: "行业趋势", policy: "政策环境", geography: "地区结构",
  };
  // 产品线配色/标签按标的定义；未登记的标的从 API 的 segment_labels 动态补，key 名兜底显示。
  const _SEG_PRESETS = {
    "00700.HK": {
      labels: { vas: "增值服务", marketing: "营销服务", fintech: "金融科技及企业服务", other: "其他", total: "合计" },
      order: ["vas", "marketing", "fintech", "other"],
      colors: { vas: "#2563eb", marketing: "#7c3aed", fintech: "#0891b2", other: "#d97706" },
      soft: { vas: "#5b83c4", marketing: "#9563b0", fintech: "#3f9c8f", other: "#e0a04c" },
    },
    "000858.SZ": {
      labels: { wly: "五粮液产品", other_liquor: "其他酒产品", nonliquor: "非酒类产品", total: "合计" },
      order: ["wly", "other_liquor", "nonliquor"],
      colors: { wly: "#b91c1c", other_liquor: "#d97706", nonliquor: "#64748b" },
      soft: { wly: "#c05a5a", other_liquor: "#d9a24c", nonliquor: "#94a3b8" },
    },
    "600519.SH": {
      labels: { maotai: "茅台酒", series_liquor: "其他系列酒", nonliquor: "非酒类产品", total: "合计" },
      order: ["maotai", "series_liquor", "nonliquor"],
      colors: { maotai: "#b91c1c", series_liquor: "#d97706", nonliquor: "#64748b" },
      soft: { maotai: "#c05a5a", series_liquor: "#d9a24c", nonliquor: "#94a3b8" },
    },
    "01810.HK": {
      labels: { phone: "智能手机", iot: "IoT与生活消费产品", internet: "互联网服务", other: "其他相关业务", auto: "智能电动汽车及AI等创新业务", total: "合计" },
      order: ["phone", "iot", "internet", "other", "auto"],
      colors: { phone: "#2563eb", iot: "#0891b2", internet: "#7c3aed", other: "#94a3b8", auto: "#b91c1c" },
      soft: { phone: "#5b83c4", iot: "#3f9c8f", internet: "#9563b0", other: "#b0b8c4", auto: "#c05a5a" },
    },
  };
  const _SEG_FALLBACK = { labels: {}, order: [], colors: {}, soft: {} };
  const _segPalette = ["#2563eb", "#7c3aed", "#0891b2", "#d97706", "#b91c1c", "#64748b"];
  let SEG_LABELS = { ...(_SEG_PRESETS[symbol] || _SEG_FALLBACK).labels };
  let SEG_ORDER = [...(_SEG_PRESETS[symbol] || _SEG_FALLBACK).order];
  let SEG_COLORS = { ...(_SEG_PRESETS[symbol] || _SEG_FALLBACK).colors };
  let SEG_SOFT_COLORS = { ...(_SEG_PRESETS[symbol] || _SEG_FALLBACK).soft };
  const CONF_LABELS = { high: "高", "medium-high": "中高", medium: "中" };

  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function fmtValue(item) {
    const n = item.value;
    if (n == null) return esc(item.text || "-");
    const abs = Math.abs(n);
    let shown;
    if (abs >= 1e8) shown = (n / 1e8).toFixed(2) + " 亿";
    else if (abs >= 1e4) shown = (n / 1e4).toFixed(1) + " 万";
    else shown = Number.isInteger(n) ? String(n) : n.toFixed(2);
    return `${esc(shown)} <small>${esc(item.unit || "")}</small>`;
  }

  function metricCard(key, item) {
    const label = LABELS[key] || key.replace(/_/g, " ");
    const tierTag = item.tier ? `<span class="tier tier-${esc(item.tier)}">${esc(item.tier)}</span>` : "";
    const caliber = item.caliber ? `<div class="sub" title="${esc(item.caliber)}">${esc(String(item.caliber).slice(0, 42))}${String(item.caliber).length > 42 ? "…" : ""}</div>` : "";
    return `<div class="metric-card">
      <div class="label">${esc(label)} ${tierTag}</div>
      <div class="value">${fmtValue(item)}</div>
      <div class="sub">${esc(item.period || "")}${item.kind === "forecast" ? " · 预测" : ""}${item.scenario ? " · " + esc(item.scenario) : ""}</div>
      ${caliber}
    </div>`;
  }

  // ===== 产品线三视图（数据驱动，兼容腾讯毛利口径与阿里 EBITA 口径）=====
  let _segmentRows = [];
  let _profile = null;
  let _charts = {};
  const PALETTE = ["#2563eb", "#7c3aed", "#0891b2", "#d97706", "#059669", "#db2777"];
  const SOFT_PALETTE = ["#5b83c4", "#9563b0", "#3f9c8f", "#e0a04c", "#4fb89a", "#d17ba8"];
  function segChart(id) {
    if (!_charts[id]) _charts[id] = echarts.init(document.getElementById(id));
    return _charts[id];
  }
  const SEG_DEFAULT = {
    profit_field: "gross_profit", profit_margin_field: "gross_margin",
    profit_share_field: "gross_share", profit_label: "毛利", margin_label: "毛利率",
    order: ["vas", "marketing", "fintech", "other"], labels: {},
  };
  function segOrder() { return _profile?.order?.length ? _profile.order : SEG_DEFAULT.order; }
  function segLabel(seg) { return _profile?.labels?.[seg] || SEG_LABELS[seg] || seg; }
  function segColor(seg) {
    const i = segOrder().indexOf(seg);
    return SEG_COLORS[seg] || PALETTE[((i < 0 ? 0 : i) % PALETTE.length)];
  }
  function segSoftColor(seg) {
    const i = segOrder().indexOf(seg);
    return SEG_SOFT_COLORS[seg] || SOFT_PALETTE[((i < 0 ? 0 : i) % SOFT_PALETTE.length)];
  }

  function renderSegments(rows, note, profile) {
    _segmentRows = rows || [];
    _profile = profile || SEG_DEFAULT;
    if (!_segmentRows.length) return;
    // 未预设标的：从数据里的 segment key 动态推导顺序/标签/配色，不隐藏数据。
    if (!SEG_ORDER.length) {
      const keys = [...new Set(_segmentRows.map((r) => r.segment))]
        .filter((k) => k.endsWith("_revenue") && k !== "total_revenue")
        .map((k) => k.replace(/_revenue$/, ""));
      SEG_ORDER = keys;
      keys.forEach((k, i) => {
        SEG_LABELS[k] = k;
        SEG_COLORS[k] = _segPalette[i % _segPalette.length];
        SEG_SOFT_COLORS[k] = _segPalette[i % _segPalette.length];
      });
    }
    const years = [...new Set(_segmentRows.map((r) => r.period))].sort();
    const yearSelect = document.getElementById("seg-year");
    const prev = yearSelect.value;
    yearSelect.innerHTML = years.map((y) => `<option value="${esc(y)}">${esc(y)}</option>`).join("");
    yearSelect.value = years.includes(prev) ? prev : years[years.length - 1];

    const disclaimer = document.getElementById("seg-disclaimer");
    if (disclaimer) disclaimer.textContent = note || "";
    const src = document.getElementById("seg-source");
    if (src) {
      const s = _segmentRows[0];
      src.textContent = `来源：${s.source} · ${s.tier}级 · ${s.confidence}`;
    }

    // 利润贡献占比走势图：仅当披露可比的正值占比字段时显示（腾讯 gross_share）；
    // 阿里 EBITA 有负值且分部间抵消，占比失真，隐藏该图并在标题说明。
    const shareField = _profile.profit_share_field;
    // 隐藏标题、说明与图三者，避免只藏图留下空标题。
    for (const hid of ["seg-profitshare-title", "seg-profitshare-hint", "seg-profitshare-trend"]) {
      const el = document.getElementById(hid);
      if (el) el.style.display = shareField ? "" : "none";
    }
    const pshTitle = document.getElementById("seg-profitshare-title");
    if (pshTitle && shareField) pshTitle.textContent = `各产品线${_profile.profit_label}贡献占比走势（${_profile.profit_label}口径，%）`;

    // 图标题按口径动态更新
    const profitPieTitle = document.getElementById("seg-profit-title");
    if (profitPieTitle) profitPieTitle.textContent = `各产品线${_profile.profit_label}（${_profile.profit_label === "毛利" ? "毛利口径" : "非 GAAP 口径"}）`;
    const marginTitle = document.getElementById("seg-margin-title");
    if (marginTitle) marginTitle.textContent = `各产品线${_profile.margin_label}走势（%）`;


    yearSelect.onchange = () => renderSegYear();
    renderSegYear();
    renderShareTrend("seg-revshare-trend", "revenue_share", "收入占比");
    if (shareField) renderShareTrend("seg-profitshare-trend", shareField, `${_profile.profit_label}占比`);
    renderSegGrowth();
    renderSegMargin();
    renderSegInsight();
  }

  function renderSegYear() {
    const year = document.getElementById("seg-year").value;
    const rowsBySeg = {};
    for (const r of _segmentRows) if (r.period === year && r.segment !== "total_revenue") rowsBySeg[r.segment] = r;
    const items = segOrder().map((seg) => {
      const r = rowsBySeg[`${seg}_revenue`];
      return r ? {
        seg, revenue: r.revenue,
        profitShare: r[_profile.profit_share_field],
        profit: r[_profile.profit_field],
      } : null;
    }).filter(Boolean);

    const pie = (data, valueKey, name, unit, formatter) => {
      segChart(name).setOption({
        animation: false,
        tooltip: {
          trigger: "item",
          formatter: formatter || ((p) => `${p.name}<br/>${esc(p.seriesName)}：${Number(p.value).toFixed(1)}${unit}（${p.percent}%）`),
        },
        legend: { bottom: 0, type: "scroll" },
        series: [{
          name, type: "pie", radius: ["40%", "70%"], center: ["50%", "44%"],
          label: { formatter: "{b}\n{d}%", fontSize: 11 },
          data: data.map((d) => ({
            name: segLabel(d.seg), value: d[valueKey],
            itemStyle: { color: segColor(d.seg) },
          })),
        }],
      }, true);
    };
    pie(items, "revenue", "seg-share-chart", "%");

    // 利润饼图：腾讯用 gross_share 正值占比；阿里 EBITA 有负值，改画横向柱状图（绝对值可直接读）。
    if (_profile.profit_share_field) {
      pie(items.filter((d) => d.profitShare != null), "profitShare", "seg-profit-chart", "%");
    } else {
      const withProfit = items.filter((d) => d.profit != null);
      segChart("seg-profit-chart").setOption({
        animation: false,
        tooltip: { trigger: "axis", formatter: (p) => `${p[0].name}<br/>${_profile.profit_label}：${Number(p[0].value).toFixed(0)} 百万元` },
        grid: { left: 100, right: 40, top: 16, bottom: 30 },
        xAxis: { type: "value", name: "百万元" },
        yAxis: { type: "category", data: withProfit.map((d) => segLabel(d.seg)).reverse() },
        series: [{
          type: "bar", name: _profile.profit_label,
          data: withProfit.map((d) => ({
            value: d.profit,
            itemStyle: { color: d.profit < 0 ? "#dc2626" : segColor(d.seg) },
          })).reverse(),
          label: { show: true, position: "right", formatter: (p) => Number(p.value).toFixed(0) },
        }],
      }, true);
    }
  }

  // 100% 堆叠面积图：各产品线贡献占比随时间的此消彼长。
  function renderShareTrend(chartId, field, metricLabel) {
    const years = [...new Set(_segmentRows.map((r) => r.period))].sort();
    const series = segOrder().map((seg) => {
      const byYear = {};
      for (const r of _segmentRows) {
        if (r.segment === `${seg}_revenue` && r[field] != null) byYear[r.period] = r[field];
      }
      return {
        name: segLabel(seg), type: "line", stack: "share",
        areaStyle: { opacity: 0.8 }, showSymbol: true, symbolSize: 4,
        lineStyle: { width: 1, color: segSoftColor(seg) },
        itemStyle: { color: segSoftColor(seg) },
        data: years.map((y) => byYear[y] ?? null),
        markLine: breakMarkLine(),
      };
    });
    segChart(chartId).setOption({
      animation: false,
      tooltip: {
        trigger: "axis",
        formatter: (params) => {
          const year = String(params[0]?.axisValue || "").replace(/^FY/, "");
          const lines = [`<strong>${esc(params[0]?.axisValue || "")}</strong>`];
          params.forEach((p) => {
            if (p.value != null) lines.push(`${p.marker}${esc(p.seriesName)}：${Number(p.value).toFixed(1)}%`);
          });
          const brk = (_profile?.arch_breaks || []).find((b) => b.period === year);
          if (brk) lines.push(`<br/><span style="color:#b45309;font-size:11px">⚠ ${esc(brk.note)}</span>`);
          return lines.join("<br/>");
        },
      },
      legend: { data: series.map((s) => s.name), top: 0 },
      grid: { left: 50, right: 20, top: 40, bottom: 36 },
      xAxis: { type: "category", data: years.map((y) => `FY${y}`), boundaryGap: false },
      yAxis: { type: "value", name: "%", min: 0, max: 100, interval: 20 },
      series,
    }, true);
  }

  // 口径断点竖线：跨架构年份画红虚线，鼠标提示说明重组内容。
  function breakMarkLine() {
    const breaks = _profile?.arch_breaks || [];
    if (!breaks.length) return undefined;
    return {
      symbol: "none", silent: true,
      label: { show: true, formatter: "口径断点", position: "insideEndTop", fontSize: 10, color: "#b45309" },
      lineStyle: { color: "#f59e0b", type: "dashed", width: 1.5 },
      data: breaks.map((b) => ({ xAxis: `FY${b.period}`, name: b.note })),
    };
  }

  function renderSegGrowth() {
    const years = [...new Set(_segmentRows.map((r) => r.period))].sort();
    const series = segOrder().map((seg) => {
      const points = _segmentRows.filter((r) => r.segment === `${seg}_revenue` && r.revenue != null);
      const byYear = Object.fromEntries(points.map((p) => [p.period, p]));
      return {
        name: segLabel(seg), type: "line", showSymbol: true, symbolSize: 5,
        data: years.map((y) => byYear[y] ? byYear[y].revenue / 100 : null), // 百万元→亿元
        connectNulls: false,
        lineStyle: { color: segColor(seg), width: 2 }, itemStyle: { color: segColor(seg) },
        markLine: breakMarkLine(),
      };
    });

    // 合并收入：唯一完全可比的总量线（右轴，虚线灰），不受分部重组影响。
    const totalPoints = _segmentRows.filter((r) => r.segment === "total_revenue" && r.revenue != null);
    const hasTotal = _profile?.has_total_line && totalPoints.length;
    if (hasTotal) {
      const byYear = Object.fromEntries(totalPoints.map((p) => [p.period, p.revenue / 100]));
      series.push({
        name: "合并收入（可比）", type: "line", showSymbol: true, symbolSize: 4,
        data: years.map((y) => byYear[y] ?? null), connectNulls: false,
        lineStyle: { color: "#64748b", width: 2, type: "dashed" }, itemStyle: { color: "#64748b" },
        yAxisIndex: 1, z: 1,
      });
    }

    segChart("seg-growth-chart").setOption({
      animation: false,
      tooltip: {
        trigger: "axis",
        formatter: (params) => {
          const year = params[0]?.axisValue || "";
          const lines = [`<strong>FY${esc(year)}</strong>`];
          let archNote = "";
          params.forEach((p) => {
            if (p.value == null) return;
            lines.push(`${p.marker}${esc(p.seriesName)}：${Number(p.value).toFixed(0)} 亿元`);
            const row = _segmentRows.find((r) => r.period === year && segLabel(r.segment.replace("_revenue", "")) === p.seriesName);
            if (row?.arch_label && !archNote) archNote = `<br/><span style="color:#64748b;font-size:11px">架构：${esc(row.arch_label)}</span>`;
            if (row?.original_parts?.length > 1) {
              lines.push(`<span style="color:#64748b;font-size:11px">　原分部：${esc(row.original_parts.map((x) => x.name).join(" + "))}（现算归并）</span>`);
            }
          });
          const brk = (_profile?.arch_breaks || []).find((b) => b.period === year);
          if (brk) lines.push(`<br/><span style="color:#b45309;font-size:11px">⚠ ${esc(brk.note)}</span>`);
          return lines.join("<br/>") + archNote;
        },
      },
      legend: { data: series.map((s) => s.name), top: 0, type: "scroll" },
      grid: { left: 60, right: hasTotal ? 60 : 20, top: 40, bottom: 36 },
      xAxis: { type: "category", data: years.map((y) => `FY${y}`) },
      yAxis: hasTotal ? [
        { type: "value", name: "分部亿元" },
        { type: "value", name: "合并亿元", position: "right", splitLine: { show: false } },
      ] : { type: "value", name: "亿元" },
      series,
    }, true);
  }

  function renderSegMargin() {
    const years = [...new Set(_segmentRows.map((r) => r.period))].sort();
    const field = _profile.profit_margin_field;
    const series = segOrder().map((seg) => {
      const points = _segmentRows.filter((r) => r.segment === `${seg}_revenue` && r[field] != null);
      const byYear = Object.fromEntries(points.map((p) => [p.period, p[field]]));
      return {
        name: segLabel(seg), type: "line", showSymbol: true, symbolSize: 5,
        data: years.map((y) => byYear[y] ?? null), connectNulls: false,
        lineStyle: { color: segColor(seg), width: 2 }, itemStyle: { color: segColor(seg) },
        markLine: breakMarkLine(),
      };
    });
    segChart("seg-margin-chart").setOption({
      animation: false,
      tooltip: {
        trigger: "axis",
        formatter: (params) => {
          const year = String(params[0]?.axisValue || "").replace(/^FY/, "");
          const lines = [`<strong>${esc(params[0]?.axisValue || "")}</strong>`];
          params.forEach((p) => { if (p.value != null) lines.push(`${p.marker}${esc(p.seriesName)}：${Number(p.value).toFixed(1)}%`); });
          const brk = (_profile?.arch_breaks || []).find((b) => b.period === year);
          if (brk) lines.push(`<br/><span style="color:#b45309;font-size:11px">⚠ ${esc(brk.note)}</span>`);
          return lines.join("<br/>");
        },
      },
      legend: { data: series.map((s) => s.name), top: 0 },
      grid: { left: 50, right: 20, top: 40, bottom: 36 },
      xAxis: { type: "category", data: years.map((y) => `FY${y}`) },
      yAxis: { type: "value", name: "%", scale: true },
      series,
    }, true);
  }

  function renderSegInsight() {
    const node = document.getElementById("segment-insight");
    if (!node) return;
    const bySeg = {};
    for (const r of _segmentRows) (bySeg[r.segment] ||= {})[r.period] = r;
    // 完全数据驱动：不写死任何标的的分部 key。
    // 阿里口径用经调整 EBITA（非占比，有负值）；其余优先毛利占比，全缺退化为收入占比。
    const isEbita = _profile?.profit_field === "ebita";
    const field = isEbita ? "ebita" : (SEG_ORDER.some((seg) =>
      Object.values(bySeg[`${seg}_revenue`] || {}).filter((r) => r && r.gross_share != null).length >= 2)
      ? "gross_share" : "revenue_share");
    const fieldName = isEbita ? `${_profile.profit_label || "经调整 EBITA"}` :
      (field === "gross_share" ? "毛利占比" : "收入占比");
    const unit = isEbita ? " 百万元" : "%";

    const allYears = [...new Set(_segmentRows.map((r) => r.period))].sort();
    const globalFirst = allYears[0], globalLast = allYears[allYears.length - 1];

    const candidates = [];
    for (const seg of segOrder()) {
      const rows = Object.entries(bySeg[`${seg}_revenue`] || {})
        .filter(([, r]) => r && r[field] != null)
        .sort(([a], [b]) => a.localeCompare(b));
      if (rows.length < 2) continue;
      const [fy, first] = rows[0], [ly, last] = rows[rows.length - 1];
      const delta = Number(last[field]) - Number(first[field]);
      if (!isFinite(delta)) continue;
      candidates.push({ seg, fy, ly, first: Number(first[field]), last: Number(last[field]), delta });
    }
    if (!candidates.length) { node.innerHTML = ""; return; }

    // 取变化幅度最大的 3 条主线，避免长文案淹没图表
    candidates.sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta));
    const parts = candidates.slice(0, 3).map((c) => {
      const span = (c.fy !== globalFirst || c.ly !== globalLast) ? `（${esc(c.fy)}→${esc(c.ly)}）` : "";
      const sign = c.delta > 0 ? "+" : "";
      const num = isEbita ? (v) => v.toFixed(0) : (v) => v.toFixed(1);
      return `${esc(segLabel(c.seg))}${fieldName} ${num(c.first)}${unit}→${num(c.last)}${unit}（${sign}${num(c.delta)}${isEbita ? " 百万元" : "pct"}）${span}`;
    });
    let caveat = isEbita
      ? "。利润口径为经调整 EBITA（非 GAAP），有负值分部；分部收入含分部间交易，收入占比合计可能 >100%。"
      : (field === "gross_share"
        ? "。毛利占比变化比收入占比更能反映利润结构的迁移（分部净利润通常不披露，毛利为最细可得口径）。"
        : "。收入占比反映业务结构迁移。");
    const breaks = _profile?.arch_breaks || [];
    if (breaks.length) {
      caveat += ` ⚠ <span style="color:#b45309">${breaks.map((b) => `FY${b.period} 口径变更`).join("、")}，跨断点不可直接比较；灰虚线「合并收入」为唯一可比总量。</span>`;
    }
    node.innerHTML = `📊 <strong>${esc(globalFirst)}→${esc(globalLast)} 结构变化</strong>：` + parts.join("；") + caveat;
  }

  // 用户规模历史曲线：已披露画实线，双情景预测画虚线并接在最后一个已披露点上。
  // 数据来自 dashboard.topics.user_metrics_history.history（全量季度序列）。
  function renderMauChart(data) {
    const node = document.getElementById("mau-chart");
    if (!node) return;
    const history = data.topics.user_metrics_history?.history || {};
    const palette = {
      wechat_combined_mau: "#2563eb", qq_mobile_mau: "#d97706",
      fee_vas_subscriptions: "#059669", ali_88vip_members: "#2563eb",
    };
    const series = [];
    const periods = new Set();
    for (const [metric, points] of Object.entries(history)) {
      if (!Array.isArray(points) || !points.length) continue;
      const color = palette[metric] || "#64748b";
      const label = LABELS[metric] || metric;
      const observed = points.filter((p) => p.kind !== "forecast")
        .sort((a, b) => String(a.period).localeCompare(String(b.period)));
      const forecast = points.filter((p) => p.kind === "forecast");
      observed.forEach((p) => periods.add(p.period));
      if (observed.length) {
        series.push({
          name: label, type: "line", showSymbol: observed.length <= 30, symbolSize: 4,
          lineStyle: { width: 2, color }, itemStyle: { color },
          data: observed.map((p) => [p.period, p.value]),
        });
      }
      const last = observed.length ? observed[observed.length - 1] : null;
      for (const scenario of ["logistic", "linear"]) {
        const fc = forecast.filter((p) => p.scenario === scenario)
          .sort((a, b) => String(a.period).localeCompare(String(b.period)));
        if (!fc.length) continue;
        fc.forEach((p) => periods.add(p.period));
        const pts = fc.map((p) => [p.period, p.value]);
        // 虚线从最后一个已披露点起画，避免预测与历史之间出现断点。
        if (last) pts.unshift([last.period, last.value]);
        series.push({
          name: `${label} · ${scenario === "logistic" ? "饱和情景" : "线性情景"}`,
          type: "line", showSymbol: true, symbolSize: 3,
          lineStyle: { width: 1.5, type: "dashed", color }, itemStyle: { color },
          data: pts,
        });
      }
    }
    if (!series.length) {
      node.style.display = "none";
      return;
    }
    node.style.display = "";
    const xs = [...periods].sort();
    if (!_charts["mau-chart"]) _charts["mau-chart"] = echarts.init(node);
    _charts["mau-chart"].setOption({
      animation: false,
      tooltip: {
        trigger: "axis",
        formatter: (params) => {
          const lines = [`<strong>${esc(params[0]?.axisValue || "")}</strong>`];
          params.forEach((p) => {
            if (p.value != null) lines.push(`${p.marker}${esc(p.seriesName)}：${Number(p.value).toFixed(1)} 百万`);
          });
          return lines.join("<br/>");
        },
      },
      legend: { data: series.map((s) => s.name), top: 0, type: "scroll" },
      grid: { left: 60, right: 24, top: 46, bottom: 40 },
      xAxis: { type: "category", data: xs, boundaryGap: false,
        axisLabel: { interval: Math.max(0, Math.floor(xs.length / 9) - 1) } },
      yAxis: { type: "value", name: "百万人", scale: true },
      series,
    }, true);
  }

  function renderTopics(data) {
    const topicOrder = ["business_model", "user_metrics_history", "ecosystem", "competition", "industry_trend", "policy_tech"];
    const targets = {
      business_model: "business-cards",
      user_metrics_history: "mau-cards",
      ecosystem: "ecosystem-cards",
      competition: null,
      industry_trend: "industry-cards",
      policy_tech: "policy-cards",
    };
    for (const topic of topicOrder) {
      const bucket = data.topics[topic];
      const targetId = targets[topic];
      if (!bucket || !targetId) continue;
      const node = document.getElementById(targetId);
      if (!node) continue;
      // 预测点不进卡片（折线已在产品页展示），只展示已披露/推导值
      const metrics = Object.entries(bucket.metrics)
        .filter(([k, m]) => m.kind !== "forecast" && !k.includes(" · "))
        .sort((a, b) => (b[1].tier || "").localeCompare(a[1].tier || ""));
      node.innerHTML = metrics.map(([k, m]) => metricCard(k, m)).join("") ||
        '<div class="empty-note">该板块暂无可靠数据</div>';
    }

    // 竞争格局：用 app_mau_* 做一个横向柱状对比
    const comp = data.topics.competition?.metrics || {};
    const chartNode = document.getElementById("competition-chart");
    if (chartNode && Object.keys(comp).length) {
      // 腾讯用 app_mau_*（用户规模），阿里用 cloud_share_*（云市场份额，多口径并列）。
      const mauEntries = Object.entries(comp)
        .filter(([k]) => k.startsWith("app_mau_"))
        .map(([k, m]) => ({ name: LABELS[k] || k, value: m.value }))
        .sort((a, b) => b.value - a.value);
      const shareEntries = Object.entries(comp)
        .filter(([k]) => k.startsWith("cloud_share_"))
        .map(([k, m]) => ({ name: LABELS[k] || k, value: m.value }));
      const entries = mauEntries.length ? mauEntries : shareEntries;
      const unit = mauEntries.length ? "百万" : "%";
      const chartTitle = document.getElementById("competition-title");
      if (chartTitle) chartTitle.textContent = mauEntries.length ? "竞争格局：主流 App 月活对比（百万）" : "竞争格局：中国云市场份额（机构口径并列，%）";
      if (entries.length) {
        const chart = echarts.init(chartNode);
        chart.setOption({
          animation: false,
          tooltip: { trigger: "axis", formatter: (p) => `${p[0].name}：${Number(p[0].value).toFixed(1)} ${unit}` },
          grid: { left: 150, right: 40, top: 20, bottom: 30 },
          xAxis: { type: "value", name: unit },
          yAxis: { type: "category", data: entries.map((e) => e.name).reverse() },
          series: [{ type: "bar", data: entries.map((e) => e.value).reverse(),
            itemStyle: { color: mauEntries.length ? "#2563eb" : "#0891b2" }, label: { show: true, position: "right", formatter: (p) => Number(p.value).toFixed(1) } }],
        });
        window.addEventListener("resize", () => chart.resize());
      } else {
        chartNode.style.display = "none";
      }
    }

    // 长期趋势结论（通用：游戏 vs AI/云）
    const slope = document.getElementById("long-slope");
    if (slope) {
      const trend = data.topics.industry_trend?.metrics || {};
      const lines = [];
      if (trend.game_market_cn) lines.push(`国内游戏市场实销 <strong>${Number(trend.game_market_cn.value).toFixed(0)} 亿元</strong>（${esc(trend.game_market_cn.period || "")}）`);
      if (trend.game_licenses) lines.push(`版号发放 <strong>${Number(trend.game_licenses.value).toFixed(0)} 个</strong>，较 2022 低点 ${trend.game_licenses_2022 ? (Number(trend.game_licenses.value) / Number(trend.game_licenses_2022.value)).toFixed(1) + " 倍" : "显著回升"}`);
      if (trend.ali_ai_product_revenue_quarterly_yi) lines.push(`阿里云 AI 产品季度收入 <strong>${Number(trend.ali_ai_product_revenue_quarterly_yi.value).toFixed(2)} 亿元</strong>，连续 11 季三位数增长`);
      if (trend.ali_cloud_external_growth_q4) lines.push(`云外部商业化收入增速 <strong>${Number(trend.ali_cloud_external_growth_q4.value).toFixed(0)}%</strong>（9 季最快）`);
      slope.innerHTML = lines.length
        ? "📈 " + lines.join("；") + "。行业是否「长坡厚雪」需结合用户结构与变现效率判断，单一增速不足以下结论。"
        : '<span class="empty-note">行业趋势数据不足，无法给出结论</span>';
    }
  }

  // ===== LLM 业务树拆解：分部 → 子业务 → 生意模式/发展势头 =====
  function renderBusinessTree(result) {
    const node = document.getElementById("btree-content");
    const status = document.getElementById("btree-status");
    if (!node) return;
    if (!result || !result.available || !result.content) {
      node.innerHTML = `<div class="empty-note">${esc(result?.note || "尚无业务拆解。")}</div>`;
      return;
    }
    const c = result.content;
    const refs = result.refs || {};

    // 引用编号 → 可展开的引文/指标，财报引文附跳转链接。
    const evHtml = (ev) => (ev || []).map((ref) => {
      const r = refs[ref];
      if (!r) return `<span class="btree-ref">${esc(ref)}</span>`;
      if (r.kind === "fact") {
        const jump = r.doc_id
          ? `<a class="rf-jump" href="/document?symbol=${encodeURIComponent(symbol)}&doc=${r.doc_id}&q=${encodeURIComponent(r.quote || "")}&mode=pdf" target="_blank" rel="noopener">跳到财报 ↗</a>`
          : "";
        return `<details class="btree-ref"><summary>${esc(ref)} · ${esc(r.period || "")} · ${esc(CONF_LABELS[r.confidence] || r.confidence || "引文")}</summary>
          <div class="btree-ref-body"><div class="btree-ref-claim">${esc(r.claim || "")}</div>
          <blockquote>${esc(r.quote || "")}</blockquote>
          <div class="rf-src">${esc(r.source || "")} ${jump}</div></div></details>`;
      }
      const val = r.text != null ? `${r.text}${r.unit || ""}` : "-";
      return `<details class="btree-ref"><summary>${esc(ref)} · ${esc(r.label || "")}</summary>
        <div class="btree-ref-body"><div class="btree-ref-claim">${esc(val)} ${esc(r.period || "")}</div>
        <div class="rf-src">${esc(r.source || "")}${r.caliber ? " · 口径：" + esc(r.caliber) : ""}
        ${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener">来源 ↗</a>` : ""}</div></div></details>`;
    }).join("");

    const confTag = (v) => `<span class="btree-conf conf-${esc(v || "medium")}">${esc(({ high: "高", "medium-high": "中高", medium: "中", low: "低" })[v] || v || "中")}</span>`;
    const pointList = (arr, cls) => (arr || []).map((x) =>
      `<div class="btree-point"><div class="bp-text">${esc(x.point || "")}</div><div class="bp-ev">依据：${evHtml(x.evidence)}</div></div>`
    ).join("");

    let html = `<div class="btree-one">${esc(c.one_liner || "")}</div>`;
    for (const seg of (c.segments || [])) {
      const children = (seg.children || []).map((ch) => `
        <div class="btree-child">
          <div class="btree-child-head"><span class="btree-child-name">${esc(ch.name || "")}</span>${confTag(ch.confidence)}</div>
          <div class="btree-child-row"><span class="btree-k">生意模式</span><span class="btree-v">${esc(ch.business_model || "-")}</span></div>
          <div class="btree-child-row"><span class="btree-k">发展势头</span><span class="btree-v">${esc(ch.momentum || "-")}</span></div>
          <div class="btree-ev"><span class="btree-ev-label">依据</span>${evHtml(ch.evidence)}</div>
        </div>`).join("");
      html += `<details class="btree-seg" open>
        <summary><span class="btree-seg-name">${esc(seg.name || "")}</span>
          ${seg.revenue_share ? `<span class="btree-share">收入占比 ${esc(seg.revenue_share)}</span>` : ""}
          <span class="btree-seg-count">${(seg.children || []).length} 个子业务</span></summary>
        <div class="btree-seg-body">
          <div class="btree-summary">${esc(seg.summary || "")}</div>
          <div class="btree-ev"><span class="btree-ev-label">分部依据</span>${evHtml(seg.evidence)}</div>
          <div class="btree-children">${children || '<div class="empty-note">未拆出子业务</div>'}</div>
        </div>
      </details>`;
    }
    if ((c.cross_checks || []).length) {
      html += `<div class="btree-section"><h4>跨业务勾稽与结构洞察</h4>${pointList(c.cross_checks)}</div>`;
    }
    if ((c.sharp_risks || []).length) {
      html += `<div class="btree-section btree-risks"><h4>一针见血的风险与疑点</h4>${pointList(c.sharp_risks)}</div>`;
    }
    if ((c.data_gaps || []).length) {
      html += `<div class="btree-section btree-gaps"><h4>本次数据缺口</h4><ul>${(c.data_gaps || []).map((g) => `<li>${esc(g)}</li>`).join("")}</ul></div>`;
    }
    html += `<div class="interp-note">${result.from_cache ? "复用缓存（数据指纹未变）" : "本次生成"} · 数据指纹 ${esc(result.fingerprint || "-")} · 引用编号 M=数值指标 / F=财报原文引文；LLM 只使用本页已入库数据，不编造数字；拆解不构成投资建议。</div>`;
    node.innerHTML = html;
    if (status) status.textContent = "";
  }

  async function triggerBusinessTree() {
    const btn = document.getElementById("btree-btn");
    const status = document.getElementById("btree-status");
    if (!btn || !status) return;
    btn.disabled = true;
    status.textContent = "正在汇总业务结构数据并调用 LLM 拆解（约 10~30 秒）…";
    try {
      const result = await postJSON(`/api/stock/${encodeURIComponent(symbol)}/business-tree?force=true`, {});
      renderBusinessTree(result);
      if (!result.available) status.textContent = result.note || "拆解未生成";
    } catch (e) {
      status.textContent = "拆解失败：" + (e.message || e);
    } finally {
      btn.disabled = false;
    }
  }

  function renderCrossChecks(checks) {
    const node = document.getElementById("cross-checks");
    if (!node) return;
    node.innerHTML = checks.map((c) => `<div class="check-item ${c.status === "warning" ? "warning" : ""}">
      <div class="check-title">${esc(c.id)} · ${esc(c.title)}</div>
      <div class="check-verdict">${esc(c.verdict)}</div>
      <div class="check-detail">${esc(c.detail)}</div>
    </div>`).join("") || '<div class="empty-note">暂无可复算的交叉验证结论</div>';
  }

  function renderConflicts(conflicts, uncertain) {
    const cNode = document.getElementById("conflicts");
    if (cNode) {
      cNode.innerHTML = conflicts.map((c) => {
        const values = (c.values || c.candidates || []).map((v) =>
          `<li>${esc(typeof v === "string" ? v : (v.value + " " + (v.source || "") + " · " + (v.tier || "") + "级"))}</li>`).join("");
        return `<div class="conflict-item ${c.resolution ? "resolved" : ""}">
          <div class="conflict-metric">${esc(c.metric || c.title || "数字冲突")}</div>
          <ul>${values}</ul>
          <div class="verdict">${esc(c.verdict || c.note || c.resolution || "")}</div>
        </div>`;
      }).join("") || '<div class="empty-note">未发现同源数字冲突</div>';
    }
    const uNode = document.getElementById("uncertain");
    if (uNode) {
      uNode.innerHTML = uncertain.map((u) => `<div class="conflict-item">
        <div class="conflict-metric">${esc(u.topic || "")} · ${esc(u.metric || u.note || "")}</div>
        <div class="verdict">${esc(u.reason || u.detail || "")}</div>
      </div>`).join("") || '<div class="empty-note">无未入库线索</div>';
    }
  }

  function renderSources(sources) {
    const node = document.getElementById("sources");
    if (!node) return;
    const rows = sources.map((s) => `<tr>
      <td><span class="tier tier-${esc(s.tier)}">${esc(s.tier)}</span></td>
      <td>${esc(s.name)}</td>
      <td><a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.url)}</a></td>
      <td>${esc(s.confidence)}</td></tr>`).join("");
    node.innerHTML = `<div class="scroll"><table><thead><tr><th>级别</th><th>来源</th><th>URL</th><th>可信度</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  // ===== 第二条链路：LLM 从财报原文抽取 =====
  function factItemHtml(f) {
    return `<div class="rf-item">
      <div class="rf-claim">${esc(f.claim)}</div>
      <details class="rf-quote"><summary>财报原文引文 · ${esc(f.period)} · 可信度 ${esc(CONF_LABELS[f.confidence] || f.confidence)}</summary>
        <blockquote>${esc(f.quote)}</blockquote>
        <div class="rf-src">来源：${esc(f.source)}
          ${f.doc_id ? `<a class="rf-jump" href="/document?symbol=${encodeURIComponent(symbol)}&doc=${f.doc_id}&q=${encodeURIComponent(f.quote || "")}&mode=pdf" target="_blank" rel="noopener">跳到财报阅读 ↗</a>` : ""}
        </div>
      </details>
    </div>`;
  }

  function renderReportFacts(facts) {
    const node = document.getElementById("report-facts");
    if (!node) return;
    if (!facts || !facts.length) {
      node.innerHTML = '<div class="empty-note">尚未抽取财报原文事实。点击上方「抽取财报原文」按钮运行 LLM 抽取。</div>';
      return;
    }
    const order = ["business_model", "product_mix", "ecosystem", "channel", "tech_patent", "competition", "industry_trend", "policy", "geography"];
    const dimRank = (d) => { const i = order.indexOf(d); return i < 0 ? 99 : i; };
    const isInterim = (p) => /(Q[1-4]|H1)$/.test(String(p || ""));

    let html = "";
    // 最新季报（Q1/H1/Q3）集中展示：按报告期倒序，期内按维度排序
    const interim = facts.filter((f) => isInterim(f.period));
    if (interim.length) {
      const byPeriod = {};
      for (const f of interim) (byPeriod[f.period] ||= []).push(f);
      const periods = Object.keys(byPeriod).sort().reverse();
      html += `<details class="rf-group rf-latest" open>
        <summary>最新季报速览 <span class="rf-count">${interim.length} 条 · ${periods.map((p) => esc(p)).join(" / ")}</span></summary>
        <div class="rf-items">`;
      for (const p of periods) {
        html += `<div class="rf-period">${esc(p)} <span class="rf-count">${byPeriod[p].length} 条</span></div>`;
        const items = [...byPeriod[p]].sort((a, b) => dimRank(a.dimension) - dimRank(b.dimension));
        for (const f of items) html += factItemHtml(f);
      }
      html += "</div></details>";
    }

    // 按维度分组的完整清单；组内按报告期倒序，最新期次排在最前
    const grouped = {};
    for (const f of facts) (grouped[f.dimension] ||= []).push(f);
    for (const dim of order) {
      const items = grouped[dim];
      if (!items || !items.length) continue;
      items.sort((a, b) => String(b.period || "").localeCompare(String(a.period || "")));
      const conf = items.filter((f) => f.confidence === "high").length;
      html += `<details class="rf-group" ${dim === "business_model" ? "open" : ""}>
        <summary>${esc(DIM_LABELS[dim] || dim)} <span class="rf-count">${items.length} 条 · 高可信 ${conf}</span></summary>
        <div class="rf-items">`;
      for (const f of items) html += factItemHtml(f);
      html += "</div></details>";
    }
    node.innerHTML = html;
  }

  async function triggerExtract() {
    const btn = document.getElementById("extract-btn");
    const status = document.getElementById("extract-status");
    if (!btn || !status) return;
    btn.disabled = true;
    status.textContent = "正在检查财报原文缓存（无缓存时调用 LLM，约 10~30 秒）…";
    try {
      // 默认缓存优先：年报原文未变更时直接复用已抽取结果，不重复消耗 token。
      const result = await postJSON(`/api/stock/${encodeURIComponent(symbol)}/research-extract`, {});
      status.textContent = result.available
        ? `${result.from_cache ? "复用缓存" : "抽取完成"}：${result.facts} 条事实，入库 ${result.imported} 条${result.counts ? " · " + Object.entries(result.counts).filter(([, v]) => v).map(([k, v]) => (DIM_LABELS[k] || k) + " " + v).join("、") : ""}`
        : `抽取未完成：${result.note || "未知原因"}`;
      if (result.available) {
        const d = await getJSON(`/api/stock/${encodeURIComponent(symbol)}/research-dashboard`);
        renderReportFacts(d.report_facts || []);
      }
    } catch (e) {
      status.textContent = "触发失败：" + (e.message || e);
    } finally {
      btn.disabled = false;
    }
  }

  function renderInterpret(result) {
    const node = document.getElementById("interp-content");
    const status = document.getElementById("interp-status");
    if (!node) return;
    if (!result || !result.available || !result.content) {
      node.innerHTML = `<div class="empty-note">${esc(result?.note || "尚无解读。")}</div>`;
      return;
    }
    const c = result.content;
    const evList = (arr) => (arr || []).map((x) => `<li>${esc(x)}</li>`).join("");
    const risks = (c.sharp_risks || []).map((r) =>
      `<div class="interp-risk"><div class="rp">${esc(r.point)}</div><div class="re">依据：${esc(r.evidence)}</div></div>`
    ).join("");
    const gaps = (c.data_gaps || []).map((g) => `<li>${esc(g)}</li>`).join("");
    node.innerHTML = `
      <div class="interp-one">${esc(c.one_liner)}</div>
      <div class="interp-grid">
        <div class="interp-card">
          <h4>产品竞争力与结构</h4>
          <p>${esc(c.product_view?.summary || "-")}</p>
          <p class="ip-label">结构迁移</p>
          <p>${esc(c.product_view?.trend || "-")}</p>
          <div class="interp-evidence"><span class="ip-label">依据</span><ul>${evList(c.product_view?.evidence)}</ul></div>
        </div>
        <div class="interp-card">
          <h4>行业趋势与空间</h4>
          <p>${esc(c.industry_view?.summary || "-")}</p>
          <p class="ip-label">顺风 / 逆风</p>
          <p>${esc(c.industry_view?.tailwind_or_headwind || "-")}</p>
          <div class="interp-evidence"><span class="ip-label">依据</span><ul>${evList(c.industry_view?.evidence)}</ul></div>
        </div>
      </div>
      ${risks ? `<div class="interp-risks"><h4>一针见血的风险与疑点</h4>${risks}</div>` : ""}
      ${gaps ? `<div class="interp-gaps"><h4>本次数据缺口（需进一步获取）</h4><ul>${gaps}</ul></div>` : ""}
      <div class="interp-note">${result.from_cache ? "复用缓存（数据指纹未变）" : "本次生成"} · 数据指纹 ${esc(result.fingerprint || "-")} · LLM 只使用本页已入库数据，不编造数字；解读不构成投资建议。</div>
    `;
    if (status) status.textContent = "";
  }

  async function triggerInterpret() {
    const btn = document.getElementById("interp-btn");
    const status = document.getElementById("interp-status");
    if (!btn || !status) return;
    btn.disabled = true;
    status.textContent = "正在汇总本页全部数据并调用 LLM（约 10~30 秒）…";
    try {
      const result = await postJSON(`/api/stock/${encodeURIComponent(symbol)}/research-interpret?force=true`, {});
      renderInterpret(result);
      if (!result.available) status.textContent = result.note || "解读未生成";
    } catch (e) {
      status.textContent = "生成失败：" + (e.message || e);
    } finally {
      btn.disabled = false;
    }
  }

  function renderHero(data) {
    const node = document.getElementById("hero-summary");
    if (!node) return;
    const bm = data.topics.business_model?.metrics || {};
    const parts = [];
    if (bm.revenue_total) parts.push(`最新全年收入 <strong>${Number(bm.revenue_total.value / 1e8).toFixed(0)} 亿元</strong>`);
    if (bm.revenue_vas && bm.revenue_total) parts.push(`增值服务占比 ${(bm.revenue_vas.value / bm.revenue_total.value * 100).toFixed(0)}%`);
    const checks = data.cross_checks?.length || 0;
    const rfacts = data.report_facts?.length || 0;
    node.innerHTML = `两条并行数据链路：<strong>互联网结构化源</strong>（${Object.keys(data.topics).length} 个主题）＋ <strong>LLM 财报原文抽取</strong>（${rfacts} 条带引文事实）。${parts.join("，")}。含 ${checks} 项可复算交叉验证，冲突数字一律并列不择一。数据更新于 ${esc(data.captured_at || "-")}。`;
  }

  async function init() {
    try {
      const data = await getJSON(`/api/stock/${encodeURIComponent(symbol)}/research-dashboard`);
      // 生态板块标题按公司口径；未登记标的保持通用标题，避免串场。
      const ecoTitle = document.getElementById("ecosystem-title");
      if (ecoTitle) ecoTitle.textContent =
        symbol.startsWith("09988") ? "电商生态与变现场景"
        : (symbol.startsWith("00700") ? "微信生态与变现场景" : "生态与变现场景");
      renderHero(data);
      renderTopics(data);
      renderMauChart(data);
      renderCrossChecks(data.cross_checks || []);
      renderConflicts(data.conflicts || [], data.uncertain || []);
      renderSources(data.sources || []);
      renderSegments(data.segment_history || [], data.segment_note || "", data.segment_profile);
      renderReportFacts(data.report_facts || []);
      window.addEventListener("resize", () => Object.values(_charts).forEach((c) => c.resize()));
    } catch (e) {
      const hero = document.getElementById("hero-summary");
      if (hero) hero.textContent = "研究数据加载失败：" + (e.message || e);
      console.error("研究页加载失败", e);
    }
    // 解读/业务树走独立请求：首屏只读缓存，不阻塞主数据面板。
    try {
      const interp = await getJSON(`/api/stock/${encodeURIComponent(symbol)}/research-interpret`);
      if (interp.available) renderInterpret(interp);
    } catch (_) { /* 解读缓存不可用时保持空态，不影响主面板 */ }
    try {
      const bt = await getJSON(`/api/stock/${encodeURIComponent(symbol)}/business-tree`);
      if (bt.available) renderBusinessTree(bt);
    } catch (_) { /* 业务树缓存不可用时保持空态 */ }
    const btn = document.getElementById("extract-btn");
    if (btn) btn.addEventListener("click", triggerExtract);
    const ibtn = document.getElementById("interp-btn");
    if (ibtn) ibtn.addEventListener("click", triggerInterpret);
    const btreeBtn = document.getElementById("btree-btn");
    if (btreeBtn) btreeBtn.addEventListener("click", triggerBusinessTree);
  }

  init();
})();
