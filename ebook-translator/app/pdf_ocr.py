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
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import config, connections, pdf_vision_ocr, store

DEFAULT_PDF2EPUB_DIR = Path(
    r"C:\Users\Hazyfrost\Documents\***REMOVED***\default-workspace\pdf2epub"
)
JOBS_DIR = config.DATA_DIR / "pdf_ocr"
_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_PROCS: dict[str, subprocess.Popen[str]] = {}
_DOCTOR_CACHE: dict[str, Any] = {}


def is_desktop_supported() -> bool:
    return os.environ.get("ET_MOBILE") != "1"


def _venv_python(root: Path) -> Path | None:
    candidates = (
        root / ".venv" / "bin" / "python",
        root / ".venv" / "Scripts" / "python.exe",
    )
    return next((p for p in candidates if p.is_file()), None)


def pdf2epub_root() -> Path | None:
    env = str(os.environ.get("ET_PDF2EPUB_DIR", "") or "").strip()
    candidates = ([Path(env)] if env else []) + [
        config.BASE_DIR.parent / "pdf2epub",
        Path.home() / ".local" / "share" / "pdf2epub",
        DEFAULT_PDF2EPUB_DIR,
    ]
    for p in candidates:
        if (p / "app" / "cli.py").is_file() and _venv_python(p) is not None:
            return p
    return None


def _clean_env(root: Path, api_cfg: dict[str, Any] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for k in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
        env.pop(k, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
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
    py = _venv_python(root)
    if py is None:
        return {"available": False, "reason": "未找到 pdf2epub 虚拟环境 Python"}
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
    return {
        **doc,
        "vision_available": True,
        "default_mode": "local_gpu" if doc.get("available") else "vision",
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


def _save_job(job: dict[str, Any]) -> None:
    with _LOCK:
        _JOBS[job["job_id"]] = dict(job)
    store.save_json(_job_file(job["job_id"]), job)


def get_job(job_id: str) -> dict[str, Any]:
    with _LOCK:
        if job_id in _JOBS:
            return dict(_JOBS[job_id])
    data = store.read_json(_job_file(job_id), {})
    if not isinstance(data, dict) or not data.get("job_id"):
        raise FileNotFoundError(f"未找到识别任务：{job_id}")
    if data.get("state") == "running" and job_id not in _PROCS:
        data["state"] = "interrupted"
        data["message"] = "任务被服务重启中断，可重新启动或续跑"
    return data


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
            out.append(get_job(d.name))
        except Exception:
            continue
        if len(out) >= limit:
            break
    return out


def cancel_job(job_id: str) -> dict[str, Any]:
    job = get_job(job_id)
    job["cancel_requested"] = True
    _save_job(job)
    with _LOCK:
        proc = _PROCS.get(job_id)
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
    return {"ok": True, "job_id": job_id}


def _run_step(job: dict[str, Any], root: Path, env: dict[str, str],
              args: list[str], stage: str, p_start: int, p_end: int) -> str:
    if job.get("cancel_requested"):
        raise RuntimeError("CANCELLED")
    py = _venv_python(root)
    if py is None:
        raise RuntimeError("未找到 pdf2epub 虚拟环境 Python")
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
    )
    with _LOCK:
        _PROCS[job["job_id"]] = proc

    lines: list[str] = []
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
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
            if job.get("cancel_requested"):
                proc.terminate()
                break
        rc = proc.wait()
    finally:
        with _LOCK:
            _PROCS.pop(job["job_id"], None)

    if job.get("cancel_requested"):
        raise RuntimeError("CANCELLED")
    if rc != 0:
        tail = "\n".join(lines[-6:])
        raise RuntimeError(f"{stage} 失败（退出码 {rc}）：{tail[:400]}")
    job["progress"] = p_end
    _save_job(job)
    return "\n".join(lines)


def start_job(
    pdf_path: str | Path,
    *,
    title: str = "",
    mode: str = "auto",
    ocr_model: str = "PP-OCRv6_medium",
    dpi: int = 400,
    image_profile: str = "old_book",
    detect_spread: bool = True,
    preserve_pdf_layout: bool = False,
    ai_correct: bool = False,
    ai_notes: bool = False,
    auto_import: bool = True,
    page_range: str = "",
    max_side: int = 1280,
    prefer_text_layer: bool = True,
    two_up: bool = True,
    concurrency: int = 3,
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
    job_id = f"ocr-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{key}"
    job_dir = JOBS_DIR / job_id
    proj_dir = job_dir / "project"
    proj_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[\\/:*?"<>|]+', "_", (title or src.stem)).strip() or "ocr_book"
    out_epub = job_dir / f"{stem}.epub"

    conn = connections.effective()
    env = _clean_env(root, conn) if root else {}
    if root:
        env["IP2E_OCR__MODEL"] = str(ocr_model or "PP-OCRv6_medium")
        env["IP2E_IMAGE__DPI"] = str(max(150, min(600, int(dpi or 400))))
        env["IP2E_IMAGE__PROFILE"] = str(image_profile or "old_book")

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
            "dpi": int(dpi or 400),
            "image_profile": str(image_profile or "old_book"),
            "detect_spread": bool(detect_spread),
            "preserve_pdf_layout": bool(preserve_pdf_layout),
            "ai_correct": bool(ai_correct),
            "ai_notes": bool(ai_notes),
            "auto_import": bool(auto_import),
            "page_range": str(page_range or ""),
            "max_side": int(max_side or 1280),
            "prefer_text_layer": bool(prefer_text_layer),
            "two_up": bool(two_up),
        },
    }
    _save_job(job)

    def worker() -> None:
        t0 = time.monotonic()
        try:
            if resolved_mode == "vision":
                def on_prog(stage: str, done: int, total: int, msg: str) -> None:
                    pct = 5 + int(90 * min(1.0, done / max(1, total)))
                    job.update({"stage": stage, "progress": pct, "message": msg})
                    logs = list(job.get("logs") or [])
                    logs.append(f"[{done}/{total}] {stage}: {msg}")
                    job["logs"] = logs[-60:]
                    _save_job(job)

                v_res = pdf_vision_ocr.run_vision_ocr(
                    src, job_dir, out_epub,
                    title=title or src.stem,
                    page_range=page_range,
                    max_side=max(800, min(1920, int(max_side or 1280))),
                    prefer_text_layer=bool(prefer_text_layer),
                    two_up=bool(two_up),
                    concurrency=max(1, min(6, int(concurrency or 3))),
                    progress=on_prog,
                    cancel=lambda: bool(get_job(job_id).get("cancel_requested")),
                )
                job["stats"]["vision"] = v_res
                job["stats"]["structure"] = {
                    "paragraphs": v_res.get("paragraphs", 0),
                    "notes": v_res.get("notes", 0),
                }
            else:
                assert root is not None
                _run_step(job, root, env,
                          ["app.cli", "prepare", "--pdf", str(src), "--project", str(proj_dir), "--json"],
                          "图像预处理与渲染", 5, 18)
                if detect_spread:
                    _run_step(job, root, env,
                              ["app.cli", "spread", "--project", str(proj_dir), "--json"],
                              "双页检测与切分", 18, 25)
                _run_step(job, root, env,
                          ["app.cli", "parse", "--project", str(proj_dir), "--resume", "--json"],
                          "MinerU 版面 + PP-OCRv6 识别", 25, 72)
                struct_out = _run_step(job, root, env,
                                       ["app.cli", "structure", "--project", str(proj_dir), "--json"],
                                       "章节段落与注释结构重建", 72, 82)
                try:
                    idx = struct_out.rfind("{")
                    if idx >= 0:
                        job["stats"]["structure"] = json.loads(struct_out[idx:])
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

            if auto_import and import_fn is not None and out_epub.is_file():
                job["stage"] = "导入工作台"
                job["message"] = "正在将识别后的 EPUB 导入翻译工作台…"
                _save_job(job)
                ms, rep = import_fn(out_epub)
                job["book_id"] = ms.book_id
                job["stats"]["imported_units"] = rep.get("units", len(ms.all_units()))

            job["state"] = "done"
            job["progress"] = 100
            job["elapsed_sec"] = round(time.monotonic() - t0, 1)
            job["finished_at"] = datetime.now().isoformat(timespec="seconds")
            job["message"] = f"识别完成（耗时 {job['elapsed_sec']} 秒）"
            _save_job(job)
        except Exception as exc:
            msg = str(exc)
            job["state"] = "cancelled" if msg == "CANCELLED" else "failed"
            job["message"] = "已取消 PDF 识别" if msg == "CANCELLED" else msg[:400]
            job["elapsed_sec"] = round(time.monotonic() - t0, 1)
            job["finished_at"] = datetime.now().isoformat(timespec="seconds")
            _save_job(job)

    threading.Thread(target=worker, daemon=True, name=f"pdf-ocr-{job_id}").start()
    return job
