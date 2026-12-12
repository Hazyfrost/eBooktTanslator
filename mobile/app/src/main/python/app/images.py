"""Image inventory, selective image-text translation and manual correction.

Scope: the original image binary is NEVER modified. A vision model reads the
text printed inside selected images and returns a Chinese translation; that
text is shown in the UI, written into the image's alt description and appended
to the exported book as a separate ''图片文字译文'' document. Keeping it in a
separate document means no existing translation unit shifts position, so note
links, markers and re-import matching stay stable.

All five native containers (EPUB / DOCX / HTML / TXT / Markdown) are supported:
the source of the image bytes differs, but the inventory record is identical.
"""
from __future__ import annotations

import posixpath
import re
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote

from . import connections, epub_io, formats, languages, llm, speed, store, usage
from .llm import LLMCancelled, LLMQuotaError
from .glossary import entries as glossary_entries, format_for_prompt
from .manuscript import Manuscript
from .schemas import TranslationSettings

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".avif", ".tif", ".tiff"}
MIME_BY_EXT = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".bmp": "image/bmp", ".svg": "image/svg+xml",
    ".avif": "image/avif", ".tif": "image/tiff", ".tiff": "image/tiff",
}
VISION_MIMES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"

IMAGE_SYSTEM = """你正在为一本英文学术／专业著作处理插图。图片中可能有图表标签、坐标轴名称、图例或说明文字。
只输出 JSON 对象，不要输出 JSON 以外的内容。

【任务】
1. 识别图片内出现的英文（或其他拉丁字母）文字，按阅读顺序逐行抄录到 original_text；不要猜测看不清的字，看不清的用 [?] 标记。
2. 把上述文字译为简体中文，写入 translation；直译优先，术语、数字、单位、编号、引用标记必须原样保留，不得增删原文没有的内容，不得把图表内容改写成解释性说明。
3. 若图片内没有可译文字（纯照片、纯线条图），has_text 设为 false，original_text 与 translation 均为空字符串。
4. 有把握的学科术语优先采用用户术语表中的锁定译法；不确定的词不要臆造译名，可在 note 中说明。

【输出格式】严格 JSON：{"has_text": true/false, "original_text": "...", "translation": "...", "note": "..."}"""


def image_system(lang: str = "en", target_lang: str = "zh-Hans") -> str:
    """Vision prompt follows the book's source language (en / fr / de)."""
    p = languages.profile(lang)
    tp = languages.target_profile(target_lang)
    return (f"你正在为一本{p['label']}学术／专业著作处理插图。图片中可能有图表标签、坐标轴名称、图例或说明文字。\n"
            "只输出 JSON 对象，不要输出 JSON 以外的内容。\n\n【任务】\n"
            f"1. 识别图片内出现的{p['label']}（或其他拉丁字母）文字，按阅读顺序逐行抄录到 original_text；"
            "不要猜测看不清的字，看不清的用 [?] 标记；变音符号、复合词与名词大写须照原样保留。\n"
            f"2. 把上述文字译为{tp['name_zh']}（{tp['native_name']} / {tp['bcp47']}），写入 translation；直译优先，术语、数字、单位、编号、引用标记必须原样保留，"
            "不得增删原文没有的内容，不得把图表内容改写成解释性说明。\n"
            "3. 若图片内没有可译文字（纯照片、纯线条图），has_text 设为 false，original_text 与 translation 均为空字符串。\n"
            "4. 有把握的学科术语优先采用用户术语表中的锁定译法；不确定的词不要臆造译名，可在 note 中说明。\n\n"
            '【输出格式】严格 JSON：{"has_text": true/false, "original_text": "...", '
            '"translation": "...", "note": "..."}')


def _mime(path: str) -> str:
    return MIME_BY_EXT.get(posixpath.splitext(path)[1].lower(), "application/octet-stream")


def _caption(el: Any) -> str:
    for anc in [*el.iterancestors(), el]:
        name = epub_io.local(anc)
        if name in {"figure", "div", "section"}:
            for child in anc.iter():
                if epub_io.local(child) in {"figcaption", "caption"}:
                    text = "".join(child.itertext()).strip()
                    if text:
                        return text[:400]
    return ""


def _image_refs(root: Any) -> list[tuple[Any, str]]:
    out: list[tuple[Any, str]] = []
    for el in root.iter():
        name = epub_io.local(el)
        if name == "img":
            src = epub_io.attr(el, "src")
        elif name == "image":
            src = epub_io.attr(el, XLINK_HREF) or epub_io.attr(el, "href")
        else:
            continue
        if src:
            out.append((el, src))
    return out


def scan(ms: Manuscript, source_epub: Path) -> list[dict[str, Any]]:
    """Return a stable, ordered inventory of every image in the source EPUB."""
    entries = epub_io.read_entries(Path(source_epub))
    found: dict[str, dict[str, Any]] = {}
    order = 0

    def record(path: str, doc: Any, caption: str, alt: str, src: str) -> None:
        nonlocal order
        if path not in entries or posixpath.splitext(path)[1].lower() not in IMAGE_EXTS:
            return
        existing = found.get(path)
        if existing:
            existing["occurrences"] += 1
            if doc is not None and doc.doc_id not in existing["doc_ids"]:
                existing["doc_ids"].append(doc.doc_id)
            if caption and not existing["caption"]:
                existing["caption"] = caption
            if alt and not existing["alt"]:
                existing["alt"] = alt
            return
        order += 1
        found[path] = {
            "image_id": f"img-{order:04d}",
            "path": path,
            "filename": posixpath.basename(path),
            "src": src,
            "mime": _mime(path),
            "size": len(entries[path]),
            "doc_ids": [doc.doc_id] if doc is not None else [],
            "doc_paths": [doc.path] if doc is not None else [],
            "caption": caption,
            "alt": alt,
            "occurrences": 1,
        }

    for doc in sorted(ms.documents, key=lambda d: (d.spine_order, d.doc_id)):
        if doc.doc_id == "@opf" or doc.path not in entries:
            continue
        try:
            root, _ = epub_io.parse_xml(entries[doc.path])
        except Exception:
            continue
        for el, src in _image_refs(root):
            clean = src.split("#")[0].split("?")[0]
            try:
                clean = unquote(clean)
            except Exception:
                pass
            if not clean or clean.startswith(("data:", "http://", "https://")):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(doc.path), clean))
            record(target, doc, _caption(el), epub_io.attr(el, "alt"), src)

    # Cover images and other manifest-only resources still deserve a card.
    for path in sorted(entries):
        if posixpath.splitext(path)[1].lower() in IMAGE_EXTS and path not in found:
            record(path, None, "", "", posixpath.basename(path))

    records = list(found.values())
    for r in records:
        r["selected"] = False
        r["status"] = "pending"
        r["original_text"] = ""
        r["translation"] = ""
        r["note"] = ""
        r["model"] = ""
        r["manual"] = False
        r["updated_at"] = ""
    return records


IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.I)
MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+[^\)]*)?\)")
FIGCAP_RE = re.compile(r"<figcaption\b[^>]*>([\s\S]*?)</figcaption>", re.I)
ATTR_RE = re.compile(r"\b(src|alt|descr|title)\s*=\s*([\"'])(.*?)\2", re.I)


def read_source(ms: Manuscript) -> dict[str, bytes]:
    """Every image binary in the original container, keyed by stable path."""
    src = Path(ms.source_epub or "")
    if not src.exists():
        return {}
    fmt = formats.detect(src) or ms.source_format
    if fmt == "epub":
        return epub_io.read_entries(src)
    if fmt == "docx":
        with zipfile.ZipFile(src) as zin:
            return {n: zin.read(n) for n in zin.namelist()
                    if posixpath.splitext(n)[1].lower() in IMAGE_EXTS}
    out: dict[str, bytes] = {}
    base = src.parent
    try:
        from .formats.common import decode_bytes
        text, _enc, _bom = decode_bytes(src.read_bytes())
    except OSError:
        return out
    refs: list[str] = []
    if fmt == "html":
        refs += [a.group(3) for a in ATTR_RE.finditer(text)
                 if a.group(1).lower() == "src"]
    for m in MD_IMG_RE.finditer(text):
        refs.append(m.group(2).strip("<>"))
    for m in IMG_TAG_RE.finditer(text):
        sm = ATTR_RE.search(m.group(0))
        if sm and sm.group(1).lower() == "src":
            refs.append(sm.group(3))
    for raw in refs:
        clean = raw.split("#")[0].split("?")[0]
        if not clean or clean.lower().startswith(("data:", "http://", "https://")):
            continue
        try:
            clean = unquote(clean)
        except Exception:
            pass
        try:
            target = (base / clean).resolve()
            if not target.is_file():
                continue
            key = target.relative_to(base.resolve()).as_posix()
            out[key] = target.read_bytes()
        except (OSError, ValueError):
            continue
    return out


def read_bytes(ms: Manuscript, record: dict[str, Any]) -> bytes | None:
    return read_source(ms).get(str(record.get("path", "")))


def _new_records(found: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    records = list(found.values())
    for i, r in enumerate(records, 1):
        r["image_id"] = f"img-{i:04d}"
    for r in records:
        r.update({"selected": False, "status": "pending", "original_text": "",
                  "translation": "", "note": "", "model": "", "manual": False,
                  "updated_at": ""})
    return records


def scan_docx(ms: Manuscript, entries: dict[str, bytes]) -> list[dict[str, Any]]:
    """Resolve DrawingML r:embed relationships to word/media/* binaries."""
    from lxml import etree
    found: dict[str, dict[str, Any]] = {}
    rels: dict[str, str] = {}
    for name, data in entries.items():
        if not name.endswith(".rels"):
            continue
        try:
            root = etree.fromstring(data)
        except Exception:
            continue
        for el in root:
            rid = el.get("Id", "")
            target = el.get("Target", "")
            if rid and target:
                rels.setdefault(rid, target)
    for part in sorted(n for n in entries if n.endswith(".xml")):
        try:
            root = etree.fromstring(entries[part])
        except Exception:
            continue
        for el in root.iter():
            if epub_io.local(el) != "blip":
                continue
            rid = next((v for k, v in el.attrib.items() if k.endswith("}embed") or k == "embed"), "")
            target = rels.get(rid, "")
            if not target or target.startswith(("http://", "https://")):
                continue
            path = posixpath.normpath(posixpath.join(posixpath.dirname(part), target))
            if path not in entries:
                continue
            alt = ""
            for anc in el.iterancestors():
                docpr = (anc if epub_io.local(anc) == "docPr" else
                         next((d for d in anc.iter() if epub_io.local(d) == "docPr"), None))
                if docpr is not None:
                    alt = docpr.get("descr", "") or docpr.get("title", "") or ""
                    break
            rec = found.setdefault(path, {
                "path": path, "filename": posixpath.basename(path), "mime": _mime(path),
                "size": len(entries[path]), "doc_ids": [ms.documents[0].doc_id if ms.documents else "d000"],
                "doc_paths": [part], "caption": "", "alt": alt, "occurrences": 0})
            rec["occurrences"] += 1
    return _new_records(found)


def scan_text_refs(ms: Manuscript, entries: dict[str, bytes]) -> list[dict[str, Any]]:
    src = Path(ms.source_epub)
    try:
        from .formats.common import decode_bytes
        text, _enc, _bom = decode_bytes(src.read_bytes())
    except OSError:
        return []
    captions = [re.sub(r"<[^>]+>", "", c).strip()[:400] for c in FIGCAP_RE.findall(text)]
    refs: list[tuple[str, str]] = []
    for m in MD_IMG_RE.finditer(text):
        refs.append((m.group(1).strip(), m.group(2).strip("<>")))
    for m in IMG_TAG_RE.finditer(text):
        attrs = {a.group(1).lower(): a.group(3) for a in ATTR_RE.finditer(m.group(0))}
        if attrs.get("src"):
            refs.append((attrs.get("alt", ""), attrs["src"]))
    found: dict[str, dict[str, Any]] = {}
    for alt, raw in refs:
        clean = raw.split("#")[0].split("?")[0]
        try:
            clean = unquote(clean)
        except Exception:
            pass
        if not clean or clean.lower().startswith(("data:", "http://", "https://")):
            continue
        try:
            key = (src.parent / clean).resolve().relative_to(src.parent.resolve()).as_posix()
        except (OSError, ValueError):
            continue
        if key not in entries:
            continue
        rec = found.setdefault(key, {
            "path": key, "filename": posixpath.basename(key), "mime": _mime(key),
            "size": len(entries[key]), "doc_ids": [ms.documents[0].doc_id if ms.documents else "d000"],
            "doc_paths": [src.name], "caption": captions[0] if captions else "",
            "alt": alt, "occurrences": 0})
        rec["occurrences"] += 1
    return _new_records(found)


def scan_generic(ms: Manuscript) -> list[dict[str, Any]]:
    fmt = formats.detect(ms.source_epub) or ms.source_format
    if fmt == "docx":
        with zipfile.ZipFile(ms.source_epub) as zin:
            entries = {n: zin.read(n) for n in zin.namelist()}
        return scan_docx(ms, entries)
    entries = read_source(ms)
    if fmt in ("html", "txt", "md"):
        return scan_text_refs(ms, entries)
    return []


def scan_for_book(ms: Manuscript, source_epub: Path | None = None) -> list[dict[str, Any]]:
    """Refresh inventory without losing user selections / translations."""
    src = Path(source_epub or ms.source_epub)
    fmt = formats.detect(src) or ms.source_format
    if not src.exists():
        fresh: list[dict[str, Any]] = []
    elif fmt == "epub":
        fresh = scan(ms, src)
    else:
        fresh = scan_generic(ms)
    old = {r.get("path"): r for r in store.load_images(ms.book_id)}
    keep = ("selected", "status", "original_text", "translation", "note", "model", "manual", "updated_at")
    for r in fresh:
        prev = old.get(r["path"])
        if prev:
            r["image_id"] = prev.get("image_id", r["image_id"])
            for k in keep:
                r[k] = prev.get(k, r[k])
    store.save_images(ms.book_id, fresh)
    return fresh


def load(book_id: str) -> list[dict[str, Any]]:
    return store.load_images(book_id)


def public(book_id: str, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**{k: v for k, v in r.items() if k != "src"},
             "preview_url": f"/api/books/{book_id}/images/{r['image_id']}/raw"} for r in records]


def select(book_id: str, image_ids: list[str], select_all: bool = False,
           select_pending: bool = False) -> dict[str, Any]:
    records = load(book_id)
    wanted = set(image_ids)
    for r in records:
        if select_all:
            r["selected"] = True
        elif select_pending:
            r["selected"] = r.get("status") != "translated"
        else:
            r["selected"] = r["image_id"] in wanted
    store.save_images(book_id, records)
    return {"total": len(records), "selected": sum(1 for r in records if r["selected"])}


def edit(book_id: str, image_id: str, original_text: str, translation: str, note: str) -> dict[str, Any]:
    records = load(book_id)
    for r in records:
        if r["image_id"] == image_id:
            r["original_text"] = original_text
            r["translation"] = translation
            if note:
                r["note"] = note
            r["status"] = "translated" if translation.strip() else "pending"
            r["manual"] = True
            r["updated_at"] = datetime.now().isoformat(timespec="seconds")
            store.save_images(book_id, records)
            return {"ok": True, "image": r}
    return {"ok": False, "error": "图片不存在"}


def _prompt(record: dict[str, Any], settings: TranslationSettings, glossary_text: str,
            target_lang: str = "zh-Hans") -> str:
    tp = languages.target_profile(target_lang)
    context = "\n".join(x for x in [
        f"图片文件：{record['filename']}",
        f"图注（正文文字，供理解用，不需要再翻译）：{record.get('caption') or '（无）'}",
        f"图片 alt 描述：{record.get('alt') or '（无）'}",
    ] if x)
    return "\n\n".join([
        f"【术语表（用户锁定项优先）】\n{glossary_text or '（无锁定术语）'}",
        f"【用户本次附加要求】{settings.custom_instructions or '（无）'}",
        f"<IMAGE_CONTEXT>\n{context}\n</IMAGE_CONTEXT>",
        f"请识别上附图片中的文字，并按系统规则译为{tp['name_zh']}（{tp['native_name']} / {tp['bcp47']}）后输出 JSON。",
    ])


_ACTIVE_ADAPTERS: dict[str, Any] = {}


def abort_active(book_id: str) -> bool:
    """Break the image-translation request that is currently in flight."""
    adapter = _ACTIVE_ADAPTERS.get(book_id)
    callback = getattr(adapter, "abort", None)
    if not callable(callback):
        return False
    try:
        callback()
        return True
    except Exception:
        return False


def clear_active(book_id: str) -> None:
    _ACTIVE_ADAPTERS.pop(book_id, None)


def translate_selected(book_id: str, image_ids: list[str] | None = None, force: bool = False,
                       progress: Callable[[dict[str, Any]], None] | None = None,
                       cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
    """A separate, later pass. Only selected / explicitly requested images are sent."""
    started = time.monotonic()
    records = load(book_id)
    settings = store.load_settings(book_id)
    wanted = set(image_ids or [])
    targets = [r for r in records if (r["image_id"] in wanted if wanted else r.get("selected"))]
    if not targets:
        raise ValueError("请先勾选至少一张图片，或在图片卡片中选择要翻译的图")
    items = glossary_entries(settings, store.load_manuscript(book_id))
    adapter = llm.get_adapter(settings.model, settings.vision_model,
                              source_language=settings.source_language)
    _ACTIVE_ADAPTERS[book_id] = adapter
    conn = connections.effective()
    ms = store.load_manuscript(book_id)
    entries = read_source(ms)

    baseline = dict(ms.usage)
    recorder = speed.Recorder()
    task: dict[str, Any] = {"state": "running", "done": 0, "total": len(targets),
                            "failures": [], "skipped": 0, "message": "准备中",
                            "notices": [], "notice": None,
                            "started_at": datetime.now().isoformat(timespec="seconds")}
    store.save_image_task(book_id, task)

    def notice(note: dict[str, Any]) -> None:
        entry = {**note, "at": datetime.now().isoformat(timespec="seconds")}
        task["notices"] = (task.get("notices") or [])[-7:] + [entry]
        task["notice"] = entry
        task["message"] = str(note.get("message", task.get("message", "")))
        task["updated_at"] = entry["at"]
        store.save_image_task(book_id, task)

    def tick(**kw: Any) -> None:
        task.update(kw)
        task["updated_at"] = datetime.now().isoformat(timespec="seconds")
        u = ms.usage
        din = u.get("tokens_in", 0) - baseline.get("tokens_in", 0)
        dout = u.get("tokens_out", 0) - baseline.get("tokens_out", 0)
        elapsed = time.monotonic() - started
        done = task.get("done", 0)
        remaining = max(0, len(targets) - done)
        eta = (elapsed / done) * remaining if done else None
        task["usage"] = {
            "tokens_in": din, "tokens_out": dout, "tokens_total": din + dout,
            "cost_usd": round(llm.cost_of(din, dout), 6),
            "elapsed_sec": round(elapsed, 1),
            "elapsed_text": f"约 {int(elapsed)} 秒" if elapsed < 60 else f"约 {int(elapsed) // 60} 分 {int(elapsed) % 60} 秒",
            "eta_sec": round(eta, 1) if eta is not None else None,
        }
        task["speed"] = recorder.diagnostics(elapsed, din, dout, {"concurrency": 1})
        store.save_image_task(book_id, task)
        if progress:
            progress(task)

    adapter.notice = notice
    adapter.cancel = cancel
    glossary_text = format_for_prompt(items)
    terminal: tuple[str, str] | None = None
    for i, r in enumerate(targets):
        if cancel and cancel():
            terminal = ("cancelled", "已取消图片翻译；已完成的图片译文已保存")
            break
        if r.get("status") == "translated" and not force and not r.get("manual"):
            task["skipped"] += 1
            tick(message=f"跳过已翻译：{r['filename']}")
            continue
        if r["mime"] not in VISION_MIMES:
            r["status"] = "unsupported"
            r["note"] = ("此格式不支持模型识图（" + r["mime"] + "），仅可在界面预览；"
                         "如需翻译请先把图片转为 PNG/JPEG，或手工填写译文。")
            r["updated_at"] = datetime.now().isoformat(timespec="seconds")
            task["failures"].append({"image_id": r["image_id"], "error": r["note"]})
            store.save_images(book_id, records)
            tick(message=f"格式不支持：{r['filename']}")
            continue
        data = entries.get(r["path"])
        if not data:
            r["status"] = "failed"
            r["note"] = "原文件中找不到该图片资源（文件可能已移动或删除）。"
            task["failures"].append({"image_id": r["image_id"], "error": r["note"]})
            store.save_images(book_id, records)
            tick(message=f"文件缺失：{r['filename']}")
            continue
        req_started = time.monotonic()
        try:
            _tgt = getattr(settings, "target_language", None) or "zh-Hans"
            result = adapter.complete_vision(
                image_system(settings.source_language, target_lang=_tgt),
                _prompt(r, settings, glossary_text, target_lang=_tgt),
                data, r["mime"], "image")
            recorder.add_request(result)
            payload = result.payload
            has_text = bool(payload.get("has_text", True))
            original = str(payload.get("original_text", "")).strip()
            translation = str(payload.get("translation", "")).strip()
            r["original_text"] = original
            r["translation"] = translation
            r["note"] = str(payload.get("note", "")).strip()
            r["status"] = "translated" if translation else ("no_text" if not has_text else "failed")
            if r["status"] == "failed":
                r["note"] = (r["note"] + "；模型未返回译文").strip()
            r["model"] = result.model or conn["vision_model"]
            r["manual"] = False
            r["updated_at"] = datetime.now().isoformat(timespec="seconds")
            ms.usage["requests"] = ms.usage.get("requests", 0) + 1
            ms.usage["tokens_in"] = ms.usage.get("tokens_in", 0) + result.tokens_in
            ms.usage["tokens_out"] = ms.usage.get("tokens_out", 0) + result.tokens_out
            ms.usage["cost_usd"] = round(llm.cost_of(ms.usage["tokens_in"], ms.usage["tokens_out"]), 6)
            usage.record(int(getattr(result, "tokens_in", 0) or 0),
                         int(getattr(result, "tokens_out", 0) or 0),
                         model=str(getattr(result, "model", "") or conn.get("vision_model", "")),
                         purpose="image", book_id=str(getattr(ms, "book_id", "") or ""))
            task["done"] += 1
            tick(message=f"已处理 {r['filename']}")
        except LLMCancelled:
            terminal = ("cancelled", "已取消图片翻译；已完成的图片译文已保存")
            break
        except LLMQuotaError as exc:
            recorder.add_failure("image", time.monotonic() - req_started, str(exc))
            state = "quota_stopped" if exc.kind == "quota" else "rate_limited"
            notice({"kind": exc.kind, "message": str(exc), "retry_in": 0})
            terminal = (state, str(exc))
            break
        except Exception as exc:
            recorder.add_failure("image", time.monotonic() - req_started, str(exc))
            r["status"] = "failed"
            r["note"] = str(exc)[:500]
            r["updated_at"] = datetime.now().isoformat(timespec="seconds")
            task["failures"].append({"image_id": r["image_id"], "error": str(exc)[:300]})
            tick(message=f"失败：{r['filename']}")
        store.save_images(book_id, records)
        store.save_manuscript(ms)
        if settings.budget_usd is not None and ms.usage.get("cost_usd", 0) >= settings.budget_usd:
            terminal = ("budget_stopped", "已达到预算上限，剩余图片未处理")
            break
    else:
        task["state"] = "done_with_errors" if task["failures"] else "done"
        task["message"] = "所选图片处理完成" if not task["failures"] else "完成，但有部分图片失败（见卡片说明）"
    if terminal:
        task["state"], task["message"] = terminal
    task["finished_at"] = datetime.now().isoformat(timespec="seconds")
    tick(message=task["message"])
    return task
