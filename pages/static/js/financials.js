(function () {
  const symbol = new URLSearchParams(window.location.search).get("symbol") || "600519.SH";
  const { getJSON } = window.VC;
  const state = {
    frequency: "quarter",
    primaryKey: "net_profit",
    stmtType: "income",
    stmtKey: null,
    dashboard: null,
    balanceData: null,
    incomeData: null,
    incomeFrequency: "single", // single=差分单季 / cumulative=财报原始累计
    cashflowData: null,
    cashflowFrequency: "single", // 现金流同样默认差分单季
    fcfFrequency: "quarter",
    detailScope: "balance", // 弹窗数据源：balance / income / cashflow
    detailFreq: "quarter",
    detailPrimary: null,
    detailOverlay: [],
    explainIndex: {}, // 缓存索引：scope|stmt_type|科目组合|报告期 -> 摘要
    docs: [], // 财报文档清单：供原文摘录与期次入口跳转阅读器
  };

  let dashChart = null;
  let stmtChart = null;
  const DETAIL_COLORS = [
    "#3b82f6", "#f59e0b", "#10b981", "#8b5cf6", "#ef4444", "#06b6d4", "#ec4899", "#84cc16",
  ];

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function indexKey(scope, stmtType, keys, period) {
    return [scope || "", stmtType || "", (keys || []).join(","), period || ""].join("|");
  }

  // 一次取回该标的全部已缓存解释，供各图表 tooltip 直接查表，不产生逐期请求。
  async function loadExplanationIndex() {
    try {
      const data = await getJSON("/api/stock/" + symbol + "/metric-explanation-index");
      for (const item of data.items || []) {
        state.explainIndex[indexKey(item.scope, item.stmt_type, item.keys, item.period)] = item;
      }
    } catch (error) {
      // 索引加载失败时仅失去悬停提示，不影响图表与手动生成
    }
  }

  // 文档清单只取元数据，前端不接触服务端路径；加载失败时跳转退化为「按报告期选择」。
  async function loadDocIndex() {
    try {
      const docs = await getJSON("/api/stock/" + encodeURIComponent(symbol) + "/documents");
      state.docs = Array.isArray(docs) ? docs : [];
    } catch (error) {
      state.docs = [];
    }
  }

  // 摘录自带 period/source，报告期标签形如「2025年报」「2026Q3」，交给共享工具映射。
  function evidenceDoc(e) {
    const find = window.VC && window.VC.findReportDoc;
    if (typeof find !== "function") return null;
    return find(state.docs, e && e.period)
      || find(state.docs, e && e.source)
      || find(state.docs, explainRequest && explainRequest.period);
  }

  function readerUrlFor(request) {
    const doc = request.doc || null;
    const options = {
      symbol: symbol,
      q: request.q || "",
      keywords: request.keywords || "",
      section: request.section || "",
      from: "financials",
    };
    // 没匹配到具体文档时带上报告期，阅读器会自动选期或展示期次清单。
    if (!doc && request.period) options.period = request.period;
    if (window.VC && typeof window.VC.readerUrl === "function") {
      return window.VC.readerUrl(doc ? doc.id : null, options);
    }
    return "/document?symbol=" + encodeURIComponent(symbol) + (doc ? "&doc=" + doc.id : "");
  }

  function cachedHint(scope, stmtType, keys, period) {
    const hit = state.explainIndex[indexKey(scope, stmtType, keys, period)];
    return hit ? hit.summary : "";
  }

  function showError(id, error) {
    const box = document.getElementById(id);
    if (box) box.innerHTML = '<div class="fx-error">' + esc(error && error.message || error) + "</div>";
  }

  function scaled(value, scale) {
    return value == null ? null : Number(value) / (scale || 1);
  }

  function fmt(value, scale, unit) {
    const v = scaled(value, scale);
    if (v == null) return "-";
    const digits = Math.abs(v) >= 100 ? 1 : 2;
    return v.toFixed(digits) + (unit === "%" ? "%" : "");
  }

  // 把报告期标签映射到上年同期标签。财务页出现的格式：
  // 2024Q3 / 2024年报 / 2024年 / 2024-09-30 / 2024，全部按"同一报告期去年"匹配。
  function priorYearLabel(label) {
    const text = String(label == null ? "" : label).trim();
    let match = text.match(/^(\d{4})(Q[1-4])$/i);
    if (match) return String(Number(match[1]) - 1) + match[2].toUpperCase();
    // 主要指标/三大报表的年报标签是「2024年报」，弹窗与 FCF 是「2024年」。
    match = text.match(/^(\d{4})(\s*)(年报|年度|年)$/);
    if (match) return String(Number(match[1]) - 1) + match[2] + match[3];
    match = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
    if (match) {
      return String(Number(match[1]) - 1) + "-" +
        match[2].padStart(2, "0") + "-" + match[3].padStart(2, "0");
    }
    match = text.match(/^(\d{4})$/);
    if (match) return String(Number(match[1]) - 1);
    return null;
  }

  // 同比口径：(本期 - 上年同期) / |上年同期|。分母用绝对值，保证负值区间
  // "亏损收窄"显示为正增长；跨零和基数为 0 时不强行算百分比，改用文字说明。
  function yoyChange(labels, values, index) {
    if (!Array.isArray(labels) || !Array.isArray(values) || index == null) return null;
    const priorLabel = priorYearLabel(labels[index]);
    if (!priorLabel) return null;
    const priorIndex = labels.indexOf(priorLabel);
    if (priorIndex < 0) return null;
    const current = values[index];
    const prior = values[priorIndex];
    if (current == null || current === "-" || prior == null || prior === "-") return null;
    const cur = Number(current);
    const base = Number(prior);
    if (!isFinite(cur) || !isFinite(base) || base === 0) return null;
    if (base < 0 && cur > 0) return { kind: "sign", text: "由负转正" };
    if (base > 0 && cur < 0) return { kind: "sign", text: "由正转负" };
    const pct = (cur - base) / Math.abs(base) * 100;
    return {
      kind: "pct",
      value: pct,
      text: (pct > 0 ? "+" : "") + pct.toFixed(2) + "%",
    };
  }

  // tooltip 内嵌的同比文字。涨用红、跌用绿，跨零用中性强调色。
  function yoyHtml(labels, values, index) {
    const item = yoyChange(labels, values, index);
    if (!item) return "";
    let color = "#64748b";
    if (item.kind === "pct") {
      color = item.value > 0 ? "#dc2626" : (item.value < 0 ? "#16a34a" : "#64748b");
    } else {
      color = item.text === "由负转正" ? "#dc2626" : "#16a34a";
    }
    return '<span style="color:' + color + '">同比 ' + esc(item.text) + "</span>";
  }

  // 服务端已算好的同比（如资产负债表 totals）直接在 tooltip 展示。
  function yoyValueHtml(value) {
    if (value == null || !isFinite(Number(value))) return "";
    const pct = Number(value);
    const color = pct > 0 ? "#dc2626" : (pct < 0 ? "#16a34a" : "#64748b");
    return '<span style="color:' + color + '">同比 ' +
      (pct > 0 ? "+" : "") + pct.toFixed(2) + "%</span>";
  }

  // 默认展示全部历史区间。此前默认只显示最近 24 期，导致早期股价（如美的
  // 2013 年上市以来）在图上被缩放隐藏，用户反馈看不到 2023 年以前的走势。
  // 保留滑块/滚轮，用户仍可自行缩放到近期细节。
  function zoomStart(length) {
    return 0;
  }

  function sparkline(values) {
    const points = values.filter((v) => v != null);
    if (points.length < 2) return "";
    const min = Math.min.apply(null, points);
    const max = Math.max.apply(null, points);
    const range = max - min || 1;
    const width = 120;
    const height = 24;
    const path = values.map((v, i) => {
      if (v == null) return null;
      const x = (i / Math.max(1, values.length - 1)) * width;
      const y = height - 2 - ((v - min) / range) * (height - 4);
      return x.toFixed(1) + "," + y.toFixed(1);
    }).filter(Boolean).join(" ");
    return '<svg class="fx-ratio-spark" viewBox="0 0 ' + width + ' ' + height +
      '" preserveAspectRatio="none"><polyline fill="none" stroke="#3b82f6" stroke-width="1.5" points="' +
      path + '"></polyline></svg>';
  }

  function tooltip(labels, kline, bars, barName, barUnit, barScale, hintFn, caliber) {
    return function (params) {
      const arr = Array.isArray(params) ? params : [params];
      if (!arr.length) return "";
      // 以十字线命中的 x 轴标签反查 index，保证 tooltip 与 axisPointer 指向同一报告期；
      // dataIndex 在跨 grid + dataZoom 时可能与实际悬停点错位，不能直接用。
      let index = labels.indexOf(arr[0].axisValue);
      if (index < 0) index = arr[0].dataIndex;
      if (index == null || index < 0 || !labels[index]) return "";
      const label = labels[index];
      const bar = kline[index];
      // 表头固定为"报告期 + 对应财报周期"，与柱状图、K 线共用同一 index。
      const period = bar && bar.period_start && bar.period_end
        ? esc(bar.period_start) + " ~ " + esc(bar.period_end) +
          (bar.trading_days ? "（" + bar.trading_days + " 个交易日）" : "")
        : "对应报告期";
      const cal = caliber && caliber[label];
      const lines = [
        '<div style="font-weight:600;margin-bottom:4px">' + esc(label) +
          "　<span style=\"font-weight:400;color:#64748b\">财报周期 " + period + "</span></div>",
      ];
      if (cal) {
        lines.push('<div style="color:#b45309;background:#fffbeb;border-left:3px solid #f59e0b;' +
          'padding:3px 6px;margin-bottom:4px">口径提示：' + esc(cal) + "</div>");
      }
      if (bar) {
        lines.push('<div style="color:#64748b">季度K线 开 ' + bar.open + " 收 " + bar.close +
          " 低 " + bar.low + " 高 " + bar.high + "</div>");
      } else {
        lines.push('<div style="color:#94a3b8">该财报周期无对应行情（未上市或停牌）</div>');
      }
      const value = scaled(bars[index], barScale);
      if (value != null) {
        const yoy = yoyHtml(labels, bars, index); // 用原始值算，不受 scale 影响
        lines.push('<div style="border-left:3px solid #3b82f6;padding-left:6px;margin-top:4px">' +
          esc(label) + " " + esc(barName) + " " + value.toFixed(2) + " " + esc(barUnit) +
          (yoy ? "　" + yoy : "") + "</div>");
      }
      if (hintFn) {
        const hint = hintFn(label);
        if (hint) {
          lines.push('<div style="margin-top:6px;padding:6px 8px;background:#eff6ff;' +
            'border-left:3px solid #93c5fd;color:#334155;white-space:normal">' +
            '<b>已缓存解释</b>：' + esc(hint) + "</div>");
        }
      }
      return lines.join("");
    };
  }

  // 上方 K 线与下方柱形共用报告期 x 轴，缩放联动。
  function chartOption(labels, kline, barValues, barName, barUnit, barScale, hintFn, caliber) {
    return {
      animation: false,
      grid: [
        { left: 64, right: 20, top: 28, height: "38%" },
        { left: 64, right: 20, top: "58%", height: "28%" },
      ],
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      xAxis: [
        { type: "category", data: labels, gridIndex: 0, boundaryGap: true,
          axisLabel: { show: false }, axisTick: { show: false } },
        { type: "category", data: labels, gridIndex: 1, boundaryGap: true,
          axisLabel: { color: "#94a3b8", fontSize: 10, hideOverlap: true }, axisTick: { show: false } },
      ],
      yAxis: [
        { scale: true, gridIndex: 0, name: "股价",
          nameTextStyle: { color: "#94a3b8", fontSize: 10 },
          axisLabel: { color: "#94a3b8", fontSize: 10 }, splitLine: { show: false } },
        { scale: true, gridIndex: 1, name: barUnit,
          nameTextStyle: { color: "#64748b", fontSize: 10 },
          axisLabel: { color: "#64748b", fontSize: 10 }, splitLine: { show: false } },
      ],
      dataZoom: [
        { type: "inside", xAxisIndex: [0, 1], start: zoomStart(labels.length), end: 100 },
        { type: "slider", xAxisIndex: [0, 1], height: 18, bottom: 6,
          start: zoomStart(labels.length), end: 100,
          textStyle: { color: "#94a3b8", fontSize: 10 } },
      ],
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross", link: [{ xAxisIndex: "all" }] },
        formatter: tooltip(labels, kline, barValues, barName, barUnit, barScale, hintFn, caliber),
        extraCssText: "max-width:420px;white-space:normal;",
      },
      series: [
        {
          name: "报告期K线", type: "candlestick", xAxisIndex: 0, yAxisIndex: 0,
          // 缺失报告期用 '-' 占位：ECharts 遇到 null 配合 dataZoom 会在内部读 null.value 抛错，
          // 导致整个 setOption 失败、K 线消失。'-' 是官方的空数据占位符。
          data: kline.map((b) => b ? [b.open, b.close, b.low, b.high] : "-"),
          itemStyle: { color: "#dc2626", color0: "#16a34a", borderColor: "#dc2626", borderColor0: "#16a34a" },
        },
        {
          name: barName, type: "bar", xAxisIndex: 1, yAxisIndex: 1,
          // 半年口径退化期用琥珀色，与真单季蓝色区分；tooltip 注明口径。
          data: barValues.map((v, i) => {
            const s = scaled(v, barScale);
            if (s == null) return "-";
            return caliber && caliber[labels[i]]
              ? { value: s, itemStyle: { color: "#f59e0b" } }
              : s;
          }),
          itemStyle: { color: "#3b82f6", borderRadius: [2, 2, 0, 0] },
        },
      ],
    };
  }

  // K 线与柱子都代表同一报告期，点击任一处都可打开该期解释。
  // 用 params.name（category 标签）反查下标，避免 dataZoom 下 dataIndex 错位。
  // 每次 setOption 后重绑，避免切换频率/指标时事件仍指向旧序列。
  function bindPeriodClick(chart, labels, handler) {
    chart.off("click");
    chart.on("click", function (params) {
      if (!params || params.componentType !== "series") return;
      if (params.seriesType !== "bar" && params.seriesType !== "candlestick") return;
      const index = labels.indexOf(params.name);
      if (index < 0) return;
      handler(index, params.seriesIndex, params.seriesType);
    });
  }

  function ensureChart(id, existing) {
    const dom = document.getElementById(id);
    // 自愈：容器若被外部清空（canvas 不在了），旧实例已与 DOM 脱钩，必须重建。
    if (existing && !dom.querySelector("canvas")) {
      try { existing.dispose(); } catch (error) { /* 忽略已销毁实例 */ }
      existing = null;
    }
    if (existing) return existing;
    const chart = echarts.init(dom);
    window.addEventListener("resize", function () { chart.resize(); });
    return chart;
  }

  function renderDashboard() {
    const data = state.dashboard;
    if (!data) return;
    const chips = document.getElementById("primaryChips");
    chips.innerHTML = "";
    for (const item of data.primary) {
      const button = el("button", "fx-chip" + (item.key === state.primaryKey ? " active" : ""),
        item.name);
      button.dataset.key = item.key;
      button.addEventListener("click", function () {
        state.primaryKey = item.key;
        renderDashboard();
      });
      chips.appendChild(button);
    }
    const metric = data.primary.find((m) => m.key === state.primaryKey) || data.primary[0];
    if (!metric) {
      showError("dashboardChart", "暂无主要指标数据");
      return;
    }
    dashChart = ensureChart("dashboardChart", dashChart);
    dashChart.setOption(chartOption(
      data.labels, data.kline, metric.values, metric.name, metric.unit, metric.scale,
      function (label) { return cachedHint("primary", "", [metric.key], label); },
      data.period_caliber
    ), true);
    bindPeriodClick(dashChart, data.labels, function (index) {
      openExplanation({
        period: data.labels[index],
        scope: "primary",
        stmtType: "",
        keys: [metric.key],
      });
    });
    const caliberCount = Object.keys(data.period_caliber || {}).length;
    document.getElementById("dashHint").textContent =
      "共 " + data.labels.length + " 期 · 当前：" + metric.name +
      (caliberCount ? " · " + caliberCount + " 期为半年口径（琥珀色，见提示）" : "");
    document.getElementById("dashboardNote").textContent = (data.notes || []).join(" ");
  }

  function renderStatement() {
    const data = state.dashboard;
    if (!data) return;
    const items = data.statements[state.stmtType] || [];
    const select = document.getElementById("stmtMetric");
    select.innerHTML = "";
    for (const item of items) {
      const option = document.createElement("option");
      option.value = item.key;
      option.textContent = item.name + "（" + item.unit + "）";
      select.appendChild(option);
    }
    if (!items.length) {
      stmtChart = ensureChart("statementChart", stmtChart);
      stmtChart.clear();
      document.getElementById("statementTable").innerHTML =
        '<div class="fx-note">当前标的的该报表科目尚未入库。</div>';
      return;
    }
    if (!items.some((i) => i.key === state.stmtKey)) state.stmtKey = items[0].key;
    select.value = state.stmtKey;
    const metric = items.find((i) => i.key === state.stmtKey);
    stmtChart = ensureChart("statementChart", stmtChart);
    stmtChart.setOption(chartOption(
      data.labels, data.kline, metric.values, metric.name, metric.unit, metric.scale,
      function (label) { return cachedHint("statement", state.stmtType, [metric.key], label); },
      data.period_caliber
    ), true);
    bindPeriodClick(stmtChart, data.labels, function (index) {
      openExplanation({
        period: data.labels[index],
        scope: "statement",
        stmtType: state.stmtType,
        keys: [metric.key],
      });
    });

    // 横向展示：表头为报告期（最新在左），数据行为该指标的数值；
    // 原来两列 8 行纵向排列占篇幅，改为两行后一屏可同时比较全部期次。
    const table = el("table", "fx-statement-wide");
    const head = document.createElement("thead");
    const hr = document.createElement("tr");
    hr.appendChild(el("th", null, metric.name + "（" + metric.unit + "）"));
    const start = Math.max(0, data.labels.length - 8);
    const indexes = [];
    for (let i = data.labels.length - 1; i >= start; i--) indexes.push(i);
    for (const i of indexes) hr.appendChild(el("th", null, data.labels[i]));
    head.appendChild(hr);
    table.appendChild(head);
    const tbody = document.createElement("tbody");
    const tr = document.createElement("tr");
    tr.appendChild(el("td", null, "最近 8 期"));
    for (const i of indexes) {
      const td = el("td", null, fmt(metric.values[i], metric.scale, metric.unit));
      const hint = cachedHint("statement", state.stmtType, [metric.key], data.labels[i]);
      if (hint) td.title = "已缓存解释：" + hint + "（" + data.labels[i] + "）";
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
    table.appendChild(tbody);
    const box = document.getElementById("statementTable");
    box.innerHTML = "";
    box.appendChild(table);
  }

  function renderRatios() {
    const data = state.dashboard;
    if (!data) return;
    const box = document.getElementById("ratioGroups");
    box.innerHTML = "";
    if (!data.ratios || !Object.keys(data.ratios).length) {
      box.appendChild(el("div", "fx-note", "当前标的暂无可推导的财务比率。"));
      return;
    }
    for (const group of Object.values(data.ratios)) {
      const card = el("div", "fx-ratio-card");
      card.appendChild(el("h3", null, group.name));
      for (const item of group.items) {
        const row = el("div", "fx-ratio-row");
        row.title = item.formula;
        row.appendChild(el("span", "fx-ratio-name", item.name));
        // 与科目分组明细一致：窗口固定为最近 12 个报告期，不先过滤空值再取点。
        const values = item.values || [];
        const windowStart = Math.max(0, values.length - 12);
        const windowValues = values.slice(windowStart);
        const allLabels = data.labels || [];
        const windowLabels = allLabels.slice(Math.max(0, allLabels.length - windowValues.length));
        const pairs = windowValues
          .map((v, i) => ({ v, label: windowLabels[i] || "" }))
          .filter((x) => x.v != null);
        const first = pairs.length ? pairs[0].label : "";
        const last = pairs.length ? pairs[pairs.length - 1].label : "";
        const rangeText = pairs.length >= 2
          ? first + "~" + last
          : (pairs.length === 1 ? (first || "单期") : "近12期无数据");
        const sparkHolder = el("span", "fx-spark-holder");
        sparkHolder.innerHTML = sparkline(windowValues);
        sparkHolder.appendChild(el("small", "fx-spark-range", rangeText));
        sparkHolder.setAttribute(
          "title",
          "统计窗口 " + (windowLabels[0] || "-") + " ~ " +
          (windowLabels[windowLabels.length - 1] || "-") +
          "（最近 " + windowValues.length + " 个报告期）；" +
          (pairs.length
            ? "窗口内有值点 " + first + " ~ " + last + "（" + pairs.length + " 期）"
            : "窗口内无披露")
        );
        row.appendChild(sparkHolder);
        const value = el("span", "fx-ratio-value", fmt(
          item.values[item.values.length - 1], item.scale, item.unit
        ));
        const unitLabel = el("small", null, item.unit);
        value.appendChild(unitLabel);
        row.appendChild(value);
        card.appendChild(row);
      }
      box.appendChild(card);
    }
  }

  async function loadDashboard() {
    // 不要清空图表容器：ECharts 的 canvas 是它的子节点，innerHTML 覆盖会让实例与 DOM 脱钩，
    // 之后 setOption 画到一个已经不在文档里的 canvas 上，表现为 K 线「加载不出来」。
    document.getElementById("dashHint").textContent = "加载中…";
    const data = await getJSON(
      "/api/stock/" + symbol + "/financial-dashboard?frequency=" + state.frequency
    );
    state.dashboard = data;
    renderDashboard();
    renderStatement();
    renderRatios();
  }

  async function loadNarrative(refresh) {
    const box = document.getElementById("narrativeBox");
    box.textContent = "生成中…";
    try {
      const result = await getJSON(
        "/api/stock/" + symbol + "/financial-trend-narrative" + (refresh ? "?refresh=true" : "")
      );
      box.innerHTML = String(result.text || "").split(/\n\s*\n/)
        .map((paragraph) => "<p>" + esc(paragraph) + "</p>").join("");
      document.getElementById("narrativeMeta").textContent =
        (result.source === "llm" ? "LLM 生成" : "模板回退") +
        (result.generated_at ? " · " + result.generated_at.slice(0, 16).replace("T", " ") : "");
    } catch (error) {
      showError("narrativeBox", error);
    }
  }

  async function renderComposition() {
    const rows = await getJSON("/api/stock/" + symbol + "/revenue-composition");
    const latest = rows[0] && rows[0].report_date;
    const table = el("table");
    const head = document.createElement("thead");
    const hr = document.createElement("tr");
    ["维度", "项目", "收入（亿）", "占比"].forEach((t) => hr.appendChild(el("th", null, t)));
    head.appendChild(hr);
    table.appendChild(head);
    const tbody = document.createElement("tbody");
    for (const row of rows.filter((r) => r.report_date === latest)) {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", null, row.dimension === "region" ? "地区" : "产品"));
      tr.appendChild(el("td", null, row.item_name));
      tr.appendChild(el("td", null, row.revenue == null ? "-" : (row.revenue / 1e8).toFixed(2)));
      tr.appendChild(el("td", null, row.ratio == null ? "-" : row.ratio.toFixed(2) + "%"));
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    const box = document.getElementById("composition");
    box.innerHTML = "";
    box.appendChild(table);
  }

  async function renderHolders() {
    const holders = await getJSON("/api/stock/" + symbol + "/holders");
    const holderTable = document.getElementById("holders");
    holderTable.innerHTML = "";
    const hr = document.createElement("tr");
    ["报告期", "排名", "股东名称", "性质", "持股数（股）", "占比（%）"].forEach((t) =>
      hr.appendChild(el("th", null, t)));
    holderTable.appendChild(hr);
    for (const holder of holders.slice(0, 10)) {
      const tr = document.createElement("tr");
      [holder.report_date, holder.rank, holder.holder_name, holder.holder_category,
        holder.hold_num, holder.hold_ratio == null ? "-" : holder.hold_ratio.toFixed(2)]
        .forEach((t) => tr.appendChild(el("td", null, t)));
      holderTable.appendChild(tr);
    }

    const counts = await getJSON("/api/stock/" + symbol + "/shareholder-count");
    const countTable = document.getElementById("holderCount");
    countTable.innerHTML = "";
    const chr = document.createElement("tr");
    ["报告期", "股东户数"].forEach((t) => chr.appendChild(el("th", null, t)));
    countTable.appendChild(chr);
    for (const count of counts) {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", null, count.end_date));
      tr.appendChild(el("td", null, count.holder_count));
      countTable.appendChild(tr);
    }
  }

  // ===== 资产负债表拆解 =====
  function yi(value) {
    return value == null ? null : value / 1e8;
  }
  function fmtYi(value) {
    const v = yi(value);
    return v == null ? "-" : v.toFixed(2);
  }
  function fmtPct(value) {
    return value == null ? "-" : value.toFixed(2) + "%";
  }

  let investPieChart = null;
  let totalsChart = null;
  let fcfChart = null;
  let bridgeChart = null;
  let attributionPieChart = null;
  let expensePieChart = null;
  let cashBridgeChart = null;
  let cashTrendChart = null;

  function renderInvestPie(data) {
    investPieChart = ensureChart("investPie", investPieChart);
    const parts = (data.investment_classes || []).filter((c) => c.latest != null);
    const yoyByName = {};
    parts.forEach((c) => { yoyByName[c.name] = c.yoy; });
    const pieData = parts.map((c) => ({ name: c.name, value: Math.round(yi(c.latest)) }));
    investPieChart.setOption({
      animation: false,
      tooltip: {
        trigger: "item",
        formatter: function (p) {
          const yoy = yoyValueHtml(yoyByName[p.name]);
          return esc(p.name) + "<br>" + p.value + " 亿元（" + p.percent + "%）" +
            (yoy ? "<br>" + yoy : "");
        },
      },
      legend: { type: "scroll", bottom: 0, textStyle: { color: "#94a3b8", fontSize: 10 } },
      series: [{
        type: "pie", radius: ["38%", "68%"], center: ["50%", "44%"],
        label: { color: "#64748b", fontSize: 10, formatter: "{b}\n{d}%" },
        data: pieData.length ? pieData : [{ name: "暂无数据", value: 1 }],
      }],
    }, true);
  }

  function renderBalanceTotals(data) {
    totalsChart = ensureChart("balanceTotals", totalsChart);
    const totals = data.totals || [];
    // 总负债后紧跟流动/非流动两根子柱：总量与结构同时可见，两类颜色区分资产/负债/权益。
    const names = [
      "总资产", "流动资产合计", "非流动资产合计",
      "总负债", "流动负债合计", "非流动负债合计",
      "股东权益",
    ];
    const colors = {
      "总资产": "#1e40af", "流动资产合计": "#60a5fa", "非流动资产合计": "#3b82f6",
      "总负债": "#9f1239", "流动负债合计": "#fb7185", "非流动负债合计": "#f97316",
      "股东权益": "#0f766e",
    };
    const rows = names.map((n) => totals.find((t) => t.name === n)).filter(Boolean);
    const totalLiab = rows.find((r) => r.name === "总负债");
    totalsChart.setOption({
      animation: false,
      grid: { left: 96, right: 46, top: 16, bottom: 20 },
      tooltip: {
        trigger: "axis", axisPointer: { type: "shadow" },
        formatter: function (params) {
          const p = params[0];
          const row = rows.find((r) => r.name === p.name);
          let text = esc(p.name) + "<br>" + p.value + " 亿元";
          if (row && row.latest_date) text += "<br>报告期：" + esc(fmtPeriod(row.latest_date));
          if (row) {
            const yoy = yoyValueHtml(row.yoy);
            if (yoy) text += "<br>" + yoy;
          }
          if (row && totalLiab && totalLiab.latest &&
              (row.name === "流动负债合计" || row.name === "非流动负债合计")) {
            text += "<br>占总负债：" + (row.latest / totalLiab.latest * 100).toFixed(1) + "%";
          }
          return text;
        },
      },
      xAxis: { type: "value", axisLabel: { color: "#94a3b8", fontSize: 10 } },
      yAxis: {
        type: "category", data: rows.map((r) => r.name),
        axisLabel: { color: "#64748b", fontSize: 11 },
      },
      series: [{
        type: "bar", data: rows.map((r) => {
          const v = yi(r.latest);
          return { value: v == null ? "-" : Math.round(v),
                   itemStyle: { color: colors[r.name] || "#3b82f6" } };
        }),
        itemStyle: { borderRadius: [0, 3, 3, 0] },
        label: { show: true, position: "right", color: "#64748b", fontSize: 10,
          formatter: function (p) { return p.value === "-" ? "-" : Number(p.value).toLocaleString(); } },
      }],
    }, true);
  }

  function fmtPeriod(date) {
    if (!date) return "-";
    const parts = date.split("-");
    return parts.length === 3 ? parts[0] + "年" + Number(parts[1]) + "月" + Number(parts[2]) + "日" : date;
  }

  function renderInvestTable(data) {
    const table = el("table");
    const head = document.createElement("thead");
    const hr = document.createElement("tr");
    ["类别 / 子项", "最新金额（亿）", "占总资产", "同比", "来源与期次"].forEach((t) => hr.appendChild(el("th", null, t)));
    head.appendChild(hr); table.appendChild(head);
    const tbody = document.createElement("tbody");
    const classes = data.investment_classes || [];

    // 两组分开：当期主表 + 最近年报补数（仅当期未披露的科目）。更早期次不进表。
    const appendGroup = (title, group) => {
      const headRow = document.createElement("tr");
      headRow.className = "fx-invest-subhead";
      const cell = el("td", null, title);
      cell.colSpan = 5;
      headRow.appendChild(cell);
      tbody.appendChild(headRow);
      for (const c of classes) {
        const children = (c.children || []).filter(
          (x) => x.period_group === group && x.display_latest != null
        );
        if (!children.length) continue; // 当期无该科目则整类不显示，避免陈旧/假 0 干扰
        const groupRow = document.createElement("tr");
        groupRow.className = "fx-invest-group";
        if (group === "current") {
          [c.name, fmtYi(c.latest), fmtPct(c.share_of_assets), fmtPct(c.yoy),
           "财报主表 · 当期 " + children.length + " 项"]
            .forEach((t) => groupRow.appendChild(el("td", null, t)));
        } else {
          const sum = children.reduce((acc, x) => acc + x.display_latest, 0);
          const share = children.reduce((acc, x) => acc + (x.display_share_of_assets || 0), 0);
          [c.name, fmtYi(sum), fmtPct(share), "-", "当期未披露 · 取最近年报"]
            .forEach((t) => groupRow.appendChild(el("td", null, t)));
        }
        tbody.appendChild(groupRow);
        for (const child of children) {
          const row = document.createElement("tr");
          row.className = "fx-invest-child" + (child.source === "annual_note" ? " fx-invest-note" : "");
          if (child.quote) row.title = "原文：" + child.quote;
          const srcText = child.source === "annual_note"
            ? (child.source_label || "年报附注") + " · " + fmtPeriod(child.display_date)
            : "财报主表 · " + fmtPeriod(child.display_date);
          ["└ " + child.name, fmtYi(child.display_latest), fmtPct(child.display_share_of_assets),
           fmtPct(child.yoy), srcText]
            .forEach((t) => row.appendChild(el("td", null, t)));
          tbody.appendChild(row);
        }
      }
    };

    appendGroup("当期 · " + fmtPeriod(data.current_period), "current");
    appendGroup("最近年报补充（当期未披露）· " + fmtPeriod(data.recent_annual_period), "recent_annual");
    table.appendChild(tbody);
    const box = document.getElementById("investTable");
    box.innerHTML = ""; box.appendChild(table);
    const totalEl = document.getElementById("investTotal");
    // 合计只累加实际展示的两组子项（当期 + 最近年报），不能用 c.latest——
    // 后者取"最近有值期"，会把 2013 年等陈旧科目算进当前合计。
    const shown = classes.flatMap((c) => c.children || [])
      .filter((x) => (x.period_group === "current" || x.period_group === "recent_annual")
                     && x.display_latest != null);
    const sum = shown.reduce((acc, x) => acc + x.display_latest, 0);
    totalEl.textContent = shown.length
      ? "表内合计约 " + fmtYi(sum) + " 亿（" + (data.currency || "") + "，仅当期与年报补数）"
      : "";

    const noteEl = document.getElementById("investNote");
    if (noteEl) {
      noteEl.textContent =
        "仅列当期（" + fmtPeriod(data.current_period) + "）与最近年报补数（" +
        fmtPeriod(data.recent_annual_period) + "）两组，更早期次不展示。" +
        "蓝色子项取自年报附注，与主表口径不完全一致；当期未披露的项目才进补数组，未用 0 冒充当期值。";
    }
  }

  function renderSections(data, boxId, scope) {
    const box = document.getElementById(boxId);
    if (!box) return;
    box.innerHTML = "";
    const isIncome = scope === "income";
    const isCashflow = scope === "cashflow";
    const isFlow = isIncome || isCashflow;
    const flowFrequency = isIncome ? state.incomeFrequency : state.cashflowFrequency;
    const useCumulative = isFlow && flowFrequency === "cumulative";
    // 所有科目共用同一窗口：以全局最新报告期为终点往前固定 12 期。
    // 不能先过滤 null 再取最后 12 个有值点——停更科目会把几年前的老数据当成"近期"。
    const allLabels = data.labels || [];
    const windowStart = Math.max(0, allLabels.length - 12);
    const windowLabels = allLabels.slice(windowStart);
    const windowFull = windowLabels.length
      ? windowLabels[0] + " ~ " + windowLabels[windowLabels.length - 1] : "";
    const recon = {};
    for (const r of data.section_reconciliation || []) recon[r.section] = r;
    for (const [sectionKey, section] of Object.entries(data.sections || {})) {
      const card = el("div", "fx-ratio-card");
      card.appendChild(el("h3", null, section.name));
      // 对账条：明细合计 vs 财报官方小计，差额不为 0 说明有科目未采集/未单列
      const rec = recon[sectionKey];
      if (rec && rec.detail != null && rec.official != null) {
        const bar = el("div", "fx-recon" + (rec.aligned ? " fx-recon-ok" : " fx-recon-gap"));
        const diffText = rec.diff == null ? "-" :
          (rec.diff > 0 ? "+" : "") + Number(rec.diff / 1e8).toFixed(2);
        bar.textContent = rec.aligned
          ? "明细合计 " + fmtYi(rec.detail) + " 亿 = " + rec.official_name + " " + fmtYi(rec.official) + " 亿 · 已对齐"
          : "明细合计 " + fmtYi(rec.detail) + " 亿 vs " + rec.official_name + " " + fmtYi(rec.official) +
            " 亿 · 差额 " + diffText + " 亿（有科目未单列或未采集）";
        bar.setAttribute("title", "明细为下表各项之和；官方小计取财报主表。差额用于暴露缺失科目。");
        card.appendChild(bar);
      }
      (section.items || []).forEach((item, itemIndex) => {
        // 仅年度披露的原文口径（如海油 DD&A/研发）：无单季值，始终按年度展示，
        // 不在单季口径下拿年度值冒充单季，也不画空的单季迷你图。
        const annualOnly = !!item.annual_only;
        const shown = useCumulative || annualOnly
          ? item.latest
          : (isFlow && item.latest_single != null ? item.latest_single : item.latest);
        if (shown == null) return; // 财报未单列的项不占空间
        const row = el("div", "fx-ratio-row");
        row.title = annualOnly
          ? "仅年度披露（FY），无单季值；按年报口径展示"
          : "点击迷你走势可放大，叠加股价 K 线与其他科目";
        const nameNode = el("span", "fx-ratio-name", item.name);
        if (annualOnly) nameNode.appendChild(el("small", null, " · 仅年度"));
        row.appendChild(nameNode);
        // 值序列按同一窗口截断，保留 null 以反映窗口内停更的报告期
        const series = useCumulative || annualOnly || !isFlow
          ? (item.values || []) : (item.single_values || []);
        const windowValues = series.slice(windowStart);
        const pairs = windowValues
          .map((v, i) => ({ v, label: windowLabels[i] }))
          .filter((x) => x.v != null);
        const first = pairs.length ? pairs[0].label : "";
        const last = pairs.length ? pairs[pairs.length - 1].label : "";
        const years = first && last
          ? (new Date(last) - new Date(first)) / (365.25 * 86400000) : 0;
        const rangeShort = pairs.length >= 2
          ? pairs.length + "期 · " + years.toFixed(1) + "年"
          : (pairs.length === 1 ? "单期" : "近12期无数据");
        const detail = pairs.length
          ? "窗口内有值点 " + first + " ~ " + last +
            "（" + pairs.length + " 期，约 " + years.toFixed(1) + " 年）"
          : "窗口内无披露";
        const outside = item.latest_date && windowLabels.length &&
          item.latest_date < windowLabels[0]
          ? "；该科目最近披露于 " + item.latest_date + "（窗口外，未纳入折线）"
          : "";
        const holder = el("span", "fx-spark-holder");
        holder.innerHTML = sparkline(windowValues.map((v) => (v == null ? null : yi(v))));
        const svg = holder.querySelector("svg.fx-ratio-spark");
        if (svg) {
          // 迷你图即弹窗入口：索引指向原始 items 数组（跳过未单列项不影响下标）
          svg.classList.add("fx-spark-clickable");
          svg.dataset.sec = sectionKey;
          svg.dataset.item = String(itemIndex);
          svg.dataset.scope = scope;
          svg.setAttribute("title", "点击放大：股价 K 线 + 科目柱状图 + 多科目叠加。" + detail);
        }
        if (rangeShort) holder.appendChild(el("small", "fx-spark-range", rangeShort));
        holder.setAttribute("title", "统计窗口 " + windowFull +
          "（最近 " + windowLabels.length + " 个报告期）；" + detail + outside);
        row.appendChild(holder);
        const val = el("span", "fx-ratio-value", fmtYi(shown));
        const share = isIncome ? item.share_of_revenue
          : (isCashflow ? item.share_of_ocf : item.share_of_assets);
        const shareLabel = isIncome ? "占收入 " : (isCashflow ? "占经营现金流 " : "");
        val.appendChild(el("small", null, "亿 · " + shareLabel + fmtPct(share)));
        // 单季值的最近有值期可能与累计数不同（例如 A 股现金流只在早期披露季度），
        // 必须按实际展示的值标期，不能拿 latest_date 冒充。
        const valueDate = isFlow && !useCumulative && !annualOnly
          ? (item.latest_single_date || item.latest_date) : item.latest_date;
        if (valueDate && data.current_period && valueDate !== data.current_period) {
          val.appendChild(el("small", null, " · 补数 " + fmtPeriod(valueDate)));
        }
        if (valueDate) {
          val.setAttribute("title", "该金额对应报告期：" + fmtPeriod(valueDate) +
            (isFlow ? "；" + (annualOnly ? "年度口径（FY）" : (useCumulative ? "累计口径" : "单季口径")) : ""));
        }
        row.appendChild(val);
        card.appendChild(row);
      });
      box.appendChild(card);
    }
  }

  function renderBalanceSections(data) {
    renderSections(data, "balanceSections", "balance");
  }

  function renderIncomeSections(data) {
    renderSections(data, "incomeSections", "income");
  }

  function renderCashflowSections(data) {
    renderSections(data, "cashflowSections", "cashflow");
  }

  function renderFcf(data) {
    const f = data.fcf_history || {};
    const yearly = state.fcfFrequency === "year";
    const src = yearly ? (f.yearly || {}) : f;
    fcfChart = ensureChart("fcfChart", fcfChart);
    const labels = (src.labels || []).filter((_, i) =>
      (src.values || [])[i] != null || (src.ocf || [])[i] != null
    );
    const fcfVals = [], ocfVals = [], priceVals = [], quarterCounts = [];
    (src.labels || []).forEach((label, i) => {
      if (labels.indexOf(label) < 0) return;
      fcfVals.push((src.values || [])[i]);
      ocfVals.push((src.ocf || [])[i]);
      priceVals.push((src.price || [])[i]);
      quarterCounts.push(yearly ? (src.fcf_quarters || [])[i] : null);
    });
    const ccy = data.currency === "HKD" ? "港元" : "元";
    fcfChart.setOption({
      animation: false,
      grid: { left: 56, right: 56, top: 28, bottom: 40 },
      tooltip: { trigger: "axis", axisPointer: { type: "cross" },
        formatter: function (params) {
          const arr = Array.isArray(params) ? params : [params];
          if (!arr.length) return "";
          // dataIndex 在 dataZoom 下会错位，按 x 轴标签反查展示序列下标
          let i = labels.indexOf(arr[0].axisValue);
          if (i < 0) i = arr[0].dataIndex;
          if (i < 0 || !labels[i]) return "";
          const rawBySeries = {
            "自由现金流": fcfVals,
            "经营现金流": ocfVals,
            "期末股价": priceVals,
          };
          const lines = ['<div style="font-weight:600;margin-bottom:4px">' + esc(labels[i]) + "</div>"];
          arr.forEach(function (p) {
            if (p.value == null || p.value === "-") return;
            const isPrice = p.seriesName === "期末股价";
            const color = p.seriesName === "自由现金流" ? "#3b82f6" :
              (p.seriesName === "经营现金流" ? "#f59e0b" : "#10b981");
            const yoy = yoyHtml(labels, rawBySeries[p.seriesName], i);
            lines.push('<div><span style="color:' + color + '">' + (isPrice ? "●" : "■") + "</span> " +
              esc(p.seriesName) + " " + p.value + (isPrice ? " " + ccy : " 亿元") +
              (yoy ? "　" + yoy : "") + "</div>");
          });
          if (yearly && quarterCounts[i]) {
            const n = quarterCounts[i];
            lines.push('<div style="color:' + (n < 4 ? "#b45309" : "#64748b") + '">自由现金流为年内 '
              + n + "/4 个已披露季度合计" + (n < 4 ? "（非完整年度）" : "") + "</div>");
          }
          return lines.join("");
        } },
      legend: { data: ["自由现金流", "经营现金流", "期末股价"], top: 0,
        textStyle: { color: "#94a3b8", fontSize: 10 } },
      xAxis: { type: "category", data: labels, axisLabel: { color: "#94a3b8", fontSize: 10, hideOverlap: true } },
      yAxis: [
        { type: "value", name: "亿元", nameTextStyle: { color: "#94a3b8", fontSize: 10 },
          axisLabel: { color: "#94a3b8", fontSize: 10 }, splitLine: { show: false } },
        { type: "value", name: ccy, position: "right",
          nameTextStyle: { color: "#94a3b8", fontSize: 10 },
          axisLabel: { color: "#10b981", fontSize: 10 }, splitLine: { show: false } },
      ],
      dataZoom: [{ type: "inside", start: zoomStart(labels.length), end: 100 },
        { type: "slider", height: 16, bottom: 6, start: zoomStart(labels.length), end: 100,
          textStyle: { color: "#94a3b8", fontSize: 10 } }],
      series: [
        { name: "自由现金流", type: "bar", barMaxWidth: 20, barGap: "20%",
          data: fcfVals.map((v) => v == null ? "-" : v),
          itemStyle: { color: "#3b82f6", borderRadius: [2, 2, 0, 0] } },
        { name: "经营现金流", type: "bar", barMaxWidth: 20,
          data: ocfVals.map((v) => v == null ? "-" : v),
          itemStyle: { color: "#f59e0b", borderRadius: [2, 2, 0, 0] } },
        { name: "期末股价", type: "line", yAxisIndex: 1,
          data: priceVals.map((v) => v == null ? "-" : v),
          smooth: true, showSymbol: false, connectNulls: true,
          lineStyle: { color: "#10b981", width: 2 }, itemStyle: { color: "#10b981" } },
      ],
    }, true);
    // 点击柱子/折线弹出该期解释（与其它图表一致）：按系列名映射到 fcf 口径的指标键。
    fcfChart.off("click");
    fcfChart.on("click", function (params) {
      if (!params || !params.name) return;
      const key = params.seriesName;
      if (key !== "自由现金流" && key !== "经营现金流" && key !== "期末股价") return;
      openExplanation({ period: params.name, scope: "fcf", stmtType: "", keys: [key] });
    });
    document.getElementById("fcfHint").textContent = f.annual_only
      ? "该标的仅披露年度现金流：FCF 为年报原文 OCF−资本开支全年值 · OCF 年末累计 · 绿线为年末收盘价（右轴 " + ccy + "）"
      : yearly
        ? "按自然年：FCF 为年内已披露季度合计（不足四季会提示） · OCF 年末累计 · 绿线为年末收盘价（右轴 " + ccy + "）"
        : "按财报单季：FCF 原文单季值 · OCF 差分单季值 · 绿线为期末收盘价（右轴 " + ccy + "）";
    document.getElementById("fcfNote").textContent = (src.source || f.source || "") +
      (f.available ? "" : " · 当前标的暂无可抽取的历史 FCF");
  }

  // ===== 科目分组明细弹出层：点击迷你走势放大为 K 线 + 多科目柱状图 =====
  let detailChart = null;
  let detailContext = null; // 当前大图的标签/指标键，供「解释最新一期」按钮复用

  function detailData() {
    if (state.detailScope === "income") return state.incomeData;
    if (state.detailScope === "cashflow") return state.cashflowData;
    return state.balanceData;
  }

  function detailItem(ref) {
    const data = detailData();
    const sec = data && data.sections ? data.sections[ref.sec] : null;
    return sec && sec.items ? sec.items[ref.index] : null;
  }

  function sameRef(a, b) {
    return Boolean(a && b && a.sec === b.sec && a.index === b.index);
  }

  function roundYi(value) {
    const v = yi(value);
    return v == null ? null : Math.round(v * 100) / 100;
  }

  function openDetail(ref, scope) {
    // 必须先切数据源再取科目：利润表小折线点击时若仍按资产负债表取数，
    // 科目索引为空会直接 return，表现为「点了没反应」。
    state.detailScope = scope || "balance";
    const item = detailItem(ref);
    if (!item) return;
    state.detailPrimary = { sec: ref.sec, index: ref.index, name: item.name };
    state.detailOverlay = [];
    const modal = document.getElementById("detailModal");
    modal.hidden = false;
    syncModalScroll();
    document.getElementById("detailTitle").textContent = item.name + " · 历史趋势与股价";
    const isIncome = state.detailScope === "income";
    const isCashflow = state.detailScope === "cashflow";
    const isFlow = isIncome || isCashflow;
    const useSingle = isFlow && item.latest_single != null;
    const shown = useSingle ? item.latest_single : item.latest;
    const shownDate = useSingle
      ? (item.latest_single_date || item.latest_date) : item.latest_date;
    const share = isIncome ? item.share_of_revenue
      : (isCashflow ? item.share_of_ocf : item.share_of_assets);
    const shareBase = isIncome ? "营业收入" : (isCashflow ? "经营现金流" : "总资产");
    const data = detailData();
    document.getElementById("detailMeta").textContent =
      "最新 " + fmtYi(shown) + " 亿（" + fmtPeriod(shownDate) + "） · 占" +
      shareBase + " " + fmtPct(share) +
      " · 币种 " + (data && data.currency ? data.currency : "-") +
      (item.caliber_note ? " · " + item.caliber_note : "");
    document.getElementById("detailOverlayPanel").hidden = true;
    buildOverlayList();
    renderDetail();
  }

  function closeDetail() {
    document.getElementById("detailModal").hidden = true;
    syncModalScroll();
  }

  function buildOverlayList() {
    const box = document.getElementById("detailOverlayList");
    box.innerHTML = "";
    const currentData = detailData();
    const sections = (currentData && currentData.sections) || {};
    for (const [secKey, sec] of Object.entries(sections)) {
      (sec.items || []).forEach((item, index) => {
        if (item.latest == null) return;
        const ref = { sec: secKey, index };
        if (sameRef(ref, state.detailPrimary)) return;
        const label = el("label", "fx-overlay-item");
        label.title = sec.name + " · " + item.name;
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = state.detailOverlay.some((o) => sameRef(o, ref));
        cb.addEventListener("change", function () {
          if (cb.checked) {
            if (state.detailOverlay.length >= 3) {
              cb.checked = false; // 主项 + 最多 3 个叠加 = 4 种数据
              return;
            }
            state.detailOverlay.push(ref);
          } else {
            state.detailOverlay = state.detailOverlay.filter((o) => !sameRef(o, ref));
          }
          updateOverlayCount();
          renderDetail();
        });
        label.appendChild(cb);
        label.appendChild(el("span", null, item.name));
        box.appendChild(label);
      });
    }
    updateOverlayCount();
  }

  function updateOverlayCount() {
    document.getElementById("detailOverlayCount").textContent = String(state.detailOverlay.length);
  }

  function detailValues(item, isYear) {
    if (isYear) return item.yearly_values || [];
    const isIncome = state.detailScope === "income";
    const isCashflow = state.detailScope === "cashflow";
    const frequency = isIncome ? state.incomeFrequency : state.cashflowFrequency;
    // 利润表/现金流量表默认差分单季；切到累计口径时展示财报原始累计数。
    if ((isIncome || isCashflow) && frequency === "cumulative") {
      return item.values || [];
    }
    if (isIncome || isCashflow) {
      // 时点余额没有单季差分值，按原始值展示，不能拿累计数冒充单季流量。
      return item.balance ? (item.values || []) : (item.single_values || item.values || []);
    }
    return item.values || [];
  }

  function renderDetail() {
    const data = detailData();
    if (!data || !state.detailPrimary) return;
    const isYear = state.detailFreq === "year";
    const src = data.period_kline && data.period_kline[isYear ? "year" : "quarter"];
    if (!src) {
      showError("detailChart", "大图数据未就绪，请刷新对应报表拆解后重试");
      return;
    }
    const refs = [state.detailPrimary].concat(state.detailOverlay);
    const lines = refs.map((ref, i) => {
      const item = detailItem(ref) || {};
      return {
        name: item.name || "-",
        values: detailValues(item, isYear),
        color: DETAIL_COLORS[i % DETAIL_COLORS.length],
        item: item,
      };
    });
    const kline = src.kline || [];
    const indices = [];
    for (let i = 0; i < (src.labels || []).length; i++) {
      // 无行情且所有待展示科目均无值的期不画，避免早年空档占满 x 轴
      if (kline[i] || lines.some((s) => s.values[i] != null)) indices.push(i);
    }
    const labels = indices.map((i) => src.labels[i]);
    const candles = indices.map((i) => kline[i] || null);
    const barData = lines.map((s) => indices.map((i) => {
      const v = roundYi(s.values[i]);
      return v == null ? "-" : v;
    }));
    // 同比按展示窗口的标签查找上年同期；不能用过滤后的 dataIndex 直接取原序列。
    const rawSeries = lines.map((s) => indices.map((i) => s.values[i]));
    // 点击回调需要「展示标签 → 原始序列下标 → 指标键」的映射（indices 已过滤空期）
    detailContext = {
      labels: labels,
      originalIndices: indices,
      keys: lines.map((s) => s.name),
      scope: state.detailScope,
      stmtType: "",
      isYear: isYear,
    };
    detailChart = ensureChart("detailChart", detailChart);
    detailChart.setOption({
      animation: false,
      grid: [
        { left: 70, right: 24, top: 30, height: "36%" },
        { left: 70, right: 24, top: "54%", height: "32%" },
      ],
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      xAxis: [
        { type: "category", data: labels, gridIndex: 0, boundaryGap: true,
          axisLabel: { show: false }, axisTick: { show: false } },
        { type: "category", data: labels, gridIndex: 1, boundaryGap: true,
          axisLabel: { color: "#94a3b8", fontSize: 10, hideOverlap: true }, axisTick: { show: false } },
      ],
      yAxis: [
        { scale: true, gridIndex: 0, name: "股价",
          nameTextStyle: { color: "#94a3b8", fontSize: 10 },
          axisLabel: { color: "#94a3b8", fontSize: 10 }, splitLine: { show: false } },
        { scale: true, gridIndex: 1, name: "亿元",
          nameTextStyle: { color: "#64748b", fontSize: 10 },
          axisLabel: { color: "#64748b", fontSize: 10 }, splitLine: { show: false } },
      ],
      dataZoom: [
        { type: "inside", xAxisIndex: [0, 1], start: zoomStart(labels.length), end: 100 },
        { type: "slider", xAxisIndex: [0, 1], height: 18, bottom: 6,
          start: zoomStart(labels.length), end: 100,
          textStyle: { color: "#94a3b8", fontSize: 10 } },
      ],
      legend: {
        data: lines.map((s) => s.name), top: 2,
        textStyle: { color: "#94a3b8", fontSize: 10 },
      },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross", link: [{ xAxisIndex: "all" }] },
        extraCssText: "max-width:420px;white-space:normal;",
        formatter: function (params) {
          const arr = Array.isArray(params) ? params : [params];
          if (!arr.length) return "";
          let index = labels.indexOf(arr[0].axisValue);
          if (index < 0) index = arr[0].dataIndex;
          if (index < 0 || !labels[index]) return "";
          const bar = candles[index];
          const out = ['<div style="font-weight:600;margin-bottom:4px">' + esc(labels[index]) + "</div>"];
          if (bar) {
            out.push('<div style="color:#64748b">K线 开 ' + bar.open + " 收 " + bar.close +
              " 低 " + bar.low + " 高 " + bar.high +
              (bar.trading_days ? "（" + bar.trading_days + " 个交易日）" : "") + "</div>");
          } else {
            out.push('<div style="color:#94a3b8">该报告期无对应行情</div>');
          }
          lines.forEach(function (s, seriesIndex) {
            const original = indices[index];
            const v = roundYi(s.values[original]);
            if (v == null) return;
            const yoy = yoyHtml(labels, rawSeries[seriesIndex], index);
            out.push('<div><span style="color:' + s.color + '">■</span> ' + esc(s.name) +
              " " + v.toFixed(2) + " 亿元" + (yoy ? "　" + yoy : "") + "</div>");
            const quarters = isYear && s.item ? s.item.yearly_quarters : null;
            const n = quarters && quarters[original];
            if (n != null) {
              out.push('<div style="color:' + (n < 4 ? "#b45309" : "#64748b") +
                ';margin-left:14px">年内 ' + n + "/4 个已披露季度合计" +
                (n < 4 ? "（非完整年度）" : "") + "</div>");
            }
          });
          const barParam = arr.find(function (p) { return p.seriesType === "bar"; });
          const itemIndex = barParam ? barParam.seriesIndex - 1 : 0;
          const keys = itemIndex > 0
            ? [detailContext.keys[itemIndex]]
            : detailContext.keys.slice(0);
          const hint = cachedHint(state.detailScope, "", keys, labels[index]);
          if (hint) {
            out.push('<div style="margin-top:6px;padding:6px 8px;background:#eff6ff;' +
              'border-left:3px solid #93c5fd;color:#334155;white-space:normal">' +
              "<b>已缓存解释</b>：" + esc(hint) + "</div>");
          }
          return out.join("");
        },
      },
      series: [
        {
          name: "报告期K线", type: "candlestick", xAxisIndex: 0, yAxisIndex: 0,
          data: candles.map((b) => b ? [b.open, b.close, b.low, b.high] : "-"),
          itemStyle: { color: "#dc2626", color0: "#16a34a",
            borderColor: "#dc2626", borderColor0: "#16a34a" },
        },
      ].concat(lines.map((s, i) => ({
        name: s.name, type: "bar", xAxisIndex: 1, yAxisIndex: 1,
        barMaxWidth: 22, barGap: "20%",
        data: barData[i],
        itemStyle: { color: s.color, borderRadius: [2, 2, 0, 0] },
      }))),
    }, true);
    // seriesIndex 0 是 K 线，1..N 依次是主项与叠加项；点击柱子对该指标组做解释
    bindPeriodClick(detailChart, labels, function (dataIndex, seriesIndex, seriesType) {
      const original = detailContext.originalIndices[dataIndex];
      const src = data.period_kline[isYear ? "year" : "quarter"];
      const itemIndex = seriesType === "candlestick" ? 0 : seriesIndex - 1;
      // 点主柱或 K 线：把叠加的多指标一起解释；点叠加柱：只解释该项
      const keys = itemIndex > 0
        ? [detailContext.keys[itemIndex]]
        : detailContext.keys.slice(0);
      openExplanation({
        period: src.labels[original],
        scope: state.detailScope,
        stmtType: "",
        keys: keys,
      });
    });
    requestAnimationFrame(function () { detailChart.resize(); });
    const isFlow = state.detailScope === "income" || state.detailScope === "cashflow";
    const flowFrequency = state.detailScope === "income"
      ? state.incomeFrequency : state.cashflowFrequency;
    const basis = isYear
      ? (isFlow ? "年度累计/已披露季度合计（不足四季会提示）" : "年度（取当年末时点值）")
      : (isFlow
          ? (flowFrequency === "cumulative" ? "财报累计值" : "差分单季值")
          : "单季时点值");
    document.getElementById("detailHint").textContent =
      "共 " + labels.length + " 期 · " + basis + " · 叠加 " + state.detailOverlay.length + "/3";
  }

  // ===== 单期指标解释弹窗 =====
  let explainRequest = null;
  let explainSeq = 0; // 快速切换报告期时丢弃过期的缓存读取结果

  function syncModalScroll() {
    const detailOpen = !document.getElementById("detailModal").hidden;
    const explainOpen = !document.getElementById("explainModal").hidden;
    document.body.style.overflow = (detailOpen || explainOpen) ? "hidden" : "";
  }

  function explainParams() {
    const params = new URLSearchParams({
      period: explainRequest.period,
      scope: explainRequest.scope,
      keys: explainRequest.keys.join(","),
    });
    if (explainRequest.stmtType) params.set("stmt_type", explainRequest.stmtType);
    return params;
  }

  // 打开弹窗时先读缓存：命中则秒显历史解释，绝不触发模型调用。
  async function loadCachedExplanation(seq) {
    const params = explainParams();
    params.set("cached_only", "true");
    try {
      const result = await getJSON(
        "/api/stock/" + symbol + "/metric-explanation?" + params.toString()
      );
      if (seq !== explainSeq || !result.available) return;
      renderExplanation(result, "cache");
    } catch (error) {
      // 缓存读取失败不影响用户手动生成
    }
  }

  function openExplanation(request) {
    const seq = ++explainSeq;
    explainRequest = request;
    document.getElementById("explainModal").hidden = false;
    syncModalScroll();
    document.getElementById("explainTitle").textContent =
      request.period + " · " + request.keys.join("、");
    document.getElementById("explainMeta").textContent =
      "点击生成后读取该报告期财报原文 · 数字由代码计算，模型只做解释";
    const find = window.VC && window.VC.findReportDoc;
    const periodDoc = typeof find === "function" ? find(state.docs, request.period) : null;
    const reportLink = document.getElementById("explainOpenReport");
    if (reportLink) {
      reportLink.href = readerUrlFor({ doc: periodDoc, period: request.period });
      reportLink.title = periodDoc
        ? "打开「" + (periodDoc.period || "") + " " + (periodDoc.doc_type || "") + "」原文"
        : "打开财报阅读器并选择该报告期";
    }
    document.getElementById("explainFacts").innerHTML = "";
    document.getElementById("explainText").textContent =
      "点击「生成解释」后，系统会先让模型确定检索词、读取对应报告期财报原文，再生成解释。";
    document.getElementById("explainStatus").textContent = "检查历史缓存…";
    document.getElementById("explainEvidenceBox").hidden = true;
    loadCachedExplanation(seq);
  }

  function closeExplanation() {
    document.getElementById("explainModal").hidden = true;
    syncModalScroll();
  }

  function renderExplanation(result, mode) {
    const factsBox = document.getElementById("explainFacts");
    factsBox.innerHTML = "";
    for (const item of result["指标"] || []) {
      const card = el("div", "fx-explain-fact");
      card.appendChild(el("b", null, item["指标"]));
      const value = el("span", null,
        (item["当期值"] == null ? "-" : Number(item["当期值"]).toFixed(2)) +
        " " + (item["单位"] || ""));
      card.appendChild(value);
      const yoy = item["同比%"] == null ? "-" : Number(item["同比%"]).toFixed(2) + "%";
      const qoq = item["环比%"] == null ? "-" : Number(item["环比%"]).toFixed(2) + "%";
      card.appendChild(el("small", null, "同比 " + yoy + " · 环比 " + qoq));
      factsBox.appendChild(card);
    }
    document.getElementById("explainText").textContent = result.text || "";
    const evidence = result["财报原文证据"] || [];
    const evBox = document.getElementById("explainEvidenceBox");
    const evList = document.getElementById("explainEvidence");
    evList.innerHTML = "";
    if (evidence.length) {
      for (const e of evidence) {
        const div = el("div", "fx-evidence-item fx-evidence-item-evidence");
        const meta = el("div", "fx-evidence-meta",
          (e.source || "-") + " · " + (e.period || "-") + " · 命中：" + (e.keywords || "-"));
        const readBtn = document.createElement("a");
        readBtn.className = "fx-read-btn";
        readBtn.href = readerUrlFor({
          doc: evidenceDoc(e),
          q: e.text,
          keywords: e.keywords,
          section: e.source,
          period: e.period || (explainRequest && explainRequest.period),
        });
        readBtn.setAttribute("target", "_blank");
        readBtn.setAttribute("rel", "noopener noreferrer");
        readBtn.title = "在财报原文中定位这段摘录";
        readBtn.textContent = "阅";
        meta.appendChild(readBtn);
        div.appendChild(meta);
        div.appendChild(el("div", "fx-evidence-text", e.text));
        evList.appendChild(div);
      }
      evBox.hidden = false;
    } else {
      evBox.hidden = true;
    }
    state.explainIndex[indexKey(
      explainRequest.scope, explainRequest.stmtType || "", explainRequest.keys, explainRequest.period
    )] = {
      period: explainRequest.period,
      scope: explainRequest.scope,
      stmt_type: explainRequest.stmtType || "",
      keys: explainRequest.keys.slice(0),
      summary: String(result.text || "").replace(/\s+/g, " ").trim().slice(0, 240),
      generated_at: result.generated_at,
    };
    const cacheLabel = result.cached ? "命中缓存" : (mode === "refresh" ? "已重新生成" : "本次生成");
    document.getElementById("explainStatus").textContent =
      cacheLabel + " · " + (result.source === "llm" ? "模型生成" : "模板回退") +
      (result["检索词来源"] ? " · 检索词" + (result["检索词来源"] === "llm" ? "由模型确定" : "按词表降级") : "") +
      (result.generated_at ? " · " + result.generated_at.slice(0, 16).replace("T", " ") : "");
  }

  async function generateExplanation(refresh) {
    if (!explainRequest) return;
    const seq = explainSeq;
    const status = document.getElementById("explainStatus");
    const text = document.getElementById("explainText");
    status.textContent = "生成中：确定检索词 → 读取财报原文 → 解释…";
    text.textContent = "生成中…";
    try {
      const params = explainParams();
      if (refresh) params.set("refresh", "true");
      const result = await getJSON(
        "/api/stock/" + symbol + "/metric-explanation?" + params.toString()
      );
      if (seq !== explainSeq) return;
      if (!result.available) {
        status.textContent = "提示";
        text.textContent = result.text || "暂无可用数据";
        return;
      }
      renderExplanation(result, refresh ? "refresh" : "generate");
    } catch (error) {
      if (seq !== explainSeq) return;
      status.textContent = "生成失败";
      text.textContent = error && error.message ? error.message : String(error);
    }
  }

  function renderAssociateEvidence(data) {
    const box = document.getElementById("associateEvidence");
    box.innerHTML = "";
    const items = data.associate_evidence || [];
    if (!items.length) {
      box.appendChild(el("div", "fx-note", "未检索到联营/合营公司相关原文片段。"));
      return;
    }
    for (const e of items) {
      const div = el("div", "fx-evidence-item");
      div.appendChild(el("div", "fx-evidence-meta", (e.category || "") + " · " + (e.source || "")));
      div.appendChild(el("div", "fx-evidence-text", e.text));
      box.appendChild(div);
    }
  }

  // ===== 利润表：利润桥瀑布图 + 构成饼图 + 分组明细 =====
  function renderIncomeBridge(data) {
    bridgeChart = ensureChart("incomeBridge", bridgeChart);
    const singleBridge = data.single_profit_bridge || {};
    // 即使历史状态残留为 single，也绝不渲染已被判定不可比的单季桥。
    const useSingle = state.incomeFrequency === "single" && singleBridge.available !== false;
    const bridge = useSingle
      ? (singleBridge.steps ? singleBridge : (data.profit_bridge || {}))
      : (data.profit_bridge || {});
    const steps = bridge.steps || [];
    const base = [], delta = [], colors = [];
    let running = 0; // 亿元
    steps.forEach(function (s) {
      const v = s.value == null ? null : yi(s.value);
      const missing = v == null; // 缺数不画假 0：柱体留空、标签显示 -
      if (s.kind === "check") {
        base.push(0);
        delta.push(missing ? "-" : Math.round(v));
        colors.push("#1e40af");
        running = missing ? 0 : v;
      } else {
        const contrib = missing ? 0 : v * s.sign;
        if (contrib >= 0) {
          base.push(running);
        } else {
          base.push(running + contrib);
        }
        delta.push(missing ? "-" : Math.round(Math.abs(contrib)));
        colors.push(missing ? "#cbd5e1" : (contrib >= 0 ? "#0d9488" : "#ea580c"));
        if (!missing) running += contrib;
      }
    });
    bridgeChart.setOption({
      animation: false,
      grid: { left: 126, right: 64, top: 14, bottom: 22 },
      tooltip: {
        trigger: "axis", axisPointer: { type: "shadow" },
        formatter: function (params) {
          const p = params.find((x) => x.seriesName === "变动") || params[0];
          const s = steps[p.dataIndex] || {};
          let text = esc(s.name) + "<br>" + (s.value == null ? "-" : fmtYi(s.value) + " 亿元");
          text += s.kind === "check" ? " · 财报官方小计" : (s.sign > 0 ? " · 增加利润" : " · 减少利润");
          if (s.diff != null && Math.abs(s.diff) > 0.01) {
            text += "<br><span style='color:#ea580c'>桥计算差额 " +
              Number(s.diff / 1e8).toFixed(2) + " 亿元</span>";
          }
          return text;
        },
      },
      xAxis: { type: "value", axisLabel: { color: "#94a3b8", fontSize: 10 } },
      yAxis: {
        type: "category", inverse: true, data: steps.map((s) => s.name),
        axisLabel: { color: "#64748b", fontSize: 10 },
      },
      series: [
        {
          name: "底座", type: "bar", stack: "bridge", data: base,
          itemStyle: { color: "transparent" },
          emphasis: { itemStyle: { color: "transparent" } },
          tooltip: { show: false },
        },
        {
          name: "变动", type: "bar", stack: "bridge",
          data: delta.map((v, i) => ({
            value: v, itemStyle: { color: colors[i], borderRadius: [0, 2, 2, 0] },
          })),
          label: {
            show: true, position: "right", color: "#64748b", fontSize: 9,
            formatter: function (p) {
                if (p.value === "-") return "-"; // 缺数不冒充 0
                const step = steps[p.dataIndex] || {};
                if (step.value != null && step.value !== 0 && p.value === 0) return "≈0"; // 有值但不足 0.5 亿
                return Number(p.value).toLocaleString();
              },
          },
        },
      ],
    }, true);
  }

  function setPieChart(chart, chartId, parts, palette, basisText) {
    chart = ensureChart(chartId, chart);
    chart.setOption({
      animation: false,
      tooltip: {
        trigger: "item",
        formatter: function (p) {
          return esc(p.name) + "<br>" + p.value + " 亿元（" + p.percent + "%）" +
            (basisText ? "<br><span style='color:#94a3b8'>" + esc(basisText) + "</span>" : "");
        },
      },
      title: basisText ? {
        text: basisText, left: "center", top: 0,
        textStyle: { color: "#64748b", fontSize: 10, fontWeight: "normal" },
      } : undefined,
      legend: { type: "scroll", bottom: 0, textStyle: { color: "#94a3b8", fontSize: 10 } },
      series: [{
        type: "pie", radius: ["35%", "65%"], center: ["50%", "44%"],
        label: { color: "#64748b", fontSize: 10, formatter: "{b}\n{d}%" },
        data: parts.length
          ? parts.map((x, i) => ({
              name: x.name, value: x.value, itemStyle: { color: palette[i % palette.length] },
            }))
          : [{ name: "暂无数据", value: 1, itemStyle: { color: "#cbd5e1" } }],
      }],
    }, true);
    return chart;
  }

  function renderIncomePies(data) {
    const pie = data.pie || {};
    // 与利润桥/表格用同一口径判定：单季不可比时一律回退累计，绝不偷偷用单季饼图值。
    const singleUsable = data.single_profit_bridge
      ? data.single_profit_bridge.available !== false : true;
    const useSingle = state.incomeFrequency === "single" && singleUsable;
    const chosen = (useSingle ? pie.single : pie.cumulative) || {};
    const basis = chosen.basis || (useSingle ? "差分单季值" : "年初至今累计值");
    const period = chosen.period || data.current_period || "-";
    const basisText = basis + " · 报告期 " + fmtPeriod(period);
    const toPart = (x) => ({ name: x.name, value: Math.round(yi(x.value) || 0) });
    attributionPieChart = setPieChart(
      attributionPieChart, "incomeAttributionPie",
      (chosen.netprofit_attribution || pie.netprofit_attribution || []).map(toPart),
      ["#1e40af", "#f59e0b"], basisText
    );
    expensePieChart = setPieChart(
      expensePieChart, "incomeExpensePie",
      (chosen.expense_structure || pie.expense_structure || []).map(toPart),
      ["#dc2626", "#f97316", "#8b5cf6", "#06b6d4"], basisText
    );
  }

  // 瀑布图/饼图点击任意科目块，直接对该科目生成单期解释。
  function bindIncomeChartClick(chart, nameToKey) {
    if (!chart) return;
    chart.off("click"); // setOption 后重复 on 会累积，先解绑
    chart.on("click", function (params) {
      const key = nameToKey[params.name];
      if (!key || !state.incomeData) return;
      openExplanation({
        period: state.incomeData.current_period,
        scope: "income",
        stmtType: "",
        keys: [key],
      });
    });
  }

  function incomeNameToKey(data) {
    const map = {};
    for (const section of Object.values(data.sections || {})) {
      for (const item of section.items || []) map[item.name] = item.name;
    }
    // 港股利润桥用词 → 利润表科目名
    const aliases = {
      "营运收入": "营业收入", "营运支出": "营业成本", "经营溢利": "营业利润",
      "除税前溢利": "利润总额", "除税后溢利": "净利润", "股东应占溢利": "归母净利润",
      "税项": "所得税费用", "融资成本": "财务费用", "联营合营损益": "联营合营投资收益",
    };
    for (const [alias, key] of Object.entries(aliases)) map[alias] = key;
    return map;
  }

  function renderIncomeViews() {
    const data = state.incomeData;
    if (!data) return;
    renderIncomeBridge(data);
    renderIncomePies(data);
    renderIncomeSections(data);
    const nameToKey = incomeNameToKey(data);
    bindIncomeChartClick(bridgeChart, nameToKey);
    bindIncomeChartClick(attributionPieChart, nameToKey);
    bindIncomeChartClick(expensePieChart, nameToKey);
    const incomeSingleUsable = data.single_profit_bridge
      ? data.single_profit_bridge.available !== false : true;
    document.getElementById("incomeMeta").textContent =
      "报告期 " + (data.labels.length ? data.labels[data.labels.length - 1] : "-") +
      " · 财报币种 " + (data.statement_currency || data.currency || "-") +
      " · 共 " + data.labels.length + " 期 · 当前" +
      (state.incomeFrequency === "cumulative" || !incomeSingleUsable ? "累计口径" : "单季口径");
    document.getElementById("incomeNote").textContent = (data.notes || []).join("；");
  }

  // ===== 现金流量表：现金桥瀑布图 + 三大活动走势 + 分组明细 =====
  function renderCashflowBridge(data) {
    cashBridgeChart = ensureChart("cashflowBridge", cashBridgeChart);
    const bridge = state.cashflowFrequency === "cumulative"
      ? (data.cash_bridge || {}) : (data.single_cash_bridge || data.cash_bridge || {});
    const steps = bridge.steps || [];
    const base = [], delta = [], colors = [];
    let running = 0; // 亿元
    steps.forEach(function (s) {
      const v = s.value == null ? null : yi(s.value);
      if (s.kind === "start" || s.kind === "check") {
        base.push(0);
        delta.push(v == null ? "-" : Math.round(v));
        colors.push("#1e40af");
        running = v == null ? 0 : v;
      } else {
        const contrib = v == null ? 0 : v * s.sign;
        if (contrib >= 0) {
          base.push(running);
          delta.push(Math.round(Math.abs(contrib)));
          colors.push("#0d9488");
        } else {
          base.push(running + contrib);
          delta.push(Math.round(Math.abs(contrib)));
          colors.push("#ea580c");
        }
        running += contrib;
      }
    });
    cashBridgeChart.setOption({
      animation: false,
      grid: { left: 126, right: 64, top: 14, bottom: 22 },
      tooltip: {
        trigger: "axis", axisPointer: { type: "shadow" },
        formatter: function (params) {
          const p = params.find((x) => x.seriesName === "变动") || params[0];
          const s = steps[p.dataIndex] || {};
          let text = esc(s.name) + "<br>" + (s.value == null ? "-" : fmtYi(s.value) + " 亿元");
          text += s.kind === "check" ? " · 财报/计算校验锚点"
            : (s.kind === "start" ? " · 期初时点余额" : " · 现金流活动");
          if (s.diff != null && Math.abs(s.diff) > 1) {
            text += "<br><span style='color:#ea580c'>桥计算差额 " +
              Number(s.diff / 1e8).toFixed(2) + " 亿元</span>";
          }
          return text;
        },
      },
      xAxis: { type: "value", axisLabel: { color: "#94a3b8", fontSize: 10 } },
      yAxis: {
        type: "category", inverse: true, data: steps.map((s) => s.name),
        axisLabel: { color: "#64748b", fontSize: 10 },
      },
      series: [
        {
          name: "底座", type: "bar", stack: "bridge", data: base,
          itemStyle: { color: "transparent" },
          emphasis: { itemStyle: { color: "transparent" } },
          tooltip: { show: false },
        },
        {
          name: "变动", type: "bar", stack: "bridge",
          data: delta.map((v, i) => ({
            value: v, itemStyle: { color: colors[i], borderRadius: [0, 2, 2, 0] },
          })),
          label: {
            show: true, position: "right", color: "#64748b", fontSize: 9,
            formatter: function (p) {
                if (p.value === "-") return "-"; // 缺数不冒充 0
                const step = steps[p.dataIndex] || {};
                if (step.value != null && step.value !== 0 && p.value === 0) return "≈0"; // 有值但不足 0.5 亿
                return Number(p.value).toLocaleString();
              },
          },
        },
      ],
    }, true);
  }

  function cashflowNameToKey(data) {
    const map = {};
    for (const section of Object.values(data.sections || {})) {
      for (const item of section.items || []) map[item.name] = item.name;
    }
    const aliases = {
      "经营现金流": "经营活动现金流量净额",
      "投资现金流": "投资活动现金流量净额",
      "筹资现金流": "筹资活动现金流量净额",
      "汇率影响": "汇率变动对现金的影响",
      "现金净增加额": "现金及现金等价物净增加额",
      "期初现金": "期初现金及现金等价物余额",
      "期末现金": "期末现金及现金等价物余额",
    };
    for (const [alias, key] of Object.entries(aliases)) map[alias] = key;
    return map;
  }

  function bindCashflowChartClick(chart, nameToKey, useTrend) {
    if (!chart) return;
    chart.off("click");
    chart.on("click", function (params) {
      if (!params || !state.cashflowData) return;
      const key = nameToKey[useTrend ? params.seriesName : params.name];
      if (!key) return;
      let period = state.cashflowData.current_period;
      if (useTrend) {
        const trend = state.cashflowFrequency === "cumulative"
          ? (state.cashflowData.cash_trend || {}) : (state.cashflowData.single_cash_trend || {});
        const labels = trend.labels || [];
        const index = labels.indexOf(params.name);
        if (index >= 0) period = labels[index];
      }
      openExplanation({ period: period, scope: "cashflow", stmtType: "", keys: [key] });
    });
  }

  function renderCashflowTrend(data) {
    cashTrendChart = ensureChart("cashflowTrend", cashTrendChart);
    const trend = state.cashflowFrequency === "cumulative"
      ? (data.cash_trend || {}) : (data.single_cash_trend || {});
    const labels = trend.labels || [];
    const toYi = (values) => (values || []).map((v) => (v == null ? "-" : Math.round(yi(v))));
    const series = [
      { name: "经营现金流", key: "经营活动现金流量净额", color: "#0d9488", values: toYi(trend.operating) },
      { name: "投资现金流", key: "投资活动现金流量净额", color: "#ea580c", values: toYi(trend.investing) },
      { name: "筹资现金流", key: "筹资活动现金流量净额", color: "#8b5cf6", values: toYi(trend.financing) },
      { name: "期末现金余额", key: "期末现金及现金等价物余额", color: "#f59e0b", values: toYi(trend.balance) },
    ];
    cashTrendChart.setOption({
      animation: false,
      grid: { left: 64, right: 70, top: 24, bottom: 48 },
      legend: { top: 0, textStyle: { color: "#94a3b8", fontSize: 10 } },
      tooltip: {
        trigger: "axis", axisPointer: { type: "cross" },
        formatter: function (params) {
          const arr = Array.isArray(params) ? params : [params];
          if (!arr.length) return "";
          let index = labels.indexOf(arr[0].axisValue);
          if (index < 0) index = arr[0].dataIndex;
          if (index < 0 || !labels[index]) return "";
          const out = ['<div style="font-weight:600;margin-bottom:4px">' + esc(labels[index]) + "</div>"];
          arr.forEach(function (p) {
            if (p.value === "-" || p.value == null) return;
            const src = series.find((s) => s.name === p.seriesName);
            const yoy = src ? yoyHtml(labels, src.values, index) : "";
            out.push('<div><span style="color:' + p.color + '">' +
              (p.seriesType === "line" ? "●" : "■") + "</span> " +
              esc(p.seriesName) + " " + Number(p.value).toLocaleString() + " 亿元" +
              (yoy ? "　" + yoy : "") + "</div>");
          });
          return out.join("");
        },
      },
      xAxis: {
        type: "category", data: labels,
        axisLabel: { color: "#94a3b8", fontSize: 10, hideOverlap: true },
      },
      yAxis: [
        { type: "value", name: "净额（亿元）", scale: true,
          nameTextStyle: { color: "#64748b", fontSize: 10 },
          axisLabel: { color: "#64748b", fontSize: 10 } },
        { type: "value", name: "期末现金（亿元）", scale: true,
          nameTextStyle: { color: "#94a3b8", fontSize: 10 },
          axisLabel: { color: "#94a3b8", fontSize: 10 }, splitLine: { show: false } },
      ],
      dataZoom: [
        { type: "inside", start: zoomStart(labels.length), end: 100 },
        { type: "slider", height: 16, bottom: 6, start: zoomStart(labels.length), end: 100,
          textStyle: { color: "#94a3b8", fontSize: 10 } },
      ],
      series: series.map((s, i) => ({
        name: s.name,
        type: i === 3 ? "line" : "bar",
        yAxisIndex: i === 3 ? 1 : 0,
        data: s.values,
        barMaxWidth: i === 3 ? undefined : 20,
        smooth: i === 3,
        symbolSize: i === 3 ? 5 : undefined,
        itemStyle: { color: s.color, borderRadius: i === 3 ? undefined : [2, 2, 0, 0] },
        lineStyle: i === 3 ? { color: s.color, width: 2 } : undefined,
      })),
    }, true);
  }

  function renderCashflowViews() {
    const data = state.cashflowData;
    if (!data) return;
    renderCashflowBridge(data);
    renderCashflowTrend(data);
    renderCashflowSections(data);
    const nameToKey = cashflowNameToKey(data);
    bindCashflowChartClick(cashBridgeChart, nameToKey, false);
    bindCashflowChartClick(cashTrendChart, nameToKey, true);
    document.getElementById("cashflowMeta").textContent =
      "报告期 " + (data.labels.length ? data.labels[data.labels.length - 1] : "-") +
      " · 币种 " + (data.currency || "-") + " · 共 " + data.labels.length + " 期 · 当前" +
      (state.cashflowFrequency === "cumulative" ? "累计口径" : "单季口径");
    document.getElementById("cashflowNote").textContent = (data.notes || []).join("；");
  }

  async function loadCashflowBreakdown() {
    document.getElementById("cashflowMeta").textContent = "加载中…";
    try {
      const data = await getJSON("/api/stock/" + symbol + "/cashflow-breakdown");
      state.cashflowData = data;
      // 仅披露年度现金流的标的（如中海油）：强制年度 FCF 口径并禁用单季按钮，
      // 避免空白单季图被误读为数据缺失。
      const fcf = data.fcf_history || {};
      const annualOnly = !!fcf.annual_only;
      document.querySelectorAll("#fcfFreqSwitch button").forEach((button) => {
        button.disabled = annualOnly && button.dataset.freq !== "year";
        if (annualOnly && button.dataset.freq === "year") {
          document.querySelectorAll("#fcfFreqSwitch button").forEach((b) => b.classList.remove("active"));
          button.classList.add("active");
          state.fcfFrequency = "year";
        }
      });
      renderCashflowViews();
      renderFcf(data);
    } catch (error) {
      showError("cashflowMeta", error);
    }
  }

  async function loadIncomeBreakdown() {
    document.getElementById("incomeMeta").textContent = "加载中…";
    try {
      const data = await getJSON("/api/stock/" + symbol + "/income-breakdown");
      state.incomeData = data;
      // 单季差分若被代码判定为口径不可比，禁用该切换并强制回到财报累计口径。
      const singleUnavailable = data.single_profit_bridge && data.single_profit_bridge.available === false;
      const singleBtn = document.querySelector('#incomeFreqSwitch button[data-freq="single"]');
      const cumulativeBtn = document.querySelector('#incomeFreqSwitch button[data-freq="cumulative"]');
      if (singleBtn && cumulativeBtn) {
        singleBtn.disabled = !!singleUnavailable;
        singleBtn.title = singleUnavailable
          ? (data.single_profit_bridge.reason || "单季差分口径不可比") : "";
        if (singleUnavailable) state.incomeFrequency = "cumulative";
        singleBtn.classList.toggle("active", !singleUnavailable && state.incomeFrequency === "single");
        cumulativeBtn.classList.toggle("active", singleUnavailable || state.incomeFrequency === "cumulative");
      }
      renderIncomeViews();
    } catch (error) {
      showError("incomeMeta", error);
    }
  }

  async function loadBalanceBreakdown() {
    document.getElementById("balanceMeta").textContent = "加载中…";
    try {
      const data = await getJSON("/api/stock/" + symbol + "/balance-breakdown");
      state.balanceData = data;
      document.getElementById("balanceMeta").textContent =
        "报告期 " + (data.labels.length ? data.labels[data.labels.length - 1] : "-") +
        " · 币种 " + (data.currency || "-") + " · 共 " + data.labels.length + " 期";
      renderInvestPie(data);
      renderBalanceTotals(data);
      renderInvestTable(data);
      renderBalanceSections(data);
      renderAssociateEvidence(data);
    } catch (error) {
      showError("balanceMeta", error);
    }
  }

  async function loadBalanceNarrative(refresh) {
    return loadStatementNarrative("balance", refresh);
  }

  // 分组解读的财报原文摘录：逐条展示并可跳阅读器定位，复用指标解释的证据样式。
  function renderStatementEvidence(kind, excerpts) {
    const box = document.getElementById(kind + "Evidence");
    if (!box) return;
    box.innerHTML = "";
    const list = Array.isArray(excerpts) ? excerpts : [];
    if (!list.length) {
      box.appendChild(el("div", "fx-note", "未检索到与该表解读相关的当期财报原文片段。"));
      return;
    }
    for (const e of list) {
      const div = el("div", "fx-evidence-item fx-evidence-item-evidence");
      const meta = el("div", "fx-evidence-meta",
        (e["类别"] || "-") + " · " + (e["来源"] || "-") + " · " + (e["期次"] || "-") +
        (e["命中词"] ? " · 命中：" + e["命中词"] : ""));
      const readBtn = document.createElement("a");
      readBtn.className = "fx-read-btn";
      readBtn.href = readerUrlFor({
        doc: evidenceDoc({ period: e["期次"], source: e["来源"] }),
        q: e["片段"],
        keywords: e["命中词"],
        section: e["来源"],
        period: e["期次"],
      });
      readBtn.setAttribute("target", "_blank");
      readBtn.setAttribute("rel", "noopener noreferrer");
      readBtn.title = "在财报原文中定位这段摘录";
      readBtn.textContent = "阅";
      meta.appendChild(readBtn);
      div.appendChild(meta);
      div.appendChild(el("div", "fx-evidence-text", e["片段"]));
      box.appendChild(div);
    }
  }

  // 利润表 / 现金流量表共用同一套解读加载逻辑，kind 对应 API 路径前缀。
  async function loadStatementNarrative(kind, refresh) {
    const boxId = kind + "Narrative";
    const box = document.getElementById(boxId);
    if (!box) return;
    box.textContent = "解读生成中…";
    try {
      const result = await getJSON(
        "/api/stock/" + symbol + "/" + kind + "-narrative" + (refresh ? "?refresh=true" : "")
      );
      box.innerHTML = String(result.text || "").split(/\n\s*\n/)
        .map((p) => "<p>" + esc(p) + "</p>").join("");
      renderStatementEvidence(kind, result["财报原文摘录"]);
    } catch (error) {
      showError(boxId, error);
    }
  }

  function setFrequency(freq) {
    state.frequency = freq;
    state.stmtKey = null;
    // 顶部与三大表两处频率控件保持同步
    document.querySelectorAll("#freqSwitch button, #stmtFreqSwitch button").forEach((b) => {
      b.classList.toggle("active", b.dataset.freq === freq);
    });
    loadDashboard().catch((error) => showError("dashboardChart", error));
  }

  function bindControls() {
    document.querySelectorAll("#freqSwitch button, #stmtFreqSwitch button").forEach((button) => {
      button.addEventListener("click", () => setFrequency(button.dataset.freq));
    });
    document.querySelectorAll("#fcfFreqSwitch button").forEach((button) => {
      button.addEventListener("click", function () {
        document.querySelectorAll("#fcfFreqSwitch button").forEach((b) => b.classList.remove("active"));
        button.classList.add("active");
        state.fcfFrequency = button.dataset.freq;
        if (state.cashflowData) renderFcf(state.cashflowData);
      });
    });
    // 利润表单季/累计切换：瀑布图、饼图、明细与当前弹窗同步换口径
    document.querySelectorAll("#incomeFreqSwitch button").forEach((button) => {
      button.addEventListener("click", function () {
        if (button.disabled) return;
        document.querySelectorAll("#incomeFreqSwitch button").forEach((b) => b.classList.remove("active"));
        button.classList.add("active");
        state.incomeFrequency = button.dataset.freq;
        if (state.incomeData) renderIncomeViews();
        if (!document.getElementById("detailModal").hidden && state.detailScope === "income") {
          renderDetail();
        }
      });
    });
    // 现金流量表单季/累计切换：现金桥、走势、明细与当前弹窗同步换口径
    document.querySelectorAll("#cashflowFreqSwitch button").forEach((button) => {
      button.addEventListener("click", function () {
        document.querySelectorAll("#cashflowFreqSwitch button").forEach((b) => b.classList.remove("active"));
        button.classList.add("active");
        state.cashflowFrequency = button.dataset.freq;
        if (state.cashflowData) renderCashflowViews();
        if (!document.getElementById("detailModal").hidden && state.detailScope === "cashflow") {
          renderDetail();
        }
      });
    });
    document.querySelectorAll("#stmtTabs button").forEach((button) => {
      button.addEventListener("click", function () {
        document.querySelectorAll("#stmtTabs button").forEach((b) => b.classList.remove("active"));
        button.classList.add("active");
        state.stmtType = button.dataset.type;
        state.stmtKey = null;
        renderStatement();
      });
    });
    document.getElementById("stmtMetric").addEventListener("change", function (event) {
      state.stmtKey = event.target.value;
      renderStatement();
    });
    document.getElementById("refreshNarrative").addEventListener("click", function () {
      loadNarrative(true);
    });
    const refreshBalance = document.getElementById("refreshBalanceNarrative");
    if (refreshBalance) refreshBalance.addEventListener("click", function () {
      loadBalanceNarrative(true);
    });
    ["income", "cashflow"].forEach(function (kind) {
      const name = kind.charAt(0).toUpperCase() + kind.slice(1);
      const button = document.getElementById("refresh" + name + "Narrative");
      if (button) button.addEventListener("click", function () {
        loadStatementNarrative(kind, true);
      });
    });
    // 科目分组明细：点击迷你走势打开大图（资产负债表与利润表共用一套逻辑）
    ["balanceSections", "incomeSections", "cashflowSections"].forEach(function (boxId) {
      const box = document.getElementById(boxId);
      if (!box) return;
      box.addEventListener("click", function (event) {
        const target = event.target;
        const svg = target && target.closest ? target.closest(".fx-spark-clickable") : null;
        if (!svg) return;
        openDetail(
          { sec: svg.dataset.sec, index: Number(svg.dataset.item) },
          svg.dataset.scope || "balance"
        );
      });
    });
    document.querySelectorAll("[data-close-detail]").forEach(function (node) {
      node.addEventListener("click", closeDetail);
    });
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      if (!document.getElementById("explainModal").hidden) closeExplanation();
      else if (!document.getElementById("detailModal").hidden) closeDetail();
    });
    document.querySelectorAll("#detailFreqSwitch button").forEach(function (button) {
      button.addEventListener("click", function () {
        document.querySelectorAll("#detailFreqSwitch button").forEach((b) => b.classList.remove("active"));
        button.classList.add("active");
        state.detailFreq = button.dataset.freq;
        renderDetail();
      });
    });
    document.getElementById("detailOverlayBtn").addEventListener("click", function () {
      const panel = document.getElementById("detailOverlayPanel");
      panel.hidden = !panel.hidden;
      if (!panel.hidden) buildOverlayList();
    });
    // 不依赖必须点中柱子：直接对当前主科目 + 当前口径的最新报告期发起解释。
    document.getElementById("detailExplainBtn").addEventListener("click", function () {
      if (!detailContext || !detailContext.labels.length || !state.detailPrimary) return;
      const data = detailData();
      const src = data && data.period_kline
        ? data.period_kline[detailContext.isYear ? "year" : "quarter"] : null;
      if (!src) return;
      const last = detailContext.originalIndices[detailContext.originalIndices.length - 1];
      // 补充口径可能只在年报披露：解释该科目实际最近有值的期次，不解释图表末端空窗。
      const primary = detailItem(state.detailPrimary);
      const isFlow = state.detailScope === "income" || state.detailScope === "cashflow";
      const flowFrequency = state.detailScope === "income"
        ? state.incomeFrequency : state.cashflowFrequency;
      const singleBasis = isFlow && !detailContext.isYear && flowFrequency !== "cumulative";
      const valueDate = primary
        ? (singleBasis
            ? (primary.latest_single_date || primary.latest_date)
            : primary.latest_date)
        : null;
      const period = valueDate
        ? (detailContext.isYear ? String(valueDate).slice(0, 4) + "年" : valueDate)
        : src.labels[last];
      openExplanation({
        period: period,
        scope: state.detailScope,
        stmtType: "",
        keys: [state.detailPrimary.name],
      });
    });
    document.getElementById("detailOverlayClear").addEventListener("click", function () {
      state.detailOverlay = [];
      buildOverlayList();
      renderDetail();
    });
    document.querySelectorAll("[data-close-explain]").forEach(function (node) {
      node.addEventListener("click", closeExplanation);
    });
    document.getElementById("explainGenerate").addEventListener("click", function () {
      generateExplanation(false);
    });
    document.getElementById("explainRefresh").addEventListener("click", function () {
      generateExplanation(true);
    });
  }

  bindControls();
  loadExplanationIndex();
  loadDocIndex();
  loadDashboard().catch((error) => showError("dashboardChart", error));
  loadNarrative(false);
  loadBalanceBreakdown().catch((error) => showError("balanceMeta", error));
  loadBalanceNarrative(false);
  loadStatementNarrative("income", false);
  loadStatementNarrative("cashflow", false);
  loadIncomeBreakdown().catch((error) => showError("incomeMeta", error));
  loadCashflowBreakdown().catch((error) => showError("cashflowMeta", error));
  renderComposition().catch((error) => showError("composition", error));
  renderHolders().catch((error) => showError("holders", error));
})();
