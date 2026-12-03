(function () {
  "use strict";
  const { getJSON } = window.VC;

  const PALETTE = ["#185FA5", "#BA7517", "#1D9E75", "#D4537E", "#7F77DD"];
  const DEFAULT_ACTIVE = ["600519.SH", "000858.SZ"];
  // 本机缓存：同一标的组合 + 估值口径的结果直接复用，关掉页面也不会重复调用模型。
  const CACHE_PREFIX = "vc.compare.v8.";
  const CACHE_TTL_MS = 7 * 24 * 60 * 60 * 1000;
  const state = {
    all: [],
    active: [],
    method: "relative",
    window: 10,
    data: null,
    verdict: null,
    rough: null,
    assetValue: null,
    adjustedNav: null,
    metric: "roe",
    priceView: "absolute",
    charts: {},
    seq: 0,
    localCached: false,
  };

  const METRIC_LABEL = {
    roe: "ROE (%)", net_profit: "净利润（亿元）", ocf: "经营现金流（亿元）",
    fcf: "自由现金流（亿元）", revenue: "营业收入（亿元）",
  };
  const METHOD_LABEL = {
    relative: "相对估值（历史 PE 分位）", graham: "格雷厄姆", ddm: "股利折现", dcf: "现金流折现",
  };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[c]);
  }
  function color(symbol) {
    const idx = state.active.indexOf(symbol);
    return PALETTE[(idx < 0 ? 0 : idx) % PALETTE.length];
  }
  function nameOf(symbol) {
    return (state.data && state.data.meta && state.data.meta[symbol] || {}).name || symbol;
  }
  function sameSymbols(resp, wanted) {
    const got = (resp && Array.isArray(resp.symbols) ? resp.symbols.slice() : []).sort();
    const exp = wanted.slice().sort();
    return got.length === exp.length && got.every((s, i) => s === exp[i]);
  }
  function cacheKey() {
    return CACHE_PREFIX + state.method + "." + state.active.slice().sort().join("_");
  }
  function readLocal() {
    try {
      const raw = localStorage.getItem(cacheKey());
      if (!raw) return null;
      const item = JSON.parse(raw);
      if (!item || Date.now() - item.saved_at > CACHE_TTL_MS) return null;
      if (item.method !== state.method) return null;
      if (!sameSymbols(item.data, state.active)
        || !sameSymbols(item.verdict, state.active)
        || !sameSymbols(item.rough, state.active)
        || !sameSymbols(item.assetValue, state.active)
        || !sameSymbols(item.adjustedNav, state.active)) return null;
      return item;
    } catch (err) {
      return null;
    }
  }
  function writeLocal() {
    try {
      localStorage.setItem(cacheKey(), JSON.stringify({
        saved_at: Date.now(),
        method: state.method,
        symbols: state.active.slice(),
        data: state.data,
        verdict: state.verdict,
        rough: state.rough,
        assetValue: state.assetValue,
        adjustedNav: state.adjustedNav,
      }));
    } catch (err) {
      // 容量超限时后端缓存仍可用，不影响主流程。
    }
  }
  function clearLocal() {
    try { localStorage.removeItem(cacheKey()); } catch (err) { /* 忽略 */ }
  }
  function localStamp(resp) {
    if (!resp || !resp.generated_at) return "";
    const t = new Date(resp.generated_at);
    if (isNaN(t.getTime())) return "";
    return (t.getMonth() + 1) + "/" + t.getDate() + " "
      + String(t.getHours()).padStart(2, "0") + ":" + String(t.getMinutes()).padStart(2, "0");
  }
  function nan(v, digits) {
    if (v == null || !isFinite(v)) return "-";
    return Number(v).toFixed(digits == null ? 2 : digits);
  }
  function pct(v, digits) {
    if (v == null || !isFinite(v)) return "-";
    return (Number(v) * 100).toFixed(digits == null ? 1 : digits) + "%";
  }
  function yi(v) {
    if (v == null || !isFinite(v)) return "-";
    return (Number(v) / 1e8).toFixed(1) + " 亿";
  }
  function chart(id) {
    const node = document.getElementById(id);
    if (!node) return null;
    if (!state.charts[id]) state.charts[id] = echarts.init(node);
    return state.charts[id];
  }
  function sliceYears(years) {
    if (!state.window || !years || !years.length) return years || [];
    return years.slice(-state.window);
  }
  function sliceDates(dates, values) {
    if (!state.window || !dates || !dates.length) return { dates: dates || [], values: values || [] };
    const lastYear = Number(String(dates[dates.length - 1]).slice(0, 4));
    const cutoff = lastYear - state.window;
    const start = dates.findIndex((d) => Number(String(d).slice(0, 4)) >= cutoff);
    const from = start < 0 ? 0 : start;
    return { dates: dates.slice(from), values: (values || []).slice(from) };
  }
  function baseOption(title, yName) {
    return {
      animation: false,
      title: { text: title, left: 8, top: 4, textStyle: { fontSize: 13, fontWeight: 500 } },
      tooltip: {
        trigger: "axis",
        valueFormatter: (v) => (v == null ? "-" : Number(v).toFixed(2)),
      },
      legend: { top: 4, right: 8, type: "scroll", itemWidth: 14, itemHeight: 8 },
      grid: { left: 58, right: 20, top: 42, bottom: 34 },
      xAxis: { type: "category", boundaryGap: false, data: [] },
      yAxis: { type: "value", name: yName || "", scale: true, nameTextStyle: { fontSize: 11 } },
      series: [],
    };
  }
  function slicedPairs(dates, values) {
    const part = sliceDates(dates || [], values || []);
    return part.dates.map((d, i) => [
      d, part.values[i] == null ? null : Number(part.values[i]),
    ]);
  }

  function timeOption(title, yName) {
    const opt = baseOption(title, yName);
    opt.xAxis = { type: "time", boundaryGap: false };
    opt.tooltip = {
      trigger: "axis",
      formatter: (params) => {
        if (!params || !params.length) return "";
        const d = new Date(params[0].axisValue);
        const head = isNaN(d.getTime()) ? "" :
          d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0")
          + "-" + String(d.getDate()).padStart(2, "0");
        const lines = params.map((p) => {
          const v = Array.isArray(p.value) ? p.value[1] : p.value;
          return p.marker + p.seriesName + "：" + (v == null ? "-" : Number(v).toFixed(2));
        });
        return (head ? head + "<br/>" : "") + lines.join("<br/>");
      },
    };
    return opt;
  }

  function setTimeLine(id, title, yName, series) {
    const inst = chart(id);
    if (!inst) return;
    const opt = timeOption(title, yName);
    opt.series = series.map((s) => ({
      name: s.name,
      type: "line",
      showSymbol: s.data.length <= 30,
      symbolSize: 4,
      connectNulls: false,
      lineStyle: { width: 2, color: s.color },
      itemStyle: { color: s.color },
      data: s.data,
    }));
    inst.setOption(opt, true);
  }

  function setLine(id, title, yName, xs, series) {
    const inst = chart(id);
    if (!inst) return;
    const opt = baseOption(title, yName);
    opt.xAxis.data = xs;
    opt.series = series.map((s) => ({
      name: s.name,
      type: "line",
      showSymbol: xs.length <= 30,
      symbolSize: 4,
      connectNulls: false,
      lineStyle: { width: 2, color: s.color },
      itemStyle: { color: s.color },
      data: s.data,
    }));
    inst.setOption(opt, true);
  }

  async function loadStocks() {
    const rows = await getJSON("/api/stocks");
    state.all = (rows || []).map((r) => ({
      symbol: r.symbol || ((r.code || "") + "." + (r.market || "")),
      name: (r.name || "").replace(/\s/g, ""),
    })).filter((r) => r.symbol && r.name);
    state.active = DEFAULT_ACTIVE.filter((s) => state.all.some((r) => r.symbol === s));
    if (!state.active.length && state.all.length) state.active = state.all.slice(0, 2).map((r) => r.symbol);
  }

  function renderChips() {
    const box = document.getElementById("cmp-chips");
    box.innerHTML = "";
    state.all.forEach((item) => {
      const on = state.active.includes(item.symbol);
      const chip = document.createElement("span");
      chip.className = "cmp-chip" + (on ? "" : " off");
      chip.innerHTML = '<span class="cmp-dot" style="background:' + color(item.symbol) + '"></span>' + esc(item.name);
      chip.title = on ? "点击移除" : "点击加入对比";
      chip.onclick = () => toggle(item.symbol);
      box.appendChild(chip);
    });
    document.getElementById("cmp-industry").textContent =
      state.data && state.data.meta && state.data.meta[state.active[0]]
        ? "· " + (state.data.meta[state.active[0]].industry || "") : "";
  }

  async function toggle(symbol) {
    if (state.active.includes(symbol)) {
      if (state.active.length <= 1) return;
      state.active = state.active.filter((s) => s !== symbol);
    } else {
      if (state.active.length >= 5) {
        document.getElementById("cmp-hint").textContent = "最多同时对比 5 家公司，请先移除一家。";
        return;
      }
      state.active.push(symbol);
    }
    await loadData();
  }

  function symbolsParam() {
    return state.active.join(",");
  }

  async function loadData(options) {
    const opts = options || {};
    const refresh = !!opts.refresh;
    const hint = document.getElementById("cmp-hint");
    const btn = document.getElementById("cmp-refresh-all");
    const wanted = state.active.slice();

    // 优先复用本机缓存：重开页面、切回旧组合都不再重复调用模型。
    if (!refresh) {
      const cached = readLocal();
      if (cached) {
        state.seq += 1;  // 命中缓存时也要让在途请求作废，防止旧组合回写
        state.localCached = true;
        state.data = cached.data;
        state.verdict = cached.verdict;
        state.rough = cached.rough;
        state.assetValue = cached.assetValue;
        state.adjustedNav = cached.adjustedNav;
        const stamp = localStamp(state.verdict);
        hint.textContent = "已使用本机缓存 · " + symbolsParam()
          + (stamp ? " · 结论 " + stamp : "")
          + "；点「刷新全部资料」可重新取数与生成。";
        renderAll();
        return true;
      }
    } else {
      clearLocal();
      if (btn) { btn.disabled = true; btn.textContent = "正在刷新…"; }
    }

    hint.textContent = refresh ? "正在重新取数并生成全部资料…" : "正在加载对比数据…";
    renderChips();
    const ticket = ++state.seq;
    const qs = "symbols=" + encodeURIComponent(wanted.join(",")) + "&method=" + encodeURIComponent(state.method);
    try {
      const bump = refresh ? "&_t=" + Date.now() : "";
      const regen = refresh ? "&refresh=true" : "";
      const symQs = "symbols=" + encodeURIComponent(wanted.join(","));
      const [data, verdict, rough, assetValue, adjustedNav] = await Promise.all([
        getJSON("/api/compare/peer-detail?" + qs + bump),
        getJSON("/api/compare/verdict?" + qs + regen),
        getJSON("/api/compare/rough-valuation?" + qs + regen),
        getJSON("/api/compare/asset-value?" + symQs + regen),
        getJSON("/api/compare/adjusted-nav?" + symQs + regen),
      ]);
      if (ticket !== state.seq) return false;  // 已有更新请求，丢弃过期响应
      if (!sameSymbols(data, wanted) || !sameSymbols(verdict, wanted)
        || !sameSymbols(rough, wanted) || !sameSymbols(assetValue, wanted)
        || !sameSymbols(adjustedNav, wanted)) {
        hint.textContent = "标的组合未同步，请点「刷新全部资料」重试。";
        return false;
      }
      state.data = data;
      state.verdict = verdict;
      state.rough = rough;
      state.assetValue = assetValue;
      state.adjustedNav = adjustedNav;
      state.localCached = false;
      writeLocal();
      hint.textContent = data.available
        ? "已对齐 " + data.years.length + " 个报告期 · FCF 为推导口径（OCF−CapEx），非公司直接披露"
        : "数据不可用";
      renderChips();
      renderAll();
      return true;
    } catch (err) {
      hint.textContent = "加载失败：" + err.message;
      return false;
    } finally {
      if (btn && refresh) { btn.disabled = false; btn.textContent = "↻ 刷新全部资料"; }
    }
  }

  function renderAll() {
    renderChips();
    renderVerdict();
    renderDimensions();
    renderDetail();
    renderRevenue();
    renderMetric();
    renderValuation();
    renderRough();
    renderPrice();
    renderNotes();
  }

  function renderVerdict() {
    const box = document.getElementById("verdict-box");
    const meta = document.getElementById("verdict-meta");
    const v = state.verdict && state.verdict.verdict;
    if (!v) {
      box.innerHTML = '<p class="muted">对比结论暂不可用。</p>';
      meta.textContent = "";
      return;
    }
    let stamp = "";
    if (state.verdict.generated_at) {
      const t = new Date(state.verdict.generated_at);
      if (!isNaN(t.getTime())) {
        stamp = " · " + (t.getMonth() + 1) + "/" + t.getDate() + " "
          + String(t.getHours()).padStart(2, "0") + ":" + String(t.getMinutes()).padStart(2, "0");
      }
    }
    meta.textContent = state.localCached
      ? "（本机缓存" + stamp + "）"
      : (state.verdict.from_cache ? "（服务端缓存" + stamp + "）" : "（本次生成" + stamp + "）");
    const winnerName = v.winner && v.winner.name ? v.winner.name : nameOf(v.winner && v.winner.symbol);
    const evidence = (v.winner && v.winner.evidence || []).map((x) => "<li>" + esc(x) + "</li>").join("");
    box.innerHTML =
      '<div class="cmp-verdict-head">' +
        '<span class="cmp-verdict-name">' + esc(winnerName) + "</span>" +
        '<span class="cmp-badge' + (state.verdict.fallback ? " calm" : "") + '">' +
        (state.verdict.fallback ? "仅代码排序" : "相对更值得关注") + "</span>" +
      "</div>" +
      '<p class="cmp-oneliner">' + esc(v.one_liner) + "</p>" +
      '<p class="cmp-reason">' + esc((v.winner || {}).reason) + "</p>" +
      (evidence ? '<ul class="cmp-evidence">' + evidence + "</ul>" : "");
  }

  async function refreshVerdict() {
    const ticket = ++state.seq;
    const wanted = state.active.slice();
    const buttons = document.querySelectorAll(".cmp-verdict-refresh");
    buttons.forEach((btn) => { btn.disabled = true; btn.textContent = "生成中…"; });
    document.getElementById("verdict-box").innerHTML = '<p class="muted">正在重新生成文字结论…</p>';
    try {
      const qs = "symbols=" + encodeURIComponent(wanted.join(","))
        + "&method=" + encodeURIComponent(state.method);
      const verdict = await getJSON("/api/compare/verdict?" + qs + "&refresh=true");
      if (ticket !== state.seq || !sameSymbols(verdict, wanted)) return;
      state.verdict = verdict;
      state.localCached = false;
      writeLocal();
      document.getElementById("cmp-hint").textContent = verdict.available === false
        ? "重新生成失败：" + (verdict.error || "数据不可用")
        : "文字结论已重新生成（当前标的：" + symbolsParam() + "）；新文案已缓存。";
    } catch (err) {
      document.getElementById("cmp-hint").textContent = "重新生成失败：" + err.message;
    } finally {
      renderVerdict();
      renderDimensions();
      renderDetail();
      renderNotes();
      if (state.data) renderMoat(state.data);
      buttons.forEach((btn) => { btn.disabled = false; btn.textContent = "↻ 仅重算结论"; });
    }
  }

  function renderRevenue() {
    const d = state.data;
    if (!d || !d.metrics) return;
    const years = sliceYears(d.years);
    const cut = d.years.length - years.length;
    const rev = d.metrics.revenue || {};
    const valSeries = state.active.map((s) => ({
      name: nameOf(s), color: color(s),
      data: ((rev.values || {})[s] || []).slice(cut).map((v) => (v == null ? null : v / 1e8)),
    }));
    setLine("cmp-revenue", "营业收入（亿元）", "亿元", years, valSeries);
    const growthSeries = state.active.map((s) => ({
      name: nameOf(s), color: color(s),
      data: (((rev.growth || {})[s]) || []).slice(cut).map((v) => (v == null ? null : v * 100)),
    }));
    setLine("cmp-revenue-growth", "营收同比增速（%）", "%", years, growthSeries);
  }

  function renderMetric() {
    const d = state.data;
    if (!d || !d.metrics) return;
    const metric = state.metric;
    const years = sliceYears(d.years);
    const cut = d.years.length - years.length;
    const panel = d.metrics[metric] || {};
    const isRatio = metric === "roe";
    const series = state.active.map((s) => ({
      name: nameOf(s), color: color(s),
      data: ((panel.values || {})[s] || []).slice(cut).map((v) => (v == null || isRatio ? v : v / 1e8)),
    }));
    setLine("cmp-metric-chart", METRIC_LABEL[metric] || metric, isRatio ? "%" : "亿元", years, series);
    const growthSeries = state.active.map((s) => ({
      name: nameOf(s), color: color(s),
      data: ((panel.growth || {})[s] || []).slice(cut).map((v) => (v == null ? null : v * 100)),
    }));
    setLine("cmp-metric-growth", (METRIC_LABEL[metric] || metric) + "同比增速（%）", "%", years, growthSeries);

    const cards = document.getElementById("cmp-metric-cards");
    cards.innerHTML = "";
    state.active.forEach((s) => {
      const seq = ((panel.values || {})[s] || []).slice(cut).filter((v) => v != null);
      const last = seq[seq.length - 1];
      const growth = ((panel.growth || {})[s] || []).slice(cut).filter((v) => v != null);
      const lastGrowth = growth[growth.length - 1];
      const div = document.createElement("div");
      div.className = "cmp-metric-card";
      div.innerHTML =
        '<div class="cmp-metric-label">' + esc(nameOf(s)) + "</div>" +
        '<div class="cmp-metric-row"><span>最新值</span><b>' +
        (isRatio ? nan(last) + "%" : yi(last)) + "</b></div>" +
        '<div class="cmp-metric-row"><span>同比</span><b>' + pct(lastGrowth) + "</b></div>";
      cards.appendChild(div);
    });
    document.getElementById("cmp-metric-note").textContent =
      metric === "fcf"
        ? "自由现金流为代码推导（OCF−CapEx），status=derived；非公司直接披露值。"
        : "比值型指标与金额型指标分开显示；金额单位统一为亿元。";
  }

  function renderValuation() {
    const d = state.data;
    if (!d) return;
    const peSeries = state.active.map((s) => {
      const src = (d.pe_history || {})[s] || {};
      return { name: nameOf(s), color: color(s), data: slicedPairs(src.dates, src.values) };
    });
    setTimeLine("cmp-pe", "PE(TTM) 历史", "倍", peSeries);

    const pbSeries = state.active.map((s) => {
      const src = (d.pb_history || {})[s] || {};
      return { name: nameOf(s), color: color(s), data: slicedPairs(src.dates, src.values) };
    });
    setTimeLine("cmp-pb", "PB 历史", "倍", pbSeries);

    const premInst = chart("cmp-premium");
    if (premInst) {
      const cats = state.active.map(nameOf);
      premInst.setOption({
        animation: false,
        title: { text: "资产法买入溢价 / 安全边际（%）", left: 8, top: 4, textStyle: { fontSize: 13, fontWeight: 500 } },
        tooltip: { trigger: "axis", valueFormatter: (v) => (v == null ? "-" : Number(v).toFixed(1) + "%") },
        grid: { left: 60, right: 20, top: 42, bottom: 34 },
        xAxis: { type: "category", data: cats },
        yAxis: { type: "value", name: "%", nameTextStyle: { fontSize: 11 } },
        series: [{
          name: "溢价率", type: "bar", barWidth: 28,
          data: state.active.map((s) => {
            const p = (d.premium || {})[s] || {};
            const asset = ((state.assetValue || {}).items || {})[s] || {};
            const assetPrem = (asset.computed || {}).premium || {};
            const raw = assetPrem.base != null ? assetPrem.base : p.premium;
            const v = raw == null ? null : Number(raw) * 100;
            return {
              value: v == null ? null : Number(v.toFixed(1)),
              itemStyle: { color: v == null ? "#9ca3af" : (v > 0 ? "#A32D2D" : "#1D9E75") },
            };
          }),
          label: { show: true, position: "top", formatter: (p) => (p.value == null ? "-" : p.value + "%"), fontSize: 11 },
        }],
      }, true);
    }

    renderPremiumTable(d);
    renderMoat(d);
  }

  const GRADE_LABEL = {
    A: "A 财报披露公允价值", B: "B 代理重估", C: "C 保留账面",
  };

  function renderPremiumTable(d) {
    const box = document.getElementById("cmp-premium-table");
    if (!box) return;
    const num = (v, digits) => (v == null || !isFinite(v) ? "-" : Number(v).toFixed(digits == null ? 2 : digits));
    const navItems = ((state.adjustedNav || {}).items) || {};
    const oldItems = ((state.assetValue || {}).items) || {};
    const rows = state.active.map((s) => {
      const x = navItems[s] || {};
      const c = x.computed || {};
      const ps = c.per_share || {};
      const prem = c.premium || {};
      const price = x.price == null ? null : Number(x.price);
      const priceLocal = x.price_in_report_ccy == null ? price : Number(x.price_in_report_ccy);
      const unit = x.quote_currency === "HKD" ? "港元" : "元";
      const priceText = price == null ? "-" : num(price)
        + (unit === "元" ? "" : " " + unit
          + (priceLocal != null && Math.abs(priceLocal - price) > 0.01
            ? "（≈" + num(priceLocal) + " 元）" : ""));
      const base = ps.base == null ? null : Number(ps.base);
      const gap = priceLocal != null && base != null ? priceLocal - base : null;
      const rate = prem.base == null ? null : Number(prem.base);
      const premColor = rate == null ? "#9ca3af" : (rate > 0 ? "#A32D2D" : "#1D9E75");
      return "<tr>" +
        "<td>" + esc(nameOf(s)) + "</td>" +
        "<td>" + priceText + "</td>" +
        "<td>" + num(ps.low) + "</td>" +
        "<td>" + num(base) + "</td>" +
        "<td>" + num(ps.high) + "</td>" +
        "<td>" + num(gap) + "</td>" +
        '<td style="color:' + premColor + '">' +
        (rate == null ? "-" : (rate > 0 ? "+" : "") + (rate * 100).toFixed(1) + "%") + "</td>" +
        "</tr>";
    }).join("");

    // 市值口径：各档每股价值 × 股本 = 该档对应市值；溢价统一相对中枢市值。
    const yi = (v) => (v == null || !isFinite(v) ? "-" : (Number(v) / 1e8).toFixed(0));
    const capRows = state.active.map((s) => {
      const x = navItems[s] || {};
      const cap = (x.computed || {}).market_cap || {};
      const rate = cap.premium_rate_vs_base == null ? null : Number(cap.premium_rate_vs_base);
      const color = rate == null ? "#9ca3af" : (rate > 0 ? "#A32D2D" : "#1D9E75");
      const premium = cap.premium_vs_base == null ? "-" : yi(cap.premium_vs_base);
      return "<tr>" +
        "<td>" + esc(nameOf(s)) + "</td>" +
        "<td>" + yi(cap.current) + "</td>" +
        "<td>" + yi(cap.low) + "</td>" +
        "<td>" + yi(cap.base) + "</td>" +
        "<td>" + yi(cap.high) + "</td>" +
        "<td style=\"color:" + color + "\">" + (cap.premium_vs_base == null ? "-" :
          (cap.premium_vs_base > 0 ? "+" : "") + premium) + "</td>" +
        '<td style="color:' + color + '">' +
        (rate == null ? "-" : (rate > 0 ? "+" : "") + (rate * 100).toFixed(1) + "%") + "</td>" +
        "</tr>";
    }).join("");

    const oldRows = state.active.map((s) => {
      const old = oldItems[s] || {};
      const ps = (old.computed || {}).per_share || {};
      return "<tr><td>" + esc(nameOf(s)) + "</td><td>" + num(ps.base)
        + "</td><td>" + num(((old.computed || {}).premium || {}).base == null
          ? null : Number(((old.computed || {}).premium || {}).base) * 100, 1) + "%</td></tr>";
    }).join("");

    const details = state.active.map((s) => {
      const x = navItems[s] || {};
      const c = x.computed || {};
      const lines = c.lines || [];
      const bridge = c.bridge || {};
      const bits = lines.map((l) => {
        const delta = Number(l.change || 0) / 1e8;
        const title = (l.source || "") + (l.quote ? "｜原文：" + l.quote : "");
        return '<span title="' + esc(title) + '">' + esc(l.label) + " "
          + (l.evidence || "C") + " " + num(Number(l.fair) / 1e8, 0) + "亿"
          + (Math.abs(delta) >= 0.5 ? "（" + (delta > 0 ? "+" : "") + delta.toFixed(0) + "）" : "")
          + "</span>";
      });
      return "<div class=\"cmp-asset-line\"><b>" + esc(nameOf(s)) + "</b> "
        + bits.join(" · ")
        + " <span class=\"muted\">（重估增值 "
        + num(Number(bridge.revaluation_uplift || 0) / 1e8, 0) + " 亿 · 递延税 "
        + num(Number(bridge.deferred_tax || 0) / 1e8, 0) + " 亿 · 税率 "
        + num(Number(c.tax_rate == null ? 0.25 : c.tax_rate) * 100, 0) + "%）</span></div>";
    }).join("");

    box.innerHTML =
      '<h3 class="cmp-subtitle">每股资产价值与溢价明细 <span class="muted">Adjusted NAV（公允价值口径）</span></h3>' +
      '<table class="cmp-table"><thead><tr>' +
      "<th>公司</th><th>现价（元）</th><th>价值下限</th><th>价值中枢</th>" +
      "<th>价值上限</th><th>每股溢价（元）</th><th>溢价率</th>" +
      "</tr></thead><tbody>" + rows + "</tbody></table>" +
      '<h4 class="cmp-subtitle cmp-cap-title">对应市值与市值溢价（亿元）</h4>' +
      '<table class="cmp-table"><thead><tr>' +
      "<th>公司</th><th>当前市值</th><th>下限对应市值</th><th>中枢对应市值</th>" +
      "<th>上限对应市值</th><th>市值溢价（当前−中枢）</th><th>市值溢价率</th>" +
      "</tr></thead><tbody>" + capRows + "</tbody></table>" +
      '<div class="cmp-asset-note"><b>逐项重估依据（悬停看原文，A/B/C 为证据等级）</b>' + details + "</div>" +
      '<details class="cmp-compare-details"><summary>对照：账面分类折价法（格雷厄姆式）</summary>' +
      '<table class="cmp-table"><thead><tr><th>公司</th><th>每股价值</th><th>溢价率</th></tr></thead><tbody>'
      + oldRows + "</tbody></table></details>" +
      '<p class="cmp-formula">口径：Adjusted NAV =（现金 + 公允价值金融资产 + 联营合营公允价值 + 存货可变现净值' +
      " + 固定资产重置值 + 其他资产账面 − 重估增值递延税 − 总负债 − 少数股东权益）/ 总股本。" +
      "<b>A</b> = 财报直接披露公允价值（可上可下，披露口径窄于账面时不静默下调）；" +
      "<b>B</b> = 代理重估（存货 = 账面 ×（1 + 毛利率 × LLM 变现系数），固定资产 = 账面 × LLM 重置系数）；" +
      "<b>C</b> = 保留账面未重估（投资物业成本模式、其他资产残差）。" +
      "重估增值按税率计提递延税负债；账面已按公允价值计量的金融资产不重复上调、不重复计税。" +
      "市值口径：各档对应市值 = 该档每股价值 × 总股本；市值溢价 = 当前市值 − 中枢对应市值，" +
      "溢价率与每股溢价率一致。港股现价与市值均先按汇率折算为财报币种（人民币）。" +
      "保守/乐观档只反映代理系数敏感性，不是概率区间。" +
      "<b>这不是 DCF 内在价值</b>，不为品牌、渠道和盈利能力付钱：高 ROE 轻资产公司市价显著高于资产值属正常。" +
      "上方口径选择只影响估值图与结论解读，本表固定按 Adjusted NAV。</p>";
  }

  function renderRough() {
    const box = document.getElementById("cmp-rough-box");
    const meta = document.getElementById("cmp-rough-meta");
    if (!box) return;
    const n = state.rough && state.rough.narrative;
    if (!state.rough || !state.rough.available || !n) {
      box.innerHTML = '<p class="muted">毛估估数据暂不可用。</p>';
      meta.textContent = "";
      return;
    }
    let stamp = "";
    if (state.rough.generated_at) {
      const t = new Date(state.rough.generated_at);
      if (!isNaN(t.getTime())) {
        stamp = (t.getMonth() + 1) + "/" + t.getDate() + " "
          + String(t.getHours()).padStart(2, "0") + ":" + String(t.getMinutes()).padStart(2, "0");
      }
    }
    meta.textContent = "（" + (state.localCached ? "本机缓存" : state.rough.from_cache ? "服务端缓存" : "本次生成")
      + " · " + (state.rough.fallback ? "仅代码数字" : "LLM 生成")
      + (stamp ? " · " + stamp : "") + "）";
    const items = state.active.map((s) => {
      const item = (n.items || {})[s] || {};
      return '<div class="cmp-rough-item"><b>' + esc(nameOf(s)) + "</b><p>"
        + esc(item.paragraph || "本次数据未提供。") + "</p></div>";
    }).join("");
    box.innerHTML = items
      + (n.summary ? '<div class="cmp-rough-summary">' + esc(n.summary) + "</div>" : "")
      + ((n.data_gaps || []).length
        ? '<p class="cmp-moat-note">口径提示：' + esc((n.data_gaps || []).join("；")) + "</p>" : "");
    renderRoughData();
  }

  function renderRoughData() {
    const el = document.getElementById("cmp-rough-data");
    if (!el) return;
    const payload = state.rough && state.rough.data;
    const items = payload && payload.items;
    if (!items) { el.innerHTML = ""; return; }
    const yi = (v) => (v == null || v === "" ? "-" : Number(v) / 1e8);
    const fmt = (v) => (v == null ? "-" : Number(v).toLocaleString("zh-CN", { maximumFractionDigits: 1 }));
    const pct = (v) => (v == null ? "-" : (Number(v) * 100).toFixed(2) + "%");
    const rows = state.active.map((s) => {
      const x = items[s] || {};
      const o = x.operating_cash || {};
      const f = x.free_cash_flow || {};
      const owner = x.owner_earnings || {};
      const q = x.asset_quality || {};
      const c = x.profit_cycle || {};
      const scenarios = (x.payback_scenarios || []).map((sc) => {
        const years = sc.years == null ? "不成立" : sc.years + " 年";
        return esc(sc.label || "") + " " + years;
      }).join(" · ") || "-";
      const stress = (x.payback_scenarios_stress || []).map((sc) => {
        const years = sc.years == null ? "不成立" : sc.years + " 年";
        return esc(sc.label || "") + " " + years;
      }).join(" · ") || "-";
      return "<tr><td>" + esc(nameOf(s)) + "</td>"
        + "<td>" + fmt(yi(o.operating_cash_need)) + " / " + fmt(yi(o.excess_cash)) + "</td>"
        + "<td>" + fmt(yi(x.interest_bearing_debt)) + " <span class=\"muted\">/ " + fmt(yi(x.total_liabilities)) + "</span></td>"
        + "<td>" + fmt(yi(x.core_business_price)) + " <span class=\"muted\">/ " + fmt(yi(x.core_business_price_stress)) + "</span></td>"
        + "<td>" + fmt(yi(q.fixed_assets)) + " / " + fmt(yi(q.inventory)) + "</td>"
        + "<td>" + fmt(yi(owner.latest_owner_earnings_ex_investments)) + " <span class=\"muted\">/ " + fmt(yi(f.latest_fcf)) + "</span></td>"
        + "<td>" + (q.roe == null ? "-" : Number(q.roe).toFixed(1) + "%")
        + " / " + (q.gross_margin == null ? "-" : Number(q.gross_margin).toFixed(1) + "%") + "</td>"
        + "<td>" + esc(c.cycle_position || "-") + "</td>"
        + "<td>" + scenarios + "<span class=\"muted\"> · 压力 " + stress + "</span></td></tr>";
    }).join("");
    const timings = state.active.map((s) => {
      const x = items[s] || {};
      const q = x.quote || {};
      if (!q.quote_as_of) return "";
      const isHK = q.quote_currency === "HKD";
      const unit = isHK ? "港元" : "人民币";
      const fx = isHK && q.fx_rate
        ? "，原币市值 " + fmt(yi(q.market_cap_original)) + " 亿港元 × " + Number(q.fx_rate).toFixed(5)
          + " = 人民币 " + fmt(yi(x.market_cap)) + " 亿元（" + esc(q.fx_source || "") + " " + esc(q.fx_date || "") + "）"
        : "";
      return esc(nameOf(s)) + "：财报截止 " + esc(x.balance_date || "-")
        + "，股价 " + fmt(q.price) + " " + unit
        + "，行情截止 " + esc(q.quote_as_of) + "（" + esc(q.quote_source || "") + "）"
        + fx + (q.quote_is_stale ? " · 旧快照，非当前价格" : "");
    }).filter(Boolean).join("；");
    el.innerHTML = (timings ? '<p class="cmp-formula">时点口径：' + timings + "。结论以新一期财报为准，股价/市值以当前行情为准。</p>" : "")
      + '<table class="cmp-rough-table"><thead><tr>'
      + "<th>标的</th><th>经营必需 / 超额现金（亿）</th><th>有息 / 总负债（亿）</th>"
      + "<th>核心价 主 / 压力（亿）</th><th>固定资产 / 存货（亿）</th>"
      + "<th>剔除投资后收益 / FCF（亿）</th><th>ROE / 毛利率</th>"
      + "<th>周期位置</th><th>三口径回本 主 / 压力</th>"
      + "</tr></thead><tbody>" + rows + "</tbody></table>"
      + '<p class="cmp-formula">主口径（国际 EV 思路）：企业价值 = 市值 + 有息负债 − 超额现金，'
      + "核心价 = 企业价值 − 非经营投资资产（公允价值投资/权益法联营合营/短期投资/投资物业全额扣除）；"
      + "分母用剔除投资后所有者收益（未扣息所有者收益 − 税后投资收益），与全额扣投资资产配对。"
      + "应付/预收等无息经营负债已进入营运资本，再加进买价会重复计算；"
      + "「市值 − 超额现金 + 总负债 − 非经营资产」只作清算/压力测试，表中列在主口径之后。"
      + "固定资产与存货是经营必需资产、留在生意里不扣，其占比与 ROE/毛利率决定回本假设是否成立。"
      + "当前口径用最近年度值，常态口径用近 5 年中位数 + 近 10 年增速；"
      + "只有近 3 年与前 3 年可比资本开支都齐备时才判定是否加大，数据不足标「无法判定」，不等于未加大；"
      + "港股资本开支仅有 TTM 四季汇总时只用于 FCF 对照，不用于估计维持性开支。"
      + "均不折现，不等于真实投资回收期。</p>";
  }

  async function refreshRough() {
    const btn = document.getElementById("cmp-rough-refresh");
    if (!btn) return;
    const ticket = ++state.seq;
    const wanted = state.active.slice();
    btn.disabled = true;
    btn.textContent = "生成中…";
    document.getElementById("cmp-rough-box").innerHTML = '<p class="muted">正在重新生成毛估估解读…</p>';
    try {
      const qs = "symbols=" + encodeURIComponent(wanted.join(","))
        + "&method=" + encodeURIComponent(state.method);
      const rough = await getJSON("/api/compare/rough-valuation?" + qs + "&refresh=true");
      if (ticket !== state.seq || !sameSymbols(rough, wanted)) return;
      state.rough = rough;
      state.localCached = false;
      writeLocal();
      document.getElementById("cmp-hint").textContent = "毛估估解读已重新生成，新文案已缓存。";
    } catch (err) {
      document.getElementById("cmp-hint").textContent = "毛估估生成失败：" + err.message;
    } finally {
      renderRough();
      btn.disabled = false;
      btn.textContent = "↻ 仅重算毛估估";
    }
  }

  function renderMoat(d) {
    const box = document.getElementById("cmp-moat-box");
    if (!box) return;
    const v = state.verdict && state.verdict.verdict;
    const narrative = (((v && v.dimensions) || []).filter(
      (x) => /护城河|差异化/.test(String(x.dimension || ""))
    )).map((x) =>
      '<p class="cmp-moat-evidence"><b>' + esc(x.dimension) + "（领先：" + esc(nameOf(x.best) || x.best)
      + "）：</b>" + esc(x.comment) + "</p>"
    ).join("");
    const items = state.active.map((s) => {
      const m = (d.meta || {})[s] || {};
      const evidence = (m.moat_evidence || []).map((e) => "<li>" + esc(e) + "</li>").join("");
      return '<div class="cmp-moat-item">' +
        '<div class="cmp-moat-head"><span class="cmp-moat-name">' + esc(nameOf(s)) + "</span>" +
        '<span class="cmp-moat-rating">护城河 ' + esc(m.moat || "未知") + "</span>" +
        '<span class="muted">' + (m.score == null ? "" : "综合评分 " + nan(m.score, 1))
        + (m.rating ? " · " + esc(m.rating) : "") + "</span></div>" +
        (evidence ? '<ul class="cmp-evidence">' + evidence + "</ul>" : "") +
        "</div>";
    }).join("");
    box.innerHTML =
      '<div class="cmp-moat-head"><span class="cmp-moat-name">护城河与差异化</span></div>' +
      '<p class="cmp-moat-note">护城河是代码按毛利率稳定性与 ROE 水平给出的文字评级（宽 &gt; 中 &gt; 窄），' +
      "不是综合评分排名；差异化缺少分产品数据，不做量化排名。文字结论只解释、不改评级。</p>" +
      (narrative ? '<div class="cmp-moat-item">' + narrative + "</div>" : "") +
      items;
  }

  function renderPrice() {
    const d = state.data;
    if (!d || !d.prices) return;
    const series = state.active.map((s) => {
      const src = d.prices[s] || {};
      return {
        name: nameOf(s), color: color(s),
        data: state.priceView === "normalized"
          ? slicedPairs(src.dates, src.normalized)
          : slicedPairs(src.dates, src.values),
      };
    });
    setTimeLine("cmp-price", "股价走势（" + (state.priceView === "normalized" ? "起点=100" : "元") + "）",
      state.priceView === "normalized" ? "" : "元", series);
    const cycles = state.active.map((s) => {
      const m = (d.meta || {})[s] || {};
      return nameOf(s) + "：" + (m.cycle || "-") + "周期";
    }).join("　");
    document.getElementById("cmp-cycle-note").textContent =
      "周期位置由代码基于净利趋势判定（analysis.cycle）：" + cycles + "。色带仅为示意，实际阶段以各公司周期字段为准。";
  }

  function renderDimensions() {
    const v = state.verdict && state.verdict.verdict;
    const box = document.getElementById("cmp-dimensions");
    if (!v || !v.dimensions || !v.dimensions.length) { box.innerHTML = ""; return; }
    box.innerHTML = v.dimensions.map((item) =>
      '<div class="cmp-dim">' +
        '<div class="cmp-dim-title">' + esc(item.dimension) + "</div>" +
        '<div class="cmp-dim-best">领先：' + esc(nameOf(item.best) || item.best) + "</div>" +
        '<div class="cmp-dim-comment">' + esc(item.comment) + "</div>" +
      "</div>"
    ).join("");
  }

  function renderNotes() {
    const d = state.data;
    const ul = document.getElementById("cmp-notes");
    ul.innerHTML = "";
    const notes = (d && d.notes || []).slice();
    if (state.verdict && state.verdict.verdict && state.verdict.verdict.data_gaps) {
      state.verdict.verdict.data_gaps.forEach((g) => notes.push("数据缺口：" + g));
    }
    notes.forEach((note) => {
      const li = document.createElement("li");
      li.textContent = note;
      ul.appendChild(li);
    });
  }

  function renderDetail() {
    const v = state.verdict && state.verdict.verdict;
    const box = document.getElementById("cmp-verdict-detail");
    if (!v) { box.innerHTML = ""; return; }
    const risks = (v.risks || []).map((r) =>
      "<li>" + esc(r.point) + (r.evidence ? "（依据：" + esc(r.evidence) + "）" : "") + "</li>").join("");
    const vv = v.valuation_view || {};
    box.innerHTML =
      "<h3>估值判断</h3><p>" + esc(vv.comment || "本次数据未提供。") + "</p>" +
      ((vv.evidence || []).length ? '<ul class="cmp-evidence"><li>' + vv.evidence.map(esc).join("</li><li>") + "</li></ul>" : "") +
      (risks ? "<h3>风险与口径陷阱</h3><ul class=\"cmp-evidence\">" + risks + "</ul>" : "");
  }

  function bindEvents() {
    document.getElementById("cmp-refresh-all").onclick = () => loadData({ refresh: true });
    document.querySelectorAll(".cmp-verdict-refresh").forEach((btn) => {
      btn.onclick = () => refreshVerdict();
    });
    document.getElementById("cmp-rough-refresh").onclick = () => refreshRough();
    document.getElementById("cmp-method").onchange = (e) => {
      state.method = e.target.value;
      loadData();
    };
    document.getElementById("cmp-window").onchange = (e) => {
      state.window = Number(e.target.value) || 0;
      renderAll();
    };
    document.querySelectorAll("#cmp-metric-tabs .tab").forEach((btn) => {
      btn.onclick = () => {
        document.querySelectorAll("#cmp-metric-tabs .tab").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.metric = btn.dataset.metric;
        renderMetric();
      };
    });
    document.querySelectorAll("#cmp-price-tabs .tab").forEach((btn) => {
      btn.onclick = () => {
        document.querySelectorAll("#cmp-price-tabs .tab").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.priceView = btn.dataset.view;
        renderPrice();
      };
    });
    window.addEventListener("resize", () => {
      Object.values(state.charts).forEach((c) => c && c.resize());
    });
  }

  async function init() {
    bindEvents();
    await loadStocks();
    renderChips();
    await loadData();
  }
  init().catch((err) => {
    document.getElementById("cmp-hint").textContent = "加载失败：" + err.message;
    console.error(err);
  });
})();
