"""PDF OCR runtime configuration, discovery, and one-click installer.

Contract v1 - Section 1. All subprocess calls are bounded and fail-safe.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

try:
    from . import config  # type: ignore
except Exception:  # pragma: no cover
    import config  # type: ignore

RUNTIME_CONFIG_FILE = Path(os.environ.get("ET_DATA_DIR") or config.DATA_DIR) / "pdf_ocr_runtime.json"
_KEYS = ("paddle_python", "mineru_cli", "mineru_home", "pdf2epub_dir")
_BASE_DEPS = ["opencv-python-headless", "pypdfium2", "numpy", "pyyaml", "ebooklib", "pikepdf"]

_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_jobs_order: list[str] = []


# ---------------------------------------------------------------- config io
def _empty() -> dict[str, str]:
    return {k: "" for k in _KEYS}


def _config_file() -> Path:
    """Resolve the runtime config path, honouring ET_DATA_DIR dynamically."""
    env_dir = (os.environ.get("ET_DATA_DIR") or "").strip()
    if env_dir:
        try:
            return Path(env_dir) / "pdf_ocr_runtime.json"
        except Exception:
            pass
    return RUNTIME_CONFIG_FILE


def load_config() -> dict[str, str]:
    out = _empty()
    try:
        cfg_file = _config_file()
        if cfg_file.exists():
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k in _KEYS:
                    v = data.get(k)
                    if isinstance(v, str):
                        out[k] = v.strip()
    except Exception:
        return _empty()
    return out


def save_config(patch: dict[str, Any]) -> dict[str, str]:
    with _lock:
        cfg = load_config()
        for k in _KEYS:
            if k in patch and isinstance(patch[k], (str, type(None))):
                cfg[k] = (patch[k] or "").strip() if isinstance(patch[k], str) else ""
        try:
            cfg_file = _config_file()
            cfg_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = cfg_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, cfg_file)
        except Exception:
            pass
    try:  # clear doctor cache if present
        from . import pdf_ocr  # type: ignore
        cache = getattr(pdf_ocr, "_DOCTOR_CACHE", None)
        if isinstance(cache, dict):
            cache.clear()
    except Exception:
        pass
    return cfg


# ---------------------------------------------------------------- helpers
def _run(cmd: list[str], timeout: float = 12) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        return p.returncode, p.stdout or "", p.stderr or ""
    except Exception as e:  # noqa: BLE001
        return -1, "", str(e)


def _is_file(p: str) -> bool:
    try:
        return bool(p) and Path(p).is_file()
    except Exception:
        return False


def _is_python(p: str) -> bool:
    return _is_file(p) and Path(p).name.lower().startswith("python")


def check_base_deps() -> dict[str, Any]:
    missing = []
    for mod in ("cv2", "pypdfium2", "numpy", "yaml", "ebooklib", "pikepdf"):
        try:
            __import__(mod)
        except Exception:
            missing.append(mod)
    return {"ok": not missing, "missing": missing}


def has_nvidia_gpu() -> bool:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return False
    rc, out, _ = _run([exe, "-L"], timeout=5)
    return rc == 0 and "GPU" in out


def probe_paddle(python_path: str) -> dict[str, Any]:
    res = {"ok": False, "device": "none", "version": "", "error": ""}
    if not _is_python(python_path):
        res["error"] = "python not found"
        return res
    # Windows CUDA DLL fix: prepend nvidia/*/bin + Library/bin to PATH and
    # os.add_dll_directory before importing paddle (avoids 0xC06D007E).
    code = (
        "import json,sys,os\n"
        "r={'ok':False,'device':'none','version':'','error':''}\n"
        "try:\n"
        " py=sys.executable\n"
        " root=os.path.dirname(os.path.dirname(py))\n"
        " dirs=[]\n"
        " if os.name=='nt':\n"
        "  nv=os.path.join(root,'Lib','site-packages','nvidia')\n"
        "  if os.path.isdir(nv):\n"
        "   for name in os.listdir(nv):\n"
        "    b=os.path.join(nv,name,'bin')\n"
        "    if os.path.isdir(b): dirs.append(b)\n"
        "  lib=os.path.join(root,'Library','bin')\n"
        "  if os.path.isdir(lib): dirs.append(lib)\n"
        "  for d in dirs:\n"
        "   try: os.add_dll_directory(d)\n"
        "   except Exception: pass\n"
        "  if dirs: os.environ['PATH']=os.pathsep.join(dirs)+os.pathsep+os.environ.get('PATH','')\n"
        " import paddle\n"
        " r['version']=getattr(paddle,'__version__','')\n"
        " try:\n"
        "  r['device']='gpu' if paddle.device.is_compiled_with_cuda() else 'cpu'\n"
        " except Exception:\n"
        "  r['device']='cpu'\n"
        " import paddleocr\n"
        " r['ok']=True\n"
        "except Exception as e:\n"
        " r['error']=str(e)[:300]\n"
        "print(json.dumps(r))\n"
    )
    rc, out, err = _run([python_path, "-c", code], timeout=20)
    if rc != 0:
        res["error"] = (err or out or "probe failed")[:300]
        return res
    try:
        line = [ln for ln in out.strip().splitlines() if ln.strip().startswith("{")][-1]
        data = json.loads(line)
        res.update({k: data.get(k, res[k]) for k in res})
    except Exception as e:  # noqa: BLE001
        res["error"] = str(e)[:300]
    return res


def probe_mineru(cli_path: str) -> bool:
    """Quick sanity check that a mineru CLI actually runs (broken venvs fail)."""
    try:
        if not cli_path or not Path(cli_path).is_file():
            return False
        rc, _out, _err = _run([cli_path, "--help"], timeout=8)
        return rc == 0
    except Exception:
        return False


def _parse_yaml(path: Path) -> dict[str, Any]:
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _dig(d: dict, *keys: str) -> str:
    cur: Any = d
    for k in keys:
        if not isinstance(cur, dict):
            return ""
        cur = cur.get(k)
    return cur.strip() if isinstance(cur, str) else ""


def _resolve(root: Path, rel: str) -> str:
    if not rel:
        return ""
    p = Path(rel)
    if not p.is_absolute():
        p = root / p
    try:
        return str(p.resolve())
    except Exception:
        return str(p)


def _pdf2epub_roots() -> list[Path]:
    roots: list[Path] = []
    env_dir = os.environ.get("ET_PDF2EPUB_DIR", "").strip()
    if env_dir:
        roots.append(Path(env_dir))
    roots += [
        config.BASE_DIR / "engines" / "pdf2epub",
        config.BASE_DIR.parent / "pdf2epub",
        Path.home() / "pdf2epub",
        Path.home() / ".local" / "share" / "pdf2epub",
    ]
    seen, out = set(), []
    for r in roots:
        try:
            key = str(r.resolve())
        except Exception:
            continue
        if key not in seen and r.exists():
            seen.add(key)
            out.append(r)
    return out


# ---------------------------------------------------------------- scan
def scan_system(auto_apply: bool = False) -> dict[str, Any]:
    saved = load_config()
    paddle_c: list[str] = []
    mineru_c: list[str] = []
    home_c: list[str] = []
    pdf2epub_dir = ""

    def add(lst: list[str], val: str) -> None:
        if val and val not in lst:
            lst.append(val)

    # 1. env vars
    add(paddle_c, os.environ.get("ET_PDF2EPUB_OCR_PYTHON", "").strip())
    add(paddle_c, os.environ.get("IP2E_OCR__PYTHON", "").strip())
    add(mineru_c, os.environ.get("IP2E_PARSER__CLI", "").strip())
    add(home_c, os.environ.get("IP2E_PARSER__HOME", "").strip())

    # 2. saved config
    add(paddle_c, saved["paddle_python"])
    add(mineru_c, saved["mineru_cli"])
    add(home_c, saved["mineru_home"])

    # 3/4. embedded + data dirs
    for base in (config.BASE_DIR / "engines" / "pdf2epub", config.DATA_DIR):
        for name in ("ocr-venv", "mineru-venv"):
            v = base / name
            py = v / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            add(paddle_c, str(py))
            for exe in ("mineru-kit.exe", "mineru.exe", "mineru-kit", "mineru"):
                add(mineru_c, str(v / ("Scripts" if os.name == "nt" else "bin") / exe))
        add(home_c, str(base / "models" / "mineru_home"))

    # 5. current interpreter
    add(paddle_c, sys.executable)

    # 6. pdf2epub roots + config.yaml parsing
    for root in _pdf2epub_roots():
        if not pdf2epub_dir:
            pdf2epub_dir = str(root)
        cfg_yaml = root / "config.yaml"
        if cfg_yaml.is_file():
            data = _parse_yaml(cfg_yaml)
            add(paddle_c, _resolve(root, _dig(data, "ocr", "python")))
            add(mineru_c, _resolve(root, _dig(data, "parser", "cli")))
            add(home_c, _resolve(root, _dig(data, "parser", "home")))
        for name in ("ocr-venv", "mineru-venv"):
            v = root / name
            py = v / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            add(paddle_c, str(py))
            for exe in ("mineru-kit.exe", "mineru.exe", "mineru-kit", "mineru"):
                add(mineru_c, str(v / ("Scripts" if os.name == "nt" else "bin") / exe))
        add(home_c, str(root / "models" / "mineru_home"))

    # 7. which
    for name in ("mineru-kit", "mineru"):
        w = shutil.which(name)
        if w:
            add(mineru_c, w)

    # Filter to existing files only
    paddle_c = [p for p in paddle_c if _is_python(p)]
    mineru_c = [p for p in mineru_c if _is_file(p)]

    # probe existing paddle candidates (prefer GPU)
    best_py, best_dev = "", "none"
    for py in paddle_c[:8]:
        r = probe_paddle(py)
        if r["ok"]:
            if r["device"] == "gpu":
                best_py, best_dev = py, "gpu"
                break
            if not best_py:
                best_py, best_dev = py, r["device"]

    # only auto-recommend a mineru CLI that actually runs (skip broken venvs)
    best_cli = ""
    for cli in mineru_c[:8]:
        if probe_mineru(cli):
            best_cli = cli
            break
    best_home = next((h for h in home_c if h and Path(h).exists()), "")

    recommended = {
        "paddle_python": best_py,
        "mineru_cli": best_cli,
        "mineru_home": best_home,
        "pdf2epub_dir": pdf2epub_dir,
    }

    auto_applied = False
    if auto_apply:
        patch: dict[str, str] = {}
        if not _is_python(saved["paddle_python"]) and best_py:
            patch["paddle_python"] = best_py
        if not _is_file(saved["mineru_cli"]) and best_cli:
            patch["mineru_cli"] = best_cli
        if not saved["mineru_home"] and best_home:
            patch["mineru_home"] = best_home
        if not saved["pdf2epub_dir"] and pdf2epub_dir:
            patch["pdf2epub_dir"] = pdf2epub_dir
        if patch:
            save_config(patch)
            auto_applied = True

    return {
        "config": load_config(),
        "recommended": recommended,
        "paddle_candidates": paddle_c,
        "mineru_candidates": mineru_c,
        "mineru_home_candidates": home_c,
        "auto_applied": auto_applied,
        "nvidia_gpu": has_nvidia_gpu(),
    }


# ---------------------------------------------------------------- browse
def browse_path(kind: str = "file", title: str = "") -> dict[str, Any]:
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        if kind == "dir":
            path = filedialog.askdirectory(title=title or "选择目录")
        else:
            path = filedialog.askopenfilename(title=title or "选择文件")
        root.destroy()
        if not path:
            return {"ok": False, "error": "cancelled"}
        return {"ok": True, "path": path}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}


# ---------------------------------------------------------------- installer
def _new_job(components: list[str], device: str) -> dict[str, Any]:
    return {
        "job_id": uuid.uuid4().hex[:12],
        "state": "queued",
        "progress": 0,
        "stage": "queued",
        "message": "",
        "logs": [],
        "components": components,
        "device": device,
        "result_config": load_config(),
        "created": time.time(),
    }


def _log(job: dict, msg: str) -> None:
    job["logs"].append(msg)
    if len(job["logs"]) > 400:
        job["logs"] = job["logs"][-400:]


def _pip(py: str, args: list[str], job: dict, index_url: str = "") -> bool:
    cmd = [py, "-m", "pip", "install", "--disable-pip-version-check"]
    if index_url:
        cmd += ["-i", index_url]
    cmd += args
    _log(job, "$ " + " ".join(cmd))
    rc, out, err = _run(cmd, timeout=1800)
    for line in (out + err).strip().splitlines()[-20:]:
        _log(job, line)
    return rc == 0


def _venv_py(venv: Path) -> str:
    return str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))


def _ensure_venv(venv: Path, job: dict) -> str:
    py = _venv_py(venv)
    if _is_python(py):
        return py
    _log(job, f"creating venv {venv}")
    rc, out, err = _run([sys.executable, "-m", "venv", str(venv)], timeout=300)
    if rc != 0:
        _log(job, "venv failed: " + (err or out)[:300])
    return py


def _run_install(job: dict, index_url: str) -> None:
    comps = job["components"]
    device = job["device"]
    errors: list[str] = []
    try:
        job["state"] = "running"
        total = max(1, len(comps))
        for i, comp in enumerate(comps):
            base_pct = int(i * 100 / total)
            job["progress"] = base_pct
            job["stage"] = comp
            if comp == "base":
                job["message"] = "安装基础依赖"
                ok = _pip(sys.executable, _BASE_DEPS, job, index_url)
                if not ok:
                    errors.append("基础依赖安装失败")
                    _log(job, "base deps install reported errors (continuing)")
            elif comp == "paddle":
                job["message"] = "安装 PaddleOCR"
                venv = config.DATA_DIR / "ocr-venv"
                py = _ensure_venv(venv, job)
                use_gpu = device == "gpu" or (device == "auto" and has_nvidia_gpu())
                pkg = "paddlepaddle-gpu" if use_gpu else "paddlepaddle"
                _pip(py, [pkg, "paddleocr"], job, index_url)
                r = probe_paddle(py)
                if r["ok"]:
                    save_config({"paddle_python": py})
                    _log(job, f"paddle ok ({r['device']})")
                else:
                    errors.append(f"PaddleOCR 探测失败: {r['error']}")
                    _log(job, "paddle probe failed: " + r["error"])
            elif comp == "mineru":
                job["message"] = "安装 MinerU"
                venv = config.DATA_DIR / "mineru-venv"
                py = _ensure_venv(venv, job)
                pkgs = ["mineru"]
                if os.name == "nt":
                    pkgs.append("onnxruntime-directml")
                _pip(py, pkgs, job, index_url)
                bindir = venv / ("Scripts" if os.name == "nt" else "bin")
                cli = ""
                for exe in ("mineru-kit.exe", "mineru.exe", "mineru-kit", "mineru"):
                    if (bindir / exe).is_file():
                        cli = str(bindir / exe)
                        break
                if cli:
                    save_config({"mineru_cli": cli})
                    _log(job, "mineru cli: " + cli)
                else:
                    errors.append("未找到 MinerU CLI")
                    _log(job, "mineru cli not found in venv")
            job["progress"] = int((i + 1) * 100 / total)
        job["result_config"] = load_config()
        job["progress"] = 100
        if errors:
            job["state"] = "failed"
            job["stage"] = "failed"
            job["message"] = "安装未完全成功：" + "；".join(errors)[:260]
        else:
            job["state"] = "done"
            job["stage"] = "done"
            job["message"] = "完成"
    except Exception as e:  # noqa: BLE001
        job["state"] = "failed"
        job["message"] = str(e)[:300]
        _log(job, "FAILED: " + str(e)[:300])


def start_install(components: list[str] | None = None, *, device: str = "auto",
                  index_url: str = "") -> dict[str, Any]:
    comps = [c for c in (components or ["base", "paddle"]) if c in ("base", "paddle", "mineru")]
    if not comps:
        comps = ["base", "paddle"]
    with _lock:
        for jid in _jobs_order:
            if _jobs[jid]["state"] in ("queued", "running"):
                return {"ok": False, "error": "install already running", "job_id": jid}
        job = _new_job(comps, device)
        _jobs[job["job_id"]] = job
        _jobs_order.append(job["job_id"])
    t = threading.Thread(target=_run_install, args=(job, index_url), daemon=True)
    t.start()
    return {"ok": True, "job_id": job["job_id"], "job": job}


def get_install_job(job_id: str) -> dict[str, Any] | None:
    return _jobs.get(job_id)


def latest_install_job() -> dict[str, Any] | None:
    for jid in reversed(_jobs_order):
        return _jobs.get(jid)
    return None


# ---------------------------------------------------------------- routes
try:
    from fastapi import APIRouter, HTTPException  # type: ignore
    from pydantic import BaseModel  # type: ignore

    router = APIRouter()

    class _RuntimePatch(BaseModel):
        paddle_python: str | None = None
        mineru_cli: str | None = None
        mineru_home: str | None = None
        pdf2epub_dir: str | None = None

    class _ScanReq(BaseModel):
        auto_apply: bool = False

    class _BrowseReq(BaseModel):
        kind: str = "file"
        title: str = ""

    class _InstallReq(BaseModel):
        components: list[str] | None = None
        device: str = "auto"
        index_url: str = ""

    def _runtime_status() -> dict[str, Any]:
        cfg = load_config()
        deps = check_base_deps()
        return {
            "config": cfg,
            "nvidia_gpu": has_nvidia_gpu(),
            "latest_install_job": latest_install_job(),
            "base_deps_ok": deps["ok"],
            "missing_base_deps": deps["missing"],
        }

    @router.get("/api/pdf-ocr/runtime")
    def get_runtime() -> dict[str, Any]:
        return _runtime_status()

    @router.post("/api/pdf-ocr/runtime")
    def post_runtime(req: _RuntimePatch) -> dict[str, Any]:
        patch = {k: v for k, v in req.dict().items() if v is not None}
        save_config(patch)
        return _runtime_status()

    @router.post("/api/pdf-ocr/runtime/scan")
    def post_scan(req: _ScanReq) -> dict[str, Any]:
        result = scan_system(auto_apply=bool(req.auto_apply))
        try:
            from . import pdf_ocr  # type: ignore
            cache = getattr(pdf_ocr, "_DOCTOR_CACHE", None)
            if isinstance(cache, dict):
                cache.clear()
        except Exception:
            pass
        return result

    @router.post("/api/pdf-ocr/runtime/browse")
    def post_browse(req: _BrowseReq) -> dict[str, Any]:
        return browse_path(kind=req.kind, title=req.title)

    @router.post("/api/pdf-ocr/runtime/install")
    def post_install(req: _InstallReq) -> dict[str, Any]:
        res = start_install(req.components, device=req.device, index_url=req.index_url)
        if not res.get("ok"):
            raise HTTPException(status_code=409, detail=res.get("error", "install already running"))
        return res

    @router.get("/api/pdf-ocr/runtime/install/{job_id}")
    def get_install(job_id: str) -> dict[str, Any]:
        job = get_install_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job
except Exception:  # pragma: no cover - fastapi absent
    router = None  # type: ignore
