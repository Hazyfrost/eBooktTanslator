"""Standalone HTML / XHTML adapter.

Layout is preserved by surgery on the original text: only the text runs between
tags are replaced. Tags, attributes, CSS, scripts, comments, indentation and the
document's original encoding are written back byte-for-byte. Block tags receive
a data-et-unit marker at export so externally edited files can be re-read.
"""
from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Any

from urllib.parse import unquote

from ..manuscript import Manuscript, NoteLink
from . import common as C, image_io as I, notes_io as N, termbook_io as TB

EXTENSIONS = (".html", ".htm", ".xhtml")
CHARSET_RE = re.compile(r"<meta[^>]+charset\s*=\s*[\"']?\s*([\w-]+)", re.I)
TAG_RE = re.compile(
    r"<!--[\s\S]*?-->"
    r"|<!\[CDATA\[[\s\S]*?\]\]>"
    r"|<![^>]*>"
    r"|<\?[\s\S]*?\?>"
    r"|</\s*[A-Za-z][A-Za-z0-9:._-]*\s*>"
    r"|<[A-Za-z][A-Za-z0-9:._-]*(?:\s+(?:[^>\"']|\"[^\"]*\"|'[^']*')*)?\s*/?>",
    re.I,
)
NAME_RE = re.compile(r"</?\s*([A-Za-z][A-Za-z0-9:._-]*)")
ID_RE = re.compile(r"\bid\s*=\s*[\"']([^\"']+)[\"']", re.I)
HREF_RE = re.compile(r"\bhref\s*=\s*[\"']([^\"']+)[\"']", re.I)
UNIT_ATTR_RE = re.compile(r"\bdata-et-unit\s*=\s*[\"']([^\"']+)[\"']", re.I)
UNIT_ATTR_STRIP_RE = re.compile(r"\s*data-et-unit=\"[^\"]*\"", re.I)
ENTITY_ONLY_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")

VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "area", "base",
             "col", "embed", "source", "track", "wbr", "param"}
BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol",
              "blockquote", "section", "article", "header", "footer", "main",
              "aside", "figure", "figcaption", "table", "tr", "td", "th", "dt",
              "dd", "address", "nav", "summary", "details", "title", "caption",
              "center", "pre"}
LOCKED_TAGS = {"script", "style", "textarea", "code", "kbd", "samp", "svg",
               "math", "noscript", "template"}
RAW_TAGS = {"script", "style", "textarea"}
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
NOTE_HINTS = ("footnote", "endnote", "noteref", "doc-note", "doc-footnote",
              "doc-endnote", "fn-", "note-")


class _Pending:
    def __init__(self, name: str, raw_tag: str, insert: int,
                 anchors: list[str], from_file: str = ""):
        self.name = name
        self.raw_tag = raw_tag
        self.insert = insert
        self.anchors = anchors
        self.from_file = from_file
        self.slots: list[C.SlotRef] = []
        self.ref_anchors: list[str] = []
        self.kind = _kind_of(name, raw_tag, anchors)
        self.unit_id = ""
        self.close_pos = -1       # start of the matching closing tag


def _kind_of(name: str, raw_tag: str, anchors: list[str]) -> str:
    low = raw_tag.lower()
    if name in HEADING_TAGS:
        return "heading"
    if name == "title":
        return "metadata"
    if name == "figcaption" or "caption" in low:
        return "caption"
    note_like = any(h in low for h in NOTE_HINTS) or any(
        a.lower().startswith(("fn", "note", "footnote", "endnote")) for a in anchors)
    if note_like:
        return "note"
    if name == "li":
        return "list_item"
    if name == "nav":
        return "toc"
    return "para"


def scan(text: str, source_name: str, read_ids: bool = False) -> dict[str, Any]:
    """Tokenize once; parse and build both use this exact block ordering."""
    text = TB.strip_text(text, "html")  # an appended concordance is not book text
    pending: list[_Pending] = []
    stack: list[_Pending] = []
    orphan: _Pending | None = None
    ids: set[str] = set()
    hrefs: list[tuple[str, str]] = []
    pos = 0
    n = len(text)

    def current() -> _Pending | None:
        return stack[-1] if stack else orphan

    def add_gap(start: int, end: int) -> None:
        nonlocal orphan
        if start >= end or any(p.name in LOCKED_TAGS for p in stack):
            return
        raw = text[start:end]
        if not raw.strip():
            return
        decoded = C.html_entity_decode(raw)
        slot = C.SlotRef(original=decoded, start=start, end=end,
                         locked=not bool(ENTITY_ONLY_RE.search(decoded)),
                         escape="html")
        block = current()
        if block is None:
            block = _Pending("orphan", "", -1, [])
            orphan = block
            pending.append(block)
        block.slots.append(slot)

    while pos < n:
        m = TAG_RE.search(text, pos)
        if not m:
            add_gap(pos, n)
            break
        add_gap(pos, m.start())
        raw = m.group(0)
        low = raw.lower()
        nm = NAME_RE.match(raw)
        name = nm.group(1).lower() if nm else ""
        is_close = low.startswith("</")
        is_self = low.rstrip().endswith("/>") or name in VOID_TAGS
        pos = m.end()

        if raw.startswith("<!--") or raw.startswith("<!"):
            continue
        if raw.startswith("<?"):
            continue
        # Raw-text elements are opaque: jump straight to their closing tag.
        if not is_close and name in RAW_TAGS and not is_self:
            close = re.search(r"</\s*" + re.escape(name) + r"\s*>", text[pos:], re.I)
            pos = pos + close.end() if close else n
            continue

        found = ID_RE.search(raw)
        anchor = found.group(1) if found else ""
        if anchor:
            ids.add(anchor)

        if is_close:
            for i in range(len(stack) - 1, -1, -1):
                if stack[i].name == name:
                    for closing in stack[i:]:
                        if closing.close_pos < 0:
                            closing.close_pos = m.start()
                    del stack[i:]
                    break
            if not stack:
                orphan = None
            continue
        if is_self or name not in BLOCK_TAGS:
            if name == "a":
                hm = HREF_RE.search(raw)
                if hm and hm.group(1).startswith("#"):
                    href = hm.group(1)
                    fragment = href[1:]
                    hrefs.append((fragment, href))
                    # Only explicit note references become body-note pairs; a
                    # table-of-contents jump must not be mistaken for a note.
                    is_note_ref = any(h in low for h in NOTE_HINTS)
                    if is_note_ref:
                        block = current()
                        if block is not None:
                            block.ref_anchors.append(fragment)
            continue

        # Implicitly close a block that cannot contain the new one.
        if stack and (stack[-1].name == name or
                      (name in {"p", "li", "tr", "td", "th"} and
                       stack[-1].name in {"p", "li", "tr", "td", "th"})):
            popped = stack.pop()
            if popped.close_pos < 0:
                popped.close_pos = m.start()
        insert = m.end() - 1 if not low.rstrip().endswith("/>") else -1
        uid = ""
        if read_ids:
            um = UNIT_ATTR_RE.search(raw)
            uid = um.group(1) if um else ""
        block = _Pending(name, raw, insert, [anchor] if anchor else [], uid)
        pending.append(block)
        stack.append(block)
        orphan = None

    live = [b for b in pending if b.slots]
    for i, b in enumerate(live):
        b.unit_id = b.from_file if (read_ids and b.from_file) else C.unit_id(0, i)
        if b.close_pos < 0:
            # Unclosed / orphan blocks: put the note right after their text.
            b.close_pos = max((s.end for s in b.slots), default=0)
    by_anchor = {a: b.unit_id for b in live for a in b.anchors}

    blocks: list[C.Block] = []
    note_pairs: list[tuple[str, str, str]] = []
    for i, b in enumerate(live):
        refs = [by_anchor[a] for a in b.ref_anchors if a in by_anchor]
        blocks.append(C.Block(
            unit_id=b.unit_id, doc_id="d000", kind=b.kind, chapter=source_name,
            order=i, slots=b.slots, tag=b.name, anchors=b.anchors,
            note_refs=refs, tag_insert=b.insert, end=b.close_pos,
        ))
        for uid in refs:
            note_pairs.append((b.unit_id, uid, ""))
    return {"blocks": blocks, "ids": ids, "hrefs": hrefs, "note_pairs": note_pairs}


def _read(path: Path, encoding: str = "") -> tuple[str, str]:
    data = Path(path).read_bytes()
    declared = ""
    head = data[:4096].decode("ascii", "ignore")
    cm = CHARSET_RE.search(head)
    if cm:
        declared = cm.group(1)
    text, enc, _bom = C.decode_bytes(data, encoding or declared)
    return text, declared or enc


IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.I)
SRC_ATTR_RE = re.compile(r"\bsrc\s*=\s*([\"'])(.*?)\1", re.I)
ALT_ATTR_RE = re.compile(r"\salt\s*=\s*([\"']).*?\1", re.I)


def rewrite_image_alts(text: str, images: list[dict[str, Any]] | None) -> tuple[str, int]:
    """Only img/@alt changes; no tag is added, removed or reordered."""
    names = I.alt_map(images)
    if not names:
        return text, 0
    changed = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal changed
        tag = match.group(0)
        sm = SRC_ATTR_RE.search(tag)
        if sm is None:
            return tag
        src = unquote(sm.group(2).split("#")[0].split("?")[0])
        translation = names.get(posixpath.basename(src), "")
        if not translation:
            return tag
        value = ' alt="' + translation[:400].replace("&", "&amp;").replace('"', "&quot;") + '"'
        if ALT_ATTR_RE.search(tag):
            new = ALT_ATTR_RE.sub(value, tag, count=1)
        else:
            new = tag[:-1].rstrip() + " " + value + ("/>" if tag.endswith("/>") else ">")
        if new != tag:
            changed += 1
        return new

    return IMG_TAG_RE.sub(repl, text), changed


def parse(path: Path) -> tuple[Manuscript, dict[str, Any]]:
    path = Path(path)
    text, enc = _read(path)
    marker = C.read_marker(text)
    scanned = scan(text, path.name)
    blocks = scanned["blocks"]
    title_match = re.search(r"<title[^>]*>([\s\S]*?)</title>", text, re.I)
    title = C.html_entity_decode(title_match.group(1).strip()) if title_match else path.stem
    ms = C.new_manuscript(marker.get("book_id", ""), title[:200], str(path),
                          "html", encoding=enc)
    ms.documents.append(C.document("d000", path.name, title[:200], blocks))

    by_uid = {u.unit_id: u for u in ms.documents[0].units}
    for from_uid, note_uid, href in scanned["note_pairs"]:
        u, nu = by_uid.get(from_uid), by_uid.get(note_uid)
        if not u or not nu:
            continue
        if u.unit_id in nu.linked_notes:
            continue
        nu.linked_notes.append(u.unit_id)
        ms.note_links.append(NoteLink(
            ref_id=f"et-ref-{len(ms.note_links)}", from_doc_id="d000",
            from_unit_id=from_uid, href=href, note_doc_id="d000",
            note_unit_id=note_uid, note_anchor=""))
    ms.toc = [{"label": u.source_plain()[:120], "href": ""}
              for u in ms.documents[0].units if u.kind == "heading"][:60]
    report = C.parse_report(ms, "html", marker.get("book_id", ""))
    report["encoding"] = enc
    return ms, report


def build(ms: Manuscript, out_path: Path, source_path: Path | None = None,
          images: list[dict[str, Any]] | None = None,
          include_image_appendix: bool = True,
          translator_notes: dict[str, str] | None = None,
          termbook_rows: list[tuple[str, str]] | None = None,
          translator_info: str = "") -> tuple[Path, dict[str, Any]]:
    source = Path(source_path or ms.source_epub)
    text, _enc = _read(source, ms.source_encoding)
    text = TB.strip_text(text, "html")  # re-export of our own file must not duplicate it
    scanned = scan(text, source.name)
    report = C.build_report()
    replacements = C.write_back(scanned["blocks"], ms, report)
    insertions = [(b.tag_insert, f' data-et-unit="{b.unit_id}"')
                  for b in scanned["blocks"] if b.tag_insert >= 0]
    for b in scanned["blocks"]:
        note = (translator_notes or {}).get(b.unit_id)
        if not note or b.tag == "title":
            # <title> is RCDATA: markup there would show up as literal text.
            continue
        insertions.append((b.end, N.html_block(note)))
        report["translator_notes"] += 1
    out = C.apply_replacements(text, replacements, insertions)
    out = C.strip_marker(out).rstrip("\n") + "\n"
    if include_image_appendix and images:
        out, n = rewrite_image_alts(out, images)
        report["image_alts"] += n
    if termbook_rows:
        out = TB.insert_html(out, termbook_rows)
        report["termbook_appendix"] = len(termbook_rows)
    if include_image_appendix and I.translated(images):
        out = I.insert_html(out, images)
        report["image_appendix"] = len(I.translated(images))
    if translator_info:
        from . import translator_io as TR
        block = TR.html_block(translator_info)
        close = re.search(r"</\s*body\s*>", out, re.I)
        if block and close:
            out = out[:close.start()] + "\n" + block + "\n" + out[close.start():]
        elif block:
            out += "\n" + block + "\n"
        report["translator_info"] = bool(block)
    out += C.marker_comment(C.marker_payload(ms.book_id, ms, "html")) + "\n"
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(C.encode_text(out, ms.source_encoding))
    report["documents"] = 1
    return out_path, report


def tag_signature(text: str) -> list[str]:
    """All tags/comments with export-added unit attributes removed."""
    clean = TB.strip_text(C.strip_marker(text), "html")
    return [UNIT_ATTR_STRIP_RE.sub("", I.ALT_STRIP_RE.sub("", m.group(0)))
            for m in TAG_RE.finditer(clean)]


def verify(path: Path, ms: Manuscript | None = None) -> dict[str, Any]:
    path = Path(path)
    text, _ = _read(path, ms.source_encoding if ms else "")
    result = C.verify_report()
    result["has_project_marker"] = bool(C.read_marker(text))
    result["translated_markers"] = len(UNIT_ATTR_RE.findall(text))
    result["outline_leak"] = bool(re.search(r"et-outline|outline\.json|facts\.json", text, re.I))
    result["termbook_appendix"] = bool(TB.verify_rows_present(text, "html"))
    result["image_appendix"] = bool(I.verify_rows_present(text, "html"))
    result["translator_notes"] = N.count_in_text(text)
    scanned = scan(text, path.name)
    ids = scanned["ids"]
    result["note_links"] = len(scanned["hrefs"])
    result["valid_links"] = sum(1 for a, _h in scanned["hrefs"] if not a or a in ids)
    result["broken_links"] = [{"href": h} for a, h in scanned["hrefs"]
                              if a and a not in ids]
    result["translated_units"] = len(scanned["blocks"])
    result["structure_preserved"] = True
    result["unit_count_matches"] = True
    if ms and Path(ms.source_epub).exists():
        src_text, _ = _read(Path(ms.source_epub), ms.source_encoding)
        src_blocks = scan(src_text, Path(ms.source_epub).name)["blocks"]
        result["structure_preserved"] = bool(
            tag_signature(src_text) == tag_signature(text))
        result["unit_count_matches"] = len(src_blocks) == len(scanned["blocks"])
    return result


def read_exported_units(path: Path) -> dict[str, Any]:
    path = Path(path)
    text, _ = _read(path)
    marker = C.read_marker(text)
    scanned = scan(C.strip_marker(text), path.name, read_ids=True)
    out = {b.unit_id: "".join(s.original for s in b.slots)
           for b in scanned["blocks"]}
    segments = {b.unit_id: [s.original for s in b.slots]
                for b in scanned["blocks"]}
    return {"book_id": marker.get("book_id", ""), "units": out,
            "segments": segments, "has_marker": bool(marker)}
