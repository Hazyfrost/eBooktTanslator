"""Desktop structured PDF text-layer extraction.

Pure helper module: reconstructs reading order per column, unwraps logical
paragraphs, maps TOC/typographic headings to `# `/`## `, strips running
headers/footers/page numbers, and extracts inline superscript note markers
plus bottom footnote zones as `[^p{pg}_{label}]`.

`pymupdf` (fitz) is imported lazily inside helper functions so importing this
module on Android/mobile never fails when PyMuPDF is unavailable.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any, Callable


# ---------- Regexes ----------

_PUA_RE = re.compile(r"[\ue000-\uf8ff\ufffd]")
_PAGENO_RE = re.compile(r"^\s*[-–—]?\s*\d{1,4}\s*[-–—]?\s*$")
_PAGENO_WORD_RE = re.compile(r"^\s*(?:page|p\.?)\s*\d{1,4}\s*$", re.I)
_CJK_RE = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")
_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9]")
_ASCII_ALNUM_RE = re.compile(r"[A-Za-z0-9]")
_ASCII_PUNCT_END = ".!?;:,"
_TERMINAL_PUNCT = ".!?。！？…"
_CLOSERS = "”’」』\"')]）】"
_LIST_RE = re.compile(r"^\s*(?:[-*•·]|\(?\d{1,3}[.)、]|[①-⑳])\s+")
_NOTE_MARK_RE = re.compile(
    r"^\s*(?:\[(\d{1,3})\]|\((\d{1,3})\)|(\d{1,3})(?:[.)、:：]|\s+(?=\S))|([①-⑳]|\*{1,3}(?!\*)|[†‡]))\s*(.*)$"
)
_SUPER_MARK_RE = re.compile(r"^(?:\[\d{1,3}\]|\(\d{1,3}\)|\d{1,3}|[①-⑳]|\*{1,3}|†{1,2}|‡{1,2})$")
_YEAR_RE = re.compile(r"^(?:1[5-9]\d\d|20\d\d)$")
_BARE_NUM_RE = re.compile(r"^\d{1,3}$")
_CLAUSE_NUM_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){0,3}\.?$")
_TRAILING_PAGENO_RE = re.compile(r"\s+\d{1,4}\s*$")
# A margin clause number at the very start of a line: "1.1.2 Text", "2.1 Text",
# "5.3.4 Text" — first token is a dotted clause number followed by prose.
_MARGIN_CLAUSE_RE = re.compile(r"^\s*(\d{1,3}(?:\.\d{1,3}){0,3})\.?\s+\S")
# Glossary key: short, mostly alphabetic/symbolic left key (ER, KT, M/E, ...).
_GLOSSARY_KEY_RE = re.compile(r"^[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß0-9/&.\-]{0,9}$")
# Month names (German + English) used to reject date-like numeric note markers
# such as "22. Mai 1990" that would otherwise become [^p9_22].
_MONTH_RE = re.compile(
    r"^(?:Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|"
    r"November|Dezember|January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\b",
    re.I,
)


# ---------- Small text helpers ----------

def _bad_char_ratio(text: str) -> float:
    s = text or ""
    if not s:
        return 0.0
    return len(_PUA_RE.findall(s)) / max(1, len(s))


def _norm_heading(s: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"[\s\u3000]+", "", s)
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", s)
    return s


def _is_cjk_char(ch: str) -> bool:
    return bool(ch) and bool(_CJK_RE.match(ch))


def _join_wrapped(prev: str, nxt: str) -> str:
    """Join two wrapped line fragments without losing/adding spaces."""
    if not prev:
        return nxt
    if not nxt:
        return prev
    if prev.endswith("-") and len(prev) >= 2 and prev[-2].isalpha() and nxt[:1].isascii() and nxt[:1].isalpha():
        return prev[:-1] + nxt
    a = prev[-1]
    b = nxt[0]
    if _is_cjk_char(a) or _is_cjk_char(b):
        return prev + nxt
    if a.isspace() or b.isspace():
        return prev + nxt
    if _ASCII_WORD_RE.match(a) and _ASCII_WORD_RE.match(b):
        return prev + " " + nxt
    if a in _ASCII_PUNCT_END and _ASCII_ALNUM_RE.match(b):
        return prev + " " + nxt
    return prev + nxt


def _ends_terminal(s: str) -> bool:
    t = (s or "").rstrip()
    if not t:
        return False
    while t and t[-1] in _CLOSERS:
        t = t[:-1].rstrip()
    return bool(t) and t[-1] in _TERMINAL_PUNCT


def _line_text(line: dict[str, Any]) -> str:
    parts: list[str] = []
    for sp in line.get("spans", []) or []:
        parts.append(str(sp.get("text") or ""))
    return "".join(parts)


def _line_size(line: dict[str, Any]) -> float:
    sizes = [float(sp.get("size") or 0.0) for sp in line.get("spans", []) or [] if sp.get("text")]
    sizes = [s for s in sizes if s > 0]
    if not sizes:
        return 0.0
    return max(sizes)


def _line_bold(line: dict[str, Any]) -> bool:
    spans = [sp for sp in line.get("spans", []) or [] if str(sp.get("text") or "").strip()]
    if not spans:
        return False
    bold = 0
    for sp in spans:
        flags = int(sp.get("flags") or 0)
        name = str(sp.get("font") or "").lower()
        if (flags & 16) or "bold" in name or "black" in name or "heavy" in name:
            bold += 1
    return bold * 2 >= len(spans)


def _is_superscript_span(sp: dict[str, Any], line_reg_size: float, line_mid: float,
                          reg_y1: float | None = None, reg_origin_y: float | None = None) -> bool:
    flags = int(sp.get("flags") or 0)
    if flags & 1:
        return True
    size = float(sp.get("size") or 0.0)
    if line_reg_size <= 0 or size <= 0:
        return False
    if size > line_reg_size * 0.78:
        return False
    bbox = sp.get("bbox") or (0, 0, 0, 0)
    y1 = float(bbox[3])
    origin = sp.get("origin") or (0, 0)
    try:
        origin_y = float(origin[1])
    except Exception:
        origin_y = y1
    lift = max(1.0, line_reg_size * 0.14)
    if reg_y1 is not None and y1 <= reg_y1 - lift:
        return True
    if reg_origin_y is not None and origin_y <= reg_origin_y - lift:
        return True
    if y1 <= line_mid + 0.5:
        return True
    return False


def _looks_like_note_marker(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > 6:
        return False
    if not _SUPER_MARK_RE.match(t):
        return False
    if _YEAR_RE.match(t):
        return False
    return True


def _is_clean_text_layer(text: str) -> bool:
    s = (text or "").strip()
    if len(s) < 40:
        return False
    words = re.findall(r"[^\W\d_]+", s, re.UNICODE)
    if len(words) < 6 and len(re.findall(r"[\u4e00-\u9fff]", s)) < 20:
        return False
    bad = sum(1 for w in words if len(w) > 22 or re.search(r"[bcdfghjklmnpqrstvwxz]{6,}", w, re.I))
    return (bad / max(1, len(words))) < 0.22


def _is_pageno_line(txt: str) -> bool:
    t = (txt or "").strip()
    if not t:
        return False
    if _PAGENO_RE.match(t):
        return True
    if _PAGENO_WORD_RE.match(t):
        return True
    return False


def _alpha_count(s: str) -> int:
    return len(re.findall(r"[^\W\d_]", s or "", re.UNICODE))


def _norm_key(txt: str) -> str:
    """Normalized running-header key: lowercase, digits collapsed to '#'."""
    return re.sub(r"\d+", "#", (txt or "").strip().lower())


# ---------- Document-level analysis ----------

def _collect_clean_pages(doc: Any, page_indices: list[int]) -> list[int]:
    clean: list[int] = []
    for idx in page_indices:
        if not (0 <= idx < len(doc)):
            continue
        try:
            txt = doc[idx].get_text("text") or ""
        except Exception:
            continue
        if _is_clean_text_layer(txt) and _bad_char_ratio(txt) < 0.15:
            clean.append(idx)
    return clean


def _page_top_half_norms(page: Any) -> set[str]:
    out: set[str] = set()
    try:
        d = page.get_text("dict")
    except Exception:
        return out
    ph = float(page.rect.height or 1.0)
    for blk in d.get("blocks", []) or []:
        if blk.get("type", 0) != 0:
            continue
        for line in blk.get("lines", []) or []:
            txt = _line_text(line).strip()
            if not txt:
                continue
            bbox = line.get("bbox") or (0, 0, 0, 0)
            y0 = float(bbox[1])
            if y0 < ph * 0.55:
                n = _norm_heading(txt)
                if n:
                    out.add(n)
    return out


def _detect_toc_offset(doc: Any, toc_entries: list[tuple[int, str, int]],
                       clean_pages: list[int]) -> int:
    """Detect the page offset between TOC labels and physical pages."""
    if not toc_entries:
        return 0
    samples: list[tuple[str, int]] = []
    seen: set[str] = set()
    for _lvl, title, page in toc_entries:
        n = _norm_heading(title)
        if not n or n in seen:
            continue
        seen.add(n)
        samples.append((n, page))
        if len(samples) >= 8:
            break
    if not samples:
        return 0
    clean_set = set(clean_pages)
    best_delta = 0
    best_score = -1
    for delta in (0, -1, 1, -2, 2):
        score = 0
        for n, page in samples:
            phys = page + delta
            idx = phys - 1
            if idx not in clean_set:
                continue
            try:
                norms = _page_top_half_norms(doc[idx])
            except Exception:
                continue
            if n in norms:
                score += 2
            else:
                for cand in norms:
                    if not cand:
                        continue
                    if n in cand or cand in n:
                        score += 1
                        break
        if score > best_score:
            best_score = score
            best_delta = delta
    return best_delta


def _page_body_size(d: dict[str, Any], ph: float, fallback: float) -> float:
    """Per-page body size: mode/median of longest prose lines in vertical middle."""
    cand: list[tuple[int, float]] = []
    for blk in d.get("blocks", []) or []:
        if blk.get("type", 0) != 0:
            continue
        for line in blk.get("lines", []) or []:
            txt = _line_text(line).strip()
            if not txt:
                continue
            bbox = line.get("bbox") or (0, 0, 0, 0)
            y0 = float(bbox[1])
            if not (ph * 0.15 <= y0 <= ph * 0.78):
                continue
            sz = _line_size(line)
            if sz <= 0:
                continue
            alpha = _alpha_count(txt)
            if alpha < 8:
                continue
            cand.append((alpha, sz))
    if not cand:
        return fallback
    # Weight by alphabetic char count so long prose lines dominate.
    weights: Counter = Counter()
    for alpha, sz in cand:
        weights[round(sz, 1)] += alpha
    if not weights:
        return fallback
    best_sz = weights.most_common(1)[0][0]
    if best_sz <= 0:
        return fallback
    return float(best_sz)


def _compute_body_stats(doc: Any, clean_pages: list[int],
                        toc_titles: set[str] | None = None) -> dict[str, Any]:
    """Compute document-wide body_size, line gap, and running header/footer sets."""
    sizes: list[float] = []
    gaps: list[float] = []
    top_pages: dict[str, set[int]] = {}
    bot_pages: dict[str, set[int]] = {}
    top_sizes: dict[str, list[float]] = {}
    bot_sizes: dict[str, list[float]] = {}
    page_body_sizes: dict[int, float] = {}
    page_dicts: dict[int, dict[str, Any]] = {}
    page_heights: dict[int, float] = {}
    for idx in clean_pages:
        try:
            page = doc[idx]
            d = page.get_text("dict")
        except Exception:
            continue
        ph = float(page.rect.height or 1.0)
        page_dicts[idx] = d
        page_heights[idx] = ph
        prev_y1: float | None = None
        for blk in d.get("blocks", []) or []:
            if blk.get("type", 0) != 0:
                continue
            for line in blk.get("lines", []) or []:
                txt = _line_text(line).strip()
                if not txt:
                    continue
                sz = _line_size(line)
                if sz > 0:
                    sizes.append(sz)
                bbox = line.get("bbox") or (0, 0, 0, 0)
                y0, y1 = float(bbox[1]), float(bbox[3])
                if prev_y1 is not None and y0 > prev_y1:
                    gap = y0 - prev_y1
                    if 0 < gap < 40:
                        gaps.append(gap)
                prev_y1 = y1
    body_size = 0.0
    if sizes:
        cnt = Counter(round(s, 1) for s in sizes)
        body_size = cnt.most_common(1)[0][0]
        if body_size <= 0:
            body_size = sorted(sizes)[len(sizes) // 2]
    line_gap = 0.0
    if gaps:
        line_gap = sorted(gaps)[len(gaps) // 2]
    if line_gap <= 0 and body_size > 0:
        line_gap = body_size * 0.35

    # Per-page body size (mode of longest prose lines in vertical middle).
    for idx, d in page_dicts.items():
        page_body_sizes[idx] = _page_body_size(d, page_heights.get(idx, 1.0), body_size)

    # Scan ALL top/bottom edge lines (not just lines[0]) for running headers.
    # IMPORTANT: only count occurrences whose size is <= max(body_size, pbs)*1.05
    # so that a 24pt cover-page title (e.g. "EDITIONSRICHTLINIEN" on p.3) does
    # NOT poison the running-header set. Small running headers on other pages
    # (7.5-9.0pt "Editionsrichtlinien", 7.5-8.5pt "Vorwort") still register.
    for idx, d in page_dicts.items():
        ph = page_heights.get(idx, 1.0)
        pbs = page_body_sizes.get(idx, body_size)
        limit = max(body_size, pbs) * 1.05 if max(body_size, pbs) > 0 else 0.0
        for blk in d.get("blocks", []) or []:
            if blk.get("type", 0) != 0:
                continue
            for line in blk.get("lines", []) or []:
                txt = _line_text(line).strip()
                if not txt:
                    continue
                sz = _line_size(line)
                bbox = line.get("bbox") or (0, 0, 0, 0)
                y0, y1 = float(bbox[1]), float(bbox[3])
                key = _norm_key(txt)
                if len(key) > 60:
                    continue
                if y0 < ph * 0.12:
                    if limit <= 0 or sz <= limit:
                        top_pages.setdefault(key, set()).add(idx)
                        top_sizes.setdefault(key, []).append(sz)
                elif y1 > ph * 0.88:
                    if limit <= 0 or sz <= limit:
                        bot_pages.setdefault(key, set()).add(idx)
                        bot_sizes.setdefault(key, []).append(sz)

    toc_titles = toc_titles or set()
    header_keys: set[str] = set()
    footer_keys: set[str] = set()
    # Running headers/footers: repeated on >= 2 clean pages AND small size
    # (<= max(body_size, page_body_size) * 1.05). Larger chapter openers
    # (e.g. Vorwort at 12.4pt, Scenario 2 18pt headings) are preserved.
    for k, pages in top_pages.items():
        if len(pages) < 2:
            continue
        szs = top_sizes.get(k, [])
        max_sz = max(szs) if szs else 0.0
        if body_size > 0 and max_sz > body_size * 1.08:
            continue
        header_keys.add(k)
    for k, pages in bot_pages.items():
        if len(pages) < 2:
            continue
        szs = bot_sizes.get(k, [])
        max_sz = max(szs) if szs else 0.0
        if body_size > 0 and max_sz > body_size * 1.08:
            continue
        footer_keys.add(k)
    return {
        "body_size": body_size,
        "line_gap": line_gap,
        "header_keys": header_keys,
        "footer_keys": footer_keys,
        "toc_titles": toc_titles,
        "n_clean": len(clean_pages),
        "page_body_sizes": page_body_sizes,
    }


def _is_running_line(txt: str, y0: float, y1: float, ph: float, stats: dict[str, Any],
                     page_body_size: float | None = None) -> bool:
    """Return True if this line is a running header/footer to be stripped.

    Rules (contract v2):
      * standalone page number in top/bottom 12% -> strip;
      * edge line (top/bottom 12%) with size <= max(body_size, page_body_size)*1.03
        whose normalized text repeats on >= 2 clean pages -> strip;
      * NEVER strip a taller chapter title (size > max(body_size, page_body_size)*1.08);
      * NEVER strip a line just because it matches a TOC title.
    """
    if stats.get("n_clean", 0) < 2:
        return False
    body_size = float(stats.get("body_size") or 0.0)
    pbs = float(page_body_size if page_body_size is not None else body_size)
    limit = max(body_size, pbs) * 1.03 if max(body_size, pbs) > 0 else 0.0
    in_top = y0 < ph * 0.12
    in_bot = y1 > ph * 0.88
    if not (in_top or in_bot):
        return False
    if _is_pageno_line(txt):
        return True
    sz = 0.0
    # size is not passed here; caller passes it via stats lookup fallback.
    # We accept the line only if it is small enough (checked by caller via
    # _line_size). To stay safe, require the key to be in the repeated set.
    key = _norm_key(txt)
    if in_top and key in stats.get("header_keys", set()):
        return True
    if in_bot and key in stats.get("footer_keys", set()):
        return True
    return False


# ---------- Layout helpers ----------

def _detect_separator_rules(page: Any) -> list[float]:
    """Return y positions of horizontal footnote separator rules."""
    ph = float(page.rect.height or 1.0)
    pw = float(page.rect.width or 1.0)
    ys: list[float] = []
    try:
        drawings = page.get_drawings() or []
    except Exception:
        return ys
    for d in drawings:
        rect = d.get("rect")
        if rect is None:
            continue
        try:
            x0, y0, x1, y1 = float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)
        except Exception:
            continue
        w = abs(x1 - x0)
        h = abs(y1 - y0)
        if y0 > ph * 0.45 and w >= pw * 0.12 and h <= 4.0:
            ys.append((y0 + y1) / 2.0)
    return ys


def _detect_two_columns(lines: list[dict[str, Any]], page_w: float, body_size: float) -> tuple[bool, float]:
    """Detect a clean center gutter between two real text columns.

    Requires BOTH sides to look like real text columns:
      * >= 2 non-empty lines each,
      * >= 2 vertically overlapping line pairs across the gutter,
      * each column has >= 2 lines with >= 6 alphabetic chars,
      * each column max width >= max(70.0, page_w * 0.13).
    This rejects TOC page-number columns (0 alphabetic chars, ~15pt wide) and
    MEGA clause-number margins (0 alphabetic chars, ~16pt wide), while
    accepting real two-column papers (Scenario 4: ~90-110pt lines at x0=50
    and x0=310 on a 612pt page -> 14.7% width, well above 13% threshold).
    """
    if len(lines) < 4:
        return False, page_w / 2.0
    intervals: list[tuple[float, float, float, float, str]] = []
    for ln in lines:
        bbox = ln.get("bbox") or (0, 0, 0, 0)
        intervals.append((float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]),
                          str(ln.get("text") or "")))
    if not intervals:
        return False, page_w / 2.0
    min_side_width = max(70.0, page_w * 0.13)
    best_gap = 0.0
    best_center = page_w / 2.0
    for frac in (0.42, 0.45, 0.48, 0.5, 0.52, 0.55, 0.58):
        center = page_w * frac
        left_max = 0.0
        right_min = page_w
        left_cnt = 0
        right_cnt = 0
        left_widths: list[float] = []
        right_widths: list[float] = []
        left_ys: list[tuple[float, float]] = []
        right_ys: list[tuple[float, float]] = []
        left_alpha_lines = 0
        right_alpha_lines = 0
        for x0, y0, x1, y1, txt in intervals:
            if x1 <= center:
                left_max = max(left_max, x1)
                left_cnt += 1
                left_widths.append(x1 - x0)
                left_ys.append((y0, y1))
                if _alpha_count(txt) >= 6:
                    left_alpha_lines += 1
            elif x0 >= center:
                right_min = min(right_min, x0)
                right_cnt += 1
                right_widths.append(x1 - x0)
                right_ys.append((y0, y1))
                if _alpha_count(txt) >= 6:
                    right_alpha_lines += 1
        if left_cnt < 2 or right_cnt < 2:
            continue
        overlap_pairs = 0
        for ly0, ly1 in left_ys:
            for ry0, ry1 in right_ys:
                if min(ly1, ry1) - max(ly0, ry0) > 0:
                    overlap_pairs += 1
        if overlap_pairs < 2:
            continue
        if left_alpha_lines < 2 or right_alpha_lines < 2:
            continue
        left_max_w = max(left_widths) if left_widths else 0.0
        right_max_w = max(right_widths) if right_widths else 0.0
        if left_max_w < min_side_width or right_max_w < min_side_width:
            continue
        gap = right_min - left_max
        if gap > best_gap:
            best_gap = gap
            best_center = center
    if best_gap >= 14.0:
        return True, best_center
    return False, page_w / 2.0


def _group_close_y_lines(lines: list[dict[str, Any]], body_size: float) -> list[list[dict[str, Any]]]:
    """Group lines whose Y bands overlap (TOC rows, clause-number rows) left-to-right."""
    if not lines:
        return []
    y_tol = max(3.0, body_size * 0.35)
    mid_tol = body_size * 0.45
    sorted_lines = sorted(lines, key=lambda x: (x["bbox"][1], x["bbox"][0]))
    groups: list[list[dict[str, Any]]] = []
    for ln in sorted_lines:
        y0 = ln["bbox"][1]
        y1 = ln["bbox"][3]
        mid = (y0 + y1) / 2.0
        placed = False
        for g in groups:
            gy0 = g[0]["bbox"][1]
            gy1 = g[0]["bbox"][3]
            gmid = (gy0 + gy1) / 2.0
            if abs(y0 - gy0) <= y_tol and abs(mid - gmid) <= mid_tol:
                g.append(ln)
                placed = True
                break
        if not placed:
            groups.append([ln])
    for g in groups:
        g.sort(key=lambda x: x["bbox"][0])
    groups.sort(key=lambda g: (g[0]["bbox"][1], g[0]["bbox"][0]))
    return groups


def _merge_rows(groups: list[list[dict[str, Any]]],
                glossary_rows: set[int] | None = None) -> list[dict[str, Any]]:
    """Join the pieces of each visual row, left to right, into one line."""
    glossary_rows = glossary_rows or set()
    merged_col: list[dict[str, Any]] = []
    for gi, g in enumerate(groups):
        if len(g) == 1:
            merged_col.append(g[0])
            continue
        first = g[0]
        merged_text_parts: list[str] = []
        merged_spans: list[dict[str, Any]] = []
        for k, ln in enumerate(g):
            if k > 0:
                merged_text_parts.append(" ")
                merged_spans.append({"text": " ", "size": first["size"], "flags": 0,
                                     "bbox": (0, 0, 0, 0), "origin": (0, 0)})
            merged_text_parts.append(ln["text"])
            merged_spans.extend(ln["spans"])
        x0 = min(ln["bbox"][0] for ln in g)
        y0 = min(ln["bbox"][1] for ln in g)
        x1 = max(ln["bbox"][2] for ln in g)
        y1 = max(ln["bbox"][3] for ln in g)
        merged_col.append({
            "text": "".join(merged_text_parts),
            "bbox": (x0, y0, x1, y1),
            "size": first["size"],
            "bold": first["bold"],
            "spans": merged_spans,
            "dir": first["dir"],
            "_glossary": gi in glossary_rows,
        })
    return merged_col


def _detect_glossary_rows(groups: list[list[dict[str, Any]]], body_size: float) -> set[int]:
    """Return indices of groups that look like glossary/abbreviation rows.

    A glossary row is a group of >= 2 short bold tokens aligned vertically with
    other similar rows (>= 4 such rows total), with an X gap inside the row.
    The left key must be a short alphabetic/symbolic token (ER, KT, M/E) and
    must NOT be a pure multi-clause number (4, 5, 5.3) or a numbered paragraph.
    """
    if not groups:
        return set()
    candidates: list[int] = []
    for i, g in enumerate(groups):
        if len(g) < 2:
            continue
        if not all(ln.get("bold") for ln in g):
            continue
        if not all(len(ln["text"].strip()) <= 40 for ln in g):
            continue
        key = g[0]["text"].strip()
        if not _GLOSSARY_KEY_RE.match(key):
            continue
        if _CLAUSE_NUM_RE.match(key):
            continue
        # Require an X gap between tokens
        has_gap = False
        for a, b in zip(g, g[1:]):
            if b["bbox"][0] - a["bbox"][2] >= max(4.0, body_size * 0.4):
                has_gap = True
                break
        if has_gap:
            candidates.append(i)
    if len(candidates) >= 4:
        return set(candidates)
    return set()


def _mode_left(lines: list[dict[str, Any]], body_size: float) -> float:
    """Dominant body-text left X (mode of non-label body lines).

    Uses a 25th-percentile fallback so margin clause numbers (x0 ~ 61) never
    win over the hanging-indent body column (x0 ~ 103).
    """
    if not lines:
        return 0.0
    xs: list[float] = []
    for ln in lines:
        txt = ln["text"].strip()
        if not txt:
            continue
        # Skip label lines: pure clause numbers or very short tokens.
        if _CLAUSE_NUM_RE.match(txt) and len(txt) <= 8:
            continue
        if _alpha_count(txt) < 4:
            continue
        xs.append(round(ln["bbox"][0], 1))
    if not xs:
        xs = [round(ln["bbox"][0], 1) for ln in lines]
    if not xs:
        return 0.0
    cnt = Counter(xs)
    top = cnt.most_common(1)[0][0]
    # If the mode is a very small cluster (margin labels), fall back to the
    # 25th percentile of sorted X positions.
    if cnt[top] < max(2, len(xs) // 4):
        xs_sorted = sorted(xs)
        return xs_sorted[max(0, len(xs_sorted) // 4)]
    return top


# ---------- Per-page structure extraction ----------

def _extract_page_structure(page: Any, idx: int, stats: dict[str, Any],
                            toc_map: dict[int, list[tuple[int, str]]],
                            figures: list[tuple[Any, str]] | None = None) -> str:
    """Extract one clean page into unwrapped Markdown with headings/footnotes.

    ``figures`` are ``(bbox, markdown line)`` pairs placed at their height.
    """
    ph = float(page.rect.height or 1.0)
    pw = float(page.rect.width or 1.0)
    body_size = float(stats.get("body_size") or 0.0)
    line_gap = float(stats.get("line_gap") or 0.0)
    if body_size <= 0:
        body_size = 10.0
    if line_gap <= 0:
        line_gap = body_size * 0.35
    page_body_sizes = stats.get("page_body_sizes") or {}
    page_body_size = float(page_body_sizes.get(idx, body_size) or body_size)

    try:
        d = page.get_text("dict")
    except Exception:
        return ""

    sep_ys = _detect_separator_rules(page)
    sep_min_y = min(sep_ys) if sep_ys else None

    # Gather all lines with metadata
    all_lines: list[dict[str, Any]] = []
    for blk in d.get("blocks", []) or []:
        if blk.get("type", 0) != 0:
            continue
        for line in blk.get("lines", []) or []:
            txt = _line_text(line)
            if not txt.strip():
                continue
            bbox = line.get("bbox") or (0, 0, 0, 0)
            all_lines.append({
                "text": txt,
                "bbox": (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
                "size": _line_size(line),
                "bold": _line_bold(line),
                "spans": line.get("spans", []) or [],
                "dir": line.get("dir", (1, 0)),
            })

    if not all_lines:
        return ""

    # Strip running headers/footers and page numbers.
    # NEVER strip a line taller than max(body_size, page_body_size) * 1.08.
    strip_limit = max(body_size, page_body_size) * 1.08
    body_lines: list[dict[str, Any]] = []
    for ln in all_lines:
        txt = ln["text"].strip()
        x0, y0, x1, y1 = ln["bbox"]
        sz = ln["size"] or body_size
        in_edge = (y0 < ph * 0.12) or (y1 > ph * 0.88)
        if in_edge and _is_pageno_line(txt):
            continue
        if in_edge and sz <= max(body_size, page_body_size) * 1.03:
            if _is_running_line(txt, y0, y1, ph, stats, page_body_size):
                continue
        body_lines.append(ln)

    # Bottom-up footnote zone detection (works even when drawings == 0).
    # Compare against page_body_size (not global body_size) so 8.0-8.5pt
    # footnotes on pages whose body is 9.5pt are still captured.
    body_lines.sort(key=lambda x: (x["bbox"][1], x["bbox"][0]))
    fn_start = len(body_lines)
    if sep_min_y is not None:
        for i, ln in enumerate(body_lines):
            if ln["bbox"][1] >= sep_min_y - 1.0:
                fn_start = i
                break
    else:
        # Contiguous bottom small-font zone: size <= page_body_size * 0.93 and
        # y0 >= ph * 0.38. Allow up to 3 short bridge lines (sub-bullets like
        # "- 22. Mai 1990" or "- - damalige...") inside the footnote block.
        i = len(body_lines) - 1
        bridge_budget = 3
        while i >= 0:
            ln = body_lines[i]
            sz = ln["size"] or page_body_size
            y0 = ln["bbox"][1]
            txt = ln["text"].strip()
            is_small = sz <= page_body_size * 0.93 and y0 >= ph * 0.38
            is_bare_marker = (
                _BARE_NUM_RE.match(txt) is not None
                and sz <= page_body_size * 0.94
                and (ln["bbox"][2] - ln["bbox"][0]) < 28.0
            )
            is_bridge = (
                bridge_budget > 0
                and sz <= page_body_size * 0.94
                and y0 >= ph * 0.38
                and len(txt) <= 60
            )
            if is_small or is_bare_marker:
                i -= 1
                continue
            if is_bridge:
                bridge_budget -= 1
                i -= 1
                continue
            break
        fn_start = i + 1

    footnote_lines: list[dict[str, Any]] = []
    if fn_start < len(body_lines):
        candidate_fn = body_lines[fn_start:]
        # Validate: page must have a separator, an inline superscript [N] in
        # the body, OR at least one genuine small-font numbered note line
        # starting 1..99 (size <= page_body_size * 0.93, y0 >= ph * 0.40).
        has_marker = False
        for ln in candidate_fn:
            txt = ln["text"].strip()
            sz = ln["size"] or page_body_size
            y0 = ln["bbox"][1]
            m = _NOTE_MARK_RE.match(txt)
            if m:
                num_str = m.group(1) or m.group(2) or m.group(3) or ""
                if num_str.isdigit():
                    try:
                        num = int(num_str)
                    except Exception:
                        num = 0
                    if 1 <= num <= 99 and sz <= page_body_size * 0.93 and y0 >= ph * 0.40:
                        has_marker = True
                        break
                else:
                    has_marker = True
                    break
            if _BARE_NUM_RE.match(txt) and (ln["bbox"][2] - ln["bbox"][0]) < 28.0:
                try:
                    num = int(txt)
                except Exception:
                    num = 0
                if 1 <= num <= 99 and sz <= page_body_size * 0.93 and y0 >= ph * 0.40:
                    has_marker = True
                    break
        if not has_marker and sep_min_y is not None:
            has_marker = True
        if not has_marker:
            # Check for inline superscript markers in body lines
            for ln in body_lines[:fn_start]:
                for sp in ln.get("spans", []) or []:
                    stxt = str(sp.get("text") or "").strip()
                    if _looks_like_note_marker(stxt):
                        has_marker = True
                        break
                if has_marker:
                    break
        if has_marker:
            footnote_lines = candidate_fn
            body_lines = body_lines[:fn_start]

    # Group footnotes by marker (bare standalone number lines start a new note).
    # Wrapped continuation lines (including "- 22. Mai 1990" sub-bullets) are
    # joined into ONE unwrapped footnote string per marker.
    #
    # CRITICAL ORDER: check _BARE_NUM_RE / _NOTE_MARK_RE BEFORE _is_pageno_line,
    # otherwise bare "1".."9" note markers get discarded as page numbers.
    #
    # Date guard: reject numeric note marker if `rest` starts with a month name
    # ("22. Mai 1990") OR if cur_marker is active and num > prev_num + 5
    # (impossible jump like 1 -> 22 mid-sentence "den\n22. Mai 1990").
    footnotes: list[tuple[str, str]] = []
    cur_marker: str | None = None
    cur_text: list[str] = []
    prev_num: int = 0
    # Group close-Y footnote lines first so multi-column footnote rows merge
    # left-to-right before marker parsing.
    fn_groups = _group_close_y_lines(footnote_lines, page_body_size)
    fn_ordered: list[dict[str, Any]] = []
    for g in fn_groups:
        if len(g) == 1:
            fn_ordered.append(g[0])
            continue
        first = g[0]
        merged_text_parts: list[str] = []
        merged_spans: list[dict[str, Any]] = []
        for k, ln in enumerate(g):
            if k > 0:
                merged_text_parts.append(" ")
                merged_spans.append({"text": " ", "size": first["size"], "flags": 0,
                                     "bbox": (0, 0, 0, 0), "origin": (0, 0)})
            merged_text_parts.append(ln["text"])
            merged_spans.extend(ln["spans"])
        x0 = min(ln["bbox"][0] for ln in g)
        y0 = min(ln["bbox"][1] for ln in g)
        x1 = max(ln["bbox"][2] for ln in g)
        y1 = max(ln["bbox"][3] for ln in g)
        fn_ordered.append({
            "text": "".join(merged_text_parts),
            "bbox": (x0, y0, x1, y1),
            "size": first["size"],
            "bold": first["bold"],
            "spans": merged_spans,
            "dir": first["dir"],
        })

    for ln in fn_ordered:
        txt = ln["text"].strip()
        if not txt:
            continue
        # NOTE: do NOT discard bare numeric lines here — they are note markers.
        # Only discard genuine page-number-looking lines that are NOT bare
        # 1..99 markers and NOT note-mark lines.
        is_bare_num = _BARE_NUM_RE.match(txt) is not None
        is_note_mark = _NOTE_MARK_RE.match(txt) is not None
        if not is_bare_num and not is_note_mark:
            if _is_pageno_line(txt):
                continue
            if _is_running_line(txt, ln["bbox"][1], ln["bbox"][3], ph, stats, page_body_size):
                continue
        m = _NOTE_MARK_RE.match(txt)
        started_new = False
        if m:
            num_str = m.group(1) or m.group(2) or m.group(3) or ""
            rest = (m.group(5) or "").strip()
            if num_str.isdigit():
                try:
                    num = int(num_str)
                except Exception:
                    num = 0
                # Date guard: "22. Mai 1990" -> reject as marker.
                is_date = bool(_MONTH_RE.match(rest))
                # Impossible-jump guard: mid-sentence "den\n22. Mai 1990"
                # where cur_marker is active and 22 >> prev_num + 5.
                is_jump = (cur_marker is not None and prev_num > 0
                           and num > prev_num + 5)
                if 1 <= num <= 99 and not is_date and not is_jump:
                    if cur_marker is not None:
                        footnotes.append((cur_marker, " ".join(cur_text).strip()))
                    cur_marker = num_str.strip()
                    cur_text = [rest] if rest else []
                    prev_num = num
                    started_new = True
            else:
                # Symbol marker (*, †, ‡, ①)
                if cur_marker is not None:
                    footnotes.append((cur_marker, " ".join(cur_text).strip()))
                cur_marker = (m.group(4) or "").strip()
                cur_text = [rest] if rest else []
                started_new = True
        if started_new:
            continue
        # Bare numeric line: start a new note if it's a plausible marker.
        if is_bare_num and not m:
            try:
                num = int(txt)
            except Exception:
                num = 0
            is_jump = (cur_marker is not None and prev_num > 0
                       and num > prev_num + 5)
            if 1 <= num <= 99 and not is_jump:
                if cur_marker is not None:
                    footnotes.append((cur_marker, " ".join(cur_text).strip()))
                cur_marker = str(num)
                cur_text = []
                prev_num = num
                continue
        if cur_marker is not None:
            # Strip a leading "- " / "- - " sub-bullet marker; keep the text.
            cont = re.sub(r"^[-–—]\s*(?:[-–—]\s*)?", "", txt).strip()
            if cont:
                cur_text.append(cont)
    if cur_marker is not None:
        footnotes.append((cur_marker, " ".join(cur_text).strip()))

    # Join wrapped continuation fragments inside each footnote using
    # _join_wrapped so "wei-" + "tere" -> "weitere" (not "wei- tere").
    joined_footnotes: list[tuple[str, str]] = []
    for marker, raw in footnotes:
        if not raw:
            continue
        # Split on the spaces we inserted between fragments; re-join with
        # _join_wrapped to handle hyphenation and CJK correctly.
        frags = raw.split(" ")
        joined = frags[0] if frags else ""
        for frag in frags[1:]:
            if not frag:
                continue
            joined = _join_wrapped(joined, frag)
        joined_footnotes.append((marker, joined.strip()))
    footnotes = joined_footnotes

    # Detect two-column layout on body lines
    two_col, center = _detect_two_columns(body_lines, pw, body_size)

    def _is_full_width(ln: dict[str, Any]) -> bool:
        x0, _, x1, _ = ln["bbox"]
        return (x1 - x0) >= pw * 0.72

    banners: list[dict[str, Any]] = []
    col_lines: list[dict[str, Any]] = []
    if two_col:
        for ln in body_lines:
            if _is_full_width(ln):
                banners.append(ln)
            else:
                col_lines.append(ln)
    else:
        col_lines = list(body_lines)

    banners.sort(key=lambda x: (x["bbox"][1], x["bbox"][0]))
    left: list[dict[str, Any]] = []
    right: list[dict[str, Any]] = []
    glossary_group_indices: set[int] = set()
    if two_col:
        left = [ln for ln in col_lines if (ln["bbox"][0] + ln["bbox"][2]) / 2.0 < center]
        right = [ln for ln in col_lines if (ln["bbox"][0] + ln["bbox"][2]) / 2.0 >= center]
        left.sort(key=lambda x: (x["bbox"][1], x["bbox"][0]))
        right.sort(key=lambda x: (x["bbox"][1], x["bbox"][0]))
        # Justified narrow columns have gaps wide enough for the extractor to cut
        # one row into several pieces; each piece used to become a paragraph.
        left = _merge_rows(_group_close_y_lines(left, body_size))
        right = _merge_rows(_group_close_y_lines(right, body_size))
    else:
        # Group close-Y lines left-to-right so TOC rows and clause-number rows
        # merge on ONE line in reading order.
        groups = _group_close_y_lines(col_lines, body_size)
        glossary_group_indices = _detect_glossary_rows(groups, body_size)
        col_lines = _merge_rows(groups, glossary_group_indices)

    # Merge banners into the ordered stream by Y band
    ordered: list[dict[str, Any]] = []
    if banners and two_col:
        emitted_left: set[int] = set()
        emitted_right: set[int] = set()
        for b in banners:
            by = b["bbox"][1]
            for li, ln in enumerate(left):
                if li in emitted_left:
                    continue
                if ln["bbox"][1] < by:
                    ordered.append(ln)
                    emitted_left.add(li)
            for ri, ln in enumerate(right):
                if ri in emitted_right:
                    continue
                if ln["bbox"][1] < by:
                    ordered.append(ln)
                    emitted_right.add(ri)
            ordered.append(b)
        for li, ln in enumerate(left):
            if li not in emitted_left:
                ordered.append(ln)
        for ri, ln in enumerate(right):
            if ri not in emitted_right:
                ordered.append(ln)
    elif two_col:
        # No full-width line on the page: read the left column, then the right.
        ordered = left + right
    else:
        ordered.extend(col_lines)
        if banners:
            ordered = banners + ordered

    # Fold adjacent micro-line superscripts onto preceding prose lines
    def _fold_micro_superscripts(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not lines:
            return lines
        out: list[dict[str, Any]] = []
        for ln in lines:
            txt = ln["text"].strip()
            sz = ln["size"] or body_size
            is_micro = (
                len(txt) <= 5
                and _SUPER_MARK_RE.match(txt) is not None
                and sz <= body_size * 0.78
            )
            if is_micro and out:
                prev = out[-1]
                px0, py0, px1, py1 = prev["bbox"]
                sx0, sy0, sx1, sy1 = ln["bbox"]
                if (sx0 >= px1 - 4.0
                        and sx0 <= px1 + body_size * 2.0
                        and sy1 <= py1 - 0.5
                        and sy0 >= py0 - body_size * 0.6):
                    marker = txt
                    new_spans = list(prev["spans"])
                    new_spans.append({
                        "text": f"[^p{idx + 1}_{marker}]",
                        "size": sz,
                        "flags": 1,
                        "bbox": ln["bbox"],
                        "origin": (0, 0),
                    })
                    prev["spans"] = new_spans
                    prev["text"] = prev["text"] + f"[^p{idx + 1}_{marker}]"
                    continue
            out.append(ln)
        return out

    ordered = _fold_micro_superscripts(ordered)

    # Slot each figure before the first line below its top edge, staying in the
    # figure's own column on a two-column page.
    for fig_box, fig_line in reversed(figures or []):
        fx = (fig_box[0] + fig_box[2]) / 2.0
        wide = (fig_box[2] - fig_box[0]) >= pw * 0.6
        pos = None
        last_same = -1
        for oi, ln in enumerate(ordered):
            bx0, by0, bx1, _by1 = ln["bbox"]
            same = (not two_col or wide
                    or ((bx0 + bx1) / 2.0 < center) == (fx < center))
            if not same:
                continue
            last_same = oi
            if by0 >= fig_box[1]:
                pos = oi
                break
        ordered.insert(pos if pos is not None else last_same + 1,
                       {"_figure": fig_line, "text": fig_line, "bbox": tuple(fig_box)[:4]})

    # Now unwrap into paragraphs / headings / lists
    toc_entries = toc_map.get(idx + 1, [])
    toc_norms = {norm for _, norm in toc_entries}
    toc_levels = {norm: lvl for lvl, norm in toc_entries}

    out_blocks: list[str] = []
    cur_para: list[str] = []
    prev_line: dict[str, Any] | None = None
    prev_was_heading = False

    held_figures: list[str] = []  # met mid-paragraph: shown right after it

    def _flush_para() -> None:
        nonlocal cur_para, prev_line
        if cur_para:
            joined = cur_para[0]
            for frag in cur_para[1:]:
                joined = _join_wrapped(joined, frag)
            out_blocks.append(joined.strip())
            cur_para = []
        out_blocks.extend(held_figures)
        held_figures.clear()
        prev_line = None

    col_left_support: dict[str, int] = {"L": 0, "R": 0, "S": 0}
    if two_col:
        col_left_support["L"] = len(left)
        col_left_support["R"] = len(right)
    else:
        col_left_support["S"] = len(col_lines)

    def _col_key(ln: dict[str, Any]) -> str:
        if not two_col:
            return "S"
        cx = (ln["bbox"][0] + ln["bbox"][2]) / 2.0
        return "L" if cx < center else "R"

    def _col_bounds(key: str) -> tuple[float, float]:
        if key == "L":
            xs0 = [ln["bbox"][0] for ln in left]
            xs1 = [ln["bbox"][2] for ln in left]
        elif key == "R":
            xs0 = [ln["bbox"][0] for ln in right]
            xs1 = [ln["bbox"][2] for ln in right]
        else:
            xs0 = [ln["bbox"][0] for ln in col_lines]
            xs1 = [ln["bbox"][2] for ln in col_lines]
        if not xs0:
            return 0.0, pw
        return min(xs0), max(xs1)

    # Dominant body left X per column (mode of non-label body lines).
    dom_left: dict[str, float] = {}
    if two_col:
        dom_left["L"] = _mode_left(left, body_size)
        dom_left["R"] = _mode_left(right, body_size)
    else:
        dom_left["S"] = _mode_left(col_lines, body_size)

    def _render_line(ln: dict[str, Any]) -> str:
        spans = ln["spans"]
        if not spans:
            return ln["text"]
        reg_size = ln["size"] or body_size
        bbox = ln["bbox"]
        line_mid = (bbox[1] + bbox[3]) / 2.0
        reg_y1 = float(bbox[3])
        reg_origin_y: float | None = None
        best_sz = -1.0
        for sp in spans:
            stxt = str(sp.get("text") or "")
            if not stxt.strip():
                continue
            sz = float(sp.get("size") or 0.0)
            if sz > best_sz:
                best_sz = sz
                origin = sp.get("origin") or (0, 0)
                try:
                    reg_origin_y = float(origin[1])
                except Exception:
                    reg_origin_y = None
        parts: list[str] = []
        for sp in spans:
            stxt = str(sp.get("text") or "")
            if not stxt:
                continue
            if _is_superscript_span(sp, reg_size, line_mid, reg_y1=reg_y1, reg_origin_y=reg_origin_y):
                marker = stxt.strip()
                if _looks_like_note_marker(marker):
                    parts.append(f"[^p{idx + 1}_{marker}]")
                    continue
            parts.append(stxt)
        return "".join(parts)

    for ln in ordered:
        if ln.get("_figure"):
            if cur_para and not _ends_terminal(cur_para[-1]):
                held_figures.append(ln["_figure"])
            else:
                _flush_para()
                out_blocks.append(ln["_figure"])
            continue
        txt_raw = ln["text"].strip()
        if not txt_raw:
            continue
        rendered = _render_line(ln)
        if not rendered.strip():
            continue
        x0, y0, x1, y1 = ln["bbox"]
        size = ln["size"] or body_size
        bold = ln["bold"]
        col_key = _col_key(ln)
        col_left, col_right = _col_bounds(col_key)
        col_width = max(1.0, col_right - col_left)
        body_x0 = dom_left.get(col_key, col_left)

        # Glossary rows: render as plain readable "KEY：value" lines, NOT headings.
        if ln.get("_glossary"):
            _flush_para()
            parts = [p.strip() for p in rendered.split(" ") if p.strip()]
            if len(parts) >= 2:
                abbr = parts[0]
                full = " ".join(parts[1:])
                out_blocks.append(f"{abbr}：{full}")
            else:
                out_blocks.append(rendered.strip())
            prev_line = ln
            prev_was_heading = False
            continue

        # Heading detection
        norm = _norm_heading(txt_raw)
        heading_level = 0
        if norm and norm in toc_norms:
            heading_level = 1 if toc_levels.get(norm, 1) <= 1 else 2
        elif body_size > 0 and size >= body_size * 1.45:
            heading_level = 1
        elif body_size > 0 and size >= body_size * 1.22:
            heading_level = 2
        elif (bold and len(txt_raw) <= 55 and not _ends_terminal(txt_raw)
              and not _LIST_RE.match(txt_raw)
              and not txt_raw.endswith("-")
              and not txt_raw.endswith(",")
              and not txt_raw.endswith(";")
              and (x1 - x0) < col_width * 0.58):
            # Bold fallback: require clean separation above/below. Never treat
            # the first body line of a page as a heading (prev_line is None).
            # Also require prev_line to end with terminal punctuation (unless
            # the line is significantly larger than body text).
            separated = False
            if prev_line is not None:
                gap_above = y0 - prev_line["bbox"][3]
                if gap_above > line_gap * 1.35:
                    separated = True
            prev_ok = False
            if prev_line is None:
                prev_ok = size > body_size * 1.05
            else:
                prev_ok = _ends_terminal(prev_line["text"])
            first_word = txt_raw.split()[0].lower() if txt_raw.split() else ""
            bad_continuation = first_word in {
                "die", "der", "und", "of", "and", "the", "den", "dem", "des",
                "ein", "eine", "einer", "eines", "in", "im", "zu", "zur", "zum",
                "mit", "von", "vom", "auf", "für", "als", "bei", "aus", "nach",
            }
            if separated and prev_ok and not bad_continuation:
                heading_level = 2

        # Reject pure clause numbers (e.g. "2.1", "2.2") from becoming headings
        if heading_level > 0 and _CLAUSE_NUM_RE.match(txt_raw) and len(txt_raw) <= 8:
            heading_level = 0

        if heading_level > 0:
            _flush_para()
            prefix = "# " if heading_level == 1 else "## "
            out_blocks.append(prefix + rendered.strip())
            prev_line = ln
            prev_was_heading = True
            continue

        # List detection
        if _LIST_RE.match(txt_raw):
            _flush_para()
            out_blocks.append("- " + rendered.strip())
            prev_line = ln
            prev_was_heading = False
            continue

        # Paragraph continuation logic (hanging-indent aware).
        new_para = False
        if not cur_para:
            new_para = True
        else:
            prev = prev_line
            if prev is None:
                new_para = True
            else:
                gap = y0 - prev["bbox"][3]
                prev_body_x0 = dom_left.get(_col_key(prev), body_x0)
                # Margin clause number at left margin forces a NEW paragraph.
                m_clause = _MARGIN_CLAUSE_RE.match(txt_raw)
                is_margin_clause = bool(m_clause) and x0 < body_x0 - 8.0
                if is_margin_clause:
                    new_para = True
                elif gap > max(4.0, line_gap * 1.45):
                    new_para = True
                elif prev_was_heading:
                    new_para = True
                elif _col_key(prev) != col_key:
                    new_para = True
                elif abs(x0 - prev_body_x0) <= 5.0:
                    # Aligned on the same hanging left margin (~103): join.
                    new_para = False
                elif prev["text"].rstrip().endswith("-"):
                    # Hyphenation: join (Eintra- -> gungen).
                    new_para = False
                elif (prev["bbox"][2] >= col_right - max(28.0, size * 2.8)
                      and not _ends_terminal(prev["text"])):
                    # Prev line reached the right margin without terminal
                    # punctuation: it's a wrapped continuation.
                    new_para = False
                elif col_left_support.get(col_key, 0) >= 2 and (x0 - body_x0) >= max(10.0, body_size * 0.9):
                    new_para = True
                elif (prev["bbox"][2] < col_right - max(30.0, body_size * 2.8)
                      and _ends_terminal(prev["text"])):
                    new_para = True
                if not new_para and (prev["bbox"][0] - x0) > max(30.0, body_size * 2.5):
                    new_para = True

        if new_para:
            _flush_para()
            cur_para = [rendered.strip()]
        else:
            cur_para.append(rendered.strip())
        prev_line = ln
        prev_was_heading = False

    # Flush trailing paragraph. No sentinel: cross-page merge is decided by
    # the caller inspecting terminal punctuation of the last block.
    if cur_para:
        joined = cur_para[0]
        for frag in cur_para[1:]:
            joined = _join_wrapped(joined, frag)
        joined = joined.strip()
        # A sentence that runs on to the next page must stay the last block, or
        # the caller cannot join it: its figures go in front.
        if held_figures and not _ends_terminal(joined):
            out_blocks.extend(held_figures)
            held_figures.clear()
        if joined:
            out_blocks.append(joined)
        cur_para = []
    out_blocks.extend(held_figures)

    # Append footnotes at bottom
    for marker, note_text in footnotes:
        if not note_text:
            continue
        out_blocks.append(f"[^p{idx + 1}_{marker}] {note_text}")

    return "\n\n".join(b for b in out_blocks if b.strip())


# ---------- Public entry point ----------

def extract_structured_pages(pdf_path: Path, page_indices: list[int],
                             clean_fn: Callable[[str], bool],
                             figures_fn: Callable[[Any, int], list[tuple[Any, str]]] | None = None,
                             ) -> dict[int, str]:
    """Extract structured Markdown text for the given pages.

    Only pages whose raw text passes ``clean_fn`` and whose PUA/replacement-char
    ratio is below 0.15 are accepted. Returns ``{page_index: markdown}``.
    """
    import pymupdf as fitz  # lazy import: never fails on mobile

    out: dict[int, str] = {}
    with fitz.open(str(pdf_path)) as doc:
        clean_pages: list[int] = []
        for idx in page_indices:
            if not (0 <= idx < len(doc)):
                continue
            try:
                txt = doc[idx].get_text("text") or ""
            except Exception:
                continue
            if clean_fn(txt) and _bad_char_ratio(txt) < 0.15:
                clean_pages.append(idx)
        if not clean_pages:
            return out

        try:
            raw_toc = doc.get_toc(simple=True) or []
        except Exception:
            raw_toc = []
        toc_entries: list[tuple[int, str, int]] = []
        for entry in raw_toc:
            try:
                lvl, ttl, pg = int(entry[0]), str(entry[1] or ""), int(entry[2])
            except Exception:
                continue
            if pg > 0 and ttl.strip():
                toc_entries.append((lvl, ttl, pg))

        delta = _detect_toc_offset(doc, toc_entries, clean_pages)
        toc_map: dict[int, list[tuple[int, str]]] = {}
        toc_titles: set[str] = set()
        for lvl, ttl, pg in toc_entries:
            phys = pg + delta
            if phys <= 0:
                continue
            n = _norm_heading(ttl)
            if not n:
                continue
            toc_map.setdefault(phys, []).append((lvl, n))
            toc_titles.add(n)

        stats = _compute_body_stats(doc, clean_pages, toc_titles)
        for idx in clean_pages:
            try:
                page = doc[idx]
            except Exception:
                continue
            figs: list[tuple[Any, str]] = []
            if figures_fn is not None:
                try:
                    figs = figures_fn(page, idx)
                except Exception:
                    figs = []  # a figure problem must not cost the page its text
            try:
                md = _extract_page_structure(page, idx, stats, toc_map, figs)
            except Exception:
                md = ""
            if md.strip():
                out[idx] = md.strip()
    return out
