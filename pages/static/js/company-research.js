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
  };
  const DIM_LABELS = {
    business_model: "生意模式", product_mix: "产品与产品线", ecosystem: "生态与入口",
    channel: "渠道与营销", tech_patent: "技术与专利", competition: "竞争地位",
    industry_trend: "行业趋势", policy: "政策环境", geography: "地区结构",
  };
  const SEG_LABELS = { vas: "增值服务", marketing: "营销服务", fintech: "金融科技及企业服务", other: "其他", total: "合计" };
  const SEG_ORDER = ["vas", "marketing", "fintech", "other"];
  const SEG_COLORS = { vas: "#2563eb", marketing: "#7c3aed", fintech: "#0891b2", other: "#d97706" };
  // 两张 100% 堆叠走势图专用配色：柔和但拉开色相/明度差，四块更易区分又不刺眼。
  // 蓝 / 紫 / 青绿 / 暖橙，冷暖对比，饱和度适中。
  const SEG_SOFT_COLORS = { vas: "#5b83c4", marketing: "#9563b0", fintech: "#3f9c8f", other: "#e0a04c" };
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

  // ===== 产品线三视图 =====
  let _segmentRows = [];
  let _charts = {};
  function segChart(id) {
    if (!_charts[id]) _charts[id] = echarts.init(document.getElementById(id));
    return _charts[id];
  }

  function renderSegments(rows, note) {
    _segmentRows = rows || [];
    if (!_segmentRows.length) return;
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

    yearSelect.onchange = () => renderSegYear();
    renderSegYear();
    renderShareTrend("seg-revshare-trend", "revenue_share", "收入占比");
    renderShareTrend("seg-profitshare-trend", "gross_share", "利润贡献占比（毛利口径）");
    renderSegGrowth();
    renderSegMargin();
    renderSegInsight();
  }

  function renderSegYear() {
    const year = document.getElementById("seg-year").value;
    const rowsBySeg = {};
    for (const r of _segmentRows) if (r.period === year && r.segment !== "total_revenue") rowsBySeg[r.segment] = r;
    const items = SEG_ORDER.map((seg) => {
      const r = rowsBySeg[`${seg}_revenue`];
      return r ? { seg, revenue: r.revenue, grossShare: r.gross_share, margin: r.gross_margin } : null;
    }).filter(Boolean);

    const pie = (data, valueKey, name, unit) => {
      segChart(name).setOption({
        animation: false,
        tooltip: {
          trigger: "item",
          formatter: (p) => `${p.name}<br/>${esc(p.seriesName)}：${Number(p.value).toFixed(1)}${unit}（${p.percent}%）`,
        },
        legend: { bottom: 0, type: "scroll" },
        series: [{
          name, type: "pie", radius: ["40%", "70%"], center: ["50%", "44%"],
          label: { formatter: "{b}\n{d}%", fontSize: 11 },
          data: data.map((d) => ({
            name: SEG_LABELS[d.seg] || d.seg,
            value: d[valueKey],
            itemStyle: { color: SEG_COLORS[d.seg] },
          })),
        }],
      }, true);
    };
    pie(items, "revenue", "seg-share-chart", "%");
    pie(items.filter((d) => d.grossShare != null), "grossShare", "seg-profit-chart", "%");
  }

  // 100% 堆叠面积图：各产品线贡献占比随时间的此消彼长。
  function renderShareTrend(chartId, field, metricLabel) {
    const years = [...new Set(_segmentRows.map((r) => r.period))].sort();
    const series = SEG_ORDER.map((seg) => {
      const byYear = {};
      for (const r of _segmentRows) {
        if (r.segment === `${seg}_revenue` && r[field] != null) byYear[r.period] = r[field];
      }
      return {
        name: SEG_LABELS[seg], type: "line", stack: "share",
        areaStyle: { opacity: 0.8 }, showSymbol: true, symbolSize: 4,
        lineStyle: { width: 1, color: SEG_SOFT_COLORS[seg] },
        itemStyle: { color: SEG_SOFT_COLORS[seg] },
        data: years.map((y) => byYear[y] ?? null),
      };
    });
    segChart(chartId).setOption({
      animation: false,
      tooltip: {
        trigger: "axis",
        formatter: (params) => {
          const lines = [`<strong>${esc(params[0]?.axisValue || "")}</strong>`];
          params.forEach((p) => {
            if (p.value != null) lines.push(`${p.marker}${esc(p.seriesName)}：${Number(p.value).toFixed(1)}%`);
          });
          return lines.join("<br/>");
        },
      },
      legend: { data: series.map((s) => s.name), top: 0 },
      grid: { left: 50, right: 20, top: 40, bottom: 36 },
      xAxis: { type: "category", data: years, boundaryGap: false },
      yAxis: { type: "value", name: "%", min: 0, max: 100, interval: 20 },
      series,
    }, true);
  }

  function renderSegGrowth() {
    const years = [...new Set(_segmentRows.map((r) => r.period))].sort();
    const series = SEG_ORDER.map((seg) => {
      const points = _segmentRows.filter((r) => r.segment === `${seg}_revenue` && r.revenue != null);
      const byYear = Object.fromEntries(points.map((p) => [p.period, p.revenue / 100])); // 百万元→亿元
      return {
        name: SEG_LABELS[seg], type: "line", showSymbol: true, symbolSize: 5,
        data: years.map((y) => byYear[y] ?? null), connectNulls: false,
        lineStyle: { color: SEG_COLORS[seg], width: 2 }, itemStyle: { color: SEG_COLORS[seg] },
      };
    });
    segChart("seg-growth-chart").setOption({
      animation: false,
      tooltip: {
        trigger: "axis",
        formatter: (params) => {
          const lines = [`<strong>${esc(params[0]?.axisValue || "")}</strong>`];
          params.forEach((p) => { if (p.value != null) lines.push(`${p.marker}${esc(p.seriesName)}：${Number(p.value).toFixed(0)} 亿元`); });
          return lines.join("<br/>");
        },
      },
      legend: { data: series.map((s) => s.name), top: 0 },
      grid: { left: 60, right: 20, top: 40, bottom: 36 },
      xAxis: { type: "category", data: years },
      yAxis: { type: "value", name: "亿元" },
      series,
    }, true);
  }

  function renderSegMargin() {
    const years = [...new Set(_segmentRows.map((r) => r.period))].sort();
    const series = SEG_ORDER.map((seg) => {
      const points = _segmentRows.filter((r) => r.segment === `${seg}_revenue` && r.gross_margin != null);
      const byYear = Object.fromEntries(points.map((p) => [p.period, p.gross_margin]));
      return {
        name: SEG_LABELS[seg], type: "line", showSymbol: true, symbolSize: 5,
        data: years.map((y) => byYear[y] ?? null), connectNulls: false,
        lineStyle: { color: SEG_COLORS[seg], width: 2 }, itemStyle: { color: SEG_COLORS[seg] },
      };
    });
    segChart("seg-margin-chart").setOption({
      animation: false,
      tooltip: { trigger: "axis", valueFormatter: (v) => v == null ? "-" : v + "%" },
      legend: { data: series.map((s) => s.name), top: 0 },
      grid: { left: 50, right: 20, top: 40, bottom: 36 },
      xAxis: { type: "category", data: years },
      yAxis: { type: "value", name: "%", scale: true },
      series,
    }, true);
  }

  function renderSegInsight() {
    const node = document.getElementById("segment-insight");
    if (!node) return;
    const bySeg = {};
    for (const r of _segmentRows) (bySeg[r.segment] ||= {})[r.period] = r;
    const years = Object.keys(bySeg.vas_revenue || {}).sort();
    if (years.length < 2) return;
    const first = years[0], last = years[years.length - 1];
    const parts = [];
    const vas = bySeg.vas_revenue;
    if (vas[first] && vas[last]) {
      parts.push(`增值服务收入占比 ${vas[first].revenue_share}% → ${vas[last].revenue_share}%，毛利占比 ${vas[first].gross_share}% → ${vas[last].gross_share}%`);
    }
    const fintech = bySeg.fintech_revenue;
    if (fintech[first] && fintech[last]) {
      parts.push(`金融科技及企服毛利占比 ${fintech[first].gross_share}% → ${fintech[last].gross_share}%，毛利率 ${fintech[first].gross_margin}% → ${fintech[last].gross_margin}%`);
    }
    node.innerHTML = `📊 <strong>${first}→${last} 结构变化</strong>：` + parts.join("；") +
      "。毛利占比变化比收入占比更能反映利润结构的迁移（年报不披露分部净利润，毛利为最细可得口径）。";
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
      const entries = Object.entries(comp)
        .filter(([k]) => k.startsWith("app_mau_"))
        .map(([k, m]) => ({ name: LABELS[k] || k, value: m.value }))
        .sort((a, b) => b.value - a.value);
      if (entries.length) {
        const chart = echarts.init(chartNode);
        chart.setOption({
          animation: false,
          tooltip: { trigger: "axis", formatter: (p) => `${p[0].name}：${Number(p[0].value).toFixed(0)} 百万` },
          grid: { left: 90, right: 30, top: 20, bottom: 30 },
          xAxis: { type: "value", name: "百万" },
          yAxis: { type: "category", data: entries.map((e) => e.name).reverse() },
          series: [{ type: "bar", data: entries.map((e) => e.value).reverse(),
            itemStyle: { color: "#2563eb" }, label: { show: true, position: "right" } }],
        });
        window.addEventListener("resize", () => chart.resize());
      } else {
        chartNode.style.display = "none";
      }
    }

    // 长期趋势结论
    const slope = document.getElementById("long-slope");
    if (slope) {
      const trend = data.topics.industry_trend?.metrics || {};
      const lines = [];
      if (trend.game_market_cn) lines.push(`国内游戏市场实销 <strong>${Number(trend.game_market_cn.value).toFixed(0)} 亿元</strong>（${esc(trend.game_market_cn.period || "")}）`);
      if (trend.game_licenses) lines.push(`版号发放 <strong>${Number(trend.game_licenses.value).toFixed(0)} 个</strong>，较 2022 低点 ${trend.game_licenses_2022 ? (Number(trend.game_licenses.value) / Number(trend.game_licenses_2022.value)).toFixed(1) + " 倍" : "显著回升"}`);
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
  function renderReportFacts(facts) {
    const node = document.getElementById("report-facts");
    if (!node) return;
    if (!facts || !facts.length) {
      node.innerHTML = '<div class="empty-note">尚未抽取财报原文事实。点击上方「抽取财报原文」按钮运行 LLM 抽取。</div>';
      return;
    }
    const grouped = {};
    for (const f of facts) (grouped[f.dimension] ||= []).push(f);
    const order = ["business_model", "product_mix", "ecosystem", "channel", "tech_patent", "competition", "industry_trend", "policy", "geography"];
    let html = "";
    for (const dim of order) {
      const items = grouped[dim];
      if (!items || !items.length) continue;
      const conf = items.filter((f) => f.confidence === "high").length;
      html += `<details class="rf-group" ${dim === "business_model" ? "open" : ""}>
        <summary>${esc(DIM_LABELS[dim] || dim)} <span class="rf-count">${items.length} 条 · 高可信 ${conf}</span></summary>
        <div class="rf-items">`;
      for (const f of items) {
        html += `<div class="rf-item">
          <div class="rf-claim">${esc(f.claim)}</div>
          <details class="rf-quote"><summary>财报原文引文 · ${esc(f.period)} · 可信度 ${esc(CONF_LABELS[f.confidence] || f.confidence)}</summary>
            <blockquote>${esc(f.quote)}</blockquote>
            <div class="rf-src">来源：${esc(f.source)}
              ${f.doc_id ? `<a class="rf-jump" href="/document?symbol=${encodeURIComponent(symbol)}&doc=${f.doc_id}&q=${encodeURIComponent(f.quote || "")}&mode=pdf" target="_blank" rel="noopener">跳到财报阅读 ↗</a>` : ""}
            </div>
          </details>
        </div>`;
      }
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
      renderHero(data);
      renderTopics(data);
      renderCrossChecks(data.cross_checks || []);
      renderConflicts(data.conflicts || [], data.uncertain || []);
      renderSources(data.sources || []);
      renderSegments(data.segment_history || [], data.segment_note || "");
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
