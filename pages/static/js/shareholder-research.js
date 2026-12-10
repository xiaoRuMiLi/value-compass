(function () {
  const symbol = new URLSearchParams(window.location.search).get("symbol") || "000333.SZ";
  const { getJSON, postJSON } = window.VC;
  const charts = {};

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }
  function fmt(v, digits = 2) {
    if (v == null || v === "" || (typeof v === "number" && !isFinite(v))) return "—";
    if (typeof v === "number") return v.toLocaleString("zh-CN", { maximumFractionDigits: digits });
    return esc(v);
  }
  function yi(v, digits = 2) { return v == null ? "—" : fmt(v / 1e8, digits) + " 亿"; }
  function pct(v, digits = 2) { return v == null ? "—" : fmt(v * 100, digits) + "%"; }
  function chart(id) {
    if (!charts[id]) charts[id] = echarts.init(document.getElementById(id));
    return charts[id];
  }
  const baseGrid = { left: 60, right: 60, top: 50, bottom: 40 };

  let DATA = null;

  function renderHeadline(h) {
    const box = document.getElementById("sh-headline");
    const isHk = !!(DATA && DATA.is_hk);
    // 港股不适用的项写「不适用」而不是「—」：后者看起来像数据漏采。
    const na = "不适用（港股）";
    // 市值/股价币种必须显式标出：字段名里的「亿元」不代表人民币。
    const ccy = h.currency || (isHk ? "HKD" : "CNY");
    const yiUnit = ccy === "HKD" ? "亿港元" : ccy === "USD" ? "亿美元" : "亿元";
    const pxUnit = ccy === "HKD" ? " 港元" : ccy === "USD" ? " 美元" : " 元";
    // 行情时点必须写出来：只显示价格不显示日期，会被读成「今天的价格」。
    const pxDate = h.latest_close_date || "";
    const stale = h.price_stale_days;
    const staleNote = stale != null && stale > 4 ? `，距今 ${stale} 天未更新` : "";
    const mvBasis = [
      pxDate ? `收盘价 ${pxDate}` : "",
      h.market_value_shares_date ? `总股本 ${h.market_value_shares_date}` : "",
    ].filter(Boolean).join(" × ");
    const items = [
      ["总市值", h.market_value_yi == null ? "—" : fmt(h.market_value_yi) + " " + yiUnit,
        [mvBasis ? "口径：" + mvBasis : "", ccy === "CNY" ? "" : "未换算为人民币，勿与 A 股市值直接比较"]
          .filter(Boolean).join("；")],
      ["基金持仓", isHk ? na : (h.fund_holdings_total == null ? "—" : fmt(h.fund_holdings_total / 1e8) + " 亿股"),
        isHk ? "东财 F10 不覆盖港股" : (h.fund_holdings_date || "")],
      ["基金持仓市值", isHk ? na : (h.fund_holdings_market_value == null ? "—" : fmt(h.fund_holdings_market_value / 1e8) + " 亿元"), ""],
      ["南向持股", isHk
        ? (h.southbound_shares == null ? "—" : fmt(h.southbound_shares / 1e8) + " 亿股")
        : (h.northbound_shares == null ? "—" : yi(h.northbound_shares, 0) + " 股"),
        isHk ? (h.southbound_date ? h.southbound_date + " 港股通（南向）" : "港股通（南向），无数据")
          : (h.northbound_date || "")],
      ["南向占比", isHk
        ? (h.southbound_ratio == null ? "—" : fmt(h.southbound_ratio) + "%")
        : (h.northbound_ratio == null ? "—" : fmt(h.northbound_ratio) + "%"), ""],
      ["南向持股市值", isHk
        ? (h.southbound_market_cap == null ? "—" : fmt(h.southbound_market_cap / 1e8) + " 亿港元")
        : na, isHk ? (h.southbound_date || "") : "A 股无南向口径"],
      ["股息率 TTM", h.dividend_yield_ttm == null ? "—" : pct(h.dividend_yield_ttm),
        [pxDate ? "近12月每股现金分红 / " + pxDate + " 收盘价" : "近12月每股现金分红 / 最新收盘价",
          isHk ? "同为港元" : ""].filter(Boolean).join("，")],
      ["最新收盘", h.latest_close == null ? "—" : fmt(h.latest_close) + pxUnit,
        pxDate ? pxDate + " 收盘" + staleNote : ""],
    ];
    box.innerHTML = items.map(([k, v, s]) =>
      `<div class="sh-kpi"><span class="k-label">${esc(k)}</span><span class="k-value">${v}</span>${s ? `<span class="k-sub">${esc(s)}</span>` : ""}</div>`
    ).join("");
  }

  // 港股不适用的模块：清空图表并写明原因，避免空白面板被误读成加载失败。
  function renderNotApplicable(chartId, reason) {
    const el = document.getElementById(chartId);
    if (!el) return;
    if (charts[chartId]) { charts[chartId].dispose(); delete charts[chartId]; }
    el.innerHTML = `<div class="empty-note">${esc(reason)}</div>`;
  }

  function renderHolderChart() {
    const th = DATA.top_holders || {};
    if (DATA.is_hk) {
      // 港股没有 A 股式十大股东：用港交所权益披露的主要股东替代，口径单独标注。
      const mh = DATA.hk_major_holders || {};
      const periods = mh.periods || [];
      const title = document.getElementById("sh-holder-title");
      if (title) title.textContent = "主要股东权益披露（港股）";
      if (!periods.length) {
        renderNotApplicable("sh-holder-chart", "港股主要股东权益披露暂无数据，不补 0。");
      } else {
        const p = periods[0];
        const holders = p.holders || [];
        chart("sh-holder-chart").setOption({
          tooltip: {
            trigger: "axis",
            formatter: (ps) => {
              const h = holders[ps[0].dataIndex] || {};
              return `${esc(p.report_date)}<br/>${esc(h.holder_name)}<br/>持股 ` +
                `${fmt(h.hold_shares, 0)} 股<br/>占已发行股 ` +
                `${h.ratio_pct == null ? "—" : fmt(h.ratio_pct) + "%"}` +
                `<br/>股份类型：${esc(h.share_type || "—")}`;
            },
          },
          grid: { left: 180, right: 60, top: 30, bottom: 40 },
          xAxis: { type: "value", name: "占已发行股（%）" },
          yAxis: { type: "category", data: holders.map((h) => h.holder_name) },
          series: [{
            type: "bar",
            data: holders.map((h) => h.ratio_pct),
            itemStyle: { color: "#2c7fb8" },
            label: { show: true, position: "right", formatter: (v) => v.value == null ? "—" : fmt(v.value) + "%" },
          }],
        }, true);
      }
      document.getElementById("sh-holder-count").textContent = periods.length
        ? `${periods[0].report_date} 报告期 · ${(periods[0].holders || []).length} 位主要股东 · 占比按报告期总股本折算`
        : "";
      document.getElementById("sh-holder-turnover").innerHTML =
        `<div class="muted">${esc(mh.note || "")}</div>`;
      document.getElementById("sh-footprint-note").textContent =
        "港股主要股东为权益披露口径，无 A 股式自然人股东连续披露足迹。";
      document.getElementById("sh-footprint").innerHTML =
        '<div class="empty-note">不适用（港股权益披露）</div>';
      return;
    }
    // 港股不披露十大股东：明确写原因，不留空白面板。
    if (!(th.series || []).length) {
      renderNotApplicable("sh-holder-chart", DATA.is_hk
        ? "港股不披露十大股东：东财 A 股 F10 报表对港股返回空。港股只按权益披露口径披露主要股东（≥5%），结构与 A 股不同，本页不混用。"
        : "无十大股东数据。");
      document.getElementById("sh-holder-count").textContent = "";
      document.getElementById("sh-holder-turnover").innerHTML = '<div class="empty-note">无股东更迭数据</div>';
      document.getElementById("sh-footprint-note").textContent = th.individual_note || "";
      document.getElementById("sh-footprint").innerHTML = '<div class="empty-note">无连续披露的自然人股东足迹</div>';
      return;
    }
    const filter = document.getElementById("sh-holder-filter").value.trim();
    const metric = document.getElementById("sh-holder-metric").value;
    let series = th.series || [];
    if (filter) series = series.filter((s) => s.name.toLowerCase().includes(filter.toLowerCase()));
    // 默认取持仓市值/占比最大的前 12 个，避免 50 条折线糊成一团
    if (!filter && series.length > 12) {
      series = series.slice().sort((a, b) => {
        const av = a.points[a.points.length - 1]?.[metric] || 0;
        const bv = b.points[b.points.length - 1]?.[metric] || 0;
        return bv - av;
      }).slice(0, 12);
    }
    document.getElementById("sh-holder-count").textContent =
      `显示 ${series.length} / ${(th.series || []).length} 位股东 · 共 ${th.total_records || 0} 条记录`;
    const allDates = [...new Set(series.flatMap((s) => s.points.map((p) => p.date)))].sort();
    chart("sh-holder-chart").setOption({
      tooltip: { trigger: "axis" },
      legend: { type: "scroll", top: 6, data: series.map((s) => s.name) },
      grid: baseGrid,
      xAxis: { type: "category", data: allDates, axisLabel: { rotate: 30 } },
      yAxis: { type: "value", name: metric === "shares" ? "持股数（股）" : "持股比例（%）" },
      series: series.map((s) => ({
        name: s.name, type: "line", connectNulls: false, showSymbol: allDates.length < 24, symbolSize: 4,
        data: allDates.map((d) => {
          const p = s.points.find((x) => x.date === d);
          return p ? (metric === "shares" ? p.shares : p.ratio) : null;
        }),
      })),
    }, true);

    // 新进/退出（最近 12 期）
    const turns = th.turnover || {};
    const dates = Object.keys(turns).sort().reverse().slice(0, 12);
    document.getElementById("sh-holder-turnover").innerHTML = dates.map((d) => {
      const t = turns[d] || {};
      const ins = (t.entered || []).map((x) => `<span class="enter">+ ${esc(x)}</span>`).join("、");
      const outs = (t.exited || []).map((x) => `<span class="exit">− ${esc(x)}</span>`).join("、");
      return `<div class="turn-row"><span class="turn-date">${esc(d)}</span>${ins || "—"}${outs ? "　" + outs : ""}</div>`;
    }).join("") || '<div class="empty-note">无股东更迭数据</div>';

    // 牛散/自然人足迹
    const fps = th.individual_footprints || [];
    document.getElementById("sh-footprint-note").textContent =
      th.individual_note || "仅记录各期披露持股，未披露的买卖价位不臆测。";
    document.getElementById("sh-footprint").innerHTML = fps.slice(0, 15).map((f) => {
      const up = f.change_shares > 0;
      return `<div class="turn-row"><b>${esc(f.name)}</b> · ${esc(f.first_date)} → ${esc(f.last_date)} · ` +
        `持股 ${fmt(f.first_shares, 0)} → ${fmt(f.last_shares, 0)} 股 · ` +
        `<span style="color:${up ? "#c0392b" : "#27ae60"}">${up ? "增持" : "减持"} ${fmt(Math.abs(f.change_shares), 0)} 股</span>` +
        ` · 出现 ${f.appearances} 期</div>`;
    }).join("") || '<div class="empty-note">无连续披露的自然人股东足迹</div>';
  }

  function renderCountChart() {
    const rows = DATA.holder_count || [];
    if (!rows.length) {
      renderNotApplicable("sh-count-chart", DATA.is_hk
        ? "港股不披露股东户数：这是数据源限制，不是漏采。"
        : "无股东户数数据。");
      return;
    }
    const prices = DATA.prices || [];
    const priceMap = {}; prices.forEach((p) => { priceMap[p.trade_date] = p.close; });
    // 股东户数按披露日取最近交易日收盘价
    const dates = rows.map((r) => r.end_date);
    chart("sh-count-chart").setOption({
      tooltip: { trigger: "axis" },
      legend: { data: ["股东户数", "股价"], top: 6 },
      grid: baseGrid,
      xAxis: { type: "category", data: dates, axisLabel: { rotate: 30 } },
      yAxis: [
        { type: "value", name: "股东户数" },
        { type: "value", name: "股价（元）", position: "right" },
      ],
      series: [
        { name: "股东户数", type: "bar", data: rows.map((r) => r.holder_total_num), itemStyle: { color: "#5a7fb8" } },
        { name: "股价", type: "line", yAxisIndex: 1, data: dates.map((d) => priceMap[d] ?? null), connectNulls: true, itemStyle: { color: "#c0392b" } },
      ],
    }, true);
  }

  function renderNbChart() {
    const nb = DATA.northbound || {};
    const rows = nb.rows || [];
    if (DATA.is_hk) {
      const sb = DATA.southbound || {};
      const sbRows = sb.rows || [];
      const title = document.getElementById("sh-nb-title");
      if (title) title.textContent = "港股通（南向）持股与股价";
      const note = document.getElementById("sh-nb-note");
      if (note) note.textContent = sb.note || "港股通（南向）持股数据不可用。";
      if (!sbRows.length) {
        renderNotApplicable("sh-nb-chart", "港股通（南向）持股无数据，不补 0。");
        return;
      }
      const prices = DATA.prices || [];
      const priceMap = {}; prices.forEach((p) => { priceMap[p.trade_date] = p.close; });
      const dates = sbRows.map((r) => r.trade_date);
      chart("sh-nb-chart").setOption({
        tooltip: {
          trigger: "axis",
          formatter: (ps) => {
            const p = ps[0]; const r = sbRows[p.dataIndex];
            return `${esc(r.trade_date)}<br/>南向持股 ${fmt(r.hold_shares / 1e8)} 亿股` +
              `<br/>占发行股 ${fmt(r.hold_shares_ratio)}%` +
              `<br/>持股市值 ${fmt(r.hold_market_cap / 1e8)} 亿港元` +
              `<br/>收盘价 ${fmt(r.close_price)} 港元`;
          },
        },
        legend: { data: ["南向持股占比", "收盘价（港元）"], top: 6 },
        grid: baseGrid,
        xAxis: { type: "category", data: dates },
        yAxis: [
          { type: "value", name: "占发行股（%）" },
          { type: "value", name: "股价（港元）", position: "right" },
        ],
        series: [
          { name: "南向持股占比", type: "line", data: sbRows.map((r) => r.hold_shares_ratio), itemStyle: { color: "#2c7fb8" }, smooth: true },
          { name: "收盘价（港元）", type: "line", yAxisIndex: 1, data: dates.map((d) => priceMap[d] ?? null), connectNulls: true, itemStyle: { color: "#c0392b" } },
        ],
      }, true);
      return;
    }
    document.getElementById("sh-nb-note").textContent =
      `北向持股覆盖 ${nb.coverage || "无数据"}（${nb.count || 0} 个交易日）。` +
      `东财免费接口仅保留近期日度明细，更早历史无法通过公开接口可靠获取，故不展示。`;
    if (!rows.length) {
      chart("sh-nb-chart").clear();
      return;
    }
    const prices = DATA.prices || [];
    const priceMap = {}; prices.forEach((p) => { priceMap[p.trade_date] = p.close; });
    const dates = rows.map((r) => r.trade_date);
    chart("sh-nb-chart").setOption({
      tooltip: { trigger: "axis" },
      legend: { data: ["北向持股占比", "收盘价"], top: 6 },
      grid: baseGrid,
      xAxis: { type: "category", data: dates },
      yAxis: [
        { type: "value", name: "持股占比（%）" },
        { type: "value", name: "股价（元）", position: "right" },
      ],
      series: [
        { name: "北向持股占比", type: "line", data: rows.map((r) => r.hold_ratio), itemStyle: { color: "#2c7fb8" }, smooth: true },
        { name: "收盘价", type: "line", yAxisIndex: 1, data: dates.map((d) => priceMap[d] ?? null), itemStyle: { color: "#c0392b" } },
      ],
    }, true);
  }

  // 港股总股本变动：回购注销的硬证据。
  function renderCapitalChart() {
    const panel = document.getElementById("sh-capital-panel");
    const cap = DATA.share_capital || {};
    const rows = cap.rows || [];
    if (!rows.length) {
      if (panel) panel.style.display = "none";
      return;
    }
    if (panel) panel.style.display = "";
    const dates = rows.map((r) => r.change_date);
    const shares = rows.map((r) => (r.total_shares == null ? null : r.total_shares / 1e8));
    // 拆股造成的跳变用 markLine 标出，避免被误读成回购注销。
    const splitMarks = (cap.splits || []).map((s) => ({
      xAxis: s.date,
      label: { formatter: "拆股/合股 " + (s.change_ratio * 100).toFixed(0) + "%", color: "#b45309" },
      lineStyle: { color: "#b45309", type: "dashed" },
    }));
    chart("sh-capital-chart").setOption({
      tooltip: {
        trigger: "axis",
        formatter: (ps) => {
          const p = ps[0];
          const r = rows[p.dataIndex];
          return `${esc(r.change_date)}<br/>总股本 ${fmt(r.total_shares, 0)} 股<br/>变动原因：${esc(r.change_reason || "—")}`;
        },
      },
      grid: baseGrid,
      xAxis: { type: "category", data: dates, axisLabel: { rotate: 30 } },
      yAxis: { type: "value", name: "总股本（亿股）", scale: true },
      series: [{
        name: "总股本", type: "line", data: shares, showSymbol: false,
        itemStyle: { color: "#2c7fb8" }, markLine: splitMarks.length ? { data: splitMarks, symbol: "none" } : undefined,
      }],
    }, true);

    const peak = cap.peak_shares, latest = cap.latest_shares, net = cap.net_reduction_from_peak;
    document.getElementById("sh-capital-summary").innerHTML =
      `<div>股本变动 <b>${fmt(cap.count, 0)}</b> 期，其中含「购回股份」<b>${fmt(cap.buyback_periods, 0)}</b> 期</div>` +
      (peak && latest
        ? `<div>峰值 <b>${fmt(peak / 1e8)}</b> 亿股 → 最新 <b>${fmt(latest / 1e8)}</b> 亿股，净减少 <b>${fmt(net / 1e8)}</b> 亿股</div>`
        : "") +
      (cap.splits && cap.splits.length
        ? `<div style="color:#b45309">检测到 ${cap.splits.length} 次拆股/合股（单期变动 &gt;50%）：` +
          cap.splits.map((s) => `${esc(s.date)} ${(s.change_ratio * 100).toFixed(0)}%`).join("、") +
          `。这是股本结构调整，<b>不计入回购注销口径</b>。</div>`
        : "") +
      (cap.inferred_cancelled_shares
        ? `<div>从股本变动反推的注销生效：<b>${fmt(cap.inferred_cancelled_shares / 1e8)} 亿股</b>` +
          `（${(cap.inferred_cancellations || []).length} 期同时有「购回」原因与股本下降）` +
          `——<b>推断口径</b>，非公告披露的拟注销数。</div>`
        : "") +
      `<div class="muted">${esc(cap.note || "")}</div>`;
  }

  function renderReturnChart() {
    const bb = DATA.buyback || {};
    const isHk = !!bb.is_hk_daily;
    const ar = DATA.annual_returns || {};
    const ccy = ar.currency || bb.currency || "CNY";
    const ccyUnit = ccy === "HKD" ? "亿港元" : ccy === "USD" ? "亿美元" : "亿元";
    const shareUnit = ccy === "HKD" ? "港元" : ccy === "USD" ? "美元" : "元";
    const noteEl = document.getElementById("sh-return-note");
    if (noteEl) {
      noteEl.textContent = isHk
        ? `分红总金额 = 每股现金（港元）× 除权日当时总股本；回购金额取港交所「翌日披露报表」逐日数据，按交易日去重后按年相加（${ccyUnit}）。两套金额并列展示；合计与每股回报只取两边都有数的年份，注销是否生效以总股本变动为准（见上方面板）。`
        : "分红总金额 = 每股现金（元）× 除权日当时总股本；回购注销金额按方案归并后只取明确披露的注销金额（亿元）。两套金额并列展示；合计与每股回报只取两边都有数的年份。紫线为各年末收盘价（右轴）；当期股息率 = 每股分红 ÷ 除权日收盘价。";
    }

    // 金额折算在后端完成（按除权日股本），前端只做展示。
    let rows = Array.isArray(ar.rows) ? ar.rows.slice() : [];
    if (!rows.length) {
      // 兼容旧接口缓存：只有每股分红，金额不明不补 0。
      const byYear = {};
      (DATA.dividends || []).forEach((d) => {
        if (!d.ex_date || !d.cash_per_share) return;
        const y = d.ex_date.slice(0, 4);
        byYear[y] = (byYear[y] || 0) + d.cash_per_share;
      });
      rows = Object.keys(byYear).sort().map((y) => ({
        year: y, dividend_per_share: byYear[y], dividend_amount: null,
        buyback_amount: null, combined_amount: null,
      }));
    }
    const t = ar.totals || {}, cur = ar.current || {};
    const years = rows.map((r) => r.year);
    const barName = `回购${isHk ? "" : "注销"}金额（${ccyUnit}）`;
    const divAmtName = `分红总额（${ccyUnit}）`;
    const amtYi = (v) => v == null ? "不明" : fmt(v / 1e8) + " " + ccyUnit;
    // 每股金额不画柱：与「亿港元」不是同一量纲，只在悬浮提示里给出。
    const tooltipHtml = (params) => {
      const p = Array.isArray(params) ? params[0] : params;
      if (!p) return "";
      const y = String(p.axisValue ?? p.name ?? "");
      const r = rows.find((v) => String(v.year) === y) || {};
      // 主口径：股息率 = 每股分红 ÷ 除权日收盘价；回报率 = 合计每股 ÷ 参考价
      const per = r.combined_per_share == null
        ? "—" : fmt(r.combined_per_share, 3) + " " + shareUnit + "/股";
      const divYld = r.dividend_yield == null ? "—" : pct(r.dividend_yield);
      const yld = r.yield_on_period_price == null ? "—" : pct(r.yield_on_period_price);
      const shTxt = r.period_shares == null ? "股本不明"
        : `${fmt(r.period_shares / 1e8, 2)} 亿股` +
          (r.period_shares_date ? `（${esc(r.period_shares_date)}）` : "");
      const pxLine = (label, v, d) =>
        v == null ? `<div>${label}：—</div>`
          : `<div>${label}：${fmt(v)} ${shareUnit}${d ? `（${esc(d)}）` : ""}</div>`;
      const refTxt = r.ex_date_close != null ? "除权日收盘价" : "年末收盘价（无分红）";
      return `<div style="font-weight:600;margin-bottom:4px">${esc(y)} 年</div>` +
        `<div>每股现金分红：${r.dividend_per_share == null ? "—" : fmt(r.dividend_per_share, 3) + " " + shareUnit}</div>` +
        `<div>分红总额：${amtYi(r.dividend_amount)}</div>` +
        `<div>回购金额：${amtYi(r.buyback_amount)}` +
        (r.buyback_status === "checked_no_buyback" ? "（已核查无回购）"
          : r.buyback_status === "no_disclosure" ? "（无披露记录）" : "") + `</div>` +
        `<div>合计：${amtYi(r.combined_amount)}</div>` +
        `<div style="border-top:1px solid #ddd;margin-top:4px;padding-top:4px">` +
        pxLine("年初收盘价", r.year_start_close, r.year_start_date) +
        pxLine("年末收盘价", r.year_end_close, r.year_end_date) +
        pxLine("除权日收盘价", r.ex_date_close, r.ex_date) +
        (cur.price != null ? `<div>当前股价：${fmt(cur.price)} ${shareUnit}` +
          `${(DATA.headline || {}).latest_close_date ? `（${esc(DATA.headline.latest_close_date)}）` : ""}</div>` : "") +
        `<div style="margin-top:3px">当期股本 ${shTxt}</div>` +
        `<div>当期每股回报：<b>${per}</b></div>` +
        `<div>当期股息率（每股分红 ÷ 除权日收盘价）：<b>${divYld}</b></div>` +
        `<div>当期回报率（合计每股 ÷ ${refTxt} ${r.ref_close == null ? "—" : fmt(r.ref_close)}）：<b>${yld}</b></div>` +
        `</div>`;
    };
    const priceName = `年末收盘价（${shareUnit}）`;
    chart("sh-return-chart").setOption({
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, formatter: tooltipHtml },
      legend: { data: [divAmtName, barName, priceName], top: 6 },
      grid: { ...baseGrid, right: 78 },
      xAxis: { type: "category", data: years },
      yAxis: [
        { type: "value", name: `金额（${ccyUnit}）` },
        { type: "value", name: `股价（${shareUnit}）`, position: "right", splitLine: { show: false } },
      ],
      series: [
        { name: divAmtName, type: "bar", data: rows.map((r) => r.dividend_amount == null ? null : r.dividend_amount / 1e8), itemStyle: { color: "#3f8f9e" } },
        { name: barName, type: "bar", data: rows.map((r) => r.buyback_amount == null ? null : r.buyback_amount / 1e8), itemStyle: { color: "#c0392b" } },
        { name: priceName, type: "line", yAxisIndex: 1, data: rows.map((r) => r.year_end_close ?? null),
          smooth: false, symbol: "circle", symbolSize: 5, lineStyle: { color: "#8e6bb5", width: 2 }, itemStyle: { color: "#8e6bb5" } },
      ],
    }, true);

    const amt = (v) => v == null ? "不明" : fmt(v / 1e8) + " " + ccyUnit;
    const ps = (v) => v == null ? "—" : fmt(v, 3) + " " + shareUnit + "/股";
    const sharesText = cur.shares == null ? "—" : fmt(cur.shares / 1e8) + " 亿股";
    const priceText = cur.price == null ? "—" : fmt(cur.price) + " " + shareUnit;
    const yieldText = cur.yield_on_price == null ? "—" : pct(cur.yield_on_price);
    const cancelCoverage = bb.cancel_disclosure_coverage;
    const buybackDetail = isHk
      ? `<div>回购交易日：<b>${fmt(bb.scheme_count, 0)}</b> 个 · 累计回购 <b>${bb.total_shares_yi == null ? "不明" : fmt(bb.total_shares_yi, 4) + " 亿股"}</b>` +
        ` · 明确披露「拟注销」报表 <b>${fmt(bb.cancellation_schemes, 0)}</b> / ${fmt(bb.scheme_count, 0)}` +
        (cancelCoverage != null && cancelCoverage < 1 && bb.scheme_count
          ? `（覆盖 ${(cancelCoverage * 100).toFixed(0)}%，旧版表单无该字段）` : "") + `</div>`
      : `<div>注销方案 <b>${fmt(bb.cancellation_schemes)}</b> 个 · 激励方案 <b>${fmt(bb.incentive_schemes)}</b> 个（不计入回报）</div>`;
    document.getElementById("sh-buyback-summary").innerHTML =
      `<div>累计分红总额 <b>${amt(t.dividend_amount)}</b>（按除权日股本折算） · 累计回购金额 <b>${amt(t.buyback_amount)}</b>` +
      `（${t.buyback_first_year || "—"}–${t.buyback_last_year || "—"}，${fmt(t.buyback_years_count, 0)} 个年份有披露）</div>` +
      `<div>合计（${t.common_start || "—"}–${t.common_end || "—"}，${fmt(t.common_years_count, 0)} 年计入，` +
      `${fmt((t.excluded_years || []).length, 0)} 年单侧缺数未计）<b>${amt(t.combined_amount)}</b></div>` +
      `<div>按当前股本 <b>${sharesText}</b> 折算：分红 ${ps(cur.dividend_per_share)} · 回购 ${ps(cur.buyback_per_share)} · 合计 <b>${ps(cur.combined_per_share)}</b></div>` +
      `<div>合计每股回报 ÷ 当前收盘价 ${priceText} = <b>${yieldText}</b>（累计名义口径，非年化收益率）</div>` +
      buybackDetail +
      `<div class="muted">${esc(ar.note || bb.note || "")}</div>`;
  }

  function renderTsr(tsr) {
    const box = document.getElementById("sh-tsr-result");
    const ccy = (DATA.annual_returns || {}).currency || (DATA.buyback || {}).currency || "CNY";
    const unit = ccy === "HKD" ? "港元" : ccy === "USD" ? "美元" : "元";
    if (!tsr || tsr.tsr == null && tsr.tsr_reinvested == null) {
      box.innerHTML = `<div class="tsr-kpi"><span class="l">区间回报</span><span class="v">${esc(tsr?.note || "无法计算")}</span></div>`;
      renderDividendDetail(null);
      return;
    }
    const cash = tsr.cumulative_cash_dividend_per_initial_share;
    box.innerHTML = `
      <div class="tsr-kpi"><span class="l">区间</span><span class="v" style="font-size:14px">${esc(tsr.start)} → ${esc(tsr.end)}</span></div>
      <div class="tsr-kpi"><span class="l">分红复投总回报 TSR</span><span class="v" style="color:${tsr.tsr_reinvested >= 0 ? "#c0392b" : "#27ae60"}">${pct(tsr.tsr_reinvested)}</span></div>
      <div class="tsr-kpi"><span class="l">年化</span><span class="v">${pct(tsr.cagr)}</span></div>
      <div class="tsr-kpi"><span class="l">同期纯价格涨幅</span><span class="v">${pct(tsr.price_return)}</span></div>
      <div class="tsr-kpi"><span class="l">区间累计收到分红（每期初1股）</span><span class="v">${cash == null ? "—" : fmt(cash, 3) + " " + unit}</span></div>
      <div class="tsr-kpi"><span class="l">每股分红合计（不复投）</span><span class="v">${tsr.total_dps == null ? "—" : fmt(tsr.total_dps, 3) + " " + unit}</span></div>
      <div class="tsr-kpi"><span class="l">1 股复投后股数</span><span class="v">${fmt(tsr.final_shares_after_reinvest, 4)}</span></div>`;
    renderDividendDetail(tsr);
  }

  function renderDividendDetail(tsr) {
    const box = document.getElementById("sh-dividend-detail");
    if (!box) return;
    const ccy = (DATA.annual_returns || {}).currency || (DATA.buyback || {}).currency || "CNY";
    const unit = ccy === "HKD" ? "港元" : ccy === "USD" ? "美元" : "元";
    const ys = Array.isArray(tsr?.dividend_yields) ? tsr.dividend_yields : [];
    if (!ys.length) {
      box.innerHTML = `<div class="empty-note">选定区间内无现金分红记录。</div>`;
      return;
    }
    const events = Array.isArray(tsr.dividend_events) ? tsr.dividend_events : [];
    const rows = ys.map((r) => {
      const evs = events.filter((e) => String(e.ex_date).slice(0, 4) === r.year);
      const dates = evs.map((e) => e.ex_date).join("、");
      const yld = r.dividend_yield;
      const cls = yld == null ? "" : yld >= 0 ? "up" : "down";
      return `<tr>` +
        `<td>${esc(r.year)}</td>` +
        `<td>${r.cash_per_share == null ? "—" : fmt(r.cash_per_share, 4)}</td>` +
        `<td>${r.price == null ? "—" : fmt(r.price, 2) + (r.price_date ? `（${esc(r.price_date)}）` : "")}</td>` +
        `<td class="${cls}"><b>${yld == null ? "—" : pct(yld)}</b></td>` +
        `<td>${evs.length} 次${dates ? `（${esc(dates)}）` : ""}</td>` +
        `</tr>`;
    }).join("");
    box.innerHTML =
      `<div style="font-weight:600;margin-bottom:2px">各年份股息率（每股分红 ÷ 该年最后交易日收盘价）</div>` +
      `<div class="muted">股息率为每股口径、不含复投；下方「区间累计收到分红」按复投后实际到账现金计，故大于每股合计。单位：${unit}</div>` +
      `<table class="sh-div-table"><thead><tr>` +
      `<th>年份</th><th>每股分红</th><th>当期股价</th><th>股息率</th><th>除权次数</th>` +
      `</tr></thead><tbody>${rows}</tbody></table>`;
  }

  function renderTsrChart() {
    const tsr = DATA.tsr || {};
    const prices = DATA.prices || [];
    const s = tsr.start, e = tsr.end;
    if (!s || !e) return;
    // 跨拆股的区间不给净值曲线：未复权价画出来的跳变会被读成亏损。
    if (tsr.split_blocked) {
      renderNotApplicable("sh-tsr-chart", tsr.note || "区间跨拆股，未复权价无法绘制可信净值曲线。");
      return;
    }
    const bars = prices.filter((p) => p.trade_date >= s && p.trade_date <= e);
    // 归一化净值曲线（价格）与含分红复投的净值曲线
    if (!bars.length) return;
    const ccy = (DATA.annual_returns || {}).currency || (DATA.buyback || {}).currency || "CNY";
    const pxUnit = ccy === "HKD" ? " 港元" : ccy === "USD" ? " 美元" : " 元";
    const p0 = bars[0].close;
    const priceNorm = bars.map((p) => ({ d: p.trade_date, v: p.close / p0 - 1 }));
    // 逐日累计复投收益率：后端按除权日再投入计算，按日期对齐到价格轴
    const curveMap = {};
    (Array.isArray(tsr.tsr_curve) ? tsr.tsr_curve : []).forEach((pt) => { curveMap[pt.date] = pt.value; });
    const tsrLine = bars.map((p) => curveMap[p.trade_date] ?? null);
    chart("sh-tsr-chart").setOption({
      tooltip: {
        trigger: "axis",
        formatter: (params) => {
          const arr = Array.isArray(params) ? params : [params];
          if (!arr.length) return "";
          const d = arr[0].axisValue;
          const bar = bars.find((b) => b.trade_date === d);
          const px = bar ? fmt(bar.close) + pxUnit : "—";
          return `<div style="font-weight:600;margin-bottom:4px">${esc(d)}</div>` +
            arr.map((p) => `<div>${p.marker}${esc(p.seriesName)}：<b>${pct(p.value)}</b></div>`).join("") +
            `<div>当日收盘价：${px}</div>`;
        },
      },
      legend: { data: ["股价累计涨幅", "分红复投 TSR"], top: 6 },
      grid: baseGrid,
      xAxis: { type: "category", data: priceNorm.map((p) => p.d), axisLabel: { rotate: 25 } },
      yAxis: { type: "value", name: "累计回报率（%）", axisLabel: { formatter: (v) => (v * 100).toFixed(0) + "%" } },
      series: [
        { name: "股价累计涨幅", type: "line", data: priceNorm.map((p) => p.v), showSymbol: false, itemStyle: { color: "#888" } },
        { name: "分红复投 TSR", type: "line", data: tsrLine, showSymbol: false, itemStyle: { color: "#c0392b" } },
      ],
    }, true);
  }

  function renderRaising(r, ar) {
    const box = document.getElementById("sh-raising");
    // 累计股东回报（上市以来分红 + 回购注销）：与融资额对照的核心数字，必须单独突出。
    // 数据已由后端 totals 聚合；缺数写「不明」，绝不写 0。
    const tot = (ar || {}).totals || {};
    const ccy = (ar || {}).currency || "CNY";
    const yiUnit = ccy === "HKD" ? "亿港元" : ccy === "USD" ? "亿美元" : "亿元";
    const yiAmt = (v) => v == null ? "不明" : fmt(v / 1e8, 2) + " " + yiUnit;
    const covered = tot.common_start && tot.common_end
      ? `${tot.common_start}–${tot.common_end}` : "—";
    const returnLine =
      `<div class="sh-return-total">` +
      `<div class="rt-title">上市以来累计股东回报（分红 + 回购注销）</div>` +
      `<div class="rt-figure">${yiAmt(tot.combined_amount)}</div>` +
      `<div class="rt-sub">分红 ${yiAmt(tot.dividend_amount)} ＋ 回购注销 ${yiAmt(tot.buyback_amount)}` +
      ` · 可双口径对照年份 ${covered}（${fmt(tot.common_years_count, 0)} 年）` +
      (tot.buyback_years_count ? ` · 回购披露 ${fmt(tot.buyback_years_count, 0)} 年（${tot.buyback_first_year}–${tot.buyback_last_year}）` : "") +
      `</div></div>`;
    if (!r || !r.known) {
      const checks = r?.checks || [];
      const detail = checks.length
        ? "<div class=\"muted\">" + checks.map((c) =>
            `「${esc(c.keyword)}」命中 ${fmt(c.count, 0)} 条` +
            (c.sample ? `：${esc((c.sample.title || "").slice(0, 70))}` : "")
          ).join("<br/>") + "</div>"
        : "";
      box.innerHTML = returnLine +
        `<div style="margin-top:10px"><b>从股市融资</b>：${r?.checked ? "已核查：未见可量化股权融资" : "融资额不明"}：` +
        `${esc(r?.note || "数据源未覆盖，不写 0。")}</div>` + detail;
      return;
    }
    const items = (r.items || []).map((it) =>
      `<span class="tag">${esc(it.raise_date)} ${esc(it.raise_type)} ${fmt(it.amount / 1e8)} ${yiUnit}</span>`
    ).join("");
    const ratio = r.total_yi > 0 && tot.combined_amount != null
      ? ` · 累计回报约为累计融资的 <b>${fmt(tot.combined_amount / 1e8 / r.total_yi, 1)} 倍</b>`
      : "";
    box.innerHTML = returnLine + `
      <div style="margin-top:10px"><b>从股市融资</b>：累计净募资额 <b>${fmt(r.total_yi)} ${yiUnit}</b>（首发 + 增发 + 配股）${ratio}</div>
      <div>${items}</div>
      <div class="muted">${esc(r.note || "")}</div>`;
  }

  function renderNarr(n) {
    const box = document.getElementById("sh-narr-content");
    if (!n || !n.available || !n.content) {
      box.innerHTML = `<div class="empty-note">${esc(n?.note || "尚无叙述")}</div>`;
      return;
    }
    const labels = {
      financing: "从股市融资", cumulative_return: "累计股东回报",
      future_commitments: "未来分红 / 回购承诺", forward_tsr: "未来回报率情景", one_liner: "一句话总结",
    };
    box.innerHTML = Object.entries(labels).map(([k, label]) =>
      n.content[k] ? `<div class="narr-block"><b>${esc(label)}</b>${esc(n.content[k])}</div>` : ""
    ).join("");
  }

  async function loadNarr(force) {
    const status = document.getElementById("sh-narr-status");
    const btn = document.getElementById("sh-narr-btn");
    status.textContent = "生成中…"; btn.disabled = true;
    try {
      const n = await postJSON(`/api/stock/${encodeURIComponent(symbol)}/shareholder-narrative${force ? "?force=true" : ""}`);
      renderNarr(n);
      status.textContent = n.note || (n.from_cache ? "（缓存）" : "已生成");
    } catch (e) {
      status.textContent = "生成失败：" + (e.message || e);
    } finally { btn.disabled = false; }
  }

  async function init() {
    document.getElementById("sh-symbol").textContent = symbol;
    try {
      DATA = await getJSON(`/api/stock/${encodeURIComponent(symbol)}/shareholder-research`);
      document.getElementById("sh-name").textContent = DATA.name || symbol;
      renderHeadline(DATA.headline || {});
      document.getElementById("sh-data-note").textContent = DATA.data_note || "";
      renderHolderChart();
      renderCountChart();
      renderCapitalChart();
      renderNbChart();
      renderReturnChart();
      renderTsr(DATA.tsr);
      renderTsrChart();
      renderRaising(DATA.equity_raising, DATA.annual_returns);
      const sInput = document.getElementById("sh-tsr-start");
      const eInput = document.getElementById("sh-tsr-end");
      sInput.value = DATA.tsr_range?.start || "";
      eInput.value = DATA.tsr_range?.end || "";
      window.addEventListener("resize", () => Object.values(charts).forEach((c) => c.resize()));
    } catch (e) {
      document.getElementById("sh-name").textContent = "加载失败";
      document.getElementById("sh-data-note").textContent = "股东研究数据加载失败：" + (e.message || e);
      console.error(e);
    }

    document.getElementById("sh-holder-filter").addEventListener("input", renderHolderChart);
    document.getElementById("sh-holder-metric").addEventListener("change", renderHolderChart);
    document.getElementById("sh-tsr-btn").addEventListener("click", async () => {
      const s = document.getElementById("sh-tsr-start").value;
      const e = document.getElementById("sh-tsr-end").value;
      if (!s || !e || s >= e) { document.getElementById("sh-tsr-result").textContent = "请选择有效的起止日期（起始早于结束）。"; return; }
      try {
        const r = await postJSON(`/api/stock/${encodeURIComponent(symbol)}/shareholder-research/tsr?start=${s}&end=${e}`, {});
        DATA.tsr = r.tsr;
        renderTsr(r.tsr);
        renderTsrChart();
      } catch (err) {
        document.getElementById("sh-tsr-result").textContent = "计算失败：" + (err.message || err);
      }
    });
    document.getElementById("sh-narr-btn").addEventListener("click", () => loadNarr(true));

    try {
      const n = await getJSON(`/api/stock/${encodeURIComponent(symbol)}/shareholder-narrative`);
      if (n.available) renderNarr(n);
    } catch (_) { /* 首屏只读缓存 */ }
  }

  init();
})();
