"use strict";
let AI_REVIEW_TIMER = null;
let AI_REVIEW_DATA = {issues: []};
let AI_BUTTON_PENDING = "";
let AI_EDIT_INDEX = -1;
let AI_BATCH_RUNNING = false;
let AI_REVIEW_FILTER = "manual";
const AI_QUEUE_AUTO_THRESHOLD = 8;
const AI_QUEUE_KEEP_LATEST = 3;
let AI_PENDING_QUEUE = [];
let AI_FLUSH_RUNNING = false;
const AI_FLUSHING_IDS = new Set();
const S = {
  bookId: "", offset: 0, limit: 40, unitId: "", revisionId: "",
  source: { offset: 0, limit: 60, docId: "" }, sourceData: null,
  timer: null, imageTimer: null, total: 0,
  models: [], localModels: [], presets: [], conn: null, images: [], view: "work",
  readMode: "md", showSource: false, taskRunning: false, imageRunning: false,
  previewFont: "medium", previewFontBeforeExpand: "medium", previewNextOffset: 0, previewFirstOffset: 0,
  appending: false, prepending: false, previewChapterDoc: "",
  feedbackAnimTimer: null, previewAnimTimer: null, previewRestoreTimer: null,
  lastStatsSig: "", dragTplId: "", dragTplClickUntil: 0, hardCancelling: false, paused: false,
  speedLevel: "precise", speedLevelBusy: false,
  scrollToUnitDelta: null, savedReadPosition: null, readSaveRaf: 0,
  restoringReadPosition: false,
  cancelling: false,
  format: "epub", formatLabel: "EPUB", exportExt: ".epub", supportsImages: true,
  sourceLanguage: "en", langDetection: null, inputFormat: "epub",
  pdfQuality: {}, calibre: {}, derived: { items: [] },
  terms: { items: [], appendix: "pending", stats: {}, rewrite_report: {} },
  coverage: {}, termSupportsAppendix: true,
  tpl: { templates: [], requirements: [], kinds: [] }, refs: { items: [] },
  binding: {}, tplEditId: "", tplEditLoading: false,
  chapters: [], currentDocId: "", trialRunning: false, trialTimer: null,
  names: { items: [], total: 0, locked: 0, suggested: 0, keep_original: 0 },
  speed: null, speedLoading: false,
  notifyEnabled: true, notified: {}, reportTimer: null, reportStamp: "",
  reportSnippets: {}, localFound: [],
  reportLoading: false, doubts: [], lexiconEnabled: true,
  residues: [], residueCursor: -1,
  llmModel: "", llmProvider: "", llmProviderLabel: "",
  usageInterval: "hour", usageMetric: "tokens",
  usageData: null, queueItems: [], queueSignature: "", queueRendered: false,
  tplLoading: null, prep: "requirements", termsPage: "terms",
  liveSeen: {}, liveTick: 0, readProgressTimer: null,
  translatedTitle: "", quickExportReady: false,
  searchState: { q: "", scope: "both", items: [], first: 0, next: 0,
                 total: 0, loading: false, prepending: false },
  searchHighlight: null,
  lastTask: null, lastTrial: null,
};
const LANG_LABEL = {
  "zh-Hans": "简体中文", "zh-Hant": "繁体中文（通用）", "zh-TW": "繁体中文（台湾）",
  "zh-HK": "繁体中文（香港）", en: "英语", ja: "日语", ko: "韩语", fr: "法语",
  de: "德语", es: "西班牙语", it: "意大利语", ru: "俄语", auto: "自动检测"
};
const CHINESE_VARIANTS = ["zh-Hans", "zh-Hant", "zh-TW", "zh-HK"];
const SCRIPT_CONVERT_MODES = ["auto", "llm", "opencc"];

function isChineseVariant(code) {
  return CHINESE_VARIANTS.indexOf(String(code || "").trim()) >= 0;
}

function isChineseScriptPair(src, tgt) {
  return isChineseVariant(src) && isChineseVariant(tgt) && String(src) !== String(tgt);
}

function langLabel(code) {
  const key = String(code || "").trim();
  if (!key) return "—";
  return LANG_LABEL[key] || key;
}

function resolveSelectedLang(selId, customId) {
  const sel = $(selId);
  const raw = sel ? String(sel.value || "").trim() : "";
  if (raw === "custom") {
    const box = $(customId);
    const typed = box ? String(box.value || "").trim() : "";
    return typed || "custom";
  }
  return raw;
}

function fillLangSelect(selId, customId, value) {
  const sel = $(selId);
  const box = $(customId);
  const want = String(value == null ? "" : value).trim();
  let matched = false;
  if (sel) {
    const opts = Array.prototype.slice.call(sel.options || []);
    matched = opts.some((o) => String(o.value) === want);
    if (matched) {
      sel.value = want;
    } else {
      const hasCustom = opts.some((o) => String(o.value) === "custom");
      if (hasCustom) sel.value = "custom";
    }
  }
  if (box) {
    if (matched) {
      box.value = "";
      box.hidden = true;
    } else {
      box.value = want;
      box.hidden = false;
    }
  }
  return matched;
}

function bindLanguagePairEvents() {
  const srcSel = $("sourceLanguage");
  const tgtSel = $("targetLanguage");
  if (srcSel) srcSel.addEventListener("change", () => updateLanguagePairUI(true));
  if (tgtSel) tgtSel.addEventListener("change", () => updateLanguagePairUI(true));
  const modeSel = $("scriptConvertMode");
  if (modeSel) modeSel.addEventListener("change", () => updateLanguagePairUI(false));
  const preserveBox = $("preserveSourceTerms");
  if (preserveBox) preserveBox.addEventListener("change", () => updateLanguagePairUI(false));
  const swapBtn = $("btnSwapLanguages");
  if (swapBtn) {
    swapBtn.addEventListener("click", () => {
      const src = resolveSelectedLang("sourceLanguage", "sourceLanguageCustom");
      const tgt = resolveSelectedLang("targetLanguage", "targetLanguageCustom");
      if (!src || src === "auto") return;
      fillLangSelect("sourceLanguage", "sourceLanguageCustom", tgt || "zh-Hans");
      fillLangSelect("targetLanguage", "targetLanguageCustom", src);
      updateLanguagePairUI(true);
    });
  }
}

function updateLanguagePairUI(autoDefault) {
  const src = resolveSelectedLang("sourceLanguage", "sourceLanguageCustom");
  const tgt = resolveSelectedLang("targetLanguage", "targetLanguageCustom");
  [["sourceLanguage", "sourceLanguageCustom"], ["targetLanguage", "targetLanguageCustom"]]
    .forEach(([selId, customId]) => {
      const sel = $(selId);
      const box = $(customId);
      if (sel && box) box.hidden = String(sel.value || "") !== "custom";
    });
  const bar = $("scriptConvertBar");
  const legacy = $("chineseVariant");
  const legacyRow = legacy ? (legacy.closest("label") || legacy) : null;
  const legacyNote = $("chineseVariantNote");
  const legacyBtn = $("btnChineseConvert");
  const legacyWrap = legacyBtn ? (legacyBtn.closest(".row") || legacyBtn) : null;
  const foreign = $("foreignPolicy");
  const foreignRow = foreign ? (foreign.closest("label") || foreign) : null;
  const pair = isChineseScriptPair(src, tgt);
  if (bar) bar.hidden = !pair;
  if (legacyRow) legacyRow.hidden = pair || !isChineseVariant(tgt);
  if (legacyNote) legacyNote.hidden = pair || !isChineseVariant(tgt);
  if (legacyWrap) legacyWrap.hidden = pair || !isChineseVariant(tgt);
  if (foreignRow) foreignRow.hidden = pair;
  if (pair) {
    const preserve = $("preserveSourceTerms");
    if (preserve && autoDefault) preserve.checked = (tgt === "zh-Hans");
    const mode = $("scriptConvertMode");
    if (mode && SCRIPT_CONVERT_MODES.indexOf(String(mode.value || "")) < 0) mode.value = "auto";
    const hint = $("scriptConvertHint");
    if (hint) {
      const keep = preserve ? !!preserve.checked : (tgt === "zh-Hans");
      hint.textContent = langLabel(src) + " → " + langLabel(tgt) + "：" +
        (keep
          ? "保持源文本用词，走本地 OpenCC 0-Token 纯字形转换，不改地域用词。"
          : "不保持源文本用词，走 AI 语境本地化（字形＋地域用词），避免机械替换造成误改。");
    }
  }
  return { src, tgt, pair };
}
const TERM_STATUS = { auto: "自动建议", confirmed: "人工决定", pending: "待人工决定" };
const $ = (id) => document.getElementById(id);

function isMobileLayout() {
  return window.matchMedia("(max-width:700px)").matches;
}

function applyMobileCapabilities() {
  if (!isMobileLayout()) return;
  const file = $("importFile");
  if (file) file.accept = ".epub,.docx,.html,.htm,.xhtml,.txt,.text,.md,.markdown,.mdown,.pdf";
  const hint = $("formatScopeHint");
  if (hint) hint.textContent = "手机端支持 EPUB、DOCX、HTML、TXT、Markdown 和文字型 PDF 的导入与翻译；MOBI／AZW3 与 Calibre 转换仅桌面端提供。";
  const empty = $("empty");
  if (empty) empty.textContent = "先在「连接与模型」里连接电脑端并设置模型，然后在电脑端选择本地项目、填写要求和模板后开始翻译。翻译完成后需要进行通篇审阅和修订提高准确率。手机端只负责连接和操作界面。";
}
const TERMINAL = ["done", "done_with_errors", "failed", "budget_stopped",
                 "cancelled", "quota_stopped", "rate_limited"];
const STATE_LABEL = {
  idle: "待命", running: "翻译中", done: "完成", done_with_errors: "完成但有失败",
  failed: "失败", budget_stopped: "已达预算上限", cancelled: "已暂停",
  quota_stopped: "额度不足已暂停", rate_limited: "限流已暂停"
};

async function api(path, options) {
  const res = await fetch(path, options);
  let data;
  try { data = await res.json(); } catch (e) { data = {}; }
  if (!res.ok) throw new Error(data.detail || (data.error + "") || ("HTTP " + res.status));
  return data;
}
function post(path, body) {
  return api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
}
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function out(id, html) { $(id).innerHTML = html; }

/* Lightweight visual semantics: one symbol per section/option, no emoji. */
const HEADING_ICONS = [
  ["导入文件", "⇩"], ["本地项目", "▦"], ["原文", "◫"], ["预览", "◫"],
  ["针对选中", "✎"], ["翻译速度", "◷"], ["模板库", "◈"],
  ["从已有中译本", "✎"], ["模板编辑器", "◈"], ["模板学习待办", "◷"], ["参考中译本", "◇"],
  ["网页书", "⌘"], ["连接设置", "⚙"], ["连接与模型", "⚙"], ["概览", "⚙"], ["连接详情", "⚙"], ["图片", "▣"],
  ["导出", "⇧"], ["质量与结构", "◔"], ["术语对照表", "◇"],
  ["本次翻译要求", "✎"], ["专业术语", "◇"], ["人名", "◎"],
  ["Token 使用", "◔"],
];
const CHECK_ICONS = {
  pdfQualityBlock: "⚠", pdfRepairBreaks: "⌁", emotionTone: "♡",
  annotation: "✎", annotateNames: "◉", packShortUnits: "⇥",
  reusePreparation: "↻", notifyCompletion: "◔", lexiconLookup: "⌕",
  namesLookup: "⌕", namesWebFallback: "↗", chkShowSource: "◫",
  includeAppendix: "▣", exportAppendix: "▣", calibreAuto: "⇄",
  calibreOpenAfter: "↗", tplCustomClear: "⌫", tplEnabled: "◈",
  learnUseModel: "✦", webUseModel: "✦", webImportProject: "⇩",
  webExportOverwrite: "⇄", connMock: "◌",
  visionOnly: "◉", draftPinBind: "◈", imgForce: "↻",
};
const LABEL_ICONS = [
  ["中译本", "文"], ["原版书", "◎"], ["借用术语", "◇"],
  ["学习结果", "◈"], ["模板名称", "✎"], ["类别", "▦"],
  ["母模板", "↳"], ["方法要点", "✎"], ["需要避免", "⊘"],
  ["术语", "◇"], ["补充备注", "☰"], ["当前模板", "◈"],
];

function decorateUI() {
  document.querySelectorAll("h2").forEach((el) => {
    if (el.dataset.icon) return;
    const text = el.textContent || "";
    const hit = HEADING_ICONS.find(([key]) => text.includes(key));
    if (hit) el.dataset.icon = hit[1];
  });
  document.querySelectorAll("label.check").forEach((label) => {
    const input = label.querySelector("input[type=checkbox]");
    if (input && CHECK_ICONS[input.id]) label.dataset.icon = CHECK_ICONS[input.id];
  });
  document.querySelectorAll("label.lbl").forEach((label) => {
    if (label.dataset.icon) return;
    const text = label.textContent || "";
    const hit = LABEL_ICONS.find(([key]) => text.includes(key));
    if (hit) label.dataset.icon = hit[1];
  });
}

function compactHints() {
  document.querySelectorAll("p.hint").forEach((p) => {
    if (p.dataset.compact) return;
    p.dataset.compact = "1";
    const full = (p.textContent || "").replace(/\s+/g, " ").trim();
    if (full.length <= 120) return;
    let cut = full.slice(0, 96);
    const sentence = cut.match(/^(.+?[。；])/);
    if (sentence && sentence[1].length >= 45) cut = sentence[1];
    cut = cut.replace(/[。；]$/, "");
    p.title = full;
    p.innerHTML = esc(cut) + "… <span class='hint-more' title='" +
      esc(full).replace(/'/g, "&#39;") + "'>?</span>";
  });
}

function groupTemplateAdvanced() {
  const form = document.querySelector(".tplform");
  if (!form || form.querySelector(".tpl-advanced")) return;
  const style = $("tplStyle");
  const enabled = $("tplEnabled");
  if (!style || !enabled) return;
  const styleRow = style.closest(".row2");
  const stop = enabled.closest("label");
  if (!styleRow || !stop) return;
  const details = document.createElement("details");
  details.className = "tpl-advanced";
  const summary = document.createElement("summary");
  summary.textContent = "高级模板字段：文风、句法、括注、术语与参考样例";
  details.appendChild(summary);
  styleRow.parentNode.insertBefore(details, styleRow);
  let node = styleRow;
  while (node && node !== stop) {
    const next = node.nextSibling;
    details.appendChild(node);
    node = next;
  }
}
function msg(text, bad) { out("settingsMsg", "<span class='" + (bad ? "warn" : "ok") + "'>" + esc(text) + "</span>"); }
function connMsg(html) { out("connOut", html); }
function fmtNum(n) { return Number(n || 0).toLocaleString("zh-CN"); }

function fmtCharCount(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  return v >= 10000 ? (v / 10000).toFixed(1) + " 万字" : fmtNum(v) + " 字";
}

/* ---------------- integrated window title bar (native host only) ---------------- */

function setupWindowControls() {
  const bridge = window.chrome && window.chrome.webview;
  if (!bridge || !$("winControls")) return;
  document.body.classList.add("in-app");
  $("winControls").hidden = false;
  const send = (type) => bridge.postMessage({ type });
  $("winMin").onclick = () => send("minimize");
  $("winMax").onclick = () => send("maximize");
  $("winClose").onclick = () => send("close");
  bridge.addEventListener("message", (event) => {
    const data = event.data || {};
    if (data.type === "state") {
      $("winMax").textContent = data.maximized ? "❐" : "□";
      $("winMax").title = data.maximized ? "还原" : "最大化";
    }
  });
  const top = document.querySelector(".top");
  const interactive = "button,a,input,select,textarea,.wincontrols";
  top.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || event.target.closest(interactive)) return;
    send("drag");
  });
  top.addEventListener("dblclick", (event) => {
    if (event.target.closest(interactive)) return;
    send("maximize");
  });
}

/* ---------------- status / views ---------------- */

/* The header only shows the model in use. The connection page shows the
   stable connection facts directly; no extra hidden explanation text. */
function statusDetailHtml(s, l) {
  const fmtText = Array.isArray(s.formats)
    ? s.formats.map((x) => x.label).join(" / ") : String(s.formats || "");
  const rows = [
    ["服务商", l.provider_label || l.provider || "—"],
    ["模式", l.mode === "mock" ? "离线模拟（不发出任何网络请求）" : "联网已启用"],
    ["API 地址", l.base_url || "—"],
    ["当前模型", l.model || "未指定模型"],
    ["视觉模型", l.vision_model || "—"],
    ["密钥", l.has_key ? "已配置（" + (l.key_source || "本机") + "）" : "尚未配置"],
    ["源语言", (Array.isArray(s.source_languages)
      ? s.source_languages.map((x) => x.label).join(" / ") : "英语 / 法语 / 德语 / 俄语 / 日语 / 意大利语 / 西班牙语") +
      " → " + langLabel(s.target_language || "zh-Hans") +
      (s.source_language ? "（本书源语言：" + langLabel(s.source_language) + "）" : "")],
    ["Calibre", s.calibre && s.calibre.installed
      ? "已找到（" + (s.calibre.directory || "") + "）" : "未安装，自动转换已禁用"],
    ["支持格式", fmtText || "—"],
    ["运行环境", (s.target_stack || "—") + "（本机 Python " + (s.python || "—") + "）"]
  ];
  return rows.filter((r) => !(isMobileLayout() && r[0] === "Calibre")).map((r) =>
    "<div><b>" + esc(r[0]) + "：</b>" + esc(r[1]) + "</div>").join("");
}

function renderStatusDetail(html) {
  ["connDetailTip", "workConnDetail"].forEach((id) => {
    const el = $(id);
    if (el) el.innerHTML = html;
  });
}

function syncWorkConn() {
  const box = $("workConn");
  if (box) box.hidden = !!S.bookId || S.view !== "work";
}

async function loadStatus() {
  try {
    const s = await api("/api/status");
    const l = s.llm || {};
    S.llmModel = l.model || "";
    S.llmProvider = l.provider || "";
    S.llmProviderLabel = l.provider_label || l.provider || "";
    const warn = $("statusWarn");
    if (warn) warn.textContent = (l.mode !== "mock" && l.key_warning)
      ? l.key_warning
      : (l.mode !== "mock" && l.model_warning
        ? "当前模型不可用：:batch 仅支持异步批量，请改用实时模型"
        : (l.mode !== "mock" && l.model_hint
          ? l.model_hint
          : (l.mode === "mock" ? "离线模拟 · 未发出网络请求"
            : (l.has_key === false ? "尚未配置密钥" : ""))));
    const top = warn && warn.closest(".topstatus");
    if (top) top.hidden = !warn.textContent;
    const box = $("connModelWarn");
    if (box) {
      const full = [l.key_warning, l.model_hint, l.model_warning,
                    l.vision_model_warning].filter(Boolean).join(" ");
      box.hidden = !full;
      box.innerHTML = full
        ? esc(full) + (l.model_warning
          ? " <button id='btnFixBatchModel' class='mini'>改用同名实时模型</button>" : "")
        : "";
      const fix = $("btnFixBatchModel");
      if (fix) fix.onclick = () => {
        $("connModel").value = (l.model || "").replace(/:batch$/i, "");
        if ((l.vision_model || "").toLowerCase().endsWith(":batch")) $("connVisionModel").value = "";
        saveConnection(false);
      };
    }
    renderStatusDetail(statusDetailHtml(s, l));
    renderStatusBar();
  } catch (e) {
    const warn = $("statusWarn");
    if (warn) warn.textContent = "";
    const top = warn && warn.closest(".topstatus");
    if (top) top.hidden = true;
  }
}

function usageMoney(value) {
  const n = Number(value) || 0;
  return "$" + (n >= 0.01 ? n.toFixed(4) : n.toFixed(5));
}

function showUsageTip(text, event) {
  const tip = $("usageTip");
  if (!tip) return;
  tip.textContent = text || "";
  tip.hidden = !text;
  if (!text) return;
  const margin = 10;
  const x = Number(event.clientX) || 0;
  const y = Number(event.clientY) || 0;
  const width = tip.offsetWidth || 160;
  const height = tip.offsetHeight || 30;
  tip.style.left = Math.max(margin, Math.min(x + 12, window.innerWidth - width - margin)) + "px";
  tip.style.top = Math.max(margin, Math.min(y + 12, window.innerHeight - height - margin)) + "px";
}

function hideUsageTip() {
  const tip = $("usageTip");
  if (tip) { tip.hidden = true; tip.textContent = ""; }
}

function renderUsageChart(data) {
  const box = $("usageChart");
  if (!box) return;
  const values = (data.values || []).map((x) => Number(x) || 0);
  if (!values.length) {
    box.innerHTML = "<div class='cap'>暂无用量记录</div>";
    return;
  }
  const W = 300;
  const H = 124;
  const pad = 9;
  const bottom = 18;
  const max = Math.max(...values, 1);
  const n = values.length;
  const slot = (W - pad * 2) / n;
  const bw = Math.max(2, slot * 0.62);
  let bars = "";
  values.forEach((v, i) => {
    const h = Math.max(v > 0 ? 2 : 0, (v / max) * (H - bottom - 16));
    const x = pad + i * slot + (slot - bw) / 2;
    const y = H - bottom - h;
    const label = String((data.labels || [])[i] || "");
    const shown = data.metric === "cost" ? usageMoney(v)
      : (fmtTokens(v) + " " + (data.unit || "tok"));
    const tip = label ? (label + " · " + shown) : shown;
    bars += "<rect class='usage-bar' x='" + x.toFixed(1) + "' y='" + y.toFixed(1) +
      "' width='" + bw.toFixed(1) + "' height='" + h.toFixed(1) + "' rx='2' fill='" +
      (i === n - 1 ? "#E4A6B3" : "#83B7D8") + "' opacity='" +
      (i === n - 1 ? "1" : ".82") + "' data-tip='" + esc(tip) + "'>" +
      "<title>" + esc(tip) + "</title></rect>";
  });
  let ticks = "";
  const step = Math.max(1, Math.ceil(n / 5));
  for (let i = 0; i < n; i += step) {
    ticks += "<text x='" + (pad + i * slot + slot / 2).toFixed(1) +
      "' y='" + (H - 5) + "' text-anchor='middle' font-size='8' fill='#7A8B99'>" +
      esc((data.labels || [])[i] || "") + "</text>";
  }
  const peak = data.metric === "cost" ? usageMoney(max) : fmtTokens(max);
  const peakFill = data.metric === "cost" ? "#C95272" : "#7A8B99";
  box.innerHTML = "<svg viewBox='0 0 " + W + " " + H + "' aria-label='Token 使用统计'>" +
    "<line x1='" + pad + "' y1='" + (H - bottom) + "' x2='" + (W - pad) +
    "' y2='" + (H - bottom) + "' stroke='#DCE7EF'/>" +
    "<text x='" + pad + "' y='10' font-size='9' fill='" + peakFill + "'>" +
    esc(data.unit || "tok") + " · 峰值 " + esc(peak) + "</text>" +
    bars + ticks + "</svg>";
  const tipEl = $("usageTip");
  if (tipEl) tipEl.classList.toggle("money", data.metric === "cost");
  box.querySelectorAll(".usage-bar").forEach((bar) => {
    bar.addEventListener("pointerenter", (e) => showUsageTip(bar.dataset.tip || "", e));
    bar.addEventListener("pointermove", (e) => showUsageTip(bar.dataset.tip || "", e));
    bar.addEventListener("pointerleave", hideUsageTip);
    bar.addEventListener("pointercancel", hideUsageTip);
  });
}

function renderUsageSummary(data) {
  const box = $("usageSummary");
  if (!box) return;
  const s = (data && data.summary) || {};
  const w = s.windows || {};
  const card = (label, item) =>
    "<div class='usage-card'><span>" + label + "</span><b class='money'>" +
    usageMoney(item && item.cost_usd) + "</b><span>" +
    fmtTokens(item && item.tokens) + " tok</span></div>";
  box.innerHTML = card("过去 1 小时", w.hour) + card("过去 1 天", w.day) +
    card("过去 1 个月", w.month);
  const models = Object.entries(s.by_model || {})
    .sort((a, b) => (b[1].cost_usd || 0) - (a[1].cost_usd || 0));
  const mbox = $("usageModels");
  if (mbox) {
    mbox.innerHTML = models.length
      ? models.slice(0, 4).map(([name, v]) =>
          "<div class='um-row' title='" + esc(name + "：" + fmtTokens(v.tokens) + " tok / " + usageMoney(v.cost_usd)) +
          "'><span>" + esc(name) + "</span><b>" + fmtTokens(v.tokens) + " tok · " +
          "<span class='money'>" + usageMoney(v.cost_usd) + "</span></b></div>").join("")
      : "<div class='cap'>尚无模型用量记录</div>";
  }
}

function renderStatusBar() {
  if (!$("sbModel")) return;
  $("sbModel").textContent = S.llmModel || "—";
  let text = "空闲";
  let pct = 0;
  const queue = (S.queueItems || []).find((x) => x.status === "running");
  if (queue) {
    text = "学习 " + (queue.progress || 0) + "% · " + (queue.stage || "处理中");
    pct = Number(queue.progress) || 0;
  } else if (S.taskRunning && S.lastTask) {
    const t = S.lastTask;
    const total = Number(t.overall_total != null ? t.overall_total : t.total) || 0;
    const done = Number(t.overall_done != null ? t.overall_done : t.done) || 0;
    text = "翻译 · " + (t.stage || "进行中") + " " +
      done + (total ? "/" + total : "") + " 段";
    pct = total ? Math.min(100, done / total * 100) : 0;
  } else if (S.trialRunning && S.lastTrial) {
    const t = S.lastTrial;
    const total = Number(t.total) || 0;
    const done = Number(t.done) || 0;
    text = "试译 " + done + (total ? "/" + total : "") + " 段";
    pct = total ? Math.min(100, done / total * 100) : 0;
  }
  $("sbTask").textContent = text;
  $("sbTaskBar").style.width = Math.max(0, Math.min(100, pct)) + "%";
  const u = S.usageData || {};
  const s = u.summary || {};
  $("sbRate").textContent = fmtTokens(s.rate_tokens_per_min || 0) + "/分";
  $("sbTokens").textContent = fmtTokens(s.total_tokens || 0) + " tok";
  $("sbCost").textContent = s.total_cost_usd != null ? "≈ " + usageMoney(s.total_cost_usd) : "";
  const byModel = Object.entries(s.by_model || {});
  $("sbCost").title = byModel.length
    ? byModel.map(([m, v]) => m + "：" + fmtTokens(v.tokens) + " tok / " + usageMoney(v.cost_usd)).join("\n")
    : "尚无模型用量记录";
}

async function loadUsage(withChart) {
  try {
    const u = await api("/api/usage?interval=" + encodeURIComponent(S.usageInterval || "hour") +
      "&metric=" + encodeURIComponent(S.usageMetric || "tokens"));
    S.usageData = u;
    if (withChart) {
      renderUsageChart(u);
      renderUsageSummary(u);
      document.querySelectorAll("#usageHour,#usageDay").forEach((el) =>
        el.classList.toggle("active", el.id === "usage" + (S.usageInterval === "day" ? "Day" : "Hour")));
      const metricId = ({ tokens: "usageTokens", rate: "usageRate", cost: "usageCost" })[S.usageMetric];
      document.querySelectorAll("#usageTokens,#usageRate,#usageCost").forEach((el) =>
        el.classList.toggle("active", el.id === metricId));
    }
    renderStatusBar();
  } catch (e) {
    if (withChart && $("usageChart")) $("usageChart").innerHTML = "<div class='cap'>用量读取失败</div>";
  }
}

function setUsageMode(interval, metric) {
  if (interval) S.usageInterval = interval;
  if (metric) S.usageMetric = metric;
  loadUsage(true);
}

function moveGlobalSlider() {
  const wrap = document.querySelector(".globaltabs");
  const active = wrap && wrap.querySelector(".gtab.active");
  const slider = wrap && wrap.querySelector(".gtab-slider");
  if (!wrap || !active || !slider) return;
  const wr = wrap.getBoundingClientRect();
  const ar = active.getBoundingClientRect();
  slider.style.width = ar.width + "px";
  slider.style.transform = "translateX(" + (ar.left - wr.left) + "px)";
}

function showView(name) {
  S.view = name;
  const views = {work: "viewWork", templates: "viewTemplates", web: "viewWeb", pdfocr: "viewPdfOcr", connect: "viewConnect"};
  Object.entries(views).forEach(([k, id]) => {
    const el = $(id);
    if (!el) return;
    const active = k === name;
    el.hidden = !active;
    if (active) {
      el.classList.remove("view-enter");
      void el.offsetWidth;
      el.classList.add("view-enter");
    }
  });
  $("navWork").classList.toggle("active", name === "work");
  $("navTemplates").classList.toggle("active", name === "templates");
  $("navWeb").classList.toggle("active", name === "web");
  if ($("navPdfOcr")) $("navPdfOcr").classList.toggle("active", name === "pdfocr");
  $("navConnect").classList.toggle("active", name === "connect");
  if (name === "connect") { setReportPolling(false); loadConnection(); loadProviderHub(); loadStatus(); loadUsage(true); if (!S.models.length) loadModels(false); }
  if (name === "templates") { setReportPolling(false); loadStudio(); }
  if (name === "web") { setReportPolling(false); loadWebBooks(); }
  if (name === "pdfocr") { setReportPolling(false); loadPdfOcrStatus(false); loadPdfOcrJobs(); }
  syncWorkConn();
  requestAnimationFrame(moveGlobalSlider);
}

/* ---------------- connection & models ---------------- */

async function loadConnection() {
  try {
    const r = await api("/api/connection");
    const c = r.config || {}, st = r.status || {};
    S.conn = c;
    S.presets = st.presets || [];
    if (PH.hub) renderProviderHub();
    const grouped = {};
    S.presets.forEach((p) => {
      const group = p.group || "其他";
      (grouped[group] || (grouped[group] = [])).push(p);
    });
    $("connProvider").innerHTML = Object.entries(grouped).map(([group, rows]) =>
      "<optgroup label='" + esc(group) + "'>" + rows.map((p) =>
        "<option value='" + esc(p.id) + "'>" + esc(p.label) + "</option>").join("") +
      "</optgroup>").join("");
    if (c.provider === "local" && ![...$("connProvider").options].some((o) => o.value === "local")) {
      const legacy = document.createElement("option");
      legacy.value = "local";
      legacy.textContent = "本地部署（旧配置，已移到下方）";
      $("connProvider").appendChild(legacy);
    }
    $("connProvider").value = c.provider || "openai";
    $("connBaseUrl").value = c.base_url || "";
    $("connKey").value = "";
    $("connKeyHint").textContent = (c.has_key
      ? "当前使用：" + c.masked_key + "（来源：" + c.key_source + "）。下方可切换或单独删除；输入新密钥会追加。"
      : (st.key_optional ? "当前是本地/局域网端点，通常不需要 API key；留空即可。"
        : "当前没有保存密钥；离线模拟以外必须填写。"))
      + (st.key_warning ? " ⚠ " + st.key_warning : "");
    renderConnectionKeys(c);
    $("connModel").value = c.model || "";
    $("connVisionModel").value = c.vision_model || "";
    $("connTimeout").value = c.timeout || 120;
    $("connProxy").value = c.proxy || "";
    $("connMock").checked = !!c.mock;
    $("connPriceIn").value = c.price_in == null ? "" : c.price_in;
    $("connPriceOut").value = c.price_out == null ? "" : c.price_out;
    $("connLocalEnabled").checked = !!c.local_enabled;
    $("connLocalAutoReview").checked = !!c.local_auto_review;
    $("connLocalBaseUrl").value = c.local_base_url || "http://127.0.0.1:11434/v1";
    $("connLocalModel").value = c.local_model || "";
    $("connLocalTimeout").value = c.local_timeout || 120;
    $("connLocalKey").value = "";
    $("connLocalClearKey").checked = false;
    const local = st.local || {};
    $("connLocalHint").textContent = c.local_has_key
      ? "本地端点已保存密钥；留空表示不修改。"
      : (local.enabled ? "本地模型已启用；多数本机端点不需要 API key。"
        : "未启用本地模型；联网模型仍照常使用。");
    $("localModelsMeta").textContent = local.enabled
      ? "本地模型已启用" : "本地模型未启用";
    onProviderChange(true);
  } catch (e) { connMsg("<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function scanLocalModels() {
  connMsg("正在扫描本机常见端口…");
  try {
    const r = await api("/api/local/scan");
    S.localFound = r.found || [];
    const sel = $("localScanSelect");
    sel.innerHTML = S.localFound.length
      ? S.localFound.map((x, i) => "<option value='" + i + "'>" +
          esc(x.label) + " · " + esc(x.base_url) + "（" + x.count + " 个模型）</option>").join("")
      : "<option value=''>未发现本机端点（请确认 Ollama / LM Studio 已启动）</option>";
    connMsg(S.localFound.length
      ? "发现 " + S.localFound.length + " 个本机端点，选择后点「使用选中端点」。"
      : "未发现本机端点；可手动填写 base_url（如 http://127.0.0.1:11434/v1）。", !S.localFound.length);
  } catch (e) { connMsg(e.message, true); }
}

async function useLocalEndpoint() {
  const index = Number($("localScanSelect").value);
  const found = S.localFound[index];
  if (!found) { connMsg("请先扫描并选择一个本机端点", true); return; }
  $("connLocalEnabled").checked = true;
  $("connLocalBaseUrl").value = found.base_url;
  $("connLocalModel").value = (found.models[0] || {}).id || "";
  await saveConnection(true, true);
  await loadLocalModels(true);
  connMsg("已启用本地端点 " + found.base_url + "，联网模型与本地模型可同时保留。", false);
}

function onProviderChange(keepValues) {
  const id = $("connProvider").value;
  const preset = S.presets.find((p) => p.id === id);
  $("connProviderNote").textContent = preset ? preset.note : "";
  if (!keepValues && preset && id !== "custom") {
    $("connBaseUrl").value = preset.base_url || "";
    if (preset.models && preset.models.length) $("connModel").value = preset.models[0];
  }
}

function connPayload(includeKey) {
  return {
    provider: $("connProvider").value,
    base_url: $("connBaseUrl").value.trim(),
    api_key: includeKey === false ? "" : $("connKey").value.trim(),
    clear_key: false,
    model: $("connModel").value.trim(),
    vision_model: $("connVisionModel").value.trim(),
    timeout: Number($("connTimeout").value) || 120,
    proxy: $("connProxy").value.trim(),
    mock: $("connMock").checked,
    /* OpenRouter attribution headers have no UI fields any more; keep any
       previously saved values so removing the inputs does not silently
       change an existing live connection. */
    site_url: (S.conn && S.conn.site_url) || "",
    site_title: (S.conn && S.conn.site_title) || "",
    local_enabled: $("connLocalEnabled").checked,
    local_auto_review: $("connLocalAutoReview").checked,
    local_base_url: $("connLocalBaseUrl").value.trim(),
    local_model: $("connLocalModel").value.trim(),
    local_api_key: includeKey === false ? "" : $("connLocalKey").value.trim(),
    clear_local_key: $("connLocalClearKey").checked,
    local_timeout: Number($("connLocalTimeout").value) || 120,
    price_in: $("connPriceIn").value === "" ? null : Number($("connPriceIn").value),
    price_out: $("connPriceOut").value === "" ? null : Number($("connPriceOut").value)
  };
}

function renderConnectionKeys(c) {
  const box = $("connKeyList");
  if (!box) return;
  const rows = (c && c.keys) || [];
  if (!rows.length) { box.innerHTML = ""; return; }
  box.innerHTML = rows.map((k) => {
    const mask = esc(k.masked || "");
    return "<div class='keyrow" + (k.active ? " active" : "") + "'>" +
      "<button type='button' class='keypick' data-key-id='" + esc(k.id) + "'" +
      (k.active ? " title='当前正在使用'" : " title='点击切换到这枚密钥'") + ">" +
      "<span class='keydot'></span><span class='keymask'>" + mask + "</span>" +
      "<span class='keytag'>" + (k.active ? "当前使用" : "点击切换") + "</span></button>" +
      "<button type='button' class='mini danger keydel' data-del-id='" + esc(k.id) +
      "' title='只删除这一枚密钥'>删除</button></div>";
  }).join("");
  box.querySelectorAll(".keypick").forEach((el) => {
    el.onclick = () => activateConnectionKey(el.dataset.keyId);
  });
  box.querySelectorAll(".keydel").forEach((el) => {
    el.onclick = (e) => { e.stopPropagation(); deleteConnectionKey(el.dataset.delId); };
  });
}

async function activateConnectionKey(keyid) {
  const row = ((S.conn && S.conn.keys) || []).find((k) => k.id === keyid);
  if (!row || row.active) return;
  try {
    await post("/api/connection/keys/" + encodeURIComponent(keyid) + "/activate", {});
    await loadConnection();
    await loadStatus();
    await loadModels(true);
    connMsg("<span class='ok'>已切换到密钥 " + esc(row.masked) + "。</span>");
  } catch (e) {
    connMsg("<span class='warn'>切换密钥失败：" + esc(e.message) + "</span>");
  }
}

async function deleteConnectionKey(keyid) {
  const row = ((S.conn && S.conn.keys) || []).find((k) => k.id === keyid);
  if (!row) return;
  if (!await showAppConfirm(
    "删除这枚密钥",
    "将只删除 " + row.masked + " 这一枚密钥，其他密钥保留。" +
    (row.active ? "它是当前使用的密钥，删除后会切换到下一枚。" : "") +
    "此操作不可撤销。",
    "删除这枚")) return;
  try {
    await api("/api/connection/keys/" + encodeURIComponent(keyid), { method: "DELETE" });
    await loadConnection();
    await loadStatus();
    await loadModels(true);
    connMsg("<span class='ok'>已删除密钥 " + esc(row.masked) + "。</span>");
  } catch (e) {
    connMsg("<span class='warn'>删除密钥失败：" + esc(e.message) + "</span>");
  }
}

async function saveConnection(includeKey, quiet) {
  if (!quiet) connMsg("保存中…");
  else saveState("保存中…");
  try {
    const submittedKey = includeKey ? $("connKey").value.trim() : "";
    await post("/api/connection", connPayload(includeKey));
    await loadStatus();
    if (quiet) {
      if (submittedKey) await loadConnection();
      saveState("已自动保存");
      return;
    }
    connMsg("<span class='ok'>连接设置已保存，正在刷新模型列表…</span>");
    const refreshTasks = [loadConnection(), loadModels(true)];
    if ($("connLocalEnabled").checked) refreshTasks.push(loadLocalModels(true));
    await Promise.all(refreshTasks);
    connMsg("<span class='ok'>连接设置已保存到本机，模型列表已刷新。立即生效，无需重启。</span>");
    saveState("已保存");
  } catch (e) {
    if (quiet) { saveState("自动保存失败，请点按钮重试", true); return; }
    connMsg("<span class='warn'>" + esc(e.message) + "</span>");
    saveState("保存失败", true);
  }
}

async function saveApiAndRefreshModels() {
  const btn = $("btnSaveConnQuick");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "保存中…";
  try {
    await saveConnection(true, false);
  } finally {
    btn.disabled = false;
    btn.textContent = "保存";
  }
}

async function testConnection(withChat) {
  connMsg((withChat ? "正在发送一条极短的真实模型调用…" : "正在测试网络与模型列表接口…"));
  try {
    await post("/api/connection", connPayload());
    const r = await post("/api/connection/test", { with_chat: withChat });
    const rows = (r.steps || []).map((x) =>
      "<div class='card'><b>" + esc(x.step) + "</b> " + (x.ok ? "<span class='tag2 vision'>成功</span>" : "<span class='tag2 reason'>失败</span>") +
      "<div>" + esc(x.detail) + "</div></div>").join("");
    connMsg("<span class='" + (r.ok ? "ok" : "warn") + "'>" + (r.ok ? "连接可用" : "连接不可用") + "</span>" +
      (r.elapsed_ms ? " · 耗时 " + r.elapsed_ms + " ms" : "") +
      (r.error ? "<div class='warn'>" + esc(r.error) + "</div>" : "") + rows);
    await Promise.all([loadConnection(), loadStatus()]);
  } catch (e) { connMsg("<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function loadModels(refresh) {
  try {
    const r = await api("/api/models?refresh=" + (refresh ? "1" : "0"));
    S.models = r.models || [];
    renderModels();
    fillModelDatalists();
    $("modelsMeta").textContent = "共 " + S.models.length + " 个 · 来源：" +
      ({ live: "在线拉取", cache: "本地缓存", presets: "内置常用模型" }[r.source] || r.source);
    if (r.error) $("modelsMeta").textContent += " · " + r.error;
    if (r.key_warning) $("modelsMeta").textContent += " · " + r.key_warning;
    if (r.hint) $("modelsMeta").textContent += " · " + r.hint;
  } catch (e) { $("modelsMeta").textContent = e.message; }
}

async function loadLocalModels(refresh) {
  const meta = $("localModelsMeta");
  if (meta) meta.textContent = "正在读取本地模型…";
  try {
    const r = await api("/api/models/local?refresh=" + (refresh ? "1" : "0"));
    S.localModels = r.models || [];
    $("connLocalModelList").innerHTML = S.localModels.map((m) =>
      "<option value='" + esc(m.id) + "'></option>").join("");
    $("connLocalModelSelect").innerHTML = "<option value=''>从本机模型列表选择…</option>" +
      S.localModels.map((m) => "<option value='" + esc(m.id) + "'>" + esc(m.id) +
        (m.vision ? " · 可识图" : "") + "</option>").join("");
    const label = ({ live: "在线拉取", cache: "本地缓存" }[r.source] || r.source || "本地");
    if (meta) meta.textContent = "共 " + S.localModels.length + " 个 · " + label +
      (r.error ? " · " + r.error : "");
    if (!S.localModels.length) {
      $("connLocalModelSelect").innerHTML =
        "<option value=''>未读取到本地模型，可直接填写模型 ID</option>";
    }
  } catch (e) {
    S.localModels = [];
    if (meta) meta.textContent = "读取失败：" + e.message;
  }
}

function filteredModels(visionOnly) {
  const q = ($("modelFilter").value || "").trim().toLowerCase();
  return S.models.filter((m) => (visionOnly ? m.vision : true) &&
    (!q || m.id.toLowerCase().includes(q) || (m.name || "").toLowerCase().includes(q)));
}

function renderModels() {
  const rows = filteredModels($("visionOnly").checked).slice(0, 300);
  $("modelsList").innerHTML = rows.length ? rows.map((m) =>
    "<div class='modelrow' data-id='" + esc(m.id) + "'>" +
    "<div><span class='mid'>" + esc(m.id) + "</span><span class='mname'>" + esc(m.name || "") + "</span></div>" +
    "<div>" + (m.vision ? "<span class='tag2 vision'>可识图</span>" : "") +
    (m.reasoning ? "<span class='tag2 reason'>推理型</span>" : "") +
    (m.batch_only ? "<span class='tag2 warn2'>仅批量 · 同步不可用</span>" : "") +
    "<span class='mprice'>" + (m.price_in == null ? "" : " $" + m.price_in + "/1K in") + "</span></div></div>").join("")
    : "<div class='card'>没有匹配的模型。可直接输入模型 ID，或点击「在线重新拉取」。</div>";
  document.querySelectorAll(".modelrow").forEach((el) => el.onclick = () => {
    const m = S.models.find((x) => x.id === el.dataset.id);
    if (m && m.batch_only) {
      connMsg("<span class='warn'>该模型是异步 Batch 变体，无法用于同步翻译；请选择去掉 :batch 后缀的同名实时模型。</span>");
      return;
    }
    $("connModel").value = el.dataset.id;
    connMsg("<span class='ok'>已选择主模型：" + esc(el.dataset.id) + "，正在保存…</span>");
    saveConnection(false, true).then(() =>
      connMsg("<span class='ok'>已选择并保存主模型：" + esc(el.dataset.id) + "。</span>"));
  });
}

function fillModelDatalists() {
  // :batch variants only accept the async Batch API. Never offer them as a
  // selectable option; they stay visible in the catalogue with a warning tag.
  const usable = S.models.filter((m) => !m.batch_only);
  const all = usable.map((m) => "<option value='" + esc(m.id) + "'></option>").join("");
  $("connModelList").innerHTML = all;
  $("connVisionList").innerHTML = usable.filter((m) => m.vision)
    .map((m) => "<option value='" + esc(m.id) + "'></option>").join("");
  const opts = (visionOnly) => "<option value=''>从列表选…</option>" +
    usable.filter((m) => visionOnly ? m.vision : true)
      .map((m) => "<option value='" + esc(m.id) + "'>" + esc(m.id) + (m.vision ? "（可识图）" : "") + "</option>").join("");
  $("connVisionSelect").innerHTML = opts(true);
}

/* ---------------- multi-provider hub ---------------- */

const PH = { hub: null, browsing: "", models: [] };
const refKey = (r) => (r.provider_id || "main") + "\u0001" + (r.model || "");
function phProviderLabel(pid) {
  const p = ((PH.hub || {}).providers || []).find((x) => x.id === pid);
  return p ? p.label : pid;
}

async function loadProviderHub(data) {
  try {
    PH.hub = data || await api("/api/providers");
    renderProviderHub();
  } catch (e) { connMsg("<span class='warn'>" + esc(e.message) + "</span>"); }
}

function renderProviderHub() {
  const h = PH.hub || { providers: [], favorites: [], tiered: {} };
  $("phPreset").innerHTML = (S.presets || []).filter((p) => !p.hidden).map((p) =>
    "<option value='" + esc(p.id) + "'>" + esc(p.label) + "</option>").join("");
  $("phProviders").innerHTML = h.providers.map((p) =>
    "<div class='ph-row'><div><b>" + esc(p.label) + "</b><span class='muted'> " + esc(p.base_url) +
    " · " + (p.has_key ? "密钥 " + esc(p.masked_key) : "无密钥") + "</span></div><div>" +
    "<button class='mini' data-ph-browse='" + esc(p.id) + "'>拉取模型</button>" +
    (p.main ? "" : " <button class='mini' data-ph-del='" + esc(p.id) + "'>删除</button>") +
    "</div></div>").join("");
  const favs = h.favorites || [];
  $("phFavs").innerHTML = favs.length ? favs.map((f, i) =>
    "<span class='ph-fav'>" + esc(phProviderLabel(f.provider_id)) + " · <b>" + esc(f.model) + "</b>" +
    (f.price_in == null ? "" : " <span class='muted'>$" + f.price_in + "/1K</span>") +
    " <button class='mini' data-ph-unfav='" + i + "' title='移出常用'>×</button></span>").join("")
    : "<span class='muted'>还没有常用模型：点供应商的「拉取模型」，再点模型旁的 ☆ 收藏。</span>";
  const t = h.tiered || {};
  $("connTiered").checked = !!t.enabled;
  $("connTieredBox").hidden = !t.enabled;
  const opt = (r, label) => "<option value='" + esc(refKey(r)) + "'>" + esc(label) + "</option>";
  const favOpts = favs.map((f) => opt(f, phProviderLabel(f.provider_id) + " · " + f.model)).join("");
  const keep = (r, list) => (r && r.model && !list.some((f) => refKey(f) === refKey(r)))
    ? opt(r, phProviderLabel(r.provider_id) + " · " + r.model + "（不在常用列表）") : "";
  $("phStrong").innerHTML = opt({ provider_id: "main", model: "" }, "主连接的主模型（默认）") +
    keep(t.strong, favs) + favOpts;
  $("phLight").innerHTML = opt({ provider_id: "main", model: "" }, "请选择…") + keep(t.light, favs) + favOpts;
  $("phStrong").value = refKey(t.strong || {});
  $("phLight").value = refKey(t.light || {});
}

function renderProviderModels() {
  const q = ($("phFilter").value || "").trim().toLowerCase();
  const favs = new Set(((PH.hub || {}).favorites || []).map(refKey));
  const rows = PH.models.filter((m) => !m.batch_only &&
    (!q || m.id.toLowerCase().includes(q) || (m.name || "").toLowerCase().includes(q))).slice(0, 400);
  $("phModelList").innerHTML = rows.length ? rows.map((m) => {
    const on = favs.has(refKey({ provider_id: PH.browsing, model: m.id }));
    return "<div class='modelrow'><div><span class='mid'>" + esc(m.id) + "</span><span class='mname'>" +
      esc(m.name || "") + "</span></div><div>" +
      (m.price_in == null ? "" : "<span class='mprice'>$" + m.price_in + "/1K in</span> ") +
      "<button class='mini' data-ph-fav='" + esc(m.id) + "'" + (on ? " disabled" : "") + ">" +
      (on ? "★ 已收藏" : "☆ 加入常用") + "</button></div></div>";
  }).join("") : "<div class='card'>没有匹配的模型。</div>";
}

async function browseProvider(pid, refresh) {
  PH.browsing = pid;
  $("phBrowser").hidden = false;
  $("phBrowserTitle").textContent = phProviderLabel(pid) + " 的模型";
  $("phBrowserMeta").textContent = "拉取中…";
  try {
    const r = await api("/api/providers/" + encodeURIComponent(pid) + "/models?refresh=" + (refresh ? "1" : "0"));
    if (PH.browsing !== pid) return;
    PH.models = r.models || [];
    $("phBrowserMeta").textContent = "共 " + PH.models.length + " 个" + (r.error ? " · " + r.error : "");
    renderProviderModels();
  } catch (e) { $("phBrowserMeta").textContent = "拉取失败：" + e.message; }
}

async function saveFavorites(list) {
  await loadProviderHub(await post("/api/favorites", { favorites: list }));
}

async function saveTiered(patch) {
  try {
    await loadProviderHub(await post("/api/tiered", patch));
    connMsg("<span class='ok'>分级模型设置已保存。</span>");
  } catch (e) { connMsg("<span class='warn'>" + esc(e.message) + "</span>"); }
}

function parseRef(v) {
  const [provider_id, model] = String(v || "").split("\u0001");
  return { provider_id: provider_id || "main", model: model || "" };
}

function setupProviderHub() {
  $("phProviders").addEventListener("click", async (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    if (b.dataset.phBrowse) browseProvider(b.dataset.phBrowse, false);
    if (b.dataset.phDel) {
      if (!confirm("删除供应商「" + phProviderLabel(b.dataset.phDel) + "」及其常用模型？")) return;
      try {
        await loadProviderHub(await api("/api/providers/" + encodeURIComponent(b.dataset.phDel), { method: "DELETE" }));
        if (PH.browsing === b.dataset.phDel) $("phBrowser").hidden = true;
      } catch (e) { connMsg("<span class='warn'>" + esc(e.message) + "</span>"); }
    }
  });
  $("phAdd").onclick = async () => {
    try {
      const r = await post("/api/providers", {
        provider: $("phPreset").value, label: $("phLabel").value.trim(),
        base_url: $("phBaseUrl").value.trim(), api_key: $("phKey").value.trim(),
      });
      $("phLabel").value = $("phBaseUrl").value = $("phKey").value = "";
      await loadProviderHub(r);
      browseProvider(r.id, true);
    } catch (e) { connMsg("<span class='warn'>" + esc(e.message) + "</span>"); }
  };
  $("phModelList").addEventListener("click", (ev) => {
    const b = ev.target.closest("button[data-ph-fav]");
    if (!b) return;
    const m = PH.models.find((x) => x.id === b.dataset.phFav) || {};
    const row = { provider_id: PH.browsing, model: b.dataset.phFav };
    if (m.price_in != null) row.price_in = m.price_in;
    if (m.price_out != null) row.price_out = m.price_out;
    saveFavorites([...((PH.hub || {}).favorites || []), row]).then(renderProviderModels);
  });
  $("phFavs").addEventListener("click", (ev) => {
    const b = ev.target.closest("button[data-ph-unfav]");
    if (!b) return;
    const list = ((PH.hub || {}).favorites || []).filter((_f, i) => String(i) !== b.dataset.phUnfav);
    saveFavorites(list).then(() => { if (!$("phBrowser").hidden) renderProviderModels(); });
  });
  $("phFilter").addEventListener("input", renderProviderModels);
  $("phRefresh").onclick = () => PH.browsing && browseProvider(PH.browsing, true);
  $("phClose").onclick = () => { $("phBrowser").hidden = true; };
  $("connTiered").addEventListener("change", () => {
    $("connTieredBox").hidden = !$("connTiered").checked;
    saveTiered({ enabled: $("connTiered").checked });
  });
  $("phStrong").addEventListener("change", () => saveTiered({ strong: parseRef($("phStrong").value) }));
  $("phLight").addEventListener("change", () => saveTiered({ light: parseRef($("phLight").value) }));
}

/* ---------------- projects ---------------- */

async function loadProjects() {
  const list = await api("/api/projects");
  S.projects = list;
  $("projects").innerHTML = list.length ? list.map((p) =>
    "<div class='proj " + (p.book_id === S.bookId ? "active" : "") + "' data-id='" + esc(p.book_id) + "'>" +
    "<div class='projtitle'>" + esc(p.title) + "</div><div class='sub'>全书 " +
    fmtCharCount(p.characters) + " · 已译 " + fmtCharCount(p.characters_done) +
    " · " + p.note_links + " 注释链接 · " + esc(p.format_label || "EPUB") +
    "</div><button class='projdel mini' data-del='" + esc(p.book_id) + "' title='删除这个本地项目'>删除</button></div>").join("") : "<p class='hint'>暂无项目</p>";
  document.querySelectorAll(".proj").forEach((el) => el.addEventListener("click", async () => {
    const id = el.dataset.id;
    if (!id || S.openingBookId) return;
    S.openingBookId = id;
    el.classList.add("is-opening");
    let badge = el.querySelector(".proj-opening-hint");
    if (!badge) {
      badge = document.createElement("div");
      badge.className = "proj-opening-hint";
      badge.innerHTML = "<span class='et-spin' aria-hidden='true'></span><span>正在打开…</span>";
      el.appendChild(badge);
    }
    try {
      await selectBook(id);
      if (window.matchMedia("(max-width:700px)").matches) {
        const workspace = $("workspace");
        if (workspace && !workspace.hidden) {
          setTimeout(() => workspace.scrollIntoView({ block: "start", behavior: "smooth" }), 80);
        }
      }
    } finally {
      S.openingBookId = "";
      el.classList.remove("is-opening");
      if (badge) badge.remove();
    }
  }));
  document.querySelectorAll(".projdel").forEach((el) => el.addEventListener("click", (event) => {
    event.stopPropagation();
    const id = el.dataset.del;
    const card = el.closest(".proj");
    const title = card ? (card.querySelector(".projtitle") || {}).textContent || "" : "";
    deleteProject(id, title);
  }));
}

function showAppConfirm(title, message, okLabel) {
  return new Promise((resolve) => {
    const modal = $("appConfirm");
    const ok = $("appConfirmOk");
    const cancel = $("appConfirmCancel");
    if (!modal || !ok || !cancel) { resolve(false); return; }
    $("appConfirmTitle").textContent = title || "确认操作";
    $("appConfirmText").textContent = message || "";
    ok.textContent = okLabel || "确定";
    modal.hidden = false;
    let done = false;
    const finish = (value) => {
      if (done) return;
      done = true;
      modal.hidden = true;
      modal.removeEventListener("click", backdrop);
      document.removeEventListener("keydown", keys);
      resolve(value);
    };
    const backdrop = (event) => { if (event.target === modal) finish(false); };
    const keys = (event) => {
      if (event.key === "Escape") finish(false);
      else if (event.key === "Enter") finish(true);
    };
    modal.addEventListener("click", backdrop);
    document.addEventListener("keydown", keys);
    cancel.onclick = () => finish(false);
    ok.onclick = () => finish(true);
    setTimeout(() => ok.focus(), 0);
  });
}

async function deleteProject(bookId, title) {
  const confirmed = await showAppConfirm(
    "删除本地项目",
    "将永久删除《" + title + "》。\n项目目录、译文、术语表与报告都会删除，无法撤销。",
    "确定删除");
  if (!confirmed) return;
  try {
    await api("/api/projects/" + encodeURIComponent(bookId) + "?confirm=" + encodeURIComponent(bookId),
      { method: "DELETE" });
    if (S.bookId === bookId) {
      S.bookId = ""; S.unitId = "";
      $("workspace").hidden = true; $("empty").hidden = false;
      $("bookTitle").textContent = ""; $("bookMeta").textContent = "";
      syncWorkConn();
    }
    await loadProjects();
    out("termResult", "<span class='ok'>已删除项目《" + esc(title) + "》。</span>");
  } catch (e) {
    alert("删除失败：" + e.message);
  }
}

async function doImport(path) {
  try {
    const r = await post("/api/import", { path });
    await loadProjects();
    await selectBook(r.book_id);
    const q = r.pdf_quality || {};
    const detect = r.language_detection || {};
    S.langDetection = detect;
    renderLangNotice();
    let banner = "";
    if (q.blocked) {
      banner += "<div class='warn'><b>已停止翻译：</b>" + esc(q.reason || "文字型 PDF 质量检查未通过。") +
        "</div>";
    }
    if (detect.suggested && detect.suggested !== "en" && (detect.confidence || 0) >= 0.5) {
      banner += "<div>检测到本书可能以<b>" + esc(LANG_LABEL[detect.suggested] || detect.suggested) +
        "</b>写成（置信度 " + Math.round((detect.confidence || 0) * 100) +
        "%）。当前源语言仍是英语；请在「准备」里手动切换，程序不会擅自改写你的选择。</div>";
    }
    if (r.output_policy) banner += "<div>" + esc(r.output_policy) + "</div>";
    const nb = $("importNotice");
    if (nb) { nb.hidden = !banner; nb.innerHTML = banner; }
    out("trialOut", "<span class='ok'>导入成功：" + esc(r.title) + "（" + esc(r.format_label || "EPUB") +
      "），共 " + r.units + " 个单元，" +
      r.resolved_note_links + "/" + r.note_links + " 条注释引用已关联，" + (r.images || 0) + " 张图片。" +
      (r.output_extension ? " 主导出格式为 " + esc(r.output_extension) + "。" : "") +
      (r.reused_project ? "已复用既有项目与译文。" : "") + "</span>");
    switchTab("settings");
  } catch (e) { out("trialOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function selectBook(id) {
  if (S.bookId === id && $("workspace") && !$("workspace").hidden) return;
  if (S.lastDetectionBook && S.lastDetectionBook !== id) S.langDetection = null;
  S.lastDetectionBook = id;
  saveReadPosition();
  S.bookId = id; S.offset = 0; S.unitId = "";
  const infoInput = $("translatorInfo");
  if (infoInput) {
    try { infoInput.value = localStorage.getItem("et.translatorInfo." + id) || ""; }
    catch (e) { infoInput.value = ""; }
  }
  S.savedReadPosition = loadReadPosition(id);
  S.source = { offset: 0, limit: (S.source && S.source.limit) || 60, docId: "" };
  S.sourceData = null;
  $("empty").hidden = true; $("workspace").hidden = false;
  requestAnimationFrame(() => { movePrepSlider(); moveTermsSlider(); });
  syncWorkConn();
  const [book, cfg] = await Promise.all([
    api("/api/books/" + encodeURIComponent(id)),
    api("/api/books/" + encodeURIComponent(id) + "/settings")
  ]);
  $("bookTitle").textContent = book.title;
  S.translatedTitle = book.translated_title || "";
  S.quickExportReady = false;
  if ($("readExportFooter")) $("readExportFooter").hidden = true;
  $("bookMeta").textContent = " · " + esc(book.format_label || "EPUB") + " · " + book.total_units +
    " 段 · " + book.resolved_note_links + "/" + book.note_links + " 注释已关联" +
    (book.input_format && book.input_format !== book.format
      ? " · 输入 " + esc(book.input_format.toUpperCase()) : "");
  applyFormatUI(book);
  S.sourceLanguage = book.source_language || "en";
  S.inputFormat = book.input_format || book.format || "epub";
  S.pdfQuality = book.pdf_quality || {};
  S.derived = book.derived || { items: [] };
  S.total = book.total_units;
  S.liveSeen = {}; S.liveTick = 0;
  S.previewFirstOffset = 0; S.previewNextOffset = 0; S.previewChapterDoc = "";
  S.searchHighlight = null;
  S.names = { items: [], total: 0, locked: 0, suggested: 0, keep_original: 0 };
  S.residues = []; S.residueCursor = -1; S.residuesFor = "";
  renderNames();
  applyResidueMarks();
  setReadSpeedReport(false);
  if (S.readProgressTimer) { clearTimeout(S.readProgressTimer); S.readProgressTimer = null; }
  if ($("readProgress")) $("readProgress").hidden = true;
  $("btnCancel").hidden = true;
  $("btnCancelAll").hidden = true;
  fillSettings(cfg.settings);
  renderPdfQuality();
  // Only the units are on the critical path. Panels that are not visible load
  // when their tab opens; kicking off ten requests here made the *next* project
  // click queue behind them in the browser's six-connection limit.
  // The prep screen does not show any text, so opening a project only needs
  // metadata: the read tab calls loadUnits() itself. Loading 60 units eagerly
  // here cost ~1s on Android for no visible benefit.
  S.unitsLoaded = false;
  if ($("units")) $("units").innerHTML = "";
  if (S.view === "read") await loadUnits();
  // Update the existing card highlight locally instead of issuing another
  // project-list request that would occupy a connection during rapid clicks.
  document.querySelectorAll("#projects .proj").forEach((el) =>
    el.classList.toggle("active", el.dataset.id === id));
  if (S.view === "work" && !$("tab-images").hidden) loadImages(false).catch(() => {});
  if (S.view === "work" && !$("tab-source").hidden) loadSource().catch(() => {});
}

const EXPORT_FORMAT_FALLBACK = [
  { key: "epub", label: "EPUB" }, { key: "mobi", label: "MOBI" },
  { key: "azw3", label: "AZW3" }, { key: "pdf", label: "PDF" },
  { key: "docx", label: "Word 文档" }, { key: "txt", label: "纯文本" },
  { key: "html", label: "HTML" }, { key: "md", label: "Markdown" },
];

function renderExportFormats() {
  const select = $("exportFormat");
  const note = $("exportFormatNote");
  if (!select) return;
  const previous = select.value || "";
  const native = S.format || "epub";
  if (isMobileLayout()) {
    select.innerHTML = "";
    select.add(new Option("与源文件相同（" + (S.formatLabel || native.toUpperCase()) + "）", ""));
    if (note) {
      note.textContent = "手机端只保留与源文件相同的导出格式；Calibre 转换仅在桌面端提供。";
      note.style.color = "";
    }
    return;
  }
  const installed = !!(S.calibre && S.calibre.status && S.calibre.status.installed);
  const listed = (S.calibre && S.calibre.status && S.calibre.status.targets) || EXPORT_FORMAT_FALLBACK;
  select.innerHTML = "";
  const same = new Option("与源文件相同（" + (S.formatLabel || native.toUpperCase()) + "）", "");
  select.add(same);
  listed.forEach((item) => {
    const key = String(item.key || "");
    if (!key || key === native) return;
    const opt = new Option(String(item.label || key.toUpperCase()) + (installed ? "" : "（需 Calibre）"), key);
    opt.disabled = !installed;
    select.add(opt);
  });
  const wanted = Array.from(select.options).find((o) => o.value === previous && !o.disabled);
  select.value = wanted ? previous : "";
  if (note) {
    note.textContent = installed
      ? "默认导出源文件。选择其他格式时调用本机 Calibre 生成额外文件，原格式主文件仍会保留。"
      : "未检测到 Calibre：暂时只能导出源文件格式；安装 Calibre 后可导出其他格式。";
    note.style.color = installed ? "" : "var(--warn)";
  }
}

function applyFormatUI(book) {
  S.format = book.format || "epub";
  S.formatLabel = book.format_label || "EPUB";
  S.exportExt = book.export_extension || ".epub";
  S.supportsImages = book.supports_images !== false;
  $("exportName").placeholder = "输出文件名（可留空，自动加 " + S.exportExt + "）";
  $("downloadLink").textContent = "下载 " + S.formatLabel;
  if ($("exportFormat")) $("exportFormat").value = "";
  renderExportFormats();
  ["exportAppendixRow", "includeAppendix"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    const row = el.tagName === "LABEL" ? el : el.closest("label");
    (row || el).hidden = !S.supportsImages;
  });
}

function fillSettings(cfg) {
  S.settingsDefaults = { ...(cfg || {}) };
  fillLangSelect("sourceLanguage", "sourceLanguageCustom", cfg.source_language || "en");
  fillLangSelect("targetLanguage", "targetLanguageCustom", cfg.target_language || "zh-Hans");
  const tgtLang = resolveSelectedLang("targetLanguage", "targetLanguageCustom") || "zh-Hans";
  $("scriptConvertMode").value = SCRIPT_CONVERT_MODES.indexOf(String(cfg.script_convert_mode || "")) >= 0
    ? cfg.script_convert_mode : "auto";
  $("preserveSourceTerms").checked = cfg.preserve_source_terms == null
    ? (tgtLang === "zh-Hans") : !!cfg.preserve_source_terms;
  updateLanguagePairUI(false);
  $("pdfQualityBlock").checked = cfg.pdf_quality_block !== false;
  $("pdfRepairBreaks").checked = cfg.pdf_repair_breaks !== false;
  $("pdfThreshold").value = cfg.pdf_gibberish_threshold == null ? 0.28 : cfg.pdf_gibberish_threshold;
  $("namesLookup").checked = cfg.names_lookup !== false;
  $("namesWebFallback").checked = cfg.names_web_fallback !== false;
  $("namesTimeout").value = cfg.names_timeout == null ? 2 : cfg.names_timeout;
  $("contextMode").value = cfg.context_mode || "steady";
  $("notifyCompletion").checked = cfg.notify_completion !== false;
  S.notifyEnabled = cfg.notify_completion !== false;
  $("lexiconLookup").checked = cfg.lexicon_lookup !== false;
  S.lexiconEnabled = cfg.lexicon_lookup !== false;
  $("concurrency").value = cfg.concurrency == null ? 4 : cfg.concurrency;
  $("checkpointUnits").value = cfg.checkpoint_units == null ? 8 : cfg.checkpoint_units;
  $("packShortUnits").checked = cfg.pack_short_units !== false;
  $("packShortChars").value = cfg.pack_short_chars == null ? 80 : cfg.pack_short_chars;
  $("reusePreparation").checked = cfg.reuse_preparation !== false;
  $("emotionTone").checked = cfg.emotion_tone !== false;
  $("foreignPolicy").value = cfg.foreign_language_policy || "keep_annotate";
  $("chineseVariant").value = cfg.chinese_variant || "none";
  $("includeAppendix").checked = cfg.include_image_appendix !== false;
  $("crossTemplateRecall").checked = cfg.cross_template_recall !== false;
  $("exportAppendix").checked = cfg.include_image_appendix !== false;
  const policy = cfg.image_policy || "keep_images";
  document.querySelectorAll('input[name="imagePolicy"]').forEach((r) => { r.checked = r.value === policy; });
  S.imageConfirmed = !!cfg.image_confirmed;
  S.imageTouched = false;
  fillModelDatalists();
}

function readSettings(forceConfirm) {
  const base = S.settingsDefaults || {};
  const glossary = $("draftGlossary").value.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
    const [left, right] = line.split("=>").map((x) => (x || "").trim());
    const [target, forbidden] = (right || "").split("|").map((x) => x.trim());
    return { source: left || "", target: target || "", status: "locked", forbidden: forbidden ? forbidden.split(/[,，]/).map((x) => x.trim()).filter(Boolean) : [] };
  }).filter((e) => e.source && e.target);
  const src = resolveSelectedLang("sourceLanguage", "sourceLanguageCustom") || "en";
  const tgt = resolveSelectedLang("targetLanguage", "targetLanguageCustom") || "zh-Hans";
  return {
    source_language: src,
    target_language: tgt,
    script_convert_mode: ($("scriptConvertMode") && $("scriptConvertMode").value) || "auto",
    preserve_source_terms: isChineseScriptPair(src, tgt)
      ? !!($("preserveSourceTerms") && $("preserveSourceTerms").checked) : null,
    pdf_quality_block: $("pdfQualityBlock").checked,
    pdf_repair_breaks: $("pdfRepairBreaks").checked,
    pdf_gibberish_threshold: $("pdfThreshold").value === "" ? 0.28 : Number($("pdfThreshold").value),
    calibre_auto_convert: false,
    calibre_target: "none",
    calibre_open_after: false,
    names_lookup: $("namesLookup").checked,
    names_web_fallback: $("namesWebFallback").checked,
    names_timeout: $("namesTimeout").value === "" ? 2.0 : Number($("namesTimeout").value),
    context_mode: $("contextMode").value || "steady",
    notify_completion: $("notifyCompletion").checked,
    lexicon_lookup: $("lexiconLookup").checked,
    concurrency: $("concurrency").value === "" ? 3 : Math.max(1, Math.min(8, Math.round(Number($("concurrency").value) || 3))),
    checkpoint_units: $("checkpointUnits").value === "" ? 8 : Math.max(1, Math.min(64, Math.round(Number($("checkpointUnits").value) || 8))),
    pack_short_units: $("packShortUnits").checked,
    pack_short_chars: $("packShortChars").value === "" ? 80 : Math.max(20, Math.min(300, Math.round(Number($("packShortChars").value) || 80))),
    reuse_preparation: $("reusePreparation").checked,
    style: $("draftStyle").value || base.style || "literal",
    syntax_mode: $("draftSyntax").value || base.syntax_mode || "chinese",
    rhetoric: $("draftRhetoric").value || base.rhetoric || "aware",
    emotion_tone: $("emotionTone").checked,
    foreign_language_policy: $("foreignPolicy").value || "keep_annotate",
    chinese_variant: $("chineseVariant").value || "none",
    glossary,
    annotation_per_paragraph: $("draftAnnot").checked,
    annotation_scope: "hard_terms",
    annotate_person_names: $("draftNames").checked,
    cross_template_recall: $("crossTemplateRecall").checked,
    image_policy: document.querySelector('input[name="imagePolicy"]:checked').value,
    image_confirmed: !!(S.imageConfirmed || S.imageTouched || forceConfirm),
    include_image_appendix: $("includeAppendix").checked,
    custom_instructions: $("draftCustom").value,
    model: "",
    vision_model: "",
    points_per_chapter: (S.params && S.params.points_per_chapter) || 5,
    key_sentence_ratio: (S.params && S.params.key_sentence_ratio) || 0.05,
    recall_sensitivity: $("draftRecall").value || base.recall_sensitivity || "medium"
  };
}

async function saveSettings(forceConfirm, quiet) {
  if (!S.bookId) return;
  if (quiet) saveState("保存中…");
    const payload = readSettings(forceConfirm);
    S.notifyEnabled = payload.notify_completion !== false;
    S.lexiconEnabled = payload.lexicon_lookup !== false;
    // Only the explicit save button writes a history record; debounced autosave
  // must never freeze a half-typed requirement into the reusable library.
  const url = "/api/books/" + encodeURIComponent(S.bookId) + "/settings" +
    (forceConfirm && !quiet ? "?record=1" : "");
  try {
    if (!quiet) await saveDraft(true);
    await post(url, payload);
    S.sourceLanguage = payload.source_language || "en";
    renderLangNotice();
    if (payload.image_confirmed) {
      S.imageConfirmed = true;
        }
    if (quiet) { saveState("已自动保存"); return; }
    msg("本次要求已确认并保存"); saveState("已保存");
  } catch (e) {
    if (quiet) { saveState("自动保存失败，请点按钮重试", true); return; }
    msg(e.message, true); saveState("保存失败", true);
  }
}

/* ---------------- trial / translation / cancel / stats ---------------- */

function notifyThrottled(kind, title, body, cooldownMs) {
  const key = "et.warnNotify." + kind;
  const now = Date.now();
  try {
    const last = Number(localStorage.getItem(key) || 0);
    if (now - last < (cooldownMs || 600000)) return;
    localStorage.setItem(key, String(now));
  } catch (e) { /* private mode: still notify once this page */ }
  try {
    if (window.AndroidBackground && AndroidBackground.notifyWarning) {
      AndroidBackground.notifyWarning(kind, title, body);
      return;
    }
  } catch (e) { /* fall through to web notification */ }
  if (typeof notifyCompletion === "function") {
    notifyCompletion("warning:" + kind + ":" + now, title, body, true, true);
  }
}

function renderTokenWarning(task) {
  let box = document.getElementById("tokenWarningBox");
  if (!box) {
    box = document.createElement("div");
    box.id = "tokenWarningBox";
    box.className = "notice warnbox";
    box.hidden = true;
    const anchor = document.getElementById("noticeBox");
    if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(box, anchor.nextSibling);
    else document.body.appendChild(box);
  }
  const warning = task && task.token_warning;
  if (!warning) { box.hidden = true; return; }
  const message = warning.message ||
    ("本次 Token 消耗偏高：" + (warning.tokens_total || 0) + " tokens（每段约 " +
     (warning.tokens_per_unit || 0) + "）。");
  box.innerHTML = "<b>Token 消耗预警：</b>" + esc(message);
  box.hidden = false;
  notifyThrottled("token", "Token 消耗过高", message, 15 * 60 * 1000);
}

function renderNotice(note, elId) {
  const el = $(elId);
  if (!note) { el.hidden = true; el.innerHTML = ""; return; }
  const label = note.kind === "quota" ? "额度提示" :
                note.kind === "rate_limit" ? "限流提示" :
                note.kind === "server" ? "服务端提示" : "临时提示";
  el.hidden = false;
  el.innerHTML = "<b>" + esc(label) + "</b> " + esc(note.message || "");
}

function renderStats(elId, t) {
  const u = t.usage || {};
  if (!u.tokens_total && !u.elapsed_sec) { out(elId, ""); return; }
  const cum = u.cumulative || {};
  const rows = [
    ["进度", (t.done || 0) + " / " + (t.total || 0) + " 段"],
    ["本次 token", fmtNum(u.tokens_in) + " 输入 + " + fmtNum(u.tokens_out) + " 输出 = <b>" + fmtNum(u.tokens_total) + "</b>"],
    ["本次费用", "$" + (u.cost_usd || 0)],
    ["全书累计 token", fmtNum(cum.tokens_total || 0)],
    ["已耗时", u.elapsed_text || "—"],
    ["预计剩余", u.eta_text || "—"],
    ["单段平均", (u.avg_sec_per_unit || 0) + " 秒"]
  ];
  out(elId, "<div class='statgrid'>" + rows.map((r) =>
    "<div><span>" + esc(r[0]) + "</span><b>" + r[1] + "</b></div>").join("") + "</div>");
}

/* ---------------- completion notices ---------------- */

function notifyCompletion(key, title, body, bad, force) {
  if ((!S.notifyEnabled && !force) || !key || S.notified[key]) return;
  S.notified[key] = true;
  let host = document.getElementById("completionToast");
  if (!host) {
    host = document.createElement("div");
    host.id = "completionToast";
    host.className = "notice";
    host.style.cssText = "position:fixed;right:18px;bottom:18px;z-index:9999;max-width:360px;box-shadow:0 4px 18px rgba(0,0,0,.18)";
    document.body.appendChild(host);
  }
  host.className = "notice " + (bad ? "warnbox" : "okbox");
  host.innerHTML = "<b>" + esc(title) + "</b><div>" + esc(body || "") + "</div>";
  host.hidden = false;
  clearTimeout(host._hideTimer);
  host._hideTimer = setTimeout(() => { host.hidden = true; }, 9000);
  try {
    if ("Notification" in window && Notification.permission === "granted") {
      new Notification(title, { body: body || "" });
    }
  } catch (e) { /* in-page banner is always enough */ }
}

function taskNoticeKey(kind, t) {
  return kind + ":" + (S.bookId || "") + ":" + (t.finished_at || "") +
    ":" + (t.state || "") + ":" + (t.done || 0);
}

async function askNotifyPermission() {
  if (!("Notification" in window)) { msg("此浏览器不支持系统通知；页面内提示仍会显示。", true); return; }
  const result = await Notification.requestPermission();
  msg(result === "granted" ? "已允许系统通知；完成时会额外弹出浏览器提示。"
                           : "未授权系统通知；完成提示仍会显示在页面上。", result !== "granted");
}

/* ---------------- scoped trial, live progress, speed diagnostics ---------------- */

function trialScopeLabel() {
  const el = $("trialDoc");
  if (!el || !el.value) return "全书（从待译起点）";
  const opt = el.options[el.selectedIndex];
  return opt ? opt.textContent : el.value;
}

async function loadChapters(silent, reset) {
  const el = $("trialDoc");
  if (!el) return;
  if (!S.bookId) {
    el.innerHTML = "<option value=''>全书（从待译起点）</option>";
    delete el.dataset.book;
    $("trialScope").textContent = "";
    return;
  }
  const sameBook = el.dataset.book === S.bookId;
  const stored = localStorage.getItem("et.field.trialDoc." + S.bookId);
  const keep = (sameBook && !reset) ? el.value : (stored || null);
  try {
    const r = await api("/api/books/" + encodeURIComponent(S.bookId) + "/chapters");
    S.chapters = r.chapters || [];
    let html = "<option value=''>全书（从待译起点，共 " + (r.total_pending || 0) + " 段待译）</option>";
    html += S.chapters.map((c, i) =>
      "<option value='" + esc(c.doc_id) + "'>第 " + (i + 1) + " 章 · " + esc(c.title) +
      "（待译 " + c.pending + " / 共 " + c.units + "）</option>").join("");
    el.innerHTML = html;
    el.dataset.book = S.bookId;
    const valid = keep && S.chapters.some((c) => c.doc_id === keep);
    el.value = valid ? keep : (r.current_doc_id || "");
    S.currentDocId = el.value;
    const chosen = S.chapters.find((c) => c.doc_id === el.value);
    $("trialScope").textContent = "试译范围：" + trialScopeLabel() +
      (chosen ? "，本章还有 " + chosen.pending + " 段待译" : "，全书还有 " + (r.total_pending || 0) + " 段待译") +
      "；只取未翻译的单元，不会从头重译。";
    if (!silent) $("trialScope").textContent += "（已刷新）";
    renderPreviewChapterOptions();
  } catch (e) {
    if (!silent) $("trialScope").textContent = "章节列表读取失败：" + e.message;
  }
}

let _pollTrialInflight = false;
async function pollTrial() {
  if (!S.bookId || _pollTrialInflight) return;
  _pollTrialInflight = true;
  let t;
  try {
    try { t = await api("/api/books/" + encodeURIComponent(S.bookId) + "/trial/task"); }
    catch (e) { return; }
  S.lastTrial = t;
  renderStatusBar();
  S.speedTick = (S.speedTick || 0) + 1;
  if (S.speedTick % 4 === 0) loadSpeed(true);
  const label = t.trial_running ? "试译中" : (STATE_LABEL[t.state] || t.state || "待命");
  $("progress").textContent = "[" + label + "] " + (t.done || 0) + "/" + (t.total || 0) +
    " 段 · " + (t.message || "") + (t.elapsed_sec ? " · 已耗时 " + t.elapsed_sec + " 秒" : "");
  renderNotice(t.notice, "noticeBox");
  renderTokenWarning(t);
  if (t.elapsed_sec) {
    renderStats("runStats", { done: t.done, total: t.total, usage: {
      elapsed_sec: t.elapsed_sec, elapsed_text: "约 " + Math.round(t.elapsed_sec) + " 秒",
      tokens_total: 0 } });
  }
  if (!t.trial_running && S.trialTimer) { clearInterval(S.trialTimer); S.trialTimer = null; }
  if (!t.trial_running && TERMINAL.includes(t.state)) {
    const bad = ["failed", "quota_stopped", "rate_limited"].includes(t.state);
    notifyCompletion(taskNoticeKey("trial", t), "试译" + (STATE_LABEL[t.state] || t.state),
      (t.message || "") + " · " + (t.done || 0) + "/" + (t.total || 0) + " 段" +
        (t.token_warning ? " · ⚠ " + t.token_warning.message : ""), bad);
  }
  } finally {
    _pollTrialInflight = false;
  }
}

async function trial() {
  if (!S.bookId || S.trialRunning) return;
  const docId = $("trialDoc").value || "";
  const limit = Number($("trialLimit").value) || 3;
  S.trialRunning = true;
  $("btnTrial").disabled = true;
  out("trialOut", "试译中…（范围：" + esc(trialScopeLabel()) + "）");
  $("progress").textContent = "[试译] 准备中…";
  if (S.trialTimer) clearInterval(S.trialTimer);
  S.trialTimer = setInterval(pollTrial, 800);
  try {
    const r = await post("/api/books/" + encodeURIComponent(S.bookId) + "/trial",
      { limit: limit, doc_id: docId });
    out("trialOut", (r.notice ? "<div class='warn'>" + esc(r.notice.message) + "</div>" : "") +
      "<div class='hint'>范围：" + esc(r.scope === "chapter" ? trialScopeLabel() : "全书（从待译起点）") +
      " · 本次 " + (r.selected || 0) + " 段 · 范围内仍待译 " + (r.total_pending || 0) + " 段</div>" +
      r.samples.map((s) => "<div class='card'><b>第 " + s.index + " 段</b> " +
        (s.status === "ok" ? "" : "<span class='warn'>" + esc(s.error || s.status) + "</span>") +
        "<div class='src'>" + esc(s.source || "") + "</div><div class='zh'>" + esc(s.translation || "") + "</div></div>").join(""));
    if (r.speed) renderSpeed(r.speed);
  } catch (e) {
    out("trialOut", "<span class='warn'>" + esc(e.message) + "</span>");
  } finally {
    S.trialRunning = false;
    $("btnTrial").disabled = false;
    if (S.trialTimer) { clearInterval(S.trialTimer); S.trialTimer = null; }
    await Promise.all([loadUnits(), loadTerms(true), loadChapters(true),
                       loadNames(true), loadSpeed(true)]);
    try { await pollTrial(); } catch (e) { /* best effort */ }
  }
}

async function loadSpeed(silent) {
  if (!S.bookId || S.speedLoading) return;
  S.speedLoading = true;
  try {
    const r = await api("/api/books/" + encodeURIComponent(S.bookId) + "/speed");
    renderSpeed(r.diagnostics || null, !!r.live);
  } catch (e) {
    if (!silent) {
      out("speedOut", "<span class='warn'>" + esc(e.message) + "</span>");
      out("readSpeedReportOut", "<span class='warn'>" + esc(e.message) + "</span>");
    }
  } finally { S.speedLoading = false; }
}

function renderSpeed(d, live) {
  S.speed = d || null;
  const tag = $("speedTag");
  if (!d || !d.bottleneck) {
    out("speedOut", "<p class='hint'>尚无速度诊断。先试译或整书翻译，报告会在这里说明耗时去向。</p>");
    out("readSpeedReportOut", "<p class='hint'>尚无速度诊断。先试译或整书翻译，报告会在这里说明耗时去向。</p>");
    if (tag) tag.textContent = "";
    return;
  }
  if (tag) tag.textContent = live ? "· 实时快照（任务仍在运行）" : "· 上次运行";
  const bars = (d.breakdown || []).map((b) => {
    const pct = Math.max(0, Math.min(100, Math.round((b.ratio || 0) * 100)));
    return "<div class='card' style='padding:8px 10px;margin:6px 0'><div style='display:flex;justify-content:space-between'>" +
      "<span>" + esc(b.label) + "（" + (b.count || 0) + " 次）</span><b>" + (b.sec || 0) + " 秒 · " + pct + "%</b></div>" +
      "<div style='height:6px;background:var(--bg);border-radius:4px;margin-top:6px'>" +
      "<div style='height:6px;width:" + pct + "%;background:var(--accent);border-radius:4px'></div></div></div>";
  }).join("");
  const stats = [
    ["主要瓶颈", d.bottleneck],
    ["总耗时 / 单元数", (d.elapsed_sec || 0) + " 秒 / " + (d.units || 0) + " 段"],
    ["模型请求", (d.requests || 0) + " 次，平均 " + (d.avg_sec_per_request || 0) + " 秒，最慢 " + (d.slowest_request_sec || 0) + " 秒"],
    ["单段平均 / p95", (d.avg_sec_per_unit || 0) + " / " + (d.p95_sec_per_unit || 0) + " 秒"],
    ["重试 / 退避等待", (d.retries || 0) + " 次 / " + (d.retry_wait_sec || 0) + " 秒"],
    ["429 限流 / 超时 / 网络异常", (d.http_429 || 0) + " / " + (d.timeouts || 0) + " / " + (d.network_errors || 0)],
    ["并发数（本轮 / 设定）", (d.concurrency || 1) + " / " + (d.concurrency_configured || d.concurrency || 1) +
      ((d.concurrency_drops || 0) ? "（自动降档 " + d.concurrency_drops + " 次）" : "")],
    ["短段打包", (d.packed_units || 0) + " 段共享请求，省下 " + (d.pack_saved_requests || 0) + " 次" +
      ((d.pack_fallbacks || 0) ? "，安全回退 " + d.pack_fallbacks + " 组" : "") + ((d.fallback_model_hits || 0) ? "，模型降级重译 " + d.fallback_model_hits + " 段" : "") + ((d.policy_blocked_count || 0) ? "，策略隔离 " + d.policy_blocked_count + " 段" : "")],
    ["上下文 / 落盘间隔", (d.context_mode || "steady") + " / 每 " + (d.checkpoint_units || 8) + " 段"],
    ["提示词与大纲缓存", "系统提示词复用 " + (d.system_prompt_cache_hits || 0) + " 次，大纲免读盘 " +
      (d.outline_loads_saved || 0) + " 次"],
    ["书级准备", Object.keys(d.preparation || {}).filter((k) => d.preparation[k]).length
      ? Object.keys(d.preparation).filter((k) => d.preparation[k]).map((k) =>
          ({ cached_outline: "大纲", cached_terms: "术语表", cached_names: "人名" }[k] || k)).join("／") + " 已复用"
      : "本次重新生成"]
  ];
  const networkText = [d.bottleneck || ""].concat(d.reasons || [], d.suggestions || []).join(" ");
  const networkTrouble = (d.http_429 || 0) > 0 || (d.timeouts || 0) > 0 ||
    (d.network_errors || 0) > 0 || /限流|网络|超时|HTTP\s*429/i.test(networkText);
  let html = "<div class='notice okbox'><b>主要瓶颈：" + esc(d.bottleneck) + "</b> " +
    "下面按耗时占比列出原因，均来自本次实际计时，不是估算。</div>";
  if (networkTrouble) {
    html += "<div class='notice warnbox'><b>网络提示：</b>" +
      "网络不稳可能会导致多次重试并消耗大量token。</div>";
    html += "<div class='notice warnbox'><b>代理提示：</b>" +
      "如果用的是国内模型，建议停止代理本软件。</div>";
    notifyThrottled("network", "网络不稳定",
      "网络不稳可能会导致多次重试并消耗大量token。", 10 * 60 * 1000);
  }
  html += "<div class='statgrid'>" + stats.map((x) =>
    "<div><span>" + esc(x[0]) + "</span><b>" + esc(x[1]) + "</b></div>").join("") + "</div>";
  html += "<h3 style='font-size:14px;font-weight:500;margin:14px 0 4px'>耗时分解</h3>" + bars;
  if ((d.reasons || []).length) {
    html += "<h3 style='font-size:14px;font-weight:500;margin:14px 0 4px'>原因</h3><ul style='margin:0;padding-left:20px'>" +
      d.reasons.map((x) => "<li>" + esc(x) + "</li>").join("") + "</ul>";
  }
  if ((d.suggestions || []).length) {
    html += "<h3 style='font-size:14px;font-weight:500;margin:14px 0 4px'>可以怎么改</h3><ul style='margin:0;padding-left:20px'>" +
      d.suggestions.map((x) => "<li>" + esc(x) + "</li>").join("") + "</ul>";
  }
  if ((d.slowest_units || []).length) {
    html += "<h3 style='font-size:14px;font-weight:500;margin:14px 0 4px'>最慢的单元</h3><div class='hint'>" +
      d.slowest_units.map((u) => esc(u.unit_id) + " " + u.sec + " 秒（原文 " + (u.chars || 0) + " 字符）").join(" · ") + "</div>";
  }
  html += "<p class='hint' style='margin-top:10px'>" + esc(d.generated_at || "") + " 生成。人名与大纲／术语表都有缓存，重复运行不会重复计时。</p>";
  out("speedOut", html);
  out("readSpeedReportOut", html);
}

function setReadSpeedReport(open) {
  const wrap = $("readSpeedReport"), btn = $("btnReadSpeedReport"), panel = $("readSpeedReportPanel");
  if (!wrap || !btn || !panel) return;
  wrap.classList.toggle("open", !!open);
  btn.setAttribute("aria-expanded", open ? "true" : "false");
  panel.setAttribute("aria-hidden", open ? "false" : "true");
}

function toggleReadSpeedReport() {
  const wrap = $("readSpeedReport");
  if (!wrap) return;
  setReadSpeedReport(!wrap.classList.contains("open"));
  if (wrap.classList.contains("open")) loadSpeed(true);
}

function updateReadProgress(t, forceShow) {
  const wrap = $("readProgress");
  if (!wrap) return;
  if (!t) { wrap.hidden = true; return; }
  const taskTotal = Number(t.total) || 0;
  const taskDone = Number(t.done) || 0;
  const total = Number(t.overall_total != null ? t.overall_total : taskTotal) || 0;
  const done = Number(t.overall_done != null ? t.overall_done : taskDone) || 0;
  let pct = total ? Math.max(0, Math.min(100, Math.round(done * 100 / total))) : 0;
  const terminal = TERMINAL.includes(t.state);
  const finished = t.state === "done" || t.state === "done_with_errors";
  const interrupted = !!t.interrupted;
  const stage = t.stage || (t.state === "running" ? "翻译" : "准备");
  const message = t.message || (finished ? "已完成" : "正在准备…");
  const model = t.model || S.llmModel || "";
  const provider = t.provider_label || S.llmProviderLabel || "";
  const modelRole = t.model_role || "model";
  wrap.hidden = false;
  $("readProgressText").textContent = interrupted
    ? "上次翻译已中断"
    : (finished ? "翻译完成"
      : (terminal ? (STATE_LABEL[t.state] || t.state || "已停止")
        : (stage + " · " + done + "/" + (total || "?"))));
  $("readProgressPct").textContent = finished ? "100%" : pct + "%";
  $("readProgressBar").style.width = (finished ? 100 : pct) + "%";
  $("readActivity").textContent = interrupted
    ? ("上次已完成 " + done + "/" + (total || "?") + " 段，可继续未完成部分")
    : (stage + "：" + message + (t.current_unit ? " · " + t.current_unit : "") +
       (total && done !== taskDone ? " · 全书 " + done + "/" + total : ""));
  $("readActivityModel").textContent = modelRole === "web"
    ? "联网查询 · 不调用翻译模型"
    : ("联网模型 · " + (provider ? provider + " / " : "") + (model || "—"));
  const totalChars = Number(t.characters) || 0;
  const doneChars = Number(t.characters_done) || 0;
  $("readProgressHint").textContent = total
    ? (done + " / " + total + " 段" +
       (totalChars ? " · 已译 " + fmtCharCount(doneChars) + " / " + fmtCharCount(totalChars) : ""))
    : (message || "");
  const paused = t.state === "cancelled" && !t.hard_cancelled;
  const speedVisible = (t.state === "running" && !interrupted) || paused;
  $("readSpeedLevel").hidden = !speedVisible;
  if (speedVisible) setSpeedLevelUI(t.speed_level || S.speedLevel || "precise");

  const usage = t.usage || {};
  const cumulative = usage.cumulative || {};
  const cumulativeTokens = Number(cumulative.tokens_total != null
    ? cumulative.tokens_total
    : (usage.tokens_total != null ? usage.tokens_total
      : ((Number(usage.tokens_in) || 0) + (Number(usage.tokens_out) || 0)))) || 0;
  if (interrupted) {
    $("readProgressEta").textContent = cumulativeTokens
      ? "累计已用 " + fmtTokens(cumulativeTokens) + " tok" : "";
  } else if (t.state === "running") {
    $("readProgressEta").textContent = "预计剩余 " +
      (usage.eta_text || "计算中") + " · 累计已用 " + fmtTokens(cumulativeTokens) + " tok";
  } else {
    $("readProgressEta").textContent = cumulativeTokens
      ? "累计已用 " + fmtTokens(cumulativeTokens) + " tok" : "";
  }
  if (S.readProgressTimer) { clearTimeout(S.readProgressTimer); S.readProgressTimer = null; }
  if (terminal && !forceShow && !interrupted && !paused) {
    S.readProgressTimer = setTimeout(() => {
      const el = $("readProgress");
      if (el) el.hidden = true;
      S.readProgressTimer = null;
    }, finished ? 1200 : 1800);
  }
}

function selectedProjectProgress() {
  const row = (S.projects || []).find((p) => p.book_id === S.bookId);
  if (!row) return null;
  return { done: Number(row.translated) || 0, total: Number(row.units) || 0 };
}

async function refreshReadResumeState() {
  const bookId = S.bookId;
  if (!bookId) {
    if ($("readResumeRow")) $("readResumeRow").hidden = true;
    return;
  }
  let task = {};
  try { task = await api("/api/books/" + encodeURIComponent(bookId) + "/task"); }
  catch (e) { task = {}; }
  if (S.bookId !== bookId) return;  // selection changed while awaiting
  // ``running`` is the backend's in-memory worker flag. After a force-close
  // the task file may still say "running", but this flag is false: treat it as
  // interrupted and offer resume instead of polling a dead worker forever.
  const running = task.state === "running" && task.running !== false;
  if (running) {
    $("readResumeRow").hidden = true;
    if (task.kind !== "trial" && !S.taskRunning && !S.cancelling) {
      S.taskRunning = true;
      S.lastTask = task;
      $("btnCancel").hidden = false; $("btnCancel").disabled = false; $("btnCancel").textContent = "暂停";
      $("btnCancelAll").hidden = false; $("btnCancelAll").disabled = false;
      updateReadProgress(task, true);
      renderStatusBar();
      if (S.timer) clearInterval(S.timer);
      S.timer = setInterval(pollTask, 1000);
    }
    return;
  }
  if (task.state === "cancelled" && !task.hard_cancelled) {
    S.taskRunning = false;
    S.paused = true;
    const p0 = selectedProjectProgress();
    if (p0 && p0.done > 0 && p0.done < p0.total) {
      $("readResumeMeta").textContent = "已暂停 · 已完成 " + p0.done + " / " + p0.total +
        " 段 · 从第 " + (p0.done + 1) + " 段继续";
      $("readResumeRow").hidden = false;
    } else {
      $("readResumeRow").hidden = true;
    }
    $("btnCancel").hidden = true;
    $("btnCancelAll").hidden = false;
    $("btnCancelAll").disabled = false;
    $("btnCancelAll").textContent = "取消翻译";
    updateReadProgress(task, true);
    renderStatusBar();
    return;
  }
  const p = selectedProjectProgress();
  if (!p || p.done <= 0 || p.done >= p.total) {
    $("readResumeRow").hidden = true;
    return;
  }
  const meta = "已完成 " + p.done + " / " + p.total + " 段 · 从第 " + (p.done + 1) + " 段继续";
  $("readResumeMeta").textContent = meta;
  $("readResumeRow").hidden = false;
  $("btnCancel").hidden = true;
  $("btnCancelAll").hidden = true;
  updateReadProgress({
    ...task,
    interrupted: true,
    state: task.state || "cancelled",
    stage: "翻译",
    model_role: "model",
    model: task.model || S.llmModel || "",
    provider_label: task.provider_label || S.llmProviderLabel || "",
    done: p.done,
    total: p.total,
    message: "上次翻译已中断",
  }, true);
}

const SPEED_HINTS = {
  precise: "完整复核，准确优先",
  balanced: "并发提高，复核减半",
  turbo: "并发 8，跳过复核，速度优先",
};

function setSpeedLevelUI(level) {
  const chosen = SPEED_HINTS[level] ? level : "precise";
  S.speedLevel = chosen;
  document.querySelectorAll("#readSpeedLevel [data-speed]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.speed === chosen);
  });
  const hint = $("readSpeedHint");
  if (hint) {
    hint.textContent = SPEED_HINTS[chosen];
    hint.style.color = "";
  }
}

async function changeSpeedLevel(level) {
  if (!S.bookId || S.speedLevelBusy || !SPEED_HINTS[level]) return;
  S.speedLevelBusy = true;
  const buttons = document.querySelectorAll("#readSpeedLevel [data-speed]");
  buttons.forEach((b) => { b.disabled = true; });
  const hint = $("readSpeedHint");
  try {
    const r = await post("/api/books/" + encodeURIComponent(S.bookId) + "/speed-level",
                         { level });
    setSpeedLevelUI(r.level || level);
    if (hint) hint.textContent = "已切换：" + (r.label || level) + " · " + SPEED_HINTS[level];
  } catch (e) {
    if (hint) { hint.textContent = e.message || "切换失败"; hint.style.color = "var(--warn)"; }
  } finally {
    S.speedLevelBusy = false;
    buttons.forEach((b) => { b.disabled = false; });
  }
}

function startError(message) {
  const el = $("startError");
  if (!el) return;
  el.hidden = !message;
  el.innerHTML = message ? esc(message) : "";
}

async function startTranslate(resume) {
  if (!S.bookId) return;
  if (!S.imageConfirmed && !S.imageTouched) {
    const checked = document.querySelector('input[name="imagePolicy"]:checked');
    const labels = {keep_images: "保持原状", keep_images_and_captions: "图片与图注保持原状",
                    translate_selected_images: "后续翻译指定图片"};
    const label = checked ? (labels[checked.value] || checked.value) : "保持原状";
    if (!window.confirm("图片处理方式尚未确认。\n\n当前选择：" + label +
                        "\n\n确认这种方式并开始整书翻译？")) {
      switchTab("settings");
      switchPrep("requirements");
      const panel = checked ? checked.closest(".panel") : null;
      if (panel) panel.scrollIntoView({ block: "center", behavior: "smooth" });
      startError("已取消：请先确认图片处理方式，再开始整书翻译。");
      return;
    }
    S.imageConfirmed = true;
  }
  const btn = $("btnTranslate");
  if (btn && btn.disabled) return;
  $("readResumeRow").hidden = true;
  startError("");
  if (btn) { btn.disabled = true; btn.textContent = "正在启动…"; }
  try {
    await saveDraft(true);
    await post("/api/books/" + encodeURIComponent(S.bookId) + "/settings", readSettings());
    await post("/api/books/" + encodeURIComponent(S.bookId) + "/translate", { resume });
    S.taskRunning = true; S.cancelling = false; S.paused = false; S.speedTick = 0;
    S.speedLevel = "precise";
    showQuickExport(false);
    if (S.trialTimer) { clearInterval(S.trialTimer); S.trialTimer = null; }
    switchTab("read");
    const projectProgress = selectedProjectProgress();
    updateReadProgress({state: "running", done: 0, total: 0,
                        overall_done: projectProgress ? projectProgress.done : 0,
                        overall_total: projectProgress ? projectProgress.total : 0});
    renderStatusBar();
    $("btnCancel").hidden = false; $("btnCancel").disabled = false; $("btnCancel").textContent = "暂停";
    $("btnCancelAll").hidden = false; $("btnCancelAll").disabled = false;
    renderNotice(null, "noticeBox");
    out("trialOut", "任务已启动");
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(pollTask, 1000);
    pollTask();
  } catch (e) {
    const message = "无法开始翻译：" + (e.message || "未知错误");
    startError(message);
    switchTab("settings");
    switchPrep(/图片处理/.test(message) ? "requirements" : "trial");
    out("trialOut", "<span class='warn'>" + esc(message) + "</span>");
    if (/图片处理/.test(message)) {
      const panel = document.querySelector('input[name="imagePolicy"]').closest(".panel");
      if (panel) {
        panel.classList.add("attention");
        panel.scrollIntoView({ block: "center", behavior: "smooth" });
        setTimeout(() => panel.classList.remove("attention"), 2200);
      }
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "开始整书翻译"; }
  }
}

async function cancelTranslate() {
  if (!S.bookId || !S.taskRunning) return;
  try {
    const r = await post("/api/books/" + encodeURIComponent(S.bookId) + "/cancel", {});
    S.cancelling = true;
    $("btnCancel").disabled = true; $("btnCancel").textContent = "正在暂停…";
    out("trialOut", "<span class='warn'>" + esc(r.note || "正在暂停…") + "</span>");
  } catch (e) { out("trialOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function cancelTranslateHard() {
  if (!S.bookId || (!S.taskRunning && !S.paused) || S.hardCancelling) return;
  const ok = await showAppConfirm(
    "取消翻译",
    "将彻底停止当前翻译，并删除本书全部已译段落、导出文件和报告。此操作不可撤销。",
    "彻底取消");
  if (!ok) return;
  S.hardCancelling = true;
  S.taskRunning = false;
  S.paused = false;
  S.cancelling = false;
  if (S.timer) { clearInterval(S.timer); S.timer = null; }
  $("btnCancel").hidden = true;
  $("btnCancelAll").disabled = true;
  renderStatusBar();
  out("trialOut", "<span class='warn'>正在停止任务并清理翻译产物…</span>");
  try {
    await post("/api/books/" + encodeURIComponent(S.bookId) + "/cancel-all", {});
    let finalState = "";
    for (let i = 0; i < 240; i++) {
      await new Promise((r) => setTimeout(r, 500));
      const st = await api("/api/books/" + encodeURIComponent(S.bookId) + "/cancel-all/status");
      if (st.cleaning) continue;
      finalState = st.state || "";
      break;
    }
    S.hardCancelling = false;
    $("btnCancelAll").hidden = true;
    $("btnCancel").hidden = true;
    showQuickExport(false);
    if (finalState === "done") {
      out("trialOut", "<span class='ok'>已彻底取消翻译；本书译文、导出文件与报告均已删除。</span>");
      await Promise.all([loadUnits(), loadProjects(), loadReport(), loadTerms(true),
                         loadChapters(true), loadNames(true)]);
      await refreshReadResumeState();
    } else {
      out("trialOut", "<span class='warn'>彻底取消未完成（" +
        (finalState || "清理超时") + "），请刷新页面确认。</span>");
    }
  } catch (e) {
    S.hardCancelling = false;
    S.taskRunning = true;
    $("btnCancelAll").hidden = false;
    $("btnCancel").hidden = false;
    $("btnCancel").textContent = "暂停";
    if (!S.timer) S.timer = setInterval(pollTask, 1000);
    out("trialOut", "<span class='warn'>彻底取消失败：" + esc(e.message) + "</span>");
  }
}

let _pollTaskInflight = false;
async function pollTask() {
  if (!S.bookId || S.hardCancelling || _pollTaskInflight) return;
  _pollTaskInflight = true;
  try {
  let t;
  try { t = await api("/api/books/" + encodeURIComponent(S.bookId) + "/task"); }
  catch (e) { return; }
  // A scoped trial writes to the same task file; only the whole-book poll may
  // interpret terminal states as a finished book translation.
  if (t.kind === "trial") return;
  S.lastTask = t;
  if (t.state === "running" && t.running === false) {
    // The process was force-closed or the worker died: stop the dead poll and
    // show the resumable interrupted state from saved project progress.
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
    S.taskRunning = false; S.cancelling = false;
    $("btnCancel").hidden = true;
    $("btnCancelAll").hidden = true;
    renderStatusBar();
    await refreshReadResumeState();
    return;
  }
  if (t.state === "running") $("readResumeRow").hidden = true;
  updateReadProgress(t);
  S.liveTick = (S.liveTick || 0) + 1;
  if (S.liveTick % 2 === 0) refreshLivePreview();
  renderStatusBar();
  S.speedTick = (S.speedTick || 0) + 1;
  if (S.speedTick % 5 === 0) loadSpeed(true);
  $("progress").textContent = "[" + (STATE_LABEL[t.state] || t.state || "idle") + "] " +
    (t.done || 0) + "/" + (t.total || 0) + " 段 · " + (t.message || "") +
    (t.failures && t.failures.length ? " · 失败 " + t.failures.length : "");
  renderNotice(t.notice, "noticeBox");
  renderTokenWarning(t);
  const u0 = t.usage || {};
  const statsSig = [t.state, t.done, t.total, u0.tokens_total, u0.elapsed_sec].join("|");
  if (statsSig !== S.lastStatsSig) {
    S.lastStatsSig = statsSig;
    renderStats("runStats", t);
  }
  if (TERMINAL.includes(t.state)) {
    clearInterval(S.timer); S.timer = null;
    const paused = t.state === "cancelled" && !t.hard_cancelled;
    S.taskRunning = false; S.cancelling = false; S.paused = paused;
    $("btnCancel").hidden = true;
    $("btnCancelAll").hidden = !paused;
    $("btnCancelAll").disabled = false;
    $("btnCancelAll").textContent = "取消翻译";
    const bad = ["failed", "quota_stopped", "rate_limited"].includes(t.state);
    showQuickExport(["done", "done_with_errors"].includes(t.state)
      && Number(t.done || 0) > 0 && t.kind !== "trial");
    notifyCompletion(taskNoticeKey("full", t), "整书翻译" + (STATE_LABEL[t.state] || t.state),
      (t.message || "") + " · " + (t.done || 0) + "/" + (t.total || 0) + " 段" +
        (t.token_warning ? " · ⚠ " + t.token_warning.message : ""), bad);
    if (t.state === "quota_stopped" || t.state === "rate_limited" || t.state === "cancelled") {
      out("trialOut", "<span class='" + (t.state === "cancelled" ? "ok" : "warn") + "'>" +
        esc(t.message || "") + "</span> 已完成的译文已保存，可点「继续未完成的单元」接着翻译。");
    }
    refreshReadResumeState().catch(() => {});
    await Promise.all([loadUnits(), loadProjects(), loadReport(), loadTerms(true),
                       loadChapters(true), loadNames(true), loadSpeed(true)]);
    await loadResidues();
    await refreshReadResumeState();
    autoScanDoubts(t);
  }
  } finally {
    _pollTaskInflight = false;
  }
}

/* ---------------- reading / Markdown preview ---------------- */

function linkReplacer(all, label, href) {
  if (/^(https?:\/\/|#|\/)/.test(href)) {
    return '<a href="' + href + '" target="_blank" rel="noopener">' + label + "</a>";
  }
  return label;
}

function mdInline(s) {
  let t = esc(s || "");
  t = t.replace(/`([^`]+)`/g, "<code>$1</code>");
  t = t.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  t = t.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  t = t.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, linkReplacer);
  return t;
}

function autoGrowFeedbackTextarea(el) {
  if (!el) return;
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 420) + "px";
}

function setSelectedText(text) {
  const el = $("selectedText");
  if (!el) return;
  setTimeout(() => autoGrowFeedbackTextarea(el), 0);
  el.value = text || "";
  // Grow with the selection (up to a reasonable cap) instead of showing only
  // a short window of a long paragraph.
  el.style.height = "auto";
  el.style.height = Math.min(260, Math.max(88, el.scrollHeight + 2)) + "px";
}

function bindUnitClicks(b, nodes) {
  (nodes || document.querySelectorAll("#units [data-id]")).forEach((el) => el.addEventListener("click", () => {
    S.unitId = el.dataset.id;
    const target = b.units.find((u) => u.unit_id === S.unitId);
    const sel = window.getSelection().toString().trim();
    setSelectedText(sel || (target ? (target.translation || target.source) : ""));
    document.querySelectorAll("#units [data-id]").forEach((x) => x.classList.remove("active"));
    el.classList.add("active");
  }));
}

function markdownUnitsHtml(units) {
  return (units || []).map((u) => {
    const text = u.translation || u.source || "";
    const tag = (u.tag || "").toLowerCase();
    let inner;
    if (/^h[1-6]$/.test(tag)) {
      const n = Number(tag[1]);
      inner = "<h" + n + " class='md-h' data-role='body'>" + mdInline(text) + "</h" + n + ">";
    } else if (u.kind === "heading") inner = "<h2 class='md-h' data-role='body'>" + mdInline(text) + "</h2>";
    else if (u.kind === "note") inner = "<blockquote data-role='body'>" + mdInline(text) + "</blockquote>";
    else if (u.kind === "list_item" || u.kind === "toc") inner = "<div class='md-li' data-role='body'>" + mdInline(text) + "</div>";
    else if (u.kind === "caption") inner = "<p class='md-cap' data-role='body'><em>" + mdInline(text) + "</em></p>";
    else inner = "<p data-role='body'>" + mdInline(text) + "</p>";
    const src = (S.showSource && u.source) ? "<div class='md-src'>原文：" + esc(u.source) + "</div>" : "";
    const badges = (u.note_refs && u.note_refs.length ? "<span class='badge'>注释</span>" : "") +
                   (u.status === "locked" ? "<span class='badge'>锁定</span>" : "");
    return "<div class='mdblock " + (u.unit_id === S.unitId ? "active" : "") + "' data-id='" + esc(u.unit_id) +
      "' data-ordinal='" + (Number(u.ordinal) || 0) + "'>" +
      inner + src + badges + "</div>";
  }).join("") || "<p class='hint'>这一页没有可显示的段落。</p>";
}

function renderMarkdownView(b, append = false) {
  const box = $("units");
  if (append) {
    const before = box.children.length;
    box.insertAdjacentHTML("beforeend", markdownUnitsHtml(b.units));
    bindUnitClicks(b, Array.from(box.children).slice(before));
  } else {
    box.innerHTML = markdownUnitsHtml(b.units);
    bindUnitClicks(b);
  }
}

function compareUnitsHtml(units) {
  return (units || []).map((u) =>
    "<div class='unit compact " + (u.unit_id === S.unitId ? "active" : "") + "' data-id='" + esc(u.unit_id) +
    "' data-ordinal='" + (Number(u.ordinal) || 0) + "'>" +
    "<div class='src'>" + esc(u.source) + "</div>" +
    "<div class='zh' data-role='body'>" + mdInline(u.translation || "（未翻译）") + "</div></div>").join("") ||
    "<p class='hint'>这一页没有可显示的段落。</p>";
}

function renderCompareView(b, append = false) {
  const box = $("units");
  if (append) {
    const before = box.children.length;
    box.insertAdjacentHTML("beforeend", compareUnitsHtml(b.units));
    bindUnitClicks(b, Array.from(box.children).slice(before));
  } else {
    box.innerHTML = compareUnitsHtml(b.units);
    bindUnitClicks(b);
  }
}

async function searchBookText() {
  if (!S.bookId) return;
  const q = ($("readSearch").value || "").trim();
  const box = $("readSearchResults");
  const close = $("btnSearchClose");
  if (!q) {
    S.searchHighlight = null;
    clearSearchHighlight();
    closeSearchResults();
    return;
  }
  const st = S.searchState;
  st.q = q; st.scope = $("readSearchScope").value || "both";
  S.searchHighlight = null;
  clearSearchHighlight();
  st.items = []; st.first = 0; st.next = 0; st.total = 0;
  st.loading = true; st.prepending = false;
  box.innerHTML = "";
  if (close) close.hidden = true;
  $("readSearchMeta").textContent = "搜索中…";
  try {
    let r = await api("/api/books/" + encodeURIComponent(S.bookId) + "/search?" +
      new URLSearchParams({ q: st.q, scope: st.scope, limit: "50", offset: "0",
                            anchor: String(S.offset || 0) }));
    if (st.q !== q) return;
    // Start near the current reading position so there are results in both
    // directions. Servers without the anchor parameter fall back to this
    // proportional estimate.
    if (Number(r.total) > (r.items || []).length && S.offset > 0) {
      const ratio = S.offset / Math.max(1, Number(S.total) || 1);
      const predicted = Math.max(0, Math.min(Math.floor(ratio * Number(r.total) / 50) * 50,
                                             Math.max(0, Number(r.total) - 50)));
      if (predicted > 0) {
        const r2 = await api("/api/books/" + encodeURIComponent(S.bookId) + "/search?" +
          new URLSearchParams({ q: st.q, scope: st.scope, limit: "50",
                                offset: String(predicted), anchor: String(S.offset || 0) }));
        if (st.q !== q) return;
        if ((r2.items || []).length) r = r2;
      }
    }
    st.items = r.items || [];
    st.first = Number(r.offset) || 0;
    st.next = st.first + st.items.length;
    st.total = Number(r.total) || 0;
    box.innerHTML = st.items.map(searchHitHtml).join("") ||
      "<div class='hint'>没有找到匹配的段落。</div>";
    bindSearchHits(box, Array.from(box.querySelectorAll(".searchhit")));
    updateSearchMeta();
    openSearchResults();
  } catch (e) {
    $("readSearchMeta").textContent = e.message;
    box.innerHTML = "";
  } finally {
    st.loading = false;
  }
}

function clearSearchHighlight() {
  document.querySelectorAll("#units mark.search-match").forEach((mark) => {
    mark.replaceWith(document.createTextNode(mark.textContent || ""));
  });
  const box = $("units");
  if (box) box.normalize();
}

function markSearchInTextNode(node, query, qlow) {
  const text = node.nodeValue || "";
  if (!text || !query) return 0;
  const low = text.toLocaleLowerCase();
  let pos = 0, hit = low.indexOf(qlow, pos), count = 0;
  if (hit < 0) return 0;
  const frag = document.createDocumentFragment();
  while (hit >= 0) {
    if (hit > pos) frag.appendChild(document.createTextNode(text.slice(pos, hit)));
    const mark = document.createElement("mark");
    mark.className = "search-match";
    mark.textContent = text.slice(hit, hit + query.length);
    frag.appendChild(mark);
    pos = hit + query.length;
    count++;
    hit = low.indexOf(qlow, pos);
  }
  if (pos < text.length) frag.appendChild(document.createTextNode(text.slice(pos)));
  node.parentNode.replaceChild(frag, node);
  return count;
}

function applySearchHighlight() {
  clearSearchHighlight();
  const hi = S.searchHighlight;
  if (!hi || !hi.query || !hi.unitId) return;
  const block = document.querySelector("#units [data-id='" + CSS.escape(hi.unitId) + "']");
  if (!block) return;
  const qlow = hi.query.toLocaleLowerCase();
  const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT, {
    acceptNode(n) {
      return n.nodeValue && n.nodeValue.trim()
        ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
    },
  });
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  nodes.forEach((n) => markSearchInTextNode(n, hi.query, qlow));
}

function highlightedSnippet(text, query) {
  const raw = String(text || "");
  if (!query) return esc(raw);
  const low = raw.toLocaleLowerCase(), qlow = query.toLocaleLowerCase();
  let out = "", pos = 0, hit = low.indexOf(qlow, pos);
  while (hit >= 0) {
    out += esc(raw.slice(pos, hit)) + "<mark class='search-match'>" +
      esc(raw.slice(hit, hit + query.length)) + "</mark>";
    pos = hit + query.length;
    hit = low.indexOf(qlow, pos);
  }
  return out + esc(raw.slice(pos));
}

function searchHitHtml(x) {
  return "<div class='searchhit' data-uid='" + esc(x.unit_id) + "'>" +
    "<div class='srow'><span class='tag2'>" + esc(x.unit_id) + "</span>" +
    "<span class='muted'>" + esc(x.doc_title || "") + "</span></div>" +
    "<div class='ssrc'>" + highlightedSnippet(x.source || "", S.searchState.q) + "</div>" +
    (x.translation ? "<div class='sdst'>" +
      highlightedSnippet(x.translation, S.searchState.q) + "</div>" : "") +
    "</div>";
}

function bindSearchHits(box, nodes) {
  const st = S.searchState;
  nodes.forEach((el) => {
    el.onclick = () => {
      const item = st.items.find((x) => x.unit_id === el.dataset.uid);
      if (!item) return;
      const matched = String(item.matched || "");
      const sourceOnly = matched.includes("source") && !matched.includes("translation");
      if (sourceOnly && !S.showSource) {
        S.showSource = true;
        $("chkShowSource").checked = true;
      }
      S.offset = Math.floor(Number(item.index || 0) / S.limit) * S.limit;
      S.unitId = item.unit_id;
      S.scrollToUnit = item.unit_id;
      S.scrollToUnitDelta = 0;
      S.searchHighlight = { unitId: item.unit_id, query: st.q };
      loadUnits();
    };
  });
}

function updateSearchMeta() {
  const st = S.searchState;
  $("readSearchMeta").textContent = "共 " + st.total + " 处 · 已加载 " +
    st.items.length + " 处" +
    (st.first > 0 ? "（从第 " + (st.first + 1) + " 条开始，可向上加载）" : "");
}

async function loadSearchPage(offset, prepend) {
  const st = S.searchState;
  const box = $("readSearchResults");
  if (!st.q || !box || st.loading || st.prepending) return;
  const q = st.q, scope = st.scope;
  const beforeHeight = box.scrollHeight;
  const beforeTop = box.scrollTop;
  if (prepend) st.prepending = true; else st.loading = true;
  try {
    const r = await api("/api/books/" + encodeURIComponent(S.bookId) + "/search?" +
      new URLSearchParams({ q, scope, limit: "50", offset: String(offset) }));
    if (st.q !== q) return;
    const items = r.items || [];
    st.total = Number(r.total) || st.total;
    if (prepend) {
      st.items = [...items, ...st.items];
      st.first = Number(r.offset) || 0;
      const before = box.children.length;
      box.insertAdjacentHTML("afterbegin", items.map(searchHitHtml).join(""));
      bindSearchHits(box, Array.from(box.children).slice(0, box.children.length - before));
      box.scrollTop = beforeTop + (box.scrollHeight - beforeHeight);
    } else {
      st.items = [...st.items, ...items];
      st.next = (Number(r.offset) || offset) + items.length;
      box.insertAdjacentHTML("beforeend", items.map(searchHitHtml).join(""));
      if (items.length) bindSearchHits(box, Array.from(box.children).slice(-items.length));
    }
    updateSearchMeta();
  } catch (e) {
    $("readSearchMeta").textContent = e.message;
  } finally {
    st.loading = false; st.prepending = false;
  }
}

function maybeLoadSearchMore() {
  const st = S.searchState;
  const box = $("readSearchResults");
  if (!st.q || !box || box.hidden || st.loading || st.prepending) return;
  if (box.scrollTop < 60 && st.first > 0) {
    loadSearchPage(Math.max(0, st.first - 50), true);
    return;
  }
  if (box.scrollHeight - box.scrollTop - box.clientHeight < 80 &&
      st.next < st.total) {
    loadSearchPage(st.next, false);
  }
}

let searchResultsCloseTimer = null;

function openSearchResults() {
  const wrap = $("searchResultsWrap");
  if (!wrap) return;
  clearTimeout(searchResultsCloseTimer);
  searchResultsCloseTimer = null;
  wrap.hidden = false;
  $("btnSearchClose").hidden = false;
  // Force a frame with max-height:0 so the panel expands downward.
  void wrap.offsetHeight;
  wrap.classList.add("open");
}

function closeSearchResults() {
  const wrap = $("searchResultsWrap");
  const box = $("readSearchResults");
  const st = S.searchState;
  st.q = ""; st.items = []; st.first = 0; st.next = 0; st.total = 0;
  $("readSearchMeta").textContent = "";
  const finish = () => {
    if (wrap) {
      wrap.hidden = true;
      wrap.classList.remove("open");
    }
    if (box) box.innerHTML = "";
    $("btnSearchClose").hidden = true;
    searchResultsCloseTimer = null;
  };
  if (!wrap || wrap.hidden || !wrap.classList.contains("open")) {
    finish();
    return;
  }
  // Keep the content and the arrow visible while the panel slides up.
  wrap.classList.remove("open");
  clearTimeout(searchResultsCloseTimer);
  searchResultsCloseTimer = setTimeout(finish, 300);
}

function revealLiveText(el) {
  if (!el) return;
  const text = el.textContent || "";
  if (!text.trim()) return;
  el.textContent = "";
  el.classList.add("live-reveal");
  const frag = document.createDocumentFragment();
  const chars = Array.from(text);
  // 只给开头一段做逐字动画，长段落直接整体淡入，避免上千个合成层拖慢滚动。
  const cap = 160;
  const step = Math.min(0.008, 0.9 / Math.max(1, Math.min(chars.length, cap)));
  for (let i = 0; i < chars.length && i < cap; i++) {
    const span = document.createElement("span");
    span.className = "live-char";
    span.style.animationDelay = (i * step) + "s";
    span.textContent = chars[i];
    frag.appendChild(span);
  }
  if (chars.length > cap) frag.appendChild(document.createTextNode(chars.slice(cap).join("")));
  el.appendChild(frag);
}

async function refreshLivePreview() {
  if (!S.bookId || !S.taskRunning) return;
  if (S.view !== "work" || $("tab-read").hidden) return;
  try {
    const b = await api("/api/books/" + encodeURIComponent(S.bookId) +
      "?offset=" + S.offset + "&limit=" + S.limit);
    (b.units || []).forEach((u) => {
      const old = S.liveSeen[u.unit_id];
      const translation = u.translation || "";
      if (!translation || translation === old) {
        S.liveSeen[u.unit_id] = translation;
        return;
      }
      const block = document.querySelector("#units [data-id='" + CSS.escape(u.unit_id) + "']");
      const target = block ? block.querySelector("[data-role='body']") : null;
      if (target) {
        target.innerHTML = mdInline(translation);
        revealLiveText(target);
      }
      S.liveSeen[u.unit_id] = translation;
    });
  } catch (e) { /* live preview must never block the task poll */ }
}

function readPositionKey(bookId) {
  return "et.readPos." + String(bookId || "");
}

function loadReadPosition(bookId) {
  if (!bookId) return null;
  try {
    const raw = localStorage.getItem(readPositionKey(bookId));
    if (!raw) return null;
    const pos = JSON.parse(raw);
    return pos && pos.unitId ? pos : null;
  } catch (e) { return null; }
}

function currentReadPosition() {
  const scroller = $("units");
  if (!scroller) return null;
  const box = scroller.getBoundingClientRect();
  const nodes = Array.from(scroller.querySelectorAll("[data-id]"));
  if (!nodes.length) return null;
  let el = nodes.find((n) => n.getBoundingClientRect().bottom > box.top + 2) || nodes[0];
  const ordinal = Number(el.dataset.ordinal) || 0;
  return {
    unitId: el.dataset.id || "",
    ordinal,
    page: ordinal ? Math.floor((ordinal - 1) / S.limit) * S.limit : S.offset,
    delta: el.getBoundingClientRect().top - box.top,
    updated: Date.now(),
  };
}

function saveReadPosition() {
  if (!S.bookId || S.restoringReadPosition || !readPreviewExpanded()) return;
  const pos = currentReadPosition();
  if (!pos) return;
  S.savedReadPosition = pos;
  try { localStorage.setItem(readPositionKey(S.bookId), JSON.stringify(pos)); }
  catch (e) { /* storage may be unavailable; position persistence is optional */ }
}

function scheduleSaveReadPosition() {
  if (S.readSaveRaf) return;
  S.readSaveRaf = requestAnimationFrame(() => {
    S.readSaveRaf = 0;
    saveReadPosition();
  });
}

function scrollUnitsToPosition(el, delta) {
  const scroller = $("units");
  if (!scroller || !el) return;
  if (delta == null) { el.scrollIntoView({ block: "center", behavior: "smooth" }); return; }
  const box = scroller.getBoundingClientRect();
  const contentTop = el.getBoundingClientRect().top - box.top + scroller.scrollTop;
  scroller.scrollTop = Math.max(0, contentTop - Number(delta || 0));
}

async function restoreSavedReadPosition() {
  const pos = S.savedReadPosition || loadReadPosition(S.bookId);
  if (!pos || !pos.unitId) return false;
  S.restoringReadPosition = true;
  try {
    const scroller = $("units");
    let el = scroller ? scroller.querySelector("[data-id='" + CSS.escape(pos.unitId) + "']") : null;
    if (el) {
      scrollUnitsToPosition(el, pos.delta);
      S.savedReadPosition = pos;
      return true;
    }
    const ordinal = Number(pos.ordinal) || 0;
    const page = Number.isFinite(Number(pos.page)) ? Number(pos.page)
      : (ordinal ? Math.floor((ordinal - 1) / S.limit) * S.limit : 0);
    S.offset = Math.max(0, page);
    S.scrollToUnit = pos.unitId;
    S.scrollToUnitDelta = pos.delta;
    await loadUnits();
    return true;
  } finally {
    setTimeout(() => { S.restoringReadPosition = false; }, 80);
  }
}

async function loadUnits(append = false) {
  if (!S.bookId) return;
  const offset = append ? S.previewNextOffset : S.offset;
  if (append && (!S.previewNextOffset || S.previewNextOffset >= (S.total || 0))) return;
  const b = await api("/api/books/" + encodeURIComponent(S.bookId) + "?offset=" + offset + "&limit=" + S.limit);
  S.unitsLoaded = true;
  if (append && !(b.units || []).length) {
    S.previewNextOffset = b.total_units || S.total || 0;
    return;
  }
  if (append) {
    if (S.readMode === "md") renderMarkdownView(b, true); else renderCompareView(b, true);
    S.previewNextOffset = b.offset + b.units.length;
    $("readMeta").textContent = " 第 " + (S.previewFirstOffset + 1) + "–" + S.previewNextOffset + " / " + b.total_units +
      " 段" + (b.hidden_blank ? "（隐藏 " + b.hidden_blank + " 空白段）" : "");
  } else {
    S.previewFirstOffset = b.offset;
    $("readMeta").textContent = " 第 " + (b.offset + 1) + "–" + (b.offset + b.units.length) + " / " + b.total_units +
      " 段" + (b.hidden_blank ? "（隐藏 " + b.hidden_blank + " 空白段）" : "");
    S.previewNextOffset = b.offset + b.units.length;
    if (S.readMode === "md") renderMarkdownView(b); else renderCompareView(b);
  }
  (b.units || []).forEach((u) => { S.liveSeen[u.unit_id] = u.translation || ""; });
  if (S.scrollToUnit) {
    const uid = S.scrollToUnit;
    const delta = S.scrollToUnitDelta;
    S.scrollToUnit = "";
    S.scrollToUnitDelta = null;
    setTimeout(() => {
      const el = document.querySelector("#units [data-id='" + CSS.escape(uid) + "']");
      if (el) scrollUnitsToPosition(el, delta);
      scheduleSaveReadPosition();
    }, 30);
  }
  applySearchHighlight();
  applyResidueMarks();
}

async function loadResidues() {
  if (!S.bookId) return;
  try {
    const r = await api("/api/books/" + encodeURIComponent(S.bookId) + "/residues");
    S.residues = r.items || [];
    S.residueCursor = -1;
    S.residuesFor = S.bookId;
    applyResidueMarks();
  } catch (e) { /* preview still works without residue hints */ }
}

function applyResidueMarks() {
  const nav = $("residueNav"), meta = $("residueMeta");
  if (!nav) return;
  const ids = new Set((S.residues || []).map((x) => x.unit_id));
  const currentId = S.residueCursor >= 0 && S.residues[S.residueCursor]
    ? S.residues[S.residueCursor].unit_id : "";
  document.querySelectorAll("#units [data-id]").forEach((el) => {
    el.classList.toggle("residue-unit", ids.has(el.dataset.id));
    el.classList.toggle("residue-current", el.dataset.id === currentId);
  });
  if (nav) nav.hidden = !(S.residues || []).length;
  if (meta) {
    const total = (S.residues || []).length;
    const current = S.residueCursor >= 0 ? S.residueCursor + 1 : 0;
    meta.textContent = total ? "标红 " + current + " / " + total : "";
  }
  const prev = $("btnResiduePrev"), next = $("btnResidueNext");
  if (prev) prev.disabled = !(S.residues || []).length;
  if (next) next.disabled = !(S.residues || []).length;
}

async function jumpResidue(delta) {
  const items = S.residues || [];
  if (!items.length) return;
  let pos = S.residueCursor;
  pos = pos < 0 ? (delta >= 0 ? 0 : items.length - 1)
                : (pos + delta + items.length) % items.length;
  S.residueCursor = pos;
  const item = items[pos];
  const target = Math.floor(Number(item.index || 0) / S.limit) * S.limit;
  S.jumpingResidue = true;
  try {
    let el = document.querySelector("#units [data-id='" + CSS.escape(item.unit_id) + "']");
    if (!el || Number(S.previewFirstOffset) !== target) {
      S.offset = Math.max(0, target);
      S.scrollToUnit = item.unit_id;
      await loadUnits();
      el = document.querySelector("#units [data-id='" + CSS.escape(item.unit_id) + "']");
    }
    const scroller = $("units");
    if (el && scroller) {
      // Put the target paragraph at the very top, and suppress the automatic
      // prepend/append handlers while doing so (they would shift it down).
      for (let i = 0; i < 2; i++) {
        const contentTop = el.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
        scroller.scrollTop = Math.max(0, contentTop);
        await new Promise((r) => setTimeout(r, 60));
      }
    }
  } finally {
    setTimeout(() => { S.jumpingResidue = false; }, 1200);
  }
  applyResidueMarks();
}

function readPreviewExpanded() {
  const grid = document.querySelector(".readgrid");
  return !!grid && grid.classList.contains("expanded");
}

async function maybeAppendPreview(force = false) {
  const scroller = $("units");
  if (!scroller || !readPreviewExpanded() || S.appending || S.jumpingResidue) return;
  if (!S.previewNextOffset || S.previewNextOffset >= (S.total || 0)) return;
  const room = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
  if (!force && room > 180) return;
  S.appending = true;
  try {
    await loadUnits(true);
    if (force) setTimeout(() => {
      if (readPreviewExpanded()) maybeAppendPreview();
    }, 40);
  } finally {
    S.appending = false;
  }
}

function prependUnitsHtml(b) {
  const box = $("units");
  if (!box) return;
  const before = box.children.length;
  const html = S.readMode === "md" ? markdownUnitsHtml(b.units) : compareUnitsHtml(b.units);
  box.insertAdjacentHTML("afterbegin", html);
  const added = box.children.length - before;
  bindUnitClicks(b, Array.from(box.children).slice(0, added));
}

async function maybePrependPreview(force = false) {
  const scroller = $("units");
  if (!scroller || !readPreviewExpanded() || S.prepending || S.jumpingResidue) return false;
  if (!force && scroller.scrollTop > 180) return false;
  const first = Number(S.previewFirstOffset) || 0;
  if (first <= 0) return false;
  const beforeHeight = scroller.scrollHeight;
  const beforeTop = scroller.scrollTop;
  S.prepending = true;
  try {
    const offset = Math.max(0, first - S.limit);
    const b = await api("/api/books/" + encodeURIComponent(S.bookId) +
      "?offset=" + offset + "&limit=" + S.limit);
    if (!(b.units || []).length) {
      S.previewFirstOffset = Math.max(0, offset);
      return false;
    }
    prependUnitsHtml(b);
    S.previewFirstOffset = b.offset;
    // Keep the reader on the same paragraph after prepending earlier pages.
    scroller.scrollTop = beforeTop + (scroller.scrollHeight - beforeHeight);
    $("readMeta").textContent = " 第 " + (S.previewFirstOffset + 1) + "–" +
      S.previewNextOffset + " / " + b.total_units + " 段" +
      (b.hidden_blank ? "（隐藏 " + b.hidden_blank + " 空白段）" : "");
    return true;
  } catch (e) {
    return false;
  } finally {
    S.prepending = false;
  }
}

function renderPreviewChapterOptions() {
  const sel = $("previewChapter");
  if (!sel) return;
  const expanded = readPreviewExpanded();
  sel.hidden = !expanded;
  if (!expanded) return;
  const list = (S.chapters || []).filter((c) => Number(c.units) > 0);
  sel.innerHTML = "<option value=''>跳转章节…</option>" + list.map((c, i) =>
    "<option value='" + esc(c.doc_id) + "'>第 " + (i + 1) + " 章 · " +
    esc(c.title || c.doc_id) + "</option>").join("");
  if (S.previewChapterDoc && list.some((c) => c.doc_id === S.previewChapterDoc)) {
    sel.value = S.previewChapterDoc;
  }
}

async function jumpToPreviewChapter() {
  const sel = $("previewChapter");
  if (!sel || !readPreviewExpanded() || !sel.value) return;
  const chapter = (S.chapters || []).find((c) => c.doc_id === sel.value);
  if (!chapter) return;
  S.previewChapterDoc = sel.value;
  S.offset = Math.max(0, Number(chapter.start_offset) || 0);
  S.previewFirstOffset = S.offset;
  S.previewNextOffset = 0;
  S.scrollToUnit = chapter.start_unit_id || "";
  S.scrollToUnitDelta = 0;
  S.unitId = "";
  await loadUnits();
  const scroller = $("units");
  if (!chapter.start_unit_id && scroller) scroller.scrollTop = 0;
  scheduleSaveReadPosition();
  maybeAppendPreview(true);
}

function setReadMode(mode) {
  S.readMode = mode;
  $("btnModeMd").classList.toggle("active", mode === "md");
  $("btnModeCompare").classList.toggle("active", mode === "compare");
  $("units").classList.toggle("mdview", mode === "md");
  loadUnits();
}

async function fullMarkdown() {
  const res = await fetch("/api/books/" + encodeURIComponent(S.bookId) +
    "/markdown?show_source=" + (S.showSource ? 1 : 0));
  if (!res.ok) throw new Error("无法生成 Markdown");
  return await res.text();
}

async function copyMarkdown() {
  try {
    const text = await fullMarkdown();
    if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(text);
    else {
      const ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta);
      ta.select(); document.execCommand("copy"); ta.remove();
    }
    out("revisionOut", "<span class='ok'>已复制全书 Markdown。</span>");
  } catch (e) { out("revisionOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function downloadMarkdown() {
  try {
    const text = await fullMarkdown();
    const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = "translated-book.md";
    document.body.appendChild(a); a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  } catch (e) { out("revisionOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

/* ---------------- original-text preview ---------------- */

function sourceDocTitle(docs, docId) {
  const doc = (docs || []).find((d) => d.doc_id === docId);
  return (doc && doc.title) || docId || "";
}

function renderSource(b) {
  S.sourceData = b;
  const limit = b.limit || 60;
  const total = b.total || 0;
  const start = total ? b.offset + 1 : 0;
  const end = b.offset + (b.count || 0);
  const pages = Math.max(1, Math.ceil(total / limit));
  const page = Math.floor(b.offset / limit) + 1;
  $("sourceMeta").textContent = " " + (b.title || "") +
    (b.source_language_label ? " · " + b.source_language_label : "") + " · " + total + " 段";
  $("sourcePage").textContent = "第 " + start + "–" + end + " 段 / 共 " + total +
    " 段（第 " + page + "/" + pages + " 页）" +
    (b.hidden_blank ? " · 已隐藏 " + b.hidden_blank + " 个空白段" : "");
  const docs = b.documents || [];
  $("sourceDoc").innerHTML = "<option value=''>全部章节</option>" + docs.map((d) =>
    "<option value='" + esc(d.doc_id) + "'>" + esc(d.title || d.doc_id) +
    "（" + (d.units || 0) + "）</option>").join("");
  $("sourceDoc").value = S.source.docId;
  $("btnSourcePrev").disabled = b.offset <= 0;
  $("btnSourceNext").disabled = end >= total;
  const showIds = $("sourceShowIds").checked;
  const parts = [];
  let lastDoc = "";
  for (const u of b.units || []) {
    if (u.doc_id !== lastDoc) {
      lastDoc = u.doc_id;
      parts.push("<div class='srcdoc'>" + esc(sourceDocTitle(docs, u.doc_id)) + "</div>");
    }
    const heading = u.kind === "heading" || /^h[1-6]$/i.test(u.tag || "");
    const cls = heading ? "srchead" : ("srcunit" + (u.kind === "note" ? " srcnote" : ""));
    const tag = heading ? "h3" : "p";
    const meta = showIds ? "<span class='srcmeta'>" + esc(u.unit_id) + "</span>" : "";
    parts.push("<" + tag + " class='" + cls + "'>" + meta + esc(u.text || "") + "</" + tag + ">");
  }
  $("sourceBody").innerHTML = parts.length ? parts.join("") :
    "<p class='hint'>这一页没有可预览的原文。</p>";
}

async function loadSource() {
  if (!S.bookId) return;
  const params = new URLSearchParams({
    offset: String(S.source.offset), limit: String(S.source.limit) });
  if (S.source.docId) params.set("doc_id", S.source.docId);
  try {
    const b = await api("/api/books/" + encodeURIComponent(S.bookId) + "/source?" + params.toString());
    renderSource(b);
  } catch (e) {
    $("sourceBody").innerHTML = "<p class='warn'>" + esc(e.message) + "</p>";
  }
}

function sourceStep(delta) {
  const b = S.sourceData;
  const limit = S.source.limit;
  const total = b ? b.total : 0;
  S.source.offset = Math.max(0, Math.min(S.source.offset + delta * limit,
    Math.max(0, total - 1)));
  loadSource();
}

/* ---------------- images ---------------- */

const IMAGE_STATUS = {
  pending: ["待处理", ""], translated: ["已翻译", "done"],
  no_text: ["图内无文字", ""], unsupported: ["格式不支持", "warn2"],
  failed: ["失败", "warn2"], skipped: ["已跳过", ""]
};

async function loadImages(refresh) {
  if (!S.bookId) return;
  try {
    const r = await api("/api/books/" + encodeURIComponent(S.bookId) + "/images" + (refresh ? "?refresh=1" : ""));
    S.images = r.images || [];
    renderImages();
    renderImageTask(r.task || {});
    if (r.task && r.task.state === "running") startImagePolling();
  } catch (e) { out("imagesGrid", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

function renderImages() {
  const items = S.images;
  const done = items.filter((x) => x.status === "translated").length;
  const sel = items.filter((x) => x.selected).length;
  $("imageMeta").textContent = " 共 " + items.length + " 张 · 已译 " + done + " · 已勾选 " + sel;
  if (!items.length) {
    out("imagesGrid", S.supportsImages
      ? "<div class='card'>这本书没有找到图片资源。可点击「重新扫描」重试。</div>"
      : "<div class='card'>" + esc(S.formatLabel) + " 暂不提供内嵌图片清单与图片内文字翻译；该流程目前仅适用于 EPUB。正文、注释与版式不受影响。</div>");
    return;
  }
  out("imagesGrid", items.map((r) => {
    const st = IMAGE_STATUS[r.status] || [r.status, ""];
    const kb = r.size ? (r.size / 1024).toFixed(1) + " KB" : "";
    return "<div class='imgcard " + (r.selected ? "sel" : "") + "' data-id='" + esc(r.image_id) + "'>" +
      "<div class='statusline'><label class='check inline'><input class='imgsel' type='checkbox' data-id='" +
      esc(r.image_id) + "' " + (r.selected ? "checked" : "") + "/> 选择翻译</label>" +
      "<span class='badge2 " + st[1] + "'>" + esc(st[0]) + "</span></div>" +
      "<div class='thumbbox'><img src='" + esc(r.preview_url) + "' alt='" + esc(r.alt || r.filename) + "' loading='lazy'/></div>" +
      "<div class='fname'>" + esc(r.filename) + " <span class='cap'>" + esc(r.mime) + " · " + esc(kb) + "</span></div>" +
      (r.caption ? "<div class='cap'>图注：" + esc(r.caption) + "</div>" : "") +
      (r.doc_paths && r.doc_paths.length ? "<div class='cap'>出现于：" + esc(r.doc_paths.join(", ")) + "</div>" : "") +
      (r.original_text ? "<div class='txt'><b>图内原文</b><br/>" + esc(r.original_text) + "</div>" : "") +
      (r.translation ? "<div class='txt zh'><b>中文译文</b><br/>" + esc(r.translation) + "</div>" : "") +
      (r.note ? "<div class='cap'>" + esc(r.note) + "</div>" : "") +
      "<details><summary>手工修订 / 填写译文</summary>" +
      "<textarea class='img-orig' rows='2' placeholder='图内原文'>" + esc(r.original_text || "") + "</textarea>" +
      "<textarea class='img-zh' rows='3' placeholder='简体中文译文'>" + esc(r.translation || "") + "</textarea>" +
      "<div class='row'><button class='btn saveimg' data-id='" + esc(r.image_id) + "'>保存译文</button></div></details>" +
      "</div>";
  }).join(""));
  document.querySelectorAll(".imgsel").forEach((el) => el.onchange = () => saveSelection());
  document.querySelectorAll(".saveimg").forEach((el) => el.onclick = () => saveImageText(el.dataset.id));
}

async function saveSelection() {
  const ids = Array.from(document.querySelectorAll(".imgsel:checked")).map((x) => x.dataset.id);
  try {
    await post("/api/books/" + encodeURIComponent(S.bookId) + "/images/select", { image_ids: ids });
    S.images.forEach((r) => { r.selected = ids.includes(r.image_id); });
    renderImages();
  } catch (e) { $("imageProgress").textContent = e.message; }
}

async function selectImagesMode(body) {
  try {
    await post("/api/books/" + encodeURIComponent(S.bookId) + "/images/select", body);
    await loadImages(false);
  } catch (e) { $("imageProgress").textContent = e.message; }
}

async function saveImageText(id, quiet) {
  const card = document.querySelector(".imgcard[data-id='" + CSS.escape(id) + "']");
  if (!card) return;
  try {
    await post("/api/books/" + encodeURIComponent(S.bookId) + "/images/" + encodeURIComponent(id), {
      original_text: card.querySelector(".img-orig").value,
      translation: card.querySelector(".img-zh").value,
      note: ""
    });
    if (quiet) { saveState("已自动保存"); return; }
    $("imageProgress").textContent = "已保存该图片的手工译文";
    saveState("已保存");
    await loadImages(false);
  } catch (e) {
    if (quiet) { saveState("自动保存失败，请点按钮重试", true); return; }
    $("imageProgress").textContent = e.message;
    saveState("保存失败", true);
  }
}

function renderImageTask(t) {
  $("imageProgress").textContent = "[" + (STATE_LABEL[t.state] || t.state || "idle") + "] " +
    (t.done || 0) + "/" + (t.total || 0) + " · " + (t.message || "") +
    (t.failures && t.failures.length ? " · 失败 " + t.failures.length : "");
  renderNotice(t.notice, "imageNotice");
  const u = t.usage || {};
  out("imageStats", u.tokens_total || u.elapsed_sec
    ? "<div class='statgrid'><div><span>本次 token</span><b>" + fmtNum(u.tokens_total) + "</b></div>" +
      "<div><span>已耗时</span><b>" + esc(u.elapsed_text || "—") + "</b></div>" +
      "<div><span>预计剩余</span><b>" + esc(u.eta_sec == null ? "—" : Math.round(u.eta_sec) + " 秒") + "</b></div></div>"
    : "");
  $("btnCancelImages").hidden = !S.imageRunning;
}

function startImagePolling() {
  if (S.imageTimer) clearInterval(S.imageTimer);
  S.imageTimer = setInterval(pollImageTask, 1200);
}

async function pollImageTask() {
  if (!S.bookId) return;
  const t = await api("/api/books/" + encodeURIComponent(S.bookId) + "/images/task");
  renderImageTask(t);
  if (TERMINAL.includes(t.state)) {
    clearInterval(S.imageTimer); S.imageTimer = null;
    S.imageRunning = false;
    notifyCompletion(taskNoticeKey("image", t), "图片翻译" + (STATE_LABEL[t.state] || t.state),
      (t.message || "") + " · " + (t.done || 0) + "/" + (t.total || 0) + " 张",
      ["failed", "quota_stopped", "rate_limited"].includes(t.state));
    await Promise.all([loadImages(false), loadReport()]);
    renderImageTask(t);
  }
}

async function translateImages() {
  if (!S.bookId) return;
  const ids = Array.from(document.querySelectorAll(".imgsel:checked")).map((x) => x.dataset.id);
  if (!ids.length) { $("imageProgress").textContent = "请先勾选要翻译的图片。"; return; }
  $("imageProgress").textContent = "正在提交 " + ids.length + " 张图片…";
  try {
    await post("/api/books/" + encodeURIComponent(S.bookId) + "/settings", readSettings());
    await post("/api/books/" + encodeURIComponent(S.bookId) + "/images/translate",
      { image_ids: ids, force: $("imgForce").checked });
    S.imageRunning = true;
    $("btnCancelImages").hidden = false; $("btnCancelImages").disabled = false;
    $("btnCancelImages").textContent = "取消图片翻译";
    renderNotice(null, "imageNotice");
    startImagePolling();
    pollImageTask();
  } catch (e) { $("imageProgress").textContent = e.message; }
}

async function cancelImages() {
  if (!S.bookId || !S.imageRunning) return;
  try {
    const r = await post("/api/books/" + encodeURIComponent(S.bookId) + "/images/cancel", {});
    $("btnCancelImages").disabled = true; $("btnCancelImages").textContent = "正在取消…";
    $("imageProgress").textContent = r.note || "正在取消…";
  } catch (e) { $("imageProgress").textContent = e.message; }
}

/* ---------------- feedback / export / report ---------------- */

async function feedback() {
  if (!S.bookId) return;
  out("revisionOut", "生成修订建议中…");
  try {
    const sync = !!($("feedbackSyncGlossary") && $("feedbackSyncGlossary").checked);
    const r = await post("/api/books/" + encodeURIComponent(S.bookId) + "/feedback", {
      unit_id: S.unitId, selected_text: $("selectedText").value, comment: $("comment").value,
      scope: $("scope").value,
      sync_glossary: sync,
      glossary_kind: ($("feedbackGlossaryKind") || {}).value || "term",
      glossary_source: sync ? (($("feedbackGlossarySource") || {}).value || "") : "",
      glossary_target: sync ? (($("feedbackGlossaryTarget") || {}).value || "") : ""
    });
    S.revisionId = r.revision_id;
    $("btnAccept").hidden = false;
    out("revisionOut", "<div class='card'><b>已定位所选段落</b> · 影响 " + r.target_count +
      " 段，生成 " + r.proposal_count + " 条建议" +
      (r.truncated ? "（本次仅处理前若干条，避免一次大量调用）" : "") +
      (r.notice ? "<div class='warn'>" + esc(r.notice.message) + "</div>" : "") +
      r.samples.map((s) => "<div class='src'>第 " + s.index + " 段</div><div class='zh'>" + esc(s.translation) + "</div>").join("") +
      (r.errors && r.errors.length ? "<div class='warn'>部分段落失败：" + esc(JSON.stringify(r.errors)) + "</div>" : "") + "</div>");
  } catch (e) { out("revisionOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function acceptRevision() {
  if (!S.revisionId) return;
  const r = await post("/api/books/" + encodeURIComponent(S.bookId) + "/revision/" + encodeURIComponent(S.revisionId) + "/accept", { revision_id: S.revisionId, accept: true });
  $("btnAccept").hidden = true;
  const updates = r.updates || {};
  let patched = 0;
  for (const [uid, text] of Object.entries(updates)) {
    const block = document.querySelector("#units [data-id='" + CSS.escape(uid) + "']");
    const target = block ? block.querySelector("[data-role='body']") : null;
    if (target) {
      target.innerHTML = mdInline(text || "");
      block.classList.remove("revision-updated");
      void block.offsetWidth;
      block.classList.add("revision-updated");
      S.liveSeen[uid] = text || "";
      patched++;
    }
  }
  const sync = r.glossary_sync || {};
  out("revisionOut", "<span class='ok'>已应用 " + r.changed + " 处修订，已保存回滚点。" +
    (patched ? "预览已更新。" : "") +
    (sync.ok ? " 已同步" + (sync.kind === "name" ? "人名表" : "术语表") +
      "：" + esc(sync.source) + " → " + esc(sync.target) + "。" : "") + "</span>");
  if (!patched) await loadUnits();
  await loadResidues();
  await Promise.all([loadTerms(true), loadNames(true)]);
  scheduleSaveReadPosition();
  await loadReport();
}

function showQuickExport(show) {
  const wrap = $("readExportFooter");
  if (!wrap) return;
  S.quickExportReady = !!show;
  if (!show) {
    wrap.hidden = true;
    wrap.classList.remove("leaving");
    return;
  }
  if (S.view !== "work" || $("tab-read").hidden) {
    wrap.hidden = true;
    return;
  }
  if (wrap.hidden) {
    wrap.hidden = false;
    wrap.classList.remove("leaving");
  }
}

async function refreshQuickExportState() {
  if (!S.bookId) { showQuickExport(false); return; }
  try {
    const t = await api("/api/books/" + encodeURIComponent(S.bookId) + "/task");
    const complete = t && t.kind !== "trial"
      && ["done", "done_with_errors"].includes(t.state)
      && Number(t.done || 0) > 0;
    showQuickExport(complete);
  } catch (e) {
    showQuickExport(false);
  }
}

function quickExportFilename(title) {
  let text = String(title || S.translatedTitle || S.bookTitle || "translated-book").trim();
  text = text.replace(/\.(epub|docx|html?|xhtml|txt|md|markdown|pdf|mobi|azw3)$/i, "");
  text = text.replace(/\s+/g, "-")
    .replace(/[^\p{L}\p{N}-]+/gu, "")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "");
  return (text.slice(0, 80) || "translated-book");
}

async function quickExportCurrent() {
  if (!S.bookId) return;
  const wrap = $("readExportFooter");
  if (wrap) {
    wrap.classList.add("leaving");
    await new Promise((resolve) => setTimeout(resolve, 260));
    wrap.hidden = true;
    wrap.classList.remove("leaving");
  }
  switchTab("export");
  if ($("exportFormat")) $("exportFormat").value = "";
  $("exportName").value = quickExportFilename();
  await exportBook();
}

async function loadExportLocation() {
  try {
    const r = await api("/api/export-location");
    if ($("exportDir") && document.activeElement !== $("exportDir")) {
      $("exportDir").value = r.path || "";
    }
    if ($("exportDirNote")) {
      $("exportDirNote").textContent = "导出会直接写入此文件夹（按项目建子文件夹），不会再弹出选择框。";
      $("exportDirNote").style.color = "";
    }
  } catch (e) {
    if ($("exportDirNote")) {
      $("exportDirNote").textContent = e.message;
      $("exportDirNote").style.color = "var(--warn)";
    }
  }
}

async function saveExportLocation(quiet) {
  const target = $("exportDir") ? $("exportDir").value.trim() : "";
  try {
    const r = await post("/api/export-location", { path: target });
    if ($("exportDir")) $("exportDir").value = r.path || target;
    if ($("exportDirNote")) {
      $("exportDirNote").textContent = "默认导出位置已保存：" + (r.path || target);
      $("exportDirNote").style.color = "";
    }
    return true;
  } catch (e) {
    if ($("exportDirNote")) {
      $("exportDirNote").textContent = e.message;
      $("exportDirNote").style.color = "var(--warn)";
    }
    return false;
  }
}

async function browseExportLocation() {
  try {
    const r = await post("/api/export-location/browse", {});
    if (r.path) {
      $("exportDir").value = r.path;
      await saveExportLocation(true);
    }
  } catch (e) {
    if ($("exportDirNote")) {
      $("exportDirNote").textContent = e.message + "；也可以直接粘贴路径。";
      $("exportDirNote").style.color = "var(--warn)";
    }
  }
}

async function openExportLocation() {
  if ($("exportDir") && $("exportDir").value.trim()) await saveExportLocation(true);
  try {
    const r = await post("/api/export-location/open", {});
    if ($("exportDirNote")) {
      $("exportDirNote").textContent = "已打开：" + (r.path || "");
      $("exportDirNote").style.color = "";
    }
  } catch (e) {
    if ($("exportDirNote")) {
      $("exportDirNote").textContent = e.message;
      $("exportDirNote").style.color = "var(--warn)";
    }
  }
}

async function convertChineseVariant() {
  if (!S.bookId) return;
  const variant = ($("chineseVariant") && $("chineseVariant").value) || "none";
  if (variant === "none") {
    $("chineseVariantNote").textContent = "当前选择不转换；如需从繁体转简体，请选择对应的简体选项。";
    return;
  }
  const ok = typeof showAppConfirm === "function"
    ? await showAppConfirm("转换已有译文", "将按所选用字习惯转换当前项目全部已译段落；此操作会改动译文，之后可再转换回来。", "开始转换")
    : confirm("将转换当前项目全部已译段落，继续吗？");
  if (!ok) return;
  const btn = $("btnChineseConvert");
  if (btn) { btn.disabled = true; btn.textContent = "转换中…"; }
  try {
    await saveSettings(true, true);
    const r = await post("/api/books/" + encodeURIComponent(S.bookId) + "/chinese-variant",
      { variant });
    $("chineseVariantNote").textContent = "已转换 " + (r.changed || 0) + " 个段落：" + (r.label || variant);
    await loadUnits();
    await loadChapters(true);
  } catch (e) {
    $("chineseVariantNote").textContent = "转换失败：" + e.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "转换已有译文"; }
  }
}

function renderExportSummary(r) {
  const t = r.terminology || {}, im = r.images || {};
  return "<span class='" + (r.ok ? "ok" : "warn") + "'>" + (r.ok ? "结构校验通过" : "存在结构性问题，请查看报告") + "</span>" +
    "<div class='card'>输出格式 " + esc(r.format_label || S.formatLabel) + "（" + esc(r.export_extension || S.exportExt) + "） · " +
    "译文 " + r.translated + "/" + r.units + " 单元 · 注释链接 " + r.valid_links + "/" + r.note_links +
    " · 返回链接 " + r.backlinks + " · 降级 " + (r.downgraded_units || []).length +
    " · 术语冲突 " + (t.conflicts || []).length + " · 锁定术语未命中 " + (t.locked_violations || []).length +
    " · 图片已译 " + (im.translated || 0) + "/" + (im.total || 0) +
    " · 图片附录 " + (im.appendix_written ? "已写入" : "未写入") +
    "<br/>消耗 token：" + fmtNum((r.usage || {}).tokens_total || 0) +
    " · 估算费用 $" + ((r.usage || {}).cost_usd_estimate || 0) +
    "<br/>输出：" + esc(r.export_path) + "</div>" +
    (r.warning ? "<span class='warn'>" + esc(r.warning) + "</span><br/>" : "") +
    esc(r.disclaimer || "");
}

function renderExportProgress(stage, message, percent) {
  const pct = Math.max(0, Math.min(100, Number(percent) || 0));
  out("exportOut", "<div class='export-progress-wrap'>" +
    "<div><span class='et-spinner'></span> " + esc(message || "正在导出…") +
    " (" + pct + "%)</div>" +
    "<div class='export-progress-bar'><span style='width:" + pct + "%'></span></div></div>");
}

async function exportBook() {
  if (!S.bookId) return;
  renderExportProgress("building", "正在生成电子书文件…", 10);
  try {
    if ($("exportDir") && $("exportDir").value.trim()) {
      const savedDir = await saveExportLocation(true);
      if (!savedDir) return;
    }
    const wanted = ($("exportFormat").value || "").trim();
    if (wanted && !(S.calibre && S.calibre.status && S.calibre.status.installed)) {
      out("exportOut", "<span class='warn'>导出其他格式需要先安装并检测到 Calibre。</span>");
      return;
    }
    try {
      localStorage.setItem("et.translatorInfo." + S.bookId,
        ($("translatorInfo") && $("translatorInfo").value.trim()) || "");
    } catch (e) {}
    const payload = { filename: $("exportName").value.trim(),
      include_image_appendix: $("exportAppendix").checked,
      translator_info: (($("translatorInfo") && $("translatorInfo").value.trim()) || ""),
      target_format: wanted };
    const base = "/api/books/" + encodeURIComponent(S.bookId);
    let r = null;
    let asyncStarted = false;
    try {
      const resp = await fetch(base + "/export-async", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload),
      });
      if (resp.status === 404 || resp.status === 405) throw new Error("no-async");
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      asyncStarted = true;
    } catch (e) {
      asyncStarted = false;
    }
    if (asyncStarted) {
      const deadline = Date.now() + 30 * 60 * 1000;
      while (Date.now() < deadline) {
        await new Promise((res) => setTimeout(res, 400));
        let st = null;
        try { st = await api(base + "/export-status"); } catch (e) { continue; }
        const state = String(st.state || "");
        if (state === "running" || state === "idle") {
          renderExportProgress(st.stage || "building", st.message || "正在导出…", st.percent || 10);
          continue;
        }
        if (state === "error") {
          out("exportOut", "<span class='warn'>" + esc(st.error || "导出失败") + "</span>");
          return;
        }
        if (state === "done") { r = st.result || {}; break; }
      }
      if (!r) { out("exportOut", "<span class='warn'>导出超时，请稍后在报告页查看结果。</span>"); return; }
    } else {
      r = await post(base + "/export", payload);
    }
    $("downloadLink").hidden = false;
    $("downloadLink").textContent = "下载 " + (r.download_label || r.format_label || S.formatLabel);
    $("downloadLink").href = base + "/download?t=" + Date.now();
    out("exportOut", renderExportSummary(r));
    await loadReport();
    if (r.calibre && !(r.calibre.installed) && (r.calibre.targets || []).length)
      out("calibreOut", "<span class='warn'>本机未找到 Calibre，本次未生成额外格式。</span>");
  } catch (e) { out("exportOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

function uidChip(uid) {
  const key = String(uid || "");
  const full = String((S.reportSnippets || {})[key] || "").replace(/\s+/g, " ").trim();
  let shown;
  if (!full) {
    shown = key || "（无编号）";
  } else if (/[\u3400-\u9fff]/.test(full)) {
    // Chinese: six characters.
    const chars = Array.from(full);
    shown = chars.slice(0, 6).join("") + (chars.length > 6 ? "…" : "");
  } else {
    // Other languages: four words.
    const words = full.split(" ").filter(Boolean);
    shown = words.slice(0, 4).join(" ") + (words.length > 4 ? "…" : "");
  }
  const title = full ? (full + "\n\n单元：" + key) : ("单元：" + key);
  return "<span class='uidchip' title='" + esc(title) + "'>" + esc(shown) + "</span>";
}

async function loadReport(force) {
  if (!S.bookId || S.reportLoading) return;
  S.reportLoading = true;
  try {
    const r = await api("/api/books/" + encodeURIComponent(S.bookId) + "/report");
    if (force !== true && r.source_signature && r.source_signature === S.reportStamp) return;
    S.reportStamp = r.source_signature || "";
    S.reportSnippets = r.unit_snippets || {};
    const live = $("reportLive");
    if (live) live.textContent = r.refreshed_at
      ? "自动刷新 · " + r.refreshed_at.slice(11, 19) : "自动刷新已开启";
  const im = r.images || {}, u = r.usage || {}, last = r.last_run || {};
  const rows = [
    ["结构通过", r.ok], ["单元 / 已译", (r.translated || 0) + " / " + (r.units || 0)],
    ["未译单元", (r.missing_total != null ? r.missing_total : (r.missing_units || []).length)],
    ["标记异常", (r.marker_failures || []).length],
    ["重复括注残留", (r.annotation_duplicates_left || []).length],
    ["括号内疑似未翻译", (r.bracket_residues || []).length],
    ["大段原文未翻译（提示）", (r.untranslated_blocks || []).length],
    ["方括号形状问题（提示）", (r.bracket_shape_issues || []).length],
    ["数字不一致（提示）", (r.number_mismatch || []).length],
    ["否定关系疑似（提示）", (r.negation_suspects || []).length],
    ["注释链接", (r.valid_links || 0) + " / " + (r.note_links || 0)],
    ["断裂链接", (r.broken_links || []).length], ["返回链接", r.backlinks || 0],
    ["断裂返回链接", (r.broken_backlinks || []).length],
    ["术语冲突", ((r.terminology || {}).conflicts || []).length],
    ["疑似人名张冠李戴（提示）", (r.name_issues || []).length],
    ["过度本土化用语（提示）", (r.localization_risks || []).length],
    ["修辞意象疑似丢失（提示）", (r.rhetoric_hints || []).length],
    ["感情色彩疑似弱化（提示）", (r.emotion_tone_hints || []).length],
    ["外文片段需核对（提示）", (r.foreign_language_hints || []).length],
    ["目录标签已译", (r.toc_labels || 0) + " / " + (r.toc_labels_total || 0)],
    ["翻译速度瓶颈", ((r.speed_diagnostics || {}).bottleneck || "尚未诊断") +
      "（详见「试译」页）"],
    ["图片总数 / 已译", (im.total || 0) + " / " + (im.translated || 0)],
    ["图片失败 / 不支持", (im.failed || []).length + " / " + (im.unsupported || []).length],
    ["图片文字附录", im.appendix_written ? "已写入" : "未写入"],
    ["累计 token（输入/输出/合计）", fmtNum(u.tokens_in) + " / " + fmtNum(u.tokens_out) + " / " + fmtNum(u.tokens_total)],
    ["累计请求数", u.requests || 0], ["累计估算费用 USD", u.cost_usd_estimate || 0]
  ];
  if (last.state) {
    rows.push(["上次任务", STATE_LABEL[last.state] || last.state],
              ["上次完成 / 总数", (last.done || 0) + " / " + (last.total || 0)],
              ["上次耗时", last.elapsed_text || "—"],
              ["上次消耗 token", fmtNum((last.usage || {}).tokens_total || 0)]);
  }
  const issues = r.name_issues || [];
  const issueHtml = issues.length
    ? "<div class='notice warnbox'><b>疑似人名译法问题（需人工核对，程序不会擅自改译文）：</b><ul style='margin:6px 0 0;padding-left:20px'>" +
      issues.slice(0, 8).map((x) => "<li>" + uidChip(x.unit_id) + "：" +
        esc(x.detail) + "</li>").join("") +
      "</ul></div>" : "";
  const missing = r.missing_units || [];
  const missingTotal = (r.missing_total != null ? r.missing_total : missing.length);
  const blocks = r.untranslated_blocks || [];
  const shapes = r.bracket_shape_issues || [];
  const residueHtml = (blocks.length || shapes.length)
    ? "<div class='notice warnbox'><b>译文里仍疑似有原文残留，或方括号被改写／删除（需人工核对，程序不会擅自改译文）：</b><ul style='margin:6px 0 0;padding-left:20px'>" +
      blocks.slice(0, 8).map((x) => "<li>" + uidChip(x.unit_id) + "</li>").join("") +
      shapes.slice(0, 8).map((x) => "<li>" + uidChip(x.unit_id) + "：" +
        esc((x.issues || []).join("、")) + "</li>").join("") +
      "</ul>建议对这些单元重新翻译，或检查原文是否被 [ ] 包围。</div>" : "";
  const locale = r.localization_risks || [];
  const rhetoric = r.rhetoric_hints || [];
  const emotion = r.emotion_tone_hints || [];
  const foreign = r.foreign_language_hints || [];
  const styleHtml = (locale.length || rhetoric.length || emotion.length || foreign.length)
    ? "<div class='notice warnbox'><b>文风、感情色彩与外文片段核对提示（需人工判断，程序不会擅自改译文）：</b><ul style='margin:6px 0 0;padding-left:20px'>" +
      locale.slice(0, 6).map((x) => "<li>" + uidChip(x.unit_id) + "：出现可能过于本土化的用语「" + esc((x.words || []).join("、")) + "」</li>").join("") +
      rhetoric.slice(0, 6).map((x) => "<li>" + uidChip(x.unit_id) + "：原文疑似明喻，译文中未见「像／如同」等对应表达，请核对意象是否丢失</li>").join("") +
      emotion.slice(0, 6).map((x) => "<li>" + uidChip(x.unit_id) + "：" + (x.kind === "rhetorical_question_flattened" ? "原文是反问，译文未见问号；请核对语气" : "原文有号召／强调语气，译文可能弱化") + "</li>").join("") +
      foreign.slice(0, 6).map((x) => "<li>" + uidChip(x.unit_id) + "：" + esc(x.lang) + "片段「" + esc(x.text) + "」" + (x.kind === "foreign_text_missing" ? "未保留原文" : "未标注语种") + "</li>").join("") +
      "</ul></div>" : "";
  out("reportOut", "<div class='card reportgrid'>" + rows.map((x) =>
    "<div><span>" + esc(x[0]) + "</span><b>" + esc(x[1]) + "</b></div>").join("") +
    "</div>" + (missing.length
      ? "<details class='uidmore'><summary>未译单元编号（前 30 个，共 " + missingTotal +
        " 个；编号可直接在阅读页定位）</summary><div class='uids'>" +
        missing.slice(0, 30).map((x) => uidChip(String(x))).join(" ") +
        (missing.length > 30 ? " …" : "") + "</div></details>" : "") +
    issueHtml + residueHtml + styleHtml + "<p class='hint'>" + esc(r.disclaimer || "") + "</p>");
  } finally { S.reportLoading = false; }
}

/* The report page stays fresh without a manual refresh. The server only
   recomputes when a source file changed, so polling is cheap. */
function setReportPolling(on) {
  if (on) {
    if (S.reportTimer) return;
    loadReport(false);
    S.reportTimer = setInterval(() => loadReport(false), 5000);
  } else if (S.reportTimer) {
    clearInterval(S.reportTimer); S.reportTimer = null;
  }
}

/* ---------------- person-name Chinese renderings ---------------- */

const NAME_ORIGIN = {
  enwiki: "英文维基跨语言链接", wikidata: "Wikidata 中文标签", zhwiki: "中文维基条目",
  web: "通用搜索（低置信度）", canonical: "经典著作标准译法",
  human: "人工决定", disabled: "已关闭联网查证",
  mock: "离线模拟", not_found: "未查到", error: "查询失败",
  phase_timeout: "整轮超时，保留原文", not_queried: "本轮未查询", none: "—"
};
const NAME_STATUS = { locked: "已核实 · 采用", suggested: "候选 · 低置信度",
                      keep_original: "保留拉丁原名" };

function nameUrl(suffix) {
  return "/api/books/" + encodeURIComponent(S.bookId) + "/names" + (suffix || "");
}
function nameState(text, fail) {
  saveState(text, fail);
  const el = $("nameState");
  if (el) {
    el.textContent = text || "";
    el.className = "savestate" + (fail ? " fail" : (text && text.indexOf("已") === 0 ? " ok" : ""));
  }
}
async function loadNames(silent) {
  if (!S.bookId) {
    S.names = { items: [], total: 0, locked: 0, suggested: 0, keep_original: 0 };
    renderNames();
    return;
  }
  try {
    const r = await api(nameUrl());
    S.names = r;
    renderNames();
    if (!silent) nameState("人名表已载入");
  } catch (e) {
    if (!silent) out("nameResult", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}
function renderNames() {
  const d = S.names || {}, items = d.items || [];
  $("nameMeta").textContent = " 共 " + (d.total || 0) + " 个 · 已核实 " + (d.locked || 0) +
    " · 候选 " + (d.suggested || 0) + " · 保留原文 " + (d.keep_original || 0);
  const hint = "<p class='hint'>留空译法 = 保留拉丁原名；低置信度候选请自行核对人物是否相符，明显不符就清空。改动自动保存，下一轮翻译立即生效。</p>";
  if (!items.length) {
    out("nameBody", hint + "<p class='hint'>尚未记录人名。试译／整书翻译会自动查证，也可点「扫描全书人名」先查一遍。</p>");
    return;
  }
  let html = "<table class='termtable'><thead><tr><th>原文人名</th><th>中文译法（可编辑）</th>" +
    "<th>状态</th><th>来源</th><th>依据</th><th>操作</th></tr></thead><tbody>";
  html += items.map((r) => {
    const st = r.status || "keep_original";
    return "<tr data-name=\"" + esc(r.source) + "\">" +
      "<td class='tsrc'>" + esc(r.source) + "</td>" +
      "<td><input type='text' class='name-target' value=\"" + esc(r.target) + "\" placeholder='留空则保留原文'/></td>" +
      "<td><select class='name-status'>" + Object.keys(NAME_STATUS).map((k) =>
        "<option value='" + k + "'" + (k === st ? " selected" : "") + ">" + NAME_STATUS[k] + "</option>").join("") +
      "</select></td>" +
      "<td>" + esc(NAME_ORIGIN[r.origin] || r.origin || "—") + "</td>" +
      "<td class='src'>" + esc((r.evidence || "").slice(0, 90)) + "</td>" +
      "<td><button class='mini name-requery'>重新查证</button></td></tr>";
  }).join("");
  out("nameBody", hint + html + "</tbody></table>");
  document.querySelectorAll(".name-target").forEach((el) => {
    const src = el.closest("tr").dataset.name;
    el.addEventListener("input", () => later("name-" + src, () => saveNameRow(src, true), 500));
    el.addEventListener("blur", () => later("name-" + src, () => saveNameRow(src, true), 0));
  });
  document.querySelectorAll(".name-status").forEach((el) => {
    const src = el.closest("tr").dataset.name;
    el.addEventListener("change", () => saveNameRow(src, true));
  });
  document.querySelectorAll(".name-requery").forEach((el) => {
    el.onclick = () => requeryName(el.closest("tr").dataset.name);
  });
}
function nameRowPayload(tr) {
  const target = tr.querySelector(".name-target").value.trim();
  let status = tr.querySelector(".name-status").value;
  if (!target) status = "keep_original";
  return { source: tr.dataset.name, target: target, status: status };
}
async function saveNameRow(source, quiet) {
  if (!S.bookId) return;
  const tr = Array.from(document.querySelectorAll("#nameBody tr[data-name]"))
    .find((t) => t.dataset.name === source);
  if (!tr) return;
  const payload = nameRowPayload(tr);
  if (quiet) nameState("保存中…");
  try {
    await post(nameUrl(), { items: [payload] });
    nameState(quiet ? "已自动保存" : "已保存");
    await loadNames(true);
  } catch (e) { nameState("保存失败，请点按钮重试", true); }
}
async function saveNamesAll() {
  if (!S.bookId) return;
  const rows = Array.from(document.querySelectorAll("#nameBody tr[data-name]"))
    .map(nameRowPayload);
  if (!rows.length) { nameState("没有可保存的译法"); return; }
  nameState("保存中…");
  try {
    await post(nameUrl(), { items: rows });
    nameState("已保存");
    await loadNames(true);
    out("nameResult", "<span class='ok'>已保存 " + rows.length + " 条人名译法；人工决定优先于任何联网结果。</span>");
  } catch (e) { nameState("保存失败", true); out("nameResult", "<span class='warn'>" + esc(e.message) + "</span>"); }
}
async function scanNames() {
  if (!S.bookId) return;
  out("nameResult", "正在扫描全书人名并查证中文译名（不会翻译正文）…");
  nameState("查询中…");
  try {
    const r = await post(nameUrl("/scan"), {});
    const st = r.stats || {};
    await loadNames(true);
    out("nameResult", "<span class='ok'>扫描完成：候选 " + (st.candidates || 0) +
      " 个，查询 " + (st.queried || 0) + " 次，命中 " + (st.found || 0) +
      " 个，保留原文 " + (st.keep_original || 0) + " 个，耗时 " + (st.sec || 0) + " 秒。</span> " +
      (st.wiki_available === false ? "维基本次不可达，已改用通用搜索兜底；查不到的一律保留原文。" : ""));
    nameState("已保存");
  } catch (e) {
    nameState("查询失败", true);
    out("nameResult", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}
async function requeryName(source) {
  if (!S.bookId) return;
  nameState("重新查证中…");
  try {
    await post(nameUrl(), { items: [{ source: source }], refresh: true });
    await scanNames();
  } catch (e) { nameState("重新查证失败", true); }
}

/* ---------------- stage 3: source language, text-PDF gate, Calibre ---------------- */

function renderLangNotice() {
  const d = S.langDetection || {}, el = $("langNotice");
  if (!el) return;
  if (!d.suggested || d.suggested === S.sourceLanguage || (d.confidence || 0) < 0.5) {
    el.hidden = true; el.innerHTML = ""; return;
  }
  el.hidden = false;
  el.innerHTML = "导入时检测到本书可能以 <b>" + esc(LANG_LABEL[d.suggested] || d.suggested) +
    "</b> 写成（置信度 " + Math.round((d.confidence || 0) * 100) +
    "%），当前设置仍是 " + esc(LANG_LABEL[S.sourceLanguage] || S.sourceLanguage) +
    "。请自行确认上面的「源语言」；程序不会擅自改写你的选择。";
}

function renderPdfQuality() {
  const card = $("pdfQualityCard"), q = S.pdfQuality || {};
  if (!card) return;
  if (!q || !Object.keys(q).length) { card.hidden = true; return; }
  card.hidden = false;
  const box = $("pdfQualityMsg"), g = q.gibberish || {}, c = q.layout_counts || {};
  box.className = "notice" + (q.blocked ? " warnbox" : "");
  box.hidden = false;
  box.innerHTML = "<b>" + (q.blocked ? "已停止翻译" : "质量检查通过") + "：</b>" +
    esc(q.message || q.reason || "");
  const rows = [
    ["页数 / 文字行", (q.pages || 0) + " / " + fmtNum(q.text_lines || 0)],
    ["可提取字符", fmtNum(q.characters || 0)],
    ["可疑词句比例", Math.round((g.gibberish_ratio || 0) * 100) + "%（阈值 " +
      Math.round((g.threshold || 0.28) * 100) + "%）"],
    ["已修复错误换行", fmtNum(q.repaired_breaks || 0)],
    ["保留的合法无标点换行", fmtNum(q.special_breaks_kept || 0)],
    ["版面分类", "标题 " + (c.heading || 0) + " · 表格 " + (c.table || 0) +
      " · 列表 " + (c.list || 0) + " · 诗歌/短行 " + (c.verse || 0) +
      " · 脚注 " + (c.footnote || 0)]
  ];
  let html = "<div class='statgrid'>" + rows.map((x) =>
    "<div><span>" + esc(x[0]) + "</span><b>" + esc(x[1]) + "</b></div>").join("") + "</div>";
  const samples = g.suspicious_lines || [];
  if (samples.length) {
    html += "<div class='card'><b>疑似识别错误的原文片段（最多 6 条）</b>" +
      samples.map((s) => "<div class='src'>" + esc(s) + "</div>").join("") + "</div>";
  }
  out("pdfQualityStats", html);
}

async function savePdfQuality(quiet) {
  if (!S.bookId) return;
  if (quiet) saveState("保存中…");
  try {
    const r = await post("/api/books/" + encodeURIComponent(S.bookId) + "/pdf-quality", {
      block: $("pdfQualityBlock").checked,
      gibberish_threshold: $("pdfThreshold").value === "" ? 0.28 : Number($("pdfThreshold").value),
      repair_breaks: $("pdfRepairBreaks").checked
    });
    S.pdfQuality = r.quality || S.pdfQuality;
    renderPdfQuality();
    if (quiet) saveState("已自动保存"); else out("calibreOut", "<span class='ok'>" + esc(r.note || "已保存") + "</span>");
  } catch (e) {
    if (quiet) saveState("自动保存失败，请点按钮重试", true);
    else out("calibreOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

async function loadCalibre() {
  if (isMobileLayout()) {
    S.calibre = { status: { installed: false, targets: [] } };
    return;
  }
  try {
    const r = await api("/api/calibre");
    S.calibre = r;
    const st = r.status || {}, installed = !!st.installed;
    if ($("calibrePath") && document.activeElement !== $("calibrePath"))
      $("calibrePath").value = r.path || "";
    const box = $("calibreState");
    if (box) {
      box.hidden = false;
      box.className = "notice" + (installed ? "" : " warnbox");
      box.innerHTML = esc(st.message || "") +
        (installed ? " · 可以选择导出为其他格式。" : " · 只能导出源文件格式，可手动填写安装目录。");
    }
    if ($("calibreMeta")) $("calibreMeta").textContent = installed ? "已安装" : "未安装";
    renderExportFormats();
  } catch (e) {
    if ($("calibreState")) { $("calibreState").hidden = false; $("calibreState").textContent = e.message; }
  }
}

async function saveCalibrePath(quiet) {
  if (quiet) saveState("保存中…");
  try {
    await post("/api/calibre", { path: $("calibrePath").value.trim() });
    await loadCalibre();
    if (quiet) saveState("已自动保存");
    else out("calibreOut", "<span class='ok'>Calibre 路径已保存并重新探测。</span>");
  } catch (e) {
    if (quiet) saveState("自动保存失败，请点按钮重试", true);
    else out("calibreOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

async function detectCalibre() {
  if (isMobileLayout()) return;
  try { await api("/api/calibre", { method: "DELETE" }); } catch (e) { /* ignore */ }
  await loadCalibre();
  out("calibreOut", "<span class='ok'>已清除手动路径并按默认位置重新探测。</span>");
}

function movePill(navId, sliderId, selector) {
  const nav = $(navId), slider = $(sliderId);
  if (!nav || !slider) return;
  const active = nav.querySelector(selector + ".active");
  if (!active || !active.offsetWidth) return;
  const nrect = nav.getBoundingClientRect(), arect = active.getBoundingClientRect();
  slider.style.width = arect.width + "px";
  slider.style.transform = "translateX(" + Math.round(arect.left - nrect.left) + "px)";
}

function movePrepSlider() { movePill("prepSubnav", "prepSlider", ".prep-tab"); }
function moveTermsSlider() { movePill("termsSubnav", "termsSlider", ".terms-tab"); }

function switchPrep(name) {
  if (!["requirements", "template", "trial"].includes(name)) name = "requirements";
  S.prep = name;
  document.querySelectorAll(".prep-tab").forEach((b) =>
    b.classList.toggle("active", b.dataset.prep === name));
  document.querySelectorAll("[data-prep-pane]").forEach((pane) => {
    pane.hidden = pane.dataset.prepPane !== name;
  });
  requestAnimationFrame(movePrepSlider);
  if (name === "trial") { loadChapters(true); loadSpeed(true); }
}

function switchTermsPage(name) {
  if (!["terms", "names"].includes(name)) name = "terms";
  S.termsPage = name;
  document.querySelectorAll(".terms-tab").forEach((b) =>
    b.classList.toggle("active", b.dataset.termsPage === name));
  document.querySelectorAll("[data-terms-pane]").forEach((pane) => {
    pane.hidden = pane.dataset.termsPane !== name;
  });
  requestAnimationFrame(moveTermsSlider);
  if (name === "names") loadNames(true);
}

function switchTab(name) {
  if (name !== "read" && typeof setAiReviewExpanded === "function") setAiReviewExpanded(false);
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  ["source", "settings", "read", "images", "export", "terms"].forEach((n) => {
    const pane = $("tab-" + n);
    pane.hidden = n !== name;
    if (n === name) {
      pane.classList.remove("view-enter");
      void pane.offsetWidth;
      pane.classList.add("view-enter");
    }
  });
  if (name === "source") loadSource();
  if (name === "images") loadImages(false);
  if (name === "export") { setReportPolling(true); loadCalibre(); loadExportLocation(); }
  else setReportPolling(false);
  if (name === "settings") { renderLangNotice(); requestAnimationFrame(movePrepSlider); }
  if (name === "read") {
    loadUnits();
    loadAiReview();
    loadChapters(true);
    if (S.residuesFor !== S.bookId) loadResidues();
    if (S.quickExportReady) showQuickExport(true);
    else refreshQuickExportState();
    refreshReadResumeState();
  }
  if (name === "terms") {
    loadTerms(true); loadMemoryStats(); loadDoubts(true);
    requestAnimationFrame(moveTermsSlider);
  }
}

/* ---------------- stage 2: term concordance ---------------- */

function termUrl(suffix) {
  return "/api/books/" + encodeURIComponent(S.bookId) + "/termbook" + (suffix || "");
}
function termState(text, fail) {
  saveState(text, fail);
  const el = $("termState");
  if (el) {
    el.textContent = text || "";
    el.className = "savestate" + (fail ? " fail" : (text && text.indexOf("已") === 0 ? " ok" : ""));
  }
}
async function loadMemoryStats() {
  try {
    const r = await api("/api/memory");
    $("memoryStats").textContent = "翻译记忆：" + (r.entries || 0) + " 段，来自 " +
      (r.books || 0) + " 本书" + (r.updated_at ? " · " + r.updated_at.slice(0, 16).replace("T", " ") : "");
  } catch (e) { $("memoryStats").textContent = "翻译记忆：读取失败"; }
}

async function rebuildMemory() {
  $("memoryStats").textContent = "翻译记忆：重建中…";
  try {
    const r = await post("/api/memory/rebuild", {});
    $("memoryStats").textContent = "翻译记忆：" + (r.entries || 0) + " 段，来自 " +
      (r.books || 0) + " 本书";
  } catch (e) { $("memoryStats").textContent = "翻译记忆：重建失败"; }
}

async function loadTerms(silent) {
  if (!S.bookId) {
    // No book open yet: still show a clear empty state instead of a blank pane.
    S.terms = { items: [], appendix: "pending", stats: {}, rewrite_report: {} };
    S.coverage = {};
    renderTerms();
    return;
  }
  try {
    const r = await api(termUrl());
    S.terms = r.termbook || { items: [], appendix: "pending", stats: {}, rewrite_report: {} };
    S.coverage = r.coverage || {};
    S.termSupportsAppendix = r.supports_appendix !== false;
    renderTerms();
    if (!silent) termState("术语表已载入");
  } catch (e) {
    if (!silent) out("termResult", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}
/* ---------------- 译后疑点 → 待补词条 ---------------- */

const DOUBT_KIND = {
  untranslated: "疑似整句未译", bracket: "括号文字残留", number: "数字不一致",
  negation: "否定关系疑似", style: "文风用语", rhetoric: "修辞意象"
};
const DOUBT_ORIGIN = {
  book: "本书术语表", dictionary: "模型词典（低置信度）", not_found: "未查到",
  error: "查询失败", none: "尚未查词", human: "人工填写"
};

async function loadDoubts(silent) {
  if (!S.bookId) { S.doubts = []; renderDoubts(); return; }
  try {
    const r = await api(termUrl("/doubts"));
    S.doubts = r.candidates || [];
    renderDoubts();
  } catch (e) { if (!silent) doubtState(e.message, true); }
}

function doubtState(text, fail) {
  const el = $("doubtState");
  if (el) { el.textContent = text || ""; el.className = "savestate" + (fail ? " warn" : ""); }
}

function renderDoubts() {
  const box = $("doubtList");
  if (!box) return;
  const rows = S.doubts || [];
  if (!rows.length) {
    box.innerHTML = "<p class='hint'>还没有待补词条。整书翻译结束后会自动核对疑点，也可点「扫描疑点并查词」。</p>";
    return;
  }
  box.innerHTML = rows.map((d) =>
    "<div class='termrow" + (d.status === 'pending' ? '' : ' decided') + "' data-id='" + esc(d.id) + "'>" +
    "<div class='termfields'>" +
    "<b>" + esc(d.source) + "</b> <span class='tag2'>" + esc(DOUBT_KIND[d.kind] || d.kind) + "</span>" +
    (d.unit_id ? " <span class='muted'>" + esc(d.unit_id) + "</span>" : "") +
    "<div class='hint'>" + esc(DOUBT_ORIGIN[d.origin] || d.origin || '') +
      " · 置信度 " + esc(d.confidence || 'low') +
      (d.note ? " · " + esc(d.note) : "") + "</div>" +
    (d.excerpt ? "<div class='src'>" + esc(d.excerpt) + "</div>" : "") +
    "</div><div class='termedit'>" +
    "<input class='doubt-target' value='" + esc(d.target || '') + "' placeholder='简体中文译法（可留空待定）'/>" +
    "<button class='mini doubt-accept'>" + (d.status === 'pending' ? '采纳' : '已决定') + "</button>" +
    "<button class='mini doubt-ignore'>忽略</button>" +
    "</div></div>").join("");
  box.querySelectorAll(".doubt-accept").forEach((el) => el.onclick = () => {
    const row = el.closest(".termrow"); row.dataset.decision = "accept";
    row.querySelectorAll(".doubt-accept").forEach((x) => x.textContent = "待保存");
  });
  box.querySelectorAll(".doubt-ignore").forEach((el) => el.onclick = () => {
    const row = el.closest(".termrow"); row.dataset.decision = "ignore";
    row.querySelectorAll(".doubt-accept").forEach((x) => x.textContent = "已忽略");
  });
}

async function scanDoubts(useModel) {
  if (!S.bookId) return;
  doubtState("正在核对疑点…");
  try {
    const r = await post(termUrl("/doubts/scan"), { use_model: !!useModel, limit: 60 });
    S.doubts = r.candidates || [];
    renderDoubts();
    doubtState(r.note || "已生成待补词条候选");
    await loadTerms(true);
  } catch (e) { doubtState(e.message, true); }
}

async function saveDoubts() {
  if (!S.bookId) return;
  const items = Array.from(document.querySelectorAll("#doubtList .termrow[data-decision]")).map((row) => ({
    id: row.dataset.id,
    decision: row.dataset.decision,
    target: (row.querySelector(".doubt-target") || {}).value || ""
  }));
  if (!items.length) { doubtState("请先对候选选择「采纳」或「忽略」。", true); return; }
  try {
    const r = await post(termUrl("/doubts"), { items });
    S.doubts = r.candidates || [];
    S.terms = r.termbook || S.terms;
    renderDoubts(); renderTerms();
    doubtState(r.note || "已保存");
  } catch (e) { doubtState(e.message, true); }
}

async function autoScanDoubts(t) {
  if (!S.bookId || !S.lexiconEnabled || !["done", "done_with_errors"].includes(t.state)) return;
  const key = "doubts:" + S.bookId + ":" + (t.finished_at || "");
  if (S.notified[key]) return;
  S.notified[key] = true;
  try {
    const r = await post(termUrl("/doubts/scan"), { use_model: true, limit: 60 });
    S.doubts = r.candidates || [];
    renderDoubts();
    await loadTerms(true);
  } catch (e) { /* never let an optional dictionary step break completion */ }
}

function renderTermsHeader() {
  const data = S.terms || {}, st = data.stats || {}, cov = S.coverage || {};
  const pct = cov.checked_units
    ? " · 译法覆盖率 " + Math.round((cov.ratio || 0) * 100) + "%（" +
      (cov.covered || 0) + "/" + cov.checked_units + " 个已译单元）" : "";
  $("termMeta").textContent = " 共 " + (st.total || 0) + " 条 · 已有译法 " + (st.active || 0) +
    " · 待决定 " + (st.pending || 0) + pct + " · " +
    (data.generated_at ? "生成于 " + data.generated_at + "（" + (data.generated_by || "—") + "）" : "尚未生成");
  const keep = (data.appendix || "pending") === "keep";
  const toggle = $("termAppendixToggle");
  if (toggle) {
    toggle.checked = keep;
    toggle.disabled = !S.termSupportsAppendix;
  }
  const state = $("termAppendixState");
  if (state) {
    state.textContent = S.termSupportsAppendix
      ? (keep ? "是 · 保留在书末" : "否 · 不保留")
      : "当前格式不支持书末附录";
  }
  const warn = $("termPending");
  if (warn) { warn.hidden = true; warn.textContent = ""; }
  renderRewriteWarning();
}

function renderRewriteWarning() {
  const box = $("termRewriteWarn"), btn = $("btnTermsRetranslate");
  const misses = ((S.terms && S.terms.rewrite_report) || {}).unmatched || [];
  if (!box || !btn) return;
  if (!misses.length) {
    box.hidden = true; box.innerHTML = ""; btn.hidden = true;
    return;
  }
  box.hidden = false;
  let html = "<b>⚠ 有 " + misses.length + " 个已译单元没找到旧译法</b>：" +
    "模型可能用了别的说法，字符串替换无法自动修复。可把它们标记为待重译，再用「继续未完成的单元」按新译法重译。";
  html += "<div class='misslist'>" + misses.slice(0, 12).map((m) =>
    "<div><code>" + esc(m.unit_id) + "</code> · " + esc(m.source) +
    "：旧「" + esc(m.old) + "」→ 新「" + esc(m.new) + "」" +
    "<div class='cap'>" + esc(m.preview || "") + "</div></div>").join("") + "</div>";
  if (misses.length > 12) {
    html += "<div class='cap'>其余 " + (misses.length - 12) + " 条已记录在本机项目中。</div>";
  }
  box.innerHTML = html;
  btn.hidden = false;
  btn.textContent = "标记为待重译（" + misses.length + " 个单元）";
}

async function revertTerm(termId) {
  if (!S.bookId || !termId) return;
  termState("保存中…");
  try {
    const r = await post(termUrl("/revert"), { term_id: termId });
    S.terms = r.termbook || S.terms;
    termState("已保存");
    out("termResult", "<span class='ok'>" + esc(r.note || "已撤销") + "</span>");
    renderTerms();
    await loadUnits();
  } catch (e) {
    termState("保存失败（可重试）", true);
    out("termResult", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

async function markRetranslate() {
  if (!S.bookId) return;
  termState("保存中…");
  try {
    const r = await post(termUrl("/retranslate"), { unit_ids: [] });
    S.terms = r.termbook || S.terms;
    termState("已保存");
    out("termResult", "<span class='ok'>" + esc(r.note || "已标记") + "</span>");
    renderTerms();
    await Promise.all([loadUnits(), loadTerms(true)]);
  } catch (e) {
    termState("保存失败（可重试）", true);
    out("termResult", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}
function setTermView(view) {
  const doubts = view === "doubts";
  S.termView = doubts ? "doubts" : "terms";
  $("termViewTermsPane").hidden = doubts;
  $("termViewDoubtsPane").hidden = !doubts;
  $("btnTermViewTerms").classList.toggle("active", !doubts);
  $("btnTermViewDoubts").classList.toggle("active", doubts);
}

function renderTerms() {
  renderTermsHeader();
  const items = (S.terms && S.terms.items) || [];
  if (!items.length) {
    out("termBody", "<div class='cap'>尚未生成术语对照表。首次试译／整书翻译时自动生成，也可点「立即生成术语表」。</div>");
    return;
  }
  let html = "<table class='termtable'><thead><tr><th>原文术语</th><th>简体中文译法（可编辑）</th>" +
    "<th>出现单元</th><th>状态</th><th>操作</th></tr></thead><tbody>";
  items.forEach((it) => {
    html += "<tr><td class='tsrc'>" + esc(it.source) + "</td>" +
      "<td><input type='text' data-term-id='" + esc(it.id) + "' value='" + esc(it.target) +
      "' placeholder='留空表示待人工决定'/></td>" +
      "<td>" + (it.count || 0) + "</td>" +
      "<td><span class='chip " + (it.status === "confirmed" ? "ok2" : (it.status === "pending" ? "warn2" : "")) +
      "'>" + esc(TERM_STATUS[it.status] || it.status) + "</span></td>" +
      "<td>" + ((it.history || []).length >= 2
        ? "<button class='mini' data-revert-id='" + esc(it.id) + "'>撤销本次</button>"
        : "<span class='cap'>—</span>") + "</td></tr>";
  });
  $("termBody").innerHTML = html + "</tbody></table>";
  document.querySelectorAll("#termBody input[data-term-id]").forEach((el) => {
    el.addEventListener("input", () => later("terms", () => saveTerms(true)));
    el.addEventListener("blur", () => later("terms", () => saveTerms(true), 0));
  });
  document.querySelectorAll("#termBody button[data-revert-id]").forEach((el) => {
    el.addEventListener("click", () => revertTerm(el.dataset.revertId));
  });
}
function collectTerms() {
  const items = [];
  document.querySelectorAll("#termBody input[data-term-id]").forEach((el) =>
    items.push({ id: el.dataset.termId, target: el.value.trim() }));
  const toggle = $("termAppendixToggle");
  const desired = toggle && toggle.checked ? "keep" : "drop";
  // Only send the decision when it actually changed; otherwise an autosave
  // could overwrite a just-made appendix choice.
  const appendix = desired !== (S.terms.appendix || "pending") ? desired : "";
  return { items: items, appendix: appendix };
}
async function saveTerms(quiet, redraw) {
  if (!S.bookId) return;
  const payload = collectTerms();
  if (!payload.items.length) return;
  if (quiet) termState("保存中…");
  try {
    const r = await post(termUrl(), payload);
    S.terms = r.termbook || S.terms;
    termState("已保存");
    out("termResult", "<span class='ok'>" + esc(r.note || "已保存") + "</span>" +
      (r.replacements ? " 共替换 " + r.replacements + " 处，涉及 " + r.changed_units + " 个已译单元。" : ""));
    if (redraw) { renderTerms(); await loadTerms(true); }
    else renderTermsHeader();
  } catch (e) {
    termState("保存失败（可重试）", true);
    out("termResult", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}
async function decideTermAppendix(value) {
  if (!S.bookId) return;
  try {
    const r = await post(termUrl("/appendix"), { decision: value });
    S.terms = r.termbook || S.terms;
    termState("已保存");
    renderTermsHeader();
    out("termResult", "<span class='ok'>" + esc(r.note || "已记录决定") + "</span>");
  } catch (e) {
    termState("保存失败（可重试）", true);
    out("termResult", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

/* ---------------- templates / requirement history / reference books ---------------- */

function tplState(text, fail) {
  saveState(text, fail);
  const el = $("tplState");
  if (el) {
    el.textContent = text || "";
    el.className = "savestate" + (fail ? " fail" : (text && text.indexOf("已") === 0 ? " ok" : ""));
  }
}
function tplEdit(id) { return (S.tpl.templates || []).find((x) => x.id === id) || null; }
function refItem(id) { return (S.refs.items || []).find((x) => x.id === id) || null; }
function tplRefPickerHtml(selected, attr) {
  const items = S.refs.items || [];
  if (!items.length) return "<span class='cap'>尚未上传参考中译本。</span>";
  const picked = new Set((selected || []).map(String));
  return items.map((r) =>
    "<label class='check inline'><input type='checkbox' " + attr +
    " value='" + esc(r.id) + "' " + (picked.has(String(r.id)) ? "checked" : "") +
    "/> " + esc(r.name) + "（" + (r.stats.samples || 0) + " 样例）</label>").join("");
}

async function loadTemplates(silent) {
  if (S.tplLoading) return S.tplLoading;
  S.tplLoading = loadTemplatesNow(silent);
  try { return await S.tplLoading; }
  finally { S.tplLoading = null; }
}

async function loadTemplatesNow(silent) {
  try {
    const [lib, refs] = await Promise.all([api("/api/templates"), api("/api/references")]);
    S.tpl = lib || { templates: [], requirements: [], kinds: [] };
    S.refs = refs || { items: [] };
    let bound = { binding: { template_id: "", reference_ids: [] }, template: null, template_text: "", style: {} };
    if (S.bookId) {
      try { bound = await api(bookUrl("/template")); } catch (e) { /* no book open */ }
    }
    S.binding = bound.binding || { template_id: "", reference_ids: [] };
    renderTemplates(bound);
    renderLibList();
    renderLearnTargets();
    if (S.bookId) loadDraft();
    if (!silent) {
      tplState("模板与要求历史已载入");
      out("tplBindOut", "<span class='ok'>已刷新。</span>");
    }
  } catch (e) {
    if (!silent) out("tplBindOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

const LEARN_MERGE_KEY = "et.learn.mergeTarget";

function renderLearnTargets() {
  const el = $("parMergeTarget");
  if (!el) return;
  const remembered = el.value || localStorage.getItem(LEARN_MERGE_KEY) || "";
  const list = (S.tpl && S.tpl.templates) || [];
  el.innerHTML = "<option value=''>请选择已有模板…</option>" + list.map((t) =>
    "<option value='" + esc(t.id) + "'>" + esc(t.name) + " · v" + (t.version || 1) +
    "</option>").join("");
  if ([...el.options].some((o) => o.value === remembered)) el.value = remembered;
  const ref = $("learnReferenceTemplate");
  if (ref) {
    const refRemembered = ref.value || localStorage.getItem("et.learn.referenceTemplate") || "";
    ref.innerHTML = "<option value=''>不参考已有模板</option>" + list.map((t) =>
      "<option value='" + esc(t.id) + "'>" + esc(t.name) + " · v" + (t.version || 1) +
      "</option>").join("");
    if ([...ref.options].some((o) => o.value === refRemembered)) ref.value = refRemembered;
  }
}

function tplLangOf(t) {
  const f = (t && t.fields) || {};
  return {
    src: String((t && t.source_lang) || f.source_lang || ""),
    tgt: String((t && t.target_lang) || f.target_lang || ""),
  };
}

function tplLangBadgeHtml(t) {
  const l = tplLangOf(t);
  const text = (!l.src && !l.tgt) ? "通用" : (langLabel(l.src || "auto") + " → " + langLabel(l.tgt || "auto"));
  return "<span class='tpl-lang-badge'>" + esc(text) + "</span>";
}

function tplMatchesTargetFilter(t, filter) {
  const l = tplLangOf(t);
  if (!filter) return true;
  if (filter === "__universal__") return !l.tgt;
  return l.tgt === filter || !l.tgt;
}

function renderTemplates(bound) {
  const allTemplates = S.tpl.templates || [];
  const filterEl = $("tplTargetFilter");
  const targetFilter = filterEl ? String(filterEl.value || "") : "";
  const list = allTemplates.filter((t) => tplMatchesTargetFilter(t, targetFilter));
  if (filterEl && !filterEl.dataset.bound) {
    filterEl.dataset.bound = "1";
    filterEl.addEventListener("change", () => renderTemplates(S.tplBound || null));
  }
  const bid = S.binding.template_id || "";
  $("tplBindSelect").innerHTML = "<option value=''>不绑定模板</option>" + list.map((t) =>
    "<option value='" + esc(t.id) + "'>" + esc(t.name) + " · " + tplLangBadgeHtml(t) + " · " +
    esc((S.tpl.kinds.find((k) => k.id === t.kind) || {}).label || t.kind) +
    (t.parent ? "（继承）" : "") + (t.enabled ? "" : "（已停用）") + "</option>").join("");
  $("tplBindSelect").value = bid;
  const eff = (bound && bound.template) || null;
  S.tplBound = bound || null;
  $("tplBoundMeta").textContent = eff ? " 当前：" + eff.name : " 未绑定";
  const f = (eff && eff.fields) || {};
  $("tplBoundCard").innerHTML = eff
    ? "<b>" + esc(eff.name) + "</b> · " + esc((eff.chain || []).join(" → ")) +
      " · 版本 v" + eff.version + (eff.enabled ? "" : " · 已停用") +
      "<div class='cap'>固定要求：" + esc(f.custom_instructions || "（无）") + "</div>" +
      "<div class='cap'>模板字段：" + esc(Object.keys(f).join("、") || "无") +
      " · 已归纳方法：" + esc(((bound && bound.style && bound.style.names) || []).join("、") || "无") +
      " · 只读样例 " + ((bound && bound.style && bound.style.sample_count) || 0) + " 条</div>" +
      "<div class='cap'>" + esc((bound && bound.template_text) || "") + "</div>"
    : "<div class='cap'>本书尚未绑定模板，翻译仍按「准备」中的设置执行。</div>";
  $("tplRefChecks").innerHTML = tplRefPickerHtml(S.binding.reference_ids || [], "class='bookref'");
  document.querySelectorAll("#tplRefChecks input.bookref").forEach((el) =>
    el.onchange = () => bindTemplate(false));
  const kindOptions = (S.tpl.kinds || []).map((k) =>
    "<option value='" + esc(k.id) + "'>" + esc(k.label) + "</option>").join("");
  $("tplKind").innerHTML = kindOptions;
  if ($("draftPinKind")) $("draftPinKind").innerHTML = kindOptions;
  $("tplParent").innerHTML = "<option value=''>无 · 顶层模板</option>" + list.map((t) =>
    "<option value='" + esc(t.id) + "'>" + esc(t.name) + "</option>").join("");
  $("tplRefPicker").innerHTML = tplRefPickerHtml(
    (tplEdit(S.tplEditId) || {}).reference_ids || [], "class='tplref'");
  document.querySelectorAll("#tplRefPicker input.tplref").forEach((el) =>
    el.onchange = () => saveTemplateEdit(true));
  renderReqList();
  if (!S.tplEditId && list.length) S.tplEditId = list[0].id;
  fillTplEditor(tplEdit(S.tplEditId));
}

/* ---------------- learned-template/v3 craft & exemplar cards ---------------- */
const CRAFT_DIMENSIONS = ["句法重组", "词性转换", "衔接与断句", "选词与语域",
  "修辞与节奏", "对话与语气", "专名与文化词", "标点习惯"];
const CRAFT_CAPS = { genre_craft: 8, universal_craft: 4, exemplars: 6 };

function craftDimensionOptions(selected) {
  const list = CRAFT_DIMENSIONS.slice();
  const cur = String(selected || "").trim();
  if (cur && list.indexOf(cur) < 0) list.unshift(cur);
  return list.map((d) => "<option value='" + esc(d) + "'" +
    (d === cur ? " selected" : "") + ">" + esc(d) + "</option>").join("");
}

function craftCardHtml(row, i, kind) {
  row = row || {};
  const genre = kind === "genre_craft";
  return "<div class='craft-card' data-kind='" + esc(kind) + "' data-i='" + i + "'>" +
    "<div class='craftrow'>" +
      "<select class='cdim'>" + craftDimensionOptions(row.dimension) + "</select>" +
      "<input type='text' class='ctrigger' maxlength='80' placeholder='触发条件（什么情况下用）' value='" + esc(row.trigger || "") + "'/>" +
      "<button type='button' class='mini cdel'>删除</button>" +
    "</div>" +
    "<input type='text' class='coperation' maxlength='180' placeholder='具体手法（怎么改）' value='" + esc(row.operation || "") + "'/>" +
    "<input type='text' class='cpitfall pitfall-bad' maxlength='120' placeholder='❌ 直译反例（照字面译会怎样）' value='" + esc(row.literal_pitfall || "") + "'/>" +
    (genre ? "<input type='text' class='cwhy' maxlength='120' placeholder='为什么只适用于这个体裁' value='" + esc(row.why_genre_specific || "") + "'/>" : "") +
    "</div>";
}

function exemplarCardHtml(row, i) {
  row = row || {};
  const tag = row.scope_tag === "universal" ? "universal" : "genre";
  return "<div class='exemplar-card' data-i='" + i + "'>" +
    "<div class='craftrow'>" +
      "<select class='escope'>" +
        "<option value='genre'" + (tag === "genre" ? " selected" : "") + ">体裁专属</option>" +
        "<option value='universal'" + (tag === "universal" ? " selected" : "") + ">跨类型通用</option>" +
      "</select>" +
      "<select class='edim'>" + craftDimensionOptions(row.dimension) + "</select>" +
      "<button type='button' class='mini edel'>删除</button>" +
    "</div>" +
    "<input type='text' class='esource' maxlength='160' placeholder='原文' value='" + esc(row.source || "") + "'/>" +
    "<input type='text' class='epitfall pitfall-bad' maxlength='160' placeholder='❌ 常见直译腔' value='" + esc(row.literal_pitfall || "") + "'/>" +
    "<input type='text' class='etarget target-good' maxlength='160' placeholder='✅ 本书译法' value='" + esc(row.target || "") + "'/>" +
    "<input type='text' class='enote' maxlength='100' placeholder='要点（为什么这样译）' value='" + esc(row.note || "") + "'/>" +
    "</div>";
}

function craftListHtml(rows, kind) {
  const list = (rows || []).map((r, i) => craftCardHtml(r, i, kind)).join("");
  return list || "<div class='cap'>还没有技法条目，点右上角「+ 新增技法」添加。</div>";
}

function exemplarListHtml(rows) {
  const list = (rows || []).map((r, i) => exemplarCardHtml(r, i)).join("");
  return list || "<div class='cap'>还没有对照范例，点右上角「+ 新增对照范例」添加。</div>";
}

function bindCraftCards(containerId, kind, onChange) {
  const box = $(containerId);
  if (!box) return;
  box.querySelectorAll(".craft-card button.cdel").forEach((el) => {
    el.onclick = () => {
      const card = el.closest(".craft-card");
      if (card) card.remove();
      if (onChange) onChange();
    };
  });
}

function bindExemplarCards(containerId, onChange) {
  const box = $(containerId);
  if (!box) return;
  box.querySelectorAll(".exemplar-card button.edel").forEach((el) => {
    el.onclick = () => {
      const card = el.closest(".exemplar-card");
      if (card) card.remove();
      if (onChange) onChange();
    };
  });
}

function addCraftCard(containerId, kind, onChange) {
  const box = $(containerId);
  if (!box) return;
  const count = box.querySelectorAll(".craft-card").length;
  if (count >= (CRAFT_CAPS[kind] || 8)) {
    out("parOut", "<span class='warn'>最多 " + (CRAFT_CAPS[kind] || 8) + " 条技法。</span>");
    return;
  }
  if (!box.querySelector(".craft-card")) box.innerHTML = "";
  box.insertAdjacentHTML("beforeend", craftCardHtml({}, count, kind));
  bindCraftCards(containerId, kind, onChange);
  const inputs = box.querySelectorAll(".craft-card:last-child input");
  if (inputs.length) inputs[0].focus();
}

function addExemplarCard(containerId, onChange) {
  const box = $(containerId);
  if (!box) return;
  const count = box.querySelectorAll(".exemplar-card").length;
  if (count >= CRAFT_CAPS.exemplars) {
    out("parOut", "<span class='warn'>最多 " + CRAFT_CAPS.exemplars + " 条对照范例。</span>");
    return;
  }
  if (!box.querySelector(".exemplar-card")) box.innerHTML = "";
  box.insertAdjacentHTML("beforeend", exemplarCardHtml({}, count));
  bindExemplarCards(containerId, onChange);
  const inputs = box.querySelectorAll(".exemplar-card:last-child input");
  if (inputs.length) inputs[0].focus();
}

function collectCraftCards(containerId, kind) {
  const box = $(containerId);
  if (!box) return [];
  const rows = [];
  box.querySelectorAll(".craft-card").forEach((card) => {
    const val = (sel) => {
      const el = card.querySelector(sel);
      return el ? String(el.value || "").trim() : "";
    };
    const row = {
      dimension: val(".cdim") || "句法重组",
      trigger: val(".ctrigger").slice(0, 80),
      operation: val(".coperation").slice(0, 180),
      literal_pitfall: val(".cpitfall").slice(0, 120),
    };
    if (kind === "genre_craft") row.why_genre_specific = val(".cwhy").slice(0, 120);
    if (!row.trigger && !row.operation) return;
    rows.push(row);
  });
  return rows.slice(0, CRAFT_CAPS[kind] || 8);
}

function collectExemplarCards(containerId) {
  const box = $(containerId);
  if (!box) return [];
  const rows = [];
  box.querySelectorAll(".exemplar-card").forEach((card) => {
    const val = (sel) => {
      const el = card.querySelector(sel);
      return el ? String(el.value || "").trim() : "";
    };
    const row = {
      scope_tag: val(".escope") === "universal" ? "universal" : "genre",
      dimension: val(".edim") || "句法重组",
      source: val(".esource").slice(0, 160),
      literal_pitfall: val(".epitfall").slice(0, 160),
      target: val(".etarget").slice(0, 160),
      note: val(".enote").slice(0, 100),
    };
    if (!row.source && !row.target) return;
    rows.push(row);
  });
  return rows.slice(0, CRAFT_CAPS.exemplars);
}

function renderQualityWarn(id, text) {
  const el = $(id);
  if (!el) return;
  const msg = String(text || "").trim();
  el.textContent = msg ? "⚠ " + msg : "";
  el.hidden = !msg;
}

function renderCraftBlock(prefix, profile) {
  profile = profile || {};
  if ($(prefix + "Genre")) $(prefix + "Genre").value = profile.genre || "";
  if ($(prefix + "Scope")) $(prefix + "Scope").value = profile.scope || "";
  renderQualityWarn(prefix + "QualityWarn", profile.quality_warning);
  if ($(prefix + "GenreCraft")) {
    $(prefix + "GenreCraft").innerHTML = craftListHtml(profile.genre_craft, "genre_craft");
    bindCraftCards(prefix + "GenreCraft", "genre_craft");
  }
  if ($(prefix + "UniversalCraft")) {
    $(prefix + "UniversalCraft").innerHTML = craftListHtml(profile.universal_craft, "universal_craft");
    bindCraftCards(prefix + "UniversalCraft", "universal_craft");
  }
  if ($(prefix + "Exemplars")) {
    $(prefix + "Exemplars").innerHTML = exemplarListHtml(profile.exemplars);
    bindExemplarCards(prefix + "Exemplars");
  }
}

function collectCraftBlock(prefix) {
  const res = {};
  if ($(prefix + "Genre")) res.genre = String($(prefix + "Genre").value || "").trim().slice(0, 40);
  if ($(prefix + "Scope")) res.scope = String($(prefix + "Scope").value || "").trim().slice(0, 200);
  if ($(prefix + "GenreCraft")) res.genre_craft = collectCraftCards(prefix + "GenreCraft", "genre_craft");
  if ($(prefix + "UniversalCraft")) res.universal_craft = collectCraftCards(prefix + "UniversalCraft", "universal_craft");
  if ($(prefix + "Exemplars")) res.exemplars = collectExemplarCards(prefix + "Exemplars");
  return res;
}

function bindCraftAddButtons(prefix, onChange) {
  const g = $(prefix + "GenreCraftAdd");
  if (g) g.onclick = () => addCraftCard(prefix + "GenreCraft", "genre_craft", onChange);
  const u = $(prefix + "UniversalCraftAdd");
  if (u) u.onclick = () => addCraftCard(prefix + "UniversalCraft", "universal_craft", onChange);
  const e = $(prefix + "ExemplarAdd");
  if (e) e.onclick = () => addExemplarCard(prefix + "Exemplars", onChange);
}

function studioCraftChanged() {
  if (!STUDIO.session) return;
  later("studiocraft", () => saveStudioDetails(true));
}

function tplCraftChanged() {
  if (S.tplEditLoading) return;
  later("tplcraft", () => saveTemplateEdit(true));
}

function fillTplEditor(t) {
  S.tplEditLoading = true;
  t = t || {};
  const f = t.fields || {}, eff = t.effective || {};
  $("tplEditMeta").textContent = t.id ? " " + t.name + " · v" + t.version : " 新模板";
  $("tplName").value = t.name || "";
  $("tplKind").value = t.kind || "custom";
  $("tplParent").value = t.parent || "";
  $("tplTags").value = (t.tags || []).join(", ");
  $("tplNotes").value = t.notes || "";
  const learned = t.learned_books || [];
  $("tplLearnedBooks").innerHTML = "已学习用过的书：" + (learned.length
    ? learned.map((x) => "《" + esc(x.name || "") + "》" +
        (x.original && x.original !== x.name ? "（原版：" + esc(x.original) + "）" : "") +
        (x.learned_by === "model" ? "（模型归纳）" : "")).join("；")
    : "暂无记录（从模板编辑器保存后会记录）");
  $("tplCustom").value = f.custom_instructions || "";
  $("tplCustom").placeholder = f.custom_instructions !== undefined ? ""
    : (eff.custom_instructions ? "继承母模板：" + eff.custom_instructions.slice(0, 80) : "留空表示不设置");
  $("tplCustomClear").checked = f.custom_instructions === "";
  $("tplStyle").value = f.style === undefined ? "" : f.style;
  $("tplSyntax").value = f.syntax_mode === undefined ? "" : f.syntax_mode;
  $("tplRhetoric").value = f.rhetoric === undefined ? "" : f.rhetoric;
  $("tplRecall").value = f.recall_sensitivity === undefined ? "" : f.recall_sensitivity;
  $("tplAnnot").value = f.annotation_per_paragraph === undefined ? "" : String(!!f.annotation_per_paragraph);
  $("tplNames").value = f.annotate_person_names === undefined ? "" : String(!!f.annotate_person_names);
  $("tplPoints").value = f.points_per_chapter === undefined ? "" : f.points_per_chapter;
  $("tplRatio").value = f.key_sentence_ratio === undefined ? "" : f.key_sentence_ratio;
  renderTplGlossary(f.glossary || []);
  renderCraftBlock("tpl", f.learned_profile || {});
  bindCraftAddButtons("tpl", tplCraftChanged);
  $("tplEnabled").checked = t.enabled !== false;
  // Stage 3: cross-template recall opt-in. Custom/new templates default to
  // true; builtin tpl-* bases default to false when the field is absent.
  const allowCross = t.allow_cross_recall === undefined
    ? !/^tpl-/.test(String(t.id || "")) : !!t.allow_cross_recall;
  $("tplAllowCrossRecall").checked = allowCross;
  $("tplRefPicker").innerHTML = tplRefPickerHtml(t.reference_ids || [], "class='tplref'");
  document.querySelectorAll("#tplRefPicker input.tplref").forEach((el) =>
    el.onchange = () => saveTemplateEdit(true));
  S.tplEditLoading = false;
  const undo = $("btnTplUndo");
  if (undo) undo.hidden = !((t.history || []).length);
}

function newTemplate(asChild) {
  const parent = asChild ? S.tplEditId : "";
  const base = asChild ? (tplEdit(S.tplEditId) || {}) : {};
  S.tplEditId = "";
  fillTplEditor({ name: asChild ? (base.name || "新模板") + " · 细化" : "",
                  kind: asChild ? "author" : "custom", parent: parent,
                  fields: {}, effective: base.effective || {},
                  reference_ids: [], enabled: true, tags: [], notes: "", version: 0 });
  $("tplName").focus();
  $("tplEditMeta").textContent = asChild
    ? " 新建子模板 · 继承 " + (base.name || "") : " 新模板";
  out("tplEditOut", asChild
    ? "<span class='ok'>已建立子模板草稿：只填写需要覆盖的字段，其余自动继承母模板。</span>"
    : "<span class='ok'>已新建空白模板草稿。</span>");
}

function fillTplMergeOptions() {
  const source = $("tplMergeSource"), target = $("tplMergeTarget");
  if (!source || !target) return;
  const list = (S.tpl && S.tpl.templates) || [];
  const opts = list.map((t) => "<option value='" + esc(t.id) + "'>" +
    esc(t.name) + " · v" + (t.version || 1) + "</option>").join("");
  const oldSource = source.value, oldTarget = target.value;
  source.innerHTML = opts || "<option value=''>没有模板</option>";
  target.innerHTML = opts || "<option value=''>没有模板</option>";
  if ([...source.options].some((o) => o.value === oldSource)) source.value = oldSource;
  else if (S.tplEditId && [...source.options].some((o) => o.value === S.tplEditId)) source.value = S.tplEditId;
  if ([...target.options].some((o) => o.value === oldTarget)) target.value = oldTarget;
  if (!target.value || target.value === source.value) {
    const other = list.find((t) => t.id !== source.value);
    if (other) target.value = other.id;
  }
}

function openTplMergeBox() {
  fillTplMergeOptions();
  $("tplMergeBox").hidden = false;
  $("tplMergeBox").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function confirmTplMerge() {
  const source = $("tplMergeSource").value;
  const target = $("tplMergeTarget").value;
  if (!source || !target) { tplState("请选择源模板和目标模板", true); return; }
  if (source === target) { tplState("源模板和目标模板不能相同", true); return; }
  $("btnTplMergeConfirm").disabled = true;
  try {
    if (S.tplEditId) await saveTemplateEdit(true);
    const r = await post("/api/templates/merge", { source_id: source, target_id: target });
    out("tplEditOut", "<span class='ok'>已合并到《" +
      esc((r.template || {}).name || "目标模板") + "》；源模板仍保留，可继续合并到其他模板。</span>");
    $("tplMergeBox").hidden = true;
    await loadTemplates(true);
    renderLibList();
    await loadQueue();
  } catch (e) {
    out("tplEditOut", "<span class='warn'>合并失败：" + esc(e.message) + "</span>");
  } finally {
    $("btnTplMergeConfirm").disabled = false;
  }
}

async function undoTemplateEdit() {
  if (!S.tplEditId) return;
  if (!await showAppConfirm("撤销模板修改",
    "会恢复到上一次保存之前的名称与字段。", "撤销保存")) return;
  try {
    await post("/api/templates/" + encodeURIComponent(S.tplEditId) + "/undo", {});
    out("tplEditOut", "<span class='ok'>已撤销上一次保存，模板已恢复到上一版本。</span>");
    await loadTemplates(true);
    S.tplEditId = S.tplEditId || "";
    fillTplEditor(tplEdit(S.tplEditId));
  } catch (e) {
    out("tplEditOut", "<span class='warn'>撤销失败：" + esc(e.message) + "</span>");
  }
}

async function deleteCurrentTemplate() {
  if (!S.tplEditId) { out("tplEditOut", "<span class='warn'>当前是未保存的草稿，无需删除。</span>"); return; }
  const current = tplEdit(S.tplEditId) || {};
  if (!await showAppConfirm(
    "删除模板",
    "将永久删除模板《" + (current.name || "未命名") + "》。\n引用它的书籍会自动取消绑定，无法撤销。",
    "删除模板")) return;
  try {
    await api("/api/templates/" + encodeURIComponent(S.tplEditId), { method: "DELETE" });
    S.tplEditId = "";
    out("tplEditOut", "<span class='ok'>模板已删除，引用它的书籍已自动取消绑定。</span>");
    await loadTemplates(true);
  } catch (e) { out("tplEditOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

function collectTplPayload() {
  const fields = {};
  const put = (key, value) => { if (value !== "") fields[key] = value; };
  put("style", $("tplStyle").value);
  put("syntax_mode", $("tplSyntax").value);
  put("rhetoric", $("tplRhetoric").value);
  put("recall_sensitivity", $("tplRecall").value);
  if ($("tplAnnot").value !== "") fields.annotation_per_paragraph = $("tplAnnot").value === "true";
  if ($("tplNames").value !== "") fields.annotate_person_names = $("tplNames").value === "true";
  put("points_per_chapter", $("tplPoints").value === "" ? "" : Number($("tplPoints").value));
  put("key_sentence_ratio", $("tplRatio").value === "" ? "" : Number($("tplRatio").value));
  const text = $("tplCustom").value;
  if (text.trim()) fields.custom_instructions = text;
  else if ($("tplCustomClear").checked) fields.custom_instructions = "";
  const rows = collectTplGlossary();
  if (rows.length) fields.glossary = rows;
  const current = tplEdit(S.tplEditId);
  const baseProfile = (current && current.fields && current.fields.learned_profile) || {};
  const craft = collectCraftBlock("tpl");
  const learnedProfile = Object.assign({}, baseProfile, craft, {
    schema: "learned-template/v3",
  });
  if (!learnedProfile.signals) learnedProfile.signals = {};
  if (!learnedProfile.provenance) learnedProfile.provenance = {};
  fields.learned_profile = learnedProfile;
  return {
    id: S.tplEditId, name: $("tplName").value.trim(), kind: $("tplKind").value,
    parent: $("tplParent").value, tags: $("tplTags").value, notes: $("tplNotes").value,
    fields: fields, enabled: $("tplEnabled").checked,
    allow_cross_recall: $("tplAllowCrossRecall").checked,
    reference_ids: Array.from(document.querySelectorAll("#tplRefPicker input.tplref:checked"))
      .map((x) => x.value)
  };
}

async function saveTemplateEdit(quiet) {
  if (S.tplEditLoading) return;
  const payload = collectTplPayload();
  if (!payload.name) { if (!quiet) tplState("请先填写模板名称", true); return; }
  if (quiet) tplState("保存中…");
  try {
    const r = await post("/api/templates", payload);
    S.tplEditId = r.id;
    if (!quiet) {
      out("tplEditOut", "<span class='ok'>已保存模板「" + esc(payload.name) + "」（v" +
        ((r.template || {}).version || 1) + "）。</span>");
    }
    tplState("已自动保存");
    // A quiet autosave must not re-render the form: that would move the caret
    // while the user is still typing. Explicit saves refresh the whole view.
    if (!quiet) await loadTemplates(true);
  } catch (e) {
    tplState("保存失败（可重试）", true);
    out("tplEditOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

async function bindTemplate(applyFields, unbind) {
  if (!S.bookId) { out("tplBindOut", "<span class='warn'>请先打开一本书。</span>"); return; }
  const ids = Array.from(document.querySelectorAll("#tplRefChecks input.bookref:checked"))
    .map((x) => x.value);
  tplState("保存中…");
  try {
    const r = await post(bookUrl("/template"), {
      template_id: unbind ? "" : $("tplBindSelect").value,
      reference_ids: unbind ? [] : ids, apply_fields: !!applyFields
    });
    S.binding = { template_id: r.binding.template_id, reference_ids: r.binding.reference_ids };
    tplState("已保存");
    out("tplBindOut", "<span class='ok'>" +
      (unbind ? "已取消绑定" : "已绑定 " + esc((r.template || {}).name || "无模板")) +
      (applyFields ? "，模板字段已套用到本书设置" : "") + "。</span>");
    if (applyFields) await api(bookUrl("/settings"));
    await loadTemplates(true);
  } catch (e) {
    tplState("保存失败（可重试）", true);
    out("tplBindOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

function renderReqList() {
  const items = S.tpl.requirements || [];
  if (!items.length) {
    out("reqList", "<div class='cap'>还没有保存过翻译要求。到「准备」填写附加要求并点保存，或点上方按钮保存当前要求。</div>");
    return;
  }
  $("reqList").innerHTML = items.slice().reverse().map((r) =>
    "<div class='reqcard'><div><b>" + esc(r.title || "未命名要求") + "</b> " +
    "<span class='cap'>· " + esc(r.at || "") + " · 使用 " + (r.uses || 1) + " 次</span></div>" +
    "<div class='txt'>" + esc(r.text) + "</div>" +
    "<div class='cap'>当时设置：" + esc(Object.keys(r.settings || {}).join("、") || "—") + "</div>" +
    "<div class='actions'><button class='mini' data-req-load='" + esc(r.id) + "'>载入到本书</button>" +
    "<button class='mini' data-req-tpl='" + esc(r.id) + "'>固定为模板</button>" +
    "<button class='mini' data-req-del='" + esc(r.id) + "'>删除</button></div></div>").join("");
  document.querySelectorAll("#reqList [data-req-load]").forEach((b) =>
    b.onclick = () => loadRequirement(b.dataset.reqLoad));
  document.querySelectorAll("#reqList [data-req-tpl]").forEach((b) =>
    b.onclick = () => promoteRequirement(b.dataset.reqTpl));
  document.querySelectorAll("#reqList [data-req-del]").forEach((b) =>
    b.onclick = () => deleteRequirement(b.dataset.reqDel));
}

async function saveRequirement() {
  const text = $("draftCustom").value.trim();
  if (!text) { out("reqOut", "<span class='warn'>「准备」里的用户附加要求为空。</span>"); return; }
  try {
    const r = await post("/api/requirements", { text: text, book_id: S.bookId, title: "" });
    out("reqOut", "<span class='ok'>" + esc(r.note || "已保存该要求到历史") + "</span>");
    await loadTemplates(true);
  } catch (e) { out("reqOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}
async function loadRequirement(id) {
  const r = (S.tpl.requirements || []).find((x) => x.id === id);
  if (!r) return;
  $("draftCustom").value = r.text;
  const s = r.settings || {};
  if (s.style) $("draftStyle").value = s.style;
  if (s.syntax_mode) $("draftSyntax").value = s.syntax_mode;
  if (s.rhetoric) $("draftRhetoric").value = s.rhetoric;
  if (s.recall_sensitivity) $("draftRecall").value = s.recall_sensitivity;
  if (typeof s.annotation_per_paragraph === "boolean") $("draftAnnot").checked = s.annotation_per_paragraph;
  if (typeof s.annotate_person_names === "boolean") $("draftNames").checked = s.annotate_person_names;
  if (Array.isArray(s.glossary)) {
    $("draftGlossary").value = s.glossary.map((g) => g.source + " => " + g.target).join("\n");
  }
  await saveDraft(true);
  await saveSettings(true, false);
  out("reqOut", "<span class='ok'>已载入到本书的「准备」并保存。</span>");
  switchTab("settings");
}
async function promoteRequirement(id) {
  try {
    const r = await post("/api/requirements/" + encodeURIComponent(id) + "/template",
      { name: "", kind: "custom", parent: "" });
    S.tplEditId = r.id;
    out("reqOut", "<span class='ok'>已固定为模板，可在右侧继续细化或指定母模板。</span>");
    await loadTemplates(true);
  } catch (e) { out("reqOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}
async function deleteRequirement(id) {
  try {
    await api("/api/requirements/" + encodeURIComponent(id), { method: "DELETE" });
    await loadTemplates(true);
    out("reqOut", "<span class='ok'>已删除该条历史。</span>");
  } catch (e) { out("reqOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

/* ---------------- template studio + book-local draft ---------------- */

const STUDIO = { session: null, method: [], avoid: [], glossary: [], notes: "",
                 genre: "", scope: "", quality_warning: "",
                 genre_craft: [], universal_craft: [], exemplars: [],
                 lastSavedTemplateId: "" };

function lines(text) {
  return (text || "").split("\n").map((x) => x.trim()).filter(Boolean);
}

function tplGlossaryRowHtml(row) {
  row = row || {};
  const forbidden = (row.forbidden || []).join("，");
  return "<tr>" +
    "<td><input type='text' class='gsrc' value='" + esc(row.source || "") + "' placeholder='原文'/></td>" +
    "<td><input type='text' class='gtgt' value='" + esc(row.target || "") + "' placeholder='译法'/></td>" +
    "<td><input type='text' class='gforbid' value='" + esc(forbidden) + "' placeholder='可选，逗号分隔'/></td>" +
    "<td><button type='button' class='mini gdel'>删除</button></td></tr>";
}

function bindGlossaryRows() {
  document.querySelectorAll("#tplGlossaryBody button.gdel").forEach((el) => {
    el.onclick = () => {
      el.closest("tr").remove();
      updateGlossaryCount();
      if (!S.tplEditLoading) later("tpledit", () => saveTemplateEdit(true));
    };
  });
  document.querySelectorAll("#tplGlossaryBody input").forEach((el) => {
    el.oninput = () => {
      if (!S.tplEditLoading) later("tpledit", () => saveTemplateEdit(true));
    };
    el.onblur = () => {
      if (!S.tplEditLoading) later("tpledit", () => saveTemplateEdit(true), 0);
    };
  });
}

function updateGlossaryCount() {
  const count = document.querySelectorAll("#tplGlossaryBody tr").length;
  if ($("tplGlossaryCount")) $("tplGlossaryCount").textContent = count ? "（" + count + " 条）" : "（空）";
}

function renderTplGlossary(rows) {
  const body = $("tplGlossaryBody");
  if (!body) return;
  body.innerHTML = (rows && rows.length ? rows : [{}]).map(tplGlossaryRowHtml).join("");
  updateGlossaryCount();
  bindGlossaryRows();
}

function collectTplGlossary() {
  const rows = [];
  document.querySelectorAll("#tplGlossaryBody tr").forEach((tr) => {
    const source = (tr.querySelector(".gsrc").value || "").trim();
    const target = (tr.querySelector(".gtgt").value || "").trim();
    const forbidden = (tr.querySelector(".gforbid").value || "")
      .split(/[,，]/).map((x) => x.trim()).filter(Boolean);
    if (source && target) rows.push({ source, target, forbidden });
  });
  return rows;
}

function addTplGlossaryRow() {
  $("tplGlossaryBody").insertAdjacentHTML("beforeend", tplGlossaryRowHtml({}));
  updateGlossaryCount();
  bindGlossaryRows();
  const inputs = document.querySelectorAll("#tplGlossaryBody tr:last-child input");
  if (inputs.length) inputs[0].focus();
}

function toggleTplGlossary() {
  const wrap = $("tplGlossaryWrap");
  if (!wrap) return;
  wrap.hidden = !wrap.hidden;
  $("btnTplGlossaryToggle").textContent = wrap.hidden ? "展开" : "收起";
}

function syncStudioTemplateSelect() {
  const select = $("studioTemplateSelect");
  if (!select) return;
  const list = (S.tpl && S.tpl.templates) || [];
  select.innerHTML = list.map((t) =>
    "<option value='" + esc(t.id) + "'>" + esc(t.name) + " · v" + (t.version || 1) +
    (t.enabled ? "" : "（停用）") + "</option>").join("");
  if (S.tplEditId) select.value = S.tplEditId;
  select.onchange = () => {
    S.tplEditId = select.value;
    fillTplEditor(tplEdit(S.tplEditId));
    renderLibList();
  };
}

function renderLibList() {
  const list = (S.tpl && S.tpl.templates) || [];
  $("libList").innerHTML = list.length ? list.map((t) =>
    "<div class='reqitem tpl-item" + (t.id === S.tplEditId ? " active" : "") +
    "' draggable='true' data-id='" + esc(t.id) + "'>" +
    "<span class='drag-grip' title='拖动排序' aria-hidden='true'>⋮⋮</span>" +
    "<b>" + esc(t.name) + "</b><div class='cap'>" +
    esc((S.tpl.kinds.find((k) => k.id === t.kind) || {}).label || t.kind) +
    (t.parent ? " · 继承" : "") + " · v" + (t.version || 1) +
    ((t.learned_books || []).length ? " · 已学习 " + (t.learned_books || []).length + " 本" : "") +
    (t.enabled ? "" : " · 已停用") + "</div></div>").join("")
    : "<div class='cap'>还没有模板。用右侧「新建空白模板」开始。</div>";
  const items = Array.from(document.querySelectorAll("#libList .reqitem"));
  items.forEach((el) => {
    el.onclick = () => {
      if (Date.now() < (S.dragTplClickUntil || 0)) return;
      S.tplEditId = el.dataset.id;
      fillTplEditor(tplEdit(S.tplEditId));
      renderLibList();
    };
    el.addEventListener("dragstart", (event) => {
      if (!el.dataset.id) return;
      S.dragTplId = el.dataset.id;
      S.dragTplClickUntil = Date.now() + 400;
      el.classList.add("dragging");
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", el.dataset.id);
      }
    });
    el.addEventListener("dragend", () => {
      S.dragTplId = "";
      S.dragTplClickUntil = Date.now() + 250;
      el.classList.remove("dragging");
      document.querySelectorAll("#libList .drag-over").forEach((x) => x.classList.remove("drag-over"));
    });
    el.addEventListener("dragover", (event) => {
      if (!S.dragTplId || S.dragTplId === el.dataset.id) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
      document.querySelectorAll("#libList .drag-over").forEach((x) => x.classList.remove("drag-over"));
      el.classList.add("drag-over");
    });
    el.addEventListener("dragleave", () => el.classList.remove("drag-over"));
    el.addEventListener("drop", async (event) => {
      event.preventDefault();
      event.stopPropagation();
      const from = S.dragTplId;
      const to = el.dataset.id;
      S.dragTplId = "";
      el.classList.remove("drag-over");
      if (!from || !to || from === to) return;
      const next = (S.tpl.templates || []).slice();
      const fi = next.findIndex((x) => x.id === from);
      const ti = next.findIndex((x) => x.id === to);
      if (fi < 0 || ti < 0) return;
      const [moved] = next.splice(fi, 1);
      next.splice(ti, 0, moved);
      S.tpl.templates = next;
      renderLibList();
      await persistTemplateOrder();
    });
  });
  syncStudioTemplateSelect();
}

async function persistTemplateOrder() {
  try {
    await post("/api/templates/reorder", { ids: (S.tpl.templates || []).map((t) => t.id) });
    tplState("模板顺序已保存");
  } catch (e) {
    out("libOut", "<span class='warn'>保存模板顺序失败：" + esc(e.message) + "</span>");
    await loadTemplates(true);
  }
}

async function loadStudio() {
  await loadTemplates(true);
  const [projectRes, sessionRes] = await Promise.allSettled([
    api("/api/projects"), api("/api/template-studio")]);
  if (projectRes.status === "fulfilled") {
    const projects = projectRes.value;
    S.projects = projects.items || projects || [];
    $("parBook").innerHTML = "<option value=''>不借用</option>" + (S.projects || []).map((p) =>
      "<option value='" + esc(p.book_id) + "'>" + esc(p.title || p.book_id) + "</option>").join("");
  }
  if (sessionRes.status === "fulfilled") {
    const r = sessionRes.value;
    S.sessions = r.items || [];
    $("studioSessions").innerHTML = S.sessions.length ? S.sessions.map((x) =>
      "<div class='reqitem' data-sid='" + esc(x.id) + "'><b>" + esc(x.name || "未命名") +
      "</b><div class='cap'>" + esc(x.original || "未提供原版书") + " · 配对 " +
      (x.pairs || 0) + " 段 · " + esc(x.learned_by || "") + "</div>" +
      "<button type='button' class='mini session-del' data-del='" + esc(x.id) + "'>删除</button></div>").join("")
      : "<div class='cap'>还没有分析记录。</div>";
    document.querySelectorAll("#studioSessions .reqitem").forEach((el) => {
      el.onclick = () => openSession(el.dataset.sid);
    });
    document.querySelectorAll("#studioSessions .session-del").forEach((btn) => {
      btn.onclick = async (event) => {
        event.stopPropagation();
        const sid = btn.dataset.del;
        const row = S.sessions.find((x) => x.id === sid) || {};
        if (!await showAppConfirm("删除分析记录",
          "将永久删除分析记录「" + (row.name || "未命名") + "」，无法撤销。",
          "删除记录")) return;
        btn.disabled = true;
        try {
          await api("/api/template-studio/" + encodeURIComponent(sid), { method: "DELETE" });
          if (STUDIO.session && STUDIO.session.id === sid) {
            STUDIO.session = null;
            $("parSummary").innerHTML = ""; $("parDiffs").innerHTML = "";
            $("parMethodList").innerHTML = ""; $("parGlossaryList").innerHTML = "";
            $("parMethod").value = ""; $("parGlossary").value = "";
          }
          out("libOut", "<span class='ok'>已删除分析记录。</span>");
          await loadStudio();
        } catch (e) {
          out("libOut", "<span class='warn'>" + esc(e.message) + "</span>");
          btn.disabled = false;
        }
      };
    });
  } else {
    out("libOut", "<span class='warn'>" + esc(sessionRes.reason && sessionRes.reason.message || "读取分析记录失败") + "</span>");
  }
}

function parseGlossaryText(text) {
  return lines(text).map((line) => {
    const parts = line.split("=>");
    if (parts.length < 2) return null;
    const source = (parts[0] || "").trim();
    const target = (parts[1] || "").trim();
    return source && target ? { source, target } : null;
  }).filter(Boolean);
}

function renderStudio() {
  const s = STUDIO.session;
  if (!s) return;
  const st = s.stats || {};
  $("parSessionMeta").textContent = " 会话 " + s.id;
  $("parName").value = s.name || $("parName").value;
  $("parMethod").value = (STUDIO.method || []).join("\n");
  $("parAvoid").value = (STUDIO.avoid || []).join("\n");
  $("parGlossary").value = (STUDIO.glossary || []).map((g) => g.source + " => " + g.target).join("\n");
  $("parNotes").value = STUDIO.notes || "";
  renderCraftBlock("par", {
    genre: STUDIO.genre, scope: STUDIO.scope,
    quality_warning: STUDIO.quality_warning,
    genre_craft: STUDIO.genre_craft, universal_craft: STUDIO.universal_craft,
    exemplars: STUDIO.exemplars,
  });
  bindCraftAddButtons("par", studioCraftChanged);
  const methodList = (STUDIO.method || []).map((m, i) =>
    "<div class='methoditem'><span>" + esc(m) + "</span>" +
    "<button class='mini del' data-kind='method' data-i='" + i + "'>删除</button></div>").join("");
  $("parMethodList").innerHTML = methodList || "<div class='cap'>还没有方法要点。</div>";
  const glossList = (STUDIO.glossary || []).map((g, i) =>
    "<div class='methoditem'><span>" + esc(g.source) + " → " + esc(g.target) + "</span>" +
    "<button class='mini del' data-kind='glossary' data-i='" + i + "'>删除</button></div>").join("");
  $("parGlossaryList").innerHTML = glossList || "";
  document.querySelectorAll("#parMethodList button.del, #parGlossaryList button.del").forEach((el) => {
    el.onclick = () => {
      const kind = el.dataset.kind;
      const i = Number(el.dataset.i);
      if (kind === "method") STUDIO.method.splice(i, 1);
      else STUDIO.glossary.splice(i, 1);
      renderStudio();
    };
  });
  const diffs = s.differences || [];
  const books = s.books || [];
  const voiceStats = s.voice_stats || {};
  const voiceLabels = { author: "作者", quoted: "作者引文", translator: "译者",
    editor: "编者", publisher: "出版方", unknown: "未能判断" };
  const summary = s.kind === "category"
    ? ("批量：成功 " + (st.books || books.filter((b) => !b.error).length) + " 本" +
       (st.failed ? "、失败 " + st.failed + " 本" : "") + "，共配对 " + (s.pairs_total || 0) + " 段")
    : ("已配对 " + (s.pairs_total || 0) + " 段（高 " + (st.high || 0) + "、中 " +
       (st.medium || 0) + "、低 " + (st.low || 0) + "；作者正文配对 " +
       (st.author_pairs || 0) + "）");
  const voiceLine = Object.keys(voiceStats).length
    ? "；内容归属：" + Object.keys(voiceStats).map((k) =>
        (voiceLabels[k] || k) + " " + voiceStats[k]).join("、")
    : "";
  const samplingLine = st.source_paragraphs
    ? "；抽样 " + (st.sampled_paragraphs || 0) + "/" + st.source_paragraphs + " 段"
    : "";
  const sig = s.signals || {};
  const signalLine = sig.pairs
    ? "；样本统计 " + sig.pairs + " 组：句数比 " + sig.sentence_ratio +
      "，平均句长 " + sig.avg_target_sentence_chars + " 字"
    : "";
  const levelLine = st.learning_level
    ? "；学习深度：" + (LEARN_LEVEL_LABEL[st.learning_level] || st.learning_level)
    : "";
  const lr = s.local_review || {};
  const localLine = lr.enabled
    ? "；本地预检：" + (lr.pairs || 0) + " 对，耗时 " +
      (lr.elapsed == null ? "—" : lr.elapsed + "s") + "，疑点 " +
      ((lr.flags || []).length) + "，术语候选 " + ((lr.terms || []).length)
    : "";
  $("parSummary").innerHTML = "<span class='ok'>" + esc(summary) + esc(voiceLine) +
    esc(samplingLine) + esc(signalLine) + esc(levelLine) + esc(localLine) +
    "；学习方法：" + esc(s.learned_by || "") + "。</span>" +
    (books.length ? "<div class='cap'>" + books.map((b) => esc(b.name || "") +
      (b.error ? "（失败：" + esc(b.error) + "）" : "（配对 " + ((b.stats || {}).pairs || 0) +
      " 段，排除非作者 " + (b.excluded_count || 0) + " 段）")).join("；") + "</div>" : "");
  const localFlags = lr.flags || [];
  const localTerms = lr.terms || [];
  const localNames = lr.names || [];
  const localPost = lr.postcheck || {};
  const localIssues = localPost.issues || [];
  const localErrors = (lr.errors || []).concat(localPost.errors || []);
  const localHtml = lr.enabled
    ? "<details class='excluded-fold'><summary>本地模型预检（" +
      (lr.pairs || 0) + " 对）</summary><div class='excluded-list'>" +
      (localFlags.length ? localFlags.map((x) =>
        "<div class='diffitem ex'><b>" + esc(x.ref || "") + " · " + esc(x.issue || "") +
        "</b><div class='cap'>" + esc(x.severity || "") +
        (x.reason ? "：" + esc(x.reason) : "") + "</div></div>").join("")
        : "<div class='cap'>未发现明显配对疑点。</div>") +
      (localTerms.length ? "<div class='cap'>术语候选：" + localTerms.map((x) =>
        esc((x.source || "") + " => " + (x.target || ""))).join("；") + "</div>" : "") +
      (localNames.length ? "<div class='cap'>专名候选：" + localNames.map((x) =>
        esc((x.source || "") + " => " + (x.target || ""))).join("；") + "</div>" : "") +
      (localIssues.length ? "<div class='cap'>本地复核：</div>" + localIssues.map((x) =>
        "<div class='diffitem ex'><b>方法 M" + esc(x.method || "") + " · " +
        esc(x.severity || "") + "</b><div class='cap'>" + esc(x.issue || "") +
        (x.evidence ? "（样本 " + esc(x.evidence) + "）" : "") + "</div></div>").join("")
        : "") +
      (localPost.skipped ? "<div class='cap'>" + esc(localPost.skipped) + "</div>" : "") +
      (localErrors.length ? "<div class='cap warn'>" + esc(localErrors.join("；")) + "</div>" : "") +
      "</div></details>"
    : "";
  const excluded = s.excluded || [];
  const excludedHtml = excluded.length
    ? "<details class='excluded-fold'><summary>已排除的非作者内容（" + excluded.length +
      " 项，不参与学习）</summary><div class='excluded-list'>" + excluded.map((x) =>
        "<div class='diffitem ex'><b>" + esc(voiceLabels[x.voice] || x.voice) +
        (x.side === "source" ? " · 原文侧" : " · 译文侧") + "</b>" +
        "<div class='cap'>" + esc((x.reason || "") + "：" + (x.excerpt || "")) + "</div></div>").join("") +
      "</div></details>"
    : "";
  $("parDiffs").innerHTML = localHtml + excludedHtml + (diffs.length
    ? "<h3>版本差异（不计入译法）</h3>" + diffs.map((d) => {
        const label = d.kind === "source_only" ? "原版有、中译本没有"
          : d.kind === "target_only" ? "中译本多出"
          : d.kind === "length_outlier" ? "长度差异异常（可能删改或扩写）" : d.kind;
        return "<div class='diffitem'><b>" + esc(label) + " · " + (d.count || 1) + " 段</b>" +
          "<div class='cap'>" + esc((d.excerpt || "").slice(0, 160)) + "</div>" +
          (d.target_excerpt ? "<div class='cap'>译文：" + esc(d.target_excerpt.slice(0, 120)) + "</div>" : "") +
          "</div>";
      }).join("")
    : (excludedHtml ? "" : "<div class='cap'>未检测到明显的版本差异；仍建议抽查配对是否对得上。</div>"));
  const samples = s.samples || [];
  $("parSamples").innerHTML = samples.length
    ? "<h3>学习所依据的成对样本（前 " + samples.length + " 段，只读）</h3>" +
      samples.map((x) => "<div class='sampleitem'><div class='cap'>原文：" +
        esc((x.source || "").slice(0, 120)) + "</div><div>译文：" +
        esc((x.target || "").slice(0, 120)) + "</div></div>").join("")
    : "<div class='cap'>还没有成对样本。</div>";
  fillDraftKindsAndParents();
}

function fillDraftKindsAndParents() {
  const kinds = (S.tpl && S.tpl.kinds) || [];
  $("parKind").innerHTML = kinds.map((k) => "<option value='" + esc(k.id) + "'>" + esc(k.label) + "</option>").join("");
  $("draftPinKind").innerHTML = kinds.map((k) => "<option value='" + esc(k.id) + "'>" + esc(k.label) + "</option>").join("");
  const list = (S.tpl && S.tpl.templates) || [];
  $("parParent").innerHTML = "<option value=''>无 · 顶层模板</option>" + list.map((t) =>
    "<option value='" + esc(t.id) + "'>" + esc(t.name) + "</option>").join("");
  const s = STUDIO.session;
  if (s) {
    $("parKind").value = s.kind || "custom";
    $("parParent").value = s.parent || "";
  }
}

function applySession(s) {
  STUDIO.session = s;
  STUDIO.lastSavedTemplateId = "";
  syncUndoSaveButton();
  renderLearnTargets();
  STUDIO.method = (s.method || []).slice();
  STUDIO.avoid = (s.avoid || []).slice();
  STUDIO.glossary = (s.glossary || []).slice();
  STUDIO.notes = s.notes || "";
  STUDIO.genre = s.genre || "";
  STUDIO.scope = s.scope || "";
  STUDIO.quality_warning = s.quality_warning || "";
  STUDIO.genre_craft = (s.genre_craft || []).slice();
  STUDIO.universal_craft = (s.universal_craft || []).slice();
  STUDIO.exemplars = (s.exemplars || []).slice();
  renderStudio();
}

async function openSession(sid) {
  try {
    const s = await api("/api/template-studio/" + encodeURIComponent(sid));
    applySession(s);
    out("parOut", "<span class='ok'>已载入上次的分析结果，可继续删改。</span>");
  } catch (e) { out("parOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

const LEARN = { refs: [], origs: [] };
const LEARN_LEVEL_LABEL = { quick: "快速抽样", standard: "标准抽样", deep: "深度整本" };
const LEARN_EXTS = [".epub", ".docx", ".html", ".htm", ".xhtml", ".txt",
                    ".text", ".md", ".markdown", ".mdown", ".pdf"];
const LEARN_DB_NAME = "ebook-translator-learn-staging";
const LEARN_DB_STORE = "files";
let learnDbPromise = null;
let learnOrder = 0;

function learnIsEbook(file) {
  const name = String((file && file.name) || "").toLowerCase();
  return LEARN_EXTS.some((ext) => name.endsWith(ext));
}

function learnNewId() {
  return "lf-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8);
}

function learnDbOpen() {
  if (learnDbPromise) return learnDbPromise;
  learnDbPromise = new Promise((resolve, reject) => {
    if (!window.indexedDB) { reject(new Error("浏览器不支持持久列表")); return; }
    const req = indexedDB.open(LEARN_DB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(LEARN_DB_STORE)) {
        db.createObjectStore(LEARN_DB_STORE, { keyPath: "id" });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error("无法打开持久列表"));
  });
  return learnDbPromise;
}

async function learnDbAll() {
  const db = await learnDbOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(LEARN_DB_STORE, "readonly");
    const req = tx.objectStore(LEARN_DB_STORE).getAll();
    req.onsuccess = () => resolve(req.result || []);
    req.onerror = () => reject(req.error);
  });
}

async function learnDbPut(record) {
  try {
    const db = await learnDbOpen();
    await new Promise((resolve, reject) => {
      const tx = db.transaction(LEARN_DB_STORE, "readwrite");
      tx.objectStore(LEARN_DB_STORE).put(record);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  } catch (e) { /* the in-memory list still works this session */ }
}

async function learnDbDelete(id) {
  if (!id) return;
  try {
    const db = await learnDbOpen();
    await new Promise((resolve) => {
      const tx = db.transaction(LEARN_DB_STORE, "readwrite");
      tx.objectStore(LEARN_DB_STORE).delete(id);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
  } catch (e) { /* ignore */ }
}

async function learnDbClear(kind) {
  try {
    const db = await learnDbOpen();
    const records = await learnDbAll();
    await new Promise((resolve) => {
      const tx = db.transaction(LEARN_DB_STORE, "readwrite");
      const store = tx.objectStore(LEARN_DB_STORE);
      records.filter((x) => x.kind === kind).forEach((x) => store.delete(x.id));
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
  } catch (e) { /* ignore */ }
}

async function restoreLearnStaging() {
  try {
    const rows = await learnDbAll();
    rows.sort((a, b) => (Number(a.order) || 0) - (Number(b.order) || 0));
    for (const row of rows) {
      if (!row || !row.kind || !row.file) continue;
      const kind = row.kind === "origs" ? "origs" : "refs";
      const file = new File([row.file], row.name || "未命名电子书", {
        type: row.type || "", lastModified: row.lastModified || Date.now(),
      });
      file._learnId = row.id;
      if (!LEARN[kind].some((x) => sameLearnFile(x, file))) LEARN[kind].push(file);
    }
    renderLearnFiles();
    renderLearnEstimate();
  } catch (e) { /* no persistent list available */ }
}

function setupLearnDrop() {
  document.querySelectorAll(".learn-col").forEach((col) => {
    const kind = col.dataset.kind === "origs" ? "origs" : "refs";
    const on = (e) => { e.preventDefault(); e.stopPropagation(); };
    col.addEventListener("dragenter", (e) => { on(e); col.classList.add("drop-hover"); });
    col.addEventListener("dragover", (e) => { on(e); e.dataTransfer.dropEffect = "copy"; col.classList.add("drop-hover"); });
    col.addEventListener("dragleave", (e) => {
      if (!col.contains(e.relatedTarget)) col.classList.remove("drop-hover");
    });
    col.addEventListener("drop", (e) => {
      on(e);
      col.classList.remove("drop-hover");
      const all = [...(e.dataTransfer.files || [])];
      const accepted = all.filter(learnIsEbook);
      if (accepted.length) addLearnFiles(kind, accepted);
      if (accepted.length !== all.length) {
        $("learnMeta").textContent = "已忽略 " + (all.length - accepted.length) + " 个不支持的文件";
      }
    });
  });
}

function fmtDuration(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 60) return s + " 秒";
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m + " 分" + (r ? " " + r + " 秒" : "");
}

function fmtTokens(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  return v >= 10000 ? (v / 10000).toFixed(1) + " 万" : String(v);
}

function renderLearnFiles() {
  const box = $("learnFiles");
  if (!box) return;
  const refs = LEARN.refs, origs = LEARN.origs;
  box.hidden = false;
  $("learnRefCount").textContent = refs.length + " 本";
  $("learnOrigCount").textContent = origs.length + " 本";
  const list = (files, kind) => files.length
    ? files.map((f, i) =>
        "<div class='learn-file' title='" + esc(f.name) + "'>" +
        "<span>" + esc(f.name) + "</span>" +
        "<button class='learn-x' type='button' data-kind='" + kind + "' data-i='" + i +
        "' title='从本组移除'>×</button></div>").join("")
    : "<div class='learn-empty'>拖拽电子书到此，或点上方「选择文件」</div>";
  $("learnRefList").innerHTML = list(refs, "refs");
  $("learnOrigList").innerHTML = list(origs, "origs");
  box.querySelectorAll(".learn-x").forEach((el) => {
    el.onclick = (e) => {
      e.stopPropagation();
      const kind = el.dataset.kind;
      const file = LEARN[kind].splice(Number(el.dataset.i), 1)[0];
      if (file && file._learnId) learnDbDelete(file._learnId);
      renderLearnFiles();
      renderLearnEstimate();
    };
  });
  $("btnLearnRefClear").onclick = () => {
    LEARN.refs = []; $("learnRefs").value = "";
    learnDbClear("refs");
    renderLearnFiles(); renderLearnEstimate();
  };
  $("btnLearnOrigClear").onclick = () => {
    LEARN.origs = []; $("learnOrigs").value = "";
    learnDbClear("origs");
    renderLearnFiles(); renderLearnEstimate();
  };
}

function sameLearnFile(a, b) {
  return a.name === b.name && a.size === b.size && a.lastModified === b.lastModified;
}

function addLearnFiles(kind, files) {
  const target = LEARN[kind];
  let changed = false;
  for (const file of files) {
    if (target.some((x) => sameLearnFile(x, file))) continue;
    const id = learnNewId();
    file._learnId = id;
    target.push(file);
    changed = true;
    learnDbPut({
      id, kind, order: Date.now() * 1000 + (learnOrder++),
      name: file.name, size: file.size, lastModified: file.lastModified,
      type: file.type, file,
    });
  }
  if (changed) {
    renderLearnFiles();
    renderLearnEstimate();
  }
}

function onLearnFiles(kind) {
  const input = $(kind === "refs" ? "learnRefs" : "learnOrigs");
  addLearnFiles(kind, [...input.files]);
  input.value = "";
}

function renderLearnEstimate() {
  const box = $("learnEstimate");
  if (!box) return;
  const files = [...LEARN.refs, ...LEARN.origs];
  if (!files.length) { box.hidden = true; box.innerHTML = ""; return; }
  const bytes = files.reduce((sum, f) => sum + (f.size || 0), 0);
  const chars = Math.max(0, bytes / 1.7);
  const pairs = Math.min(320, Math.round(chars / 900));
  const useModel = $("learnUseModel").checked;
  const level = ($("learnLevel") && $("learnLevel").value) || "standard";
  const sampleCap = level === "quick" ? 8 : (level === "deep" ? 1200 : 32);
  const modelPairs = Math.min(pairs, sampleCap);
  const modelCalls = level === "deep" ? Math.max(1, Math.ceil(modelPairs / 40)) : 1;
  const localSeconds = 3 + chars / 80000 + pairs * 0.06;
  const seconds = localSeconds + (useModel ? modelCalls * 6 + modelPairs * 0.20 : 0);
  const tokens = useModel ? Math.round(modelPairs * 600) : 0;
  box.hidden = false;
  box.innerHTML = "本组粗略预估（" + esc(LEARN_LEVEL_LABEL[level] || level) + "）：约 <b>" +
    fmtDuration(seconds) + "</b> · " +
    (useModel ? "约 <b>" + fmtTokens(tokens) + " tokens</b>" : "本地归纳，不消耗模型 token") +
    "<span class='muted'>（加入待办后按实际提取段数重新估算）</span>";
}

async function loadQueue() {
  try {
    const r = await api("/api/template-studio/queue");
    const items = r.items || [];
    const signature = JSON.stringify(items);
    S.queueItems = items;
    renderStatusBar();
    $("queueMeta").textContent = items.length ? " " + items.length + " 项" : " 暂无任务";
    if (signature === S.queueSignature && S.queueRendered) return;
    S.queueSignature = signature;
    S.queueRendered = true;
    $("queueList").innerHTML = items.length ? items.map((j) => {
      const status = ({ draft: "待开始", queued: "排队中", running: "学习中",
        done: "已完成", failed: "失败", cancelled: "已取消" })[j.status] || j.status;
      const est = j.estimate || {};
      const pendingEstimate = ["draft", "queued", "running"].includes(j.status);
      const estText = (j.status === "done" && j.elapsed)
        ? "实际 " + fmtDuration(j.elapsed)
        : (pendingEstimate
          ? (est.seconds
            ? "预计 " + fmtDuration(est.seconds) + " · " +
              (est.use_model ? "约 " + fmtTokens(est.tokens) + " tokens" : "本地归纳，0 tokens")
            : "预计时间待估算")
          : "");
      const actual = "";
      const timingLine = estText ? "<div class='cap'>" + estText + actual + "</div>" : "";
      const error = j.error ? "<div class='cap warn'>" + esc(j.error) + "</div>" : "";
      const shortName = (name) => (name || "").replace(/^[ro]\d{3}-/, "").replace(/^\d{9,}-/, "");
      const fileLine = (j.groups || []).map((g) => {
        const refs = (g.references || []).map(shortName).join("、") || "无";
        const origs = (g.originals || []).map(shortName).join("、");
        return "中：" + refs + (origs ? " ／ 原：" + origs : "（仅中译本）");
      }).join("；");
      const tplName = ((S.tpl && S.tpl.templates) || []).find(
        (x) => x.id === (j.merged_template_id || j.target_template_id)) || {};
      const targetLine = j.merged_template_id
        ? " · 已合并到《" + esc(tplName.name || j.merged_template_id) + "》"
        : (j.target_template_id
          ? (j.status === "done" ? " · 待合并到《" : " · 完成后合并到《") +
            esc(tplName.name || j.target_template_id) + "》"
          : "");
      const mergeError = j.merge_error
        ? "<div class='cap warn'>合并失败：" + esc(j.merge_error) + "</div>" : "";
      const pct = Math.max(0, Math.min(100, Number(j.progress) || 0));
      const progress = (j.status === "draft" || j.status === "running" || j.status === "queued")
        ? "<div class='qprogress'><div style='width:" + (j.status === "running" ? pct : 0) + "%'></div></div>" +
          "<div class='cap'>" + esc(j.stage || (j.status === "running" ? "学习中" : "等待开始")) +
          " " + (j.status === "running" ? pct : 0) + "%</div>"
        : (j.status === "done" ? "<div class='qprogress done'><div style='width:100%'></div></div>" : "");
      const deleteBtn = "<button class='mini qdelete' type='button'>删除</button>";
      let actions = "";
      if (j.status === "draft") actions = deleteBtn;
      else if (j.status === "queued" || j.status === "running")
        actions = "<button class='mini qcancel' type='button'>" +
          (j.status === "running" ? "取消当前学习" : "取消") + "</button>";
      else if (j.status === "done")
        actions = "<button class='mini qopen' type='button'>查看结果</button>" +
          "<button class='mini qmergepick' type='button'>合并到模板</button>" + deleteBtn;
      else if (j.status === "failed")
        actions = "<button class='mini qretry' type='button'>重试</button>" + deleteBtn;
      else if (j.status === "cancelled") actions = deleteBtn;
      return "<div class='reqitem qitem' data-id='" + esc(j.id) + "'>" +
        "<b>" + esc(j.name || "未命名待办") + "</b> <span class='tag2'>" + status + "</span>" +
        timingLine +
        "<div class='cap'>" + (j.groups || []).length + " 组 · " +
          (j.use_model ? "模型归纳" : "本地归纳") + " · " +
          esc(LEARN_LEVEL_LABEL[j.learn_level] || j.learn_level || "标准抽样") + targetLine + "</div>" +
        (j.instruction ? "<div class='cap qfocus'>学习重点：" + esc(j.instruction) + "</div>" : "") +
        "<div class='cap qfiles'>" + esc(fileLine) + "</div>" +
        progress + error + mergeError +
        "<div class='row wrap'>" + actions + "</div></div>";
    }).join("") : "<div class='cap'>暂无待办。选择一组文件后点「加入待办」；只选中译本也可以。</div>";
    $("queueList").querySelectorAll(".qcancel").forEach((el) => {
      el.onclick = async (e) => {
        e.stopPropagation();
        try { await api("/api/template-studio/queue/" + encodeURIComponent(el.closest(".qitem").dataset.id), { method: "DELETE" }); await loadQueue(); }
        catch (err) { out("queueOut", "<span class='warn'>" + esc(err.message) + "</span>"); }
      };
    });
    $("queueList").querySelectorAll(".qretry").forEach((el) => {
      el.onclick = async (e) => {
        e.stopPropagation();
        try { await api("/api/template-studio/queue/" + encodeURIComponent(el.closest(".qitem").dataset.id) + "/retry", { method: "POST" }); await loadQueue(); }
        catch (err) { out("queueOut", "<span class='warn'>" + esc(err.message) + "</span>"); }
      };
    });
    $("queueList").querySelectorAll(".qdelete").forEach((el) => {
      el.onclick = async (e) => {
        e.stopPropagation();
        if (typeof showAppConfirm === "function" &&
            !await showAppConfirm("删除待办", "从待办队列移除这一条记录？不会删除已经生成的分析结果。", "删除")) return;
        el.disabled = true;
        try {
          await api("/api/template-studio/queue/" +
            encodeURIComponent(el.closest(".qitem").dataset.id) + "/record",
            { method: "DELETE" });
          await loadQueue();
        } catch (err) {
          el.disabled = false;
          out("queueOut", "<span class='warn'>" + esc(err.message) + "</span>");
        }
      };
    });
    $("queueList").querySelectorAll(".qopen").forEach((el) => {
      el.onclick = (e) => {
        e.stopPropagation();
        const item = items.find((x) => x.id === el.closest(".qitem").dataset.id);
        if (item && item.session_id) openSession(item.session_id);
        if (item && item.merged_template_id) loadTemplates(true);
      };
    });
    $("queueList").querySelectorAll(".qmergepick").forEach((el) => {
      el.onclick = async (e) => {
        e.stopPropagation();
        const item = items.find((x) => x.id === el.closest(".qitem").dataset.id);
        if (!item || !item.session_id) return;
        await openSession(item.session_id);
        $("parMergeTarget").focus();
        out("parOut", "<span class='ok'>请在「学习结果合并到」中选择模板，再点「进行合并」；合并后结果会保留，可继续合并到其他模板。</span>");
      };
    });
  } catch (e) {
    $("queueMeta").textContent = " 读取失败";
  }
}

function parMergeStatus(html, bad) {
  const el = $("parMergeOut");
  if (!el) return;
  el.innerHTML = html || "";
  el.className = "out" + (bad ? " warn" : "");
  try { el.scrollIntoView({ block: "nearest", behavior: "smooth" }); } catch (e) { }
}

async function mergeStudioSession() {
  if (!STUDIO.session) {
    parMergeStatus("<span class='warn'>请先在上方分析记录中打开一条学习结果，再进行合并。</span>", true);
    return;
  }
  const target = $("parMergeTarget").value || "";
  if (!target) {
    parMergeStatus("<span class='warn'>请先选择「学习结果合并到」的目标模板。</span>", true);
    $("parMergeTarget").focus();
    return;
  }
  localStorage.setItem(LEARN_MERGE_KEY, target);
  parMergeStatus("<span class='ok'>正在读取合并预览…</span>", false);
  try {
    await saveStudioDetails(true);
    await showMergePreview(STUDIO.session.id, target);
  } catch (e) {
    parMergeStatus("<span class='warn'>合并准备失败：" + esc(e.message) + "</span>", true);
  }
}

async function showMergePreview(sessionId, templateId) {
  const box = $("mergePreview");
  box.hidden = false;
  box.innerHTML = "正在生成合并预览…";
  try { box.scrollIntoView({ block: "nearest", behavior: "smooth" }); } catch (e) { }
  try {
    const p = await api("/api/template-studio/" + encodeURIComponent(sessionId) +
      "/merge-preview?template_id=" + encodeURIComponent(templateId));
    const list = (rows, fmt) => rows.length
      ? "<ul class='merge-list'>" + rows.slice(0, 20).map((x) =>
          "<li>" + fmt(x) + "</li>").join("") + "</ul>"
      : "<div class='cap'>无</div>";
    box.innerHTML = "<b>合并预览 → 《" + esc(p.template_name || templateId) + "》</b>" +
      "<div class='cap'>将追加 " + (p.counts?.methods || 0) + " 条方法、" +
      (p.counts?.terms || 0) + " 条术语、" + (p.counts?.books || 0) +
      " 本学习书目；" + (p.counts?.conflicts || 0) + " 条术语冲突（保留既有）。</div>" +
      "<b>新增方法</b>" + list(p.method_added || [], (x) => esc(x)) +
      "<b>新增术语</b>" + list(p.terms_added || [], (x) =>
        esc(x.source) + " → " + esc(x.target)) +
      ((p.terms_conflict || []).length
        ? "<b>术语冲突（保留既有）</b>" + list(p.terms_conflict, (x) =>
          esc(x.source) + "：既有「" + esc(x.existing) + "」，本次「" + esc(x.learned) + "」") : "") +
      "<b>学习书目</b>" + list(p.books_added || [], (x) => "《" + esc(x.name) + "》") +
      "<div class='row wrap'><button id='btnMergeConfirm' class='btn primary'>确认合并</button>" +
      "<button id='btnMergeCancel' class='btn'>取消</button></div>";
    $("btnMergeCancel").onclick = () => { box.hidden = true; box.innerHTML = ""; };
    $("btnMergeConfirm").onclick = async () => {
      $("btnMergeConfirm").disabled = true;
      try {
        await post("/api/template-studio/" + encodeURIComponent(sessionId) + "/merge",
          { template_id: templateId });
        box.hidden = true; box.innerHTML = "";
        parMergeStatus("<span class='ok'>已合并到模板。</span>", false);
        out("queueOut", "<span class='ok'>已合并到模板。</span>");
        await loadTemplates(true);
        await loadQueue();
      } catch (e) {
        box.innerHTML += "<div class='warn'>合并失败：" + esc(e.message) + "</div>";
      }
    };
  } catch (e) {
    box.innerHTML = "<span class='warn'>预览失败：" + esc(e.message) + "</span>";
    parMergeStatus("<span class='warn'>预览失败：" + esc(e.message) + "</span>", true);
  }
}

async function addLearnJob() {
  if (!LEARN.refs.length) {
    out("parOut", "<span class='warn'>请先选择至少一本中译本。</span>");
    return;
  }
  const bookId = $("parBook").value || "";
  const fd = new FormData();
  for (const file of LEARN.refs) fd.append("references", file);
  for (const file of LEARN.origs) fd.append("originals", file);
  fd.append("groups", JSON.stringify([{
    references: LEARN.refs.map((_, i) => i),
    originals: LEARN.origs.map((_, i) => i),
  }]));
  const idx = ($("queueList").querySelectorAll(".qitem").length || 0) + 1;
  fd.append("name", $("parName").value.trim() || ("待办 " + idx));
  fd.append("book_id", bookId);
  const _refSrc = ($("refSourceLang") && $("refSourceLang").value) || "";
  const _refTgt = ($("refTargetLang") && $("refTargetLang").value) || "";
  if (_refSrc && _refSrc !== "auto") fd.append("source_lang", _refSrc);
  if (_refTgt && _refTgt !== "auto") fd.append("target_lang", _refTgt);

  fd.append("use_model", $("learnUseModel").checked ? "true" : "false");
  fd.append("learn_level", ($("learnLevel") && $("learnLevel").value) || "standard");
  fd.append("instruction", ($("learnFocus") && $("learnFocus").value.trim()) || "");
  fd.append("reference_template_id", ($("learnReferenceTemplate") && $("learnReferenceTemplate").value) || "");
  fd.append("autostart", "false");
  $("learnMeta").textContent = "入队中…";
  try {
    const r = await api("/api/template-studio/queue", { method: "POST", body: fd });
    const est = (r.job || {}).estimate || {};
    const label = est.seconds
      ? "预计 " + fmtDuration(est.seconds) + " · " +
        (est.use_model ? "约 " + fmtTokens(est.tokens) + " tokens" : "本地归纳，0 tokens")
      : "预计时间待估算";
    out("queueOut", "<span class='ok'>已加入待办：" + esc(label) +
      "。继续选择文件可再添加，全部完成后点「开始学习」。</span>");
    $("learnMeta").textContent = "已加入 " + (r.job && r.job.name ? r.job.name : "待办");
    $("learnRefs").value = ""; $("learnOrigs").value = "";
    renderLearnFiles(); renderLearnEstimate();
    await loadQueue();
  } catch (e) {
    $("learnMeta").textContent = "失败";
    out("parOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

async function startLearnQueue() {
  try {
    const fd = new FormData();
    fd.append("instruction", ($("learnFocus") && $("learnFocus").value.trim()) || "");
    fd.append("reference_template_id", ($("learnReferenceTemplate") && $("learnReferenceTemplate").value) || "");
    await api("/api/template-studio/queue/start", { method: "POST", body: fd });
    out("queueOut", "<span class='ok'>已开始按顺序学习待办队列。</span>");
    await loadQueue();
  } catch (e) {
    out("queueOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

function studioDetails() {
  const craft = collectCraftBlock("par");
  return {
    method: lines($("parMethod").value),
    avoid: lines($("parAvoid").value),
    notes: $("parNotes").value,
    glossary: parseGlossaryText($("parGlossary").value),
    genre: craft.genre || "",
    scope: craft.scope || "",
    genre_craft: craft.genre_craft || [],
    universal_craft: craft.universal_craft || [],
    exemplars: craft.exemplars || [],
  };
}

async function saveStudioDetails(silent) {
  if (!STUDIO.session) return;
  const d = studioDetails();
  try {
    const r = await post("/api/template-studio/" + encodeURIComponent(STUDIO.session.id), d);
    STUDIO.session = r.session || STUDIO.session;
    STUDIO.method = d.method; STUDIO.avoid = d.avoid;
    STUDIO.glossary = d.glossary; STUDIO.notes = d.notes;
    STUDIO.genre = d.genre; STUDIO.scope = d.scope;
    STUDIO.genre_craft = d.genre_craft; STUDIO.universal_craft = d.universal_craft;
    STUDIO.exemplars = d.exemplars;
    STUDIO.quality_warning = STUDIO.session.quality_warning || STUDIO.quality_warning || "";
    if (!silent) out("parOut", "<span class='ok'>修改已保存。</span>");
  } catch (e) { out("parOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

function syncUndoSaveButton() {
  const btn = $("btnParUndoSave");
  if (btn) btn.hidden = !STUDIO.lastSavedTemplateId;
}

async function undoStudioTemplateSave() {
  const id = STUDIO.lastSavedTemplateId;
  if (!id) return;
  if (!await showAppConfirm("撤销新模板",
    "将删除刚才保存的新模板；已绑定它的书籍需要先解绑。", "撤销保存")) return;
  try {
    await api("/api/templates/" + encodeURIComponent(id), { method: "DELETE" });
    STUDIO.lastSavedTemplateId = "";
    syncUndoSaveButton();
    out("parOut", "<span class='ok'>已撤销刚才的保存，刚创建的模板已删除。</span>");
    await loadTemplates(true);
    renderLibList();
    await loadStudio();
    await loadQueue();
  } catch (e) {
    out("parOut", "<span class='warn'>撤销失败：" + esc(e.message) + "</span>");
  }
}

async function runLocalReview() {
  if (!STUDIO.session) { out("parOut", "<span class='warn'>请先打开一份学习结果。</span>"); return; }
  const btn = $("btnParLocalReview");
  if (btn) btn.disabled = true;
  try {
    await saveStudioDetails(true);
    const r = await post("/api/template-studio/" +
      encodeURIComponent(STUDIO.session.id) + "/local-review", {});
    STUDIO.session.local_review = r.local_review || STUDIO.session.local_review || {};
    renderStudio();
    const post = (STUDIO.session.local_review || {}).postcheck || {};
    out("parOut", "<span class='ok'>本地复核完成：发现 " +
      ((post.issues || []).length) + " 条疑点。</span>");
  } catch (e) {
    out("parOut", "<span class='warn'>本地复核失败：" + esc(e.message) + "</span>");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function saveStudioTemplate() {
  if (!STUDIO.session) { out("parOut", "<span class='warn'>请先分析一份书稿。</span>"); return; }
  await saveStudioDetails(true);
  const payload = {
    name: $("parName").value.trim(),
    kind: $("parKind").value,
    parent: $("parParent").value,
    reference_id: (STUDIO.session.origin || {}).reference_id || "",
  };
  try {
    const r = await post("/api/template-studio/" + encodeURIComponent(STUDIO.session.id) + "/save", payload);
    out("parOut", "<span class='ok'>已保存为新模板「" + esc(((r.template || {}).name) || "") +
      "」。可以到工作台给任意一本书绑定它。</span>");
    S.tplEditId = r.template_id || S.tplEditId;
    STUDIO.lastSavedTemplateId = r.template_id || "";
    syncUndoSaveButton();
    await loadTemplates(true);
    renderLibList();
    await loadStudio();
    await loadQueue();
  } catch (e) { out("parOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function discardStudio() {
  if (!STUDIO.session) return;
  try {
    await api("/api/template-studio/" + encodeURIComponent(STUDIO.session.id), { method: "DELETE" });
    STUDIO.session = null;
    STUDIO.method = []; STUDIO.avoid = []; STUDIO.glossary = []; STUDIO.notes = "";
    $("parSummary").innerHTML = ""; $("parDiffs").innerHTML = ""; $("parMethodList").innerHTML = "";
    $("parGlossaryList").innerHTML = ""; $("parMethod").value = ""; $("parGlossary").value = "";
    out("parOut", "<span class='ok'>已放弃这次分析（参考译本文件保留在参考译本列表里）。</span>");
    loadStudio();
  } catch (e) { out("parOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

/* ---- book-local temporary template ---- */

function draftFields() {
  const fields = {};
  const text = $("draftCustom").value.trim();
  if (text) fields.custom_instructions = text;
  const put = (key, value) => { if (value !== "") fields[key] = value; };
  put("style", $("draftStyle").value);
  put("syntax_mode", $("draftSyntax").value);
  put("rhetoric", $("draftRhetoric").value);
  put("recall_sensitivity", $("draftRecall").value);
  fields.annotation_per_paragraph = $("draftAnnot").checked;
  fields.annotate_person_names = $("draftNames").checked;
  const rows = parseGlossaryText($("draftGlossary").value);
  if (rows.length) fields.glossary = rows;
  return fields;
}

function fillDraft(d) {
  const f = (d && d.fields) || {};
  const base = S.settingsDefaults || {};
  $("draftCustom").value = f.custom_instructions !== undefined
    ? (f.custom_instructions || "") : (base.custom_instructions || "");
  $("draftStyle").value = f.style || "";
  $("draftSyntax").value = f.syntax_mode || "";
  $("draftRhetoric").value = f.rhetoric || "";
  $("draftRecall").value = f.recall_sensitivity || "";
  $("draftAnnot").checked = f.annotation_per_paragraph === undefined
    ? base.annotation_per_paragraph !== false : !!f.annotation_per_paragraph;
  $("draftNames").checked = f.annotate_person_names === undefined
    ? base.annotate_person_names !== false : !!f.annotate_person_names;
  $("draftGlossary").value = (f.glossary !== undefined ? f.glossary : (base.glossary || []))
    .map((g) => g.source + " => " + g.target).join("\n");
  const n = Object.keys(f).length;
  $("draftMeta").textContent = n ? " 已设置 " + n + " 项" : " 未设置";
  $("draftPreview").innerHTML = n
    ? "<div class='cap'>临时模板已生效：它叠加在绑定模板之上，翻译时优先生效。</div>"
    : "<div class='cap'>尚未设置；不给任何字段时不覆盖绑定模板。</div>";
  $("draftPinName").value = $("draftPinName").value || ((S.book && S.book.title) || "") + "翻译模板";
}

async function loadDraft() {
  if (!S.bookId) return;
  try {
    const r = await api(bookUrl("/template-draft"));
    fillDraft(r.draft || { fields: {} });
  } catch (e) {
    /* a new book may not have one yet; show settings defaults in the switches */
    fillDraft({ fields: {} });
  }
}

async function saveDraft(silent) {
  if (!S.bookId) { out("draftOut", "<span class='warn'>请先打开一个项目。</span>"); return; }
  try {
    const r = await post(bookUrl("/template-draft"), { fields: draftFields() });
    fillDraft(r.draft || { fields: {} });
    if (!silent) out("draftOut", "<span class='ok'>临时模板已保存（仅作用于本书）。</span>");
  } catch (e) { out("draftOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function pinDraft() {
  if (!S.bookId) return;
  try {
    await saveDraft(true);
    const r = await post(bookUrl("/template-draft/pin"), {
      name: $("draftPinName").value.trim(),
      kind: $("draftPinKind").value,
      parent: "",
      bind: $("draftPinBind").checked,
    });
    out("draftOut", "<span class='ok'>已固定为常用模板「" + esc(((r.template || {}).name) || "") + "」" +
      ($("draftPinBind").checked ? "，并绑定本书。" : "。") + "</span>");
    await loadTemplates(true);
  } catch (e) { out("draftOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function clearDraft() {
  if (!S.bookId) return;
  try {
    await api(bookUrl("/template-draft"), { method: "DELETE" });
    fillDraft({ fields: {} });
    out("draftOut", "<span class='ok'>已清除本书临时模板。</span>");
  } catch (e) { out("draftOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

/* ---------------- web book import ---------------- */

const WEB = { url: "", title: "", items: [], epub: "", defaultDir: "" };

function webKindLabel(kind) {
  return ({ preface: "序言", body: "正文", appendix: "附录", notes: "注释",
    index: "索引", other: "其他" })[kind] || kind || "正文";
}

function renderWebChapters() {
  const items = WEB.items || [];
  $("webChapters").innerHTML = items.length ? items.map((item, i) =>
    "<label class='webrow'><input type='checkbox' class='webchk' data-i='" + i + "'" +
    (item.include === false ? "" : " checked") + "/><span class='kind " + esc(item.kind || "") +
    "'>" + esc(webKindLabel(item.kind)) + "</span><span class='ttl'>" +
    esc(item.title || item.url) + "<br/><span class='cap'>" + esc(item.url) + "</span></span></label>"
  ).join("") : "<p class='cap'>还没有识别结果。</p>";
  $("btnWebImport").disabled = !items.length;
  document.querySelectorAll("#webChapters input.webchk").forEach((el) => {
    el.onchange = () => { WEB.items[Number(el.dataset.i)].include = el.checked; };
  });
}

async function scanWebBook() {
  const url = $("webUrl").value.trim();
  if (!url) { out("webOut", "<span class='warn'>请先填写索引页地址。</span>"); return; }
  out("webOut", "正在读取索引页并识别章节…");
  $("btnWebImport").disabled = true;
  try {
    const r = await post("/api/web-book/discover",
      { url, use_model: $("webUseModel").checked });
    WEB.url = r.url || url;
    WEB.title = $("webTitle").value.trim() || r.title || "";
    WEB.items = r.items || [];
    $("webUrl").value = WEB.url;
    if (!$("webTitle").value.trim()) $("webTitle").value = r.title || "";
    renderWebChapters();
    const kinds = (r.stats || {}).kinds || {};
    $("webMeta").textContent = WEB.title ? " " + WEB.title : "";
    out("webOut", "<span class='ok'>识别到 " + WEB.items.length + " 个页面（" +
      Object.keys(kinds).map((k) => webKindLabel(k) + " " + kinds[k]).join("、") +
      "）。可取消勾选不需要的页面，然后导入。</span>");
  } catch (e) { out("webOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

async function importWebBook() {
  if (!WEB.items.length) { out("webOut", "<span class='warn'>请先识别章节。</span>"); return; }
  const items = WEB.items.filter((item) => item.include !== false);
  if (!items.length) { out("webOut", "<span class='warn'>至少保留一个页面。</span>"); return; }
  out("webOut", "正在逐页抓取并合成 EPUB（" + items.length + " 页，可能需要一两分钟）…");
  $("btnWebImport").disabled = true;
  try {
    const r = await post("/api/web-book/import",
      { url: WEB.url, items, title: $("webTitle").value.trim() || WEB.title,
        author: $("webAuthor").value.trim(), use_model: false,
        import_project: $("webImportProject").checked });
    WEB.epub = r.epub_path || "";
    WEB.items = [];
    $("webChapters").innerHTML = "";
    $("webMeta").textContent = "";
    await loadWebBooks(r.epub_path);
    if (r.suggested_path) $("webExportPath").value = r.suggested_path;
    if (r.imported === false) {
      out("webOut", "<span class='ok'>已生成 EPUB《" + esc(r.title || "") + "》：" +
        (r.documents || 0) + " 章、" + (r.units || 0) + " 个单元、" +
        (r.note_links || 0) + " 条注释链接。未导入工作台，可在下方直接保存或下载。</span>");
    } else {
      out("webOut", "<span class='ok'>已导入《" + esc(r.title || "") + "》：" +
        (r.documents || 0) + " 章、" + (r.units || 0) + " 个单元、" +
        (r.note_links || 0) + " 条注释链接。下方也可以把 EPUB 另存到指定位置。</span>");
      await loadProjects();
      showView("work");
      await selectBook(r.book_id);
    }
  } catch (e) {
    out("webOut", "<span class='warn'>" + esc(e.message) + "</span>");
    $("btnWebImport").disabled = false;
  }
}

/* ---- save / download the generated web-book EPUB ---- */

function webSafeName(text) {
  return (String(text || "web-book").replace(/[\\/:*?"<>|]+/g, "_").trim() || "web-book").slice(0, 80);
}

function webExportSuggestion(title, dir) {
  const base = dir || WEB.defaultDir || "";
  const name = webSafeName(title) + ".epub";
  if (!base) return name;
  const sep = base.includes("\\") ? "\\" : "/";
  return base.replace(/[\\/]+$/, "") + sep + name;
}

function webSelectedSource() {
  const select = $("webExportSource");
  return (select && select.value) || WEB.epub || "";
}

async function loadWebBooks(selectPath) {
  try {
    const r = await api("/api/web-book/books");
    WEB.defaultDir = r.default_dir || WEB.defaultDir || "";
    const items = r.items || [];
    const select = $("webExportSource");
    select.innerHTML = items.length ? items.map((x) =>
      "<option value='" + esc(x.path) + "'>" + esc(x.title || x.filename) +
      "（" + Math.round((x.size || 0) / 1024) + " KB · " + esc(x.mtime || "") + "）</option>"
    ).join("") : "<option value=''>还没有生成过网页书</option>";
    if (selectPath) select.value = selectPath;
    const chosen = items.find((x) => x.path === select.value);
    if (!items.length) {
      $("webExportMeta").textContent = " 暂无";
    } else {
      $("webExportMeta").textContent = " 共 " + items.length + " 本";
      if (!$("webExportPath").value.trim() || $("webExportPath").dataset.auto === "1") {
        $("webExportPath").value = webExportSuggestion((chosen || items[0]).title,
                                                       WEB.defaultDir);
        $("webExportPath").dataset.auto = "1";
      }
    }
  } catch (e) {
    out("webExportOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

async function saveWebExport() {
  const source = webSelectedSource();
  const target = $("webExportPath").value.trim();
  if (!source) { out("webExportOut", "<span class='warn'>请先生成一本网页书。</span>"); return; }
  if (!target) { out("webExportOut", "<span class='warn'>请填写保存位置（含 .epub 文件名或目录）。</span>"); return; }
  out("webExportOut", "正在保存…");
  try {
    const r = await post("/api/web-book/export",
      { source, target, overwrite: $("webExportOverwrite").checked });
    WEB.exportedPath = r.path || "";
    out("webExportOut", "<span class='ok'>已保存到 " + esc(r.path) + "（" +
      Math.round((r.size || 0) / 1024) + " KB）。可点「打开所在文件夹」查看。</span>");
  } catch (e) {
    out("webExportOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

function downloadWebExport() {
  const source = webSelectedSource();
  if (!source) { out("webExportOut", "<span class='warn'>请先生成一本网页书。</span>"); return; }
  window.location = "/api/web-book/download?source=" + encodeURIComponent(source);
}

function webFolderOf(path) {
  const text = String(path || "");
  const cut = Math.max(text.lastIndexOf("\\"), text.lastIndexOf("/"));
  return cut > 0 ? text.slice(0, cut) : "";
}

async function copyWebFolderPath(path) {
  const folder = webFolderOf(path) || path;
  if (!folder) return false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(folder);
      return true;
    }
  } catch (e) { /* clipboard may be blocked; fall through */ }
  return false;
}

async function openWebExportFolder() {
  const target = WEB.exportedPath || webSelectedSource();
  if (!target) { out("webExportOut", "<span class='warn'>请先生成或保存一本网页书。</span>"); return; }
  try {
    const r = await post("/api/web-book/reveal", { path: target });
    if (r.opened === false) {
      const copied = await copyWebFolderPath(r.folder || target);
      out("webExportOut", "<span class='warn'>" + esc(r.error || "无法打开资源管理器") +
        " 文件夹：" + esc(r.folder || "") + (copied ? "（已复制到剪贴板）" : "") + "</span>");
      return;
    }
    out("webExportOut", "<span class='ok'>已打开文件夹：" + esc(r.folder || "") + "</span>");
  } catch (e) {
    out("webExportOut", "<span class='warn'>" + esc(e.message) + "</span>");
  }
}

async function copyWebExportFolder() {
  const target = WEB.exportedPath || webSelectedSource();
  if (!target) { out("webExportOut", "<span class='warn'>请先生成或保存一本网页书。</span>"); return; }
  const folder = webFolderOf(target);
  const copied = await copyWebFolderPath(target);
  out("webExportOut", (copied ? "<span class='ok'>已复制文件夹路径：" : "<span class='warn'>文件夹路径：") +
    esc(folder || target) + (copied ? "</span>" : "（浏览器不允许直接写剪贴板，请手动复制）</span>"));
}

function webSuggestedName() {
  const select = $("webExportSource");
  const opt = select && select.selectedOptions[0];
  const title = opt ? (opt.textContent || "").split("（")[0].trim() : "web-book";
  return webSafeName(title) + ".epub";
}

async function saveWebExportPicker() {
  const source = webSelectedSource();
  if (!source) { out("webExportOut", "<span class='warn'>请先生成一本网页书。</span>"); return; }
  if (!window.showSaveFilePicker) {
    out("webExportOut", "<span class='warn'>当前浏览器不支持「选择位置保存」，已改用普通下载。</span>");
    downloadWebExport();
    return;
  }
  try {
    const res = await fetch("/api/web-book/download?source=" + encodeURIComponent(source));
    if (!res.ok) throw new Error("无法读取生成的 EPUB（HTTP " + res.status + "）");
    const blob = await res.blob();
    const handle = await window.showSaveFilePicker({
      suggestedName: webSuggestedName(),
      types: [{ description: "EPUB 电子书", accept: { "application/epub+zip": [".epub"] } }],
    });
    const writable = await handle.createWritable();
    await writable.write(blob);
    await writable.close();
    WEB.exportedPath = "";
    out("webExportOut", "<span class='ok'>已保存到浏览器选择的位置：" + esc(handle.name) +
      "（" + Math.round((blob.size || 0) / 1024) + " KB）。</span>");
  } catch (e) {
    if (e && e.name === "AbortError") {
      out("webExportOut", "<span class='muted'>已取消保存。</span>");
    } else {
      out("webExportOut", "<span class='warn'>" + esc(e.message || String(e)) + "</span>");
    }
  }
}

async function deleteReference(id) {
  try {
    await api("/api/references/" + encodeURIComponent(id), { method: "DELETE" });
    out("refOut", "<span class='ok'>已删除参考译本，并自动从模板与书籍绑定中移除。</span>");
    await loadTemplates(true);
  } catch (e) { out("refOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}

/* ---------------- collapsed help + autosave ---------------- */

const AUTOSAVE = {};
const LOCAL_FIELDS = ["modelFilter", "visionOnly", "trialLimit", "exportName",
  "exportAppendix", "selectedText", "comment", "scope", "chkShowSource", "imgForce"];

function later(key, fn, ms) {
  clearTimeout(AUTOSAVE[key]);
  AUTOSAVE[key] = setTimeout(fn, ms === undefined ? 500 : ms);
}
function saveIndicatorHtml(text, fail) {
  if (!text) return "";
  const saving = !fail && text.indexOf("保存中") >= 0;
  const ok = !fail && text.indexOf("已") === 0;
  let mark = "";
  if (saving) {
    mark = "<span class='save-mark'><span class='save-spinner'></span></span>";
  } else if (ok) {
    mark = "<span class='save-mark'><svg class='save-check' viewBox='0 0 18 18' aria-hidden='true'>" +
      "<path d='M3.2 9.1l3.4 3.5 8.2-8.2'/></svg></span>";
  } else if (fail) {
    mark = "<span class='save-mark'><span class='save-fail'>!</span></span>";
  }
  const burst = ok ? "<span class='save-burst' aria-hidden='true'>" + "<i></i>".repeat(6) + "</span>" : "";
  return mark + "<span class='save-text'>" + esc(text) + "</span>" + burst;
}

const SAVE_UI = { startedAt: 0, timer: null, seq: 0, active: false };

function paintSaveState(text, fail) {
  ["saveState", "drawerState"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    const saving = !fail && text && text.indexOf("保存中") >= 0;
    const ok = !fail && text && text.indexOf("已") === 0;
    el.className = "savestate" + (fail ? " fail" : (ok ? " ok" : (saving ? " saving" : "")));
    el.innerHTML = saveIndicatorHtml(text, fail);
  });
}

function saveState(text, fail) {
  const value = text || "";
  const saving = !fail && value.indexOf("保存中") >= 0;
  const ok = !fail && value.indexOf("已") === 0;
  const now = () => (window.performance && performance.now ? performance.now() : Date.now());

  if (saving) {
    if (SAVE_UI.timer) clearTimeout(SAVE_UI.timer);
    SAVE_UI.timer = null;
    SAVE_UI.active = true;
    SAVE_UI.startedAt = now();
    SAVE_UI.seq += 1;
    paintSaveState(value, fail);
    return;
  }

  if (ok && SAVE_UI.active) {
    const wait = Math.max(0, 300 - (now() - SAVE_UI.startedAt));
    const seq = ++SAVE_UI.seq;
    if (SAVE_UI.timer) clearTimeout(SAVE_UI.timer);
    if (wait > 0) {
      SAVE_UI.timer = setTimeout(() => {
        if (seq !== SAVE_UI.seq) return;
        SAVE_UI.timer = null;
        SAVE_UI.active = false;
        paintSaveState(value, fail);
      }, wait);
      return;
    }
    SAVE_UI.active = false;
    paintSaveState(value, fail);
    return;
  }

  if (SAVE_UI.timer) clearTimeout(SAVE_UI.timer);
  SAVE_UI.timer = null;
  SAVE_UI.active = false;
  paintSaveState(value, fail);
}
function setupTips() {
  const sources = [];
  document.querySelectorAll("p.hint[data-tip]").forEach((el) =>
    sources.push({ el: el, title: el.dataset.tip, body: el.innerHTML, id: el.id }));
  document.querySelectorAll("span.tipsrc[data-tip]").forEach((el) =>
    sources.push({ el: el, title: el.dataset.tip, body: esc(el.dataset.body || ""), id: el.id }));
  sources.forEach((src) => {
    const panel = src.el.closest(".panel");
    if (!panel) return;
    let h2 = panel.querySelector("h2");
    if (!h2) { h2 = document.createElement("h2"); panel.insertBefore(h2, panel.firstChild); }
    let corner = h2.querySelector(".tipcorner");
    if (!corner) {
      corner = document.createElement("span");
      corner.className = "tipcorner";
      h2.appendChild(corner);
    }
    const wrap = document.createElement("span");
    wrap.className = "tipwrap";
    wrap.tabIndex = 0;
    if (src.id) { wrap.id = src.id; src.el.removeAttribute("id"); }
    wrap.innerHTML = "<span class='tiplabel'>" + esc(src.title) +
      "<sup>*</sup></span><span class='tipcard'>" + src.body + "</span>";
    corner.appendChild(wrap);
    if (window.ETTips) window.ETTips.bind(wrap);
    src.el.style.display = "none";
  });
  document.querySelectorAll(".local-tip-wrap").forEach((wrap) => {
    if (window.ETTips) window.ETTips.bind(wrap);
  });
}
function restoreLocal() {
  LOCAL_FIELDS.forEach((id) => {
    const el = $(id);
    if (!el) return;
    const v = localStorage.getItem("et.field." + id);
    if (v === null) return;
    if (el.type === "checkbox") el.checked = v === "true";
    else el.value = v;
  });
}
function setupAutoSave() {
  document.querySelectorAll("#viewConnect input, #viewConnect select, #viewConnect textarea").forEach((el) => {
    if (el.type === "file") return;
    if (el.closest("#providerHub")) return;  /* has its own endpoints */
    if (el.id === "connKey") { el.addEventListener("change", () => saveConnection(true, true)); return; }
    if (el.id === "modelFilter" || el.id === "visionOnly") {
      el.addEventListener(el.type === "checkbox" ? "change" : "input", () =>
        localStorage.setItem("et.field." + el.id, el.type === "checkbox" ? String(el.checked) : el.value));
      return;
    }
    const ev = (el.tagName === "SELECT" || el.type === "checkbox") ? "change" : "input";
    el.addEventListener(ev, () => later("conn", () => saveConnection(false, true)));
    el.addEventListener("blur", () => { if (ev === "input") later("conn", () => saveConnection(false, true), 0); });
  });
  document.querySelectorAll("#tab-settings .prep-pane-requirements input, #tab-settings .prep-pane-requirements select, #tab-settings .prep-pane-requirements textarea").forEach((el) => {
    const ev = (el.tagName === "SELECT" || el.type === "checkbox" || el.type === "radio") ? "change" : "input";
    el.addEventListener(ev, () => {
      if (el.name === "imagePolicy") {
        S.imageTouched = true;
      }
      later("settings", () => saveSettings(false, true));
    });
    el.addEventListener("blur", () => { if (ev === "input") later("settings", () => saveSettings(false, true), 0); });
  });
  // Template editor: autosave with the same debounce + blur rule as every
  // other input. Version bumps only happen on a real content change.
  ["tplName", "tplKind", "tplParent", "tplTags", "tplNotes", "tplCustom",
   "tplCustomClear", "tplStyle", "tplSyntax", "tplRhetoric", "tplRecall",
   "tplAnnot", "tplNames",
   "tplPoints", "tplRatio", "tplEnabled", "tplAllowCrossRecall"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    const ev = (el.tagName === "SELECT" || el.type === "checkbox") ? "change" : "input";
    el.addEventListener(ev, () => {
      if (S.tplEditLoading) return;
      later("tpledit", () => saveTemplateEdit(true));
    });
    el.addEventListener("blur", () => {
      if (ev === "input" && !S.tplEditLoading) later("tpledit", () => saveTemplateEdit(true), 0);
    });
  });
  // Book-local temporary template: same debounce/blur rule, but its own
  // endpoint so it never becomes a global template by accident.
  ["draftCustom", "draftStyle", "draftSyntax", "draftRhetoric", "draftRecall",
   "draftAnnot", "draftNames", "draftGlossary", "crossTemplateRecall"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    const ev = (el.tagName === "SELECT" || el.type === "checkbox") ? "change" : "input";
    el.addEventListener(ev, () => { if (S.bookId) later("draft", () => saveDraft(true)); });
    el.addEventListener("blur", () => {
      if (ev === "input" && S.bookId) later("draft", () => saveDraft(true), 0);
    });
  });
  // Stage-3 controls: the Calibre switches sit in the export pane (outside
  // #tab-settings) and the PDF gate also has to recompute its blocked state.
  ["pdfQualityBlock", "pdfRepairBreaks", "pdfThreshold"].forEach((id) => {
    const el = $(id); if (!el) return;
    const ev = el.type === "checkbox" ? "change" : "input";
    el.addEventListener(ev, () => later("pdfq", () => savePdfQuality(true)));
    el.addEventListener("blur", () => { if (ev === "input") later("pdfq", () => savePdfQuality(true), 0); });
  });
  const cp = $("calibrePath");
  if (cp) {
    cp.addEventListener("input", () => later("calibre", () => saveCalibrePath(true)));
    cp.addEventListener("blur", () => later("calibre", () => saveCalibrePath(true), 0));
  }
  LOCAL_FIELDS.filter((id) => id !== "modelFilter" && id !== "visionOnly").forEach((id) => {
    const el = $(id);
    if (!el) return;
    const ev = (el.tagName === "SELECT" || el.type === "checkbox") ? "change" : "input";
    el.addEventListener(ev, () =>
      localStorage.setItem("et.field." + id, el.type === "checkbox" ? String(el.checked) : el.value));
  });
  document.addEventListener("input", (e) => {
    const t = e.target;
    if (!t || !t.id) return;
    if (t.classList && t.classList.contains("img-orig") || t.classList && t.classList.contains("img-zh")) {
      const card = t.closest(".imgcard");
      if (card) later("img-" + card.dataset.id, () => saveImageText(card.dataset.id, true));
    }
    if (t.id === "olOpinion") localStorage.setItem("et.field.olOpinion", t.value);
    if (t.id.indexOf("fnote-") === 0) localStorage.setItem("et.field." + t.id, t.value);
    if (t.classList && (t.classList.contains("ol-points") || t.classList.contains("ol-thesis")))
      later("outline", () => saveOutlineNow(true));
    if (t.id.indexOf("param-") === 0) later("params", () => saveParamsNow(true));
  });
}

/* ---------------- outline / doubts / params (revision view) ---------------- */

const FACT_KIND = { internal_conflict: "书内矛盾", number_mismatch: "数字或年份不符",
  citation_mismatch: "引文编号不符", typo: "疑似排印", external_claim: "外部史实待核查" };
const FACT_STATUS = { pending: "待决定", ignored: "已忽略", recorded: "仅留记录", annotated: "已加译者注" };

function bookUrl(suffix) { return "/api/books/" + encodeURIComponent(S.bookId) + suffix; }
function outlineUrl(suffix) { return bookUrl("/outline" + (suffix || "")); }

async function loadOutline(silent) {
  if (!S.bookId) return;
  try {
    const r = await api(outlineUrl());
    S.outline = r.outline || {};
    S.params = r.params || S.params || { points_per_chapter: 5, key_sentence_ratio: 0.05, recall_sensitivity: "medium" };
    S.facts = r.facts || { items: [], stats: {} };
    S.versions = r.versions || [];
    renderParams(); renderOutline(); renderFacts();
    if (!silent) saveState("大纲已载入");
  } catch (e) { $("drawerState").textContent = "载入失败：" + e.message; }
}
function renderParams() {
  const p = S.params || {};
  const labels = { low: "低", medium: "中", high: "高" };
  $("outlineParams").innerHTML =
    "<div><label>每章要点条数（3–8）</label><input id='param-points' type='number' min='3' max='8' value='" + (p.points_per_chapter || 5) + "'/></div>" +
    "<div><label>关键句比例（0.01–0.30）</label><input id='param-ratio' type='number' step='0.01' min='0.01' max='0.30' value='" + (p.key_sentence_ratio || 0.05) + "'/></div>" +
    "<div><label>回查灵敏度</label><select id='param-recall'>" +
    ["low", "medium", "high"].map((v) => "<option value='" + v + "'" +
      (p.recall_sensitivity === v ? " selected" : "") + ">" + labels[v] + "</option>").join("") +
    "</select></div>";
}
async function saveParamsNow(quiet) {
  if (!S.bookId || !$("param-points")) return;
  try {
    const r = await post(bookUrl("/params"), {
      points_per_chapter: Number($("param-points").value) || 5,
      key_sentence_ratio: Number($("param-ratio").value) || 0.05,
      recall_sensitivity: $("param-recall").value
    });
    S.params = r.params;
    saveState(quiet ? "已自动保存" : "已保存");
    if (!quiet) $("drawerState").textContent = r.note || "";
  } catch (e) { saveState("参数保存失败，请重试", true); }
}
function renderOutline() {
  const o = S.outline || {}, book = o.book || {}, chs = o.chapters || [];
  const pending = (o.suggestions || []).filter((x) => x.status === "pending");
  const opts = "<option value=''>全书</option>" + chs.map((c) =>
    "<option value='" + esc(c.doc_id) + "'>" + esc(c.title) + "</option>").join("");
  let html = "<div class='ocard'><h3>全书卡 · v" + (o.version || 0) + " · " +
    esc(o.generated_by || "未生成") + "</h3>" +
    "<label class='lbl'>核心命题（可直接编辑，自动保存）</label>" +
    "<textarea class='ol-thesis' id='olThesis' rows='2'>" + esc(book.thesis || "") + "</textarea>" +
    "<div class='cap'>论证主线：" + esc((book.argument_chain || []).map((x) => x.relation).join(" → ") || "（未生成）") + "</div>" +
    "<div class='cap'>重点章节：" + esc((book.key_chapters || []).join("、") || "—") +
    " · 章卡 " + chs.length + " · 索引 " + Object.keys(o.index || {}).length +
    " 词 · 重点句 " + (o.key_units || []).length + " 处</div></div>";
  html += chs.map((c) => {
    const tc = c.title_contract || {};
    const pts = (c.points || []).map((p) => (typeof p === "string" ? p : (p.text || ""))).join("\n");
    return "<details class='ocard'><summary>" + esc(c.title) + " · " + (c.points || []).length + " 要点</summary>" +
      "<div class='cap'>标题预期：" + esc(tc.scope || "—") + "｜问题：" + esc((tc.questions || []).join("；") || "—") + "</div>" +
      "<label class='lbl'>要点（每行一条，可编辑，自动保存）</label>" +
      "<textarea class='ol-points' data-doc='" + esc(c.doc_id) + "' rows='4'>" + esc(pts) + "</textarea>" +
      "<div class='cap'>论证步骤：" + esc((c.steps || []).map((s) => typeof s === "string" ? s : (s.text || "")).join(" → ") || "—") + "</div>" +
      "<div class='cap'>标题外要点：" + esc((c.outside_title || []).map((x) => typeof x === "string" ? x : (x.text || "")).join("；") || "—") + "</div>" +
      "<div class='cap'>未兑现：" + esc((c.unfulfilled || []).map((x) => typeof x === "string" ? x : (x.text || "")).join("；") || "—") + "</div></details>";
  }).join("");
  if (pending.length) html += "<h3>翻译时提出的大纲修订建议（未自动生效）</h3>" +
    pending.slice(-6).map((s, i) => "<div class='suggestion'>" + esc(s.reason || "") + " → " +
      esc(s.replacement || "") + " <button class='mini' data-patch='" + i + "'>采纳</button></div>").join("");
  html += "<div class='ocard'><h3>对大纲提意见</h3>" +
    "<div class='row'><select id='olChapter'>" + opts + "</select>" +
    "<button id='btnOutlineOpinion' class='btn'>生成修订建议</button></div>" +
    "<textarea id='olOpinion' rows='2' placeholder='例如：第三章要点漏了作者关于价值形式的反驳'></textarea>" +
    "<div id='outlineOpinionOut' class='out'></div></div>";
  $("outlineBody").innerHTML = html;
  const saved = localStorage.getItem("et.field.olOpinion");
  if (saved) $("olOpinion").value = saved;
  $("btnOutlineOpinion").onclick = submitOutlineOpinion;
  document.querySelectorAll("[data-patch]").forEach((b) =>
    b.onclick = () => applySuggestion(Number(b.dataset.patch)));
}
function collectOutlineEdit() {
  const chapters = Array.from(document.querySelectorAll(".ol-points")).map((t) => ({
    doc_id: t.dataset.doc,
    points: t.value.split("\n").map((x) => x.trim()).filter(Boolean)
      .map((text) => ({ text: text, unit_ids: [], answers: "用户编辑" }))
  }));
  const th = $("olThesis");
  return { book: th ? { thesis: th.value } : {}, chapters: chapters, reason: "界面编辑" };
}
async function saveOutlineNow(quiet) {
  if (!S.bookId || !$("olThesis")) return;
  try {
    const r = await post(outlineUrl(), collectOutlineEdit());
    if (S.outline) S.outline.version = r.version;
    saveState(quiet ? "已自动保存" : "已保存");
    if (!quiet) $("drawerState").textContent = "大纲已保存为 v" + r.version;
  } catch (e) { saveState("自动保存失败，请点保存大纲", true); }
}
async function submitOutlineOpinion() {
  const text = $("olOpinion").value.trim();
  if (!text) return;
  out("outlineOpinionOut", "正在生成建议…");
  try {
    const r = await post(outlineUrl("/opinion"), { text: text, chapter_id: $("olChapter").value });
    S.pendingPatches = r.patches || [];
    out("outlineOpinionOut", "已生成 " + S.pendingPatches.length +
      " 条建议（未自动生效）。 <button id='btnApplyPatches' class='mini'>确认合并</button>");
    $("btnApplyPatches").onclick = applyPendingPatches;
  } catch (e) { out("outlineOpinionOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}
async function applyPendingPatches() {
  try {
    const r = await post(outlineUrl("/apply"), { patches: S.pendingPatches || [] });
    out("outlineOpinionOut", "已合并 " + r.applied + " 条，大纲 v" + r.version +
      "；受影响单元 " + (r.affected_units || []).length + " 个（默认不自动重译）");
    await loadOutline(true);
  } catch (e) { out("outlineOpinionOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
}
async function applySuggestion(i) {
  const list = (S.outline.suggestions || []).filter((x) => x.status === "pending");
  const s = list[i];
  if (!s) return;
  try {
    await post(outlineUrl("/apply"), { patches: [s] });
    await loadOutline(true);
  } catch (e) { $("drawerState").textContent = e.message; }
}
function renderFacts() {
  const f = S.facts || {}, items = f.items || [], st = f.stats || {};
  let html = "<h3>事实疑点 · 共 " + (st.total || 0) + " 条（待决定 " + (st.pending || 0) +
    " · 已加注 " + (st.annotated || 0) + " · 待人工核查 " + (st.needs_review || 0) + "）</h3>";
  if (!items.length) html += "<div class='cap'>暂无疑点。整书翻译结束后会做一次保守扫描；模型在翻译中也会报告疑点。</div>";
  const labels = { ignored: "忽略", recorded: "仅留记录", annotated: "加译者注", pending: "重置待定" };
  html += items.slice(-30).reverse().map((x) => {
    const draft = localStorage.getItem("et.field.fnote-" + x.id) || x.note_text || x.suggested_note || "";
    return "<div class='fcard'><h3>" + esc(FACT_KIND[x.kind] || x.kind) +
      " <span class='chip " + (x.needs_review ? "warn2" : "") + "'>" +
      esc(x.needs_review ? "待人工核查" : "书内可核查") + "</span>" +
      " <span class='chip " + (x.status === "annotated" ? "ok2" : "") + "'>" +
      esc(FACT_STATUS[x.status] || x.status) + "</span></h3>" +
      "<div class='cap'>单元 " + esc(x.unit_id) + " · 依据：" + esc(x.basis || "—") + "</div>" +
      "<div class='ev'>原文：" + esc(x.source_excerpt || "") + "\n译文：" + esc(x.translation_excerpt || "") + "</div>" +
      (x.needs_review ? "<div class='cap'>涉及外部史实／版本差异，未生成建议注文；如要加注请自行填写。</div>" : "") +
      "<input class='fnote' id='fnote-" + esc(x.id) + "' type='text' value='" + esc(draft) +
      "' placeholder='译者注内容（仅在选「加译者注」时写入导出文件）'/>" +
      "<div class='actions'>" + ["ignored", "recorded", "annotated", "pending"].map((s) =>
        "<button class='mini' data-fact='" + esc(x.id) + "' data-status='" + s + "'>" + labels[s] + "</button>").join("") +
      "</div></div>";
  }).join("");
  $("factsBody").innerHTML = html;
  document.querySelectorAll("[data-fact]").forEach((b) =>
    b.onclick = () => decideFact(b.dataset.fact, b.dataset.status));
}
async function decideFact(id, status) {
  const el = $("fnote-" + id);
  try {
    await post(bookUrl("/facts"), { fact_id: id, status: status, note_text: el ? el.value : "" });
    localStorage.removeItem("et.field.fnote-" + id);
    saveState("已自动保存");
    await loadOutline(true);
  } catch (e) { saveState(e.message, true); $("drawerState").textContent = e.message; }
}

/* ---------------- bindings ---------------- */

function bind() {
  $("navWork").onclick = () => showView("work");
  $("navTemplates").onclick = () => showView("templates");
  $("navWeb").onclick = () => showView("web");
  if ($("navPdfOcr")) $("navPdfOcr").onclick = () => showView("pdfocr");
  $("navConnect").onclick = () => showView("connect");
  if ($("ocrMode")) $("ocrMode").onchange = togglePdfOcrMode;
  if ($("btnOcrEstimate")) $("btnOcrEstimate").onclick = estimatePdfOcr;
  if ($("btnOcrStart")) $("btnOcrStart").onclick = startPdfOcr;
  if ($("btnOcrResume")) $("btnOcrResume").onclick = () => resumePdfOcr();
  if ($("btnOcrCancel")) $("btnOcrCancel").onclick = () => cancelPdfOcr();
  if ($("btnOcrRefresh")) $("btnOcrRefresh").onclick = () => loadPdfOcrStatus(true);
  if ($("btnOcrJobsRefresh")) $("btnOcrJobsRefresh").onclick = loadPdfOcrJobs;
  $("connProvider").onchange = () => onProviderChange(false);
  $("btnSaveConn").onclick = saveConnection;
  $("btnSaveConnQuick").onclick = saveApiAndRefreshModels;
  $("btnTestConn").onclick = () => testConnection(false);
  $("btnTestChat").onclick = () => testConnection(true);
  $("btnFetchModels").onclick = () => loadModels(true);
  $("btnFetchModels2").onclick = () => loadModels(true);
  $("btnFetchLocalModels").onclick = () => loadLocalModels(true);
  $("connLocalModelSelect").onchange = (e) => {
    if (!e.target.value) return;
    $("connLocalModel").value = e.target.value;
    connMsg("<span class='ok'>已选择本地模型：" + esc(e.target.value) + "，正在保存…</span>");
    saveConnection(false, true).then(() =>
      connMsg("<span class='ok'>已选择并保存本地模型：" + esc(e.target.value) + "。</span>"));
  };
  $("usageHour").onclick = () => setUsageMode("hour");
  $("usageDay").onclick = () => setUsageMode("day");
  $("usageTokens").onclick = () => setUsageMode(null, "tokens");
  $("usageRate").onclick = () => setUsageMode(null, "rate");
  $("usageCost").onclick = () => setUsageMode(null, "cost");
  $("btnScanLocal").onclick = scanLocalModels;
  $("btnUseLocal").onclick = useLocalEndpoint;
  $("modelFilter").oninput = renderModels;
  $("visionOnly").onchange = renderModels;
  $("connVisionSelect").onchange = (e) => {
    if (e.target.value) { $("connVisionModel").value = e.target.value; saveConnection(false, true); }
  };
  setupProviderHub();

  $("btnImportPath").onclick = () => doImport($("importPath").value.trim());
  $("btnUpload").onclick = async () => {
    const f = $("importFile").files[0];
    if (!f) return;
    const fd = new FormData(); fd.append("file", f);
    try { const r = await api("/api/upload", { method: "POST", body: fd }); await doImport(r.path); }
    catch (e) { out("trialOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
  };
  $("btnProjects").onclick = loadProjects;
  $("btnReimport").onclick = async () => {
    try {
      const r = await post("/api/reimport", {
        path: $("reimportPath").value.trim(), book_id: S.bookId
      });
      if (r.book_id && r.book_id !== S.bookId) await selectBook(r.book_id);
      else await Promise.all([loadUnits(), loadImages(false)]);
      out("reportOut", "<span class='ok'>比对完成：匹配 " + r.matched_units + " 单元，外部编辑 " +
        r.external_edit_count + " 处，图片译文改动 " + (r.image_edit_count || 0) + " 处。</span> " + esc(r.note || ""));
      switchTab("export");
    } catch (e) { out("reportOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
  };
  document.querySelectorAll(".tab").forEach((t) => t.onclick = () => switchTab(t.dataset.tab));
  document.querySelectorAll(".prep-tab").forEach((t) =>
    t.onclick = () => switchPrep(t.dataset.prep));
  document.querySelectorAll(".terms-tab").forEach((t) =>
    t.onclick = () => switchTermsPage(t.dataset.termsPage));
  $("btnSaveSettings").onclick = () => saveSettings(true, false);
if ($("btnChineseConvert")) $("btnChineseConvert").onclick = convertChineseVariant;
  $("btnTrial").onclick = trial;
  $("btnTranslate").onclick = () => startTranslate(true);
$("btnReadResume").onclick = () => startTranslate(true);
document.querySelectorAll("#readSpeedLevel [data-speed]").forEach((btn) => {
  btn.onclick = () => changeSpeedLevel(btn.dataset.speed);
});
  $("btnResume").onclick = () => startTranslate(true);
  $("btnCancel").onclick = cancelTranslate;
  $("btnCancelAll").onclick = cancelTranslateHard;
  $("btnPrev").onclick = () => { S.offset = Math.max(0, S.offset - S.limit); loadUnits(); };
  $("btnNext").onclick = () => { if (S.offset + S.limit < S.total) { S.offset += S.limit; loadUnits(); } };
function applyReadFont(size) {
  const units = $("units");
  if (!units) return;
  ["small", "medium", "large"].forEach((name) => units.classList.remove("font-" + name));
  units.classList.add("font-" + size);
  S.previewFont = size;
  document.querySelectorAll("#readFontControls [data-font]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.font === size);
  });
}

function setMobilePreviewMenu(open) {
  const grid = document.querySelector(".readgrid");
  const btn = $("btnMobilePreviewMenu");
  if (!grid) return;
  grid.classList.toggle("mobile-preview-menu-open", !!open);
  if (btn) {
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    btn.title = open ? "收起预览菜单" : "展开预览菜单";
    btn.setAttribute("aria-label", btn.title);
  }
}

function setPreviewExpanded(expanded) {
  const grid = document.querySelector(".readgrid");
  if (!grid) return;
  const panel = $("readPreviewPanel");
  const wasExpanded = grid.classList.contains("expanded");
  setMobilePreviewMenu(false);
  if (S.previewAnimTimer) { clearTimeout(S.previewAnimTimer); S.previewAnimTimer = null; }
  if (S.previewRestoreTimer) { clearTimeout(S.previewRestoreTimer); S.previewRestoreTimer = null; }
  grid.classList.remove("preview-restoring");

  if (expanded) {
    if (!wasExpanded) {
      const buttonRect = $("btnExpandPreview").getBoundingClientRect();
      S.restoringReadPosition = true;
      grid.classList.remove("preview-anim-out", "preview-anim-in");
      grid.classList.add("expanded");
      renderPreviewChapterOptions();
      if (!(S.chapters || []).length) {
        loadChapters(true).then(() => renderPreviewChapterOptions()).catch(() => {});
      }
      S.previewFontBeforeExpand = S.previewFont || "medium";
      applyReadFont("large");
      grid.classList.remove("feedback-open", "feedback-closing");
      if (S.feedbackAnimTimer) { clearTimeout(S.feedbackAnimTimer); S.feedbackAnimTimer = null; }
      const panelRect = panel.getBoundingClientRect();
      const ox = Math.max(0, Math.min(panelRect.width,
        buttonRect.left + buttonRect.width / 2 - panelRect.left));
      const oy = Math.max(0, Math.min(panelRect.height,
        buttonRect.top + buttonRect.height / 2 - panelRect.top));
      panel.style.transformOrigin = ox + "px " + oy + "px";
      void panel.offsetWidth;
      grid.classList.add("preview-anim-in");
      S.previewAnimTimer = setTimeout(() => {
        grid.classList.remove("preview-anim-in");
        S.previewAnimTimer = null;
      }, 270);
      setTimeout(async () => {
        if (!readPreviewExpanded()) { S.restoringReadPosition = false; return; }
        const restored = await restoreSavedReadPosition();
        if (!restored) S.restoringReadPosition = false;
        if (readPreviewExpanded()) {
          maybePrependPreview(true);
          maybeAppendPreview(true);
        }
      }, 300);
    } else {
      grid.classList.remove("preview-anim-out");
    }
    $("btnExpandPreview").textContent = "还原";
    $("btnExpandPreview").setAttribute("aria-pressed", "true");
    $("btnFeedbackToggle").setAttribute("aria-expanded", "false");
    $("btnFeedbackToggle").title = "展开修改意见";
    $("btnFeedbackToggle").setAttribute("aria-label", "展开修改意见");
    return;
  }

  if (!wasExpanded) return;
  $("previewChapter").hidden = true;
  saveReadPosition();
  grid.classList.remove("feedback-open", "feedback-closing");
  if (S.feedbackAnimTimer) { clearTimeout(S.feedbackAnimTimer); S.feedbackAnimTimer = null; }
  grid.classList.remove("preview-anim-in");
  if (!panel.style.transformOrigin) panel.style.transformOrigin = "100% 0";
  void panel.offsetWidth;
  grid.classList.add("preview-anim-out");
  $("btnFeedbackToggle").setAttribute("aria-expanded", "false");
  $("btnFeedbackToggle").title = "展开修改意见";
  $("btnFeedbackToggle").setAttribute("aria-label", "展开修改意见");
  S.previewAnimTimer = setTimeout(() => {
    grid.classList.remove("expanded", "preview-anim-out", "preview-anim-in");
    grid.classList.add("preview-restoring");
    panel.style.transformOrigin = "";
    applyReadFont(S.previewFontBeforeExpand || "medium");
    $("btnExpandPreview").textContent = "放大";
    $("btnExpandPreview").setAttribute("aria-pressed", "false");
    S.previewAnimTimer = null;
    S.previewRestoreTimer = setTimeout(() => {
      grid.classList.remove("preview-restoring");
      S.previewRestoreTimer = null;
    }, 290);
  }, 230);
}


$("btnExpandPreview").onclick = () => setPreviewExpanded(true);
$("btnPreviewMinimize").onclick = () => setPreviewExpanded(false);
$("btnMobilePreviewMenu").onclick = () => {
  const grid = document.querySelector(".readgrid");
  if (!grid || !grid.classList.contains("expanded")) return;
  setMobilePreviewMenu(!grid.classList.contains("mobile-preview-menu-open"));
};
$("btnMobileFeedback").onclick = () => {
  setMobilePreviewMenu(false);
  $("btnFeedbackToggle").click();
};
$("btnMobilePreviewClose").onclick = () => setPreviewExpanded(false);
$("btnMobileMenuClose").onclick = () => setMobilePreviewMenu(false);
$("btnMobileFeedbackClose").onclick = () => $("btnFeedbackToggle").click();
window.addEventListener("resize", () => {
  if (!window.matchMedia("(max-width:700px)").matches) setMobilePreviewMenu(false);
});
$("btnFeedbackToggle").onclick = () => {
  const grid = document.querySelector(".readgrid");
  const panel = $("readFeedbackPanel");
  if (S.feedbackAnimTimer) { clearTimeout(S.feedbackAnimTimer); S.feedbackAnimTimer = null; }
  if (grid.classList.contains("feedback-open")) {
    grid.classList.remove("feedback-open");
    grid.classList.add("feedback-closing");
    $("btnFeedbackToggle").setAttribute("aria-expanded", "false");
    $("btnFeedbackToggle").title = "展开修改意见";
    $("btnFeedbackToggle").setAttribute("aria-label", "展开修改意见");
    S.feedbackAnimTimer = setTimeout(() => {
      grid.classList.remove("feedback-closing");
      S.feedbackAnimTimer = null;
    }, 190);
  } else {
    grid.classList.remove("feedback-closing");
    void panel.offsetWidth;
    grid.classList.add("feedback-open");
    $("btnFeedbackToggle").setAttribute("aria-expanded", "true");
    $("btnFeedbackToggle").title = "收回修改意见";
    $("btnFeedbackToggle").setAttribute("aria-label", "收回修改意见");
    $("comment").focus();
  }
};
document.querySelectorAll("#readFontControls [data-font]").forEach((btn) => {
  btn.onclick = () => applyReadFont(btn.dataset.font);
});
$("units").addEventListener("scroll", () => {
  saveReadPosition();
  if (readPreviewExpanded() && $("units").scrollTop < 180) maybePrependPreview();
  maybeAppendPreview();
}, { passive: true });
window.addEventListener("beforeunload", saveReadPosition);
/* Inner lists hand the wheel to the page at their edge. The page eases toward
   the accumulated wheel target, and leaving the list (or wheeling outside it)
   cancels that ease so normal page scrolling takes over without fighting. */
const SCROLL_CHAIN_SELECTOR = ".projects,.reqlist,.reflist,.models,.termbook," +
  ".excluded-list,.webchapters,.srcbody,.learnqueue,.learn-filelist,.parpairs";

function scrollChainPage(el) {
  return el.closest(".body") || document.scrollingElement;
}

function cancelScrollChain(page) {
  if (!page) return;
  if (page._chainRaf) {
    cancelAnimationFrame(page._chainRaf);
    page._chainRaf = null;
  }
  page._chainTarget = page.scrollTop;
}

function scrollChainTarget(el, delta) {
  const page = scrollChainPage(el);
  if (!page) return;
  const max = Math.max(0, page.scrollHeight - page.clientHeight);
  const base = page._chainRaf ? page._chainTarget : page.scrollTop;
  page._chainTarget = Math.max(0, Math.min(max, base + delta));
  if (page._chainRaf) return;
  const step = () => {
    const diff = page._chainTarget - page.scrollTop;
    if (Math.abs(diff) < 0.6) {
      page.scrollTop = page._chainTarget;
      page._chainRaf = null;
      return;
    }
    page.scrollTop += diff * 0.34;
    page._chainRaf = requestAnimationFrame(step);
  };
  page._chainRaf = requestAnimationFrame(step);
}

function scrollChainWheel(e) {
  const el = e.currentTarget;
  const unit = e.deltaMode === 1 ? 16 : (e.deltaMode === 2 ? el.clientHeight : 1);
  const delta = e.deltaY * unit;
  if (!delta) return;
  const max = el.scrollHeight - el.clientHeight;
  const atTop = el.scrollTop <= 0;
  const atBottom = max <= 1 || el.scrollTop >= max - 1;
  const outward = (delta > 0 && atBottom) || (delta < 0 && atTop);
  if (!outward) return;
  e.preventDefault();
  scrollChainTarget(el, delta);
}

function setupScrollChaining() {
  document.querySelectorAll(SCROLL_CHAIN_SELECTOR).forEach((el) => {
    el.addEventListener("wheel", scrollChainWheel, { passive: false });
    el.addEventListener("mouseleave", () => cancelScrollChain(scrollChainPage(el)));
  });
  // Once the pointer leaves the list, a wheel over the page must scroll
  // natively, not fight the old rAF target.
  document.querySelectorAll(".body").forEach((page) => {
    page.addEventListener("wheel", (e) => {
      if (e.target && e.target.closest && e.target.closest(SCROLL_CHAIN_SELECTOR)) return;
      cancelScrollChain(page);
    }, { passive: true });
  });
}

setupScrollChaining();

applyReadFont("medium");
  function focusReadSearch() {
  const input = $("readSearch");
  if (!input || $("tab-read").hidden) return false;
  input.focus({ preventScroll: false });
  if (input.value) input.select();
  return true;
}

document.addEventListener("keydown", (e) => {
  if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey) return;
  if (String(e.key || "").toLowerCase() !== "f") return;
  if (S.view !== "work" || $("tab-read").hidden) return;
  // Override the WebView/browser find bar only while the reading preview is
  // visible; the dedicated full-text search panel already has translation and
  // source scope, highlighting and lazy result loading.
  e.preventDefault();
  e.stopPropagation();
  focusReadSearch();
}, true);

$("btnModeMd").onclick = () => setReadMode("md");
$("previewChapter").onchange = jumpToPreviewChapter;
  $("btnReadSearch").onclick = searchBookText;
  $("btnResiduePrev").onclick = () => jumpResidue(-1);
  $("btnResidueNext").onclick = () => jumpResidue(1);
  $("btnSearchClose").onclick = closeSearchResults;
  $("readSearchResults").addEventListener("scroll", maybeLoadSearchMore, { passive: true });
  $("readSearch").onkeydown = (e) => { if (e.key === "Enter") searchBookText(); };
  $("btnModeCompare").onclick = () => setReadMode("compare");
  $("chkShowSource").onchange = (e) => {
  const pos = currentReadPosition();
  S.showSource = e.target.checked;
  if (pos) {
    S.restoringReadPosition = true;
    S.offset = pos.page;
    S.scrollToUnit = pos.unitId;
    S.scrollToUnitDelta = pos.delta;
    loadUnits().finally(() => {
      setTimeout(() => { S.restoringReadPosition = false; scheduleSaveReadPosition(); }, 100);
    });
  } else {
    loadUnits();
  }
};
  $("btnCopyMd").onclick = copyMarkdown;
  $("btnDownloadMd").onclick = downloadMarkdown;
  $("btnFeedback").onclick = feedback;
["selectedText", "comment"].forEach((id) => {
  const el = $(id);
  if (!el) return;
  el.addEventListener("input", () => autoGrowFeedbackTextarea(el));
  autoGrowFeedbackTextarea(el);
});
  $("btnAccept").onclick = acceptRevision;
  $("btnRollback").onclick = async () => {
    try { await post("/api/books/" + encodeURIComponent(S.bookId) + "/rollback", {}); await loadUnits(); out("revisionOut", "<span class='ok'>已回滚。</span>"); }
    catch (e) { out("revisionOut", "<span class='warn'>" + esc(e.message) + "</span>"); }
  };
  $("btnImagesRefresh").onclick = () => loadImages(true);
  $("btnImagesAll").onclick = () => selectImagesMode({ select_all: true });
  $("btnImagesNone").onclick = () => selectImagesMode({ image_ids: [] });
  $("btnImagesPending").onclick = () => selectImagesMode({ select_pending: true });
  $("btnTranslateImages").onclick = translateImages;
  $("btnCancelImages").onclick = cancelImages;
  $("btnExport").onclick = exportBook;
  $("btnExportDirBrowse").onclick = browseExportLocation;
  $("btnExportDirSave").onclick = () => saveExportLocation(false);
  $("btnExportDirOpen").onclick = openExportLocation;
  $("btnQuickExport").onclick = quickExportCurrent;
  $("btnBilingualMd").onclick = () => {
    if (S.bookId) window.location = "/api/books/" + encodeURIComponent(S.bookId) + "/bilingual?fmt=md";
  };
  $("btnBilingualTxt").onclick = () => {
    if (S.bookId) window.location = "/api/books/" + encodeURIComponent(S.bookId) + "/bilingual?fmt=txt";
  };
  $("btnReport").onclick = () => loadReport(true);
  $("btnNotifyPerm").onclick = askNotifyPermission;
  $("btnReportSpeed").onclick = () => { switchTab("settings"); switchPrep("trial"); loadSpeed(false); };
  $("btnSpeedRefresh").onclick = () => loadSpeed(false);
  if ($("btnReadSpeedReport")) $("btnReadSpeedReport").onclick = toggleReadSpeedReport;
  $("trialDoc").onchange = () => {
    if (S.bookId) localStorage.setItem("et.field.trialDoc." + S.bookId, $("trialDoc").value);
    const chosen = S.chapters.find((c) => c.doc_id === $("trialDoc").value);
    $("trialScope").textContent = "试译范围：" + trialScopeLabel() +
      (chosen ? "，本章还有 " + chosen.pending + " 段待译" : "，全书还有 " +
        S.chapters.reduce((n, c) => n + c.pending, 0) + " 段待译") +
      "；只取未翻译的单元，不会从头重译。";
  };
  $("btnNamesScan").onclick = scanNames;
  $("btnNamesRefresh").onclick = () => loadNames(false);
  $("btnNamesSave").onclick = saveNamesAll;
  $("btnCalibreSave").onclick = () => saveCalibrePath(false);
  $("btnCalibreDetect").onclick = detectCalibre;

  $("btnTermsRefresh").onclick = () => loadTerms(false);
  $("btnTermCsvExport").onclick = () => {
    if (S.bookId) window.location = "/api/books/" + encodeURIComponent(S.bookId) + "/termbook/export";
  };
  $("btnTermCsvImport").onclick = () => $("termCsvFile").click();
  $("termCsvFile").onchange = async () => {
    const file = $("termCsvFile").files[0];
    if (!file || !S.bookId) return;
    try {
      const text = await file.text();
      const r = await post("/api/books/" + encodeURIComponent(S.bookId) + "/termbook/import", { text });
      out("termResult", "<span class='ok'>CSV 导入：新增 " + (r.created || 0) +
        "，更新 " + (r.updated || 0) + "，跳过 " + (r.skipped || 0) + "。</span>");
      await loadTerms(true);
    } catch (e) { out("termResult", "<span class='warn'>" + esc(e.message) + "</span>"); }
    $("termCsvFile").value = "";
  };
  $("btnMemoryRebuild").onclick = rebuildMemory;
  $("btnTermsSave").onclick = () => saveTerms(false, true);
  $("btnTermsGenerate").onclick = async () => {
    out("termResult", "正在从全书抽取术语…");
    try {
      const r = await post(termUrl("/generate"), {});
      await loadTerms(true);
      out("termResult", "<span class='ok'>术语表已就绪：" + (r.items || 0) + " 条" +
        (r.cached ? "（此前已生成，直接复用）" : "") + "。</span>");
    } catch (e) { out("termResult", "<span class='warn'>" + esc(e.message) + "</span>"); }
  };
  $("btnTermsRollback").onclick = async () => {
    try {
      await post("/api/books/" + encodeURIComponent(S.bookId) + "/rollback", {});
      await Promise.all([loadTerms(true), loadUnits()]);
      out("termResult", "<span class='ok'>已回滚上一次修改（译文与术语表一并恢复）。</span>");
    } catch (e) { out("termResult", "<span class='warn'>" + esc(e.message) + "</span>"); }
  };
  $("btnTermsRetranslate").onclick = () => markRetranslate();
  $("btnDoubtScan").onclick = () => scanDoubts(true);
  $("btnDoubtNoModel").onclick = () => scanDoubts(false);
  $("btnDoubtSave").onclick = saveDoubts;
  $("btnTermViewTerms").onclick = () => setTermView("terms");
  $("btnTermViewDoubts").onclick = () => setTermView("doubts");
  $("termAppendixToggle").onchange = () =>
    decideTermAppendix($("termAppendixToggle").checked ? "keep" : "drop");

  $("btnOutlineRefresh").onclick = () => loadOutline(false);
  if ($("btnAiReview")) $("btnAiReview").onclick = startAiReview;
  if ($("btnAiReviewCancel")) $("btnAiReviewCancel").onclick = pauseAiReview;
  if ($("btnAiReviewTerminate")) $("btnAiReviewTerminate").onclick = terminateAiReview;
  if ($("btnAiAdoptAll")) $("btnAiAdoptAll").onclick = adoptAllAiIssues;
  if ($("btnAiReviewExpand")) $("btnAiReviewExpand").onclick = toggleAiReviewExpanded;
  if ($("btnAiEditCancel")) $("btnAiEditCancel").onclick = closeAiEdit;
  if ($("btnAiEditConfirm")) $("btnAiEditConfirm").onclick = confirmAiEdit;
  $("btnOutlineSave").onclick = () => saveOutlineNow(false);
  $("btnOutlineRebuild").onclick = async () => {
    try {
      const r = await post(outlineUrl("/rebuild"), {});
      $("drawerState").textContent = "已按新参数重建：" + (r.chapters || 0) + " 章，v" + (r.version || 0);
      await loadOutline(true);
    } catch (e) { $("drawerState").textContent = e.message; }
  };
  $("btnFactsScan").onclick = async () => {
    try {
      const r = await post(bookUrl("/facts/scan"), {});
      if ($("factsState")) $("factsState").textContent = "新增 " + (r.added || 0) + " 条疑点";
      await loadOutline(true);
    } catch (e) { if ($("factsState")) $("factsState").textContent = e.message; }
  };
  $("outlineDrawer").addEventListener("toggle", () => {
    if ($("outlineDrawer").open) loadOutline(true);
  });
  if ($("factsDrawer")) $("factsDrawer").addEventListener("toggle", () => {
    if ($("factsDrawer").open) loadOutline(true);
  });

  $("tplBindSelect").onchange = () => bindTemplate(false);
  $("btnTplBind").onclick = () => bindTemplate(false);
  $("btnTplSaveBind").onclick = () => bindTemplate(false);
  $("btnTplApplyFields").onclick = () => bindTemplate(true);
  $("btnTplUnbind").onclick = () => bindTemplate(false, true);
  $("btnTplNew").onclick = () => newTemplate(false);
  $("btnTplChild").onclick = () => newTemplate(true);
  $("btnTplGlossaryAdd").onclick = addTplGlossaryRow;
  $("btnTplGlossaryToggle").onclick = toggleTplGlossary;
  $("btnTplSaveEdit").onclick = () => saveTemplateEdit(false);
  $("btnTplUndo").onclick = undoTemplateEdit;
  $("btnTplMerge").onclick = openTplMergeBox;
  $("btnTplMergeConfirm").onclick = confirmTplMerge;
  $("btnTplMergeCancel").onclick = () => { $("tplMergeBox").hidden = true; };
  $("btnTplDelete").onclick = deleteCurrentTemplate;
  $("btnReqSave").onclick = saveRequirement;
  $("btnReqRefresh").onclick = () => loadTemplates(false);
  $("btnLearnAnalyze").onclick = addLearnJob;
  $("btnQueueStart").onclick = startLearnQueue;
  $("learnRefs").onchange = () => onLearnFiles("refs");
  $("learnOrigs").onchange = () => onLearnFiles("origs");
  $("learnUseModel").onchange = renderLearnEstimate;
  if ($("learnLevel")) $("learnLevel").onchange = renderLearnEstimate;
  $("btnQueueRefresh").onclick = loadQueue;
  $("btnLearnCurrent").onclick = () => {
    if (!S.tplEditId) {
      out("libOut", "<span class='warn'>请先在左侧选择一个模板，再导入书稿学习。</span>");
      return;
    }
    const t = tplEdit(S.tplEditId) || {};
    localStorage.setItem(LEARN_MERGE_KEY, S.tplEditId);
    renderLearnTargets();
    $("parName").value = t.name || "";
    $("learnPanel").scrollIntoView({ behavior: "smooth", block: "start" });
    out("parOut", "<span class='ok'>学习完成后可在结果里选择合并到《" + esc(t.name || "") +
      "》。选择文件后点「加入待办」，全部加完后点「开始学习」。</span>");
  };
  renderLearnFiles();
  renderLearnEstimate();
  loadQueue();
  setInterval(() => {
    const busy = (S.queueItems || []).some((x) =>
      x.status === "running" || x.status === "queued");
    if (busy || (S.view === "templates" && !STUDIO.session)) loadQueue();
  }, 5000);
  $("btnSourcePrev").onclick = () => sourceStep(-1);
  $("btnSourceNext").onclick = () => sourceStep(1);
  $("btnSourceTop").onclick = () => { S.source.offset = 0; loadSource(); };
  $("sourceDoc").onchange = () => { S.source.docId = $("sourceDoc").value; S.source.offset = 0; loadSource(); };
  $("sourceLimit").onchange = () => { S.source.limit = Number($("sourceLimit").value) || 60; S.source.offset = 0; loadSource(); };
  $("sourceShowIds").onchange = () => { if (S.sourceData) renderSource(S.sourceData); };
  $("btnWebScan").onclick = scanWebBook;
  $("btnWebExportRefresh").onclick = () => loadWebBooks();
  $("btnWebExportSave").onclick = saveWebExport;
  $("btnWebExportDownload").onclick = downloadWebExport;
  $("btnWebExportOpen").onclick = openWebExportFolder;
  $("btnWebExportPicker").onclick = saveWebExportPicker;
  $("btnWebExportCopyPath").onclick = copyWebExportFolder;
  $("webExportSource").onchange = () => {
    const opt = $("webExportSource").selectedOptions[0];
    if (!opt) return;
    const title = (opt.textContent || "").split("（")[0].trim();
    $("webExportPath").value = webExportSuggestion(title, WEB.defaultDir);
    $("webExportPath").dataset.auto = "1";
  };
  $("webExportPath").oninput = () => { $("webExportPath").dataset.auto = "0"; };
  $("btnWebImport").onclick = importWebBook;
  $("btnParSaveDetails").onclick = () => saveStudioDetails(false);
  $("btnParLocalReview").onclick = runLocalReview;
  $("btnParMerge").onclick = mergeStudioSession;
  $("parMergeTarget").onchange = () =>
    localStorage.setItem(LEARN_MERGE_KEY, $("parMergeTarget").value || "");
  if ($("learnReferenceTemplate")) $("learnReferenceTemplate").onchange = () =>
    localStorage.setItem("et.learn.referenceTemplate", $("learnReferenceTemplate").value || "");
  $("btnParSaveTemplate").onclick = saveStudioTemplate;
  $("btnParUndoSave").onclick = undoStudioTemplateSave;
  $("btnParDiscard").onclick = discardStudio;
  $("btnStudioRefresh").onclick = loadStudio;
  $("btnDraftSave").onclick = () => saveDraft(false);
  $("btnDraftClear").onclick = clearDraft;
  $("btnDraftPin").onclick = pinDraft;
}

function finishSplash() {
  const splash = $("splash");
  document.documentElement.classList.remove("booting");
  if (!splash || splash.classList.contains("leaving")) return;
  splash.classList.add("leaving");
  window.setTimeout(() => {
    if (splash.parentNode) splash.parentNode.removeChild(splash);
    loadTemplates(true);
    loadModels(false);
  }, 200);
}

setupTips(); restoreLocal(); setupAutoSave();
setupWindowControls();
applyMobileCapabilities();
window.addEventListener("resize", applyMobileCapabilities);
const bootTasks = [loadStatus(), loadProjects(), loadConnection(), loadTemplates(true)];
bind();
switchPrep(S.prep); switchTermsPage(S.termsPage);
decorateUI(); compactHints(); groupTemplateAdvanced(); syncWorkConn();
setupLearnDrop(); restoreLearnStaging();
loadUsage(false);
let usageTick = 0;
setInterval(() => {
  if (document.hidden) return;
  usageTick += 1;
  if (S.view !== "connect" && usageTick % 3 !== 0) return;
  loadUsage(S.view === "connect");
}, 5000);
window.addEventListener("resize", () => {
  requestAnimationFrame(() => {
    moveGlobalSlider();
    if (S.prep) movePrepSlider();
    if (S.termsPage) moveTermsSlider();
  });
});
if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => {
  moveGlobalSlider(); movePrepSlider(); moveTermsSlider();
});
requestAnimationFrame(moveGlobalSlider);
const splashMinimum = new Promise((resolve) => window.setTimeout(resolve, 520));
Promise.all([Promise.allSettled(bootTasks), splashMinimum]).then(finishSplash);
window.setTimeout(finishSplash, 12000);

function setupDrawerAnimations() {
  document.querySelectorAll("details.drawer").forEach((drawer) => {
    const summary = drawer.querySelector("summary");
    const body = drawer.querySelector(".drawerbody");
    if (!summary || !body) return;
    summary.addEventListener("click", (event) => {
      if (drawer.classList.contains("drawer-closing")) {
        event.preventDefault();
        return;
      }
      if (!drawer.open) {
        drawer.classList.remove("drawer-closing");
        return;
      }
      event.preventDefault();
      drawer.classList.add("drawer-closing");
      let finished = false;
      const finish = () => {
        if (finished) return;
        finished = true;
        drawer.open = false;
        drawer.classList.remove("drawer-closing");
      };
      body.addEventListener("animationend", finish, { once: true });
      setTimeout(finish, 260);
    });
  });
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", setupDrawerAnimations, { once: true });
} else {
  setupDrawerAnimations();
}


/* ---------------- whole-book AI review ---------------- */

function aiReviewUrl() {
  return "/api/books/" + encodeURIComponent(S.bookId) + "/ai-review";
}

/* ---------------- AI review pending queue (§3) ---------------- */

function aiPendingUrl() {
  return aiReviewUrl() + "/pending";
}

function aiPendingStorageKey() {
  return "et_ai_pending_" + (S.bookId || "");
}

function aiDraftKey(issueId) {
  return "et_ai_draft_" + (S.bookId || "") + "_" + (issueId || "");
}

function aiReadLocalQueue() {
  try {
    const raw = window.localStorage.getItem(aiPendingStorageKey());
    if (!raw) return [];
    const list = JSON.parse(raw);
    return Array.isArray(list) ? list.filter((x) => x && x.issue_id) : [];
  } catch (e) { return []; }
}

function aiSaveLocalQueue() {
  try {
    window.localStorage.setItem(aiPendingStorageKey(), JSON.stringify(AI_PENDING_QUEUE || []));
  } catch (e) { /* storage full or unavailable: backend still persists */ }
}

function aiQueuedEntry(issueId) {
  return (AI_PENDING_QUEUE || []).find((x) => x && x.issue_id === issueId) || null;
}

function aiQueueDrop(issueId) {
  AI_PENDING_QUEUE = (AI_PENDING_QUEUE || []).filter((x) => x && x.issue_id !== issueId);
  aiSaveLocalQueue();
}

function aiQueuePush(entry) {
  AI_PENDING_QUEUE = (AI_PENDING_QUEUE || []).filter(
    (x) => x && x.issue_id !== entry.issue_id);
  AI_PENDING_QUEUE.push(entry);
  aiSaveLocalQueue();
}

function aiPersistQueueEntry(entry) {
  if (!S.bookId) return Promise.resolve();
  return post(aiPendingUrl(), {
    issue_id: entry.issue_id,
    text: entry.text || "",
    mode: entry.mode || "adopt",
  }).then((res) => {
    if (res && Array.isArray(res.pending_queue)) {
      // Keep any locally added entries that the backend has not seen yet.
      const remote = res.pending_queue;
      const local = (AI_PENDING_QUEUE || []).filter(
        (x) => !remote.some((r) => r.issue_id === x.issue_id));
      AI_PENDING_QUEUE = remote.concat(local);
      aiSaveLocalQueue();
      updateAiQueueBar();
      updateAiQueuedCards();
    }
  }).catch((e) => {
    if ($("aiQueueMsg")) $("aiQueueMsg").textContent = "入队已保存在本地，稍后自动同步：" + e.message;
  });
}

function aiDeleteQueueEntry(issueId) {
  if (!S.bookId) return Promise.resolve();
  return api(aiPendingUrl() + "/" + encodeURIComponent(issueId), {method: "DELETE"})
    .catch(() => { /* idempotent */ });
}

function aiClearQueueRemote() {
  if (!S.bookId) return Promise.resolve();
  return post(aiPendingUrl() + "/clear", {}).catch(() => { /* best effort */ });
}

function aiMaybeAutoFlush() {
  if (AI_FLUSH_RUNNING) return;
  if ((AI_PENDING_QUEUE || []).length >= AI_QUEUE_AUTO_THRESHOLD) {
    flushAiPendingQueue({keepLatest: AI_QUEUE_KEEP_LATEST, auto: true});
  }
}

function updateAiQueueBar() {
  const bar = $("aiQueueBar");
  if (!bar) return;
  const n = (AI_PENDING_QUEUE || []).length;
  bar.hidden = !n && !AI_FLUSH_RUNNING;
  if ($("aiQueueCount")) $("aiQueueCount").textContent = "待应用 " + n + " 条";
  const flushBtn = $("btnAiQueueFlush");
  if (flushBtn) {
    flushBtn.textContent = "立即应用全部 (" + n + ")";
    flushBtn.disabled = AI_FLUSH_RUNNING || !n;
  }
  const clearBtn = $("btnAiQueueClear");
  if (clearBtn) clearBtn.disabled = AI_FLUSH_RUNNING || !n;
  const spinner = $("aiQueueSpinner");
  if (spinner) spinner.hidden = !AI_FLUSH_RUNNING;
  const hint = $("aiQueueHint");
  if (hint) {
    hint.textContent = AI_FLUSH_RUNNING
      ? "正在应用…最新 " + AI_QUEUE_KEEP_LATEST + " 条保留，可继续点击撤销"
      : "点「采纳建议」即入队；满 " + AI_QUEUE_AUTO_THRESHOLD + " 条自动应用最早的 " +
        (AI_QUEUE_AUTO_THRESHOLD - AI_QUEUE_KEEP_LATEST) + " 条，保留最新 " +
        AI_QUEUE_KEEP_LATEST + " 条可撤销";
  }
}

function updateAiQueuedCards() {
  const box = $("aiReviewIssues");
  if (!box) return;
  const issues = (AI_REVIEW_DATA && AI_REVIEW_DATA.issues) || [];
  box.querySelectorAll(".ai-review-issue").forEach((card) => {
    const btn = card.querySelector(".ai-adopt");
    if (!btn) return;
    const index = Number(btn.dataset.i);
    const issue = issues[index];
    if (!issue) return;
    const entry = aiQueuedEntry(issue.id);
    card.classList.toggle("ai-issue-queued", !!entry);
    const tag = card.querySelector(".ai-issue-queued-tag");
    if (entry) {
      const flushing = AI_FLUSHING_IDS.has(issue.id);
      if (tag) {
        tag.textContent = flushing
          ? (entry.mode === "manual" ? "正在应用…" : "正在采纳…")
          : (entry.mode === "manual" ? "已入队（人工修改）· 再次点击可撤销" : "已入队 · 再次点击可撤销");
      }
      btn.textContent = entry.mode === "manual" ? "撤销修改" : "撤销采纳";
      btn.disabled = flushing;
      btn.classList.toggle("ai-flushing", flushing);
    } else {
      if (tag) tag.textContent = "";
      btn.textContent = "采纳建议";
      btn.disabled = false;
      btn.classList.remove("ai-flushing");
    }
  });
}

function aiMergeQueue(data) {
  const issues = (data && data.issues) || [];
  const valid = new Set(issues.filter((x) => !x.resolved).map((x) => x.id));
  const seen = new Set();
  const merged = [];
  const push = (entry) => {
    if (!entry || !entry.issue_id || !valid.has(entry.issue_id)) return;
    if (seen.has(entry.issue_id)) return;
    seen.add(entry.issue_id);
    merged.push({
      issue_id: entry.issue_id,
      text: String(entry.text || ""),
      mode: entry.mode === "manual" ? "manual" : "adopt",
      queued_at: entry.queued_at || new Date().toISOString(),
    });
  };
  (Array.isArray(data && data.pending_queue) ? data.pending_queue : []).forEach(push);
  const local = aiReadLocalQueue();
  const unsynced = [];
  local.forEach((entry) => {
    const before = merged.length;
    push(entry);
    const remoteHas = Array.isArray(data && data.pending_queue) &&
      data.pending_queue.some((r) => r && r.issue_id === entry.issue_id);
    if (merged.length > before && !remoteHas) unsynced.push(merged[merged.length - 1]);
  });
  AI_PENDING_QUEUE = merged;
  aiSaveLocalQueue();
  unsynced.forEach((entry) => aiPersistQueueEntry(entry));
  return merged;
}

function aiSyncUnitsIntoDom(updatedUnits) {
  (updatedUnits || []).forEach((u) => {
    if (!u || !u.unit_id) return;
    if (S.liveSeen) S.liveSeen[u.unit_id] = u.translation || "";
    const node = document.querySelector("#units [data-id='" + cssEscape(u.unit_id) + "']");
    if (!node) return;
    const body = node.querySelector("[data-role='body']") || node.querySelector(".zh");
    if (body) body.innerHTML = mdInline(u.translation || "（未翻译）");
    const ta = node.querySelector("textarea");
    if (ta && document.activeElement !== ta) ta.value = u.translation || "";
  });
  (AI_REVIEW_DATA.issues || []).forEach((issue) => {
    const hit = (updatedUnits || []).find((u) => u && u.unit_id === issue.unit_id);
    if (hit) issue.translation = hit.translation;
  });
}

function cssEscape(value) {
  if (window.CSS && typeof window.CSS.escape === "function") return window.CSS.escape(value);
  return String(value).replace(/['"\\]/g, "\\$&");
}

async function flushAiPendingQueue(opts) {
  opts = opts || {};
  const keepLatest = Number(opts.keepLatest || 0);
  const auto = !!opts.auto;
  const queue = AI_PENDING_QUEUE || [];
  const flushCount = keepLatest > 0
    ? Math.max(0, queue.length - keepLatest) : queue.length;
  if (flushCount <= 0 || AI_FLUSH_RUNNING) return;
  const batch = queue.slice(0, flushCount);
  if (!batch.length || !S.bookId) return;
  AI_FLUSH_RUNNING = true;
  batch.forEach((x) => AI_FLUSHING_IDS.add(x.issue_id));
  const msg = $("aiQueueMsg");
  if (msg) msg.textContent = (auto ? "自动" : "") + "正在生成并应用 " + batch.length + " 条…";
  updateAiQueueBar();
  batch.forEach((x) => updateAiIssueCard(x.issue_id));
  let res = null;
  let failed = [];
  try {
    res = await post(aiReviewUrl() + "/apply-batch", {
      items: batch, generate_missing: true, snapshot: true, strict_safety: false,
    });
    failed = (res && res.failed) || [];
  } catch (e) {
    failed = [{error: e.message}];
  }
  const appliedIds = (res && res.applied_ids) || [];
  AI_PENDING_QUEUE = (AI_PENDING_QUEUE || []).filter(
    (x) => !appliedIds.includes(x.issue_id));
  aiSaveLocalQueue();
  const issues = (AI_REVIEW_DATA && AI_REVIEW_DATA.issues) || [];
  appliedIds.forEach((id) => {
    const issue = issues.find((x) => x.id === id);
    if (issue) {
      issue.resolved = true;
      issue.resolved_by = issue.resolved_by || "adopt";
      const entry = batch.find((b) => b.issue_id === id);
      if (entry && entry.text) issue.replacement = entry.text;
    }
  });
  if (res && res.updated_units) aiSyncUnitsIntoDom(res.updated_units);
  AI_FLUSH_RUNNING = false;
  AI_FLUSHING_IDS.clear();
  if (failed.length) {
    const text = "部分应用失败（" + failed.length + " 条，仍在队列中，可重试或人工修改）：" +
      failed.slice(0, 3).map((f) => (f.issue_id ? f.issue_id + "：" : "") + (f.error || ""))
        .join("；");
    if (msg) msg.textContent = text;
    if ($("aiReviewMeta")) $("aiReviewMeta").textContent = text;
  } else if (msg) {
    msg.textContent = "已应用 " + appliedIds.length + " 条";
  }
  const box = $("aiReviewIssues");
  const scrollTop = box ? box.scrollTop : 0;
  if (appliedIds.length) {
    AI_RESOLVED_COUNT += appliedIds.length;
    renderAiReview(AI_REVIEW_DATA);
  } else {
    batch.forEach((x) => updateAiIssueCard(x.issue_id));
  }
  if (box) box.scrollTop = scrollTop;
  updateAiQueueBar();
  if (!failed.length && (AI_PENDING_QUEUE || []).length >= AI_QUEUE_AUTO_THRESHOLD) {
    setTimeout(() => flushAiPendingQueue({keepLatest: AI_QUEUE_KEEP_LATEST, auto: true}), 60);
  }
}

async function clearAiPendingQueue() {
  if (AI_FLUSH_RUNNING) return;
  AI_PENDING_QUEUE = [];
  aiSaveLocalQueue();
  updateAiQueueBar();
  updateAiQueuedCards();
  await aiClearQueueRemote();
}

function aiUnitBoxValue(id, text) {
  const el = $(id);
  if (!el) return;
  if ("value" in el) el.value = text || "";
  else el.textContent = text || "";
  aiAutoSizeBox(el);
}

function aiAutoSizeBox(el) {
  if (!el || !el.style) return;
  el.style.height = "auto";
  const max = Math.max(120, Math.round(window.innerHeight * 0.32));
  el.style.height = Math.min(el.scrollHeight + 2, max) + "px";
}

function aiSetPageInert(on) {
  const overlay = $("aiUnitOverlay");
  if (!overlay || !overlay.parentElement) return;
  Array.from(overlay.parentElement.children).forEach((node) => {
    if (node === overlay || node.tagName === "SCRIPT" || node.tagName === "STYLE") return;
    if (on) {
      if (!node.hasAttribute("data-ai-inert")) {
        node.setAttribute("data-ai-inert", "1");
        try { node.inert = true; } catch (e) { /* unsupported */ }
      }
    } else if (node.hasAttribute("data-ai-inert")) {
      node.removeAttribute("data-ai-inert");
      try { node.inert = false; } catch (e) { /* unsupported */ }
    }
  });
}

function copyAiUnitBox(boxId, buttonId) {
  const box = $(boxId);
  const button = $(buttonId);
  if (!box || !button) return;
  const text = "value" in box ? box.value : box.textContent;
  const done = () => {
    const old = button.textContent;
    button.textContent = "已复制";
    setTimeout(() => { button.textContent = old || "复制"; }, 1200);
  };
  const fallback = () => {
    try {
      const wasReadOnly = box.readOnly;
      box.readOnly = false;
      box.focus();
      box.select();
      const ok = document.execCommand("copy");
      box.readOnly = wasReadOnly;
      if (ok) done();
    } catch (e) { /* ignore */ }
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text || "").then(done, fallback);
  } else {
    fallback();
  }
}

const AI_REVIEW_PAGE_LIMIT = 40;
let AI_RESOLVED_COUNT = 0;
let AI_RESOLVED_LOADED = 0;
let AI_RESOLVED_LOADING = false;
let AI_UNRESOLVED_SHOWN = AI_REVIEW_PAGE_LIMIT;
let AI_GROUPS_CACHE = null;

function aiResolvedUrl(offset, limit) {
  return aiReviewUrl() + "/resolved?offset=" + offset + "&limit=" + limit;
}

function isAiAutoAcceptable(x) {
  if (!x) return false;
  if (x.auto_acceptable === true) return true;
  if (x.auto_acceptable === false) return false;
  return !!x.reliable;
}

function aiResolvedLabel(x) {
  const by = String((x && x.resolved_by) || "");
  if (by === "dismiss") return "（已忽略）";
  if (by === "noop") return "（无需改动）";
  if (by === "adopt") return "（采纳 AI 建议）";
  return "（人工修改）";
}

async function dismissAiIssue(issueId) {
  if (!S.bookId || !issueId) return;
  const card = $("aiReviewIssues")
    ? $("aiReviewIssues").querySelector(".ai-review-issue[data-issue-id='" + cssEscape(issueId) + "']")
    : null;
  if (card) card.classList.add("ai-issue-queued");
  try {
    const res = await post(aiReviewUrl() + "/dismiss", {issue_ids: [issueId]});
    (AI_REVIEW_DATA.issues || []).forEach((x) => {
      if (x.id === issueId) { x.resolved = true; x.resolved_by = "dismiss"; }
    });
    if (res && res.resolved_count != null) AI_RESOLVED_COUNT = Number(res.resolved_count) || AI_RESOLVED_COUNT;
    if (res && res.pending_queue != null) AI_PENDING_QUEUE = res.pending_queue;
    AI_GROUPS_CACHE = null;
    if (card && card.parentElement) card.parentElement.removeChild(card);
    const countEl = $("aiReviewCount");
    if (countEl) {
      const unresolved = (AI_REVIEW_DATA.issues || []).filter((x) => !x.resolved).length;
      countEl.textContent = "未处理 " + unresolved + " 条" +
        (AI_RESOLVED_COUNT ? " · 已处理 " + AI_RESOLVED_COUNT + " 条" : "");
    }
    updateAiAdoptAllButton();
    applyAiReviewFilter();
  } catch (e) {
    if (card) card.classList.remove("ai-issue-queued");
    alert("忽略失败：" + e.message);
  }
}

async function dismissAiGroup(issueIds) {
  if (!S.bookId || !issueIds || !issueIds.length) return;
  try {
    const res = await post(aiReviewUrl() + "/dismiss", {issue_ids: issueIds});
    const ids = new Set(issueIds);
    (AI_REVIEW_DATA.issues || []).forEach((x) => {
      if (ids.has(x.id)) { x.resolved = true; x.resolved_by = "dismiss"; }
    });
    if (res && res.resolved_count != null) AI_RESOLVED_COUNT = Number(res.resolved_count) || AI_RESOLVED_COUNT;
    if (res && res.pending_queue != null) AI_PENDING_QUEUE = res.pending_queue;
    AI_GROUPS_CACHE = null;
    renderAiGroups();
  } catch (e) {
    alert("整组忽略失败：" + e.message);
  }
}

async function adoptAiGroup(group) {
  if (!S.bookId || !group || !group.issue_ids || !group.issue_ids.length) return;
  if (AI_BATCH_RUNNING) return;
  const ids = group.issue_ids.slice();
  const issues = AI_REVIEW_DATA.issues || [];
  const items = ids.map((id) => {
    const x = issues.find((it) => it.id === id) || {};
    return {issue_id: id, text: x.replacement || "", mode: "adopt"};
  });
  const needGen = items.some((it) => !it.text);
  AI_BATCH_RUNNING = true;
  ids.forEach((id) => AI_FLUSHING_IDS.add(id));
  try {
    const res = await post(aiReviewUrl() + "/apply-batch",
      {items: items, generate_missing: needGen, snapshot: true, strict_safety: false});
    const appliedIds = (res && res.applied_ids) || [];
    issues.forEach((x) => {
      if (appliedIds.includes(x.id)) { x.resolved = true; x.resolved_by = x.resolved_by || "adopt"; }
    });
    if (res && res.updated_units) aiSyncUnitsIntoDom(res.updated_units);
    if (res && res.resolved_count != null) AI_RESOLVED_COUNT = Number(res.resolved_count) || AI_RESOLVED_COUNT;
    if (res && res.pending_queue != null) AI_PENDING_QUEUE = res.pending_queue;
    const failed = (res && res.failed) || [];
    if (failed.length) {
      alert("整组采纳完成 " + appliedIds.length + "/" + ids.length + " 条；失败：\n" +
        failed.slice(0, 5).map((f) => (f.issue_id ? f.issue_id + "：" : "") + (f.error || "")).join("\n"));
    }
  } catch (e) {
    alert("整组采纳失败：" + e.message);
  } finally {
    AI_BATCH_RUNNING = false;
    ids.forEach((id) => AI_FLUSHING_IDS.delete(id));
    AI_GROUPS_CACHE = null;
    renderAiGroups();
  }
}

async function loadAiGroups() {
  if (!S.bookId) return null;
  if (AI_GROUPS_CACHE) return AI_GROUPS_CACHE;
  try {
    const data = await api(aiReviewUrl() + "/groups");
    AI_GROUPS_CACHE = data || {groups: [], ungrouped_count: 0};
  } catch (e) {
    AI_GROUPS_CACHE = {groups: [], ungrouped_count: 0};
  }
  return AI_GROUPS_CACHE;
}

async function renderAiGroups() {
  const box = $("aiReviewIssues");
  if (!box) return;
  box.innerHTML = "<div class='cap'>正在加载分组…</div>";
  const data = await loadAiGroups();
  const groups = (data && data.groups) || [];
  if (!groups.length) {
    box.innerHTML = "<div class='cap'>暂无重复词条/人名分组。</div>";
    return;
  }
  const html = groups.map((g, i) => {
    const label = esc(g.label || g.key || "未命名");
    const count = Number(g.count || 0);
    const high = Number(g.high_count || 0);
    const sample = esc(g.sample_problem || "");
    return "<div class='ai-group-card' data-group-i='" + i + "'>" +
      "<div class='ai-group-head'><span>" + label + "</span>" +
      "<span class='ai-group-count'>· 影响 " + count + " 处（高置信 " + high + " 条）</span></div>" +
      (sample ? "<div class='ai-group-sample'>" + sample + "</div>" : "") +
      "<div class='ai-group-actions'>" +
      "<button class='mini ai-group-adopt' type='button' data-i='" + i + "'>整组采纳</button>" +
      "<button class='mini ai-group-dismiss' type='button' data-i='" + i + "'>整组忽略</button>" +
      "</div></div>";
  }).join("");
  box.innerHTML = html;
  box.querySelectorAll(".ai-group-adopt").forEach((btn) => {
    btn.onclick = () => adoptAiGroup(groups[Number(btn.dataset.i)]);
  });
  box.querySelectorAll(".ai-group-dismiss").forEach((btn) => {
    btn.onclick = () => dismissAiGroup(groups[Number(btn.dataset.i)].issue_ids || []);
  });
}

function updateAiAdoptAllButton() {
  const button = $("btnAiAdoptAll");
  if (!button) return;
  const unresolved = (AI_REVIEW_DATA.issues || []).filter((x) => !x.resolved);
  const autoList = unresolved.filter(isAiAutoAcceptable);
  const n = autoList.length;
  if (AI_BATCH_RUNNING) {
    button.hidden = false;
    button.disabled = true;
    return;
  }
  button.hidden = n === 0;
  button.disabled = n === 0;
  button.textContent = "一键接受高置信（" + n + "）";
}

function aiIssueCardHtml(x, index) {
  const sev = String(x.severity || "medium");
  const typ = String(x.type || "other");
  const confidence = String(x.confidence || "medium");
  const confLabel = { high: "高可信", medium: "中可信", low: "低可信" }[confidence] || "待判断";
  const typeLabel = {
    logic: "逻辑", contradiction: "自相矛盾", reference: "指代",
    negation: "否定/条件", term: "术语", typo: "文字", omission: "漏译",
    other: "其他",
  };
  const sevLabel = { high: "高", medium: "中", low: "低" };
  const quoteText = (x.type === "omission" &&
      (String(x.quote || "").includes("尚未翻译") || String(x.quote || "").includes("无译文")))
    ? (x.original || x.quote || "") : (x.quote || "");
  return "<div class='ai-review-issue sev-" + esc(sev) +
    (x.resolved ? " ai-review-issue-resolved" : "") +
    "' data-issue-id='" + esc(x.id || "") + "' data-reliable='" + (x.reliable ? "1" : "0") + "'>" +
    "<div class='ai-review-issue-head'><b>" + esc(typeLabel[typ] || typ) +
    "</b><span class='tag2'>" + esc(sevLabel[sev] || sev) + "</span>" +
    "<span class='tag2 conf-" + esc(confidence) + "'>" + esc(confLabel) + "</span>" +
    (x.unit_id ? "<span class='cap'>" + esc(x.unit_id) + "</span>" : "") + "</div>" +
    (!x.resolved && x.block_reason && confidence === "high"
      ? "<span class='ai-block-reason'>留人工：" + esc(x.block_reason) + "</span>" : "") +
    (quoteText ? "<div class='ai-review-quote'>" + esc(quoteText) + "</div>" : "") +
    "<div>" + esc(x.problem || "") + "</div>" +
    (x.suggestion ? "<div class='ai-review-suggest'>建议：" + esc(x.suggestion) + "</div>" : "") +
    "<div class='ai-issue-queued-tag'></div>" +
    "<div class='ai-review-actions'>" +
    (x.resolved ? "" :
      "<button class='mini ai-adopt' type='button' data-i='" + esc(index) + "'>采纳建议</button>" +
      "<button class='mini ai-manual' type='button' data-i='" + esc(index) + "'>人工修改</button>" +
      "<button class='mini ai-dismiss' type='button' data-id='" + esc(x.id || "") + "'>忽略</button>") +
    "<button class='mini ai-unit' type='button' data-i='" + esc(index) + "'>显示原文段落</button>" +
    "</div>" +
    (x.resolved
      ? "<div class='ai-review-resolved'>已处理" + aiResolvedLabel(x) + "</div>"
      : "") +
    "</div>";
}

function bindAiIssueButtons(scope) {
  if (!scope) return;
  scope.querySelectorAll(".ai-adopt").forEach((btn) => {
    btn.onclick = () => adoptAiIssue(Number(btn.dataset.i));
  });
  scope.querySelectorAll(".ai-manual").forEach((btn) => {
    btn.onclick = () => manualAiIssue(Number(btn.dataset.i));
  });
  scope.querySelectorAll(".ai-unit").forEach((btn) => {
    btn.onclick = () => showAiUnit(Number(btn.dataset.i));
  });
  scope.querySelectorAll(".ai-dismiss").forEach((btn) => {
    btn.onclick = () => dismissAiIssue(btn.dataset.id);
  });
}

function updateAiIssueCard(issueId) {
  const box = $("aiReviewIssues");
  if (!box || !issueId) return;
  const card = box.querySelector(".ai-review-issue[data-issue-id='" + cssEscape(issueId) + "']");
  if (!card) return;
  const btn = card.querySelector(".ai-adopt");
  if (!btn) return;
  const entry = aiQueuedEntry(issueId);
  card.classList.toggle("ai-issue-queued", !!entry);
  const tag = card.querySelector(".ai-issue-queued-tag");
  if (entry) {
    const flushing = AI_FLUSHING_IDS.has(issueId);
    if (tag) {
      tag.textContent = flushing
        ? (entry.mode === "manual" ? "正在应用…" : "正在采纳…")
        : (entry.mode === "manual" ? "已入队（人工修改）· 再次点击可撤销" : "已入队 · 再次点击可撤销");
    }
    btn.textContent = entry.mode === "manual" ? "撤销修改" : "撤销采纳";
    btn.disabled = flushing;
    btn.classList.toggle("ai-flushing", flushing);
  } else {
    if (tag) tag.textContent = "";
    btn.textContent = "采纳建议";
    btn.disabled = false;
    btn.classList.remove("ai-flushing");
  }
}

function renderAiUnresolvedPage() {
  const box = $("aiReviewIssues");
  if (!box) return;
  const issues = (AI_REVIEW_DATA && AI_REVIEW_DATA.issues) || [];
  const unresolved = issues.filter((x) => !x.resolved);
  const shown = unresolved.slice(0, AI_UNRESOLVED_SHOWN);
  const html = shown.map((x) => aiIssueCardHtml(x, issues.indexOf(x))).join("") ||
    "<div class='cap'>没有未处理的审阅问题。</div>";
  const more = unresolved.length > AI_UNRESOLVED_SHOWN
    ? "<button class='mini ai-load-more' id='btnAiMoreUnresolved' type='button'>加载更多未处理建议（剩余 " +
      (unresolved.length - AI_UNRESOLVED_SHOWN) + " 条）</button>"
    : "";
  box.innerHTML = html + more;
  bindAiIssueButtons(box);
  const moreBtn = $("btnAiMoreUnresolved");
  if (moreBtn) moreBtn.onclick = () => {
    AI_UNRESOLVED_SHOWN += AI_REVIEW_PAGE_LIMIT;
    renderAiUnresolvedPage();
    applyAiReviewFilter();
    updateAiQueuedCards();
  };
  applyAiReviewFilter();
  updateAiQueuedCards();
}

function renderAiResolvedArchive() {
  const box = $("aiReviewIssues");
  if (!box) return;
  const n = AI_RESOLVED_COUNT;
  if (!n) return;
  const details = document.createElement("details");
  details.className = "ai-resolved-archive";
  details.id = "aiResolvedArchive";
  details.innerHTML = "<summary>已处理 " + n + " 条（点击展开查看）</summary>" +
    "<div class='ai-resolved-list' id='aiResolvedList'></div>" +
    "<button class='mini ai-load-more' id='btnAiMoreResolved' type='button' hidden>加载更多已处理</button>";
  box.appendChild(details);
  details.addEventListener("toggle", () => {
    if (details.open && !AI_RESOLVED_LOADED) loadAiResolvedPage();
  });
  const more = details.querySelector("#btnAiMoreResolved");
  if (more) more.onclick = () => loadAiResolvedPage();
}

async function loadAiResolvedPage() {
  if (AI_RESOLVED_LOADING || !S.bookId) return;
  AI_RESOLVED_LOADING = true;
  const list = $("aiResolvedList");
  const more = $("btnAiMoreResolved");
  if (more) { more.disabled = true; more.textContent = "加载中…"; }
  try {
    const data = await api(aiResolvedUrl(AI_RESOLVED_LOADED, AI_REVIEW_PAGE_LIMIT));
    const items = (data && data.items) || [];
    if (list) {
      const frag = document.createElement("div");
      frag.innerHTML = items.map((x) => aiIssueCardHtml(x, -1)).join("");
      bindAiIssueButtons(frag);
      Array.from(frag.children).forEach((c) => list.appendChild(c));
    }
    AI_RESOLVED_LOADED += items.length;
    if (more) {
      more.hidden = !(data && data.has_more);
      more.disabled = false;
      more.textContent = "加载更多已处理";
    }
  } catch (e) {
    if (more) { more.disabled = false; more.textContent = "加载更多已处理"; }
  } finally {
    AI_RESOLVED_LOADING = false;
  }
}

function renderAiReview(data) {
  const panel = $("aiReviewPanel");
  if (!panel) return;
  data = data || {};
  const state = String(data.state || "idle");
  const issues = data.issues || [];
  if (state === "idle" && !issues.length) {
    if (panel.classList.contains("expanded")) setAiReviewExpanded(false);
    panel.hidden = true;
  } else if (state !== "idle" || issues.length) panel.hidden = false;
  const label = {
    idle: "", running: "正在通篇审阅", done: "审阅完成",
    paused: "审阅已暂停", failed: "审阅失败", cancelled: "审阅已暂停",
    interrupted: "审阅已中断（已有问题仍可处理）",
  }[state] || state;
  if ($("aiReviewState")) $("aiReviewState").textContent = label || "AI 通篇审阅";
  const total = Number(data.total || 0), done = Number(data.done || 0);
  const bits = [];
  if (total) bits.push(done + "/" + total + " 批");
  if (data.message) bits.push(String(data.message));
  if (data.elapsed_sec) bits.push("用时 " + data.elapsed_sec + "s");
  if ($("aiReviewMeta")) $("aiReviewMeta").textContent = bits.join(" · ");
  const running = state === "running" || !!data.running;
  const resumable = !running && ["paused", "interrupted", "failed", "cancelled"].includes(state);
  if (AI_BUTTON_PENDING === "pause" && !running) AI_BUTTON_PENDING = "";
  if (AI_BUTTON_PENDING === "resume" && running) AI_BUTTON_PENDING = "";
  if (AI_BUTTON_PENDING === "terminate" && state === "idle") AI_BUTTON_PENDING = "";
  if ($("btnAiReviewCancel")) $("btnAiReviewCancel").hidden = true;
  const reviewButton = $("btnAiReview");
  if (reviewButton) {
    reviewButton.classList.toggle("running", running);
    reviewButton.classList.toggle("resume", resumable);
    if (running) {
      reviewButton.disabled = AI_BUTTON_PENDING === "pause";
      reviewButton.textContent = AI_BUTTON_PENDING === "pause" ? "正在暂停…" : "暂停审阅";
      reviewButton.onclick = pauseAiReview;
    } else if (resumable) {
      reviewButton.disabled = AI_BUTTON_PENDING === "resume";
      reviewButton.textContent = AI_BUTTON_PENDING === "resume" ? "正在继续…" : "继续审阅";
      reviewButton.onclick = resumeAiReview;
    } else {
      reviewButton.disabled = false;
      reviewButton.textContent = "AI 通篇审阅";
      reviewButton.onclick = startAiReview;
    }
  }
  const terminateButton = $("btnAiReviewTerminate");
  if (terminateButton) {
    terminateButton.hidden = !resumable;
    terminateButton.disabled = AI_BUTTON_PENDING === "terminate";
  }
  const box = $("aiReviewIssues");
  if (!box) return;
  AI_REVIEW_DATA = {issues: issues};
  aiMergeQueue(data);
  const unresolved = issues.filter((x) => !x.resolved);
  const resolved = issues.filter((x) => x.resolved);
  AI_RESOLVED_COUNT = Number(data.resolved_count != null ? data.resolved_count : resolved.length) || 0;
  AI_RESOLVED_LOADED = 0;
  AI_UNRESOLVED_SHOWN = AI_REVIEW_PAGE_LIMIT;
  const reliable = unresolved.filter(isAiAutoAcceptable);
  const manualOnly = unresolved.filter((x) => !isAiAutoAcceptable(x));
  if ($("aiReviewCount")) {
    $("aiReviewCount").textContent = "未处理 " + unresolved.length + " 条" +
      (AI_RESOLVED_COUNT ? " · 已处理 " + AI_RESOLVED_COUNT + " 条" : "");
  }
  const allButton = $("btnAiAdoptAll");
  if (allButton) {
    const autoN = reliable.length;
    allButton.hidden = running || autoN === 0;
    allButton.disabled = AI_BATCH_RUNNING || autoN === 0;
    allButton.textContent = AI_BATCH_RUNNING
      ? "正在接受高置信建议…"
      : "一键接受高置信（" + autoN + "）";
  }
  const filters = $("aiReviewFilters");
  if (filters) {
    filters.hidden = !issues.length;
    const defs = [
      ["manual", "需人工 " + manualOnly.length],
      ["auto", "高置信可自动 " + reliable.length],
      ["groups", "按词条分组 " + (AI_GROUPS_CACHE && AI_GROUPS_CACHE.groups ? AI_GROUPS_CACHE.groups.length : 0)],
      ["all", "全部 " + unresolved.length],
    ];
    filters.querySelectorAll("[data-review-filter]").forEach((btn) => {
      const key = btn.dataset.reviewFilter;
      const pair = defs.find((d) => d[0] === key) || [key, ""];
      btn.textContent = pair[1];
      btn.classList.toggle("active", key === AI_REVIEW_FILTER);
      btn.onclick = () => {
        AI_REVIEW_FILTER = key;
        if (key === "groups") {
          renderAiGroups();
        } else {
          renderAiUnresolvedPage();
        }
        filters.querySelectorAll("[data-review-filter]").forEach((b) =>
          b.classList.toggle("active", b.dataset.reviewFilter === key));
      };
    });
  }
  if (!issues.length && !AI_RESOLVED_COUNT) {
    box.innerHTML = state === "done"
      ? "<div class='cap'>没有发现可定位的逻辑或低级错误；仍建议人工复核关键论证。</div>"
      : "";
    updateAiQueueBar();
    updateAiQueuedCards();
    return;
  }
  renderAiUnresolvedPage();
  renderAiResolvedArchive();
  updateAiQueueBar();
  updateAiQueuedCards();
}

let _pollAiReviewInflight = false;
async function pollAiReview() {
  if (!S.bookId || _pollAiReviewInflight) return;
  _pollAiReviewInflight = true;
  try {
    const data = await api(aiReviewUrl());
    const state = String(data.state || "");
    const previous = S.aiReviewLastState || "";
    renderAiReview(data);
    if (!window.AndroidBackground && previous === "running"
        && ["done", "failed", "interrupted", "cancelled"].includes(state)) {
      const ok = state === "done";
      const count = (data.issues || []).filter((x) => !x.resolved).length;
      notifyCompletion(
        "ai-review:" + S.bookId + ":" + (data.finished_at || "") + ":" + state,
        ok ? "AI 通篇审阅完成" : "AI 通篇审阅已中断",
        ok ? "发现 " + count + " 条待处理问题；打开应用查看审阅结果。"
           : (data.message || "审阅任务已停止，打开应用继续。"),
        !ok, true);
    }
    S.aiReviewLastState = state;
    if (state !== "running" && !data.running) {
      if (AI_REVIEW_TIMER) { clearInterval(AI_REVIEW_TIMER); AI_REVIEW_TIMER = null; }
    }
  } catch (e) { /* review polling is non-critical */ }
  finally { _pollAiReviewInflight = false; }
}

async function startAiReview() {
  if (!S.bookId) return;
  const ok = typeof showAppConfirm === "function"
    ? await showAppConfirm("AI 通篇审阅",
        "AI 会分批通读全书原文与译文，检查逻辑谬误、自相矛盾、指代/否定错误、术语不一致、漏译和文字错误。耗时和模型消耗取决于全书长度，是否修改仍由你决定。",
        "开始审阅")
    : confirm("AI 会分批通读全书，可能耗时并消耗模型额度，继续吗？");
  if (!ok) return;
  if ($("btnAiReview")) {
    $("btnAiReview").disabled = true;
    $("btnAiReview").textContent = "正在启动审阅…";
  }
  if ($("aiReviewPanel")) $("aiReviewPanel").hidden = false;
  if ($("aiReviewState")) $("aiReviewState").textContent = "准备审阅…";
  try {
    const data = await post(aiReviewUrl(), {});
    renderAiReview(data);
    if (AI_REVIEW_TIMER) clearInterval(AI_REVIEW_TIMER);
    AI_REVIEW_TIMER = setInterval(pollAiReview, 1600);
  } catch (e) {
    if ($("btnAiReview")) $("btnAiReview").disabled = false;
    if ($("aiReviewState")) $("aiReviewState").textContent = "审阅启动失败";
    if ($("aiReviewMeta")) $("aiReviewMeta").textContent = e.message;
  }
}

async function loadAiReview() {
  if (!S.bookId) return;
  try {
    const data = await api(aiReviewUrl() + "?include_resolved=0");
    renderAiReview(data);
    if ((data.state === "running" || data.running) && !AI_REVIEW_TIMER) {
      AI_REVIEW_TIMER = setInterval(pollAiReview, 1600);
    }
  } catch (e) { /* no review yet */ }
}

async function pauseAiReview() {
  if (!S.bookId) return;
  AI_BUTTON_PENDING = "pause";
  if ($("btnAiReview")) {
    $("btnAiReview").disabled = true;
    $("btnAiReview").textContent = "正在暂停…";
  }
  try {
    const data = await post(aiReviewUrl() + "/pause", {});
    renderAiReview(data);
    if (AI_REVIEW_TIMER) clearInterval(AI_REVIEW_TIMER);
    AI_REVIEW_TIMER = setInterval(pollAiReview, 1200);
  } catch (e) {
    AI_BUTTON_PENDING = "";
    if ($("aiReviewMeta")) $("aiReviewMeta").textContent = "暂停失败：" + e.message;
  }
}

async function resumeAiReview() {
  if (!S.bookId) return;
  AI_BUTTON_PENDING = "resume";
  if ($("btnAiReview")) {
    $("btnAiReview").disabled = true;
    $("btnAiReview").textContent = "正在继续…";
  }
  try {
    const data = await post(aiReviewUrl() + "/resume", {});
    renderAiReview(data);
    if (AI_REVIEW_TIMER) clearInterval(AI_REVIEW_TIMER);
    AI_REVIEW_TIMER = setInterval(pollAiReview, 1400);
  } catch (e) {
    AI_BUTTON_PENDING = "";
    if ($("aiReviewMeta")) $("aiReviewMeta").textContent = "继续失败：" + e.message;
    alert("继续审阅失败：" + e.message);
  }
}

async function terminateAiReview() {
  if (!S.bookId) return;
  if (typeof showAppConfirm === "function" &&
      !await showAppConfirm("彻底终止审阅",
        "将放弃当前所有审阅结果，回到尚未开始审阅的状态。这个操作不可撤销。",
        "彻底终止")) return;
  AI_BUTTON_PENDING = "terminate";
  if ($("btnAiReviewTerminate")) $("btnAiReviewTerminate").disabled = true;
  try {
    const data = await post(aiReviewUrl() + "/terminate", {});
    if (AI_REVIEW_TIMER) { clearInterval(AI_REVIEW_TIMER); AI_REVIEW_TIMER = null; }
    AI_BUTTON_PENDING = "";
    setAiReviewExpanded(false);
    if ($("aiReviewIssues")) $("aiReviewIssues").innerHTML = "";
    if ($("aiReviewPanel")) $("aiReviewPanel").hidden = true;
    if ($("aiReviewState")) $("aiReviewState").textContent = "AI 通篇审阅";
    if ($("aiReviewMeta")) $("aiReviewMeta").textContent = "";
    renderAiReview(data || {state: "idle", issues: []});
  } catch (e) {
    AI_BUTTON_PENDING = "";
    if ($("aiReviewMeta")) $("aiReviewMeta").textContent = "终止失败：" + e.message;
    alert("彻底终止失败：" + e.message);
  }
}



async function adoptAiIssue(index) {
  const issue = (AI_REVIEW_DATA.issues || [])[index];
  if (!issue || issue.resolved) return;
  if (AI_FLUSHING_IDS.has(issue.id)) return;
  const existing = aiQueuedEntry(issue.id);
  if (existing) {
    aiQueueDrop(issue.id);
    updateAiQueueBar();
    updateAiIssueCard(issue.id);
    aiDeleteQueueEntry(issue.id);
    return;
  }
  const entry = {
    issue_id: issue.id,
    text: issue.replacement || "",
    mode: "adopt",
    queued_at: new Date().toISOString(),
  };
  aiQueuePush(entry);
  updateAiQueueBar();
  updateAiIssueCard(issue.id);
  if ($("aiReviewMeta")) $("aiReviewMeta").textContent = "已加入待应用队列";
  aiPersistQueueEntry(entry);
  aiMaybeAutoFlush();
}

async function adoptAllAiIssues() {
  const unresolved = (AI_REVIEW_DATA.issues || []).filter((x) => !x.resolved);
  const list = unresolved.filter(isAiAutoAcceptable);
  const heldBack = unresolved.length - list.length;
  if (!list.length || AI_BATCH_RUNNING) return;
  const ok = typeof showAppConfirm === "function"
    ? await showAppConfirm("一键接受高置信",
        "将极速应用 " + list.length + " 条高置信安全建议（纯本地，无需等待大模型）；其余 " +
        heldBack + " 条中/低置信或语义建议将保留供人工复核。",
        "开始接受")
    : confirm("将极速应用 " + list.length + " 条高置信安全建议；其余 " + heldBack + " 条保留人工复核，继续吗？");
  if (!ok) return;
  AI_BATCH_RUNNING = true;
  AI_FLUSH_RUNNING = true;
  const items = list.map((x) => ({issue_id: x.id, text: x.replacement || "", mode: "adopt"}));
  items.forEach((it) => AI_FLUSHING_IDS.add(it.issue_id));
  const button = $("btnAiAdoptAll");
  const spinner = "<span class='et-spinner'></span>";
  if (button) {
    button.disabled = true; button.hidden = false;
    button.innerHTML = spinner + "正在应用 " + list.length + " 条…";
  }
  if ($("aiQueueSpinner")) $("aiQueueSpinner").hidden = false;
  if ($("aiQueueMsg")) $("aiQueueMsg").textContent = "正在应用 " + list.length + " 条…";
  let applied = 0;
  let failed = [];
  let res = null;
  try {
    res = await post(aiReviewUrl() + "/apply-batch",
      {items: items, generate_missing: false, snapshot: true, strict_safety: true});
    applied = Number((res && res.applied) || 0);
    failed = (res && res.failed) || [];
  } catch (e) {
    failed = [{error: e.message}];
  }
  const appliedIds = (res && res.applied_ids) || [];
  AI_PENDING_QUEUE = (AI_PENDING_QUEUE || []).filter(
    (x) => !appliedIds.includes(x.issue_id));
  aiSaveLocalQueue();
  (AI_REVIEW_DATA.issues || []).forEach((x) => {
    if (appliedIds.includes(x.id)) { x.resolved = true; x.resolved_by = x.resolved_by || "adopt"; }
  });
  if (res && res.updated_units) aiSyncUnitsIntoDom(res.updated_units);
  if (res && res.resolved_count != null) AI_RESOLVED_COUNT = Number(res.resolved_count) || AI_RESOLVED_COUNT;
  if (res && res.pending_queue != null) AI_PENDING_QUEUE = res.pending_queue;
  AI_BATCH_RUNNING = false;
  AI_FLUSH_RUNNING = false;
  AI_FLUSHING_IDS.clear();
  AI_GROUPS_CACHE = null;
  if ($("aiQueueSpinner")) $("aiQueueSpinner").hidden = true;
  if ($("aiQueueMsg")) $("aiQueueMsg").textContent = failed.length
    ? "部分失败 " + failed.length + " 条" : "已应用 " + applied + " 条";
  const box = $("aiReviewIssues");
  const scrollTop = box ? box.scrollTop : 0;
  renderAiReview(AI_REVIEW_DATA);
  if (box) box.scrollTop = scrollTop;
  if (failed.length) {
    alert("批量采纳完成 " + applied + "/" + list.length + " 条；失败：\n" +
      failed.slice(0, 5).map((f) => (f.issue_id ? f.issue_id + "：" : "") + (f.error || "")).join("\n"));
  }
}

function manualAiIssue(index) {
  const issue = (AI_REVIEW_DATA.issues || [])[index];
  if (!issue) return;
  AI_EDIT_INDEX = index;
  if ($("aiEditSource")) {
    $("aiEditSource").textContent = issue.original
      ? "原文：" + issue.original
      : (issue.quote ? "相关引文：" + issue.quote : "");
  }
  if ($("aiEditText")) {
    const queued = aiQueuedEntry(issue.id);
    let draft = "";
    try { draft = window.localStorage.getItem(aiDraftKey(issue.id)) || ""; } catch (e) { draft = ""; }
    $("aiEditText").value = (queued && queued.mode === "manual" && queued.text) ? queued.text
      : (draft || issue.translation || (issue.type === "omission" ? "" : (issue.quote || "")));
    $("aiEditOverlay").hidden = false;
    $("aiEditText").focus();
  }
}

function closeAiEdit() {
  AI_EDIT_INDEX = -1;
  if ($("aiEditOverlay")) $("aiEditOverlay").hidden = true;
}

async function confirmAiEdit() {
  const issue = (AI_REVIEW_DATA.issues || [])[AI_EDIT_INDEX];
  if (!issue || !$("aiEditText")) return;
  const text = $("aiEditText").value.trim();
  if (!text) {
    if ($("aiEditSource")) $("aiEditSource").textContent = "修改内容不能为空";
    return;
  }
  if ($("btnAiEditConfirm")) $("btnAiEditConfirm").disabled = true;
  const entry = {
    issue_id: issue.id, text: text, mode: "manual",
    queued_at: new Date().toISOString(),
  };
  aiQueuePush(entry);
  try { window.localStorage.removeItem(aiDraftKey(issue.id)); } catch (e) { /* ignore */ }
  closeAiEdit();
  updateAiQueueBar();
  updateAiIssueCard(issue.id);
  if ($("aiReviewMeta")) $("aiReviewMeta").textContent = "已加入待应用队列（人工修改）";
  aiPersistQueueEntry(entry);
  aiMaybeAutoFlush();
  if ($("btnAiEditConfirm")) $("btnAiEditConfirm").disabled = false;
}

/* ---------------- online dictionary popup ---------------- */
let DICT_TIMER = null;
let DICT_REQUEST = 0;
let DICT_RECT = null;
let DICT_STATE = null;
let DICT_MODE = "definition";

function dictPopup() { return $("dictPopup"); }

function closeDictionary() {
  DICT_REQUEST += 1;
  if (DICT_TIMER) { clearTimeout(DICT_TIMER); DICT_TIMER = null; }
  if (dictPopup()) dictPopup().hidden = true;
}

function placeDictionary(rect) {
  const popup = dictPopup();
  if (!popup) return;
  popup.hidden = false;
  popup.style.left = "10px";
  popup.style.top = "10px";
  const width = popup.offsetWidth;
  const height = popup.offsetHeight;
  let left = rect.left + (rect.width || 0) / 2 - width / 2;
  left = Math.max(10, Math.min(left, window.innerWidth - width - 10));
  let top = rect.bottom + 8;
  if (top + height > window.innerHeight - 10) {
    top = Math.max(10, rect.top - height - 8);
  }
  popup.style.left = left + "px";
  popup.style.top = top + "px";
}

function dictHead(word, language) {
  return "<div class='dict-word'>" + esc(word) + "</div>" +
    "<div class='dict-lang'>" + esc(language || "") + "</div>";
}

function cleanDictWord(value) {
  let word = String(value || "").replace(/\s+/g, " ").trim();
  word = word.replace(/^[\s"'“”‘’.,;:!?()\[\]{}<>。，、；：！？（）【】《》]+/, "")
    .replace(/[\s"'“”‘’.,;:!?()\[\]{}<>。，、；：！？（）【】《》]+$/, "");
  if (!word || word.length > 60 || /\n/.test(word)) return "";
  return word;
}

function showDictionaryWord(word, rect, mode) {
  const popup = dictPopup();
  if (!popup) return;
  mode = mode === "chinese" ? "chinese" : "definition";
  DICT_MODE = mode;
  DICT_RECT = rect;
  DICT_STATE = {word: word, rect: rect};
  popup.hidden = false;
  if ($("dictModes")) $("dictModes").hidden = true;
  if ($("dictHead")) $("dictHead").innerHTML = dictHead(word, "正在查询…");
  if ($("dictBody")) $("dictBody").innerHTML = "<div class='dict-loading'>正在联网查询…</div>";
  placeDictionary(rect);
  const request = ++DICT_REQUEST;
  api("/api/dictionary?q=" + encodeURIComponent(word) +
      "&mode=" + encodeURIComponent(mode)).then((data) => {
    if (request !== DICT_REQUEST || !dictPopup() || dictPopup().hidden) return;
    if ($("dictHead")) {
      $("dictHead").innerHTML = dictHead(data.word || word,
        data.language_label || data.language || "");
    }
    const isChinese = data.mode === "chinese";
    const parts = [];
    if (data.translation) {
      parts.push("<div class='dict-section'><div class='dict-label'>" +
        (isChinese ? "中文释义" : "英文对应") + "</div>" +
        "<div class='dict-translation'>" + esc(data.translation) + "</div></div>");
    }
    const defs = data.definitions || [];
    if (defs.length) {
      parts.push("<div class='dict-section'><div class='dict-label'>英文释义</div><ol class='dict-defs'>" +
        defs.map((d) => "<li>" + (d.pos ? "<span class='dict-pos'>" + esc(d.pos) + "</span>" : "") +
          "<span>" + esc(d.definition) + "</span></li>").join("") + "</ol></div>");
    }
    if (!parts.length) parts.push("<div class='dict-empty'>没有查到释义。</div>");
    if (data.source) parts.push("<div class='dict-source'>来源：" + esc(data.source) + "</div>");
    if ($("dictBody")) $("dictBody").innerHTML = parts.join("");
    const modes = $("dictModes");
    if (modes) {
      modes.hidden = false;
      const defButton = $("btnDictDefinition");
      const zhButton = $("btnDictChinese");
      if (defButton) {
        defButton.textContent = data.definition_label || "英文词典";
        defButton.classList.toggle("active", data.mode !== "chinese");
        defButton.onclick = () => showDictionaryWord(
          DICT_STATE.word, DICT_STATE.rect, "definition");
      }
      if (zhButton) {
        zhButton.textContent = data.chinese_label || "英汉词典";
        zhButton.classList.toggle("active", data.mode === "chinese");
        zhButton.onclick = () => showDictionaryWord(
          DICT_STATE.word, DICT_STATE.rect, "chinese");
      }
    }
    if (DICT_RECT) placeDictionary(DICT_RECT);
  }).catch((e) => {
    if (request !== DICT_REQUEST) return;
    if ($("dictHead")) $("dictHead").innerHTML = dictHead(word, "查询失败");
    if ($("dictBody")) $("dictBody").innerHTML =
      "<div class='dict-empty'>" + esc(e.message || "联网词典暂时不可用") + "</div>";
    if (DICT_RECT) placeDictionary(DICT_RECT);
  });
}

function selectedDictionaryWord() {
  if (document.activeElement &&
      /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) return "";
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return "";
  const node = sel.anchorNode;
  const el = node && (node.nodeType === 1 ? node : node.parentElement);
  if (!el || !el.closest("#units, #aiReviewPanel, #aiUnitOverlay")) return "";
  return cleanDictWord(sel.toString());
}

function selectedTextareaLookup() {
  const ta = document.activeElement;
  if (!ta || ["aiEditText", "aiUnitSource", "aiUnitTranslation"].indexOf(ta.id) < 0 ||
      ta.selectionStart === ta.selectionEnd) return null;
  const word = cleanDictWord(ta.value.slice(ta.selectionStart, ta.selectionEnd));
  if (!word) return null;
  return {word: word, rect: ta.getBoundingClientRect()};
}

function scheduleDictionaryLookup() {
  if (DICT_TIMER) clearTimeout(DICT_TIMER);
  DICT_TIMER = setTimeout(() => {
    DICT_TIMER = null;
    const textarea = selectedTextareaLookup();
    let word = textarea ? textarea.word : selectedDictionaryWord();
    if (!word) return;
    if (/[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/.test(word)) {
      closeDictionary();
      return;
    }
    let rect = textarea ? textarea.rect : null;
    if (!rect) {
      const sel = window.getSelection();
      if (!sel || !sel.rangeCount) return;
      rect = sel.getRangeAt(0).getBoundingClientRect();
    }
    if (!rect || (!rect.width && !rect.height)) return;
    showDictionaryWord(word, rect, DICT_MODE);
  }, 240);
}

document.addEventListener("mouseup", function (event) {
  const target = event.target;
  if (target && target.closest &&
      target.closest("#units, #aiReviewPanel, #aiUnitOverlay")) {
    scheduleDictionaryLookup();
  }
});
document.addEventListener("touchend", function (event) {
  const target = event.target;
  if (target && target.closest &&
      target.closest("#units, #aiReviewPanel, #aiUnitOverlay")) {
    scheduleDictionaryLookup();
  }
});
// Do not open the dictionary on selectionchange: that fires continuously while
// the mouse is still down. Opening a popup under the drag can make the browser
// extend the selection into unrelated DOM. Wait until mouseup/touchend instead.
document.addEventListener("keyup", function (event) {
  if (!event.shiftKey && !/^Arrow/.test(event.key)) return;
  if (document.activeElement &&
      /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) return;
  const sel = window.getSelection();
  if (sel && !sel.isCollapsed) scheduleDictionaryLookup();
});
["mouseup", "keyup"].forEach((name) => {
  const ta = $("aiEditText");
  if (ta) ta.addEventListener(name, scheduleDictionaryLookup);
});
document.addEventListener("pointerdown", function (event) {
  const popup = dictPopup();
  if (popup && !popup.hidden && !popup.contains(event.target)) closeDictionary();
}, true);
document.addEventListener("keydown", function (event) {
  if (event.key === "Escape") closeDictionary();
});
if ($("dictClose")) $("dictClose").onclick = closeDictionary;
if ($("btnAiEditDict")) $("btnAiEditDict").onclick = lookupManualWord;




function setAiReviewExpanded(expand) {
  const panel = $("aiReviewPanel");
  if (!panel) return;
  const currently = panel.classList.contains("expanded");
  if (expand === currently) return;
  panel.style.transform = "";
  panel.style.transformOrigin = "top left";
  const first = panel.getBoundingClientRect();
  if (expand) {
    panel.classList.add("expanded");
    document.body.classList.add("ai-review-full");
  } else {
    panel.classList.remove("expanded");
    document.body.classList.remove("ai-review-full");
  }
  const last = panel.getBoundingClientRect();
  if (panel.animate && first.width && last.width) {
    const sx = first.width / last.width;
    const sy = first.height / last.height;
    const anim = panel.animate([
      {transform: "translate(" + (first.left - last.left) + "px," +
        (first.top - last.top) + "px) scale(" + sx + "," + sy + ")",
       opacity: .82},
      {transform: "translate(0,0) scale(1,1)", opacity: 1}
    ], {duration: 280, easing: "cubic-bezier(.2,.8,.2,1)"});
    anim.onfinish = () => { panel.style.transform = ""; panel.style.transformOrigin = ""; };
  }
  const button = $("btnAiReviewExpand");
  if (button) button.textContent = expand ? "缩小" : "放大";
  if (expand && $("aiReviewIssues")) $("aiReviewIssues").scrollTop = 0;
}

function toggleAiReviewExpanded() {
  const panel = $("aiReviewPanel");
  if (!panel) return;
  setAiReviewExpanded(!panel.classList.contains("expanded"));
}

document.addEventListener("keydown", function (event) {
  if (event.key !== "Escape") return;
  const panel = document.getElementById("aiReviewPanel");
  if (panel && panel.classList.contains("expanded")) {
    event.preventDefault();
    setAiReviewExpanded(false);
  }
});


function closeAiUnit() {
  if ($("aiUnitOverlay")) $("aiUnitOverlay").hidden = true;
  document.body.classList.remove("ai-unit-open");
  aiSetPageInert(false);
}

function showAiUnit(index) {
  const issue = (AI_REVIEW_DATA.issues || [])[index];
  const overlay = $("aiUnitOverlay");
  if (!issue || !overlay) return;
  overlay.hidden = false;
  document.body.classList.add("ai-unit-open");
  aiSetPageInert(true);
  if ($("aiUnitMeta")) $("aiUnitMeta").textContent =
    (issue.unit_id || "") + (issue.type ? " · " + issue.type : "");
  aiUnitBoxValue("aiUnitSource", issue.original || issue.quote || "（没有原文）");
  aiUnitBoxValue("aiUnitTranslation", issue.translation || "（该段暂无译文）");
  api(aiReviewUrl() + "/unit?unit_id=" + encodeURIComponent(issue.unit_id || ""))
    .then((data) => {
      if (overlay.hidden) return;
      aiUnitBoxValue("aiUnitSource", data.source || "（没有原文）");
      aiUnitBoxValue("aiUnitTranslation", data.translation || "（该段暂无译文）");
    }).catch((e) => {
      if ($("aiUnitMeta")) $("aiUnitMeta").textContent = "读取失败：" + e.message;
    });
}

if ($("btnAiUnitClose")) $("btnAiUnitClose").onclick = closeAiUnit;
document.addEventListener("pointerdown", function (event) {
  const overlay = $("aiUnitOverlay");
  if (!overlay || overlay.hidden) return;
  const card = overlay.querySelector(".ai-unit-card");
  if (event.target === overlay || (card && !card.contains(event.target))) closeAiUnit();
}, true);
document.addEventListener("keydown", function (event) {
  const overlay = $("aiUnitOverlay");
  if (overlay && !overlay.hidden && (event.ctrlKey || event.metaKey) &&
      String(event.key || "").toLowerCase() === "a") {
    event.preventDefault();
    const active = document.activeElement;
    let box = (active && (active.id === "aiUnitSource" || active.id === "aiUnitTranslation"))
      ? active : ($("aiUnitSource"));
    if (box) {
      box.focus();
      if (typeof box.select === "function") box.select();
    }
    return;
  }
  if (event.key === "Escape") closeAiUnit();
});
if ($("btnCopyAiUnitSource")) {
  $("btnCopyAiUnitSource").onclick = () => copyAiUnitBox("aiUnitSource", "btnCopyAiUnitSource");
}
if ($("btnCopyAiUnitTranslation")) {
  $("btnCopyAiUnitTranslation").onclick =
    () => copyAiUnitBox("aiUnitTranslation", "btnCopyAiUnitTranslation");
}
if ($("btnAiQueueFlush")) {
  $("btnAiQueueFlush").onclick = () => flushAiPendingQueue({keepLatest: 0, auto: false});
}
if ($("btnAiQueueClear")) $("btnAiQueueClear").onclick = clearAiPendingQueue;
if ($("aiEditText")) {
  $("aiEditText").addEventListener("input", function () {
    const issue = (AI_REVIEW_DATA.issues || [])[AI_EDIT_INDEX];
    if (!issue) return;
    try {
      window.localStorage.setItem(aiDraftKey(issue.id), $("aiEditText").value);
    } catch (e) { /* ignore */ }
  });
}
window.addEventListener("beforeunload", function () { aiSaveLocalQueue(); });
document.addEventListener("visibilitychange", function () {
  if (document.visibilityState === "hidden") aiSaveLocalQueue();
});
["aiUnitSource", "aiUnitTranslation"].forEach((id) => {
  const el = $(id);
  if (!el) return;
  el.addEventListener("mouseup", scheduleDictionaryLookup);
  el.addEventListener("keyup", scheduleDictionaryLookup);
});


function applyAiReviewFilter() {
  const box = $("aiReviewIssues");
  if (!box) return;
  if (AI_REVIEW_FILTER === "groups") {
    const empty = $("aiReviewFilterEmpty");
    if (empty) empty.hidden = true;
    return;
  }
  let visible = 0;
  let total = 0;
  box.querySelectorAll(".ai-review-issue:not(.ai-review-issue-resolved)").forEach((card) => {
    total += 1;
    const reliable = card.dataset.reliable === "1";
    const show = AI_REVIEW_FILTER === "all" ||
      (AI_REVIEW_FILTER === "auto" && reliable) ||
      (AI_REVIEW_FILTER === "manual" && !reliable);
    card.style.display = show ? "" : "none";
    if (show) visible += 1;
  });
  const empty = $("aiReviewFilterEmpty");
  if (empty) {
    empty.hidden = !(total && !visible);
    empty.textContent = AI_REVIEW_FILTER === "auto"
      ? "当前没有可自动处理的可靠建议。"
      : (AI_REVIEW_FILTER === "manual"
        ? "当前没有需要人工判断的问题。"
        : "没有未处理的审阅问题。");
  }
}


function lookupManualWord() {
  const ta = $("aiEditText");
  if (!ta) return;
  let start = ta.selectionStart;
  let end = ta.selectionEnd;
  if (start === end) {
    const value = ta.value;
    const isWordChar = (ch) => /[\p{L}\p{N}'’_-]/u.test(ch);
    while (start > 0 && isWordChar(value.charAt(start - 1))) start -= 1;
    while (end < value.length && isWordChar(value.charAt(end))) end += 1;
  }
  const word = cleanDictWord(ta.value.slice(start, end));
  if (!word) {
    ta.focus();
    return;
  }
  if (/[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/.test(word)) {
    closeDictionary();
    ta.focus();
    return;
  }
  showDictionaryWord(word, ta.getBoundingClientRect(), DICT_MODE);
}


/* ---------------- PDF OCR (pdf2epub bridge) ---------------- */
let _ocrJobId = "";
let _ocrTimer = null;
let _ocrPollInflight = false;

let _ocrModeInitialized = false;

function togglePdfOcrMode() {
  const mode = $("ocrMode") ? $("ocrMode").value : "local_gpu";
  const isVision = mode === "vision";
  if ($("ocrLocalOpts")) $("ocrLocalOpts").hidden = isVision;
  if ($("ocrVisionOpts")) $("ocrVisionOpts").hidden = !isVision;
}

async function resolvePdfOcrPath(outId) {
  let pdfPath = ($("ocrPdfPath") ? $("ocrPdfPath").value : "").trim();
  const fileEl = $("ocrPdfFile");
  if (!pdfPath && fileEl && fileEl.files && fileEl.files.length) {
    const fd = new FormData();
    fd.append("file", fileEl.files[0]);
    out(outId, "正在上传 PDF…");
    const up = await fetch("/api/upload", { method: "POST", body: fd }).then((r) => r.json());
    if (!up.path) { out(outId, "<span class='warn'>上传失败</span>"); return ""; }
    pdfPath = up.path;
    if ($("ocrPdfPath")) $("ocrPdfPath").value = pdfPath;
  }
  return pdfPath;
}

async function loadPdfOcrStatus(refresh = false) {
  const box = $("ocrEngineStatus");
  if (!box) return;
  try {
    const r = await api("/api/pdf-ocr/status" + (refresh ? "?refresh=true" : ""));
    const m = r.inherited_model || {};
    const vName = m.vision_model ? (" · 视觉模型：<b>" + esc(m.vision_model) + "</b>") : "";
    const modelLine = m.mock
      ? "<span class='warn'>当前为离线模拟模式（AI 校对与视觉识别将返回模拟结果）</span>"
      : ("沿用翻译台模型：<b>" + esc(m.label || m.provider || "自定义") + " / " + esc(m.model || "未指定") + "</b>" + vName
         + (m.has_key ? " <span class='ok'>（API Key 已就绪）</span>" : " <span class='warn'>（未配置 Key）</span>"));

    // Contract v1 §3.2: engine_source / paddle_available / paddle_device / mineru_available / local_mode_label
    const paddleAvailable = Boolean(r.paddle_available);
    const paddleDevice = String(r.paddle_device || (paddleAvailable ? "cpu" : "none")).toLowerCase();
    const mineruAvailable = Boolean(r.mineru_available);
    const engineSource = String(r.engine_source || (r.available ? "embedded" : "missing")).toLowerCase();

    if ($("ocrMode") && !_ocrModeInitialized) {
      const autoMode = r.default_mode || (paddleAvailable ? "local_gpu" : "vision");
      $("ocrMode").value = autoMode;
      _ocrModeInitialized = true;
    }
    togglePdfOcrMode();

    const canRun = Boolean(r.available || r.vision_available);
    if ($("btnOcrStart")) {
      $("btnOcrStart").dataset.ocrForceDisabled = canRun ? "0" : "1";
      const curRunning = Boolean(_ocrJobId && _ocrJobsById[_ocrJobId] && _ocrJobsById[_ocrJobId].state === "running");
      $("btnOcrStart").disabled = !canRun || curRunning;
    }

    const doc = r.doctor || {};
    const engineLine = engineSource === "embedded"
      ? "<span class='ok'>内置已就绪</span>"
      : (engineSource === "external"
        ? "<span class='ok'>外置</span>"
        : "<span class='warn'>未就绪</span>");
    const paddleLine = paddleAvailable
      ? ("<span class='ok'>" + (paddleDevice === "gpu" ? "GPU" : "CPU") + "</span>")
      : "<span class='warn'>未安装 Paddle：可按 README 安装启用本地免费 OCR，当前可使用视觉大模型模式</span>";
    const mineruLine = mineruAvailable
      ? "<span class='ok'>已就绪</span>"
      : "<span class='hint'>未安装，自动使用纯 Paddle 模式</span>";
    const modeLabel = r.local_mode_label
      ? ("<div class='hint' style='margin-top:4px'>本地模式：" + esc(r.local_mode_label) + "</div>")
      : "";
    const reasonLine = (!r.available && r.reason)
      ? ("<div class='hint' style='margin-top:4px'>" + esc(r.reason) + "</div>")
      : "";
    const doctorLine = (doc.mineru || doc.ocr)
      ? ("<div class='hint' style='margin-top:4px'>自检："
         + esc(doc.ocr && doc.ocr.ok ? "PP-OCRv6 就绪" : "PP-OCRv6 待检查") + " · "
         + esc(doc.mineru && doc.mineru.ok ? "MinerU 就绪" : "MinerU 待检查") + "</div>")
      : "";
    box.innerHTML =
      "<div>pdf2epub 内核：" + engineLine + "</div>"
      + "<div>Paddle OCR：" + paddleLine + "</div>"
      + "<div>MinerU：" + mineruLine + "</div>"
      + modeLabel
      + reasonLine
      + doctorLine
      + (r.root ? ("<div class='hint' style='margin-top:4px'>本地引擎路径：" + esc(r.root) + "</div>") : "")
      + "<div style='margin-top:6px'>" + modelLine + "</div>";
  } catch (e) {
    box.innerHTML = "<span class='warn'>状态读取失败：" + esc(e.message) + "</span>";
  }
}
async function estimatePdfOcr() {
  try {
    const pdfPath = await resolvePdfOcrPath("ocrEstimateOut");
    if (!pdfPath) {
      out("ocrEstimateOut", "<span class='warn'>请先输入 PDF 路径或选择 PDF 文件</span>");
      return;
    }
    out("ocrEstimateOut", "正在分析页数与文字层…");
    const r = await post("/api/pdf-ocr/estimate", {
      path: pdfPath,
      page_range: ($("ocrPageRange") ? $("ocrPageRange").value : "").trim(),
      prefer_text_layer: Boolean($("ocrPreferTextLayer") && $("ocrPreferTextLayer").checked),
      two_up: Boolean($("ocrTwoUp") && $("ocrTwoUp").checked),
    });
    out("ocrEstimateOut",
      "共 <b>" + r.total_pages + "</b> 页，已选 <b>" + r.selected_pages + "</b> 页 · "
      + "原生文字直出 <span class='ok'>" + r.text_layer_pages + "</span> 页（0 Token） · "
      + "需视觉识别 <b>" + r.vision_pages + "</b> 页（合并为 " + r.batch_requests + " 次请求）<br>"
      + "预估 Token：约 <b>" + r.est_tokens_total + "</b>（输入 " + r.est_tokens_in + " + 输出 " + r.est_tokens_out + "）"
      + " · 约合 <b>$" + Number(r.est_cost_usd || 0).toFixed(4) + "</b>"
    );
  } catch (e) {
    out("ocrEstimateOut", "<span class='warn'>预估失败：" + esc(e.message) + "</span>");
  }
}

// A finished job can still have pages worth another try.
function ocrResumable(job) {
  if (!job) return false;
  return ["cancelled", "interrupted", "failed"].includes(job.state)
    || (job.state === "done" && (job.failed_pages || []).length > 0);
}

function syncPdfOcrControls(job) {
  const state = job ? String(job.state || "") : "";
  const running = state === "running";
  const resumable = ocrResumable(job);
  const cancelling = Boolean(running && job && job.cancel_requested);
  const cancelBtn = $("btnOcrCancel");
  const resumeBtn = $("btnOcrResume");
  const startBtn = $("btnOcrStart");

  if (cancelBtn) {
    cancelBtn.hidden = !running;
    cancelBtn.disabled = cancelling;
    cancelBtn.textContent = cancelling ? "正在取消…" : "取消识别";
  }
  if (resumeBtn) {
    resumeBtn.hidden = !resumable;
    resumeBtn.disabled = false;
  }
  if (startBtn) {
    if (running) startBtn.disabled = true;
    else if (startBtn.dataset.ocrForceDisabled !== "1") startBtn.disabled = false;
  }
}

function startPdfOcrPolling() {
  if (_ocrTimer) return;
  _ocrTimer = setInterval(pollPdfOcrJob, 1200);
}

function stopPdfOcrPolling() {
  if (_ocrTimer) { clearInterval(_ocrTimer); _ocrTimer = null; }
}

async function startPdfOcr() {
  const pdfPath = await resolvePdfOcrPath("ocrOut");
  if (!pdfPath) {
    out("ocrOut", "<span class='warn'>请输入本机 PDF 路径或选择 PDF 文件</span>");
    return;
  }
  stopPdfOcrPolling();
  const mode = $("ocrMode") ? $("ocrMode").value : "auto";
  const payload = {
    path: pdfPath,
    title: ($("ocrTitle") ? $("ocrTitle").value : "").trim(),
    mode,
    ocr_model: $("ocrModel") ? $("ocrModel").value : "PP-OCRv6_medium",
    dpi: Number($("ocrDpi") ? $("ocrDpi").value : 250) || 250,
    image_profile: $("ocrProfile") ? $("ocrProfile").value : "old_book",
    detect_spread: Boolean($("ocrSpread") && $("ocrSpread").checked),
    use_mineru: Boolean($("ocrUseMineru") && $("ocrUseMineru").checked),
    preserve_pdf_layout: Boolean($("ocrPreserveLayout") && $("ocrPreserveLayout").checked),
    ai_correct: Boolean($("ocrAiCorrect") && $("ocrAiCorrect").checked),
    ai_notes: Boolean($("ocrAiNotes") && $("ocrAiNotes").checked),
    auto_import: Boolean($("ocrAutoImport") && $("ocrAutoImport").checked),
    page_range: ($("ocrPageRange") ? $("ocrPageRange").value : "").trim(),
    max_side: Number($("ocrMaxSide") ? $("ocrMaxSide").value : 1280) || 1280,
    prefer_text_layer: Boolean($("ocrPreferTextLayer") && $("ocrPreferTextLayer").checked),
    two_up: Boolean($("ocrTwoUp") && $("ocrTwoUp").checked),
  };
  try {
    if ($("btnOcrStart")) $("btnOcrStart").disabled = true;
    if ($("btnOcrResume")) $("btnOcrResume").hidden = true;
    if ($("btnOcrCancel")) {
      $("btnOcrCancel").hidden = false;
      $("btnOcrCancel").disabled = false;
      $("btnOcrCancel").textContent = "取消识别";
    }
    out("ocrOut", "正在启动 PDF 识别管线…");
    const job = await post("/api/pdf-ocr/start", payload);
    _ocrJobId = job.job_id;
    _ocrJobsById[_ocrJobId] = job;
    renderPdfOcrJob(job);
    syncPdfOcrControls(job);
    startPdfOcrPolling();
    loadPdfOcrJobs();
  } catch (e) {
    syncPdfOcrControls(_ocrJobsById[_ocrJobId] || null);
    out("ocrOut", "<span class='warn'>启动失败：" + esc(e.message) + "</span>");
  }
}

function _fmtDuration(sec) {
  const n = Number(sec);
  if (!Number.isFinite(n) || n <= 0) return "0秒";
  const s = Math.round(n);
  if (s < 60) return s + "秒";
  const m = Math.floor(s / 60);
  const rs = s % 60;
  if (m < 60) return rs ? (m + "分" + rs + "秒") : (m + "分");
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return rm ? (h + "小时" + rm + "分") : (h + "小时");
}

function renderPdfOcrJob(job) {
  if (!job) return;
  if ($("ocrProgressPanel")) $("ocrProgressPanel").hidden = false;
  if ($("ocrStageLabel")) $("ocrStageLabel").textContent = job.stage || job.state || "运行中";
  if ($("ocrProgressBar")) $("ocrProgressBar").style.width = Math.max(0, Math.min(100, Number(job.progress || 0))) + "%";
  if ($("ocrProgressText")) $("ocrProgressText").textContent = (job.progress || 0) + "% · " + (job.message || "");
  const etaEl = $("ocrEtaText");
  if (etaEl) {
    if (job.state === "running" || job.state === "queued") {
      const etaPart = job.eta_sec != null
        ? " · 预计剩余约 " + _fmtDuration(job.eta_sec)
        : " · 预计剩余计算中…";
      etaEl.textContent = "已用 " + _fmtDuration(job.elapsed_sec) + etaPart;
    } else if (job.state === "done") {
      etaEl.textContent = "总耗时 " + _fmtDuration(job.elapsed_sec);
    } else {
      etaEl.textContent = "";
    }
  }
  if ($("ocrLogs")) {
    $("ocrLogs").textContent = (job.logs || []).join("\n");
    $("ocrLogs").scrollTop = $("ocrLogs").scrollHeight;
  }
}

async function pollPdfOcrJob() {
  if (!_ocrJobId || _ocrPollInflight) return;
  _ocrPollInflight = true;
  try {
    const job = await api("/api/pdf-ocr/jobs/" + encodeURIComponent(_ocrJobId));
    _ocrJobsById[job.job_id] = job;
    renderPdfOcrJob(job);
    syncPdfOcrControls(job);
    if (["done", "failed", "cancelled", "interrupted"].includes(job.state)) {
      stopPdfOcrPolling();
      loadPdfOcrJobs();
      if (job.state === "done") {
        const lost = (job.failed_pages || []).length || (job.damaged_pages || []).length;
        out("ocrOut", (lost ? "<span class='warn'>" + esc(job.message) + "。</span>"
                            : "<span class='ok'>识别完成！</span>")
          + (job.book_id ? " 已自动导入工作台。" : " 可在右侧列表导入工作台或下载 EPUB。"));
        if (job.book_id) await loadProjects();
      } else if (job.state === "cancelled" || job.state === "interrupted") {
        out("ocrOut", "<span class='warn'>" + esc(job.message || "识别已暂停/中断") + "，可点击「继续识别」从断点续跑。</span>");
      } else {
        out("ocrOut", "<span class='warn'>" + esc(job.message || job.state) + "</span>");
      }
    }
  } catch (e) { /* ignore transient poll errors */ }
  finally { _ocrPollInflight = false; }
}

async function cancelPdfOcr(jobId) {
  const targetId = (typeof jobId === "string" && jobId) ? jobId : _ocrJobId;
  if (!targetId) return;
  _ocrJobId = targetId;
  const cached = _ocrJobsById[targetId];
  if (cached) renderPdfOcrJob(cached);
  try {
    const res = await post("/api/pdf-ocr/jobs/" + encodeURIComponent(targetId) + "/cancel", {});
    if (res && res.state === "cancelled") {
      stopPdfOcrPolling();
      out("ocrOut", "<span class='warn'>已取消识别，可点击「继续识别」从断点续跑。</span>");
    } else {
      out("ocrOut", "正在取消识别…");
      if ($("btnOcrCancel")) {
        $("btnOcrCancel").hidden = false;
        $("btnOcrCancel").disabled = true;
        $("btnOcrCancel").textContent = "正在取消…";
      }
      startPdfOcrPolling();
    }
    loadPdfOcrJobs();
  } catch (e) {
    out("ocrOut", "<span class='warn'>取消失败：" + esc(e.message) + "</span>");
  }
}

async function resumePdfOcr(jobId) {
  const targetId = (typeof jobId === "string" && jobId) ? jobId : _ocrJobId;
  if (!targetId) return;
  stopPdfOcrPolling();
  const resumeBtn = $("btnOcrResume");
  if (resumeBtn) resumeBtn.disabled = true;
  try {
    out("ocrOut", "正在从断点/检查点恢复识别…");
    const job = await post("/api/pdf-ocr/jobs/" + encodeURIComponent(targetId) + "/resume", {});
    _ocrJobId = job.job_id || targetId;
    _ocrJobsById[_ocrJobId] = job;
    renderPdfOcrJob(job);
    syncPdfOcrControls(job);
    startPdfOcrPolling();
    loadPdfOcrJobs();
  } catch (e) {
    if (resumeBtn) resumeBtn.disabled = false;
    syncPdfOcrControls(_ocrJobsById[targetId] || null);
    out("ocrOut", "<span class='warn'>续跑失败：" + esc(e.message) + "</span>");
  }
}

function monitorPdfOcrJob(jobId) {
  if (!jobId) return;
  _ocrJobId = jobId;
  const j = _ocrJobsById[jobId];
  if (j) renderPdfOcrJob(j);
  if ($("ocrProgressPanel")) $("ocrProgressPanel").hidden = false;
  syncPdfOcrControls(j || { state: "running" });
  if (!j || j.state === "running") {
    startPdfOcrPolling();
    out("ocrOut", "正在监控任务：《" + esc((j && j.title) || jobId) + "》");
  } else {
    stopPdfOcrPolling();
    if (ocrResumable(j)) {
      out("ocrOut", "<span class='warn'>" + esc(j.message || j.state) + "，可点击「继续识别」续跑。</span>");
    }
  }
  loadPdfOcrJobs();
  const panel = $("ocrProgressPanel");
  if (panel && panel.scrollIntoView) panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function importPdfOcrJob(jobId) {
  try {
    const r = await post("/api/pdf-ocr/jobs/" + encodeURIComponent(jobId) + "/import", {});
    await loadProjects();
    if (r.book_id) {
      showView("work");
      await selectBook(r.book_id);
    }
  } catch (e) {
    alert("导入工作台失败：" + e.message);
  }
}

let _ocrJobsById = {};
let _selectedOcrJobId = "";

function openPdfOcrJobModal(jobId) {
  const j = _ocrJobsById[jobId];
  const modal = $("ocrJobModal");
  if (!j || !modal) return;
  _selectedOcrJobId = jobId;
  document.querySelectorAll("#ocrJobsList .ocr-job-card").forEach((el) =>
    el.classList.toggle("selected", el.dataset.jobId === jobId));
  const title = j.title || j.job_id;
  const fileName = (title || "ebook").replace(/[\\/:*?"<>|]+/g, "_") + ".epub";
  const dlUrl = "/api/pdf-ocr/jobs/" + encodeURIComponent(jobId) + "/download";
  const done = j.state === "done";
  const running = j.state === "running";
  const resumable = ocrResumable(j);
  const badgeEl = $("ocrJobModalBadge");
  if (badgeEl) {
    badgeEl.textContent = done ? "EPUB" : running ? "运行中" : j.state === "cancelled" ? "已取消" : j.state === "interrupted" ? "已中断" : "失败";
  }
  if ($("ocrJobModalTitle")) {
    $("ocrJobModalTitle").textContent = done ? "已选中电子书" : running ? "识别任务运行中" : "未完成的识别任务";
  }
  if ($("ocrJobModalName")) $("ocrJobModalName").textContent = title;
  const stats = (j.stats && j.stats.structure) || {};
  if ($("ocrJobModalDesc")) {
    if (done) {
      $("ocrJobModalDesc").textContent = stats.paragraphs
        ? ("共 " + stats.paragraphs + " 段" + (stats.notes ? (" · " + stats.notes + " 注释") : "") + "，请选择操作：")
        : "请选择要对这本识别后的电子书执行的操作：";
    } else {
      $("ocrJobModalDesc").textContent = (j.progress || 0) + "% · " + (j.message || "请选择操作：");
    }
  }
  const btnImport = $("ocrJobBtnImport");
  const btnOpenWith = $("ocrJobBtnOpenWith");
  const btnFolder = $("ocrJobBtnFolder");
  const btnCancel = $("ocrJobBtnCancel");
  const btnResume = $("ocrJobBtnResume");
  const btnMonitor = $("ocrJobBtnMonitor");
  const btnStop = $("ocrJobBtnStop");

  if (btnImport) btnImport.hidden = !done;
  if (btnOpenWith) btnOpenWith.hidden = !done;
  if (btnFolder) btnFolder.hidden = !done;
  if (btnResume) btnResume.hidden = !resumable;
  if (btnMonitor) btnMonitor.hidden = !(running || resumable);
  if (btnStop) btnStop.hidden = !running;

  const importTitle = btnImport ? btnImport.querySelector(".incoming-btn-title") : null;
  if (btnImport) {
    btnImport.disabled = false;
    if (importTitle) importTitle.textContent = j.book_id ? "在工作台打开" : "导入工作台";
  }
  const close = () => { modal.hidden = true; };
  modal.onclick = (e) => { if (e.target === modal && (!btnImport || !btnImport.disabled)) close(); };
  if (btnCancel) btnCancel.onclick = close;
  if (btnResume) {
    btnResume.onclick = async () => {
      close();
      await resumePdfOcr(jobId);
    };
  }
  if (btnMonitor) {
    btnMonitor.onclick = () => {
      close();
      monitorPdfOcrJob(jobId);
    };
  }
  if (btnStop) {
    btnStop.onclick = async () => {
      close();
      await cancelPdfOcr(jobId);
    };
  }
  if (btnImport) {
    btnImport.onclick = async () => {
      if (btnImport.disabled) return;
      btnImport.disabled = true;
      if (importTitle) importTitle.innerHTML = "<span class='et-spin' style='vertical-align:-2px;margin-right:6px'></span>正在进入工作台…";
      try {
        await importPdfOcrJob(jobId);
        close();
      } finally {
        btnImport.disabled = false;
        if (importTitle) importTitle.textContent = j.book_id ? "在工作台打开" : "导入工作台";
      }
    };
  }
  if (btnOpenWith) {
    btnOpenWith.onclick = async () => {
      close();
      try {
        const res = await post("/api/pdf-ocr/jobs/" + encodeURIComponent(jobId) + "/open", { mode: "file" });
        if (!res.ok) alert(res.error || "当前环境不支持直接拉起外部应用");
      } catch (e) {
        window.location.href = dlUrl;
      }
    };
  }
  if (btnFolder) {
    btnFolder.onclick = async () => {
      close();
      try {
        const res = await post("/api/pdf-ocr/jobs/" + encodeURIComponent(jobId) + "/open", { mode: "folder" });
        if (!res.ok) {
          const a = document.createElement("a");
          a.href = dlUrl;
          a.download = fileName;
          document.body.appendChild(a);
          a.click();
          a.remove();
        }
      } catch (e) {
        window.location.href = dlUrl;
      }
    };
  }
  modal.hidden = false;
}

async function loadPdfOcrJobs() {
  const box = $("ocrJobsList");
  if (!box) return;
  try {
    const r = await api("/api/pdf-ocr/jobs");
    const items = r.items || [];
    _ocrJobsById = {};
    if (!items.length) {
      box.innerHTML = "<p class='hint'>暂无识别记录</p>";
      syncPdfOcrControls(null);
      return;
    }
    items.forEach((j) => { _ocrJobsById[j.job_id] = j; });

    const runningJobs = items.filter((j) => j.state === "running");
    const current = _ocrJobId ? _ocrJobsById[_ocrJobId] : null;
    let activeJob = null;
    if (current && current.state === "running") {
      activeJob = current;
    } else if (runningJobs.length) {
      activeJob = runningJobs[0];
      _ocrJobId = activeJob.job_id;
    }

    if (activeJob) {
      renderPdfOcrJob(activeJob);
      syncPdfOcrControls(activeJob);
      startPdfOcrPolling();
    } else {
      stopPdfOcrPolling();
      const target = current || items[0];
      if (target && ocrResumable(target)) {
        _ocrJobId = target.job_id;
        renderPdfOcrJob(target);
        syncPdfOcrControls(target);
      } else if (current && current.state === "done") {
        renderPdfOcrJob(current);
        syncPdfOcrControls(current);
      } else {
        syncPdfOcrControls(null);
      }
    }

    const stateLabel = (j) => {
      if (j.state === "done") return "<span class='ok'>已完成</span>";
      if (j.state === "running") {
        return j.cancel_requested
          ? "<span class='warn'>正在取消 " + (j.progress || 0) + "%</span>"
          : "<span class='tag'>识别中 " + (j.progress || 0) + "%</span>";
      }
      if (j.state === "cancelled") return "<span class='warn'>已取消</span>";
      if (j.state === "interrupted") return "<span class='warn'>已中断</span>";
      if (j.state === "failed") return "<span class='warn'>失败</span>";
      return "<span class='warn'>" + esc(j.state) + "</span>";
    };

    box.innerHTML = items.map((j) => {
      const done = j.state === "done";
      const running = j.state === "running";
      const resumable = ocrResumable(j);
      const st = stateLabel(j);
      const stats = (j.stats && j.stats.structure) || {};
      const meta = stats.paragraphs ? (" · " + stats.paragraphs + " 段 · " + (stats.notes || 0) + " 注释") : "";
      const isActive = running && _ocrJobId === j.job_id;
      const sel = ((done && _selectedOcrJobId === j.job_id) || isActive || (resumable && _ocrJobId === j.job_id)) ? " selected" : "";
      const cardClass = "card ocr-job-card" + sel;

      let onclickAttr = "";
      if (done || resumable) onclickAttr = " onclick=\"openPdfOcrJobModal('" + esc(j.job_id) + "')\"";
      else if (running) onclickAttr = " onclick=\"monitorPdfOcrJob('" + esc(j.job_id) + "')\"";

      let actions = "";
      if (running) {
        actions = "<div class='ocr-job-actions' style='display:flex;gap:8px;flex-wrap:wrap;margin-top:8px'>"
          + "<button class='btn' style='padding:4px 10px;font-size:12px' type='button' onclick=\"event.stopPropagation();monitorPdfOcrJob('" + esc(j.job_id) + "')\">"
          + (isActive ? "正在监控" : "切换监控") + "</button>"
          + "<button class='btn danger' style='padding:4px 10px;font-size:12px' type='button'"
          + (j.cancel_requested ? " disabled" : "")
          + " onclick=\"event.stopPropagation();cancelPdfOcr('" + esc(j.job_id) + "')\">"
          + (j.cancel_requested ? "正在取消…" : "取消识别") + "</button>"
          + "</div>";
      } else if (resumable) {
        actions = "<div class='ocr-job-actions' style='display:flex;gap:8px;flex-wrap:wrap;margin-top:8px'>"
          + "<button class='btn primary' style='padding:4px 10px;font-size:12px' type='button' onclick=\"event.stopPropagation();resumePdfOcr('" + esc(j.job_id) + "')\">继续识别</button>"
          + "</div>";
      }

      const hint = done
        ? "<div class='ocr-job-hint'>点击选中：导入工作台或选择打开方式 →</div>"
        : running
          ? "<div class='ocr-job-hint'>点击卡片切换监控进度，或直接取消识别</div>"
          : resumable
            ? "<div class='ocr-job-hint'>点击卡片查看操作弹窗，或直接继续识别</div>"
            : "";

      const rawPct = Number(j.progress || 0);
      const pct = Number.isFinite(rawPct) ? Math.max(0, Math.min(100, rawPct)) : 0;
      const runningBar = running
        ? "<div class='pbar pbar-sm'><div class='pbar-in' style='width:" + pct + "%'></div></div>"
          + "<div class='ocr-progress-meta'><span class='hint'>已用 " + _fmtDuration(j.elapsed_sec) + "</span>"
          + "<span class='hint'>" + (j.eta_sec != null ? ("预计剩余约 " + _fmtDuration(j.eta_sec)) : "预计剩余计算中…") + "</span></div>"
        : "";

      return "<div class='" + cardClass + "' data-job-id='" + esc(j.job_id) + "'" + onclickAttr + ">"
        + "<div><b>" + esc(j.title || j.job_id) + "</b> " + st + esc(meta) + "</div>"
        + "<div class='hint'>" + esc(j.message || "") + " · " + esc(j.started_at || "") + "</div>"
        + runningBar + hint + actions + "</div>";
    }).join("");
  } catch (e) {
    box.innerHTML = "<p class='warn'>加载记录失败：" + esc(e.message) + "</p>";
  }
}
