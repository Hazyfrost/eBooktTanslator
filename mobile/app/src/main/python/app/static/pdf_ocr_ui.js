/* PDF OCR runtime UI - Contract v1 Section 4 */
(function () {
  "use strict";

  function $(id) { return document.getElementById(id); }

  async function api(path, opts) {
    const res = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts || {}));
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) throw new Error((data && (data.error || data.detail)) || ("HTTP " + res.status));
    return data;
  }

  function setVal(id, v) { const el = $(id); if (el) el.value = v || ""; }
  function getVal(id) { const el = $(id); return el ? el.value.trim() : ""; }

  function fillRuntime(data) {
    if (!data) return;
    const cfg = data.config || data.runtime || {};
    setVal("ocrPaddlePython", cfg.paddle_python);
    setVal("ocrMineruCli", cfg.mineru_cli);
    setVal("ocrMineruHome", cfg.mineru_home);
  }

  function renderJob(job) {
    const prog = $("ocrInstallProgress");
    const log = $("ocrInstallLog");
    if (!job) return;
    if (prog) {
      prog.value = job.progress || 0;
      prog.textContent = (job.progress || 0) + "% " + (job.stage || "");
    }
    if (log) {
      log.textContent = (job.logs || []).join("\n");
      log.scrollTop = log.scrollHeight;
    }
  }

  let pollTimer = null;
  function pollJob(jobId) {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(async function () {
      try {
        const job = await api("/api/pdf-ocr/runtime/install/" + encodeURIComponent(jobId));
        renderJob(job);
        if (job && (job.state === "done" || job.state === "failed")) {
          clearInterval(pollTimer); pollTimer = null;
          if (job.state === "done") {
            const btn = $("btnOcrRefresh");
            if (btn) btn.click();
          }
        }
      } catch (e) {
        clearInterval(pollTimer); pollTimer = null;
      }
    }, 1500);
  }

  function wireDropzone() {
    const dz = $("ocrDropzone");
    const input = $("ocrPdfFile");
    const label = $("ocrDropLabel");
    if (!dz || !input) return;

    function accept(file) {
      if (!file) return;
      if (!/\.pdf$/i.test(file.name)) {
        if (label) label.textContent = "仅支持 PDF 文件";
        return;
      }
      try {
        const dt = new DataTransfer();
        dt.items.add(file);
        input.files = dt.files;
      } catch (e) { /* ignore */ }
      if (label) label.textContent = file.name;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }

    dz.addEventListener("click", function () { input.click(); });
    input.addEventListener("change", function () {
      const f = input.files && input.files[0];
      if (f && label) label.textContent = f.name;
    });
    ["dragenter", "dragover"].forEach(function (ev) {
      dz.addEventListener(ev, function (e) { e.preventDefault(); e.stopPropagation(); dz.classList.add("dragover"); });
    });
    ["dragleave", "drop"].forEach(function (ev) {
      dz.addEventListener(ev, function (e) { e.preventDefault(); e.stopPropagation(); dz.classList.remove("dragover"); });
    });
    dz.addEventListener("drop", function (e) {
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      accept(f);
    });
  }

  function wireButtons() {
    const scan = $("btnOcrAutoScan");
    if (scan) scan.addEventListener("click", async function () {
      scan.disabled = true;
      try {
        const data = await api("/api/pdf-ocr/runtime/scan", { method: "POST", body: JSON.stringify({ auto_apply: true }) });
        fillRuntime(data);
        const btn = $("btnOcrRefresh"); if (btn) btn.click();
      } catch (e) { alert("扫描失败: " + e.message); }
      finally { scan.disabled = false; }
    });

    const save = $("btnOcrRuntimeSave");
    if (save) save.addEventListener("click", async function () {
      save.disabled = true;
      try {
        const body = {
          paddle_python: getVal("ocrPaddlePython"),
          mineru_cli: getVal("ocrMineruCli"),
          mineru_home: getVal("ocrMineruHome"),
        };
        const data = await api("/api/pdf-ocr/runtime", { method: "POST", body: JSON.stringify(body) });
        fillRuntime(data);
        const btn = $("btnOcrRefresh"); if (btn) btn.click();
      } catch (e) { alert("保存失败: " + e.message); }
      finally { save.disabled = false; }
    });

    document.querySelectorAll("[data-ocr-browse]").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        const kind = btn.getAttribute("data-ocr-browse") || "file";
        const target = btn.getAttribute("data-ocr-target") || "";
        try {
          const data = await api("/api/pdf-ocr/runtime/browse", { method: "POST", body: JSON.stringify({ kind: kind, title: "" }) });
          if (data && data.ok && target) setVal(target, data.path);
        } catch (e) { alert("浏览失败: " + e.message); }
      });
    });

    const install = $("btnOcrInstall");
    if (install) install.addEventListener("click", async function () {
      install.disabled = true;
      try {
        const comps = [];
        if ($("ocrInstallBase") && $("ocrInstallBase").checked) comps.push("base");
        if ($("ocrInstallPaddle") && $("ocrInstallPaddle").checked) comps.push("paddle");
        if ($("ocrInstallMineru") && $("ocrInstallMineru").checked) comps.push("mineru");
        if (!comps.length) comps.push("base", "paddle");
        const devEl = $("ocrInstallDevice");
        const device = devEl ? devEl.value : "auto";
        const data = await api("/api/pdf-ocr/runtime/install", { method: "POST", body: JSON.stringify({ components: comps, device: device }) });
        if (data && data.job_id) pollJob(data.job_id);
        else if (data && data.job) pollJob(data.job.job_id);
      } catch (e) { alert("安装启动失败: " + e.message); }
      finally { install.disabled = false; }
    });
  }

  async function init() {
    wireDropzone();
    wireButtons();
    try {
      const data = await api("/api/pdf-ocr/runtime");
      fillRuntime(data);
      if (data && data.latest_install_job) {
        const job = data.latest_install_job;
        renderJob(job);
        if (job.state === "queued" || job.state === "running") pollJob(job.job_id);
      }
    } catch (e) { /* silent */ }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
