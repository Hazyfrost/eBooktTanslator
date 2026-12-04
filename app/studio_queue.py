"""Persistent, one-at-a-time template-learning queue.

The unified learning panel used to block until a whole book/collection was
aligned. This module keeps uploaded jobs on disk, gives an estimate before the
worker starts, and processes one job at a time so several template-learning
tasks can be queued while the current one is still running.
"""
from __future__ import annotations

import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config, parallel, store, studio, templates

QUEUE_DIR = config.DATA_DIR / "template_queue"
QUEUE_FILE = QUEUE_DIR / "queue.json"
_LOCK = threading.RLock()
_WORKER: threading.Thread | None = None
_RUNNING_CANCEL = threading.Event()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load() -> list[dict[str, Any]]:
    data = store.read_json(QUEUE_FILE, [])
    return data if isinstance(data, list) else []


def _save(jobs: list[dict[str, Any]]) -> None:
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    store.save_json(QUEUE_FILE, jobs)


def _public(job: dict[str, Any]) -> dict[str, Any]:
    out = dict(job)
    out.pop("files", None)
    return out


def _recover_stale() -> None:
    """A process restart cannot leave a job "running" forever."""
    global _WORKER
    with _LOCK:
        if _WORKER and _WORKER.is_alive():
            return
        jobs = _load()
        changed = False
        for job in jobs:
            if job.get("status") == "running":
                job["status"] = "failed"
                job["error"] = "服务重启或队列线程中断，任务未完成；可点重试。"
                job["finished_at"] = _now()
                changed = True
        if changed:
            _save(jobs)


def _saved_to_template(job: dict[str, Any]) -> bool:
    """A completed job disappears once its result is saved/merged to a live template."""
    if job.get("status") != "done":
        return False
    # A merge into an existing template is intentionally not a reason to hide:
    # the same analysis result can be merged into several templates. Only
    # "save as a new template" hides the queue item.
    sid = str(job.get("session_id") or "").strip()
    if not sid:
        return False
    try:
        session = studio.load(sid)
        tid = str(session.get("saved_template_id") or "").strip()
        return bool(tid and templates.effective(tid))
    except Exception:
        return False


def list_jobs() -> list[dict[str, Any]]:
    _recover_stale()
    with _LOCK:
        jobs = _load()
    visible = [j for j in jobs if not _saved_to_template(j)]
    return [_public(j) for j in sorted(visible, key=lambda x: x.get("created_at", ""), reverse=True)]


def _safe(name: str) -> str:
    raw = Path(str(name or "file")).name
    cleaned = "".join(c for c in raw if c.isalnum() or c in "._- ()[]")
    return cleaned[:100] or "file"


def create_job(references: list[Path], originals: list[Path],
               groups: list[dict[str, Any]], name: str = "", book_id: str = "",
               use_model: bool = True,
               target_template_id: str = "",
               autostart: bool = True,
               learn_level: str = "standard",
               instruction: str = "",
               reference_template_id: str = "") -> dict[str, Any]:
    """Copy one prepared upload set to a queue job and start the worker."""
    if not references:
        raise ValueError("至少需要一本中译本")
    learn_level = str(learn_level or "standard").lower()
    if learn_level not in ("quick", "standard", "deep"):
        learn_level = "standard"
    job_id = f"q-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4]}"
    job_dir = QUEUE_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    ref_rel: list[str] = []
    orig_rel: list[str] = []
    for index, path in enumerate(references):
        target = job_dir / f"r{index:03d}-{_safe(path.name)}"
        shutil.copy2(path, target)
        ref_rel.append(target.name)
    for index, path in enumerate(originals):
        target = job_dir / f"o{index:03d}-{_safe(path.name)}"
        shutil.copy2(path, target)
        orig_rel.append(target.name)
    prepared: list[dict[str, Any]] = []
    for group in groups:
        ri = [int(x) for x in (group.get("references") or [])]
        oi = [int(x) for x in (group.get("originals") or [])]
        prepared.append({
            "name": str(group.get("name") or ""),
            "references": [ref_rel[x] for x in ri],
            "originals": [orig_rel[x] for x in oi],
        })
    estimate: dict[str, Any] = {}
    try:
        estimate = studio.estimate_groups(
            [{"references": [job_dir / x for x in g["references"]],
              "originals": [job_dir / x for x in g["originals"]]}
             for g in prepared], use_model=use_model, book_id=book_id,
            level=learn_level)
    except Exception as exc:
        estimate = {"seconds": 0, "tokens": 0, "error": str(exc)[:200]}
    job = {
        "id": job_id, "status": "queued" if autostart else "draft",
        "created_at": _now(),
        "started_at": "", "finished_at": "", "name": str(name or "")[:60],
        "book_id": str(book_id or ""), "use_model": bool(use_model),
        "learn_level": learn_level,
        "instruction": str(instruction or "").strip()[:1600],
        "reference_template_id": str(reference_template_id or "").strip()[:120],
        "groups": prepared, "estimate": estimate, "session_id": "", "error": "",
        "target_template_id": str(target_template_id or ""),
        "merged_template_id": "", "merge_error": "", "elapsed": 0,
        "progress": 0, "stage": "待开始", "cancel_requested": False,
    }
    with _LOCK:
        jobs = _load()
        jobs.append(job)
        _save(jobs)
    if autostart:
        ensure_worker()
    return _public(job)


def start_queue(instruction: str = "", reference_template_id: str = "") -> dict[str, Any]:
    """Move all draft jobs to queued and start the worker."""
    focus = str(instruction or "").strip()[:1600]
    reference_id = str(reference_template_id or "").strip()[:120]
    with _LOCK:
        jobs = _load()
        started = 0
        for job in jobs:
            if job.get("status") == "draft":
                if focus:
                    job["instruction"] = focus
                if reference_id:
                    job["reference_template_id"] = reference_id
                job["status"] = "queued"
                started += 1
        if focus or reference_id:
            for job in jobs:
                if job.get("status") in ("queued", "running"):
                    if focus:
                        job["instruction"] = focus
                    if reference_id:
                        job["reference_template_id"] = reference_id
        if started or focus or reference_id:
            _save(jobs)
    ensure_worker()
    return {"ok": True, "started": started, "queue": list_jobs()}


def cancel_job(job_id: str) -> dict[str, Any]:
    with _LOCK:
        jobs = _load()
        job = next((j for j in jobs if j.get("id") == job_id), None)
        if not job:
            raise ValueError("待办任务不存在")
        if job.get("status") == "running":
            raise ValueError("当前任务正在学习，不能取消；完成后再操作")
        if job.get("status") == "running":
            job["cancel_requested"] = True
            job["stage"] = "取消中"
            _save(jobs)
            _RUNNING_CANCEL.set()
            return _public(job)
        if job.get("status") not in ("draft", "queued", "failed"):
            raise ValueError("该任务不需要取消")
        job["status"] = "cancelled"
        job["finished_at"] = _now()
        _save(jobs)
        shutil.rmtree(QUEUE_DIR / job_id, ignore_errors=True)
    return _public(job)


def mark_merged(session_id: str, template_id: str) -> None:
    """Remember merge targets without removing the reusable analysis session."""
    sid, tid = str(session_id or ""), str(template_id or "")
    if not sid or not tid:
        return
    with _LOCK:
        jobs = _load()
        changed = False
        for job in jobs:
            if job.get("session_id") != sid:
                continue
            ids = list(job.get("merged_template_ids") or [])
            if tid not in ids:
                ids.append(tid)
            job["merged_template_ids"] = ids[-20:]
            job["merged_template_id"] = tid
            changed = True
        if changed:
            _save(jobs)


def delete_job(job_id: str) -> dict[str, Any]:
    """Remove a non-running queue record; running jobs must be cancelled first."""
    with _LOCK:
        jobs = _load()
        hit = next((j for j in jobs if str(j.get("id")) == str(job_id)), None)
        if hit is None:
            raise ValueError("待办不存在")
        status = str(hit.get("status") or "")
        if status in ("running", "queued"):
            raise ValueError("该待办正在等待或运行，请先取消后再删除")
        if status not in ("draft", "failed", "cancelled", "done"):
            raise ValueError("当前状态不能删除")
        jobs = [j for j in jobs if str(j.get("id")) != str(job_id)]
        _save(jobs)
        return hit


def delete_cancelled_job(job_id: str) -> dict[str, Any]:
    """Backward-compatible alias for deleting a cancelled record."""
    with _LOCK:
        jobs = _load()
        job = next((j for j in jobs if j.get("id") == job_id), None)
        if not job:
            raise ValueError("待办任务不存在")
        if job.get("status") != "cancelled":
            raise ValueError("只有已取消的待办记录可以删除")
        jobs = [j for j in jobs if j.get("id") != job_id]
        _save(jobs)
    shutil.rmtree(QUEUE_DIR / job_id, ignore_errors=True)
    return _public(job)


def retry_job(job_id: str) -> dict[str, Any]:
    with _LOCK:
        jobs = _load()
        job = next((j for j in jobs if j.get("id") == job_id), None)
        if not job:
            raise ValueError("待办任务不存在")
        if job.get("status") not in ("failed", "cancelled"):
            raise ValueError("只有失败或取消的任务可以重试")
        job.update({"status": "queued", "error": "", "started_at": "",
                    "finished_at": "", "elapsed": 0})
        _save(jobs)
    ensure_worker()
    return _public(job)


def _progress_ticker(job_id: str, stop: threading.Event) -> None:
    """Coarse progress while the synchronous analyzer is running."""
    while not stop.wait(1.2):
        with _LOCK:
            jobs = _load()
            current = next((j for j in jobs if j.get("id") == job_id), None)
            if not current or current.get("status") != "running":
                return
            if int(current.get("progress", 0) or 0) < 88:
                current["progress"] = min(88, int(current.get("progress", 0) or 0) + 2)
                current["stage"] = "提取/对齐/归纳中"
                _save(jobs)


def _work() -> None:
    while True:
        with _LOCK:
            jobs = _load()
            job = next((j for j in jobs if j.get("status") == "queued"), None)
            if not job:
                return
            job["status"] = "running"
            job["started_at"] = _now()
            job["error"] = ""
            job["progress"] = 2
            job["stage"] = "准备"
            _save(jobs)
        _RUNNING_CANCEL.clear()
        studio.set_cancel_probe(_RUNNING_CANCEL.is_set)
        started = time.time()
        stop_tick = threading.Event()
        threading.Thread(target=_progress_ticker, args=(job["id"], stop_tick),
                         name="template-progress", daemon=True).start()
        try:
            job_dir = QUEUE_DIR / job["id"]
            groups = [{
                "references": [job_dir / x for x in g.get("references") or []],
                "originals": [job_dir / x for x in g.get("originals") or []],
            } for g in job.get("groups") or []]
            from .llm import get_adapter
            adapter = get_adapter() if job.get("use_model") else None
            session = studio.analyze_groups(
                groups, adapter=adapter, name=job.get("name", ""),
                book_id=job.get("book_id", ""),
                level=job.get("learn_level", "standard"),
                instruction=job.get("instruction", ""),
                reference_template_id=job.get("reference_template_id", ""))
            status, error, session_id = "done", "", session.get("id", "")
            # Merge is intentionally manual: the UI shows a diff preview
            # first, then calls the merge endpoint after confirmation.
            merged = ""
            merge_error = ""
        except parallel.CancelledError:
            status, error, session_id = "cancelled", "已取消", ""
            merged = merge_error = ""
        except Exception as exc:  # queue failures must never kill the worker
            status, error, session_id = "failed", str(exc)[:500], ""
            merged = merge_error = ""
        finally:
            stop_tick.set()
            _RUNNING_CANCEL.clear()
            studio.set_cancel_probe(None)
        elapsed = round(time.time() - started, 1)
        with _LOCK:
            jobs = _load()
            current = next((j for j in jobs if j.get("id") == job["id"]), None)
            if current:
                current.update({"status": status, "error": error,
                                "session_id": session_id, "finished_at": _now(),
                                "merged_template_id": merged,
                                "merge_error": merge_error, "elapsed": elapsed,
                                "progress": 100 if status == "done" else current.get("progress", 0),
                                "stage": "完成" if status == "done" else ("已取消" if status == "cancelled" else "失败")})
                _save(jobs)
        shutil.rmtree(QUEUE_DIR / job["id"], ignore_errors=True)


def ensure_worker() -> None:
    global _WORKER
    _recover_stale()
    with _LOCK:
        if _WORKER and _WORKER.is_alive():
            return
        if not any(j.get("status") == "queued" for j in _load()):
            return
        _WORKER = threading.Thread(target=_work, name="template-queue", daemon=True)
        _WORKER.start()
