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
            <div class="rf-src">来源：${esc(f.source)}</div>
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
      renderReportFacts(data.report_facts || []);
    } catch (e) {
      const hero = document.getElementById("hero-summary");
      if (hero) hero.textContent = "研究数据加载失败：" + (e.message || e);
      console.error("研究页加载失败", e);
    }
    const btn = document.getElementById("extract-btn");
    if (btn) btn.addEventListener("click", triggerExtract);
  }

  init();
})();
