(function () {
  const symbol = new URLSearchParams(window.location.search).get("symbol") || "600519.SH";
  const { getJSON } = window.VC;

  const METRIC_LABELS = {
    wechat_combined_mau: "微信及WeChat合并月活",
    qq_mobile_mau: "QQ移动月活",
    fee_vas_subscriptions: "收费增值服务会员",
  };
  const METRIC_ORDER = Object.keys(METRIC_LABELS);
  const COLORS = {
    wechat_combined_mau: "#2563eb",
    qq_mobile_mau: "#7c3aed",
    fee_vas_subscriptions: "#0891b2",
    logistic: "#dc2626",
    linear: "#ea580c",
  };
  const SCENARIO_LABELS = { logistic: "Logistic 饱和", linear: "近期线性外推" };

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  function quarterIndex(period) {
    const match = /^(\d{4})Q(\d)$/.exec(period || "");
    return match ? Number(match[1]) * 4 + Number(match[2]) - 1 : -1;
  }

  function yoyPercent(points) {
    const last = points[points.length - 1];
    const match = /^(\d{4})Q(\d)$/.exec(last?.period || "");
    if (!match) return null;
    const prevPeriod = `${Number(match[1]) - 1}Q${match[2]}`;
    const prev = points.find((point) => point.period === prevPeriod);
    if (!prev || !prev.value) return null;
    return ((last.value / prev.value) - 1) * 100;
  }

  function renderCards(data) {
    const cards = [];
    for (const metric of METRIC_ORDER) {
      const points = data.series[metric];
      if (!points || !points.length) continue;
      const last = points[points.length - 1];
      const yoy = yoyPercent(points);
      const sub = yoy == null
        ? `${last.period} · 无可比同期`
        : `${last.period} · 同比 <span class="${yoy >= 0 ? "up" : "down"}">${yoy >= 0 ? "+" : ""}${yoy.toFixed(1)}%</span>`;
      cards.push(
        `<div class="research-card"><div class="label">${esc(METRIC_LABELS[metric])} · 最新</div>` +
        `<div class="value">${Number(last.value).toFixed(0)} <small>百万</small></div>` +
        `<div class="sub">${sub}</div></div>`
      );
    }

    const forecast = data.forecast || [];
    if (forecast.length) {
      const last = forecast[forecast.length - 1];
      const values = Object.keys(last)
        .filter((key) => key !== "period")
        .map((key) => last[key])
        .filter((value) => typeof value === "number");
      if (values.length) {
        const low = Math.min(...values);
        const high = Math.max(...values);
        cards.push(
          `<div class="research-card"><div class="label">预测情景区间 · ${esc(last.period)}</div>` +
          `<div class="value">${low.toFixed(0)}–${high.toFixed(0)} <small>百万</small></div>` +
          `<div class="sub">仅为情景区间，非承诺值；越远期不确定性越大</div></div>`
        );
      }
    }
    document.getElementById("research-summary").innerHTML = cards.join("");
  }

  function renderSources(data) {
    const rows = (data.sources || []).map((source) =>
      `<tr><td><span class="tier tier-${esc(source.tier)}">${esc(source.tier)}</span></td>` +
      `<td>${esc(source.name)}</td>` +
      `<td><a href="${esc(source.url)}" target="_blank" rel="noopener">${esc(source.url)}</a></td>` +
      `<td>${esc(source.confidence)}</td></tr>`
    ).join("");
    document.getElementById("research-sources").innerHTML = rows
      ? `<div class="scroll"><table><thead><tr><th>级别</th><th>来源</th><th>URL</th><th>可信度</th></tr></thead><tbody>${rows}</tbody></table></div>`
      : "未找到可靠来源";
  }

  function renderChart(data) {
    const observed = data.series || {};
    const forecast = data.forecast || [];
    const periods = [...new Set([
      ...Object.values(observed).flatMap((points) => points.map((point) => point.period)),
      ...forecast.map((point) => point.period),
    ])].sort((a, b) => quarterIndex(a) - quarterIndex(b));
    const indexOf = new Map(periods.map((period, index) => [period, index]));

    const pointMap = {};
    for (const [metric, points] of Object.entries(observed)) {
      for (const point of points) pointMap[`${METRIC_LABELS[metric] || metric}|${point.period}`] = point;
    }

    const series = [];
    let lastObservedPeriod = "";
    for (const metric of METRIC_ORDER) {
      const points = observed[metric];
      if (!points || !points.length) continue;
      const values = new Array(periods.length).fill(null);
      points.forEach((point) => {
        const index = indexOf.get(point.period);
        if (index != null) values[index] = point.value;
      });
      const lastPeriod = points[points.length - 1].period;
      if (quarterIndex(lastPeriod) > quarterIndex(lastObservedPeriod)) lastObservedPeriod = lastPeriod;
      series.push({
        name: METRIC_LABELS[metric] || metric,
        type: "line",
        showSymbol: false,
        smooth: false,
        data: values,
        lineStyle: { color: COLORS[metric], width: 2 },
        itemStyle: { color: COLORS[metric] },
        markLine: metric === METRIC_ORDER[0] && forecast.length ? {
          silent: true,
          symbol: "none",
          lineStyle: { color: "#f59e0b", type: "dashed" },
          label: { formatter: "预测起点 →", position: "insideEndTop", color: "#b45309" },
          data: [{ xAxis: lastObservedPeriod }],
        } : undefined,
      });
    }

    const scenarios = [...new Set(forecast.flatMap((point) =>
      Object.keys(point).filter((key) => key !== "period")
    ))];
    for (const scenario of scenarios) {
      const values = new Array(periods.length).fill(null);
      forecast.forEach((point) => {
        const index = indexOf.get(point.period);
        if (index != null && typeof point[scenario] === "number") {
          values[index] = point[scenario];
          // 把最后一个实际值接到预测起点，避免曲线断开。
          if (!values[index - 1]) {
            const observedValues = series.find((item) => item.name === (METRIC_LABELS[data.forecast_target] || ""));
            if (observedValues) values[index - 1] = observedValues.data[index - 1];
          }
        }
      });
      series.push({
        name: `${SCENARIO_LABELS[scenario] || scenario}（预测）`,
        type: "line",
        showSymbol: true,
        symbolSize: 5,
        connectNulls: false,
        data: values,
        lineStyle: { color: COLORS[scenario] || "#6b7280", type: "dashed", width: 2 },
        itemStyle: { color: COLORS[scenario] || "#6b7280" },
      });
    }

    const chart = echarts.init(document.getElementById("research-chart"));
    chart.setOption({
      animation: false,
      tooltip: {
        trigger: "axis",
        formatter: (params) => {
          const lines = [`<strong>${esc(params[0]?.axisValue || "")}</strong>`];
          params.forEach((item) => {
            if (item.value == null) return;
            const point = pointMap[`${item.seriesName}|${item.axisValue}`];
            const tag = item.seriesName.includes("预测")
              ? " · 预测"
              : point?.tier ? ` · ${esc(point.tier)}级来源` : "";
            lines.push(`${item.marker}${esc(item.seriesName)}：${Number(item.value).toFixed(1)}${tag}`);
          });
          return lines.join("<br/>");
        },
      },
      legend: { data: series.map((item) => item.name), top: 0, type: "scroll" },
      grid: { left: 60, right: 24, top: 44, bottom: 56 },
      xAxis: { type: "category", data: periods, boundaryGap: false },
      yAxis: { type: "value", name: data.unit || "百万", scale: true },
      dataZoom: [{ type: "inside" }, { type: "slider", height: 18, bottom: 8 }],
      series,
    });
    window.addEventListener("resize", () => chart.resize());
  }

  async function renderResearch() {
    const panel = document.getElementById("research-panel");
    try {
      const data = await getJSON(`/api/stock/${symbol}/research-facts?topic=user_metrics_history`);
      if (!data || !data.series || !Object.keys(data.series).length) {
        document.getElementById("research-note").textContent = "未找到可靠来源（该标的暂未配置研究事实）";
        document.getElementById("research-chart").style.display = "none";
        renderSources(data || {});
        return;
      }
      const notes = [data.caliber, data.forecast_note].filter(Boolean);
      document.getElementById("research-note").textContent = notes.join(" ");
      document.getElementById("research-meta").textContent =
        `数据采集 ${esc(data.captured_at || "-")} · ${Object.keys(data.series).length} 条指标`;
      renderChart(data);
      renderCards(data);
      renderSources(data);
    } catch (error) {
      panel.style.display = "none";
      console.error("研究数据加载失败", error);
    }
  }

  async function renderProducts() {
    try {
      const products = await getJSON(`/api/stock/${symbol}/products`);
      if (!products.length) {
        document.getElementById("products-panel").style.display = "none";
        return;
      }
      const data = await getJSON(`/api/stock/${symbol}/price-compare?product=${products[0].product_code}`);
      if (data.error) {
        document.getElementById("correlation").textContent = data.error;
        return;
      }
      const corr = data.correlation;
      document.getElementById("correlation").textContent =
        `商品 ${data.product_code} · 相关系数 ${corr.correlation ?? "-"} · Beta ${corr.beta ?? "-"}`;

      const normalize = (series) => {
        const base = series[0]?.value || 1;
        return series.map((point) => ({ date: point.date, value: (point.value / base) * 100 }));
      };
      const price = normalize(data.price_series);
      const stock = normalize(data.stock_series);
      const chart = echarts.init(document.getElementById("chart"));
      chart.setOption({
        animation: false,
        tooltip: { trigger: "axis" },
        legend: { data: ["商品价格", "股价"] },
        grid: { left: 56, right: 20, top: 40, bottom: 40 },
        xAxis: { type: "category", data: price.map((point) => point.date) },
        yAxis: { type: "value", name: "归一化(基期=100)" },
        series: [
          { name: "商品价格", type: "line", showSymbol: false, data: price.map((point) => point.value) },
          { name: "股价", type: "line", showSymbol: false, data: stock.map((point) => point.value) },
        ],
      });
    } catch (error) {
      console.error("商品数据加载失败", error);
    }
  }

  renderResearch();
  renderProducts();
})();
