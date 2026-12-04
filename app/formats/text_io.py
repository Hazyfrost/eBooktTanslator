"""Plain-text (.txt) and Markdown (.md / .markdown) adapters.

Only prose spans are sent to the translator. Every other character - Markdown
syntax, code fences, inline code, link targets, table pipes, indentation, CRLF
and the original encoding - stays byte-identical because export performs a
right-to-left replacement on the source string rather than re-rendering it.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..manuscript import Manuscript
from . import common as C, image_io as I, notes_io as N, termbook_io as TB

TXT_EXTENSIONS = (".txt", ".text")
MD_EXTENSIONS = (".md", ".markdown", ".mdown")

HEADING_RE = re.compile(r"^(\s{0,3})(#{1,6})(\s+)(.*)$")
LIST_RE = re.compile(r"^(\s*(?:(?:[-*+]|\d+[.)])\s+)+)(.*)$")
QUOTE_RE = re.compile(r"^(\s*(?:>\s*)+)(.*)$")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
REF_DEF_RE = re.compile(r"^\s*\[[^\]]+\]:\s*\S+")
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
HTML_LINE_RE = re.compile(r"^\s*<(?!--)[^>]*>")
LEADING_WS_RE = re.compile(r"^[ \t]*")

CODE_SPAN_RE = re.compile(r"`+[^`]*`+")
HTML_INLINE_RE = re.compile(r"<[^>]+>|</[^>]+>")
ESCAPE_RE = re.compile(r"\\[\\`*_{}\[\]()#+\-.!|~>]")
LINK_RE = re.compile(r"(!?)\[([^\]]*)\]\(([^)]*)\)")
AUTOLINK_RE = re.compile(r"<(?:https?://|mailto:)[^>]+>")
EMPH_RE = re.compile(r"(?<![A-Za-z0-9])[*_~]{1,3}|[*_~]{1,3}(?![A-Za-z0-9])")
PROSE_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")
EOL_RE = re.compile(r"\r\n|[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]")


def _block_end(text: str, block: C.Block) -> int:
    """Right after the line that holds the block's last text slot.

    A translator note must sit on its own line(s) between units; putting it
    inside a prose span would make it part of the sentence and would shift
    the line count used by the layout-fidelity checks.
    """
    last = max((s.end for s in block.slots), default=-1)
    if last < 0:
        return -1
    m = EOL_RE.search(text, last)
    return m.end() if m else len(text)


def _merged(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    spans = sorted((max(0, a), max(0, b)) for a, b in spans if a < b)
    out: list[tuple[int, int]] = []
    for a, b in spans:
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def protected_spans(content: str) -> list[tuple[int, int]]:
    """Ranges that must never be translated (syntax, code, URLs, markers)."""
    spans: list[tuple[int, int]] = []
    opaque: list[tuple[int, int]] = []
    for regex in (CODE_SPAN_RE, AUTOLINK_RE, HTML_INLINE_RE, ESCAPE_RE):
        for m in regex.finditer(content):
            opaque.append((m.start(), m.end()))
    opaque = _merged(opaque)
    spans.extend(opaque)
    for m in LINK_RE.finditer(content):
        if any(a <= m.start() < b for a, b in opaque):
            continue
        if m.group(1) == "!":
            spans.append((m.start(), m.end()))       # image: keep alt + URL
        else:
            spans.append((m.start(), m.start(2)))    # "["
            spans.append((m.end(2), m.end()))        # "](url)"
    for m in EMPH_RE.finditer(content):
        if any(a <= m.start() < b for a, b in opaque):
            continue
        spans.append((m.start(), m.end()))
    return _merged(spans)


def prose_spans(content: str) -> list[tuple[int, int]]:
    """Complement of protected spans, minus whitespace-only runs."""
    out: list[tuple[int, int]] = []
    cursor = 0
    for a, b in protected_spans(content) + [(len(content), len(content))]:
        if cursor < a:
            chunk = content[cursor:a]
            if PROSE_RE.search(chunk):
                out.append((cursor, a))
        cursor = max(cursor, b)
    return out


def _line_body(line: str) -> tuple[str, str]:
    for eol in ("\r\n", "\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
        if line.endswith(eol):
            return line[:-len(eol)], eol
    return line, ""


class _Collector:
    def __init__(self, fmt: str, name: str):
        self.fmt = fmt
        self.name = name
        self.blocks: list[C.Block] = []
        self.pending: list[C.SlotRef] = []
        self.pending_kind = "para"
        self.pending_tag = "p"

    def add(self, slots: list[C.SlotRef], kind: str, tag: str, grouped: bool) -> None:
        if not slots:
            return
        if grouped and self.pending and kind == self.pending_kind:
            self.pending.extend(slots)
            return
        self.flush()
        self.pending = list(slots)
        self.pending_kind = kind
        self.pending_tag = tag
        if not grouped:
            self.flush()

    def flush(self) -> None:
        if not self.pending:
            return
        i = len(self.blocks)
        self.blocks.append(C.Block(
            unit_id=C.unit_id(0, i), doc_id="d000", kind=self.pending_kind,
            chapter=self.name, order=i, slots=self.pending, tag=self.pending_tag,
        ))
        self.pending = []


def scan(text: str, fmt: str, source_name: str) -> list[C.Block]:
    text = TB.strip_text(text, fmt)  # an appended concordance is not book text
    collector = _Collector(fmt, source_name)
    in_fence = False
    fence_char = ""
    pos = 0
    for line in text.splitlines(keepends=True):
        line_start = pos
        pos += len(line)
        body, _eol = _line_body(line)

        if fmt == "md":
            fm = FENCE_RE.match(body)
            if fm:
                token = fm.group(1)[0]
                if not in_fence:
                    in_fence, fence_char = True, token
                elif token == fence_char:
                    in_fence = False
                collector.flush()
                continue
            if in_fence:
                continue
            if not body.strip():
                collector.flush()
                continue
            if (body.lstrip().startswith("<!--") or HR_RE.match(body)
                    or REF_DEF_RE.match(body) or TABLE_SEP_RE.match(body)):
                collector.flush()
                continue

            hm = HEADING_RE.match(body)
            if hm:
                level = len(hm.group(2))
                offset = line_start + hm.end(3)
                slots = _slots_for(hm.group(4), offset)
                collector.add(slots, "heading", f"h{level}", grouped=False)
                continue
            prefix_len = 0
            for regex in (LIST_RE, QUOTE_RE):
                m = regex.match(body)
                if m:
                    prefix_len = len(m.group(1))
                    break
            tag = "li" if prefix_len and LIST_RE.match(body) else (
                "blockquote" if prefix_len else "p")
            payload = body[prefix_len:]
            offset = line_start + prefix_len
            if "|" in payload and payload.count("|") >= 2:
                slots: list[C.SlotRef] = []
                for cell in re.finditer(r"[^|]+", payload):
                    if TABLE_SEP_RE.match(cell.group(0)):
                        continue
                    slots.extend(_slots_for(cell.group(0), offset + cell.start()))
                collector.add(slots, "para", "td", grouped=False)
                continue
            slots = _slots_for(payload, offset)
            collector.add(slots, "list_item" if tag == "li" else "para",
                          tag, grouped=(prefix_len == 0))
            continue

        # Plain text: group consecutive non-blank lines into one paragraph.
        if not body.strip():
            collector.flush()
            continue
        prefix = LEADING_WS_RE.match(body).group(0)
        offset = line_start + len(prefix)
        payload = body[len(prefix):]
        collector.add(_slots_for(payload, offset, protect=False),
                      "para", "p", grouped=True)
    collector.flush()
    for b in collector.blocks:
        b.end = _block_end(text, b)
    return collector.blocks


def _slots_for(payload: str, base: int, protect: bool = True) -> list[C.SlotRef]:
    if not payload or not payload.strip():
        return []
    spans = prose_spans(payload) if protect else [(0, len(payload))]
    out: list[C.SlotRef] = []
    for a, b in spans:
        chunk = payload[a:b]
        # Keep leading/trailing indentation out of the translatable range.
        lead = LEADING_WS_RE.match(chunk).group(0)
        trail = re.search(r"[ \t]+$", chunk)
        lo, hi = a + len(lead), b - (len(trail.group(0)) if trail else 0)
        if lo >= hi:
            continue
        original = payload[lo:hi]
        if not PROSE_RE.search(original):
            continue
        out.append(C.SlotRef(original=original, start=base + lo, end=base + hi))
    return out


def _read(path: Path, encoding: str = "") -> tuple[str, str]:
    text, enc, _bom = C.decode_bytes(Path(path).read_bytes(), encoding)
    return text, enc


def _fmt_for(path: Path) -> str:
    return "md" if path.suffix.lower() in MD_EXTENSIONS else "txt"


def parse(path: Path) -> tuple[Manuscript, dict[str, Any]]:
    path = Path(path)
    fmt = _fmt_for(path)
    text, enc = _read(path)
    marker = C.read_marker(text) if fmt == "md" else {}
    blocks = scan(C.strip_marker(text) if fmt == "md" else text, fmt, path.name)
    title = path.stem
    for b in blocks:
        if b.kind == "heading" and b.slots:
            title = "".join(s.original for s in b.slots).strip()[:200]
            break
    ms = C.new_manuscript(marker.get("book_id", ""), title, str(path), fmt,
                          encoding=enc)
    ms.documents.append(C.document("d000", path.name, title, blocks))
    ms.toc = [{"label": "".join(s.original for s in b.slots)[:120], "href": ""}
              for b in blocks if b.kind == "heading"][:60]
    report = C.parse_report(ms, fmt, marker.get("book_id", ""))
    report["encoding"] = enc
    return ms, report


def build(ms: Manuscript, out_path: Path, source_path: Path | None = None,
          images: list[dict[str, Any]] | None = None,
          include_image_appendix: bool = True,
          translator_notes: dict[str, str] | None = None,
          termbook_rows: list[tuple[str, str]] | None = None,
          translator_info: str = "") -> tuple[Path, dict[str, Any]]:
    source = Path(source_path or ms.source_epub)
    fmt = ms.source_format if ms.source_format in ("txt", "md") else _fmt_for(source)
    text, _enc = _read(source, ms.source_encoding)
    text = TB.strip_text(C.strip_marker(text), fmt)
    blocks = scan(text, fmt, source.name)
    report = C.build_report()
    replacements = C.write_back(blocks, ms, report)
    nl = "\r\n" if "\r\n" in text else "\n"
    insertions = [(pos, (N.txt_block(note, nl) if fmt == "txt"
                         else N.text_block(note, nl)))
                  for pos, note in N.note_insertions(blocks, translator_notes)]
    report["translator_notes"] = len(insertions)
    out = C.apply_replacements(text, replacements, insertions)
    if termbook_rows:
        block = (TB.md_block(termbook_rows, nl) if fmt == "md"
                 else TB.txt_block(termbook_rows, nl))
        # Extra surrounding newlines are consumed by strip_text(), so removing
        # the appendix restores the exact pre-append byte layout. Use the
        # source's own line ending: a CRLF book must not gain stray LF lines.
        out += nl + block + nl
        report["termbook_appendix"] = len(termbook_rows)
    if include_image_appendix and I.translated(images):
        block = (I.md_block(images, nl) if fmt == "md"
                 else I.txt_block(images, nl))
        out += nl + block + nl
        report["image_appendix"] = len(I.translated(images))
    if translator_info:
        from . import translator_io as TR
        block = TR.text_block(translator_info, fmt, nl)
        if block:
            out += nl + block + nl
            report["translator_info"] = True
    if fmt == "md":
        # Append exactly one marker line; strip_marker() removes it together
        # with its newline, so the source's line count stays invariant.
        out += ("" if out.endswith("\n") else "\n")
        out += C.marker_comment(C.marker_payload(ms.book_id, ms, fmt)) + "\n"
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(C.encode_text(out, ms.source_encoding))
    report["documents"] = 1
    return out_path, report


def _syntax_lines(text: str, fmt: str) -> list[str]:
    """Lines made only of syntax; these must survive export byte-for-byte."""
    out: list[str] = []
    for line in text.splitlines():
        body = line.rstrip("\r\n")
        if fmt == "md" and (FENCE_RE.match(body) or HR_RE.match(body)
                            or REF_DEF_RE.match(body) or TABLE_SEP_RE.match(body)
                            or body.lstrip().startswith("<!--")):
            out.append(line)
        elif not body.strip():
            out.append("<blank>")
    return out


def verify(path: Path, ms: Manuscript | None = None) -> dict[str, Any]:
    path = Path(path)
    enc = ms.source_encoding if ms else ""
    fmt = (ms.source_format if ms and ms.source_format in ("txt", "md")
           else _fmt_for(path))
    text, _ = _read(path, enc)
    result = C.verify_report()
    result["has_project_marker"] = bool(C.read_marker(text)) if fmt == "md" else False
    result["outline_leak"] = bool(re.search(r"et-outline|outline\.json|facts\.json",
                                            text, re.I))
    clean = TB.strip_text(C.strip_marker(text), fmt)
    out_blocks = scan(clean, fmt, path.name)
    result["translated_units"] = len(out_blocks)
    result["translated_markers"] = len(out_blocks)
    result["line_count"] = len(clean.splitlines(keepends=True))
    result["termbook_appendix"] = bool(TB.verify_rows_present(text, fmt))
    result["image_appendix"] = bool(I.verify_rows_present(text, fmt))
    result["translator_notes"] = N.count_in_text(text)
    result["structure_preserved"] = True
    result["unit_count_matches"] = True
    if ms and Path(ms.source_epub).exists():
        src_text, _ = _read(Path(ms.source_epub), enc)
        src_clean = TB.strip_text(C.strip_marker(src_text), fmt)
        src_blocks = scan(src_clean, fmt, Path(ms.source_epub).name)
        # Export only replaces prose spans: line count, blank-line rhythm and
        # pure-syntax lines are invariant under translation.
        lines_ok = len(src_clean.splitlines(keepends=True)) == result["line_count"]
        syntax_ok = _syntax_lines(src_clean, fmt) == _syntax_lines(clean, fmt)
        result["structure_preserved"] = bool(lines_ok and syntax_ok)
        result["unit_count_matches"] = len(src_blocks) == len(out_blocks)
        result["source_line_count"] = len(src_clean.splitlines(keepends=True))
    return result


def read_exported_units(path: Path) -> dict[str, Any]:
    path = Path(path)
    fmt = _fmt_for(path)
    text, _ = _read(path)
    marker = C.read_marker(text) if fmt == "md" else {}
    clean = TB.strip_text(C.strip_marker(text) if fmt == "md" else text, fmt)
    blocks = scan(clean, fmt, path.name)
    units = {b.unit_id: "".join(s.original for s in b.slots) for b in blocks}
    segments = {b.unit_id: [s.original for s in b.slots] for b in blocks}
    return {"book_id": marker.get("book_id", ""), "units": units,
            "segments": segments, "has_marker": bool(marker)}
