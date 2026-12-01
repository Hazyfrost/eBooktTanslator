"""Text-PDF extraction quality gate (stage 3D).

A text-layer PDF is not necessarily *good* text: books produced from a bad OCR
pass contain long runs of nonsense words, stray spaces and hard line breaks in
the middle of sentences. Translating that produces confident-looking garbage,
so the gate can stop the whole job and tell the user why.

Break repair uses glyph + layout + context, not punctuation alone:

* a line without terminal punctuation is a probable broken line only when the
  next line starts with a lowercase source-language letter and both lines are
  body text of a similar font size;
* headings, tables, lists, verse/short-line blocks, page numbers and footnotes
  are legitimate no-punctuation line breaks and are never merged;
* a hyphen at a line end is treated as a soft hyphen.

No OCR and no model call: the result is deterministic, inspectable, and free.
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from typing import Any

VOWELS = set("aeiouyàâäéèêëïîôöùûüÿœæáíóúýčęįǫů")
TERMINAL = ".!?…。！？；;：:»”’\"')]}»"
LOWER_START = re.compile(r"^[«\"'(\[{\s]*[a-zàâäéèêëïîôöùûüÿœæáíóúýß]")
WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
BAD_CONSONANTS = re.compile(r"[bcdfghjklmnpqrstvwxzß]{5,}", re.I)
LIST_RE = re.compile(r"^\s*(?:[•·‣▪◦*\-–—]|\d{1,3}[.)]|[a-z][.)])\s+")
SENTENCE_END = re.compile(r"[.!?…。！？；;：:»”’\"')\]}]\s*$")
SPACE_RUN = re.compile(r"[ \t]{2,}")
PAGENO_RE = re.compile(r"^\s*[-–—]?\s*\d{1,4}\s*[-–—]?\s*$")

CLASS_BODY = "body"
CLASS_HEADING = "heading"
CLASS_TABLE = "table"
CLASS_LIST = "list"
CLASS_VERSE = "verse"
CLASS_FOOTNOTE = "footnote"
CLASS_NOISE = "noise"
SPECIAL = {CLASS_HEADING, CLASS_TABLE, CLASS_LIST, CLASS_VERSE, CLASS_FOOTNOTE}


@dataclass
class Line:
    text: str
    page: int
    size: float
    x0: float
    x1: float
    y0: float
    y1: float
    bold: bool = False
    span_gaps: int = 0
    kind: str = CLASS_BODY
    layout_reason: str = ""

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)


@dataclass
class Paragraph:
    text: str
    kind: str
    page: int
    size: float
    source_lines: int = 1
    joined_breaks: int = 0
    layout: dict[str, Any] = field(default_factory=dict)


def _spans_to_line(spans: list[dict[str, Any]], page: int) -> Line | None:
    items = [s for s in spans if str(s.get("text", "")).strip()]
    if not items:
        return None
    text = "".join(str(s.get("text", "")) for s in items)
    if not text.strip():
        return None
    sizes = [float(s.get("size", 0) or 0) for s in items]
    flags = [int(s.get("flags", 0) or 0) for s in items]
    b0 = [float(x) for x in items[0].get("bbox", (0, 0, 0, 0))]
    b1 = [float(x) for x in items[-1].get("bbox", (0, 0, 0, 0))]
    gaps = 0
    for a, b in zip(items, items[1:]):
        ax1 = float(a.get("bbox", (0, 0, 0, 0))[2])
        bx0 = float(b.get("bbox", (0, 0, 0, 0))[0])
        if bx0 - ax1 > 9:
            gaps += 1
    return Line(text=text, page=page, size=max(sizes) if sizes else 0.0,
                x0=min(float(s.get("bbox", (0, 0, 0, 0))[0]) for s in items),
                x1=max(float(s.get("bbox", (0, 0, 0, 0))[2]) for s in items),
                y0=min(b0[1], b1[1]), y1=max(b0[3], b1[3]),
                bold=any(f & 16 for f in flags), span_gaps=gaps)


def extract_lines(doc: Any) -> list[Line]:
    """Read the existing text layer; scanned pages simply yield no lines."""
    out: list[Line] = []
    for pno, page in enumerate(doc):
        try:
            raw = page.get_text("dict")
        except Exception:
            continue
        for block in raw.get("blocks", []):
            for line in block.get("lines", []):
                item = _spans_to_line(line.get("spans", []) or [], pno + 1)
                if item:
                    out.append(item)
    return out


def _body_size(lines: list[Line]) -> float:
    sizes = [round(ln.size * 2) / 2 for ln in lines if ln.size > 0 and len(ln.text.strip()) > 20]
    if not sizes:
        return 11.0
    try:
        return statistics.mode(sizes)
    except statistics.StatisticsError:
        return statistics.median(sizes)


def classify(lines: list[Line], body: float, page_height: float = 800.0) -> None:
    """Mark layouts whose lack of terminal punctuation is legitimate."""
    widths = [ln.width for ln in lines if ln.width > 0] or [400.0]
    typical_width = statistics.median(widths)
    for i, ln in enumerate(lines):
        t = ln.text.strip()
        if not t or PAGENO_RE.match(t) or len(t) <= 2:
            ln.kind, ln.layout_reason = CLASS_NOISE, "页码或孤立字符"
            continue
        if ln.size >= body * 1.25 or (ln.bold and len(t) < 90 and not SENTENCE_END.search(t)):
            ln.kind, ln.layout_reason = CLASS_HEADING, "字号明显更大或加粗短行"
            continue
        if ln.span_gaps >= 2 or (t.count("|") >= 2) or (
                SPACE_RUN.search(t) and sum(c.isdigit() for c in t) >= 3):
            ln.kind, ln.layout_reason = CLASS_TABLE, "多列间距／竖线／数字列"
            continue
        if LIST_RE.match(t):
            ln.kind, ln.layout_reason = CLASS_LIST, "列表或编号项"
            continue
        if ln.y0 > page_height * 0.78 and ln.size <= body * 0.95:
            ln.kind, ln.layout_reason = CLASS_FOOTNOTE, "页脚小字"
            continue
        # Short lines in a run are verse / captions / stanza-like layouts.
        neighbours = [x for x in lines[max(0, i - 2):i + 3] if x.page == ln.page]
        short = sum(1 for x in neighbours if x.width < typical_width * 0.6)
        if ln.width < typical_width * 0.6 and short >= 2:
            ln.kind, ln.layout_reason = CLASS_VERSE, "连续短行，疑似诗歌／图注"
            continue
        ln.kind = CLASS_BODY


def _repair(line: Line, nxt: Line, right_edge: float) -> bool:
    """Should these two body lines be joined into one sentence?"""
    if line.kind != CLASS_BODY or nxt.kind != CLASS_BODY or line.page != nxt.page:
        return False
    t = line.text.rstrip()
    if not t or SENTENCE_END.search(t):
        return False
    if not LOWER_START.match(nxt.text.lstrip()):
        return False
    if abs(line.size - nxt.size) > max(1.0, line.size * 0.18):
        return False
    near_edge = line.x1 >= right_edge * 0.80
    return near_edge or len(t) >= 55


def join_paragraphs(lines: list[Line], body: float,
                    repair_breaks: bool = True) -> list[Paragraph]:
    right_edge = max((ln.x1 for ln in lines), default=500.0)
    out: list[Paragraph] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.kind in (CLASS_NOISE,):
            i += 1
            continue
        chunks = [ln.text.strip()]
        joined = 0
        source_lines = 1
        if ln.kind == CLASS_BODY and repair_breaks:
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if nxt.kind != CLASS_BODY:
                    break
                if not _repair(lines[j - 1], nxt, right_edge):
                    break
                tail = chunks[-1]
                if tail.endswith("-"):
                    chunks[-1] = tail[:-1]
                    chunks.append(nxt.text.strip())
                else:
                    chunks[-1] = tail + " " + nxt.text.strip()
                joined += 1
                source_lines += 1
                j += 1
            i = j - 1
        text = " ".join(chunks)
        text = SPACE_RUN.sub(" ", text).strip() if ln.kind != CLASS_TABLE else text.strip()
        if text:
            out.append(Paragraph(text=text, kind=ln.kind, page=ln.page, size=ln.size,
                                 source_lines=source_lines, joined_breaks=joined,
                                 layout={"x0": round(ln.x0, 1), "x1": round(ln.x1, 1),
                                         "y0": round(ln.y0, 1), "reason": ln.layout_reason}))
        i += 1
    return out


def _word_suspicious(word: str) -> bool:
    letters = "".join(c for c in word.lower() if c.isalpha())
    if len(letters) < 2:
        return False
    if not any(c in VOWELS for c in letters):
        return True
    if BAD_CONSONANTS.search(letters):
        return True
    if len(set(letters)) == 1 and len(letters) >= 3:
        return True
    return False


def gibberish_report(lines: list[Line], threshold: float = 0.28) -> dict[str, Any]:
    """Conservative OCR-damage score. Never blocks on a couple of odd words."""
    text = " ".join(ln.text for ln in lines)
    words = WORD_RE.findall(text)
    total = len(words)
    bad_words = [w for w in words if _word_suspicious(w)]
    singles = sum(1 for w in words if len(w) == 1)
    symbols = [c for c in text if not c.isalnum() and c not in " \t\n.,;:!?'\"()[]{}%-–—/«»“”„’"]
    symbol_ratio = len(symbols) / max(1, len(text))
    word_bad = len(bad_words) / max(1, total)
    single_bad = singles / max(1, total)
    symbol_bad = min(1.0, symbol_ratio * 12)
    ratio = round(0.60 * word_bad + 0.25 * symbol_bad + 0.15 * single_bad, 4)
    suspects: list[str] = []
    for ln in lines:
        ws = WORD_RE.findall(ln.text)
        if ws and sum(1 for w in ws if _word_suspicious(w)) / len(ws) >= 0.45:
            suspects.append(ln.text.strip()[:180])
        if len(suspects) >= 6:
            break
    return {
        "words": total, "suspicious_words": len(bad_words),
        "symbol_ratio": round(symbol_ratio, 4),
        "gibberish_ratio": ratio, "threshold": threshold,
        "suspicious_lines": suspects, "bad_word_samples": bad_words[:20],
    }


def analyze(doc: Any, gibberish_threshold: float = 0.28,
            repair_breaks: bool = True) -> dict[str, Any]:
    """Return a full, human-readable quality report plus repaired paragraphs."""
    lines = extract_lines(doc)
    body = _body_size(lines)
    page_height = 800.0
    try:
        if len(doc):
            page_height = float(doc[0].rect.height) or 800.0
    except Exception:
        pass
    classify(lines, body, page_height)
    paragraphs = join_paragraphs(lines, body, repair_breaks)
    plain = " ".join(p.text for p in paragraphs)
    g = gibberish_report(lines, gibberish_threshold)
    counts = {k: sum(1 for ln in lines if ln.kind == k) for k in
              (CLASS_BODY, CLASS_HEADING, CLASS_TABLE, CLASS_LIST,
               CLASS_VERSE, CLASS_FOOTNOTE, CLASS_NOISE)}
    blocked = False
    reason = ""
    if len(plain.strip()) < 120:
        blocked, reason = True, (
            "这个 PDF 几乎没有可提取的文字层，可能是扫描件或图片版；本次不做 OCR，"
            "已停止翻译。请换用带文字层的 PDF，或先用其它工具做 OCR 并人工校对。")
    elif g["gibberish_ratio"] >= gibberish_threshold:
        blocked, reason = True, (
            f"检测到大量疑似 OCR／识别错误造成的无意义词句（可疑比例 {g['gibberish_ratio']:.0%}，"
            f"阈值 {gibberish_threshold:.0%}）。这类文本译出来会是不可靠的中文，已停止翻译。"
            "请检查原 PDF 的文字层，或在设置里关闭「PDF 质量阻断」后自行承担风险。")
    return {
        "pages": len(doc), "text_lines": len(lines), "characters": len(plain),
        "body_font_size": body, "layout_counts": counts,
        "gibberish": g, "repaired_breaks": sum(p.joined_breaks for p in paragraphs),
        "repaired_lines": sum(p.source_lines - 1 for p in paragraphs if p.joined_breaks),
        "special_breaks_kept": sum(counts[k] for k in SPECIAL),
        "normalised_spaces": len(SPACE_RUN.findall(" ".join(ln.text for ln in lines))),
        "repair_breaks": repair_breaks,
        "blocked": blocked, "reason": reason,
        "message": (reason if blocked else
                    "文字层质量检查通过；已识别并修复疑似错误换行，标题／表格／列表等合法换行保持不变。"),
        "paragraphs": paragraphs,
    }
