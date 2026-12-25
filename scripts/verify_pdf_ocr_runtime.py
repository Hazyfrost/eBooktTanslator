#!/usr/bin/env python
"""Hermetic verification of PDF OCR Runtime & UI Upgrade Contract v1.

Run:  python scripts/verify_pdf_ocr_runtime.py
Exit code 0 == all checks passed.

Design notes
------------
* Fully hermetic: a temporary ET_DATA_DIR is created before importing the app,
  and ET_LLM_MOCK=1 is set so no network/LLM calls happen.
* No real pip downloads: ``subprocess.Popen`` / ``subprocess.run`` are patched
  inside ``app.pdf_ocr_runtime`` for the installer tests.
* Static UI checks are pure text/regex assertions on the shipped static files.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ------------------------------------------------------------------ hermetic env
_TMP = Path(tempfile.mkdtemp(prefix="et_verify_ocr_"))
os.environ["ET_DATA_DIR"] = str(_TMP / "data")
os.environ["ET_LLM_MOCK"] = "1"
os.environ["ET_PDF2EPUB_DIR"] = str(_TMP / "no_such_pdf2epub")
for _k in ("ET_PDF2EPUB_OCR_PYTHON", "IP2E_OCR__PYTHON", "IP2E_PARSER__CLI", "IP2E_PARSER__HOME"):
    os.environ.pop(_k, None)
(_TMP / "data").mkdir(parents=True, exist_ok=True)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, fn) -> bool:
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        RESULTS.append((name, False, f"{type(e).__name__}: {e}"))
        print(f"[FAIL] {name}: {type(e).__name__}: {e}")
        traceback.print_exc(limit=3)
        return False
    RESULTS.append((name, True, ""))
    print(f"[ OK ] {name}")
    return True


def assert_true(cond, msg: str = "") -> None:
    if not cond:
        raise AssertionError(msg or "assertion failed")


def assert_in(needle, haystack, msg: str = "") -> None:
    if needle not in haystack:
        raise AssertionError(msg or f"missing {needle!r}")


# ------------------------------------------------------------------ imports
import app.config as config  # noqa: E402

assert_true(
    Path(config.DATA_DIR).resolve().is_relative_to(_TMP.resolve()),
    f"ET_DATA_DIR not honoured: {config.DATA_DIR}",
)

import app.pdf_ocr_runtime as rt  # noqa: E402


# ================================================================== 1. runtime
def t_config_file_location() -> None:
    assert_true(
        Path(rt.RUNTIME_CONFIG_FILE).resolve() == (Path(config.DATA_DIR) / "pdf_ocr_runtime.json").resolve(),
        f"unexpected RUNTIME_CONFIG_FILE: {rt.RUNTIME_CONFIG_FILE}",
    )


def t_check_base_deps() -> None:
    deps = rt.check_base_deps()
    assert_true(isinstance(deps, dict), "check_base_deps must return dict")
    assert_true("ok" in deps and "missing" in deps, f"keys: {list(deps)}")
    assert_true(isinstance(deps["ok"], bool), "ok must be bool")
    assert_true(isinstance(deps["missing"], list), "missing must be list")
    assert_true(deps["ok"] == (not deps["missing"]), "ok/missing inconsistent")


def t_config_roundtrip() -> None:
    empty = rt.load_config()
    assert_true(isinstance(empty, dict), "load_config must return dict")
    for k in ("paddle_python", "mineru_cli", "mineru_home"):
        assert_true(k in empty, f"load_config missing key {k}")
        assert_true(isinstance(empty[k], str), f"{k} must be str")

    patch = {
        "paddle_python": str(_TMP / "ocr-venv" / "Scripts" / "python.exe"),
        "mineru_cli": str(_TMP / "mineru-venv" / "Scripts" / "mineru-kit.exe"),
        "mineru_home": str(_TMP / "models" / "mineru_home"),
    }
    saved = rt.save_config(patch)
    assert_true(isinstance(saved, dict), "save_config must return dict")
    for k, v in patch.items():
        assert_true(saved.get(k) == v, f"save_config did not echo {k}")

    # persisted to disk
    assert_true(Path(rt.RUNTIME_CONFIG_FILE).is_file(), "config file not written")
    on_disk = json.loads(Path(rt.RUNTIME_CONFIG_FILE).read_text(encoding="utf-8"))
    for k, v in patch.items():
        assert_true(on_disk.get(k) == v, f"on-disk {k} mismatch: {on_disk.get(k)!r}")

    reloaded = rt.load_config()
    for k, v in patch.items():
        assert_true(reloaded.get(k) == v, f"round-trip lost {k}: {reloaded.get(k)!r}")

    # corrupt file -> empty strings, no raise
    Path(rt.RUNTIME_CONFIG_FILE).write_text("{not json", encoding="utf-8")
    corrupt = rt.load_config()
    assert_true(isinstance(corrupt, dict), "corrupt load_config must return dict")
    for k in ("paddle_python", "mineru_cli", "mineru_home"):
        assert_true(corrupt.get(k) == "", f"corrupt config {k} should be ''")

    # restore for later tests
    rt.save_config(patch)


def t_scan_system_structure() -> None:
    res = rt.scan_system(auto_apply=False)
    assert_true(isinstance(res, dict), "scan_system must return dict")
    for key in ("recommended", "paddle_candidates", "mineru_candidates", "nvidia_gpu"):
        assert_true(key in res, f"scan_system missing key {key}")
    assert_true(isinstance(res["recommended"], dict), "recommended must be dict")
    for key in ("paddle_python", "mineru_cli", "mineru_home"):
        assert_true(key in res["recommended"], f"recommended missing {key}")
    assert_true(isinstance(res["paddle_candidates"], list), "paddle_candidates must be list")
    assert_true(isinstance(res["mineru_candidates"], list), "mineru_candidates must be list")
    assert_true(isinstance(res["nvidia_gpu"], bool), "nvidia_gpu must be bool")
    # auto_apply=False must not mutate saved config
    before = rt.load_config()
    rt.scan_system(auto_apply=False)
    after = rt.load_config()
    assert_true(before == after, "scan_system(auto_apply=False) mutated config")


def t_installer_mocked() -> None:
    """start_install / get_install_job / latest_install_job with mocked subprocess."""
    calls: list[list[str]] = []

    class _FakeProc:
        def __init__(self, cmd, **kw):
            calls.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
            self.returncode = 0
            self.stdout = ""
            self.stderr = ""
            self.pid = 4242

        def communicate(self, *a, **kw):
            return ("", "")

        def wait(self, *a, **kw):
            return 0

        def poll(self):
            return 0

        def kill(self):
            return None

    def fake_popen(cmd, *a, **kw):
        return _FakeProc(cmd, **kw)

    def fake_run(cmd, *a, **kw):
        calls.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    orig_popen, orig_run = rt.subprocess.Popen, rt.subprocess.run
    orig_probe, orig_gpu = rt.probe_paddle, rt.has_nvidia_gpu
    rt.subprocess.Popen = fake_popen          # type: ignore[assignment]
    rt.subprocess.run = fake_run              # type: ignore[assignment]
    rt.probe_paddle = lambda p: {"ok": True, "device": "cpu", "version": "2.6.0", "error": ""}  # type: ignore[assignment]
    rt.has_nvidia_gpu = lambda: False         # type: ignore[assignment]
    try:
        started = rt.start_install(["base"], device="cpu")
        assert_true(isinstance(started, dict), "start_install must return dict")
        assert_true(started.get("ok") is True, f"start_install not ok: {started}")
        job_id = started.get("job_id")
        assert_true(bool(job_id), "start_install returned no job_id")

        job = rt.get_install_job(job_id)
        assert_true(job is not None, "get_install_job returned None for fresh job")
        for key in ("job_id", "state", "progress", "stage", "message", "logs", "components"):
            assert_true(key in job, f"job missing key {key}")
        assert_true(job["state"] in ("queued", "running", "done", "failed"), f"bad state {job['state']}")

        latest = rt.latest_install_job()
        assert_true(latest is not None, "latest_install_job returned None")
        assert_true(latest.get("job_id") == job_id, "latest_install_job mismatch")

        # wait for the background thread to settle (mocked, so instant)
        deadline = time.time() + 20
        while time.time() < deadline:
            j = rt.get_install_job(job_id)
            if j and j["state"] in ("done", "failed"):
                break
            time.sleep(0.05)
        j = rt.get_install_job(job_id)
        assert_true(j["state"] in ("done", "failed"), f"job never settled: {j['state']}")
        assert_true(isinstance(j["progress"], int), "progress must be int")
        assert_true(isinstance(j["logs"], list), "logs must be list")
        assert_true(len(calls) > 0, "no subprocess call was made by installer")

        assert_true(rt.get_install_job("does-not-exist") is None, "unknown job_id should be None")
    finally:
        rt.subprocess.Popen = orig_popen        # type: ignore[assignment]
        rt.subprocess.run = orig_run            # type: ignore[assignment]
        rt.probe_paddle = orig_probe            # type: ignore[assignment]
        rt.has_nvidia_gpu = orig_gpu            # type: ignore[assignment]


# ================================================================== 2. status()
def t_pdf_ocr_status() -> None:
    import app.pdf_ocr as pdf_ocr

    st = pdf_ocr.status()
    assert_true(isinstance(st, dict), "pdf_ocr.status() must return dict")
    for key in ("runtime", "base_deps_ok", "missing_base_deps"):
        assert_true(key in st, f"pdf_ocr.status() missing key {key}")
    assert_true(isinstance(st["runtime"], dict), "runtime must be dict")
    assert_true(isinstance(st["base_deps_ok"], bool), "base_deps_ok must be bool")
    assert_true(isinstance(st["missing_base_deps"], list), "missing_base_deps must be list")

    # saved overrides must be respected
    fake_py = str(_TMP / "fake-ocr-venv" / "Scripts" / "python.exe")
    fake_cli = str(_TMP / "fake-mineru-venv" / "Scripts" / "mineru-kit.exe")
    rt.save_config({"paddle_python": fake_py, "mineru_cli": fake_cli})
    st2 = pdf_ocr.status()
    assert_true(st2["runtime"].get("paddle_python") == fake_py,
                f"runtime.paddle_python not respected: {st2['runtime'].get('paddle_python')!r}")
    assert_true(st2["runtime"].get("mineru_cli") == fake_cli,
                f"runtime.mineru_cli not respected: {st2['runtime'].get('mineru_cli')!r}")


# ================================================================== 3. routes
def t_routes() -> None:
    from fastapi.testclient import TestClient
    import app.main as main

    client = TestClient(main.app, base_url="http://127.0.0.1")

    r = client.get("/api/pdf-ocr/runtime")
    assert_true(r.status_code == 200, f"GET /api/pdf-ocr/runtime -> {r.status_code}")
    body = r.json()
    assert_true(isinstance(body, dict), "runtime body must be dict")
    assert_true("config" in body or "runtime" in body, f"runtime body keys: {list(body)}")
    assert_true("nvidia_gpu" in body, "runtime body missing nvidia_gpu")
    assert_true("missing_base_deps" in body, "runtime body missing missing_base_deps")

    payload = {
        "paddle_python": str(_TMP / "manual" / "python.exe"),
        "mineru_cli": str(_TMP / "manual" / "mineru-kit.exe"),
        "mineru_home": str(_TMP / "manual" / "mineru_home"),
    }
    r = client.post("/api/pdf-ocr/runtime", json=payload)
    assert_true(r.status_code == 200, f"POST /api/pdf-ocr/runtime -> {r.status_code}: {r.text[:300]}")
    body = r.json()
    cfg = body.get("config") or body.get("runtime") or {}
    for k, v in payload.items():
        assert_true(cfg.get(k) == v, f"POST runtime did not persist {k}: {cfg.get(k)!r}")
    assert_true(rt.load_config()["paddle_python"] == payload["paddle_python"],
                "POST runtime did not hit disk")

    r = client.post("/api/pdf-ocr/runtime/scan", json={"auto_apply": False})
    assert_true(r.status_code == 200, f"POST /api/pdf-ocr/runtime/scan -> {r.status_code}: {r.text[:300]}")
    body = r.json()
    for key in ("recommended", "paddle_candidates", "mineru_candidates", "nvidia_gpu"):
        assert_true(key in body, f"scan response missing {key}")

    r = client.get("/api/pdf-ocr/status")
    assert_true(r.status_code == 200, f"GET /api/pdf-ocr/status -> {r.status_code}")
    body = r.json()
    for key in ("runtime", "base_deps_ok", "missing_base_deps"):
        assert_true(key in body, f"/api/pdf-ocr/status missing {key}")


# ================================================================== 4. static UI
STATIC = ROOT / "app" / "static"


def _read(name: str) -> str:
    p = STATIC / name
    assert_true(p.is_file(), f"missing static file {p}")
    return p.read_text(encoding="utf-8", errors="replace")


def _view_block(html: str) -> str:
    m = re.search(r'id=["\']viewPdfOcr["\']', html)
    assert_true(m is not None, "#viewPdfOcr not found in index.html")
    start = m.start()
    nxt = re.search(r'id=["\']view[A-Za-z]+["\']', html[start + 10:])
    end = start + 10 + nxt.start() if nxt else len(html)
    return html[start:end]


def t_ui_left_aside() -> None:
    html = _read("index.html")
    block = _view_block(html)
    m = re.search(r'<aside[^>]*class=["\'][^"\']*\bside\b[^"\']*["\'][^>]*>', block)
    assert_true(m is not None, "no <aside class=\"side\"> inside #viewPdfOcr")
    aside = block[m.start():]
    # cut at the closing </aside>
    close = aside.find("</aside>")
    if close != -1:
        aside = aside[:close]

    assert_true(re.search(r"<h2[^>]*>\s*模型", aside) is not None,
                "left aside must contain <h2>模型")
    assert_true("识别引擎与模型继承" not in aside,
                "left aside must NOT contain 识别引擎与模型继承")
    for ident in ("ocrEngineStatus", "ocrRuntimeBox", "btnOcrAutoScan",
                  "ocrPaddlePython", "ocrMineruCli", "ocrMineruHome",
                  "btnOcrRuntimeSave", "btnOcrInstall"):
        assert_true(f'id="{ident}"' in aside or f"id='{ident}'" in aside,
                    f"left aside missing #{ident}")


def t_ui_right_main() -> None:
    html = _read("index.html")
    block = _view_block(html)
    m = re.search(r'<main[^>]*class=["\'][^"\']*\bmain\b[^"\']*["\'][^>]*>', block)
    assert_true(m is not None, "no <main class=\"main\"> inside #viewPdfOcr")
    main_html = block[m.start():]
    close = main_html.find("</main>")
    if close != -1:
        main_html = main_html[:close]

    h2 = re.search(r"<h2[^>]*>\s*扫描\s*PDF\s*→\s*EPUB", main_html)
    assert_true(h2 is not None, "right main must contain <h2>扫描 PDF → EPUB</h2>")
    prog = main_html.find('id="ocrProgressPanel"')
    assert_true(prog != -1, "right main missing #ocrProgressPanel")
    assert_true(h2.start() < prog, "<h2>扫描 PDF → EPUB</h2> must appear BEFORE #ocrProgressPanel")

    for ident in ("ocrDropzone", "ocrDropLabel", "ocrPdfFile"):
        assert_true(f'id="{ident}"' in main_html or f"id='{ident}'" in main_html,
                    f"right main missing #{ident}")


def t_ui_assets_linked() -> None:
    html = _read("index.html")
    assert_true("/static/pdf_ocr_ui.css" in html, "index.html does not link /static/pdf_ocr_ui.css")
    assert_true("/static/pdf_ocr_ui.js" in html, "index.html does not load /static/pdf_ocr_ui.js")
    _read("pdf_ocr_ui.css")


def t_ui_js() -> None:
    js = _read("pdf_ocr_ui.js")
    assert_true("ocrDropzone" in js, "pdf_ocr_ui.js does not reference ocrDropzone")
    assert_true("dragover" in js, "pdf_ocr_ui.js does not handle dragover")
    assert_true("drop" in js, "pdf_ocr_ui.js does not handle drop")

    node = shutil.which("node")
    if not node:
        print("       (node not installed - skipping `node --check`)")
        return
    proc = subprocess.run([node, "--check", str(STATIC / "pdf_ocr_ui.js")],
                          capture_output=True, text=True, timeout=60)
    assert_true(proc.returncode == 0,
                f"node --check failed: {(proc.stderr or proc.stdout)[:400]}")


# ================================================================== run
def main() -> int:
    print(f"workspace : {ROOT}")
    print(f"temp data : {config.DATA_DIR}")
    print("-" * 70)

    check("1.1 RUNTIME_CONFIG_FILE under DATA_DIR", t_config_file_location)
    check("1.2 check_base_deps()", t_check_base_deps)
    check("1.3 load_config/save_config round-trip", t_config_roundtrip)
    check("1.4 scan_system(auto_apply=False) structure", t_scan_system_structure)
    check("1.5 start_install/get/latest (mocked subprocess)", t_installer_mocked)
    check("2.1 pdf_ocr.status() contract + overrides", t_pdf_ocr_status)
    check("3.1 FastAPI routes via TestClient", t_routes)
    check("4.1 UI left aside (模型 + runtime box)", t_ui_left_aside)
    check("4.2 UI right main (扫描 PDF → EPUB first)", t_ui_right_main)
    check("4.3 UI assets linked", t_ui_assets_linked)
    check("4.4 pdf_ocr_ui.js dropzone + node --check", t_ui_js)

    print("-" * 70)
    failed = [r for r in RESULTS if not r[1]]
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    if failed:
        for name, _, err in failed:
            print(f"  FAILED {name}: {err}")
        return 1
    print("ALL CHECKS PASSED - Contract v1 satisfied")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
