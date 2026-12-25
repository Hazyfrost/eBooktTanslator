"""Local FastAPI workbench. Binds to 127.0.0.1 only; no external UI dependencies."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import (chinese, ai_review, calibre, config, connections, dictionary as dictionary_mod,
               epub_io, facts, formats, glossary,
               images as image_mod, languages, lexicon, markdown as md,
               memory as memory_mod, names as names_mod, outline, parallel, pdf_ocr,
               pdf_ocr_runtime, references,
               report as report_mod, rules, store, studio, studio_queue, system_open,
               templates, termbook, usage as usage_mod, web_book)
from . import core_terms
from .core_terms import CORE_TERMS
from .llm import LLMError, get_adapter
from .pipeline import Pipeline, import_book
from .schemas import (DEFAULT_CONCURRENCY, ApplyRevisionRequest, CalibreConfigRequest,
                      CalibreConvertRequest, CalibreOpenRequest, ChineseVariantRequest,
                      ConnectionPayload, ConnectionTestRequest,
                      DoubtDecisionRequest, DoubtScanRequest,
                      ExportRequest, FactDecisionRequest, FeedbackRequest, ImageEditRequest,
                      ImageSelectionRequest, ImageTranslateRequest, ImportRequest,
                      NameEditRequest, OutlineEditRequest, ParallelAlignRequest,
                      ParallelConfirmRequest, ParamsRequest, PatchesRequest,
                      PdfOcrEstimateRequest, PdfOcrStartRequest, PdfQualityRequest, ReferenceLearnRequest, ReferenceUpdateRequest,
                      RequirementSaveRequest, RequirementTemplateRequest,
                      RetranslateRequest, TemplateBindRequest, TemplateSaveRequest,
                      TermbookDecisionRequest, TermbookEditRequest,
                      TermIdRequest, TextRequest, WebDiscoverRequest,
                      WebExportRequest, WebImportRequest, WebRevealRequest,
                      TranslationSettings, TranslateRequest, TrialRequest)

app = FastAPI(title="电子书翻译工作台", version="stage1+")


# Local-only API guard. The server listens on loopback with no auth, so without
# this any web page the user visits could POST /api/quit, upload files or start
# paid LLM jobs (simple form posts skip CORS preflight), and a DNS-rebinding
# page could read responses back.
_LOOPBACK_NAMES = {"127.0.0.1", "localhost", "[::1]", "::1"}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _hostname(hostport: str) -> str:
    hostport = (hostport or "").strip().lower()
    if hostport.startswith("["):
        return hostport.split("]", 1)[0] + "]"
    return hostport.rsplit(":", 1)[0] if hostport.count(":") == 1 else hostport


@app.middleware("http")
async def _local_origin_guard(request: Request, call_next: Any) -> Any:
    bind_host = os.getenv("ET_HOST", "127.0.0.1").strip().lower()
    host_hdr = request.headers.get("host", "")
    # DNS rebinding: when bound to loopback, only loopback Host names are ours.
    if bind_host in _LOOPBACK_NAMES and _hostname(host_hdr) not in _LOOPBACK_NAMES:
        return JSONResponse({"detail": "forbidden host"}, status_code=403)
    if request.method not in _SAFE_METHODS:
        origin = request.headers.get("origin")
        if origin is not None:
            from urllib.parse import urlsplit
            o = urlsplit(origin)
            if origin == "null" or o.netloc.lower() != host_hdr.strip().lower():
                return JSONResponse({"detail": "cross-origin request refused"},
                                    status_code=403)
    return await call_next(request)
# Contract v1 §3: PDF OCR runtime management routes (/api/pdf-ocr/runtime*).
if getattr(pdf_ocr_runtime, "router", None) is not None:
    app.include_router(pdf_ocr_runtime.router)
STATIC = Path(__file__).resolve().parent / "static"
_running: dict[str, bool] = {}
_trial_running: dict[str, bool] = {}
_image_running: dict[str, bool] = {}
_cancels: dict[str, threading.Event] = {}
_trial_cancels: dict[str, threading.Event] = {}
_image_cancels: dict[str, threading.Event] = {}
_hard_cleanup: dict[str, str] = {}
# Live speed recorders, registered by whichever translation loop is active so
# /speed can explain a slow run while it is still running.
_speed_live: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()
# Parsed Pipeline per project, invalidated by manuscript mtime. Two entries are
# enough for "current book + the one the user just switched from" without
# holding every converted book in memory (Android has a tighter heap).
_PIPE_CACHE: dict[str, tuple[tuple[int, int, int], Pipeline]] = {}
_PIPE_CACHE_MAX = max(1, int(os.environ.get("ET_PIPE_CACHE", "2") or 2))
_PIPE_BOOK_LOCKS: dict[str, threading.Lock] = {}
_CHAR_COUNT_CACHE: dict[str, tuple[tuple[int, int, int], tuple[int, int]]] = {}

TERMINAL_STATES = {"done", "done_with_errors", "failed", "budget_stopped",
                   "cancelled", "quota_stopped", "rate_limited"}


def _book_stamp(book_id: str) -> tuple[int, int, int]:
    """Cheap invalidation key: manuscript + wal + settings mtime."""
    def mtime(path: Path) -> int:
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return 0

    return (
        mtime(store.p_manuscript(book_id)),
        mtime(store.p_wal(book_id)),
        mtime(store.p_settings(book_id)),
    )


def _pipe(book_id: str) -> Pipeline:
    """Return a per-book Pipeline, reusing the parsed manuscript across calls.

    Every API request used to rebuild Pipeline (manuscript parse + settings +
    termbook scan). Opening a project fires several requests, and on Android
    (Chaquopy/Python on ARM) that added seconds before the first screen. The
    cached entry is keyed by the manuscript/settings mtime, so any save by the
    translation worker or a settings change invalidates it automatically.
    """
    path = store.p_manuscript(book_id)
    if not path.exists():
        raise HTTPException(404, f"项目不存在：{book_id}")
    stamp = _book_stamp(book_id)
    with _lock:
        hit = _PIPE_CACHE.get(book_id)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        book_lock = _PIPE_BOOK_LOCKS.setdefault(book_id, threading.Lock())
    # Serialize cold construction per book so parallel UI requests (?limit=0
    # and /settings) share one parse instead of parsing manuscript.json twice.
    with book_lock:
        stamp = _book_stamp(book_id)
        with _lock:
            hit = _PIPE_CACHE.get(book_id)
            if hit is not None and hit[0] == stamp:
                return hit[1]
        try:
            pipe = Pipeline(book_id)
        except LLMError as exc:
            raise HTTPException(400, str(exc)) from exc
        with _lock:
            _PIPE_CACHE[book_id] = (stamp, pipe)
            while len(_PIPE_CACHE) > _PIPE_CACHE_MAX:
                _PIPE_CACHE.pop(next(iter(_PIPE_CACHE)))
        return pipe


def _require_idle_for_export(book_id: str) -> None:
    """Export reads the cached Pipeline and rewrites report.json; doing that
    while a run writes the manuscript produced half-old/half-new books."""
    with _lock:
        busy = bool(_running.get(book_id) or _trial_running.get(book_id))
        cleaning = _hard_cleanup.get(book_id) == "pending"
    if busy:
        raise HTTPException(409, "该书正在翻译或试译中，请先暂停或等待完成后再导出")
    if cleaning:
        raise HTTPException(409, "正在彻底取消并清理译文，请稍后再导出")


def _export_running(book_id: str) -> bool:
    with _EXPORT_JOBS_LOCK:
        job = _EXPORT_JOBS.get(book_id)
        return bool(job and job.get("state") == "running")


def _forget_pipe(book_id: str) -> None:
    with _lock:
        _PIPE_CACHE.pop(book_id, None)


def _require_confirmed(book_id: str) -> None:
    if not store.load_settings(book_id).image_confirmed:
        raise HTTPException(400, "请先在「翻译前要求」中确认图片处理方式，再开始翻译")


def _require_pdf_quality(book_id: str) -> None:
    """A blocked text PDF must never reach a translation model."""
    quality = store.read_json(store.p_pdf_quality(book_id), {})
    if not isinstance(quality, dict) or not quality.get("blocked"):
        return
    if not store.load_settings(book_id).pdf_quality_block:
        return  # explicit user override; the import warning remains visible
    raise HTTPException(400, str(quality.get("reason") or "文字型 PDF 质量检查未通过，已停止翻译。"))


def _require_live_model() -> None:
    if connections.is_mock():
        return
    e = connections.effective()
    if not e["model"]:
        raise HTTPException(400, "尚未指定模型名：OpenRouter 等网关必须指定模型（例如 openai/gpt-4o-mini）。"
                                 "请在「连接与模型」里选择或输入模型后重试。")
    warning = connections.model_warning(e["model"])
    if warning:
        raise HTTPException(400, warning)


def _check_source_language(book_id: str, pipe: Pipeline | None = None) -> None:
    """Block a severely wrong source-language setting before spending tokens.

    The import notice is advisory, but a book marked French while its prose is
    overwhelmingly English makes the model treat English as a foreign quotation
    and keep whole paragraphs untranslated. Only fire on an extreme mismatch so
    a deliberately chosen language is not blocked in normal cases.
    """
    pipe = pipe or _pipe(book_id)
    settings = store.load_settings(book_id)
    selected = languages.normalize_code(settings.source_language)
    sample = " ".join(u.source_plain() for u in pipe.ms.all_units()[:120])[:20000]
    if len(sample.strip()) < 200:
        return
    detection = languages.detect(sample)
    suggested = str(detection.get("suggested", "") or "")
    confidence = float(detection.get("confidence", 0) or 0)
    scores = detection.get("scores") or {}
    if not suggested or suggested == selected or confidence < 0.8:
        return
    best = float(scores.get(suggested, 0) or 0)
    chosen = float(scores.get(selected, 0) or 0)
    if best < 20 or chosen > best * 0.08:
        return
    raise HTTPException(
        400,
        f"源语言设置为「{languages.label(selected)}」，但正文检测为「{languages.label(suggested)}」"
        f"（置信度 {round(confidence * 100)}%）。继续翻译会把英文当成外来词保留；"
        "请先在「准备」里把源语言改为检测结果，再开始翻译。")


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/")
def index() -> Response:
    """Serve the shell with per-file cache stamps so WebView2 never shows a stale UI."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for name in ("style.css", "app.js", "tips.js"):
        path = STATIC / name
        try:
            stamp = int(path.stat().st_mtime)
        except OSError:
            stamp = 0
        html = html.replace(f"/static/{name}", f"/static/{name}?v={stamp}")
    return Response(content=html, media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/status")
def status() -> dict[str, Any]:
    return {
        "llm": connections.status(),
        "python": platform.python_version(),
        "target_stack": "Python 3.11 + FastAPI",
        "stack_note": "源码按 Python 3.11 兼容语法编写；本机仅有 3.13，用于本次验证",
        "data_dir": str(config.DATA_DIR),
        "source_language": config.SOURCE_LANGUAGE,
        "target_language": config.TARGET_LANGUAGE,
        "languages": languages.list_languages(),
        "source_languages": [{"code": c, "label": languages.label(c)}
                             for c in languages.BUILTIN_LANGUAGES],
        "target_languages": [{"code": c, "label": languages.label(c)}
                             for c in languages.BUILTIN_LANGUAGES],
        "formats": [{"key": k, **formats.info(k)}
                    for k in ("epub", "docx", "html", "txt", "md",
                              "pdf", "mobi", "azw3")],
        "format_policy": ("原生格式同格式进、同格式出；文字型 PDF 只作输入（主导出为 Markdown）；"
                          "MOBI/AZW3 经本机 Calibre 转 EPUB 解析，导出后再派生回原格式；"
                          "Calibre 转换产物一律是额外文件，不覆盖主导出；不支持 DRM"),
        "calibre": calibre.probe(),
        "scope": ("阶段 0 + 1 + 2 + 3：多语种互译与简繁本地化；可取消、限流/配额提示、"
                  "token 与预计时间、Markdown 预览；术语对照表与独立译者注五种原生格式均支持；"
                  "翻译要求可保存为可继承的模板并可上传参考中译本学习翻译方法；"
                  "文字型 PDF 带质量门禁；MOBI/AZW3 与派生格式经本机 Calibre；"
                  "试译可按章节范围进行并实时显示进度，首次出现的人名可只把人名字符串发往维基查证中文译名"
                  "（查不到则保留原文），并提供翻译速度报告；"
                  "原文被方括号包围的整段文字同样照常翻译；"
                  "翻译前可选快速／匀速／慢速三档上下文；整书翻译默认开启有上限并发，"
                  "短段可合并打包请求，遇到 429 会自动降档，并复用书级准备与合并落盘加速；"
                  "图片内文字可在 EPUB / Word / HTML / 纯文本 / Markdown 中单独翻译；"
                  "导出目录标签随已确认的正文标题同步译成中文；"
                  "反问、号召、讽刺与煽动性措辞保留原有感情色彩；"
                  "正文里夹杂的其他语言原样保留并在括号中注明语种与译意；"
                  "默认按中文句法重组长句（时间／条件在前、短句流水推进），多用汉语虚词衔接；"
                  "可从网页目录页导入整本书：自动识别序言／正文／附录与注释页，按顺序抓取并合成 EPUB；"
                  "可导入已有中译本 EPUB 与本书未译原文逐段配对，确认后按段提供参考译文并生成模板；"
                  "译后疑点可三级查词并生成待补词条，报告自动刷新，完成时有通知"),
        "templates_enabled": True,
        "languages_enabled": True,
        "calibre_enabled": True,
        "names_enabled": True,
        "speed_enabled": True,
        "trial_scopes_enabled": True,
        "concurrency_enabled": True,
        "adaptive_concurrency_enabled": True,
        "packing_enabled": True,
        "preparation_reuse_enabled": True,
        "checkpoint_enabled": True,
        "context_modes_enabled": True,
        "bracket_fix_enabled": True,
        "report_autorefresh_enabled": True,
        "completion_notify_enabled": True,
        "doubt_lexicon_enabled": True,
        "image_formats": sorted(formats.IMAGE_FORMATS),
        "toc_translation_enabled": True,
        "emotion_tone_enabled": True,
        "foreign_language_enabled": True,
        "syntax_mode_enabled": True,
        "parallel_template_enabled": True,
        "web_import_enabled": True,
        "web_import_note": "只抓同一站点、同一目录下的页面；逐页请求，可先预览章节再导入",
        "syntax_modes": ["target_idiomatic", "source_faithful"],
        "context_modes": ["fast", "steady", "slow"],
        "concurrency_default": DEFAULT_CONCURRENCY,
    }


# ---------- connection / model discovery ----------

@app.get("/api/connection")
def get_connection() -> dict[str, Any]:
    return {"config": connections.public_config(), "status": connections.status()}


@app.post("/api/connection")
def set_connection(payload: ConnectionPayload) -> dict[str, Any]:
    data = payload.dict()
    # Fields the client did not send keep their saved value; otherwise every
    # save from a UI that omits them would silently wipe them (fallback chain).
    for key in ("fallback_models", "tiered_enabled", "light_model"):
        if key not in payload.__fields_set__:
            data.pop(key, None)
    connections.save(data)
    return {"ok": True, "config": connections.public_config(), "status": connections.status()}


@app.post("/api/connection/keys/{keyid}/activate")
def activate_connection_key(keyid: str) -> dict[str, Any]:
    try:
        connections.activate_key(keyid)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "config": connections.public_config(),
            "status": connections.status()}


@app.delete("/api/connection/keys/{keyid}")
def delete_connection_key(keyid: str) -> dict[str, Any]:
    try:
        connections.delete_key(keyid)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "config": connections.public_config(),
            "status": connections.status()}


@app.post("/api/connection/test")
def test_connection(req: ConnectionTestRequest) -> dict[str, Any]:
    return connections.test_connection(req.with_chat)


@app.get("/api/models")
def models(refresh: int = 0) -> dict[str, Any]:
    return connections.fetch_models(force=bool(refresh))


@app.get("/api/models/local")
def local_models(refresh: int = 0) -> dict[str, Any]:
    return connections.fetch_local_models(force=bool(refresh))


# ---------- extra providers, favourite models, strong/light routing ----------

def _provider_hub() -> dict[str, Any]:
    return {"providers": connections.profiles_public(),
            "favorites": connections.favorites(),
            "tiered": connections.tiered()}


@app.get("/api/providers")
def list_providers() -> dict[str, Any]:
    return _provider_hub()


@app.post("/api/providers")
def upsert_provider(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        row = connections.save_profile(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "id": row["id"], **_provider_hub()}


@app.delete("/api/providers/{pid}")
def remove_provider(pid: str) -> dict[str, Any]:
    try:
        connections.delete_profile(pid)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, **_provider_hub()}


@app.get("/api/providers/{pid}/models")
def provider_models(pid: str, refresh: int = 0) -> dict[str, Any]:
    try:
        return connections.fetch_models(force=bool(refresh), provider_id=pid)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/favorites")
def set_favorites(payload: dict[str, Any]) -> dict[str, Any]:
    items = payload.get("favorites")
    if not isinstance(items, list):
        raise HTTPException(400, "favorites 必须是列表")
    connections.save_favorites(items)
    return {"ok": True, **_provider_hub()}


@app.post("/api/tiered")
def set_tiered(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        connections.save_tiered(payload)
    except FileNotFoundError as exc:
        raise HTTPException(400, str(exc)) from exc
    _PIPE_CACHE.clear()  # cached pipelines hold the old strong adapter
    return {"ok": True, **_provider_hub()}


@app.get("/api/local/scan")
def local_scan() -> dict[str, Any]:
    """Probe common local OpenAI-compatible ports (Ollama/LM Studio/vLLM...)."""
    return connections.scan_local()


# ---------- projects ----------

@app.get("/api/usage")
def usage_stats(interval: str = "hour", metric: str = "tokens") -> dict[str, Any]:
    return usage_mod.series(interval=interval, metric=metric)


@app.get("/api/projects")
def projects() -> list[dict[str, Any]]:
    return store.list_projects()


@app.delete("/api/projects/{book_id}")
def delete_project(book_id: str, confirm: str = "") -> dict[str, Any]:
    """Permanently delete one local project (requires confirm=<book_id>)."""
    if str(confirm or "") != str(book_id):
        raise HTTPException(400, "请先确认删除：confirm 必须与项目编号一致")
    task = store.read_json(store.p_task(book_id), {})
    if isinstance(task, dict) and task.get("state") == "running":
        raise HTTPException(409, "该项目正在翻译，请先取消任务再删除")
    try:
        result = store.delete_project(book_id)
    except ValueError as exc:
        message = str(exc)
        raise HTTPException(404 if "不存在" in message else 400, message) from exc
    _forget_pipe(book_id)
    try:
        memory_mod.refresh(force=True)
    except Exception:
        pass
    return result


def _supported_hint() -> str:
    return ", ".join(formats.supported_suffixes())


def _import(path: Path) -> dict[str, Any]:
    path = Path(path).expanduser()
    if not path.exists():
        raise HTTPException(400, f"文件不存在：{path}")
    if not formats.detect(path):
        raise HTTPException(400, f"不支持 {path.suffix or '(无扩展名)'}；"
                                 f"目前支持：{_supported_hint()}")
    try:
        ms, report = import_book(path)
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(400, f"文件无法解析：{exc}") from exc
    return {"book_id": ms.book_id, "title": ms.title, **report}


@app.post("/api/import")
def import_path(req: ImportRequest) -> dict[str, Any]:
    return _import(Path(req.path))


@app.post("/api/upload")
def upload(file: UploadFile = File(...)) -> dict[str, Any]:
    filename = file.filename or ""
    if not formats.detect(filename):
        raise HTTPException(400, f"不支持 {Path(filename).suffix or '(无扩展名)'}；"
                                 f"目前支持：{_supported_hint()}")
    try:
        dest = _store_upload(file, Path(filename).name)
    except ValueError as exc:
        raise HTTPException(413, str(exc)) from exc
    return {"path": str(dest), "filename": file.filename}


MAX_UPLOAD_MB = int(os.environ.get("ET_MAX_UPLOAD_MB", "2048") or 2048)


def _store_upload(file: UploadFile, name: str) -> Path:
    """Stream an upload to disk under a content-hash folder.

    Uploads used to land at uploads/<name> after being read fully into memory:
    two different books with the same file name overwrote each other (even
    while one was being imported), and a large scanned PDF could exhaust RAM on
    Android. The original file name is kept because the book id derives from it.
    """
    import hashlib
    import uuid as _uuid
    limit = MAX_UPLOAD_MB * 1024 * 1024
    config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = config.UPLOADS_DIR / f".incoming-{_uuid.uuid4().hex}"
    digest = hashlib.sha256()
    size = 0
    try:
        with tmp.open("wb") as out:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise ValueError(f"文件超过 {MAX_UPLOAD_MB} MB 上限（可用 ET_MAX_UPLOAD_MB 调整）")
                digest.update(chunk)
                out.write(chunk)
        folder = config.UPLOADS_DIR / digest.hexdigest()[:16]
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / name
        if dest.exists() and dest.stat().st_size == size:
            tmp.unlink(missing_ok=True)  # identical re-upload: reuse
        else:
            os.replace(tmp, dest)
        return dest
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _translated_book_title(ms: Any) -> str:
    """Translated title if the manuscript carries one; used for quick export names."""
    try:
        if getattr(ms, "title_unit_id", ""):
            unit = ms.unit(ms.title_unit_id)
            text = unit.translation_plain().strip() if unit else ""
            if text:
                return text
        for unit in ms.all_units():
            if unit.kind in ("metadata", "heading"):
                text = unit.translation_plain().strip()
                if text:
                    return text
    except Exception:
        pass
    return ""


@app.get("/api/books/{book_id}")
def book(book_id: str, offset: int = 0, limit: int = 60) -> dict[str, Any]:
    ms = _pipe(book_id).ms
    if limit <= 0:
        all_u = ms.all_units()
        hidden_blank = sum(1 for u in all_u if not u.source_plain().strip())
        payload = {
            "total": len(all_u) - hidden_blank,
            "hidden_blank": hidden_blank,
            "markdown": "",
            "units": [],
        }
    else:
        payload = md.visible_payload(ms, offset, min(limit, 300))
    return {
        "book_id": book_id, "title": ms.title,
        "translated_title": _translated_book_title(ms), "toc": ms.toc,
        "total_units": payload["total"], "hidden_blank": payload["hidden_blank"],
        "offset": offset, "markdown": payload["markdown"],
        "note_links": len(ms.note_links),
        "resolved_note_links": sum(1 for l in ms.note_links if l.note_unit_id),
        "documents": [{"doc_id": d.doc_id, "title": d.title, "units": len(d.units)} for d in ms.documents],
        "units": payload["units"],
        "chapter_summaries": ms.chapter_summaries,
        "concepts": ms.concepts[:20],
        "format": ms.source_format,
        "format_label": formats.info(ms.source_format)["label"],
        "export_extension": formats.output_extension(ms),
        "supports_images": formats.supports_images(ms.source_format),
        "supports_translator_notes": formats.supports_translator_notes(ms.source_format),
        "source_language": languages.normalize_code(ms.source_language),
        "source_language_label": languages.label(ms.source_language),
        "input_format": str((ms.layout or {}).get("input_format", ms.source_format)),
        "pdf_quality": store.read_json(store.p_pdf_quality(book_id), {}),
        "derived": store.read_json(store.p_derived(book_id), {}),
    }


@app.get("/api/books/{book_id}/source")
def source_preview(book_id: str, offset: int = 0, limit: int = 60,
                   doc_id: str = "") -> dict[str, Any]:
    """Original-text preview (never exposes translations)."""
    ms = _pipe(book_id).ms
    payload = md.source_payload(ms, offset, limit, doc_id)
    return {"book_id": book_id, "format": ms.source_format,
            "format_label": formats.info(ms.source_format)["label"],
            "source_language_label": languages.label(ms.source_language),
            **payload}


@app.get("/api/books/{book_id}/residues")
def residues(book_id: str) -> dict[str, Any]:
    """Units with visible English residue, for preview highlighting and jumps."""
    ms = _pipe(book_id).ms
    lang = ms.source_language
    items: list[dict[str, Any]] = []
    allowed: set[str] = set()
    for entry in termbook.entries(store.load_settings(book_id), ms, book_id):
        if entry.target:
            allowed.add(entry.source)
    for name, row in names_mod.resolved(book_id).items():
        if row.get("target"):
            allowed.add(name)
    for index, unit in enumerate(ms.visible_units()):
        plain = unit.translation_plain()
        source = unit.source_plain()
        spans: list[str] = []
        if unit.translation is None and unit.status not in ("blank", "locked"):
            spans = ["（整段未翻译）"]
        else:
            spans = rules.untranslated_spans(source, plain, allowed, lang)
            spans += rules.untranslated_brackets(source, plain, allowed, lang)
            spans += rules.untranslated_phrases(source, plain, allowed, lang)
            src_lang = languages.normalize_code(ms.source_language)
            tgt_lang = languages.normalize_code(getattr(ms, "target_language", "")
                                                or config.TARGET_LANGUAGE)
            for term, target in core_terms.terms_for_pair(src_lang, tgt_lang).items():
                if (target not in plain
                        and re.search(r"(?<![\w])" + re.escape(term) + r"(?![\w])",
                                      source, re.IGNORECASE)
                        and re.search(r"(?<![\w])" + re.escape(term) + r"(?![\w])",
                                      plain, re.IGNORECASE)):
                    spans.append(term)
        if spans:
            items.append({"unit_id": unit.unit_id, "index": index,
                          "excerpt": str(spans[0])[:160]})
    return {"count": len(items), "items": items}


@app.get("/api/books/{book_id}/search")
def search_book(book_id: str, q: str = "", scope: str = "both",
                limit: int = 50, offset: int = 0,
                anchor: int = 0) -> dict[str, Any]:
    """Case-insensitive full-text search over source and/or translation."""
    needle = str(q or "").strip()
    lim = max(1, min(int(limit or 50), 100))
    start = max(0, int(offset or 0))
    if not needle:
        return {"q": "", "total": 0, "items": [], "scope": scope,
                "offset": 0, "limit": lim, "anchor": 0}
    ms = _pipe(book_id).ms
    units = ms.visible_units()
    low = needle.casefold()
    matches: list[tuple[int, Any, bool, bool]] = []

    def snippet(text: str, hit: int) -> str:
        start = max(0, hit - 55)
        end = min(len(text), hit + len(needle) + 75)
        prefix = "…" if start else ""
        suffix = "…" if end < len(text) else ""
        return prefix + text[start:end].replace("\n", " ") + suffix

    for index, unit in enumerate(units):
        src = unit.source_plain()
        dst = unit.translation_plain()
        hit_src = src.casefold().find(low) >= 0
        hit_dst = bool(dst) and dst.casefold().find(low) >= 0
        if not ((scope in ("both", "source") and hit_src)
                or (scope in ("both", "translation") and hit_dst)):
            continue
        matches.append((index, unit, hit_src, hit_dst))
    total = len(matches)
    if anchor and start == 0:
        pos = next((i for i, m in enumerate(matches) if m[0] >= anchor), None)
        if pos is not None:
            start = (pos // lim) * lim
    start = min(start, max(0, total - 1)) if total else 0
    items: list[dict[str, Any]] = []
    for index, unit, hit_src, hit_dst in matches[start:start + lim]:
        src = unit.source_plain()
        dst = unit.translation_plain()
        doc = ms.document(unit.doc_id)
        items.append({
            "unit_id": unit.unit_id, "doc_id": unit.doc_id,
            "doc_title": (doc.title if doc else ""), "index": index,
            "kind": unit.kind,
            "source": snippet(src, src.casefold().find(low)) if hit_src else src[:140],
            "translation": snippet(dst, dst.casefold().find(low)) if hit_dst else "",
            "matched": ("source" if hit_src else "") +
                       ("+translation" if hit_src and hit_dst else
                        ("translation" if hit_dst else "")),
        })
    return {"q": needle, "total": total, "items": items, "scope": scope,
            "offset": start, "limit": lim, "anchor": max(0, int(anchor or 0)),
            "unit_count": len(units)}


@app.get("/api/memory")
def memory_stats() -> dict[str, Any]:
    return memory_mod.stats()


@app.post("/api/memory/rebuild")
def memory_rebuild() -> dict[str, Any]:
    memory_mod.refresh(force=True)
    return memory_mod.stats() | {"rebuilt": True}


@app.get("/api/books/{book_id}/bilingual")
def bilingual_export(book_id: str, fmt: str = "md") -> Response:
    """Bilingual (source + translation) Markdown/TXT export for study."""
    from urllib.parse import quote

    ms = _pipe(book_id).ms
    lines: list[str] = [f"# 《{ms.title or '未命名'}》双语对照", ""]
    current_doc = ""
    for unit in ms.visible_units():
        if unit.doc_id != current_doc:
            current_doc = unit.doc_id
            doc = ms.document(unit.doc_id)
            lines += ["", f"## {doc.title if doc else current_doc}", ""]
        source = unit.source_plain().strip()
        target = unit.translation_plain().strip()
        if not source and not target:
            continue
        if fmt == "txt":
            lines += ["【原文】" + source, "【译文】" + (target or "（未翻译）"), ""]
        else:
            lines += [f"**原文**  ", source, "", f"**译文**  ", target or "（未翻译）", ""]
    text = "\n".join(lines)
    extension = "txt" if fmt == "txt" else "md"
    media = "text/plain; charset=utf-8" if fmt == "txt" else "text/markdown; charset=utf-8"
    name = quote(f"{(ms.title or 'book')[:40]}-bilingual.{extension}")
    return Response(content=text.encode("utf-8"), media_type=media,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})


@app.get("/api/books/{book_id}/markdown")
def markdown_preview(book_id: str, offset: int = 0, limit: int = 100000,
                     show_source: int = 0, filename: str = "") -> Response:
    """Whole-book (or paged) Markdown preview; can also be downloaded as .md."""
    ms = _pipe(book_id).ms
    text = md.book_markdown(ms, bool(show_source),
                            ms.visible_units()[offset:offset + max(1, min(limit, 100000))])
    if filename:
        safe = "".join(c for c in filename if c.isalnum() or c in "-_ .\u4e00-\u9fff")[:80] or "book"
        if not safe.lower().endswith(".md"):
            safe += ".md"
        return Response(content=text.encode("utf-8"), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{safe}"'})
    return Response(content=text.encode("utf-8"), media_type="text/markdown; charset=utf-8")


@app.get("/api/books/{book_id}/settings")
def get_settings(book_id: str) -> dict[str, Any]:
    return {"settings": store.load_settings(book_id).dict(),
            "llm": connections.status()}


@app.post("/api/books/{book_id}/settings")
def set_settings(book_id: str, settings: TranslationSettings,
                 record: int = 0) -> dict[str, Any]:
    """``record=1`` is sent only by the explicit save button, never autosave.

    Autosave fires on every debounce/blur, so a half-typed instruction must
    never become a history record. Deduplication in templates.py handles the
    case where the user clicks save twice.
    """
    _pipe(book_id)
    source_targets: dict[str, str] = {}
    target_sources: dict[str, str] = {}
    for entry in settings.glossary:
        source = str(entry.source or "").strip()
        target = str(entry.target or "").strip()
        if not source or not target:
            continue
        skey = glossary.normalize(source).lower()
        if skey in source_targets and source_targets[skey] != target:
            raise HTTPException(400, f"术语「{source}」同时对应了「{source_targets[skey]}」和「{target}」；"
                                     "同一原文术语只能有一个中文译名。")
        if target in target_sources and target_sources[target] != source:
            raise HTTPException(400, f"中文术语「{target}」同时对应了「{target_sources[target]}」和「{source}」；"
                                     "同一中文译名不能对应不同原文术语。")
        source_targets[skey] = target
        target_sources[target] = source
    store.save_settings(book_id, settings)
    # Language is also persisted with the manuscript: QA / glossary / termbook
    # must keep using the same morphology outside the Pipeline.
    ms = store.load_manuscript(book_id)
    code = languages.normalize_code(settings.source_language)
    target_code = languages.normalize_code(
        getattr(settings, "target_language", "") or config.TARGET_LANGUAGE)
    if ms.source_language != code or getattr(ms, "target_language", "") != target_code:
        ms.source_language = code
        setattr(ms, "target_language", target_code)
        store.save_manuscript(ms)
    saved: dict[str, Any] = {}
    if record and settings.custom_instructions.strip():
        saved = templates.record_requirement(settings.custom_instructions, book_id,
                                             settings=settings.dict())
    return {"ok": True, "settings": settings.dict(),
            "source_language": code, "requirement_history": saved}


@app.get("/api/books/{book_id}/chapters")
def chapters(book_id: str) -> dict[str, Any]:
    """Chapter picker for a scoped trial, with the resume point as default."""
    ms = _pipe(book_id).ms
    by_doc: dict[str, list[Any]] = {}
    for u in ms.all_units():
        by_doc.setdefault(u.doc_id, []).append(u)
    visible_offsets: dict[str, int] = {}
    heading_offsets: dict[str, int] = {}
    heading_ids: dict[str, str] = {}
    heading_texts: dict[str, tuple[str, str]] = {}
    for index, u in enumerate(ms.visible_units()):
        visible_offsets.setdefault(u.doc_id, index)
        is_heading = (u.kind == "heading" or
                      str(u.tag or "").lower() in {"h1", "h2", "h3", "h4", "h5", "h6"})
        if is_heading and u.doc_id not in heading_offsets:
            heading_offsets[u.doc_id] = index
            heading_ids[u.doc_id] = u.unit_id
            translated = (u.translation_plain() or "").strip()
            original = (u.source_plain() or "").strip()
            if translated or original:
                heading_texts[u.doc_id] = (translated, original)
    rows: list[dict[str, Any]] = []
    for d in ms.documents:
        if d.doc_id == "@opf":
            continue
        units = by_doc.get(d.doc_id, [])
        pending = sum(1 for u in units
                      if u.translation is None and u.status != "locked")
        translated_title, original_title = (heading_texts.get(d.doc_id) or ("", ""))
        title = translated_title or original_title
        if not title:
            raw = str(d.title or "").strip()
            title = d.doc_id if not raw or re.search(r"\.x?html?$", raw, re.I) else raw
        rows.append({"doc_id": d.doc_id, "title": title,
                     "units": len(units), "pending": pending,
                     "translated": len(units) - pending,
                     "start_offset": heading_offsets.get(d.doc_id,
                                         visible_offsets.get(d.doc_id, 0)),
                     "start_unit_id": heading_ids.get(d.doc_id, "")})
    total_pending = sum(r["pending"] for r in rows)
    # Default to the chapter where work actually left off, never chapter one.
    current = next((r["doc_id"] for r in rows if r["pending"] > 0),
                   rows[0]["doc_id"] if rows else "")
    return {"chapters": rows, "current_doc_id": current,
            "total_pending": total_pending, "has_pending": total_pending > 0}


@app.post("/api/books/{book_id}/trial")
def trial(book_id: str, req: TrialRequest) -> dict[str, Any]:
    """Scoped trial with real-time progress written to task.json.

    The endpoint stays synchronous (so it can return the sample translations),
    but FastAPI runs sync endpoints in a threadpool: a browser polling /task
    concurrently sees every intermediate update.
    """
    _require_pdf_quality(book_id)   # a bad text layer is the more fundamental block
    _require_confirmed(book_id)
    _require_live_model()
    _check_source_language(book_id, _pipe(book_id))
    with _lock:
        if _hard_cleanup.get(book_id) == "pending":
            raise HTTPException(409, "正在彻底取消上一次翻译并清理产物，请稍后再试译")
        if _running.get(book_id) or _trial_running.get(book_id):
            raise HTTPException(409, "该书正在翻译中，请等待当前任务结束后再试译")
        if _export_running(book_id):
            raise HTTPException(409, "正在导出这本书，请等导出完成后再试译")
        _trial_running[book_id] = True
        flag = threading.Event()
        _trial_cancels[book_id] = flag
    # A private Pipeline, like translate(): the cached one is shared with
    # export/search/review requests, and re-pointing its adapter's cancel flag
    # (or reset()-ing an abort) leaked the trial's state into them.
    try:
        pipe = Pipeline(book_id)
    except Exception as exc:
        with _lock:
            _trial_running[book_id] = False
            _trial_cancels.pop(book_id, None)
        if isinstance(exc, LLMError):
            raise HTTPException(400, str(exc)) from exc
        raise
    pipe.adapter.cancel = flag.is_set
    limit = max(1, min(50, int(req.limit or 3)))
    started = time.monotonic()
    task: dict[str, Any] = {
        "state": "running", "kind": "trial", "done": 0, "total": 0,
        "message": "试译准备中…", "doc_id": req.doc_id,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "failures": [], "notices": [], "notice": None,
    }

    def progress(update: dict[str, Any]) -> None:
        task.update(update)
        task["updated_at"] = datetime.now().isoformat(timespec="seconds")
        task["elapsed_sec"] = round(time.monotonic() - started, 1)
        task["notice"] = pipe.notices[-1] if pipe.notices else None
        store.save_json(store.p_trial_task(book_id), task)

    store.save_json(store.p_trial_task(book_id), task)
    _speed_live[book_id] = {"recorder": pipe.speed, "started": started, "pipe": pipe}
    try:
        result = pipe.trial(limit, progress=progress, doc_id=req.doc_id)
        ok = sum(1 for s in result.get("samples", []) if s.get("status") == "ok")
        task.update({
            "state": "done", "done": ok,
            "total": result.get("selected", len(result.get("samples", []))),
            "message": f"试译完成：{ok} 段成功（{'指定章节' if req.doc_id else '全书待译起点'}）",
            "speed_bottleneck": (result.get("speed") or {}).get("bottleneck", ""),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "elapsed_sec": round(time.monotonic() - started, 1),
        })
        store.save_json(store.p_trial_task(book_id), task)
        return result
    except LLMError as exc:
        task.update({"state": "failed", "message": str(exc),
                     "finished_at": datetime.now().isoformat(timespec="seconds")})
        store.save_json(store.p_trial_task(book_id), task)
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        task.update({"state": "failed", "message": str(exc),
                     "finished_at": datetime.now().isoformat(timespec="seconds")})
        store.save_json(store.p_trial_task(book_id), task)
        raise
    finally:
        with _lock:
            _trial_running[book_id] = False
            _trial_cancels.pop(book_id, None)
        _speed_live.pop(book_id, None)


@app.post("/api/books/{book_id}/translate")
def translate(book_id: str, req: TranslateRequest) -> dict[str, Any]:
    _require_pdf_quality(book_id)
    _require_confirmed(book_id)
    _require_live_model()
    pipe = _pipe(book_id)  # validates connection before the thread starts
    _check_source_language(book_id, pipe)
    with _lock:
        if _hard_cleanup.get(book_id) == "pending":
            raise HTTPException(409, "正在彻底取消上一次翻译并清理产物，请稍后再开始")
        if _running.get(book_id) or _trial_running.get(book_id):
            raise HTTPException(409, "该书正在翻译或试译中")
        if _export_running(book_id):
            raise HTTPException(409, "正在导出这本书，请等导出完成后再开始翻译")
        _running[book_id] = True
        flag = threading.Event()
        _cancels[book_id] = flag
    started = time.monotonic()
    now_iso = datetime.now().isoformat(timespec="seconds")
    # Publish the new run before the worker starts. Otherwise the first UI poll
    # can still read the previous finished/budget task and immediately hide the
    # progress bar until the worker writes its own initial state.
    live = connections.effective()
    store.save_task(book_id, {
        "state": "running", "kind": "full", "done": 0, "total": 0,
        "message": "准备中", "stage": "准备", "model": live["model"],
        "provider_label": live["label"], "model_role": "model",
        "failures": [], "notices": [], "notice": None,
        "started_at": now_iso, "updated_at": now_iso,
    })

    def work() -> None:
        try:
            p = Pipeline(book_id)
            saved_level = str(store.load_task(book_id).get("speed_level", "") or "")
            if saved_level in Pipeline.SPEED_LEVELS:
                p.set_speed_level(saved_level)
            _speed_live[book_id] = {"recorder": p.speed, "started": started, "pipe": p}
            p.run_full(resume=req.resume, cancel=flag.is_set)
        except Exception as exc:
            task = store.load_task(book_id)
            task.update({"state": "failed", "message": str(exc)})
            store.save_task(book_id, task)
            store.save_json(store.p_report(book_id), {"ok": False, "error": str(exc)})
        finally:
            _speed_live.pop(book_id, None)
            with _lock:
                _running[book_id] = False
                _cancels.pop(book_id, None)

    threading.Thread(target=work, daemon=True, name=f"translate-{book_id}").start()
    if os.environ.get("ET_MOBILE") == "1":
        try:
            import android_server  # type: ignore[import-not-found]
            android_server.notify_translation_start(book_id)
        except Exception:
            pass
    return {"started": True, "book_id": book_id}


@app.post("/api/books/{book_id}/cancel")
def cancel_translate(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, f"项目不存在：{book_id}")
    with _lock:
        flag = _cancels.get(book_id)
        running = bool(_running.get(book_id))
        if not (flag and running):
            flag = _trial_cancels.get(book_id)
            running = bool(_trial_running.get(book_id))
        if flag and running:
            flag.set()
    aborted = False
    if flag and running:
        # Break the in-flight request so the worker unwinds now instead of
        # waiting for a slow model response (the old "暂停要等半分钟" path).
        entry = _speed_live.get(book_id) or {}
        pipe = entry.get("pipe") if isinstance(entry, dict) else None
        adapter = getattr(pipe, "adapter", None)
        if adapter is not None and hasattr(adapter, "abort"):
            try:
                adapter.abort()
                aborted = True
            except Exception:
                aborted = False
    return {"ok": True, "cancelling": bool(flag and running), "aborted": aborted,
            "note": ("已暂停：正在中断进行中的请求，已完成的译文会保留。" if aborted else
                     "正在暂停；当前请求结束后停止，已完成的译文会保留。") if flag and running
                    else "当前没有运行中的翻译任务。"}


def _hard_cancel_cleanup(book_id: str) -> None:
    """Wait for the worker to stop, then erase every translation product."""
    try:
        running = True
        for _ in range(360):
            with _lock:
                running = bool(_running.get(book_id) or _trial_running.get(book_id))
            if not running:
                break
            time.sleep(0.5)
        if running:
            # The worker ignored the abort for 3 minutes. Deleting now would
            # race with its writes (and products would reappear), so stop here.
            with _lock:
                _hard_cleanup[book_id] = "failed"
            task = store.load_task(book_id)
            task.update({"message": "彻底取消失败：翻译任务 3 分钟内没有停下，未删除任何译文。"
                                    "请等任务停止后再点「彻底取消」。"})
            store.save_task(book_id, task)
            return
        pipe = _pipe(book_id)
        pipe.clear_translation_products()
        try:
            images = store.load_images(book_id)
            image_changed = False
            for rec in images:
                if not isinstance(rec, dict):
                    continue
                if rec.get("translation") or rec.get("status") not in (None, "pending"):
                    rec["translation"] = ""
                    rec["status"] = "pending"
                    rec["model"] = ""
                    image_changed = True
            if image_changed:
                store.save_images(book_id, images)
        except Exception:
            pass
        # Exported derived books and generated reports are products too.
        shutil.rmtree(config.export_root() / book_id, ignore_errors=True)
        shutil.rmtree(store.project_dir(book_id) / "history", ignore_errors=True)
        try:
            store.p_report(book_id).unlink(missing_ok=True)
        except OSError:
            pass
        now = datetime.now().isoformat(timespec="seconds")
        store.save_task(book_id, {
            "state": "cancelled", "kind": "full", "done": 0, "total": 0,
            "message": "已彻底取消翻译，译文、导出文件与报告均已删除",
            "hard_cancelled": True, "updated_at": now, "finished_at": now,
        })
        with _lock:
            _hard_cleanup[book_id] = "done"
    except Exception as exc:
        with _lock:
            _hard_cleanup[book_id] = "failed"
        try:
            task = store.load_task(book_id)
            task.update({"state": "cancelled", "message": "彻底取消失败：" + str(exc)})
            store.save_task(book_id, task)
        except Exception:
            pass


@app.post("/api/books/{book_id}/cancel-all")
def cancel_all_translate(book_id: str) -> dict[str, Any]:
    """Stop the running task and delete all translations for this book."""
    _pipe(book_id)
    with _lock:
        flag = _cancels.get(book_id)
        running = bool(_running.get(book_id))
        if not (flag and running):
            flag = _trial_cancels.get(book_id)
            running = bool(_trial_running.get(book_id))
        paused = (not running and
                  store.load_task(book_id).get("state") == "cancelled")
        if not (flag and running) and not paused:
            raise HTTPException(409, "当前没有运行中的翻译任务")
        if flag and running:
            flag.set()
        _hard_cleanup[book_id] = "pending"
    threading.Thread(target=_hard_cancel_cleanup, args=(book_id,),
                     daemon=True, name=f"cancel-all-{book_id}").start()
    return {"ok": True, "cleaning": True,
            "note": "正在停止任务；完成后将删除本书全部译文、导出文件与报告。"}


@app.get("/api/books/{book_id}/cancel-all/status")
def cancel_all_status(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    with _lock:
        state = _hard_cleanup.get(book_id, "")
    return {"cleaning": state == "pending", "state": state,
            "task": store.load_task(book_id)}


@app.get("/api/books/{book_id}/trial/task")
def trial_task(book_id: str) -> dict[str, Any]:
    """Independent progress channel for a scoped trial (never task.json)."""
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, f"项目不存在：{book_id}")
    data = store.read_json(store.p_trial_task(book_id),
                           {"state": "idle", "kind": "trial", "done": 0,
                            "total": 0, "message": ""})
    try:
        total_chars, done_chars = _task_char_counts(book_id)
        data["characters"] = total_chars
        data["characters_done"] = done_chars
    except Exception:
        pass
    with _lock:
        data["trial_running"] = bool(_trial_running.get(book_id))
    return data


def _task_char_counts(book_id: str) -> tuple[int, int]:
    """Non-whitespace source characters, total and already translated."""
    with _lock:
        entry = _speed_live.get(book_id)
    pipe = entry.get("pipe") if isinstance(entry, dict) else None
    if pipe is not None:
        total = done = 0
        for unit in pipe.ms.all_units():
            chars = sum(store.text_char_count(slot.original) for slot in (unit.slots or []))
            total += chars
            if unit.translation is not None or unit.status == "blank":
                done += chars
        return total, done
    stamp = _book_stamp(book_id)
    with _lock:
        cached = _CHAR_COUNT_CACHE.get(book_id)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        hit = _PIPE_CACHE.get(book_id)
        ms = hit[1].ms if (hit is not None and hit[0] == stamp) else None
    if ms is not None:
        total = done = 0
        for unit in ms.all_units():
            chars = sum(store.text_char_count(slot.original) for slot in (unit.slots or []))
            total += chars
            if unit.translation is not None or unit.status == "blank":
                done += chars
        res = (total, done)
    else:
        data = store.read_json(store.p_manuscript(book_id), {})
        res = store.manuscript_char_counts(data)
    with _lock:
        _CHAR_COUNT_CACHE[book_id] = (stamp, res)
    return res


@app.get("/api/books/{book_id}/task")
def task(book_id: str) -> dict[str, Any]:
    data = store.load_task(book_id)
    try:
        total_chars, done_chars = _task_char_counts(book_id)
        data["characters"] = total_chars
        data["characters_done"] = done_chars
    except Exception:
        pass
    with _lock:
        data["running"] = bool(_running.get(book_id))
        data["trial_running"] = bool(_trial_running.get(book_id))
    return data


@app.post("/api/books/{book_id}/speed-level")
def set_speed_level(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Change the live run's quality/speed trade-off without restarting it."""
    level = str((payload or {}).get("level", "") or "").strip().lower()
    with _lock:
        entry = _speed_live.get(book_id)
    pipe = entry.get("pipe") if isinstance(entry, dict) else None
    if pipe is not None and _running.get(book_id):
        try:
            state = pipe.set_speed_level(level)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        task = store.load_task(book_id)
        task["speed_level"] = state["level"]
        task["speed_concurrency"] = state["concurrency"]
        store.save_task(book_id, task)
        return {"ok": True, **state}
    # A paused task has no live worker. Remember the chosen level so the next
    # 「继续翻译」 starts with it.
    task = store.load_task(book_id)
    if task.get("state") != "cancelled":
        raise HTTPException(409, "当前没有运行中的整书翻译")
    if level not in Pipeline.SPEED_LEVELS:
        raise HTTPException(400, "未知速度档位")
    task["speed_level"] = level
    store.save_task(book_id, task)
    label = Pipeline.SPEED_LEVELS[level]
    return {"ok": True, "level": level, "label": label, "concurrency": 1,
            "paused": True}

@app.get("/api/books/{book_id}/speed")
def speed_report(book_id: str) -> dict[str, Any]:
    """Why is translation slow? Saved report plus an in-flight live snapshot."""
    _pipe(book_id)  # validates the project
    saved = store.read_json(store.p_report(book_id), {}).get("speed_diagnostics") or {}
    live = None
    entry = _speed_live.get(book_id)
    if entry:
        try:
            rec = entry["recorder"]
            pipe = entry.get("pipe")
            cfg = pipe.speed_config() if pipe is not None else {}
            live = rec.diagnostics(time.monotonic() - entry["started"],
                                   config=cfg)
            live["live"] = True
        except Exception:
            live = None
    return {"ok": bool(saved or live), "live": bool(live),
            "saved": saved, "diagnostics": live or saved}


@app.get("/api/books/{book_id}/names")
def get_names(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    settings = store.load_settings(book_id)
    return {**names_mod.public(book_id),
            "settings": {
                "names_lookup": settings.names_lookup,
                "names_web_fallback": settings.names_web_fallback,
                "names_timeout": settings.names_timeout,
            }}


@app.post("/api/books/{book_id}/names")
def set_names(book_id: str, req: NameEditRequest) -> dict[str, Any]:
    _pipe(book_id)
    return names_mod.set_items(book_id, req.items, req.refresh)


@app.post("/api/books/{book_id}/names/scan")
def scan_names(book_id: str) -> dict[str, Any]:
    """Explicit scan of every chapter, without translating anything."""
    ms = _pipe(book_id).ms
    settings = store.load_settings(book_id)
    # Locked glossary / concordance entries are terms, not names to look up.
    known = {glossary.normalize(e.source).lower()
             for e in termbook.entries(settings, ms, book_id)}
    return names_mod.scan(book_id, ms, settings, known_terms=known,
                          timeout=float(settings.names_timeout or 4.0))


# ---------- images ----------

@app.get("/api/books/{book_id}/images")
def list_images(book_id: str, refresh: int = 0) -> dict[str, Any]:
    p = _pipe(book_id)
    if formats.supports_images(p.ms.source_format):
        records = (image_mod.scan_for_book(p.ms) if refresh else store.load_images(book_id))
        if not records and refresh == 0:
            records = image_mod.scan_for_book(p.ms)
    else:
        records = []
    return {"images": image_mod.public(book_id, records),
            "task": store.load_image_task(book_id),
            "status": connections.status(),
            "supported": formats.supports_images(p.ms.source_format)}


@app.get("/api/books/{book_id}/images/task")
def image_task(book_id: str) -> dict[str, Any]:
    return store.load_image_task(book_id)


@app.post("/api/books/{book_id}/images/select")
def select_images(book_id: str, req: ImageSelectionRequest) -> dict[str, Any]:
    _pipe(book_id)
    return image_mod.select(book_id, req.image_ids, req.select_all, req.select_pending)


@app.post("/api/books/{book_id}/images/translate")
def translate_images(book_id: str, req: ImageTranslateRequest) -> dict[str, Any]:
    p = _pipe(book_id)
    if not formats.supports_images(p.ms.source_format):
        raise HTTPException(400, f"{formats.info(p.ms.source_format)['label']} "
                                 "暂不支持图片内文字翻译；该功能适用于 EPUB、Word、HTML、纯文本与 Markdown")
    _require_live_model()
    records = store.load_images(book_id)
    targets = ([r for r in records if r["image_id"] in set(req.image_ids)] if req.image_ids
               else [r for r in records if r.get("selected")])
    if not targets:
        raise HTTPException(400, "请先勾选至少一张图片，或在卡片中选择要翻译的图")
    with _lock:
        if _image_running.get(book_id):
            raise HTTPException(409, "该书的图片翻译任务正在运行")
        _image_running[book_id] = True
        flag = threading.Event()
        _image_cancels[book_id] = flag

    def work() -> None:
        try:
            image_mod.translate_selected(book_id, req.image_ids, req.force,
                                         cancel=flag.is_set)
        except Exception as exc:
            t = store.load_image_task(book_id)
            t.update({"state": "failed", "message": str(exc)})
            store.save_image_task(book_id, t)
        finally:
            with _lock:
                _image_running[book_id] = False
                _image_cancels.pop(book_id, None)
            image_mod.clear_active(book_id)

    threading.Thread(target=work, daemon=True, name=f"images-{book_id}").start()
    return {"started": True, "count": len(targets), "book_id": book_id}


@app.post("/api/books/{book_id}/images/cancel")
def cancel_image_translate(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, f"项目不存在：{book_id}")
    with _lock:
        flag = _image_cancels.get(book_id)
        running = bool(_image_running.get(book_id))
        if flag and running:
            flag.set()
    aborted = image_mod.abort_active(book_id) if (flag and running) else False
    return {"ok": True, "cancelling": bool(flag and running), "aborted": aborted,
            "note": "正在取消图片翻译；已完成的译文会保留。" if flag and running
                    else "当前没有运行中的图片翻译任务。"}


@app.post("/api/books/{book_id}/images/{image_id}")
def edit_image(book_id: str, image_id: str, req: ImageEditRequest) -> dict[str, Any]:
    _pipe(book_id)
    result = image_mod.edit(book_id, image_id, req.original_text, req.translation, req.note)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "图片不存在"))
    return result


@app.get("/api/books/{book_id}/images/{image_id}/raw")
def raw_image(book_id: str, image_id: str) -> Response:
    if not formats.supports_images(_pipe(book_id).ms.source_format):
        raise HTTPException(404, "该格式没有内嵌图片资源")
    p = _pipe(book_id)
    records = store.load_images(book_id)
    record = next((r for r in records if r["image_id"] == image_id), None)
    if record is None:
        raise HTTPException(404, "图片不存在")
    try:
        data = image_mod.read_bytes(p.ms, record)
    except Exception as exc:
        raise HTTPException(404, f"无法读取原文件：{exc}") from exc
    if data is None:
        raise HTTPException(404, "原文件中找不到该图片资源")
    return Response(content=data, media_type=record.get("mime") or "application/octet-stream",
                    headers={"Cache-Control": "max-age=86400"})


@app.get("/api/dictionary")
def online_dictionary(q: str, mode: str = "definition") -> dict[str, Any]:
    try:
        return dictionary_mod.lookup(q, mode)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc) or "联网词典暂时不可用") from exc


# ---------- whole-book AI review ----------

@app.post("/api/books/{book_id}/ai-review")
def start_ai_review(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    try:
        return ai_review.start(book_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/books/{book_id}/ai-review")
def get_ai_review(book_id: str, include_resolved: bool = True) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    return ai_review.public(book_id, include_resolved=include_resolved)


@app.get("/api/books/{book_id}/ai-review/resolved")
def get_ai_review_resolved(book_id: str, offset: int = 0,
                           limit: int = 50) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    return ai_review.resolved_issues_page(book_id, offset, limit)


@app.post("/api/books/{book_id}/ai-review/pause")
def pause_ai_review(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    return ai_review.pause(book_id)


@app.post("/api/books/{book_id}/ai-review/cancel")
def cancel_ai_review(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    return ai_review.pause(book_id)


@app.post("/api/books/{book_id}/ai-review/resume")
def resume_ai_review(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    return ai_review.resume(book_id)


@app.post("/api/books/{book_id}/ai-review/terminate")
def terminate_ai_review(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    try:
        return ai_review.terminate(book_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/books/{book_id}/ai-review/unit")
def ai_review_unit(book_id: str, unit_id: str) -> dict[str, Any]:
    try:
        return ai_review.unit_text(book_id, unit_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/books/{book_id}/ai-review/snapshot")
def snapshot_ai_review(book_id: str) -> dict[str, Any]:
    try:
        return ai_review.snapshot_batch(book_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/books/{book_id}/ai-review/apply")
def apply_ai_review(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return ai_review.apply_issue(book_id,
                                     str(payload.get("issue_id") or ""),
                                     str(payload.get("text") or ""),
                                     str(payload.get("mode") or "manual"),
                                     bool(payload.get("snapshot", True)))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/books/{book_id}/ai-review/apply-batch")
def apply_ai_review_batch(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    try:
        items = payload.get("items")
        if not isinstance(items, list):
            raise ValueError("items 必须是数组")
        try:
            ms = _pipe(book_id).ms
        except FileNotFoundError as exc:
            raise HTTPException(404, "项目不存在") from exc
        return ai_review.apply_issue_batch(
            book_id, items,
            bool(payload.get("generate_missing", False)),
            bool(payload.get("snapshot", True)),
            ms=ms, fast_io=True,
            strict_safety=bool(payload.get("strict_safety", True)))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/books/{book_id}/ai-review/dismiss")
def dismiss_ai_review(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    issue_ids = payload.get("issue_ids")
    if not isinstance(issue_ids, list):
        raise HTTPException(400, "issue_ids 必须是数组")
    try:
        return ai_review.dismiss_issues(book_id, [str(x) for x in issue_ids])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/books/{book_id}/ai-review/groups")
def grouped_ai_review(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    try:
        return ai_review.grouped_issues(book_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/books/{book_id}/ai-review/pending")
def queue_ai_review_pending(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return ai_review.queue_pending_issue(
            book_id,
            str(payload.get("issue_id") or ""),
            str(payload.get("text") or ""),
            str(payload.get("mode") or "adopt"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/books/{book_id}/ai-review/pending/{issue_id}")
def unqueue_ai_review_pending(book_id: str, issue_id: str) -> dict[str, Any]:
    try:
        return ai_review.unqueue_pending_issue(book_id, issue_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/books/{book_id}/ai-review/pending/clear")
def clear_ai_review_pending(book_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        body = payload or {}
        issue_ids = body.get("issue_ids")
        if issue_ids is not None and not isinstance(issue_ids, list):
            raise ValueError("issue_ids 必须是数组")
        return ai_review.clear_pending_issues(book_id, issue_ids)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---------- feedback / export / re-import ----------

@app.post("/api/books/{book_id}/feedback")
def feedback(book_id: str, req: FeedbackRequest) -> dict[str, Any]:
    try:
        return _pipe(book_id).create_revision(req)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/books/{book_id}/revision/{revision_id}/accept")
def accept_revision(book_id: str, revision_id: str, req: ApplyRevisionRequest) -> dict[str, Any]:
    return _pipe(book_id).accept_revision(revision_id, req.accept)


@app.get("/api/books/{book_id}/revisions")
def revisions(book_id: str) -> list[dict[str, Any]]:
    items = store.read_json(store.p_revisions(book_id), [])
    return [{k: v for k, v in r.items() if k != "proposals"} for r in items]


@app.post("/api/books/{book_id}/chinese-variant")
def convert_chinese_variant(book_id: str, req: ChineseVariantRequest) -> dict[str, Any]:
    """Convert existing translations between Simplified and Traditional Chinese."""
    variant = chinese.normalize(req.variant)
    task = store.load_task(book_id)
    if isinstance(task, dict) and task.get("state") == "running":
        raise HTTPException(409, "项目正在翻译，请先暂停后再转换用字")
    pipe = _pipe(book_id)
    changed = chinese.convert_units(pipe.ms, variant)
    if changed or variant != str(getattr(pipe.settings, "chinese_variant", "none")):
        store.save_manuscript(pipe.ms)
    try:
        pipe.settings.chinese_variant = variant
        store.save_settings(book_id, pipe.settings)
    except Exception:
        pass
    return {"ok": True, "variant": variant,
            "label": chinese.MODES[variant]["label"], "changed": changed}


_EXPORT_JOBS_LOCK = threading.Lock()
_EXPORT_JOBS: dict[str, dict[str, Any]] = {}


def _export_job_snapshot(book_id: str) -> dict[str, Any]:
    with _EXPORT_JOBS_LOCK:
        job = _EXPORT_JOBS.get(book_id)
        if job is None:
            return {"state": "idle", "stage": "", "message": "", "percent": 0,
                    "result": None, "error": None}
        return dict(job)


@app.post("/api/books/{book_id}/export-async")
def export_async(book_id: str, req: ExportRequest) -> dict[str, Any]:
    _pipe(book_id)  # validates the project before starting a thread
    _require_idle_for_export(book_id)
    with _EXPORT_JOBS_LOCK:
        current = _EXPORT_JOBS.get(book_id)
        if current is not None and current.get("state") == "running":
            return {"ok": True, **dict(current)}
        _EXPORT_JOBS[book_id] = {
            "state": "running", "stage": "building",
            "message": "正在生成电子书文件…", "percent": 10,
            "result": None, "error": None,
        }

    def progress_cb(stage: str, label: str, percent: int) -> None:
        with _EXPORT_JOBS_LOCK:
            job = _EXPORT_JOBS.get(book_id)
            if job is None or job.get("state") != "running":
                return
            job["stage"] = stage
            job["message"] = label
            job["percent"] = int(percent)

    def work() -> None:
        try:
            result = _pipe(book_id).export(
                req.filename, req.include_image_appendix,
                req.target_format, req.translator_info,
                progress_cb=progress_cb)
            with _EXPORT_JOBS_LOCK:
                job = _EXPORT_JOBS.get(book_id) or {}
                job.update({"state": "done", "stage": "done",
                            "message": "导出完成", "percent": 100,
                            "result": result, "error": None})
                _EXPORT_JOBS[book_id] = job
        except calibre.CalibreError as exc:
            with _EXPORT_JOBS_LOCK:
                job = _EXPORT_JOBS.get(book_id) or {}
                job.update({"state": "error", "stage": "error",
                            "message": str(exc), "error": str(exc),
                            "result": None})
                _EXPORT_JOBS[book_id] = job
        except Exception as exc:  # noqa: BLE001 - surface any failure to the UI
            with _EXPORT_JOBS_LOCK:
                job = _EXPORT_JOBS.get(book_id) or {}
                job.update({"state": "error", "stage": "error",
                            "message": str(exc), "error": str(exc),
                            "result": None})
                _EXPORT_JOBS[book_id] = job

    threading.Thread(target=work, daemon=True,
                     name=f"export-{book_id}").start()
    return {"ok": True, "state": "running", "stage": "building",
            "message": "正在生成电子书文件…", "percent": 10}


@app.get("/api/books/{book_id}/export-status")
def export_status(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise HTTPException(404, "项目不存在")
    return _export_job_snapshot(book_id)


@app.post("/api/books/{book_id}/export")
def export(book_id: str, req: ExportRequest) -> dict[str, Any]:
    _require_idle_for_export(book_id)
    try:
        return _pipe(book_id).export(req.filename, req.include_image_appendix,
                                     req.target_format, req.translator_info)
    except calibre.CalibreError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/quit")
def quit_app() -> dict[str, Any]:
    """Stop the local server; the launcher then exits with it."""
    def _exit_soon() -> None:
        time.sleep(0.25)
        os._exit(0)
    threading.Thread(target=_exit_soon, daemon=True).start()
    return {"ok": True}


@app.get("/api/export-location")
def get_export_location() -> dict[str, Any]:
    path = config.export_root()
    return {"path": str(path), "default": str(config.EXPORTS_DIR)}


@app.post("/api/export-location")
def set_export_location(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        path = config.save_export_root(str((payload or {}).get("path", "") or ""))
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "path": str(path)}


@app.post("/api/export-location/browse")
def browse_export_location() -> dict[str, Any]:
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        picked = filedialog.askdirectory(initialdir=str(config.export_root()),
                                         mustexist=False, title="选择默认导出位置")
        root.destroy()
        return {"path": picked or ""}
    except Exception as exc:
        raise HTTPException(400, f"无法打开文件夹选择器：{exc}") from exc


@app.post("/api/export-location/open")
def open_export_location() -> dict[str, Any]:
    path = config.export_root()
    try:
        system_open.open_folder(path)
    except OSError as exc:
        raise HTTPException(400, f"无法打开文件夹：{exc}") from exc
    return {"ok": True, "path": str(path)}


@app.get("/api/books/{book_id}/download")
def download(book_id: str) -> FileResponse:
    """Primary same-format export only; Calibre derivatives have their own link."""
    ms = _pipe(book_id).ms
    report = store.read_json(store.p_report(book_id), {})
    primary = Path(str(report.get("download_path") or report.get("export_path", "") or ""))
    if not primary.is_file():
        folder = config.export_root() / book_id
        suffixes = {s.lower() for s in formats.supported_suffixes()}
        derived = {Path(str(x.get("path", ""))).resolve()
                   for x in _derived_items(book_id)}
        files = sorted((p for p in folder.glob("*") if p.is_file()
                        and p.suffix.lower() in suffixes
                        and p.resolve() not in derived),
                       key=lambda p: p.stat().st_mtime, reverse=True) if folder.exists() else []
        if not files:
            raise HTTPException(404, "尚未导出文件")
        primary = files[0]
    fmt = formats.detect(primary) or ms.source_format
    return FileResponse(primary,
                        media_type=formats.info(fmt)["media_type"],
                        filename=primary.name)


@app.get("/api/books/{book_id}/report")
def report(book_id: str) -> dict[str, Any]:
    """Return a report that is never stale relative to the current project.

    The check is stamp-based, so polling this endpoint is cheap; a changed
    manuscript / termbook / facts / image file triggers a local-only recheck
    (no model call, no retranslation).
    """
    _pipe(book_id)
    return report_mod.refresh(book_id)


@app.post("/api/books/{book_id}/report/refresh")
def refresh_report(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    return {"ok": True, "report": report_mod.refresh(book_id, force=True)}

@app.post("/api/reimport")
def reimport(req: ImportRequest) -> dict[str, Any]:
    path = Path(req.path).expanduser()
    if not path.exists():
        raise HTTPException(400, f"文件不存在：{path}")
    if not formats.detect(path):
        raise HTTPException(400, f"不支持 {path.suffix or '(无扩展名)'}；"
                                 f"目前支持：{_supported_hint()}")
    try:
        info = formats.read_exported_units(path)
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(400, f"文件无法解析：{exc}") from exc
    book_id = info.get("book_id", "") or req.book_id
    if not book_id or not store.p_manuscript(book_id).exists():
        raise HTTPException(400, "未找到对应项目：请先打开这本书，或确认该文件确实由本程序导出")
    if not info.get("units"):
        raise HTTPException(400, "没有读到可对应的译文单元，请确认选择的是导出后的文件")
    return _pipe(book_id).sync_external(path)


@app.post("/api/books/{book_id}/rollback")
def rollback(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    try:
        return {"ok": True, "restored": store.rollback(book_id)}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/books/{book_id}/history")
def history(book_id: str) -> dict[str, Any]:
    return {"items": store.list_history(book_id)}


# ---------- outline, factual doubts and params ----------
# These are working data for the revision view. They are never written into the
# exported EPUB or into report attachments.

@app.get("/api/books/{book_id}/outline")
def get_outline(book_id: str) -> dict[str, Any]:
    ms = _pipe(book_id).ms
    data = outline.load(book_id)
    return {
        "outline": data,
        "params": outline.params(store.load_settings(book_id)),
        "versions": store.read_json(store.p_outline_history(book_id), []),
        "facts": facts.public(book_id),
        "documents": [{"doc_id": d.doc_id, "title": d.title} for d in ms.documents
                      if d.doc_id != "@opf"],
    }


@app.post("/api/books/{book_id}/outline")
def edit_outline(book_id: str, req: OutlineEditRequest) -> dict[str, Any]:
    _pipe(book_id)
    return outline.edit(book_id, req.dict())


@app.post("/api/books/{book_id}/outline/opinion")
def outline_opinion(book_id: str, req: TextRequest) -> dict[str, Any]:
    return outline.opinion(book_id, req.text, req.chapter_id, _pipe(book_id).adapter)


@app.post("/api/books/{book_id}/outline/apply")
def apply_outline_patches(book_id: str, req: PatchesRequest) -> dict[str, Any]:
    _pipe(book_id)
    return outline.apply_patches(book_id, req.patches)


@app.post("/api/books/{book_id}/outline/rebuild")
def rebuild_outline(book_id: str) -> dict[str, Any]:
    p = _pipe(book_id)
    info = p.prepare(force=True)
    return {"ok": True, **info, "outline": outline.load(book_id)}


@app.get("/api/books/{book_id}/facts")
def get_facts(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    return facts.public(book_id)


@app.post("/api/books/{book_id}/facts")
def decide_fact(book_id: str, req: FactDecisionRequest) -> dict[str, Any]:
    _pipe(book_id)
    try:
        return facts.decide(book_id, req.fact_id, req.status, req.note_text)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/books/{book_id}/facts/scan")
def scan_facts(book_id: str) -> dict[str, Any]:
    p = _pipe(book_id)
    return facts.programmatic(p.ms, book_id, int(outline.load(book_id).get("version", 0)))


@app.get("/api/books/{book_id}/params")
def get_params(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    return {"params": outline.params(store.load_settings(book_id))}


@app.post("/api/books/{book_id}/params")
def set_params(book_id: str, req: ParamsRequest) -> dict[str, Any]:
    s = store.load_settings(book_id)
    s.points_per_chapter = max(3, min(8, req.points_per_chapter))
    s.key_sentence_ratio = min(0.30, max(0.01, req.key_sentence_ratio))
    s.recall_sensitivity = req.recall_sensitivity
    store.save_settings(book_id, s)
    data = outline.load(book_id)
    if data.get("version"):
        data["params"] = outline.params(s)
        data["key_units"] = outline.key_units(_pipe(book_id).ms, data, s)
        store.save_outline(book_id, data)
    return {"ok": True, "params": outline.params(s),
            "note": "参数只影响后续翻译与主动返修，已译单元不自动重译。"}


# ---------- stage 2: term concordance ----------
# Generated at first translation; human renderings are propagated back into
# already translated units. The appendix decision is stored with the table.

@app.get("/api/books/{book_id}/termbook")
def get_termbook(book_id: str) -> dict[str, Any]:
    p = _pipe(book_id)
    return {
        "termbook": termbook.public(book_id),
        "coverage": glossary.term_coverage(
            p.ms, termbook.entries(p.settings, p.ms, book_id)),
        "supports_appendix": formats.supports_termbook_appendix(p.ms.source_format),
        "format_label": formats.info(p.ms.source_format)["label"],
    }


@app.post("/api/books/{book_id}/termbook")
def edit_termbook(book_id: str, req: TermbookEditRequest) -> dict[str, Any]:
    p = _pipe(book_id)
    result = termbook.set_items(book_id, p.ms, req.dict())
    result["termbook"] = termbook.public(book_id)
    return result


@app.get("/api/books/{book_id}/termbook/export")
def export_termbook_csv(book_id: str) -> Response:
    from urllib.parse import quote

    p = _pipe(book_id)
    name = quote(f"{(p.ms.title or 'book')[:40]}-terms.csv")
    body = termbook.export_csv(book_id).encode("utf-8-sig")
    return Response(content=body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})


@app.post("/api/books/{book_id}/termbook/import")
def import_termbook_csv(book_id: str, req: TextRequest) -> dict[str, Any]:
    p = _pipe(book_id)
    try:
        result = termbook.import_csv(book_id, p.ms, req.text)
    except Exception as exc:
        raise HTTPException(400, f"CSV 解析失败：{exc}") from exc
    result["termbook"] = termbook.public(book_id)
    return result


@app.post("/api/books/{book_id}/termbook/appendix")
def decide_termbook_appendix(book_id: str, req: TermbookDecisionRequest) -> dict[str, Any]:
    _pipe(book_id)
    try:
        result = termbook.set_appendix(book_id, req.decision)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    result["termbook"] = termbook.public(book_id)
    return result


@app.post("/api/books/{book_id}/termbook/generate")
def generate_termbook(book_id: str) -> dict[str, Any]:
    return {"ok": True, **_pipe(book_id).ensure_termbook(),
            "termbook": termbook.public(book_id)}


@app.post("/api/books/{book_id}/termbook/revert")
def revert_termbook_item(book_id: str, req: TermIdRequest) -> dict[str, Any]:
    p = _pipe(book_id)
    try:
        result = termbook.revert_term(book_id, p.ms, req.term_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    result["termbook"] = termbook.public(book_id)
    return result


@app.post("/api/books/{book_id}/units/retranslate")
def retranslate_units(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Clear selected translations so the next resume retranslates them."""
    pipe = _pipe(book_id)
    return pipe.mark_units_pending([str(x) for x in (payload.get("unit_ids") or [])])


@app.post("/api/books/{book_id}/termbook/retranslate")
def retranslate_termbook_misses(book_id: str, req: RetranslateRequest) -> dict[str, Any]:
    p = _pipe(book_id)
    result = termbook.mark_retranslate(book_id, p.ms, req.unit_ids)
    result["termbook"] = termbook.public(book_id)
    return result


# ---------- 译后疑点 → 待补词条 ----------

@app.get("/api/books/{book_id}/termbook/doubts")
def get_doubts(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    return {"candidates": lexicon.public(book_id)}


@app.post("/api/books/{book_id}/termbook/doubts/scan")
def scan_doubts(book_id: str, req: DoubtScanRequest) -> dict[str, Any]:
    """Book termbook → word-only dictionary query → low-confidence candidates."""
    p = _pipe(book_id)
    if req.use_model:
        _require_live_model()   # dictionary step needs a real model; mock is allowed
    current = report_mod.refresh(book_id)
    return lexicon.scan(book_id, current, adapter=p.adapter,
                        use_model=bool(req.use_model))


@app.post("/api/books/{book_id}/termbook/doubts")
def decide_doubts(book_id: str, req: DoubtDecisionRequest) -> dict[str, Any]:
    p = _pipe(book_id)
    result = termbook.decide_doubts(book_id, p.ms, req.items)
    result["termbook"] = termbook.public(book_id)
    result["candidates"] = lexicon.public(book_id)
    return result


# ---------- translation templates, requirement history, reference books ----------
# All three are prompt-only working data: none of them is written into an
# exported container, a Markdown preview or a report attachment.

@app.get("/api/templates")
def list_templates() -> dict[str, Any]:
    return templates.public()


@app.post("/api/templates/reorder")
def reorder_templates(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return templates.reorder_templates([str(x) for x in (payload.get("ids") or [])])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/templates")
def save_template(req: TemplateSaveRequest) -> dict[str, Any]:
    try:
        return templates.save_template(req.dict())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/templates/merge")
def merge_templates(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return templates.merge_templates(str(payload.get("source_id", "")),
                                         str(payload.get("target_id", "")))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/templates/{template_id}/undo")
def undo_template(template_id: str) -> dict[str, Any]:
    try:
        return templates.undo_template(template_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/templates/{template_id}")
def delete_template(template_id: str) -> dict[str, Any]:
    try:
        return templates.delete_template(template_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/books/{book_id}/template")
def get_book_template(book_id: str) -> dict[str, Any]:
    ms = _pipe(book_id).ms
    state = templates.active_for_book(book_id)
    ctx = references.style_context(state["reference_ids"])
    return {
        "binding": state["binding"], "template": state["template"],
        "template_text": templates.prompt_text(state["template"]),
        "references": [r["id"] for r in references.public()["items"]],
        "style": {"methods": ctx["methods"], "sample_count": len(ctx["samples"]),
                  "names": ctx["names"]},
        "book_title": ms.title,
    }


@app.post("/api/books/{book_id}/template")
def bind_book_template(book_id: str, req: TemplateBindRequest) -> dict[str, Any]:
    p = _pipe(book_id)
    try:
        result = templates.bind(book_id, req.template_id,
                                req.reference_ids or None, req.apply_fields)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if req.apply_fields and result.get("template"):
        settings = store.load_settings(book_id)
        templates.apply_fields(settings, result["template"]["fields"])
        store.save_settings(book_id, settings)
        result["settings"] = settings.dict()
    result["template_text"] = templates.prompt_text(result.get("template"))
    return {"ok": True, **result, "book_title": p.ms.title}


@app.get("/api/books/{book_id}/template-draft")
def get_template_draft(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    state = templates.active_for_book(book_id)
    return {"draft": state.get("draft") or {"fields": {}, "updated_at": ""},
            "effective_text": templates.prompt_text(state.get("effective")),
            "bound": state.get("template")}


@app.post("/api/books/{book_id}/template-draft")
def set_template_draft(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    _pipe(book_id)
    return templates.save_draft(book_id, payload if isinstance(payload, dict) else {})


@app.delete("/api/books/{book_id}/template-draft")
def delete_template_draft(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    return templates.clear_draft(book_id)


@app.post("/api/books/{book_id}/template-draft/pin")
def pin_template_draft(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    _pipe(book_id)
    try:
        return templates.pin_draft(book_id,
                                   name=str(payload.get("name", "") or ""),
                                   kind=str(payload.get("kind", "custom") or "custom"),
                                   parent=str(payload.get("parent", "") or ""),
                                   bind_book=bool(payload.get("bind", True)))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/requirements")
def save_requirement(req: RequirementSaveRequest) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    if req.book_id and store.p_settings(req.book_id).exists():
        settings = store.load_settings(req.book_id).dict()
    return templates.record_requirement(req.text, req.book_id, req.title, settings)


@app.delete("/api/requirements/{req_id}")
def delete_requirement(req_id: str) -> dict[str, Any]:
    return templates.delete_requirement(req_id)


@app.post("/api/requirements/{req_id}/template")
def promote_requirement(req_id: str, req: RequirementTemplateRequest) -> dict[str, Any]:
    try:
        return templates.template_from_requirement(req_id, req.name, req.kind, req.parent)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/references")
def list_references() -> dict[str, Any]:
    return references.public()


@app.post("/api/references/upload")
def upload_reference(file: UploadFile = File(...),
                           source_lang: str = Form(""),
                           target_lang: str = Form("")) -> dict[str, Any]:
    content = file.file.read()
    try:
        return references.upload(file.filename or "", content,
                                 target_lang=target_lang or config.TARGET_LANGUAGE)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/references/{ref_id}/learn")
def learn_reference(ref_id: str, req: ReferenceLearnRequest) -> dict[str, Any]:
    adapter = None
    if req.book_id and store.p_manuscript(req.book_id).exists():
        adapter = _pipe(req.book_id).adapter
    elif not connections.is_mock():
        adapter = get_adapter()
    try:
        return references.learn(ref_id, adapter, req.use_model)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/references/{ref_id}")
def update_reference(ref_id: str, req: ReferenceUpdateRequest) -> dict[str, Any]:
    payload = {k: v for k, v in req.dict().items() if v is not None}
    try:
        return references.update(ref_id, payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/references/{ref_id}")
def delete_reference(ref_id: str) -> dict[str, Any]:
    try:
        return references.delete(ref_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---------- web book: an index page plus its linked chapters ----------

@app.post("/api/web-book/discover")
def web_book_discover(req: WebDiscoverRequest) -> dict[str, Any]:
    """List the chapter pages linked from a book's index page (no import yet)."""
    adapter = get_adapter() if req.use_model else None
    try:
        return web_book.discover(req.url.strip(), use_model=req.use_model,
                                 adapter=adapter)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/web-book/import")
def web_book_import(req: WebImportRequest) -> dict[str, Any]:
    """Fetch the selected pages, build an EPUB and import it as a project."""
    adapter = get_adapter() if req.use_model else None
    try:
        return web_book.import_web_book(req.url.strip(), items=req.items or None,
                                        title=req.title, author=req.author,
                                        use_model=req.use_model and not req.items,
                                        adapter=adapter,
                                        import_project=req.import_project)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/web-book/books")
def web_book_books() -> dict[str, Any]:
    """EPUBs generated by the web import (ready to export or download)."""
    return web_book.list_books()


@app.post("/api/web-book/export")
def web_book_export(req: WebExportRequest) -> dict[str, Any]:
    """Copy a generated web-book EPUB to the exact path the user typed."""
    try:
        return web_book.export_epub(req.source, req.target, req.overwrite)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/web-book/reveal")
def web_book_reveal(req: WebRevealRequest) -> dict[str, Any]:
    """Open the folder that holds a saved or generated EPUB."""
    try:
        return web_book.reveal(req.path)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/web-book/download")
def web_book_download(source: str = "") -> FileResponse:
    try:
        path = web_book._web_source(source)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return FileResponse(path, media_type="application/epub+zip", filename=path.name)


# ---------- standalone template studio (模板编辑器 view) ----------
#
# Building a template must be possible without opening a book for translation.
# The studio pairs a Chinese edition with the original, keeps the learned
# details as editable text, and reports edition differences separately so an
# omission or an added preface never becomes a "method".

def _studio_tmp(name: str) -> Path:
    folder = config.DATA_DIR / "studio_tmp"
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in Path(name or "upload").name if c.isalnum() or c in "-_ .")
    return folder / (datetime.now().strftime("%H%M%S%f") + "-" + (safe[-60:] or "upload"))


@app.get("/api/template-studio")
def studio_list() -> dict[str, Any]:
    return studio.list_sessions()


@app.post("/api/template-studio/analyze")
def studio_analyze(reference: UploadFile = File(...),
                         original: UploadFile | None = File(None),
                         name: str = Form(""), book_id: str = Form(""),
                         use_model: bool = Form(True),
                         level: str = Form("standard"),
                         source_lang: str = Form(""),
                         target_lang: str = Form("")) -> dict[str, Any]:
    ref_bytes = reference.file.read()
    try:
        up = references.upload(reference.filename or "reference.epub", ref_bytes,
                               require_samples=False,
                               target_lang=target_lang or config.TARGET_LANGUAGE)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc
    rec = next((r for r in references.load()["items"] if r.get("id") == up["id"]), {})
    ref_path = Path(str(rec.get("path", "")))
    tmp_original: Path | None = None
    try:
        if original is not None and (original.filename or ""):
            tmp_original = _studio_tmp(original.filename or "original.epub")
            tmp_original.write_bytes(original.file.read())
        adapter = get_adapter() if use_model else None
        session = studio.analyze(ref_path, tmp_original, book_id=book_id,
                                 adapter=adapter, name=name,
                                 reference_id=up["id"], level=level)
        return {"ok": True, "session": session}
    except ValueError as exc:
        references.delete(up["id"])
        raise HTTPException(400, str(exc)) from exc
    finally:
        if tmp_original is not None:
            tmp_original.unlink(missing_ok=True)


@app.post("/api/template-studio/analyze-batch")
def studio_analyze_batch(references: list[UploadFile] = File(...),
                               originals: list[UploadFile] | None = File(None),
                               original_map: str = Form(""),
                               name: str = Form(""),
                               use_model: bool = Form(True),
                               level: str = Form("standard"),
                               source_lang: str = Form(""),
                               target_lang: str = Form("")) -> dict[str, Any]:
    """Several (original, Chinese edition) pairs -> one category-level template."""
    tmp_files: list[Path] = []
    try:
        refs: list[Path] = []
        for upload in references:
            path = _studio_tmp(upload.filename or "reference.epub")
            path.write_bytes(upload.file.read())
            tmp_files.append(path)
            refs.append(path)
        origs: list[Path] = []
        for upload in (originals or []):
            path = _studio_tmp(upload.filename or "original.epub")
            path.write_bytes(upload.file.read())
            tmp_files.append(path)
            origs.append(path)
        mapping: list[int] = []
        for piece in (original_map or "").split(","):
            piece = piece.strip()
            if piece:
                try:
                    mapping.append(int(piece))
                except ValueError:
                    mapping.append(-1)
        items: list[dict[str, Any]] = []
        for index, ref in enumerate(refs):
            slot = mapping[index] if index < len(mapping) else -1
            items.append({"reference_path": ref,
                          "original_path": origs[slot] if 0 <= slot < len(origs) else None,
                          "name": ""})
        adapter = get_adapter() if use_model else None
        session = studio.analyze_many(items, adapter=adapter, name=name, level=level,
                                      source_lang=source_lang, target_lang=target_lang)
        return {"ok": True, "session": session}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        for path in tmp_files:
            path.unlink(missing_ok=True)


@app.post("/api/template-studio/analyze-groups")
def studio_analyze_groups(references: list[UploadFile] = File(...),
                                originals: list[UploadFile] | None = File(None),
                                groups: str = Form(""),
                                name: str = Form(""),
                                book_id: str = Form(""),
                                target_template_id: str = Form(""),
                                use_model: bool = Form(True),
                                level: str = Form("standard")) -> dict[str, Any]:
    """Many-to-many editions: several Chinese volumes <> several originals.

    ``groups`` is a JSON list of ``{"references": [index...], "originals":
    [index...]}``. An empty list means one group using every uploaded file.
    """
    tmp_files: list[Path] = []
    try:
        refs: list[Path] = []
        for upload in references:
            path = _studio_tmp(upload.filename or "reference.epub")
            path.write_bytes(upload.file.read())
            tmp_files.append(path)
            refs.append(path)
        origs: list[Path] = []
        for upload in (originals or []):
            path = _studio_tmp(upload.filename or "original.epub")
            path.write_bytes(upload.file.read())
            tmp_files.append(path)
            origs.append(path)
        try:
            raw_groups = json.loads(groups) if str(groups or "").strip() else []
        except ValueError as exc:
            raise HTTPException(400, "分组参数不是合法 JSON") from exc
        if not isinstance(raw_groups, list) or not raw_groups:
            raw_groups = [{"references": list(range(len(refs))),
                           "originals": list(range(len(origs)))}]
        parsed: list[dict[str, Any]] = []
        for index, group in enumerate(raw_groups):
            if not isinstance(group, dict):
                raise HTTPException(400, f"第 {index + 1} 组格式不正确")
            try:
                ri = [int(x) for x in (group.get("references") or [])]
                oi = [int(x) for x in (group.get("originals") or [])]
            except (TypeError, ValueError) as exc:
                raise HTTPException(400, f"第 {index + 1} 组文件编号不正确") from exc
            if not ri:
                raise HTTPException(400, f"第 {index + 1} 组需要至少一本中译本")

            if any(not (0 <= x < len(refs)) for x in ri) or any(
                    not (0 <= x < len(origs)) for x in oi):
                raise HTTPException(400, f"第 {index + 1} 组引用了不存在的文件")
            parsed.append({"name": str(group.get("name") or f"合集 {index + 1}"),
                           "references": [refs[x] for x in ri],
                           "originals": [origs[x] for x in oi]})
        adapter = get_adapter() if use_model else None
        session = studio.analyze_groups(parsed, adapter=adapter, name=name,
                                        book_id=book_id, level=level)
        merged = ""
        if target_template_id:
            studio.merge_into_template(session["id"], target_template_id)
            merged = target_template_id
        return {"ok": True, "session": session, "merged_template_id": merged}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        for path in tmp_files:
            path.unlink(missing_ok=True)


@app.get("/api/template-studio/queue")
def template_queue() -> dict[str, Any]:
    studio_queue.ensure_worker()
    items = studio_queue.list_jobs()
    return {"items": items, "total": len(items)}


@app.post("/api/template-studio/queue")
def enqueue_template(references: list[UploadFile] = File(...),
                           originals: list[UploadFile] | None = File(None),
                           groups: str = Form(""),
                           name: str = Form(""),
                           book_id: str = Form(""),
                           target_template_id: str = Form(""),
                           autostart: bool = Form(True),
                           use_model: bool = Form(True),
                           learn_level: str = Form("standard"),
                           instruction: str = Form(""),
                           reference_template_id: str = Form("")) -> dict[str, Any]:
    tmp_files: list[Path] = []
    try:
        refs: list[Path] = []
        for upload in references:
            path = _studio_tmp(upload.filename or "reference.epub")
            path.write_bytes(upload.file.read())
            tmp_files.append(path)
            refs.append(path)
        origs: list[Path] = []
        for upload in (originals or []):
            path = _studio_tmp(upload.filename or "original.epub")
            path.write_bytes(upload.file.read())
            tmp_files.append(path)
            origs.append(path)
        try:
            raw_groups = json.loads(groups) if str(groups or "").strip() else []
        except ValueError as exc:
            raise HTTPException(400, "分组参数不是合法 JSON") from exc
        if not isinstance(raw_groups, list) or not raw_groups:
            raw_groups = [{"references": list(range(len(refs))),
                           "originals": list(range(len(origs)))}]
        parsed: list[dict[str, Any]] = []
        for index, group in enumerate(raw_groups):
            if not isinstance(group, dict):
                raise HTTPException(400, f"第 {index + 1} 组格式不正确")
            try:
                ri = [int(x) for x in (group.get("references") or [])]
                oi = [int(x) for x in (group.get("originals") or [])]
            except (TypeError, ValueError) as exc:
                raise HTTPException(400, f"第 {index + 1} 组文件编号不正确") from exc
            if not ri:
                raise HTTPException(400, f"第 {index + 1} 组需要至少一本中译本")

            if any(not (0 <= x < len(refs)) for x in ri) or any(
                    not (0 <= x < len(origs)) for x in oi):
                raise HTTPException(400, f"第 {index + 1} 组引用了不存在的文件")
            parsed.append({"name": str(group.get("name") or f"合集 {index + 1}"),
                           "references": ri, "originals": oi})
        job = studio_queue.create_job(refs, origs, parsed, name=name,
                                       book_id=book_id, use_model=use_model,
                                       target_template_id=target_template_id,
                                       autostart=autostart,
                                       learn_level=learn_level,
                                       instruction=instruction,
                                       reference_template_id=reference_template_id)
        return {"ok": True, "job": job, "queue": studio_queue.list_jobs()}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        for path in tmp_files:
            path.unlink(missing_ok=True)


@app.delete("/api/template-studio/queue/{job_id}")
def cancel_template_queue(job_id: str) -> dict[str, Any]:
    try:
        job = studio_queue.cancel_job(job_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "job": job, "queue": studio_queue.list_jobs()}


@app.delete("/api/template-studio/queue/{job_id}/record")
def delete_template_queue_record(job_id: str) -> dict[str, Any]:
    try:
        job = studio_queue.delete_job(job_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "job": job, "queue": studio_queue.list_jobs()}


@app.post("/api/template-studio/queue/start")
def start_template_queue(instruction: str = Form(""),
                         reference_template_id: str = Form("")) -> dict[str, Any]:
    return studio_queue.start_queue(instruction=instruction,
                                    reference_template_id=reference_template_id)


@app.post("/api/template-studio/queue/{job_id}/retry")
def retry_template_queue(job_id: str) -> dict[str, Any]:
    try:
        job = studio_queue.retry_job(job_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "job": job, "queue": studio_queue.list_jobs()}


@app.get("/api/template-studio/{sid}")
def studio_get(sid: str) -> dict[str, Any]:
    try:
        return studio.public(studio.load(sid))
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/template-studio/{sid}/merge-preview")
def preview_merge(sid: str, template_id: str = "") -> dict[str, Any]:
    if not template_id:
        raise HTTPException(400, "请选择要合并到的模板")
    try:
        return studio.merge_preview(sid, template_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/template-studio/{sid}/merge")
def merge_studio_session(sid: str, payload: dict[str, Any]) -> dict[str, Any]:
    template_id = str(payload.get("template_id") or "").strip()
    if not template_id:
        raise HTTPException(400, "请选择要合并到的模板")
    try:
        result = studio.merge_into_template(sid, template_id)
        studio_queue.mark_merged(sid, template_id)
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/template-studio/{sid}")
def studio_update(sid: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"ok": True, "session": studio.update(sid, payload)}
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/template-studio/{sid}/local-review")
def studio_local_review(sid: str) -> dict[str, Any]:
    try:
        return studio.review_session_local(sid)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/template-studio/{sid}/save")
def studio_save(sid: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return studio.to_template(sid,
                                  name=str(payload.get("name", "") or ""),
                                  kind=str(payload.get("kind", "custom") or "custom"),
                                  parent=str(payload.get("parent", "") or ""),
                                  reference_id=str(payload.get("reference_id", "") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/template-studio/{sid}")
def studio_delete(sid: str) -> dict[str, Any]:
    try:
        return studio.delete_session(sid)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


# ---------- parallel translation memory: align an existing Chinese edition ----------
#
# A human translation of this same book is the strongest wording evidence the
# workbench can get. The human uploads it, previews the alignment, confirms the
# pairs they trust, and only then do those pairs reach the prompt -- one pair
# per unit, never exported, never used for another unit.

def _reference_record(ref_id: str) -> dict[str, Any]:
    for rec in references.load()["items"]:
        if isinstance(rec, dict) and rec.get("id") == ref_id:
            return rec
    raise HTTPException(400, "参考译本不存在")


def _align_payload(book_id: str, ref_id: str, scope: str, limit: int) -> dict[str, Any]:
    ms = store.load_manuscript(book_id)
    rec = _reference_record(ref_id)
    path = Path(str(rec.get("path", "")))
    if not path.is_file():
        raise HTTPException(400, "参考译本文件已丢失，请重新上传")
    paras = parallel.extract_paragraphs(path, str(rec.get("format", "")))
    if not paras:
        raise HTTPException(400, "没有从该文件提取到中文正文段落")
    terms = parallel.term_dictionary(book_id, ms)
    result = parallel.align(ms, paras, scope=scope,
                            limit=max(10, min(400, int(limit))), terms=terms)
    known = termbook.entries(store.load_settings(book_id), ms, book_id)
    fields = parallel.build_fields(result["pairs"], rec.get("method") or {}, known)
    pairs = result["pairs"]
    return {
        "ok": True, "reference_id": ref_id,
        "reference_name": rec.get("name", ""),
        "stats": result["stats"],
        "pairs": pairs[:60], "pairs_total": len(pairs),
        "fields": fields,
        "guard": ("配对只在本书内作为该段原文的只读参考进入提示词；确认后才生效，"
                  "永不写入导出物，也绝不会用于其他段落。"),
    }


@app.post("/api/books/{book_id}/parallel/align")
def parallel_align_upload(book_id: str, file: UploadFile = File(...),
                                scope: str = "untranslated", limit: int = 400) -> dict[str, Any]:
    """Upload a Chinese edition of this book and preview the alignment."""
    store.load_manuscript(book_id)
    content = file.file.read()
    try:
        up = references.upload(file.filename or "", content, require_samples=False)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return _align_payload(book_id, up["id"], scope, limit)


@app.post("/api/books/{book_id}/parallel/align-existing")
def parallel_align_existing(book_id: str, req: ParallelAlignRequest) -> dict[str, Any]:
    store.load_manuscript(book_id)
    return _align_payload(book_id, req.reference_id, req.scope, req.limit)


@app.post("/api/books/{book_id}/parallel/confirm")
def parallel_confirm(book_id: str, req: ParallelConfirmRequest) -> dict[str, Any]:
    ms = store.load_manuscript(book_id)
    rec = _reference_record(req.reference_id)
    pairs = [p for p in (req.pairs or []) if isinstance(p, dict) and p.get("unit_id")]
    if not pairs:
        raise HTTPException(400, "没有选中任何配对段落")
    known = termbook.entries(store.load_settings(book_id), ms, book_id)
    fields = parallel.build_fields(pairs, rec.get("method") or {}, known)
    stats = {"pairs": len(pairs),
             "high": sum(1 for p in pairs if p.get("confidence") == "high"),
             "medium": sum(1 for p in pairs if p.get("confidence") == "medium"),
             "low": sum(1 for p in pairs if p.get("confidence") == "low"),
             "units": sum(1 for u in ms.all_units() if u.translation is None),
             "confirmed": True}
    saved = parallel.save_alignment(req.reference_id, book_id, pairs, stats)
    out: dict[str, Any] = {"ok": True, **saved}
    if req.create_template:
        name = (req.name or "").strip() or f"{rec.get('name', '中译本')}·配对模板"
        tpl = templates.save_template({
            "name": name, "kind": req.kind, "parent": req.parent,
            "notes": (f"由中译本「{rec.get('name', '')}」与本书逐段配对生成"
                      f"（{len(pairs)} 段；高置信 {stats['high']} 段）。"),
            "fields": fields, "reference_ids": [req.reference_id], "enabled": True,
        })
        out["template"] = tpl["template"]
        out["template_id"] = tpl["id"]
        if req.bind:
            bound = templates.bind(book_id, tpl["id"], [req.reference_id], False)
            out["binding"] = bound.get("binding")
    return out


@app.get("/api/books/{book_id}/parallel")
def parallel_state(book_id: str) -> dict[str, Any]:
    store.load_manuscript(book_id)
    return parallel.public(book_id)


@app.delete("/api/books/{book_id}/parallel/{ref_id}")
def parallel_clear(book_id: str, ref_id: str) -> dict[str, Any]:
    store.load_manuscript(book_id)
    try:
        return parallel.clear(book_id, ref_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---------- stage 3: source language, text-PDF gate, Calibre ----------

@app.get("/api/calibre")
def calibre_get() -> dict[str, Any]:
    return calibre.public_config()


@app.post("/api/calibre")
def calibre_set(req: CalibreConfigRequest) -> dict[str, Any]:
    return calibre.save_config(req.path, req.last_target)


@app.delete("/api/calibre")
def calibre_clear() -> dict[str, Any]:
    return calibre.clear_config()


@app.get("/api/books/{book_id}/pdf-quality")
def pdf_quality_get(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    s = store.load_settings(book_id)
    return {"quality": store.read_json(store.p_pdf_quality(book_id), {}),
            "settings": {"pdf_quality_block": s.pdf_quality_block,
                         "pdf_gibberish_threshold": s.pdf_gibberish_threshold,
                         "pdf_repair_breaks": s.pdf_repair_breaks}}


@app.post("/api/books/{book_id}/pdf-quality")
def pdf_quality_set(book_id: str, req: PdfQualityRequest) -> dict[str, Any]:
    """Explicit human override of the gate. The original report is kept intact."""
    _pipe(book_id)
    s = store.load_settings(book_id)
    if req.block is not None:
        s.pdf_quality_block = bool(req.block)
    if req.gibberish_threshold is not None:
        s.pdf_gibberish_threshold = min(1.0, max(0.01, float(req.gibberish_threshold)))
    if req.repair_breaks is not None:
        s.pdf_repair_breaks = bool(req.repair_breaks)
    store.save_settings(book_id, s)
    quality = store.read_json(store.p_pdf_quality(book_id), {})
    if isinstance(quality, dict) and quality.get("gibberish"):
        g = quality["gibberish"]
        ratio = float(g.get("gibberish_ratio", 0) or 0)
        g["threshold"] = s.pdf_gibberish_threshold
        if int(quality.get("characters", 0) or 0) < 120:
            blocked = True
            reason = "这个 PDF 几乎没有可提取的文字层，可能是扫描件；已停止翻译。"
        elif ratio >= s.pdf_gibberish_threshold:
            blocked = True
            reason = (f"检测到大量疑似 OCR／识别错误造成的无意义词句"
                      f"（可疑比例 {ratio:.0%}，阈值 {s.pdf_gibberish_threshold:.0%}）；已停止翻译。")
        else:
            blocked = False
            reason = ""
        quality["blocked"] = blocked
        quality["reason"] = reason
        quality["message"] = (reason if blocked else
                              "文字层质量检查通过；已识别并修复疑似错误换行，"
                              "标题／表格／列表等合法换行保持不变。")
        store.save_json(store.p_pdf_quality(book_id), quality)
    return {"ok": True, "quality": quality,
            "settings": {"pdf_quality_block": s.pdf_quality_block,
                         "pdf_gibberish_threshold": s.pdf_gibberish_threshold,
                         "pdf_repair_breaks": s.pdf_repair_breaks},
            "note": ("关闭阻断后，疑似 OCR 错误的原文仍会被送去翻译，结果可能不可靠。"
                     if not s.pdf_quality_block else "质量阻断已开启。")}


def _primary_export(book_id: str) -> Path:
    """The authoritative export, preferring a copy inside THIS data directory.

    A project folder can be copied or restored from another machine, so the
    stored export_path may be an absolute path that no longer belongs to this
    workbench. The same file name inside our own exports folder wins, which
    also keeps Calibre's derived file next to the primary export.
    """
    report = store.read_json(store.p_report(book_id), {})
    derived = store.read_json(store.p_derived(book_id), {})
    for raw in (report.get("export_path"), derived.get("primary")):
        path = Path(str(raw or ""))
        if not path.is_file():
            continue
        local = config.EXPORTS_DIR / book_id / path.name
        return local if local.is_file() else path
    raise HTTPException(404, "请先导出主文件，再转换为其它格式")


def _derived_items(book_id: str) -> list[dict[str, Any]]:
    data = store.read_json(store.p_derived(book_id), {})
    items = [x for x in (data.get("items") or []) if isinstance(x, dict)]
    out = []
    for it in items:
        p = Path(str(it.get("path", "")))
        if not p.is_file():
            continue
        out.append({**it, "size": p.stat().st_size})
    return out


def _save_derived(book_id: str, primary: Path, items: list[dict[str, Any]]) -> None:
    store.save_json(store.p_derived(book_id), {
        "at": datetime_now(), "primary": str(primary), "items": items,
    })


def datetime_now() -> str:
    from datetime import datetime
    return datetime.now().isoformat(timespec="seconds")


@app.get("/api/books/{book_id}/derived")
def derived_list(book_id: str) -> dict[str, Any]:
    _pipe(book_id)
    return {"items": _derived_items(book_id), "calibre": calibre.probe()}


@app.post("/api/books/{book_id}/calibre/convert")
def calibre_convert(book_id: str, req: CalibreConvertRequest) -> dict[str, Any]:
    _pipe(book_id)
    state = calibre.probe()
    if not state["installed"]:
        raise HTTPException(400, state["message"])
    primary = _primary_export(book_id)
    suffix = calibre.target_suffix(req.target)
    stem = Path(req.filename).stem if req.filename else Path(primary).stem
    safe = "".join(c for c in stem[:60] if c.isalnum() or c in "-_ .\u4e00-\u9fff")
    dest = primary.parent / f"{safe}_{req.target}{suffix}"
    try:
        item = calibre.convert(primary, req.target, dest)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    items = [x for x in _derived_items(book_id)
             if str(x.get("path", "")) != str(dest)]
    items.append(item)
    _save_derived(book_id, primary, items)
    return {"ok": True, "item": item, "items": items}


@app.post("/api/books/{book_id}/calibre/open")
def calibre_open(book_id: str, req: CalibreOpenRequest) -> dict[str, Any]:
    _pipe(book_id)
    target = _primary_export(book_id)
    if req.filename:
        name = Path(req.filename).name
        match = next((Path(str(x.get("path", ""))) for x in _derived_items(book_id)
                      if Path(str(x.get("path", ""))).name == name), None)
        if match is None or not match.is_file():
            raise HTTPException(404, "找不到该派生文件，请先转换或刷新列表")
        target = match
    try:
        return calibre.open_in_viewer(target)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/books/{book_id}/derived/download")
def derived_download(book_id: str, filename: str = "") -> FileResponse:
    _pipe(book_id)
    name = Path(filename or "").name
    match = next((Path(str(x.get("path", ""))) for x in _derived_items(book_id)
                  if Path(str(x.get("path", ""))).name == name), None)
    if match is None or not match.is_file():
        raise HTTPException(404, "派生文件不存在")
    return FileResponse(match, filename=match.name)


# ---------- PDF OCR (pdf2epub CLI bridge) ----------

@app.get("/api/pdf-ocr/status")
def pdf_ocr_status(refresh: bool = False) -> dict[str, Any]:
    if refresh:
        pdf_ocr.doctor(force=True)
    return pdf_ocr.status()


@app.get("/api/pdf-ocr/jobs")
def pdf_ocr_jobs() -> dict[str, Any]:
    return {"items": pdf_ocr.list_jobs()}


@app.post("/api/pdf-ocr/estimate")
def pdf_ocr_estimate(req: PdfOcrEstimateRequest) -> dict[str, Any]:
    try:
        return pdf_ocr.estimate(
            req.path,
            page_range=req.page_range,
            prefer_text_layer=req.prefer_text_layer,
            two_up=req.two_up,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/pdf-ocr/start")
def pdf_ocr_start(req: PdfOcrStartRequest) -> dict[str, Any]:
    try:
        return pdf_ocr.start_job(
            req.path,
            title=req.title,
            mode=req.mode,
            ocr_model=req.ocr_model,
            dpi=req.dpi,
            image_profile=req.image_profile,
            detect_spread=req.detect_spread,
            use_mineru=req.use_mineru,
            preserve_pdf_layout=req.preserve_pdf_layout,
            ai_correct=req.ai_correct,
            ai_notes=req.ai_notes,
            auto_import=req.auto_import,
            page_range=req.page_range,
            max_side=req.max_side,
            prefer_text_layer=req.prefer_text_layer,
            two_up=req.two_up,
            concurrency=req.concurrency,
            import_fn=import_book,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/pdf-ocr/jobs/{job_id}")
def pdf_ocr_job(job_id: str) -> dict[str, Any]:
    try:
        return pdf_ocr.get_job(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/pdf-ocr/jobs/{job_id}/cancel")
def pdf_ocr_cancel(job_id: str) -> dict[str, Any]:
    try:
        return pdf_ocr.cancel_job(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/pdf-ocr/jobs/{job_id}/resume")
def pdf_ocr_resume(job_id: str) -> dict[str, Any]:
    try:
        return pdf_ocr.resume_job(job_id, import_fn=import_book)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/pdf-ocr/jobs/{job_id}/import")
def pdf_ocr_import(job_id: str) -> dict[str, Any]:
    try:
        job = pdf_ocr.get_job(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    epub = Path(str(job.get("epub_path") or ""))
    if not epub.is_file():
        raise HTTPException(400, "尚未生成 EPUB 文件")
    ms, rep = import_book(epub)
    job["book_id"] = ms.book_id
    pdf_ocr._save_job(job)
    return {"ok": True, "book_id": ms.book_id, "report": rep}


@app.post("/api/pdf-ocr/jobs/{job_id}/open")
def pdf_ocr_open(job_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        job = pdf_ocr.get_job(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    epub = Path(str(job.get("epub_path") or ""))
    if not epub.is_file():
        raise HTTPException(404, "EPUB 文件不存在")
    mode = str((payload or {}).get("mode", "folder") or "folder").strip()
    try:
        if mode == "file":
            if sys.platform == "win32":
                os.startfile(str(epub))
            else:
                system_open.open_folder(epub, select=True)
        else:
            system_open.open_folder(epub, select=True)
        return {"ok": True, "opened": True, "path": str(epub), "folder": str(epub.parent)}
    except OSError as exc:
        return {
            "ok": False, "opened": False, "path": str(epub), "folder": str(epub.parent),
            "error": f"当前运行环境不允许直接打开（{exc}）",
        }


@app.get("/api/pdf-ocr/jobs/{job_id}/download")
def pdf_ocr_download(job_id: str) -> FileResponse:
    try:
        job = pdf_ocr.get_job(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    epub = Path(str(job.get("epub_path") or ""))
    if not epub.is_file():
        raise HTTPException(404, "EPUB 文件不存在")
    return FileResponse(epub, filename=epub.name, media_type="application/epub+zip")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
