"""M8.3 脚注审计与匹配（保守策略）。

不删除未匹配注释；输出 `notes_audit.json`，并把确认的匹配写回 structure.json。
匹配依据：
- 注释文本开头的标记（* ° " ' 数字/罗马/字母）；
- 同页正文末尾的标记；
- 单条注释页的符号标记；
- 多注释页按顺序/编号匹配；
- 数字标记必须精确匹配，避免把页码/年代当脚注。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

_MARKER = re.compile(
    r"^\s*(?:[\[\(（]\s*(?P<bracket>[0-9]{1,3}|[①-⑳])\s*[\]\)）]|"
    r"(?P<sym>[①-⑳]|\*{1,3}(?!\*)|[°\"'′†‡])|"
    r"(?P<plain>[0-9]{1,3}|[ivxlcdmIVXLCDM]{1,6}|[A-Za-z])"
    r"(?=[.)、:：\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef“”‘’\"'\[\(（\]\)）]|$))\s*[.)、:：]?\s*")
_TRAILING = re.compile(
    r"(?:\[[0-9]{1,3}\]|[\(（]\s*[0-9]{1,3}\s*[\)）]|[①-⑳]|[¹²³⁴⁵⁶⁷⁸⁹⁰]|"
    r"\*{1,3}(?!\*)|[°\"'′†‡]|[0-9]{1,3})\s*$")
_CANDIDATE_RE = re.compile(
    r"\[[0-9]{1,3}\]|[\(（]\s*[0-9]{1,3}\s*[\)）]|[①-⑳]|[¹²³⁴⁵⁶⁷⁸⁹⁰]|"
    r"\*{1,3}(?!\*)|[°\"'′†‡]")
_SYMBOLS = set("*°\"'′†‡")
_NOTE_SYMBOLS = {"*", "**", "***", "°", "†", "‡"}
_UNIT_SUFFIX_RE = re.compile(
    r"^\s*(?:[页頁年月日世纪卷册章节版条号多余餘万萬千百亿]|公[升顷亩里斤]|厘米|毫米|至\s*\d)")
_IMPLIED_SYMBOL_NOTE_RE = re.compile(r"^\s*参看(?:第\s*[0-9一二三四五六七八九十百]+|《)")


def _marker(text: str) -> str:
    raw = text or ""
    match = _MARKER.match(raw)
    if not match:
        return ""
    value = match.group("bracket") or match.group("sym") or match.group("plain") or ""
    if value.isalpha() and len(value) > 1:
        return ""
    if value.isdigit() and not match.group("bracket"):
        if _UNIT_SUFFIX_RE.match(raw[match.end():]):
            return ""
    return value


def _normalize_candidate_marker(raw: str) -> str:
    marker = raw.strip("[]()（） ")
    return marker.translate(str.maketrans("¹²³⁴⁵⁶⁷⁸⁹⁰", "1234567890"))


def _candidates(text: str) -> list[str]:
    return [_normalize_candidate_marker(m.group(0))
            for m in _CANDIDATE_RE.finditer(text or "")]


def _track_of(marker: str) -> str:
    if not marker:
        return ""
    if all("①" <= ch <= "⑳" for ch in marker):
        return "circled"
    if marker in _NOTE_SYMBOLS or set(marker) <= {"*"}:
        return "symbol"
    if marker.isdigit():
        return "numeric"
    return ""


def _load(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _note_marker(note: dict) -> str:
    """Find the leading marker of this note without stealing from later notes."""
    for source in (note.get("original_text", ""), note.get("text", "")):
        marker = _marker(source)
        if marker:
            return marker
    lines = note.get("lines", []) or []
    if lines:
        marker = _marker(lines[0].get("text", ""))
        if marker:
            return marker
        for line in lines[1:]:
            lt = str(line.get("text", "")).strip()
            match = _MARKER.match(lt)
            if match and match.end() == len(lt):
                marker = _marker(lt)
                if marker:
                    return marker
    stored = str(note.get("marker", ""))
    if stored and not re.fullmatch(r"n\d+", stored):
        return stored
    return ""


def _effective_block_type(block: dict) -> str:
    btype = str(block.get("type") or "")
    if btype in ("header", "footer"):
        clean = str(block.get("text") or "").replace("\n", "").strip()
        if len(clean) > 45 and any(p in clean for p in "，。；、：！？"):
            return "body"
    return btype


def _blocks_for_page(paragraph: dict, page_no: int) -> list[str]:
    """Return only the block_ids of `paragraph` that actually live on `page_no`."""
    block_ids = [str(bid) for bid in (paragraph.get("block_ids") or [])]
    source_pages = paragraph.get("source_pages") or []
    if len(source_pages) == len(block_ids) and source_pages:
        return [bid for bid, pg in zip(block_ids, source_pages)
                if int(pg or 0) == page_no]
    sp = int(paragraph.get("page_start", 0) or 0)
    ep = int(paragraph.get("page_end", sp) or sp)
    if sp < ep and len(block_ids) >= 2:
        if page_no == sp:
            return block_ids[:-1]
        if page_no == ep:
            return [block_ids[-1]]
    return block_ids


def _page_candidates(page_no: int, document: dict, paragraphs: list[dict]) -> list[dict]:
    page = next((item for item in document.get("pages", [])
                 if int(item.get("pdf_index", -1)) + 1 == page_no), None)
    if page is None:
        return []
    page_blocks = {str(block.get("id")): block for block in page.get("blocks", [])}
    candidates: list[dict] = []
    seen_anchors: set[str] = set()
    for paragraph in paragraphs:
        start_page = int(paragraph.get("page_start", 0) or 0)
        end_page = int(paragraph.get("page_end", start_page) or start_page)
        if not (start_page <= page_no <= end_page):
            continue
        if paragraph.get("type") not in ("body", "heading"):
            continue
        for block_id in _blocks_for_page(paragraph, page_no):
            block = page_blocks.get(str(block_id))
            if block is None or _effective_block_type(block) not in ("body", "heading"):
                continue
            # Strictly page-local: never fall back to paragraph.text from other pages.
            text = str(block.get("text") or "")
            for match in _CANDIDATE_RE.finditer(text):
                marker = _normalize_candidate_marker(match.group(0))
                anchor_id = f"anc-L{page_no:04d}-{block_id}-{match.start()}"
                if anchor_id in seen_anchors:
                    continue
                seen_anchors.add(anchor_id)
                left = text[max(0, match.start() - 60):match.start()]
                right = text[match.end():min(len(text), match.end() + 35)]
                window = f"{left}【{match.group(0)}】{right}"
                before_stripped = text[:match.start()].rstrip()
                before = before_stripped[-1] if before_stripped else ""
                is_start_symbol = (not before_stripped) and (marker in _NOTE_SYMBOLS)
                candidates.append({
                    "anchor_id": anchor_id,
                    "marker": marker,
                    "block_id": str(block_id),
                    "paragraph_id": paragraph.get("id", ""),
                    "chapter_id": paragraph.get("chapter_id", ""),
                    "page": page_no,
                    "page_start": start_page,
                    "page_end": end_page,
                    "char_start": match.start(),
                    "char_end": match.end(),
                    "left_context": left[-35:],
                    "right_context": right[:25],
                    "text": window,
                    "tail": match.start() >= max(0, len(text) - 120),
                    "strong": is_start_symbol or (before in "。！？.!?；;：:、,，\"'”’）)]—"),
                    "virtual": False,
                })
    return candidates


def _virtual_sentence_candidates(page_no: int, document: dict,
                                 paragraphs: list[dict],
                                 note_marker: str,
                                 limit: int = 5) -> list[dict]:
    """Generate up to `limit` virtual sentence-end anchors on `page_no`."""
    page = next((item for item in document.get("pages", [])
                 if int(item.get("pdf_index", -1)) + 1 == page_no), None)
    if page is None:
        return []
    page_blocks = {str(block.get("id")): block for block in page.get("blocks", [])}
    label = note_marker or "*"
    virtuals: list[dict] = []
    for paragraph in paragraphs:
        start_page = int(paragraph.get("page_start", 0) or 0)
        end_page = int(paragraph.get("page_end", start_page) or start_page)
        if not (start_page <= page_no <= end_page):
            continue
        if paragraph.get("type") not in ("body", "heading"):
            continue
        for block_id in _blocks_for_page(paragraph, page_no):
            block = page_blocks.get(str(block_id))
            if block is None or block.get("type") not in ("body", "heading"):
                continue
            text = str(block.get("text") or "")
            if not text.strip():
                continue
            positions = [m.end() for m in re.finditer(r"[。！？；]", text)]
            if not positions:
                positions = [len(text)]
            for pos in positions:
                left = text[max(0, pos - 60):pos]
                right = text[pos:min(len(text), pos + 35)]
                virtuals.append({
                    "anchor_id": f"vanc-L{page_no:04d}-{block_id}-{pos}",
                    "marker": note_marker or "?",
                    "block_id": str(block_id),
                    "paragraph_id": paragraph.get("id", ""),
                    "chapter_id": paragraph.get("chapter_id", ""),
                    "page": page_no,
                    "page_start": start_page,
                    "page_end": end_page,
                    "char_start": pos,
                    "char_end": pos,
                    "left_context": left[-35:],
                    "right_context": right[:25],
                    "text": f"{left}【?{label}】{right}",
                    "tail": True,
                    "strong": True,
                    "virtual": True,
                })
                if len(virtuals) >= limit:
                    return virtuals
    return virtuals



def audit_notes(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    structure = _load(project / "structure.json", {})
    document = _load(project / "document.json", {"pages": []})
    notes = structure.get("notes", [])
    paragraphs = structure.get("paragraphs", [])
    overrides = _load(project / "manual_overrides.json", {}).get("notes", [])
    block_to_paragraph: dict[int, dict[str, dict]] = {}
    for paragraph in paragraphs:
        page_key = int(paragraph.get("page_start", 0))
        for block_id in paragraph.get("block_ids", []):
            block_to_paragraph.setdefault(page_key, {})[block_id] = paragraph
    pages = {int(page.get("pdf_index", -1)): page for page in document.get("pages", [])}

    per_page: dict[int, list[dict]] = {}
    for note in notes:
        per_page.setdefault(int(note.get("page", 0)), []).append(note)

    page_cands_cache: dict[int, list[dict]] = {
        page_no: _page_candidates(page_no, document, paragraphs)
        for page_no in per_page
    }
    def _effective_track(n_obj: dict) -> str:
        mk = _note_marker(n_obj)
        tr = _track_of(mk)
        if tr:
            return tr
        if _IMPLIED_SYMBOL_NOTE_RE.match(str(n_obj.get("text") or "")):
            return "symbol"
        return ""

    # Pre-compute monotonic same-page track alignment for symbol/circled tracks.
    track_matches: dict[tuple[int, str], dict] = {}
    for page_no, page_notes in per_page.items():
        non_virtual = [c for c in page_cands_cache.get(page_no, []) if not c.get("virtual")]
        for track in ("symbol", "circled"):
            t_notes = [n for n in page_notes if _effective_track(n) == track]
            t_cands = [c for c in non_virtual if _track_of(c.get("marker", "")) == track]
            if not t_notes:
                continue
            chosen_cands: list[dict] | None = None
            if len(t_cands) == len(t_notes):
                chosen_cands = t_cands
            else:
                strong_cands = [c for c in t_cands if c.get("strong")]
                if len(strong_cands) == len(t_notes):
                    chosen_cands = strong_cands
            if chosen_cands is not None:
                for n_obj, c_obj in zip(t_notes, chosen_cands):
                    track_matches[(page_no, str(n_obj.get("id")))] = c_obj

    entries: list[dict] = []
    for note in notes:
        page_no = int(note.get("page", 0))
        page = pages.get(page_no - 1, {})
        note_marker = _note_marker(note)
        body_candidates = list(page_cands_cache.get(page_no, []))
        non_virtual = [c for c in body_candidates if not c.get("virtual")]

        same_page_notes = per_page.get(page_no, [])
        decision, matched, reasons, score = "unmatched", None, [], 0.0
        synthetic_marker = not note_marker or bool(re.fullmatch(r"n\d+", note_marker))
        # 1) exact marker match
        exact = [candidate for candidate in non_virtual
                 if note_marker and candidate["marker"] == note_marker
                 and (not note.get("chapter_id") or not candidate.get("chapter_id")
                      or candidate.get("chapter_id") == note.get("chapter_id"))]
        exact = list({candidate.get("anchor_id") or (candidate.get("paragraph_id"), candidate.get("marker")): candidate
                      for candidate in exact}.values())
        strong = [candidate for candidate in exact if candidate.get("strong")]
        same_page = [candidate for candidate in exact
                     if int(candidate.get("page_start", 0)) == page_no]
        same_page_strong = [candidate for candidate in strong
                            if int(candidate.get("page_start", 0)) == page_no]
        if len(same_page_strong) == 1:
            matched = same_page_strong[0]
            decision, score = "matched", 0.9
            reasons.append(f"标记 {note_marker} 精确匹配（本页标点后位置）")
        elif len(strong) == 1:
            matched = strong[0]
            decision, score = "matched", 0.9
            reasons.append(f"标记 {note_marker} 精确匹配（标点后位置）")
        elif len(same_page) == 1:
            matched = same_page[0]
            decision, score = "matched", 0.8
            reasons.append(f"标记 {note_marker} 精确匹配（本页唯一）")
        elif len(exact) == 1:
            matched = exact[0]
            decision, score = "matched", 0.9
            reasons.append(f"标记 {note_marker} 精确匹配")
        elif (page_no, str(note.get("id"))) in track_matches:
            matched = track_matches[(page_no, str(note.get("id")))]
            if not note_marker:
                note_marker = matched.get("marker", "")
            decision, score = "matched", 0.85
            reasons.append("同页同轨按阅读顺序一一对应")
        # 2) synthetic marker: if this page has exactly one strong symbol
        # paragraph, use it as a review-backed marker candidate (unless another
        # note on the same page already claims that exact marker).
        elif not note_marker:
            claimed_markers = {_note_marker(n) for n in same_page_notes if n is not note}
            strong = [candidate for candidate in non_virtual
                      if candidate.get("strong")
                      and candidate.get("marker") not in claimed_markers
                      and (candidate.get("marker") in _NOTE_SYMBOLS
                           or (len(same_page_notes) == 1
                               and candidate.get("marker") == "①"))]
            unique = {candidate.get("anchor_id") or (candidate["paragraph_id"], candidate["marker"]): candidate
                      for candidate in strong}
            if len(unique) == 1:
                matched = next(iter(unique.values()))
                note_marker = matched["marker"]
                decision, score = "matched", 0.55
                reasons.append("OCR marker 缺失，页面唯一强符号段落")
        # 2b) OCR marker error: a unique strong symbol can correct a wrong
        # symbol/letter marker (for example C -> * or ° -> *), unless another
        # note on the same page already claims that exact marker.
        elif (note_marker in _NOTE_SYMBOLS
              or (len(note_marker) == 1 and note_marker.isalpha())):
            claimed_markers = {_note_marker(n) for n in same_page_notes if n is not note}
            strong = [candidate for candidate in non_virtual
                      if candidate.get("strong")
                      and candidate.get("marker") not in claimed_markers
                      and candidate.get("marker") in _NOTE_SYMBOLS]
            unique = {candidate.get("anchor_id") or (candidate["paragraph_id"], candidate["marker"]): candidate
                      for candidate in strong}
            same_page = [candidate for candidate in strong
                         if int(candidate.get("page_start", 0)) == page_no]
            if len(unique) == 1 or len(same_page) == 1:
                matched = (same_page[0] if len(same_page) == 1
                           else next(iter(unique.values())))
                note_marker = matched["marker"]
                decision, score = "matched", 0.50
                reasons.append("OCR marker 错误，页面唯一强符号段落")
        # 3) single note page with a single symbol marker (OCR often swaps * / °)
        elif len(same_page_notes) == 1 and note_marker in _NOTE_SYMBOLS:
            unique_symbols = {
                candidate.get("anchor_id") or (candidate.get("paragraph_id", ""), candidate["marker"]): candidate
                for candidate in non_virtual
                if candidate["marker"] in _NOTE_SYMBOLS
            }
            if len(unique_symbols) == 1:
                matched = next(iter(unique_symbols.values()))
                decision, score = "matched", 0.6
                reasons.append("单条注释页，唯一符号候选（OCR 符号互换）")
        elif len(same_page_notes) == 1 and synthetic_marker:
            symbols = [candidate for candidate in non_virtual
                       if candidate["marker"] in _NOTE_SYMBOLS]
            if len(symbols) == 1:
                decision, score = "review_required", 0.30
                reasons.append("单条注释页，唯一符号标记但 marker 缺失，转审核")
        # 3) multiple notes: match by order when candidate count matches notes
        elif len(same_page_notes) > 1 and len(non_virtual) == len(same_page_notes):
            # Equal counts are not proof of a one-to-one mapping. Keep this as
            # a review candidate instead of creating a possibly false EPUB link.
            decision, score = "review_required", 0.25
            reasons.append("同页注释/标记数量一致，但无法证明一一对应，转审核")
        # 4) explicit human-confirmed project overrides
        if matched is None:
            for override in overrides:
                if int(override.get("page", 0)) != page_no:
                    continue
                if override.get("note_id") and override["note_id"] != note.get("id"):
                    continue
                phrase = str(override.get("body_contains", "")).strip().lower()
                if not phrase:
                    continue
                for paragraph in paragraphs:
                    start = int(paragraph.get("page_start", 0) or 0)
                    end = int(paragraph.get("page_end", start) or start)
                    if not (start <= page_no <= end):
                        continue
                    if paragraph.get("type") not in ("body", "heading"):
                        continue
                    if phrase in (paragraph.get("text") or "").lower():
                        block_ids = paragraph.get("block_ids") or []
                        matched = {"marker": override.get("marker", ""),
                                   "paragraph_id": paragraph.get("id", ""),
                                   "block_id": block_ids[0] if block_ids else ""}
                        decision, score = "matched", 0.95
                        reasons.append("人工确认覆盖：正文短语")
                        break
                if matched is not None:
                    break
        # 5) nested note-on-note (e.g. editor's * note annotating a term inside
        # an author's footnote on the same page or its cross-page continuation)
        lookup_sym = note_marker if note_marker in _NOTE_SYMBOLS else (
            "*" if _IMPLIED_SYMBOL_NOTE_RE.match(str(note.get("text") or "")) else "")
        if (matched is None and lookup_sym
                and not any(c.get("marker") == lookup_sym for c in non_virtual)):
            note_by_id = {str(n.get("id")): n for n in notes}
            for parent_entry in entries:
                if parent_entry.get("decision") != "matched":
                    continue
                p_note = note_by_id.get(str(parent_entry.get("note_id")), {})
                cont_pages = (p_note.get("provenance") or {}).get("continuation_pages", [])
                if parent_entry.get("page") != page_no and page_no not in cont_pages:
                    continue
                if lookup_sym in str(p_note.get("text") or parent_entry.get("text") or ""):
                    note_marker = lookup_sym
                    matched = {
                        "anchor_id": f"nested-{parent_entry['note_id']}-{lookup_sym}",
                        "paragraph_id": parent_entry.get("paragraph_id", ""),
                        "block_id": parent_entry.get("block_id", ""),
                        "marker": lookup_sym,
                    }
                    decision, score = "matched", 0.85
                    reasons.append(
                        f"注中注：标记 {lookup_sym} 位于同页注释 {parent_entry['note_id']} 内")
                    break
        # 5b) same-page glossed lemma alignment when superscript marker was
        # dropped in body OCR (e.g. "“罗马高卢人”，..." or "官职年贡" / "对象，指意识")
        if matched is None and (note_marker in ("①", "②", "③", "") or not note_marker):
            note_txt = str(note.get("text") or "").strip()
            lemmas: list[str] = []
            for m_lem in re.finditer(r"[“\"]([\u4e00-\u9fffA-Za-z·]{2,12})[”\"]", note_txt):
                lemmas.append(m_lem.group(1))
            m_head = re.match(r"^([\u4e00-\u9fff]{2,8})\s*[，,]\s*(?:指|系指|是指)", note_txt)
            if m_head:
                lemmas.append(m_head.group(1))
            for m_called in re.finditer(r"这种([\u4e00-\u9fff]{2,8})又被称为", note_txt):
                lemmas.insert(0, m_called.group(1))
            page_blocks_map = {str(b.get("id")): b for b in page.get("blocks", [])}
            for lemma in lemmas:
                hit_paras: list[tuple[dict, str, int]] = []
                for paragraph in paragraphs:
                    sp = int(paragraph.get("page_start", 0) or 0)
                    ep = int(paragraph.get("page_end", sp) or sp)
                    if not (sp <= page_no <= ep) or paragraph.get("type") not in ("body", "heading"):
                        continue
                    for bid in _blocks_for_page(paragraph, page_no):
                        blk = page_blocks_map.get(str(bid))
                        if blk is None or _effective_block_type(blk) not in ("body", "heading"):
                            continue
                        btxt = str(blk.get("text") or "")
                        pos = btxt.find(lemma)
                        if pos >= 0:
                            hit_paras.append((paragraph, str(bid), pos + len(lemma)))
                            break
                if len(hit_paras) == 1:
                    para_hit, bid_hit, pos_hit = hit_paras[0]
                    matched = {
                        "anchor_id": f"lemma-L{page_no:04d}-{bid_hit}-{pos_hit}",
                        "paragraph_id": para_hit.get("id", ""),
                        "block_id": bid_hit,
                        "marker": note_marker or "①",
                    }
                    if not note_marker:
                        note_marker = "①"
                    decision, score = "matched", 0.78
                    reasons.append(f"同页唯一被注词条『{lemma}』精确对齐（正文上标漏OCR）")
                    break
        if matched is None:
            reasons.append(f"未找到可靠标记（注释标记={note_marker or '无'}）")
            if not any(c.get("marker") == note_marker for c in non_virtual):
                body_candidates.extend(
                    _virtual_sentence_candidates(page_no, document, paragraphs, note_marker))

        entries.append({
            "note_id": note.get("id"), "page": page_no,
            "marker": note_marker, "text": note.get("text", ""),
            "body_candidates": body_candidates,
            "decision": decision, "score": score,
            "anchor_id": (matched or {}).get("anchor_id", ""),
            "paragraph_id": (matched or {}).get("paragraph_id", ""),
            "block_id": (matched or {}).get("block_id", ""),
            "matched_marker": (matched or {}).get("marker", ""),
            "reasons": reasons,
            "source_pdf_page": int(note.get("source_pdf_page") or page.get("source_pdf_page", 0) or 0),
            "logical_id": str(note.get("logical_id") or page.get("logical_id", "") or ""),
            "bbox_px": list(note.get("bbox_px") or []),
            "review_status": ("matched_confirmed" if decision == "matched"
                              else "needs_review"),
        })

    # Shared-target conflict: two matched entries on the same page claim the
    # same (page, paragraph_id, matched_marker, anchor_id).
    target_owner: dict[tuple[int, str, str, str], list[dict]] = {}
    for entry in entries:
        if entry["decision"] != "matched":
            continue
        if any(r.startswith("人工确认") for r in entry["reasons"]):
            continue
        pid = str(entry.get("paragraph_id") or "")
        marker = str(entry.get("matched_marker") or "")
        if not pid or not marker or re.fullmatch(r"n\d+", marker):
            continue
        key = (int(entry.get("page", 0) or 0), pid, marker,
               str(entry.get("anchor_id") or ""))
        target_owner.setdefault(key, []).append(entry)
    for (_pg, pid, marker, _aid), owners in target_owner.items():
        if len(owners) < 2:
            continue
        for entry in owners:
            entry["decision"] = "conflict"
            entry["review_status"] = "needs_review"
            entry["reasons"].append(
                f"共享目标冲突：段落 {pid} 标记 {marker} 被多条注释同时声明")

    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "notes_total": len(notes),
        "matched": sum(1 for entry in entries if entry["decision"] == "matched"),
        "unmatched": sum(1 for entry in entries if entry["decision"] != "matched"),
        "entries": entries,
    }
    (project / "footnotes_final_audit.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    target = project / "notes_audit.json"
    target.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["path"] = str(target)
    return summary


def apply_notes_audit(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    audit = _load(project / "notes_audit.json", {})
    structure = _load(project / "structure.json", None)
    if not structure:
        raise FileNotFoundError("缺少 structure.json")
    applied = 0
    by_id = {entry["note_id"]: entry for entry in audit.get("entries", [])}
    for note in structure.get("notes", []):
        entry = by_id.get(note.get("id"))
        if not entry:
            continue
        note["review_status"] = ("matched_confirmed" if entry["decision"] == "matched"
                                else "needs_review")
        note["matching_confidence"] = float(entry.get("score", 0) or 0)
        if entry["decision"] != "matched":
            continue
        note["matched"] = True
        note["match_score"] = entry["score"]
        note["match_method"] = "marker" if entry["score"] >= 0.7 else "sequence"
        note["match_confidence"] = entry["score"]
        note["review_status"] = "matched_confirmed"
        note["source_pdf_page"] = entry.get("source_pdf_page", 0)
        note["logical_id"] = entry.get("logical_id", "")
        note["bbox_px"] = entry.get("bbox_px", [])
        if (entry.get("matched_marker")
                and (not note.get("marker") or re.fullmatch(r"n\d+", note.get("marker", "")))):
            note["marker"] = entry["matched_marker"]
        note["matched_marker"] = entry.get("matched_marker") or note.get("marker", "")
        if entry.get("paragraph_id"):
            note["paragraph_ids"] = [entry["paragraph_id"]]
        if entry.get("anchor_id"):
            note["anchor_id"] = entry["anchor_id"]
            cand = next((c for c in entry.get("body_candidates", [])
                         if c.get("anchor_id") == entry["anchor_id"]), None)
            if cand and cand.get("left_context"):
                note["anchor_left"] = str(cand["left_context"]).replace("\n", "")
        note["body_reference"] = list(note.get("paragraph_ids", []))
        applied += 1
    (project / "structure.json").write_text(
        json.dumps(structure, ensure_ascii=False, indent=2), encoding="utf-8")
    corrected = project / "structure_corrected.json"
    if corrected.is_file():
        target = _load(corrected, None)
        if target:
            by_note = {note.get("id"): note for note in structure.get("notes", [])}
            for note in target.get("notes", []):
                source = by_note.get(note.get("id"))
                if source and source.get("matched"):
                    note.update({k: source[k] for k in ("matched", "match_score",
                                                        "match_method", "paragraph_ids")
                                if k in source})
            corrected.write_text(json.dumps(target, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    return {"applied": applied, "notes_total": len(structure.get("notes", []))}
