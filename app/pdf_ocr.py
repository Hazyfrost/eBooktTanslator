"""Bridge to the local pdf2epub OCR pipeline (MinerU + PP-OCRv6 GPU).

Runs pdf2epub CLI subcommands in an isolated subprocess (its own .venv) so
heavy GPU/OCR dependencies never collide with the workbench's lightweight venv
or Android Chaquopy packaging. Inherits model/API settings directly from the
workbench's ``connections.effective()`` configuration.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import config, connections, llm, pdf_ocr_runtime, pdf_vision_ocr, store

DEFAULT_PDF2EPUB_DIR = Path(
    os.environ.get("ET_PDF2EPUB_DIR") or (Path.home() / "pdf2epub")
)
JOBS_DIR = config.DATA_DIR / "pdf_ocr"
_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_PROCS: dict[str, subprocess.Popen[str]] = {}
_ACTIVE_JOBS: set[str] = set()
_DOCTOR_CACHE: dict[str, Any] = {}
# Paddle import probes cost 5-30 s each (fresh interpreter + CUDA check); cache
# per interpreter path. Cleared together with the doctor cache.
_PROBE_CACHE: dict[str, dict[str, Any] | None] = {}
# A pdf2epub step that prints nothing for this long is treated as stuck.
STEP_IDLE_TIMEOUT = float(os.environ.get("ET_PDF_STEP_IDLE_TIMEOUT", "900"))
STEP_TOTAL_TIMEOUT = float(os.environ.get("ET_PDF_STEP_TOTAL_TIMEOUT", str(6 * 3600)))


def is_desktop_supported() -> bool:
    return os.environ.get("ET_MOBILE") != "1"


def clear_doctor_cache() -> None:
    """Drop the cached doctor() payload (Contract v1 §2).

    Called by ``pdf_ocr_runtime`` whenever the saved runtime config changes so
    the next ``status()`` re-probes Paddle/MinerU instead of serving stale data.
    """
    with _LOCK:
        _DOCTOR_CACHE.clear()
        _PROBE_CACHE.clear()


def _runtime_config() -> dict[str, str]:
    """Saved runtime config only (no implicit host auto-scan).

    Auto-discovery is triggered explicitly via ``POST /api/pdf-ocr/runtime/scan``
    or the UI "自动扫描本机环境" button, so hermetic tests and pure-embedded
    ``--no-mineru`` degradation never pick up unrelated host directories silently.
    """
    try:
        return pdf_ocr_runtime.load_config()
    except Exception:
        return {"paddle_python": "", "mineru_cli": "", "mineru_home": "", "pdf2epub_dir": ""}


def _env_path(*keys: str) -> Path | None:
    for key in keys:
        val = str(os.environ.get(key, "") or "").strip()
        if val and Path(val).is_file():
            return Path(val)
    return None


def _saved_path(cfg: dict[str, str], key: str) -> Path | None:
    val = str(cfg.get(key) or "").strip()
    if val and Path(val).is_file():
        return Path(val)
    return None


def _venv_python(root: Path) -> Path | None:
    candidates = (
        root / ".venv" / "bin" / "python",
        root / ".venv" / "Scripts" / "python.exe",
    )
    return next((p for p in candidates if p.is_file()), None)


def _embedded_root() -> Path:
    return config.BASE_DIR / "engines" / "pdf2epub"


def _is_embedded(root: Path) -> bool:
    try:
        return root.resolve() == _embedded_root().resolve()
    except OSError:
        return False


def _root_candidates() -> list[Path]:
    env = str(os.environ.get("ET_PDF2EPUB_DIR", "") or "").strip()
    return ([Path(env)] if env else []) + [
        _embedded_root(),
        config.BASE_DIR.parent / "pdf2epub",
        Path.home() / ".local" / "share" / "pdf2epub",
        DEFAULT_PDF2EPUB_DIR,
    ]


def pdf2epub_root() -> Path | None:
    """Discover the pdf2epub kernel root (Contract v1 §3.1).

    Priority: ``ET_PDF2EPUB_DIR`` -> embedded ``BASE_DIR/engines/pdf2epub`` ->
    legacy external paths. An embedded root only needs ``app/cli.py`` (no
    ``.venv`` required, since ``sys.executable`` can run it via PYTHONPATH).
    """
    for p in _root_candidates():
        if not (p / "app" / "cli.py").is_file():
            continue
        if _is_embedded(p) or _venv_python(p) is not None:
            return p
    return None


def engine_source() -> str:
    root = pdf2epub_root()
    if root is None:
        return "missing"
    return "embedded" if _is_embedded(root) else "external"


def _engine_python(root: Path) -> Path:
    """Python used for prepare/spread/structure/correct/epub steps."""
    env = str(os.environ.get("ET_PDF2EPUB_PYTHON", "") or "").strip()
    if env and Path(env).is_file():
        return Path(env)
    venv = _venv_python(root)
    if venv is not None:
        return venv
    return Path(sys.executable)


def _runtime_dirs(root: Path) -> list[Path]:
    out: list[Path] = []
    env = str(os.environ.get("ET_PDF2EPUB_RUNTIME_DIR", "") or "").strip()
    if env:
        out.append(Path(env))
    out.append(config.DATA_DIR / "pdf2epub_runtime")
    out.append(root)
    return out


def _venv_python_in(base: Path) -> Path | None:
    return _venv_python(base)


def _ocr_python(root: Path) -> Path | None:
    """Discover a Python interpreter that can ``import paddleocr`` (Contract v1 §2).

    Priority: env ``ET_PDF2EPUB_OCR_PYTHON`` -> saved ``pdf_ocr_runtime.json``
    ``paddle_python`` -> embedded ``ocr-venv`` -> auto-scanned valid Paddle
    Python -> ``sys.executable``.
    """
    env_py = _env_path("ET_PDF2EPUB_OCR_PYTHON", "IP2E_OCR__PYTHON")
    if env_py is not None:
        return env_py
    cfg = _runtime_config()
    saved = _saved_path(cfg, "paddle_python")
    if saved is not None:
        return saved
    bases = ([root] if root is not None else []) + [_embedded_root(), config.DATA_DIR]
    for base in bases:
        cand = _venv_python_in(base / "ocr-venv")
        if cand is not None:
            return cand
    for base in _runtime_dirs(root) if root is not None else []:
        cand = _venv_python_in(base / "ocr-venv")
        if cand is not None:
            return cand
    if _probe_paddle(Path(sys.executable)) is not None:
        return Path(sys.executable)
    return None


def _probe_paddle(py_exe: Path) -> dict[str, Any] | None:
    """Cached ``_probe_paddle_uncached`` (one probe per interpreter path)."""
    if py_exe is None:
        return None
    key = str(py_exe)
    with _LOCK:
        if key in _PROBE_CACHE:
            hit = _PROBE_CACHE[key]
            return dict(hit) if hit else None
    result = _probe_paddle_uncached(py_exe)
    with _LOCK:
        _PROBE_CACHE[key] = dict(result) if result else None
    return result


def _probe_paddle_uncached(py_exe: Path) -> dict[str, Any] | None:
    """Return {"device": "gpu"|"cpu"} when ``paddle`` imports, else None."""
    if py_exe is None:
        return None
    code = (
        "import json\n"
        "try:\n"
        "    import paddle\n"
        "except Exception:\n"
        "    print('NONE'); raise SystemExit(0)\n"
        "dev='cpu'\n"
        "try:\n"
        "    if paddle.device.is_compiled_with_cuda() and paddle.device.cuda.device_count()>0:\n"
        "        dev='gpu'\n"
        "except Exception:\n"
        "    dev='cpu'\n"
        "print(json.dumps({'device':dev}))\n"
    )
    try:
        proc = subprocess.run(
            [str(py_exe), "-c", code],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, env=_clean_env(py_exe.parent.parent if py_exe.parent.name in ("Scripts", "bin") else Path.cwd()),
        )
    except Exception:
        return None
    out = (proc.stdout or "").strip().splitlines()
    if not out:
        return None
    try:
        data = json.loads(out[-1])
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("device") not in ("gpu", "cpu"):
        return None
    return data


_MINERU_RELS = ("mineru-venv/bin/mineru", "mineru-venv/Scripts/mineru.exe",
                "mineru-venv/bin/mineru-kit", "mineru-venv/Scripts/mineru-kit.exe")


def _mineru_cli(root: Path) -> Path | None:
    """Discover the MinerU CLI (Contract v1 §2).

    Priority: env ``IP2E_PARSER__CLI`` -> saved ``mineru_cli`` -> embedded
    ``mineru-venv`` -> auto-scanned valid MinerU CLI.
    """
    env_cli = _env_path("IP2E_PARSER__CLI", "ET_PDF2EPUB_MINERU_CLI")
    if env_cli is not None:
        return env_cli
    cfg = _runtime_config()
    saved = _saved_path(cfg, "mineru_cli")
    if saved is not None:
        return saved
    bases = ([root] if root is not None else []) + [_embedded_root(), config.DATA_DIR]
    for base in bases:
        for rel in _MINERU_RELS:
            cand = base / rel
            if cand.is_file():
                return cand
    for base in _runtime_dirs(root) if root is not None else []:
        for rel in _MINERU_RELS:
            cand = base / rel
            if cand.is_file():
                return cand
    return None


def _mineru_home(root: Path) -> Path | None:
    """Discover the MinerU model home (Contract v1 §2).

    Priority: env ``IP2E_PARSER__HOME`` -> saved ``mineru_home`` -> embedded
    ``models/mineru_home`` -> auto-scanned ``models/mineru_home``.
    """
    env_home = str(os.environ.get("IP2E_PARSER__HOME", "") or "").strip()
    if env_home and Path(env_home).is_dir():
        return Path(env_home)
    cfg = _runtime_config()
    saved = str(cfg.get("mineru_home") or "").strip()
    if saved and Path(saved).is_dir():
        return Path(saved)
    bases = ([root] if root is not None else []) + [_embedded_root(), config.DATA_DIR]
    for base in bases:
        cand = base / "models" / "mineru_home"
        if cand.is_dir():
            return cand
    for base in _runtime_dirs(root) if root is not None else []:
        cand = base / "models" / "mineru_home"
        if cand.is_dir():
            return cand
    return None


def _inject_runtime_env(env: dict[str, str], root: Path | None) -> dict[str, str]:
    """Inject resolved Paddle/MinerU paths into a pdf2epub subprocess env."""
    try:
        ocr_py = _ocr_python(root) if root is not None else None
        if ocr_py is not None:
            env["IP2E_OCR__PYTHON"] = str(ocr_py)
        mineru = _mineru_cli(root) if root is not None else None
        if mineru is not None:
            env["IP2E_PARSER__CLI"] = str(mineru)
        home = _mineru_home(root) if root is not None else None
        if home is not None:
            env["IP2E_PARSER__HOME"] = str(home)
    except Exception:
        pass
    return env


def _clean_env(root: Path, api_cfg: dict[str, Any] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for k in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
        env.pop(k, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if root is not None:
        env["PYTHONPATH"] = str(root)
    if api_cfg:
        if api_cfg.get("base_url"):
            env["IP2E_AI__BASE_URL"] = str(api_cfg["base_url"])
        if api_cfg.get("model"):
            env["IP2E_AI__MODEL"] = str(api_cfg["model"])
        if api_cfg.get("api_key"):
            env["IP2E_API_KEY"] = str(api_cfg["api_key"])
            env["DEEPSEEK_API_KEY"] = str(api_cfg["api_key"])
    return env


def doctor(force: bool = False) -> dict[str, Any]:
    if not is_desktop_supported():
        return {"available": False, "reason": "移动端不支持本地 GPU OCR，请在桌面端识别为 EPUB 后导入"}
    root = pdf2epub_root()
    if root is None:
        return {"available": False, "reason": "未找到 pdf2epub 引擎目录（可通过 ET_PDF2EPUB_DIR 指定）"}
    with _LOCK:
        if _DOCTOR_CACHE and not force:
            return dict(_DOCTOR_CACHE)
    py = _engine_python(root)
    info: dict[str, Any] = {"available": True, "root": str(root), "python": str(py)}
    try:
        proc = subprocess.run(
            [str(py), "-m", "app.cli", "doctor", "--json", "--no-log"],
            cwd=str(root),
            env=_clean_env(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
        )
        if proc.stdout and proc.stdout.strip().startswith("{"):
            info["doctor"] = json.loads(proc.stdout)
    except Exception as exc:
        info["doctor_error"] = str(exc)[:200]
    with _LOCK:
        _DOCTOR_CACHE.clear()
        _DOCTOR_CACHE.update(info)
    return info


def status() -> dict[str, Any]:
    doc = doctor(force=False)
    conn = connections.effective()
    vision_model = conn.get("vision_model") or conn.get("model") or ""
    root = pdf2epub_root()
    src_kind = engine_source()
    runtime_cfg = pdf_ocr_runtime.load_config()
    try:
        base_deps = pdf_ocr_runtime.check_base_deps()
    except Exception:
        base_deps = {"ok": False, "missing": []}
    ocr_py = _ocr_python(root) if root is not None else None
    probe = _probe_paddle(ocr_py) if ocr_py is not None else None
    paddle_available = probe is not None
    paddle_device = str(probe.get("device")) if probe else "none"
    mineru_path = _mineru_cli(root) if root is not None else None
    mineru_available = mineru_path is not None
    mineru_home = _mineru_home(root) if root is not None else None
    if not paddle_available:
        local_label = "未安装 Paddle"
    elif paddle_device == "gpu":
        local_label = "本地 GPU (Paddle + MinerU)" if mineru_available else "本地 GPU (Paddle)"
    else:
        local_label = "本地 CPU (Paddle)"
    return {
        **doc,
        "engine_source": src_kind,
        "paddle_available": paddle_available,
        "paddle_device": paddle_device,
        "mineru_available": mineru_available,
        "paddle_python": str(ocr_py) if ocr_py is not None else "",
        "mineru_cli": str(mineru_path) if mineru_path is not None else "",
        "mineru_home": str(mineru_home) if mineru_home is not None else "",
        "runtime": runtime_cfg,
        "base_deps_ok": bool(base_deps.get("ok")),
        "missing_base_deps": list(base_deps.get("missing") or []),
        "local_mode_label": local_label,
        "vision_available": True,
        "default_mode": "local_gpu" if (is_desktop_supported() and paddle_available) else "vision",
        "inherited_model": {
            "provider": conn.get("provider", ""),
            "label": conn.get("label", ""),
            "model": conn.get("model", ""),
            "vision_model": vision_model,
            "base_url": conn.get("base_url", ""),
            "mock": bool(conn.get("mock", False)),
            "has_key": bool(conn.get("api_key")),
        },
    }


def estimate(pdf_path: str | Path, page_range: str = "",
             prefer_text_layer: bool = True, two_up: bool = True) -> dict[str, Any]:
    return pdf_vision_ocr.estimate_pdf(
        pdf_path, page_range=page_range,
        prefer_text_layer=prefer_text_layer, two_up=two_up,
    )


def _job_file(job_id: str) -> Path:
    return JOBS_DIR / job_id / "job.json"


def _save_job(job: dict[str, Any], *, preserve_cancel: bool = True) -> None:
    """Persist job state under lock without clobbering an active cancel flag."""
    job_id = job["job_id"]
    with _LOCK:
        existing = _JOBS.get(job_id)
        if existing is None:
            disk = store.read_json(_job_file(job_id), {})
            if isinstance(disk, dict) and disk.get("job_id"):
                existing = disk
        if preserve_cancel and existing and existing.get("cancel_requested") and not job.get("cancel_requested"):
            job["cancel_requested"] = True
        _JOBS[job_id] = dict(job)
        snapshot = dict(job)
        store.save_json(_job_file(job_id), snapshot)


def _is_cancel_requested(job_id: str) -> bool:
    """Lock-protected read of the shared cancel flag."""
    with _LOCK:
        j = _JOBS.get(job_id)
        if j is not None:
            return bool(j.get("cancel_requested"))
    disk = store.read_json(_job_file(job_id), {})
    return bool(isinstance(disk, dict) and disk.get("cancel_requested"))


def _is_active(job_id: str) -> bool:
    with _LOCK:
        return job_id in _ACTIVE_JOBS


def _with_timing(job: dict[str, Any]) -> dict[str, Any]:
    out = dict(job)
    state = out.get("state")
    elapsed: float | None = None
    if isinstance(out.get("elapsed_sec"), (int, float)):
        elapsed = round(float(out["elapsed_sec"]), 1)
    started_at = out.get("started_at")
    if state == "running" and isinstance(started_at, str) and started_at.strip():
        try:
            started = datetime.fromisoformat(started_at)
            now = datetime.now(started.tzinfo) if started.tzinfo is not None else datetime.now()
            elapsed = round(max(0.0, (now - started).total_seconds()), 1)
        except (ValueError, TypeError):
            pass
    if elapsed is not None or state == "running":
        out["elapsed_sec"] = elapsed if elapsed is not None else 0.0
    try:
        progress = float(out.get("progress") or 0)
    except (TypeError, ValueError):
        progress = 0.0
    if state == "running" and 2 < progress < 100 and out.get("elapsed_sec") is not None and out["elapsed_sec"] >= 2:
        out["eta_sec"] = max(1, round(out["elapsed_sec"] * (100.0 - progress) / max(1.0, progress - 2.0)))
    elif state == "done":
        out["eta_sec"] = 0
    else:
        out["eta_sec"] = None
    return out


def get_job(job_id: str) -> dict[str, Any]:
    with _LOCK:
        active = job_id in _ACTIVE_JOBS
        cached = dict(_JOBS[job_id]) if job_id in _JOBS else None
    if cached is not None:
        if cached.get("state") == "running" and not active:
            cached["state"] = "interrupted"
            cached["message"] = "任务被服务重启或异常中断，可重新启动或续跑"
            try:
                _save_job(cached)
            except Exception:
                pass
        return _with_timing(cached)
    data = store.read_json(_job_file(job_id), {})
    if not isinstance(data, dict) or not data.get("job_id"):
        raise FileNotFoundError(f"未找到识别任务：{job_id}")
    with _LOCK:
        if job_id in _JOBS:
            cached_now = dict(_JOBS[job_id])
            active_now = job_id in _ACTIVE_JOBS
            if cached_now.get("state") == "running" and not active_now:
                cached_now["state"] = "interrupted"
                cached_now["message"] = "任务被服务重启或异常中断，可重新启动或续跑"
            return _with_timing(cached_now)
        active = job_id in _ACTIVE_JOBS
    if data.get("state") == "running" and not active:
        data["state"] = "interrupted"
        data["message"] = "任务被服务重启或异常中断，可重新启动或续跑"
        try:
            _save_job(data)
        except Exception:
            pass
    return _with_timing(data)


def list_jobs(limit: int = 20) -> list[dict[str, Any]]:
    if not JOBS_DIR.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for d in sorted(JOBS_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not d.is_dir():
            continue
        jf = d / "job.json"
        if not jf.is_file():
            continue
        try:
            out.append(_with_timing(get_job(d.name)))
        except Exception:
            continue
        if len(out) >= limit:
            break
    return out


def _popen_group_kwargs() -> dict[str, Any]:
    """Start a step in its own process group so cancel can kill grandchildren
    (e.g. MinerU workers) that would otherwise keep the stdout pipe open."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=15)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _page_list(pages: list[int], limit: int = 30) -> str:
    return "、".join(str(p) for p in pages[:limit]) + ("…" if len(pages) > limit else "")


def _missing_pages_note(job: dict[str, Any]) -> str:
    """Lost pages belong in the headline, not only in the log."""
    note = ""
    if job.get("failed_pages"):
        note += f"；第 {_page_list(job['failed_pages'], 8)} 页识别失败，可点「继续识别」重试"
    if job.get("damaged_pages"):
        note += f"；第 {_page_list(job['damaged_pages'], 8)} 页在 PDF 中已损坏，内容可能缺失"
    return note


def cancel_job(job_id: str) -> dict[str, Any]:
    """Safely request cancellation for either vision threads or local_gpu subprocesses."""
    job = get_job(job_id)
    with _LOCK:
        active = job_id in _ACTIVE_JOBS
        proc = _PROCS.get(job_id)
        if active or job.get("state") in ("running", "interrupted"):
            mem = _JOBS.get(job_id)
            if mem is not None:
                mem["cancel_requested"] = True

    if proc is not None and proc.poll() is None:
        _kill_tree(proc)

    if active:
        job["cancel_requested"] = True
        if job.get("state") == "running":
            job["message"] = "正在取消 PDF 识别…"
        _save_job(job)
    elif job.get("state") in ("running", "interrupted"):
        job["cancel_requested"] = True
        job["state"] = "cancelled"
        job["message"] = "已取消 PDF 识别"
        job["finished_at"] = datetime.now().isoformat(timespec="seconds")
        _save_job(job)

    return {
        "ok": True,
        "job_id": job_id,
        "state": job.get("state", ""),
        "cancel_requested": bool(job.get("cancel_requested")),
    }


def _run_step(job: dict[str, Any], root: Path, env: dict[str, str],
              args: list[str], stage: str, p_start: int, p_end: int) -> str:
    job_id = job["job_id"]
    if _is_cancel_requested(job_id):
        raise RuntimeError("CANCELLED")
    py = _engine_python(root)
    first = str(args[0]) if args else ""
    if first and (first.endswith(".py") or "/" in first or "\\" in first):
        cmd = [str(py), *args]
    else:
        cmd = [str(py), "-m", *args]
    job.update({"stage": stage, "progress": p_start, "message": f"正在执行：{stage}…"})
    _save_job(job)

    proc = subprocess.Popen(
        cmd,
        cwd=str(root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **_popen_group_kwargs(),
    )
    with _LOCK:
        _PROCS[job_id] = proc

    # Read stdout on a helper thread: a blocking ``for line in stdout`` never
    # returns while the child (or a grandchild holding the pipe) is silent, so
    # cancel and timeouts were never checked and the job froze forever.
    import queue as _queue
    q: _queue.Queue[str | None] = _queue.Queue()

    def _reader() -> None:
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                q.put(raw_line)
        except Exception:
            pass
        finally:
            q.put(None)

    threading.Thread(target=_reader, name=f"pdf-step-{job_id}", daemon=True).start()
    lines: list[str] = []
    started = time.monotonic()
    last_output = started
    stuck = ""
    try:
        while True:
            try:
                raw = q.get(timeout=0.5)
            except _queue.Empty:
                now = time.monotonic()
                if _is_cancel_requested(job_id):
                    break
                if now - last_output > STEP_IDLE_TIMEOUT:
                    stuck = f"{int(STEP_IDLE_TIMEOUT)} 秒没有任何输出，判定卡住"
                    break
                if now - started > STEP_TOTAL_TIMEOUT:
                    stuck = f"超过 {int(STEP_TOTAL_TIMEOUT)} 秒仍未完成"
                    break
                continue
            if raw is None:
                break
            last_output = time.monotonic()
            line = raw.rstrip("\r\n")
            if not line:
                continue
            lines.append(line)
            m = re.match(r"^\[(\d+)/(\d+)\]\s*(.*)$", line.strip())
            if m:
                done, total, msg = int(m.group(1)), max(1, int(m.group(2))), m.group(3)
                pct = p_start + int((p_end - p_start) * min(1.0, done / total))
                job["progress"] = pct
                job["message"] = f"{stage}（{done}/{total}）：{msg[:80]}"
            logs = list(job.get("logs") or [])
            logs.append(line[:240])
            job["logs"] = logs[-60:]
            _save_job(job)
            if _is_cancel_requested(job_id):
                break
        if _is_cancel_requested(job_id) or stuck:
            _kill_tree(proc)
            try:
                rc = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                rc = -9
        else:
            try:
                # stdout is closed; the process should exit promptly.
                rc = proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                rc = -9
    finally:
        with _LOCK:
            _PROCS.pop(job_id, None)
        if proc.poll() is None:
            _kill_tree(proc)

    if _is_cancel_requested(job_id):
        raise RuntimeError("CANCELLED")
    if stuck:
        tail = "\n".join(lines[-6:])
        raise RuntimeError(f"{stage} {stuck}，已终止：{tail[:400]}")
    if rc != 0:
        tail = "\n".join(lines[-6:])
        raise RuntimeError(f"{stage} 失败（退出码 {rc}）：{tail[:400]}")
    job["progress"] = p_end
    _save_job(job)
    return "\n".join(lines)


def _launch_job(
    job: dict[str, Any],
    *,
    import_fn: Callable[[Path], tuple[Any, dict[str, Any]]] | None = None,
) -> None:
    """Start the background OCR worker thread for an already-persisted job."""
    job_id = job["job_id"]
    job_dir = _job_file(job_id).parent
    proj_dir = Path(str(job.get("project_dir") or (job_dir / "project")))
    proj_dir.mkdir(parents=True, exist_ok=True)
    src = Path(str(job["pdf_path"]))
    out_epub = Path(str(job["epub_path"]))
    opts = dict(job.get("options") or {})
    resolved_mode = str(job.get("mode") or opts.get("mode") or "vision")
    title = str(job.get("title") or src.stem)
    page_range = str(opts.get("page_range") or "")
    max_side = int(opts.get("max_side") or 1280)
    prefer_text_layer = bool(opts.get("prefer_text_layer", True))
    two_up = bool(opts.get("two_up", True))
    concurrency = int(opts.get("concurrency") or 6)
    detect_spread = bool(opts.get("detect_spread", True))
    use_mineru = bool(opts.get("use_mineru", False))
    preserve_pdf_layout = bool(opts.get("preserve_pdf_layout", False))
    ai_correct = bool(opts.get("ai_correct", False))
    ai_notes = bool(opts.get("ai_notes", False))
    auto_import = bool(opts.get("auto_import", True))
    ocr_model = str(opts.get("ocr_model") or "PP-OCRv6_medium")
    dpi = int(opts.get("dpi") or 250)
    image_profile = str(opts.get("image_profile") or "old_book")

    root = pdf2epub_root() if (resolved_mode == "local_gpu" and is_desktop_supported()) else None
    conn = connections.effective()
    env = _clean_env(root, conn) if root else {}
    no_mineru = False
    if root:
        env["IP2E_OCR__MODEL"] = ocr_model
        env["IP2E_IMAGE__DPI"] = str(max(150, min(600, dpi)))
        env["IP2E_IMAGE__PROFILE"] = image_profile
        ocr_py = _ocr_python(root)
        if ocr_py is not None:
            env["IP2E_OCR__PYTHON"] = str(ocr_py)
            probe = _probe_paddle(ocr_py)
            if probe is not None:
                env["IP2E_OCR__DEVICE"] = str(probe.get("device") or "cpu")
        mineru = _mineru_cli(root)
        if mineru is not None:
            env["IP2E_PARSER__CLI"] = str(mineru)
        if (not use_mineru) or (mineru is None):
            no_mineru = True
        mineru_home = _mineru_home(root)
        if mineru_home is not None:
            env["IP2E_PARSER__HOME"] = str(mineru_home)
    else:
        # Contract v1 §2: inject resolved runtime paths even when the engine
        # root is discovered lazily by the subprocess itself.
        _inject_runtime_env(env, None)

    def worker() -> None:
        t0 = time.monotonic()
        try:
            text_only = False
            if resolved_mode == "local_gpu" and prefer_text_layer:
                # Born-digital PDFs already carry their text: OCRing every
                # page took minutes for what a text-layer read does in seconds.
                job.update({"stage": "检查文字层", "progress": 2,
                            "message": "正在检查 PDF 是否自带文字层…"})
                _save_job(job)
                try:
                    sel = pdf_vision_ocr.parse_page_range(
                        page_range, pdf_vision_ocr.page_count(src))
                    need = pdf_vision_ocr.pages_needing_ocr(src, sel)
                    text_only = bool(sel) and not need
                    job.setdefault("logs", []).append(
                        "[文字层] 全部页面自带可用文字层，跳过 OCR，直接提取" if text_only
                        else f"[文字层] {len(need)}/{len(sel)} 页需要 OCR，走本地 OCR 流程")
                except Exception as exc:
                    job.setdefault("logs", []).append(f"[文字层] 检查失败，继续本地 OCR：{exc}")
                _save_job(job)
            if resolved_mode == "vision" or text_only:
                def on_prog(stage: str, done: int, total: int, msg: str) -> None:
                    pct = 5 + int(90 * min(1.0, done / max(1, total)))
                    job["stage"] = stage
                    job["progress"] = pct
                    if not _is_cancel_requested(job_id):
                        job["message"] = msg
                    logs = list(job.get("logs") or [])
                    logs.append(f"[{done}/{total}] {stage}: {msg}")
                    job["logs"] = logs[-60:]
                    _save_job(job)

                v_res = pdf_vision_ocr.run_vision_ocr(
                    src, job_dir, out_epub,
                    title=title,
                    page_range=page_range,
                    max_side=max(800, min(1920, max_side)),
                    prefer_text_layer=prefer_text_layer,
                    two_up=two_up,
                    concurrency=max(1, min(12, concurrency)),
                    text_only=text_only,
                    progress=on_prog,
                    cancel=lambda: _is_cancel_requested(job_id),
                )
                for key in ("failed_pages", "damaged_pages"):
                    job.pop(key, None)
                job.setdefault("stats", {})["vision"] = v_res
                if v_res.get("failed_pages"):
                    pages = v_res["failed_pages"]
                    job.setdefault("logs", []).append(
                        f"[警告] {len(pages)} 页识别失败已跳过（第 {_page_list(pages)} 页）；点「继续识别」只会重试这些页")
                    job["failed_pages"] = pages
                if v_res.get("damaged_pages"):
                    pages = v_res["damaged_pages"]
                    job.setdefault("logs", []).append(
                        f"[警告] 第 {_page_list(pages)} 页在 PDF 文件里已损坏，内容可能缺失；请换一份完整的 PDF")
                    job["damaged_pages"] = pages
                if v_res.get("missed_figure_pages"):
                    job.setdefault("logs", []).append(
                        f"[提示] 第 {_page_list(v_res['missed_figure_pages'])} 页有插图没能保留，请对照原书")
                job["stats"]["structure"] = {
                    "paragraphs": v_res.get("paragraphs", 0),
                    "notes": v_res.get("notes", 0),
                }
            else:
                assert root is not None
                report_path = proj_dir / "report.json"
                skip_prepare = False
                if report_path.is_file():
                    try:
                        rep_data = json.loads(report_path.read_text(encoding="utf-8"))
                        rep_pages = rep_data.get("pages") or []
                        if rep_pages and all(Path(str(p.get("original") or "")).is_file() for p in rep_pages):
                            skip_prepare = True
                    except Exception:
                        skip_prepare = False
                if skip_prepare:
                    job.setdefault("logs", []).append("[跳过] 已完成图像渲染与质量分析（复用 report.json）")
                    job["stage"] = "图像预处理与渲染"
                    job["progress"] = 18
                    job["message"] = "已复用上次图像渲染结果，直接进入下一步…"
                    _save_job(job)
                else:
                    _run_step(job, root, env,
                              ["app.cli", "prepare", "--pdf", str(src), "--project", str(proj_dir), "--json"],
                              "图像预处理与渲染", 5, 18)
                if detect_spread:
                    logical_manifest = proj_dir / "logical_pages.json"
                    logical_pdf = proj_dir / "logical.pdf"
                    skip_spread = (
                        skip_prepare
                        and logical_manifest.is_file()
                        and logical_pdf.is_file()
                        and logical_manifest.stat().st_mtime >= report_path.stat().st_mtime
                    )
                    if skip_spread:
                        job.setdefault("logs", []).append("[跳过] 已完成双页检测与逻辑页清单（复用 logical_pages.json）")
                        job["stage"] = "双页检测与切分"
                        job["progress"] = 25
                        job["message"] = "已复用上次双页检测结果…"
                        _save_job(job)
                    else:
                        _run_step(job, root, env,
                                  ["app.cli", "spread", "--project", str(proj_dir), "--json"],
                                  "双页检测与切分", 18, 25)
                parse_args = ["app.cli", "parse", "--project", str(proj_dir), "--resume", "--json"]
                if no_mineru:
                    parse_args.append("--no-mineru")
                _run_step(job, root, env, parse_args,
                          "PP-OCRv6 识别" if no_mineru else "MinerU 版面 + PP-OCRv6 识别", 25, 72)
                struct_out = _run_step(job, root, env,
                                       ["app.cli", "structure", "--project", str(proj_dir), "--json"],
                                       "章节段落与注释结构重建", 72, 82)
                try:
                    idx = struct_out.rfind("{")
                    if idx >= 0:
                        job.setdefault("stats", {})["structure"] = json.loads(struct_out[idx:])
                except Exception:
                    pass
                if ai_correct and not conn.get("mock") and conn.get("api_key"):
                    _run_step(job, root, env,
                              ["app.cli", "correct", "--project", str(proj_dir), "--provider", "openai", "--json"],
                              "AI 文本校对", 82, 88)
                if ai_notes and not conn.get("mock") and conn.get("api_key"):
                    _run_step(job, root, env,
                              ["scripts/audit_note_systems.py", "--project", str(proj_dir), "--ai"],
                              "AI 注释体系与锚点匹配", 88, 93)
                epub_args = ["app.cli", "epub", "--project", str(proj_dir), "--output", str(out_epub), "--json"]
                if preserve_pdf_layout:
                    epub_args.append("--preserve-pdf-layout")
                _run_step(job, root, env, epub_args, "生成 EPUB 3", 93, 98)

            if _is_cancel_requested(job_id):
                raise RuntimeError("CANCELLED")

            if auto_import and import_fn is not None and out_epub.is_file():
                job["stage"] = "导入工作台"
                job["message"] = "正在将识别后的 EPUB 导入翻译工作台…"
                _save_job(job)
                ms, rep = import_fn(out_epub)
                job["book_id"] = ms.book_id
                job.setdefault("stats", {})["imported_units"] = rep.get("units", len(ms.all_units()))

            job["state"] = "done"
            job["progress"] = 100
            job["elapsed_sec"] = round(time.monotonic() - t0, 1)
            job["finished_at"] = datetime.now().isoformat(timespec="seconds")
            job["message"] = f"识别完成（耗时 {job['elapsed_sec']} 秒）" + _missing_pages_note(job)
            _save_job(job)
        except Exception as exc:
            msg = str(exc)
            cancelled = msg == "CANCELLED" or isinstance(exc, llm.LLMCancelled) or _is_cancel_requested(job_id)
            job["state"] = "cancelled" if cancelled else "failed"
            job["message"] = "已取消 PDF 识别" if cancelled else msg[:400]
            job["elapsed_sec"] = round(time.monotonic() - t0, 1)
            job["finished_at"] = datetime.now().isoformat(timespec="seconds")
            _save_job(job)
        finally:
            with _LOCK:
                _ACTIVE_JOBS.discard(job_id)
                _PROCS.pop(job_id, None)

    try:
        threading.Thread(target=worker, daemon=True, name=f"pdf-ocr-{job_id}").start()
    except Exception:
        with _LOCK:
            _ACTIVE_JOBS.discard(job_id)
        raise


def start_job(
    pdf_path: str | Path,
    *,
    title: str = "",
    mode: str = "auto",
    ocr_model: str = "PP-OCRv6_medium",
    dpi: int = 250,
    image_profile: str = "old_book",
    detect_spread: bool = True,
    use_mineru: bool = False,
    preserve_pdf_layout: bool = False,
    ai_correct: bool = False,
    ai_notes: bool = False,
    auto_import: bool = True,
    page_range: str = "",
    max_side: int = 1280,
    prefer_text_layer: bool = True,
    two_up: bool = True,
    concurrency: int = 6,
    import_fn: Callable[[Path], tuple[Any, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    root = pdf2epub_root() if is_desktop_supported() else None
    resolved_mode = mode if mode in ("local_gpu", "vision") else ("local_gpu" if root is not None else "vision")
    if resolved_mode == "local_gpu" and root is None:
        raise ValueError("当前环境未找到本地 GPU OCR 引擎（pdf2epub），请切换为「云端省流视觉识图」模式")
    src = Path(pdf_path).expanduser()
    if not src.is_file() or src.suffix.lower() != ".pdf":
        raise ValueError(f"找不到有效的 PDF 文件：{src}")

    key = hashlib.sha1(f"{src.resolve()}|{src.stat().st_size}".encode("utf-8")).hexdigest()[:10]
    job_id = f"ocr-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{key}-{uuid.uuid4().hex[:4]}"
    job_dir = JOBS_DIR / job_id
    proj_dir = job_dir / "project"
    proj_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[\\/:*?"<>|]+', "_", (title or src.stem)).strip() or "ocr_book"
    out_epub = job_dir / f"{stem}.epub"

    conn = connections.effective()
    job: dict[str, Any] = {
        "job_id": job_id,
        "mode": resolved_mode,
        "state": "running",
        "stage": "准备中",
        "progress": 2,
        "message": "正在初始化识别引擎…",
        "pdf_path": str(src.resolve()),
        "title": title or src.stem,
        "project_dir": str(proj_dir),
        "epub_path": str(out_epub),
        "book_id": "",
        "stats": {},
        "logs": [],
        "cancel_requested": False,
        "model": (conn.get("vision_model") or conn.get("model") or "") if resolved_mode == "vision" else conn.get("model", ""),
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "finished_at": "",
        "options": {
            "mode": resolved_mode,
            "ocr_model": str(ocr_model or "PP-OCRv6_medium"),
            "dpi": int(dpi or 250),
            "image_profile": str(image_profile or "old_book"),
            "detect_spread": bool(detect_spread),
            "use_mineru": bool(use_mineru),
            "preserve_pdf_layout": bool(preserve_pdf_layout),
            "ai_correct": bool(ai_correct),
            "ai_notes": bool(ai_notes),
            "auto_import": bool(auto_import),
            "page_range": str(page_range or ""),
            "max_side": int(max_side or 1280),
            "prefer_text_layer": bool(prefer_text_layer),
            "two_up": bool(two_up),
            "concurrency": max(1, min(12, int(concurrency or 6))),
        },
    }
    with _LOCK:
        _ACTIVE_JOBS.add(job_id)
    _save_job(job, preserve_cancel=False)
    _launch_job(job, import_fn=import_fn)
    return dict(job)


def resume_job(
    job_id: str,
    import_fn: Callable[[Path], tuple[Any, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Resume a cancelled / interrupted / failed OCR job reusing the same job_id & job_dir."""
    job = get_job(job_id)
    with _LOCK:
        if job_id in _ACTIVE_JOBS:
            return dict(_JOBS.get(job_id, job))
    if job.get("state") == "done" and not job.get("failed_pages"):
        raise ValueError("该识别任务已完成，无需继续")

    src = Path(str(job.get("pdf_path") or "")).expanduser()
    if not src.is_file() or src.suffix.lower() != ".pdf":
        raise ValueError(f"找不到原 PDF 文件：{src}")

    opts = dict(job.get("options") or {})
    resolved_mode = str(job.get("mode") or opts.get("mode") or "vision")
    if resolved_mode not in ("local_gpu", "vision"):
        resolved_mode = "local_gpu" if (is_desktop_supported() and pdf2epub_root() is not None) else "vision"
    if resolved_mode == "local_gpu":
        if not is_desktop_supported() or pdf2epub_root() is None:
            raise ValueError("当前环境未找到本地 GPU OCR 引擎（pdf2epub），无法继续本地 GPU 任务")

    job_dir = _job_file(job_id).parent
    proj_dir = Path(str(job.get("project_dir") or (job_dir / "project")))
    proj_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[\\/:*?"<>|]+', "_", str(job.get("title") or src.stem)).strip() or "ocr_book"
    out_epub = Path(str(job.get("epub_path") or (job_dir / f"{stem}.epub")))

    conn = connections.effective()
    logs = list(job.get("logs") or [])
    logs.append("[恢复] 从上次中断处继续识别…")

    with _LOCK:
        if job_id in _ACTIVE_JOBS:
            return dict(_JOBS.get(job_id, job))
        _ACTIVE_JOBS.add(job_id)

    job["mode"] = resolved_mode
    job["project_dir"] = str(proj_dir)
    job["epub_path"] = str(out_epub)
    job["cancel_requested"] = False
    job["state"] = "running"
    job["stage"] = "继续识别"
    job["progress"] = max(2, int(job.get("progress") or 2))
    job["message"] = "正在从断点/检查点恢复识别…"
    job["finished_at"] = ""
    job["elapsed_sec"] = 0
    job["logs"] = logs[-60:]
    job["model"] = (
        (conn.get("vision_model") or conn.get("model") or "")
        if resolved_mode == "vision" else conn.get("model", "")
    )
    _save_job(job, preserve_cancel=False)
    _launch_job(job, import_fn=import_fn)
    return dict(job)
