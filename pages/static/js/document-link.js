/* 财报阅读入口：统一生成阅读页链接，避免各页面重复拼参数。
 * docId 来自 /api/stock/{symbol}/documents 或抽取字段，前端永不接触 local_path。
 */
(function () {
  "use strict";

  window.VC = window.VC || {};

  window.VC.readerUrl = function readerUrl(docId, options) {
    const opts = options || {};
    const query = new URLSearchParams();
    const symbol = opts.symbol || new URLSearchParams(location.search).get("symbol") || "600519";
    query.set("symbol", symbol);
    if (docId) query.set("doc", String(docId));
    if (opts.q) query.set("q", String(opts.q));
    if (opts.keywords) query.set("keywords", String(opts.keywords));
    if (opts.section) query.set("section", String(opts.section));
    if (opts.period) query.set("period", String(opts.period));
    if (opts.from) query.set("from", String(opts.from));
    query.set("mode", opts.mode || "pdf"); // 默认打开原始 PDF；失败时页面自动降级文字版
    return `/document?${query.toString()}`;
  };

  /* 报告期标签 → 文档期次。财务页证据用「2025年报」「2026Q3」，
   * 体检页摘录标题可能只有「二零二五年…年度业绩公布」，这里统一解析。 */
  const CN_DIGITS = { 零: 0, 〇: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 };

  function chineseYear(label) {
    const m = String(label || "").match(/[二两][零〇一二三四五六七八九]{3}/);
    if (!m) return "";
    return m[0].split("").map((c) => CN_DIGITS[c]).join("");
  }

  window.VC.parseReportLabel = function parseReportLabel(label) {
    const text = String(label || "");
    const year = (text.match(/(20\d{2})/) || [])[1] || chineseYear(text);
    let docType = "";
    if (/一季|第一季度|Q1/i.test(text)) docType = "q1_report";
    else if (/三季|第三季度|Q3/i.test(text)) docType = "q3_report";
    else if (/半年|中报|中期|interim|semi/i.test(text)) docType = "semi_report";
    else if (/年报|年度报告|年度|全年|annual|\bFY\b/i.test(text)) docType = "annual_report";
    else {
      const iso = text.match(/(20\d{2})[-/.](\d{1,2})/);
      if (iso) {
        const month = Number(iso[2]);
        docType = month <= 3 ? "q1_report" : month <= 6 ? "semi_report"
          : month <= 9 ? "q3_report" : "annual_report";
      }
    }
    return { year, docType };
  };

  /** 在文档清单中找对应报告期；未给文档类型时优先年报，其次按 Q3/半年/Q1。 */
  window.VC.findReportDoc = function findReportDoc(docs, label) {
    const list = Array.isArray(docs) ? docs : [];
    const { year, docType } = window.VC.parseReportLabel(label);
    if (!year) return null;
    const candidates = list.filter((d) => String(d.period || "").startsWith(year));
    if (!candidates.length) return null;
    const readable = candidates.filter((d) => d.has_text !== false);
    const pool = readable.length ? readable : candidates;
    if (docType) return pool.find((d) => d.doc_type === docType) || pool[pool.length - 1] || null;
    const order = { annual_report: 3, q3_report: 2, semi_report: 1, q1_report: 0 };
    return pool.slice().sort((a, b) =>
      (order[b.doc_type] ?? 9) - (order[a.doc_type] ?? 9))[0] || null;
  };

  window.VC.openReader = function openReader(docId, options) {
    window.open(window.VC.readerUrl(docId, options), "_blank", "noopener,noreferrer");
  };
})();
