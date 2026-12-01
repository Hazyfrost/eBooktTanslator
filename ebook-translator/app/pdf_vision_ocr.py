"""Token-saving cross-platform PDF Vision OCR engine.

Works identically on:
- Windows desktops without a GPU (or for difficult pages like formulas/old prints),
  using PyMuPDF (fitz) for text-layer bypass + whitespace cropping + grayscale JPEG.
- Android offline devices (:engine), delegating page rendering, whitespace cropping,
  grayscale compression and 2-in-1 vertical stitching to Java's native PdfRenderer
  + Bitmap/Canvas so zero extra Python imaging wheels (Pillow/OpenCV) are needed.

Token-saving pipeline:
1. Text-layer bypass: pages with clean embedded text cost 0 vision tokens.
2. Blank-page skip: empty / margin-only pages are skipped locally.
3. Margin crop + grayscale + <=1280px JPEG (q=75): cuts vision tiles by ~70%.
4. 2-in-1 vertical stitching ([P1] / [P2]): halves system prompt & HTTP overhead.
5. Minimal JSON output {"p1":"...","p2":"..."} + local cross-page paragraph merge
   + pure-Python EPUB 3 assembly (via web_book.build_epub).
6. Per-page JSONL checkpointing (ocr_pages.jsonl) for zero-waste resume.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from . import connections, llm, store, usage as usage_mod, web_book

SYSTEM_SINGLE = (
    "你是高精度图书OCR转录助手。只原样转录图片中的正文、标题与脚注，不要翻译、不要解释、不要总结。"
    "格式规则：主标题前加 `# `，小标题前加 `## `；脚注按 `[^编号] 内容` 放在页末；"
    "忽略页眉、页脚与孤立页码。只输出严格JSON：{\"p1\":\"转录文本\"}"
)

SYSTEM_PAIR = (
    "你是高精度图书OCR转录助手。图片上下拼接了两页书页（上方为P1，下方为P2，中间有深色分隔线）。"
    "只原样转录两页中的正文、标题与脚注，不要翻译、不要解释、不要总结。"
    "格式规则：主标题前加 `# `，小标题前加 `## `；脚注按 `[^编号] 内容` 放在各自页末；"
    "忽略页眉、页脚与孤立页码。只输出严格JSON：{\"p1\":\"上方页文本\",\"p2\":\"下方页文本\"}"
)


def parse_page_range(spec: str, total_pages: int) -> list[int]:
    """Parse 1-based page range spec like '1-10, 15, 20-25' into 0-based indices."""
    if total_pages <= 0:
        return []
    raw = str(spec or "").strip()
    if not raw:
        return list(range(total_pages))
    chosen: set[int] = set()
    for part in re.split(r"[,，;；\s]+", raw):
        if not part:
            continue
        if "-" in part:
            a_s, b_s = part.split("-", 1)
            try:
                a = max(1, int(a_s)) if a_s.strip() else 1
                b = min(total_pages, int(b_s)) if b_s.strip() else total_pages
            except ValueError:
                continue
            for p in range(min(a, b), max(a, b) + 1):
                chosen.add(p - 1)
        else:
            try:
                p = int(part)
            except ValueError:
                continue
            if 1 <= p <= total_pages:
                chosen.add(p - 1)
    return sorted(chosen) if chosen else list(range(total_pages))


def _is_clean_text_layer(text: str) -> bool:
    s = (text or "").strip()
    if len(s) < 40:
        return False
    words = re.findall(r"[^\W\d_]+", s, re.UNICODE)
    if len(words) < 6 and len(re.findall(r"[\u4e00-\u9fff]", s)) < 20:
        return False
    bad = sum(1 for w in words if len(w) > 22 or re.search(r"[bcdfghjklmnpqrstvwxz]{6,}", w, re.I))
    return (bad / max(1, len(words))) < 0.22


# ---------- Platform rendering adapters ----------

def _desktop_page_count(pdf_path: Path) -> int:
    import fitz
    with fitz.open(str(pdf_path)) as doc:
        return len(doc)


def _desktop_extract_text(pdf_path: Path, page_indices: list[int]) -> dict[int, str]:
    import fitz
    out: dict[int, str] = {}
    with fitz.open(str(pdf_path)) as doc:
        for idx in page_indices:
            if 0 <= idx < len(doc):
                txt = doc[idx].get_text("text") or ""
                if _is_clean_text_layer(txt):
                    out[idx] = txt.strip()
    return out


def _crop_and_compress_pixmap(pix: Any, max_side: int = 1280) -> bytes | None:
    """Trim white margins on a grayscale fitz.Pixmap and encode JPEG (q=75)."""
    import fitz
    w, h = pix.width, pix.height
    samples = pix.samples  # 1 byte per pixel (GRAY)
    n = pix.n
    # Sample every 3rd row/col to find content bounding box in <2ms
    step = 3
    min_x, min_y, max_x, max_y = w, h, -1, -1
    non_white = 0
    for y in range(0, h, step):
        row_off = y * w * n
        for x in range(0, w, step):
            if samples[row_off + x * n] < 238:
                non_white += 1
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    if non_white < 25 or max_x <= min_x or max_y <= min_y:
        return None  # blank or margin-only page

    pad = 16
    x0 = max(0, min_x - pad)
    y0 = max(0, min_y - pad)
    x1 = min(w, max_x + pad)
    y1 = min(h, max_y + pad)
    cw, ch = x1 - x0, y1 - y0
    cropped = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, cw, ch))
    cropped.copy(pix, fitz.IRect(x0, y0, x1, y1))

    # Downscale if needed so long edge <= max_side
    scale = min(1.0, float(max_side) / max(1, cw, ch))
    if scale < 0.95:
        nw, nh = max(1, int(cw * scale)), max(1, int(ch * scale))
        doc_tmp = fitz.open()
        page_tmp = doc_tmp.new_page(width=nw, height=nh)
        page_tmp.insert_image(fitz.Rect(0, 0, nw, nh), pixmap=cropped)
        final_pix = page_tmp.get_pixmap(colorspace=fitz.csGRAY, alpha=False)
        doc_tmp.close()
        return final_pix.tobytes("jpeg", jpg_quality=75)
    return cropped.tobytes("jpeg", jpg_quality=75)


def _desktop_render_page(pdf_path: Path, page_idx: int, max_side: int = 1280) -> bytes | None:
    import fitz
    with fitz.open(str(pdf_path)) as doc:
        page = doc[page_idx]
        rect = page.rect
        zoom = min(2.2, max(1.2, float(max_side) / max(1.0, rect.width, rect.height)))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY, alpha=False)
    return _crop_and_compress_pixmap(pix, max_side=max_side)


def _desktop_stitch_two(img1: bytes, img2: bytes) -> bytes:
    """Vertically stitch two cropped grayscale JPEGs with a dark divider."""
    import fitz
    p1 = fitz.Pixmap(img1)
    p2 = fitz.Pixmap(img2)
    bar_h = 18
    w = max(p1.width, p2.width)
    h = p1.height + bar_h + p2.height
    doc = fitz.open()
    pg = doc.new_page(width=w, height=h)
    pg.insert_image(fitz.Rect(0, 0, p1.width, p1.height), stream=img1)
    pg.draw_rect(fitz.Rect(0, p1.height, w, p1.height + bar_h), color=(0.25, 0.25, 0.25), fill=(0.25, 0.25, 0.25))
    pg.insert_image(fitz.Rect(0, p1.height + bar_h, p2.width, p1.height + bar_h + p2.height), stream=img2)
    scale = min(1.0, 2200.0 / max(1, w, h))
    out_pix = pg.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
    doc.close()
    return out_pix.tobytes("jpeg", jpg_quality=75)


def _android_page_count(pdf_path: Path) -> int:
    import android_server  # type: ignore[import-not-found]
    return int(android_server.pdf_page_count(str(pdf_path)))


def _android_render_page(pdf_path: Path, page_idx: int, max_side: int = 1280) -> bytes | None:
    import android_server  # type: ignore[import-not-found]
    data = android_server.render_pdf_page(str(pdf_path), int(page_idx), int(max_side))
    return bytes(data) if data else None


def _android_stitch_two(img1: bytes, img2: bytes) -> bytes:
    import android_server  # type: ignore[import-not-found]
    return bytes(android_server.stitch_pdf_pages(img1, img2))


def page_count(pdf_path: Path) -> int:
    if os.environ.get("ET_MOBILE") == "1":
        return _android_page_count(pdf_path)
    return _desktop_page_count(pdf_path)


def estimate_pdf(pdf_path: str | Path, page_range: str = "",
                 prefer_text_layer: bool = True, two_up: bool = True) -> dict[str, Any]:
    src = Path(pdf_path).expanduser()
    if not src.is_file() or src.suffix.lower() != ".pdf":
        raise ValueError(f"找不到有效的 PDF 文件：{src}")
    total = page_count(src)
    indices = parse_page_range(page_range, total)
    text_pages = 0
    if prefer_text_layer and os.environ.get("ET_MOBILE") != "1":
        text_pages = len(_desktop_extract_text(src, indices))
    vision_pages = max(0, len(indices) - text_pages)
    requests = ((vision_pages + 1) // 2) if two_up else vision_pages
    # Optimized tokens: ~360 input tokens per cropped <=1280px page (less per pair), ~480 output tokens/page
    est_in = vision_pages * 360 + requests * 95
    est_out = vision_pages * 480
    est_cost = round(llm.cost_of(est_in, est_out), 4)
    return {
        "total_pages": total,
        "selected_pages": len(indices),
        "text_layer_pages": text_pages,
        "vision_pages": vision_pages,
        "batch_requests": requests,
        "est_tokens_in": est_in,
        "est_tokens_out": est_out,
        "est_tokens_total": est_in + est_out,
        "est_cost_usd": est_cost,
    }


# ---------- Checkpoint & EPUB builder ----------

def _load_checkpoint(wal_path: Path) -> dict[int, str]:
    out: dict[int, str] = {}
    if not wal_path.is_file():
        return out
    for line in wal_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            out[int(rec["page"])] = str(rec.get("text") or "")
        except Exception:
            continue
    return out


def _append_checkpoint(wal_path: Path, page_idx: int, text: str) -> None:
    wal_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"page": int(page_idx), "text": text}, ensure_ascii=False, separators=(",", ":")) + "\n"
    with wal_path.open("a", encoding="utf-8") as f:
        f.write(line)
        f.flush()


def _pages_to_epub(pages_text: list[tuple[int, str]], title: str, out_epub: Path) -> dict[str, Any]:
    """Merge cross-page paragraphs, split chapters by headings, and build EPUB 3."""
    chapters: list[tuple[str, list[dict[str, Any]]]] = []
    cur_title = title or "正文"
    cur_blocks: list[dict[str, Any]] = []
    footnote_defs: list[tuple[str, str]] = []
    fn_counter = 0

    def flush_chapter() -> None:
        if cur_blocks:
            chapters.append((cur_title, list(cur_blocks)))
            cur_blocks.clear()

    terminal_re = re.compile(r"[。！？!?；;…\.:\”\"」』）\)]\s*$")
    fn_line_re = re.compile(r"^\[\^([^\]]+)\]\s*(.+)$")

    for _pg, raw in pages_text:
        for line in (raw or "").splitlines():
            s = line.strip()
            if not s:
                continue
            m_fn = fn_line_re.match(s)
            if m_fn:
                fn_counter += 1
                footnote_defs.append((f"n{fn_counter}", m_fn.group(2).strip()))
                continue
            if s.startswith("# "):
                flush_chapter()
                cur_title = s[2:].strip()[:80] or cur_title
                cur_blocks.append({"kind": "heading", "level": 1, "text": cur_title})
                continue
            if s.startswith("## "):
                cur_blocks.append({"kind": "heading", "level": 2, "text": s[3:].strip()[:80]})
                continue
            # Merge with previous paragraph if previous line didn't end a sentence
            if (cur_blocks and cur_blocks[-1]["kind"] == "para"
                    and not terminal_re.search(cur_blocks[-1]["text"])):
                prev_txt = cur_blocks[-1]["text"]
                if prev_txt.endswith("-") and s[:1].isascii():
                    cur_blocks[-1]["text"] = prev_txt[:-1] + s
                elif prev_txt[-1:].isascii() and s[:1].isascii():
                    cur_blocks[-1]["text"] = prev_txt + " " + s
                else:
                    cur_blocks[-1]["text"] = prev_txt + s
            else:
                cur_blocks.append({"kind": "para", "text": s})

    flush_chapter()
    if not chapters:
        chapters = [(title or "正文", [{"kind": "para", "text": "（未识别出有效文字）"}])]

    import html as _html

    web_pages: list[web_book.WebPage] = []
    for idx, (ch_title, raw_blocks) in enumerate(chapters):
        html_blocks: list[str] = []
        for b in raw_blocks:
            txt = _html.escape(b["text"])
            if b["kind"] == "heading":
                lvl = 1 if b.get("level", 1) == 1 else 2
                html_blocks.append(f"<h{lvl}>{txt}</h{lvl}>")
            else:
                html_blocks.append(f"<p>{txt}</p>")
        wp = web_book.WebPage(
            url=f"ocr://chapter-{idx + 1}",
            title=ch_title,
            blocks=html_blocks,
            notes=[{"text": txt} for _, txt in footnote_defs] if idx == len(chapters) - 1 else [],
            include=True,
        )
        web_pages.append(wp)

    built = web_book.build_epub(web_pages, title=title or "OCR Book", out_path=out_epub)
    total_paras = sum(len(b) for _, b in chapters)
    return {
        "epub_path": str(built),
        "chapters": len(chapters),
        "paragraphs": total_paras,
        "notes": len(footnote_defs),
    }


def run_vision_ocr(
    pdf_path: str | Path,
    job_dir: Path,
    out_epub: Path,
    *,
    title: str = "",
    page_range: str = "",
    max_side: int = 1280,
    prefer_text_layer: bool = True,
    two_up: bool = True,
    concurrency: int = 3,
    progress: Callable[[str, int, int, str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    src = Path(pdf_path).expanduser()
    is_mobile = os.environ.get("ET_MOBILE") == "1"
    total_pages = page_count(src)
    indices = parse_page_range(page_range, total_pages)
    if not indices:
        raise ValueError("没有可识别的页面")

    wal_path = job_dir / "ocr_pages.jsonl"
    cached = _load_checkpoint(wal_path)
    results: dict[int, str] = {i: cached[i] for i in indices if i in cached}

    def _check_cancel() -> None:
        if cancel and cancel():
            raise RuntimeError("CANCELLED")

    # 1. Text-layer bypass (0 token) on desktop
    _check_cancel()
    remaining = [i for i in indices if i not in results]
    if prefer_text_layer and not is_mobile and remaining:
        extracted = _desktop_extract_text(src, remaining)
        for idx, txt in extracted.items():
            results[idx] = txt
            _append_checkpoint(wal_path, idx, txt)
        remaining = [i for i in remaining if i not in results]
    _check_cancel()

    if progress:
        progress("预处理与文字层分流", len(results), len(indices),
                 f"已跳过 {len(results)} 页（缓存/文字层），待识图 {len(remaining)} 页")

    # 2. Render + crop + grayscale + compress remaining pages
    rendered: list[tuple[int, bytes]] = []
    for pos, idx in enumerate(remaining):
        _check_cancel()
        img = _android_render_page(src, idx, max_side) if is_mobile else _desktop_render_page(src, idx, max_side)
        if not img:
            results[idx] = ""
            _append_checkpoint(wal_path, idx, "")
        else:
            rendered.append((idx, img))
        if progress and (pos % 4 == 0 or pos == len(remaining) - 1):
            progress("裁剪与灰度压缩", len(results) + pos + 1, len(indices),
                     f"已预处理第 {idx + 1} 页")

    # 3. Group into 2-in-1 pairs or singles
    tasks: list[tuple[list[int], bytes, str, str]] = []
    i = 0
    while i < len(rendered):
        if two_up and i + 1 < len(rendered):
            idx1, b1 = rendered[i]
            idx2, b2 = rendered[i + 1]
            stitched = _android_stitch_two(b1, b2) if is_mobile else _desktop_stitch_two(b1, b2)
            tasks.append(([idx1, idx2], stitched, SYSTEM_PAIR,
                          f"请转录上方 P1(第{idx1+1}页) 与下方 P2(第{idx2+1}页) 的全部文字。"))
            i += 2
        else:
            idx1, b1 = rendered[i]
            tasks.append(([idx1], b1, SYSTEM_SINGLE,
                          f"请转录第{idx1+1}页的全部文字。"))
            i += 1

    # 4. Concurrent vision calls
    adapter = llm.get_adapter()
    if cancel:
        adapter.cancel = cancel
    lock = threading.Lock()
    done_pages = len(results)
    tokens_in = 0
    tokens_out = 0

    def do_task(item: tuple[list[int], bytes, str, str]) -> None:
        nonlocal done_pages, tokens_in, tokens_out
        _check_cancel()
        idxs, img_bytes, sys_p, user_p = item
        res = adapter.complete_vision(sys_p, user_p, img_bytes, "image/jpeg", "pdf_ocr")
        payload = res.payload if isinstance(res.payload, dict) else {}
        if len(idxs) == 2:
            t1 = str(payload.get("p1") or payload.get("original_text") or "").strip()
            t2 = str(payload.get("p2") or "").strip()
            texts = [t1, t2]
        else:
            t1 = str(payload.get("p1") or payload.get("original_text") or payload.get("translation") or "").strip()
            texts = [t1]
        with lock:
            tokens_in += int(getattr(res, "tokens_in", 0) or 0)
            tokens_out += int(getattr(res, "tokens_out", 0) or 0)
            for idx_p, txt_p in zip(idxs, texts):
                results[idx_p] = txt_p
                _append_checkpoint(wal_path, idx_p, txt_p)
            done_pages += len(idxs)
            usage_mod.record(int(getattr(res, "tokens_in", 0) or 0),
                             int(getattr(res, "tokens_out", 0) or 0),
                             model=str(getattr(res, "model", "") or ""),
                             purpose="pdf_ocr", book_id="")
            if progress:
                progress("视觉模型识图", min(done_pages, len(indices)), len(indices),
                         f"完成第 {', '.join(str(x+1) for x in idxs)} 页")

    if tasks:
        workers = max(1, min(6, int(concurrency or 3)))
        pool = ThreadPoolExecutor(max_workers=workers)
        futs: list[Any] = []
        stop_event = threading.Event()

        def _abort_pool() -> None:
            abort = getattr(adapter, "abort", None)
            if callable(abort):
                try:
                    abort()
                except Exception:
                    pass
            for f in futs:
                try:
                    f.cancel()
                except Exception:
                    pass
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                pool.shutdown(wait=False)

        if cancel is not None:
            def _watcher() -> None:
                while not stop_event.wait(0.1):
                    if cancel():
                        _abort_pool()
                        return

            threading.Thread(target=_watcher, name="pdf-ocr-cancel-watch", daemon=True).start()

        try:
            futs.extend(pool.submit(do_task, t) for t in tasks)
            for fut in as_completed(futs):
                if cancel and cancel():
                    _abort_pool()
                    raise RuntimeError("CANCELLED")
                try:
                    fut.result()
                except llm.LLMCancelled as exc:
                    _abort_pool()
                    raise RuntimeError("CANCELLED") from exc
                except RuntimeError as exc:
                    if str(exc) == "CANCELLED":
                        _abort_pool()
                    raise
        except BaseException:
            _abort_pool()
            raise
        finally:
            stop_event.set()
            if cancel and cancel():
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except TypeError:
                    pool.shutdown(wait=False)
            else:
                pool.shutdown(wait=True)

    # 5. Build EPUB 3 locally (0 token)
    _check_cancel()
    if progress:
        progress("生成 EPUB 3", len(indices), len(indices), "正在合并跨页段落并构建 EPUB…")
    ordered = [(idx, results.get(idx, "")) for idx in indices]
    epub_info = _pages_to_epub(ordered, title or src.stem, out_epub)
    return {
        **epub_info,
        "pages_total": len(indices),
        "vision_requests": len(tasks),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd": round(llm.cost_of(tokens_in, tokens_out), 6),
    }
