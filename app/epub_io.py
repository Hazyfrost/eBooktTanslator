"""EPUB -> structured manuscript -> EPUB 3.

Design rule: never regenerate markup. Only text()/tail() values of existing
nodes are replaced, so epub:type, href, ids, spans and styles survive intact.
Every visible text node belongs to exactly one unit, which makes omission
detectable instead of silent.
"""
from __future__ import annotations

import copy
import json
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from html import escape as html_escape
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from lxml import etree

from . import config, footnotes, languages
from .manuscript import Document, Manuscript, NoteLink, Slot, Unit
from .store import PROJECT_MARKER

XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"
DC_NS = "http://purl.org/dc/elements/1.1/"
OPF_NS = "http://www.idpf.org/2007/opf"
EPUB_TYPE = f"{{{EPUB_NS}}}type"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"

IMAGE_APPENDIX_NAME = "et-image-notes.xhtml"
IMAGE_APPENDIX_ID = "et-image-notes"
TERMBOOK_APPENDIX_NAME = "et-termbook.xhtml"
TERMBOOK_APPENDIX_ID = "et-termbook-appendix"
TRANSLATOR_INFO_NAME = "et-translator-info.xhtml"
TRANSLATOR_INFO_ID = "et-translator-info"

UNIT_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "th",
             "dt", "dd", "figcaption", "caption"}
SKIP_ANCESTORS = {"script", "style", "head", "math", "svg", "code", "pre", "kbd", "samp"}
LOCKED_TAGS = {"code", "pre", "script", "style", "math", "svg", "kbd", "samp", "sup", "sub"}

ENTITY_FIX = {
    "nbsp": "&#160;", "mdash": "&#8212;", "ndash": "&#8213;",
    "lsquo": "&#8216;", "rsquo": "&#8217;", "ldquo": "&#8220;",
    "rdquo": "&#8221;", "hellip": "&#8230;", "middot": "&#183;",
    "laquo": "&#171;", "raquo": "&#187;", "copy": "&#169;", "reg": "&#174;",
    "trade": "&#8482;", "times": "&#215;", "divide": "&#247;",
    "euro": "&#8364;", "pound": "&#163;", "yen": "&#165;",
}
ENTITY_RE = re.compile(r"&([A-Za-z][A-Za-z0-9]{1,12});")
DECL_RE = re.compile(r"<\?xml[^>]*\?>", re.I)
DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>]*>", re.I)
ENCODING_RE = re.compile(r'encoding\s*=\s*["\']([\w-]+)["\']', re.I)


def local(el: Any) -> str:
    if not isinstance(getattr(el, "tag", None), str):
        return ""
    return etree.QName(el).localname.lower()


def attr(el: Any, name: str) -> str:
    return el.get(name, "") or ""


def semantic_type(el: Any) -> str:
    return " ".join([
        attr(el, EPUB_TYPE), attr(el, "epub:type"), attr(el, "type"),
        attr(el, "rel"), attr(el, "role"), attr(el, "class"),
    ]).lower()


def _decode(data: bytes) -> tuple[str, str]:
    head = data[:200].decode("ascii", "ignore")
    m = ENCODING_RE.search(head)
    enc = m.group(1) if m else "utf-8"
    try:
        text = data.decode(enc)
    except (LookupError, UnicodeDecodeError):
        text = data.decode("utf-8", "replace")
    doctype = ""
    dm = DOCTYPE_RE.search(text)
    if dm:
        doctype = dm.group(0)
    text = DECL_RE.sub("", text)
    text = DOCTYPE_RE.sub("", text, count=1)
    text = ENTITY_RE.sub(lambda x: ENTITY_FIX.get(x.group(1).lower(), x.group(0)), text)
    return text, doctype


def parse_xml(data: bytes) -> tuple[Any, str]:
    text, doctype = _decode(data)
    parser = etree.XMLParser(resolve_entities=False, recover=True, huge_tree=True,
                             remove_blank_text=False, strip_cdata=False)
    root = etree.fromstring(text.encode("utf-8"), parser)
    return root, doctype


def tag(root: Any, name: str) -> str:
    ns = etree.QName(root).namespace if root is not None and root.tag.startswith("{") else None
    return f"{{{ns}}}{name}" if ns else name


@dataclass
class ScannedUnit:
    marker_el: Any
    slots: list[tuple[Any, str]] = field(default_factory=list)
    kind: str = "paragraph"
    anchors: list[str] = field(default_factory=list)


def _element_path(el: Any, root: Any) -> str:
    """Legacy helper kept for backward compatibility.

    Counts preceding siblings with getprevious() instead of copying the whole
    parent child list, so it stays O(siblings) rather than O(parent size).
    """
    parts: list[str] = []
    cur = el
    while cur is not None and cur is not root:
        parent = cur.getparent()
        if parent is None:
            break
        index = 0
        prev = cur.getprevious()
        while prev is not None:
            index += 1
            prev = prev.getprevious()
        parts.append(str(index))
        cur = parent
    return "/".join(reversed(parts))


def _slot_key(node: Any, which: str, root: Any) -> str:
    return f"{_element_path(node, root)}:{which}"


def _is_locked(node: Any, which: str, text: str) -> bool:
    if text.strip() == "":
        return True
    if re.fullmatch(r"[\s\d\W_]+", text, re.UNICODE):
        return True
    if which == "text" and local(node) in LOCKED_TAGS:
        return True
    for anc in node.iterancestors():
        if local(anc) in SKIP_ANCESTORS or local(anc) in LOCKED_TAGS:
            return True
    if which == "tail":
        parent = node.getparent()
        if parent is not None and local(parent) in SKIP_ANCESTORS:
            return True
    if which != "tail":
        semantic = semantic_type(node)
        if ("noteref" in semantic or "footnote-ref" in semantic or "backlink" in semantic):
            return True
    if re.fullmatch(r"https?://\S+|www\.\S+|\S+@\S+", text.strip()):
        return True
    return False


def _unit_kind(el: Any) -> str:
    name = local(el)
    if name.startswith("h") and name[1:].isdigit():
        return "heading"
    for anc in [el, *el.iterancestors()]:
        st = semantic_type(anc)
        if "footnote" in st or "endnote" in st or attr(anc, "id").lower().startswith(("fn", "note", "footnote")):
            return "note"
        if "toc" in st:
            return "toc"
    if name in {"figcaption", "caption"}:
        return "caption"
    if name == "li":
        return "list_item"
    if name in {"td", "th", "dt", "dd"}:
        return "table_cell"
    return "paragraph"


def iter_image_elements(root: Any) -> list[tuple[Any, str]]:
    """Return (element, src) for XHTML <img> and SVG <image> nodes."""
    out: list[tuple[Any, str]] = []
    for el in root.iter():
        name = local(el)
        if name == "img":
            src = attr(el, "src")
        elif name == "image":
            src = attr(el, XLINK_HREF) or attr(el, "href")
        else:
            continue
        if src:
            out.append((el, src))
    return out


def resolve_image_path(doc_path: str, src: str) -> str:
    clean = src.split("#")[0].split("?")[0]
    try:
        clean = unquote(clean)
    except Exception:
        pass
    if not clean or clean.startswith(("data:", "http://", "https://")):
        return ""
    return posixpath.normpath(posixpath.join(posixpath.dirname(doc_path), clean))


def scan_document(root: Any) -> list[ScannedUnit]:
    """Deterministic, ordered list of translation units. parse and build share it."""
    candidates: list[Any] = []
    for el in root.iter():
        if local(el) not in UNIT_TAGS:
            continue
        ancestors = [a for a in el.iterancestors() if isinstance(getattr(a, "tag", None), str)]
        if any(local(a) in UNIT_TAGS for a in ancestors):
            continue
        if any(local(a) in SKIP_ANCESTORS for a in ancestors):
            continue
        candidates.append(el)

    scanned: list[ScannedUnit] = []
    covered: set[tuple[int, str]] = set()

    def collect(el: Any) -> list[tuple[Any, str]]:
        out: list[tuple[Any, str]] = []

        def add(node: Any, which: str) -> None:
            if getattr(node, which) is not None:
                out.append((node, which))

        def walk(node: Any) -> None:
            add(node, "text")
            for child in node:
                if isinstance(getattr(child, "tag", None), str):
                    if child.get("data-et-translator-note"):
                        continue  # human-approved note, never a translation slot
                    walk(child)
                add(child, "tail")

        walk(el)
        return out

    for el in candidates:
        refs = collect(el)
        for node, which in refs:
            covered.add((id(node), which))
        anchors = [n.get("id") for n in [el, *el.iter()]
                   if isinstance(getattr(n, "tag", None), str) and n.get("id")]
        # Footnote containers usually carry the id that noteref points at.
        for anc in el.iterancestors():
            if not isinstance(getattr(anc, "tag", None), str):
                continue
            aid = anc.get("id")
            st = semantic_type(anc)
            if aid and ("footnote" in st or "endnote" in st or aid.lower().startswith(("fn", "note", "footnote"))):
                anchors.append(aid)
        scanned.append(ScannedUnit(el, refs, _unit_kind(el), anchors))

    # Orphan text nodes: everything visible must belong to a unit.
    for el in root.iter():
        if not isinstance(getattr(el, "tag", None), str):
            continue
        orphan: list[tuple[Any, str]] = []
        for which in ("text", "tail"):
            key = (id(el), which)
            value = getattr(el, which)
            if key in covered or value is None or value.strip() == "":
                continue
            if any(local(a) in SKIP_ANCESTORS for a in el.iterancestors()):
                continue
            if which == "tail" and local(el) in SKIP_ANCESTORS:
                continue
            orphan.append((el, which))
        if orphan:
            for node, which in orphan:
                covered.add((id(node), which))
            anchors = [el.get("id")] if el.get("id") else []
            scanned.append(ScannedUnit(el, orphan, "orphan", anchors))

    # Keep document order. parse and build both use this exact ordering, so
    # unit ids stay stable without relying on line numbers or string sorting.
    return scanned


def _find_opf(entries: dict[str, bytes]) -> tuple[str, Any]:
    container = entries.get("META-INF/container.xml", b"")
    path = "OEBPS/content.opf"
    if container:
        try:
            root, _ = parse_xml(container)
            for rf in root.iter():
                if local(rf) == "rootfile":
                    path = attr(rf, "full-path") or path
                    break
        except Exception:
            pass
    if path not in entries:
        for name in entries:
            if name.lower().endswith(".opf"):
                path = name
                break
    root, _ = parse_xml(entries[path])
    return path, root


def _opf_info(root: Any) -> tuple[str, list[tuple[str, str, str]], list[str]]:
    title = ""
    manifest: list[tuple[str, str, str]] = []
    spine: list[str] = []
    for el in root.iter():
        name = local(el)
        if name == "title" and not title and (el.text or "").strip():
            title = (el.text or "").strip()
        elif name == "item":
            manifest.append((attr(el, "id"), attr(el, "href"), attr(el, "media-type")))
        elif name == "itemref":
            spine.append(attr(el, "idref"))
    return title, manifest, spine


_WS_RE = re.compile(r"\s+")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
# Only for navigation labels with no matching manuscript unit. These are
# boilerplate front/back-matter names, not book-specific content.
_NAV_LABEL_ZH: dict[str, str] = {
    "title page": "标题页", "cover": "封面", "contents": "目录",
    "table of contents": "目录", "preface": "序言", "foreword": "前言",
    "introduction": "引言", "appendix": "附录", "notes": "注释",
    "index": "索引", "bibliography": "参考文献", "acknowledgments": "致谢",
    "acknowledgements": "致谢", "copyright": "版权页", "dedication": "献词",
    "conclusion": "结论", "epilogue": "尾声", "prologue": "序言",
    "about the author": "作者简介", "chapter": "章", "part": "部分",
}


def _norm_toc_text(text: Any) -> str:
    return _WS_RE.sub(" ", str(text or "").replace("\u00a0", " ")).strip().casefold()


def _set_text_preserving(el: Any, text: str) -> None:
    """Replace a nav label's visible text without regenerating its markup."""
    el.text = text
    for child in el:
        child.text = ""
        child.tail = ""


def _toc_targets(ms: Manuscript) -> dict[str, str]:
    """Map source labels to already-confirmed Chinese unit translations."""
    out: dict[str, str] = {}
    for u in ms.all_units():
        key = _norm_toc_text(u.source_plain())
        zh = u.translation_plain()
        if key and zh and key not in out:
            out[key] = zh
    return out


def _toc_unit_for_href(ms: Manuscript, nav_path: str, href: str) -> Any | None:
    rel, _sep, _anchor = str(href or "").partition("#")
    rel = unquote(rel)
    if not rel:
        return None
    base = posixpath.dirname(nav_path)
    full = posixpath.normpath(posixpath.join(base, rel)) if base else posixpath.normpath(rel)
    doc = next((d for d in ms.documents if d.path == full), None)
    if doc is None:
        return None
    candidates = [u for u in doc.units if u.translation and not u.is_blank()]
    if not candidates:
        return None
    for u in candidates:
        if _anchor and _anchor in (u.anchors or []):
            return u
    return None


def _translate_ncx(root: Any, targets: dict[str, str], ms: Manuscript,
                   nav_path: str) -> tuple[int, int]:
    done = total = 0
    for nl in root.iter():
        if local(nl) != "navlabel":
            continue
        label = next((c for c in nl if local(c) == "text"), None)
        if label is None:
            continue
        total += 1
        key = _norm_toc_text("".join(label.itertext()))
        zh = targets.get(key)
        if not zh:
            content = next((s for s in (list(nl.getparent()) if nl.getparent() is not None else []) if local(s) == "content"), None)
            unit = _toc_unit_for_href(ms, nav_path, attr(content, "src")) if content is not None else None
            zh = unit.translation_plain() if unit is not None else ""
        if not zh:
            zh = _NAV_LABEL_ZH.get(key, "")
        if zh:
            _set_text_preserving(label, zh)
            done += 1
    return done, total


def _translate_nav_xhtml(root: Any, targets: dict[str, str], ms: Manuscript,
                         nav_path: str) -> tuple[int, int]:
    done = total = 0
    for a in root.iter():
        if local(a) != "a" or not attr(a, "href"):
            continue
        total += 1
        key = _norm_toc_text("".join(a.itertext()))
        zh = targets.get(key)
        if not zh:
            unit = _toc_unit_for_href(ms, nav_path, attr(a, "href"))
            zh = unit.translation_plain() if unit is not None else ""
        if not zh:
            zh = _NAV_LABEL_ZH.get(key, "")
        if zh:
            _set_text_preserving(a, zh)
            done += 1
    return done, total


def _toc_from_nav(root: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for a in root.iter():
        if local(a) != "a":
            continue
        label = "".join(a.itertext()).strip()
        href = attr(a, "href")
        if label and href:
            out.append({"label": label, "href": href})
    for nl in root.iter():
        if local(nl) != "navlabel":
            continue
        label = next((c for c in nl if local(c) == "text"), None)
        if label is None:
            continue
        content = next((s for s in (list(nl.getparent()) if nl.getparent() is not None else []) if local(s) == "content"), None)
        text = "".join(label.itertext()).strip()
        if text:
            out.append({"label": text, "href": attr(content, "src") if content is not None else ""})
    return out[:200]


def read_entries(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path, "r") as zf:
        return {i.filename: zf.read(i.filename) for i in zf.infolist() if not i.is_dir()}


def parse_epub(path: Path) -> tuple[Manuscript, dict[str, Any]]:
    path = Path(path)
    entries = read_entries(path)
    opf_path, opf_root = _find_opf(entries)
    title, manifest, spine = _opf_info(opf_root)
    opf_dir = posixpath.dirname(opf_path)

    spine_pos = {sid: n for n, sid in reversed(list(enumerate(spine)))}
    xhtml_docs: list[tuple[str, str, int]] = []
    for i, (mid, href, mtype) in enumerate(manifest):
        if not href:
            continue
        href = unquote(href)
        full = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else posixpath.normpath(href)
        if full not in entries:
            continue
        if full.endswith(IMAGE_APPENDIX_NAME) or full.endswith(TERMBOOK_APPENDIX_NAME):
            continue  # our own generated appendix is data, never a translation unit
        if "xhtml" in mtype or full.lower().endswith((".xhtml", ".html", ".htm")):
            order = spine_pos.get(mid, 1000 + i)
            xhtml_docs.append((full, mid, order))
    xhtml_docs.sort(key=lambda x: x[2])

    marker = json.loads(entries[PROJECT_MARKER].decode("utf-8")) if PROJECT_MARKER in entries else {}
    book_id = marker.get("book_id", "")
    created = datetime.now().isoformat(timespec="seconds")

    ms = Manuscript(
        book_id=book_id, title=title, source_epub=str(path), opf_path=opf_path,
        toc=[], resources=[n for n in entries if n not in {d[0] for d in xhtml_docs}],
        created_at=created,
    )

    parsed_roots: dict[str, Any] = {}
    owner_maps: dict[str, dict[int, str]] = {}
    for idx, (full, _mid, order) in enumerate(xhtml_docs):
        doc_id = f"d{idx:03d}"
        try:
            root, _doctype = parse_xml(entries[full])
        except Exception:
            continue
        if root is None:
            continue
        parsed_roots[doc_id] = root
        html_title = ""
        for el in root.iter():
            if local(el) == "title":
                raw_t = " ".join("".join(el.itertext()).split())
                if raw_t:
                    html_title = raw_t
                    break
        scanned = scan_document(root)
        units: list[Unit] = []
        owner: dict[int, str] = {}
        for j, s in enumerate(scanned):
            slots = []
            for k, (node, which) in enumerate(s.slots):
                value = getattr(node, which) or ""
                slots.append(Slot(index=k, original=value, locked=_is_locked(node, which, value)))
            unit = Unit(
                unit_id=f"{doc_id}-u{j:04d}", doc_id=doc_id, kind=s.kind,
                chapter=posixpath.basename(full), order=j, slots=slots,
                anchors=s.anchors, tag=local(s.marker_el),
            )
            units.append(unit)
            for node in [s.marker_el, *s.marker_el.iter()]:
                if isinstance(getattr(node, "tag", None), str):
                    owner[id(node)] = unit.unit_id
        owner_maps[doc_id] = owner
        ms.documents.append(Document(doc_id=doc_id, path=full,
                                     spine_order=order, title=posixpath.basename(full),
                                     units=units, html_title=html_title))
        if "nav" in full.lower():
            ms.toc = ms.toc or _toc_from_nav(root)

    if not ms.toc:
        for name, data in entries.items():
            if name.lower().endswith(".ncx"):
                try:
                    root, _ = parse_xml(data)
                    ms.toc = _toc_from_nav(root)
                except Exception:
                    pass
                break

    # dc:title is translated too, as a virtual document.
    title_unit_id = "@opf-u0000"
    ms.title_unit_id = title_unit_id
    ms.documents.append(Document(
        doc_id="@opf", path=opf_path, title="metadata", spine_order=-1,
        units=[Unit(unit_id=title_unit_id, doc_id="@opf", kind="metadata",
                    chapter="metadata", order=0,
                    slots=[Slot(index=0, original=title, locked=False)])],
    ))

    # Link note references to their note unit, including cross-file endnotes.
    doc_by_path = {d.path: d for d in ms.documents if d.doc_id != "@opf"}
    for doc in ms.documents:
        if doc.doc_id == "@opf":
            continue
        root = parsed_roots.get(doc.doc_id)
        if root is None:
            continue
        owner = owner_maps.get(doc.doc_id, {})
        for n, a in enumerate(root.iter()):
            if local(a) != "a":
                continue
            href = attr(a, "href")
            st = semantic_type(a)
            is_ref = "noteref" in st or "footnote-ref" in st or "doc-noteref" in st
            if not is_ref and "#" not in href:
                continue
            rel, _, anchor = href.partition("#")
            target_path = posixpath.normpath(posixpath.join(posixpath.dirname(doc.path), rel)) if rel else doc.path
            target_doc = doc_by_path.get(target_path)
            note_unit = ""
            if target_doc and anchor:
                for u in target_doc.units:
                    if anchor in u.anchors and u.kind == "note":
                        note_unit = u.unit_id
                        break
            if not note_unit and not is_ref:
                continue
            ref_id = attr(a, "id") or f"et-ref-{doc.doc_id}-{n}"
            from_unit_id = ""
            cur: Any = a
            while cur is not None:
                from_unit_id = owner.get(id(cur), "")
                if from_unit_id:
                    break
                cur = cur.getparent()
            link = NoteLink(
                ref_id=ref_id, from_doc_id=doc.doc_id, from_unit_id=from_unit_id, href=href,
                note_doc_id=target_doc.doc_id if target_doc else "",
                note_unit_id=note_unit, note_anchor=anchor,
            )
            if from_unit_id:
                fu = ms.unit(from_unit_id)
                if fu:
                    fu.note_refs.append(note_unit or ref_id)
            if note_unit and from_unit_id:
                nu = ms.unit(note_unit)
                if nu:
                    nu.linked_notes.append(from_unit_id)
            ms.note_links.append(link)

    report = {
        "documents": len(ms.documents) - 1,
        "units": len(ms.all_units()),
        "note_links": len(ms.note_links),
        "resolved_note_links": sum(1 for l in ms.note_links if l.note_unit_id),
        "unparsed_documents": [d[0] for d in xhtml_docs if d[0] not in {x.path for x in ms.documents}],
        "title": title,
        "existing_book_id": book_id,
    }
    return ms, report


def _apply_unit(root: Any, scanned: ScannedUnit, unit: Unit) -> bool:
    """Write translated segments back into existing text nodes. Never set None."""
    if len(scanned.slots) != len(unit.slots):
        return False
    seg = unit.translation_segments()
    expected = {s.index for s in unit.slots}
    if set(seg) != expected:
        return False
    for k, (node, which) in enumerate(scanned.slots):
        slot = unit.slots[k]
        setattr(node, which, slot.original if slot.locked else seg.get(k, ""))
    return True


def _add_translator_note(root: Any, marker: Any, text: str) -> bool:
    """A separate aside inside the unit: slots, noteref and back-links stay intact."""
    for child in marker.iter():
        if child.get("data-et-translator-note"):
            child.text = text
            return False
    aside = etree.SubElement(marker, tag(root, "aside"))
    aside.set("class", "et-translator-note")
    aside.set("data-et-translator-note", "1")
    aside.text = text
    aside.tail = ""
    return True


def _add_backlink(root: Any, scanned: ScannedUnit, href: str) -> bool:
    marker = scanned.marker_el
    for child in marker.iter():
        if "backlink" in semantic_type(child):
            return False
    a = etree.SubElement(marker, tag(root, "a"))
    a.set("rel", "backlink")
    a.set(EPUB_TYPE, "backlink")
    a.set("href", href)
    a.text = "↩"
    a.tail = ""
    return True


def _rewrite_image_alts(root: Any, doc_path: str, alt_map: dict[str, str]) -> int:
    """Only the alt attribute changes; the image binary and its tag stay intact."""
    changed = 0
    for el, src in iter_image_elements(root):
        path = resolve_image_path(doc_path, src)
        translation = alt_map.get(path)
        if translation and local(el) == "img":
            el.set("alt", translation[:400])
            changed += 1
    return changed


def _resolve_target_lang(ms: Manuscript, target_lang: str | None = None) -> str:
    """Contract v2 §2.7: explicit arg -> manuscript -> saved settings -> zh-Hans."""
    if target_lang:
        return str(target_lang)
    lang = getattr(ms, "target_language", None)
    if lang:
        return str(lang)
    try:
        from . import store  # lazy: avoid an import cycle at module load
        settings = store.load_settings(ms.book_id)
        lang = getattr(settings, "target_language", None)
        if lang:
            return str(lang)
    except Exception:
        pass
    return "zh-Hans"


def _lang_attrs(target_lang: str | None = None, ms: Manuscript | None = None) -> tuple[str, bool]:
    """Return (bcp47, is_rtl) for the resolved target language."""
    lang = _resolve_target_lang(ms, target_lang) if ms is not None else (target_lang or "zh-Hans")
    try:
        tp = languages.target_profile(lang)
    except Exception:
        tp = {}
    bcp47 = str(tp.get("bcp47") or lang or "zh-Hans")
    return bcp47, bool(tp.get("rtl"))


def _html_lang_attrs(bcp47: str, is_rtl: bool) -> str:
    attrs = f' xml:lang="{html_escape(bcp47)}" lang="{html_escape(bcp47)}"'
    if is_rtl:
        attrs += ' dir="rtl"'
    return attrs


def _rtl_css(is_rtl: bool) -> str:
    return "direction:rtl;" if is_rtl else ""


def _image_appendix_xhtml(images: list[dict[str, Any]], opf_dir: str,
                          target_lang: str | None = None,
                          ms: Manuscript | None = None) -> str:
    bcp47, is_rtl = _lang_attrs(target_lang, ms)
    sections: list[str] = []
    for i, r in enumerate(images, 1):
        rel_src = posixpath.relpath(r["path"], start=opf_dir or ".")
        src_text = html_escape(r.get("original_text", "")).replace("\n", "<br/>")
        zh_text = html_escape(r.get("translation", "")).replace("\n", "<br/>")
        caption = html_escape(r.get("caption", ""))
        sections.append(
            f'<section class="et-image-note" data-et-image="{html_escape(r["image_id"])}">'
            f'<h2>图片 {i} · {html_escape(r["filename"])}</h2>'
            f'<figure><img src="{html_escape(rel_src)}" alt="{html_escape(r.get("alt", ""))}"/>'
            + (f'<figcaption>{caption}</figcaption>' if caption else "")
            + '</figure>'
            f'<p class="et-label">图片内原文</p><p class="et-src">{src_text}</p>'
            f'<p class="et-label">简体中文译文</p><p class="et-zh">{zh_text}</p>'
            f'</section>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"' + _html_lang_attrs(bcp47, is_rtl) + '>\n'
        '<head><title>图片文字译文</title><meta charset="utf-8"/>'
        '<style>body{' + _rtl_css(is_rtl) + 'font-family:serif;line-height:1.6;margin:1em}'
        'section{border-top:1px solid #ccc;padding:1em 0}img{max-width:90%;height:auto}'
        '.et-label{font-size:.85em;color:#666;margin:.6em 0 .1em}'
        '.et-src{font-size:.9em}.et-zh{font-size:1em}</style></head>\n'
        '<body><h1>图片文字译文</h1>'
        '<p>以下为所选图片内文字的简体中文译文。原图未改动，图中文字仍为原文；图内文字译法以本附录为准。</p>'
        + "".join(sections) + '</body></html>'
    )


def read_image_appendix(path: Path) -> dict[str, dict[str, str]]:
    """Recover image text edits made inside an exported EPUB."""
    entries = read_entries(Path(path))
    for name, data in entries.items():
        if not name.endswith(IMAGE_APPENDIX_NAME):
            continue
        try:
            root, _ = parse_xml(data)
        except Exception:
            return {}
        out: dict[str, dict[str, str]] = {}
        for sec in root.iter():
            if not isinstance(getattr(sec, "tag", None), str) or not sec.get("data-et-image"):
                continue
            src, zh = "", ""
            for p in sec.iter():
                if local(p) != "p":
                    continue
                cls = attr(p, "class")
                text = "".join(p.itertext()).strip()
                if cls == "et-src":
                    src = text
                elif cls == "et-zh":
                    zh = text
            out[sec.get("data-et-image")] = {"original_text": src, "translation": zh}
        return out
    return {}


def _translator_info_xhtml(info: str, target_lang: str | None = None,
                           ms: Manuscript | None = None) -> str:
    bcp47, is_rtl = _lang_attrs(target_lang, ms)
    lines = [x.strip() for x in str(info or "").strip().splitlines() if x.strip()]
    body = "".join("<p>" + html_escape(line) + "</p>" for line in lines)
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<!DOCTYPE html>\n'
            '<html xmlns="' + XHTML_NS + '"' + _html_lang_attrs(bcp47, is_rtl) + '>'
            '<head><meta charset="utf-8"/><title>译者信息</title>'
            '<style>body{' + _rtl_css(is_rtl) + 'font-family:serif;line-height:1.9;margin:2em}'
            'h1{font-size:1.4em}p{margin:.6em 0}</style></head>'
            '<body><h1>译者信息</h1>' + body + '</body></html>')


def build_epub(ms: Manuscript, out_path: Path, source_epub: Path | None = None,
               images: list[dict[str, Any]] | None = None,
               include_image_appendix: bool = True,
               translator_notes: dict[str, str] | None = None,
               termbook_xhtml: str = "",
               translator_info: str = "",
               target_lang: str | None = None) -> tuple[Path, dict[str, Any]]:
    target_lang = _resolve_target_lang(ms, target_lang)
    bcp47, is_rtl = _lang_attrs(target_lang, ms)
    source = Path(source_epub or ms.source_epub)
    entries = read_entries(source)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    by_doc = {d.doc_id: d for d in ms.documents}
    report: dict[str, Any] = {"translated": 0, "downgraded": [], "backlinks_added": 0,
                              "unparsed": [], "marker_failures": [],
                              "image_alts": 0, "image_appendix": 0,
                              "translator_notes": 0, "termbook_appendix": 0,
                              "toc_labels": 0, "toc_labels_total": 0}
    translator_notes = translator_notes or {}
    modified: dict[str, bytes] = {}
    translated_images = [r for r in (images or []) if str(r.get("translation", "")).strip()]
    alt_map = {str(r.get("path", "")): str(r.get("translation", "")) for r in translated_images}
    opf_dir = posixpath.dirname(ms.opf_path)
    appendix_path = posixpath.join(opf_dir, IMAGE_APPENDIX_NAME) if opf_dir else IMAGE_APPENDIX_NAME
    # O(1) lookup of the note link that points at a given note unit, built once
    # instead of scanning ms.note_links for every note unit.
    note_link_by_unit: dict[str, NoteLink] = {
        l.note_unit_id: l for l in ms.note_links if l.note_unit_id
    }

    for doc in ms.documents:
        if doc.doc_id == "@opf" or doc.path not in entries:
            continue
        try:
            root, doctype = parse_xml(entries[doc.path])
        except Exception:
            report["unparsed"].append(doc.path)
            continue
        if root is None:
            report["unparsed"].append(doc.path)
            continue
        scanned = scan_document(root)
        for order, s in enumerate(scanned):
            unit = ms.unit(units_id(doc, order)) or (doc.units[order] if order < len(doc.units) else None)
            if unit is None:
                continue
            if s.kind != "orphan":
                s.marker_el.set("data-et-unit", unit.unit_id)
            if unit.kind == "note":
                source_ref = note_link_by_unit.get(unit.unit_id)
                from_doc = by_doc.get(source_ref.from_doc_id) if source_ref else None
                if source_ref and from_doc:
                    rel_href = posixpath.relpath(from_doc.path, start=posixpath.dirname(doc.path) or ".")
                    back_href = f"{rel_href}#{source_ref.ref_id}"
                    if _add_backlink(root, s, back_href):
                        report["backlinks_added"] += 1
                        source_ref.backlink_added = True
            # Notes are written for every confirmed unit, translated or not:
            # all five containers must expose the same count to QA. A note is
            # appended as its own aside, so it never touches the unit's slots.
            if s.kind != "orphan" and translator_notes.get(unit.unit_id):
                _add_translator_note(root, s.marker_el, translator_notes[unit.unit_id])
                report["translator_notes"] += 1
            if unit.translation is None:
                continue
            # Footnote-aware write-back: a paragraph whose labels were piled at
            # the end (or duplicated inline) still has every label in its plain
            # text, so realign it onto the exact slot boundaries before writing.
            # The live unit is never mutated here: only a throwaway copy is.
            write_unit = unit
            if footnotes.detect_misplaced_footnotes(unit):
                aligned, ok = footnotes.align_text_by_footnote_anchors(
                    unit, unit.translation_plain())
                if ok:
                    write_unit = copy.copy(unit)
                    write_unit.translation = aligned
                    write_unit.downgraded = False
            if not _apply_unit(root, s, write_unit):
                plain = write_unit.translation_plain()
                # Second chance before collapsing everything into slot 0: split
                # the plain text at its inline footnote anchors and write each
                # chunk into its own slot. A successful realignment is not a
                # degradation, so it is not reported as downgraded.
                aligned, ok = footnotes.align_text_by_footnote_anchors(unit, plain)
                if ok:
                    probe = copy.copy(unit)
                    probe.translation = aligned
                    if _apply_unit(root, s, probe):
                        report["translated"] += 1
                        continue
                report["marker_failures"].append(unit.unit_id)
                report["downgraded"].append(unit.unit_id)
                unit.downgraded = True
                for k, (node, which) in enumerate(s.slots):
                    # Re-exporting from an already marked file (backlinks,
                    # translator notes) can expose extra text nodes. Those are
                    # structural, not translation slots: leave them untouched.
                    if k >= len(unit.slots):
                        continue
                    if not unit.slots[k].locked:
                        setattr(node, which, plain if k == 0 else "\u200b")
            report["translated"] += 1
        if alt_map:
            report["image_alts"] += _rewrite_image_alts(root, doc.path, alt_map)
        try:
            root.set(XML_LANG, bcp47)
        except (ValueError, TypeError):
            pass
        root.set("lang", bcp47)
        if is_rtl:
            root.set("dir", "rtl")
        modified[doc.path] = etree.tostring(
            root, encoding="utf-8", xml_declaration=True,
            doctype=doctype or None,
        )

    # The noteref anchors need a stable id for back-links.
    for doc in ms.documents:
        if doc.doc_id == "@opf" or doc.path not in modified:
            continue
        root, doctype = parse_xml(modified[doc.path])
        anchors = [a for a in root.iter() if local(a) == "a"]
        used: set[int] = set()
        changed = False
        for link in [l for l in ms.note_links if l.from_doc_id == doc.doc_id]:
            for idx, a in enumerate(anchors):
                if idx in used or attr(a, "href") != link.href:
                    continue
                used.add(idx)  # one anchor per reference, even for repeated notes
                if not attr(a, "id"):
                    a.set("id", link.ref_id)
                    changed = True
                break
        if changed:
            modified[doc.path] = etree.tostring(root, encoding="utf-8", xml_declaration=True,
                                                doctype=doctype or None)

    # OPF: language, translated title, and the optional image-text appendix.
    try:
        opf_root, _ = parse_xml(entries[ms.opf_path])
        # Navigation labels are not ordinary document units in EPUB 2. Reuse
        # the confirmed Chinese text of the matching heading unit; never send
        # these labels through the model a second time.
        targets = _toc_targets(ms)
        doc_paths = {d.path for d in ms.documents}
        nav_paths: set[str] = set()
        for item in opf_root.iter():
            if local(item) != "item" or "nav" not in attr(item, "properties").lower():
                continue
            href = unquote(attr(item, "href"))
            if href:
                full = (posixpath.normpath(posixpath.join(opf_dir, href))
                        if opf_dir else posixpath.normpath(href))
                nav_paths.add(full)
        for name in entries:
            if posixpath.basename(name).lower() in {"nav.xhtml", "toc.xhtml"}:
                nav_paths.add(name)
        for name, data in entries.items():
            low = name.lower()
            if low.endswith(".ncx"):
                try:
                    nav_root, nav_doctype = parse_xml(data)
                    if nav_root is None:
                        continue
                    done, total = _translate_ncx(nav_root, targets, ms, name)
                    report["toc_labels"] += done
                    report["toc_labels_total"] += total
                    if done:
                        modified[name] = etree.tostring(
                            nav_root, encoding="utf-8", xml_declaration=True,
                            doctype=nav_doctype or None)
                except Exception:
                    continue
            elif (name in nav_paths and name not in doc_paths
                    and low.endswith((".xhtml", ".html", ".htm"))):
                try:
                    nav_root, nav_doctype = parse_xml(data)
                    if nav_root is None:
                        continue
                    done, total = _translate_nav_xhtml(nav_root, targets, ms, name)
                    report["toc_labels"] += done
                    report["toc_labels_total"] += total
                    if done:
                        modified[name] = etree.tostring(
                            nav_root, encoding="utf-8", xml_declaration=True,
                            doctype=nav_doctype or None)
                except Exception:
                    continue
        title_unit = ms.unit(ms.title_unit_id)
        for el in opf_root.iter():
            name = local(el)
            if name == "language" and (el.text or "").strip():
                el.text = bcp47
            elif name == "title" and title_unit and title_unit.translation:
                el.text = title_unit.translation_plain()
        if translated_images and include_image_appendix:
            modified[appendix_path] = _image_appendix_xhtml(
                translated_images, opf_dir, target_lang, ms).encode("utf-8")
            report["image_appendix"] = len(translated_images)
            manifest = next((e for e in opf_root.iter() if local(e) == "manifest"), None)
            spine = next((e for e in opf_root.iter() if local(e) == "spine"), None)
            if manifest is not None:
                ids = {attr(i, "id") for i in manifest.iter() if local(i) == "item"}
                if IMAGE_APPENDIX_ID not in ids:
                    item = etree.SubElement(manifest, tag(opf_root, "item"))
                    item.set("id", IMAGE_APPENDIX_ID)
                    item.set("href", posixpath.relpath(appendix_path, start=opf_dir or "."))
                    item.set("media-type", "application/xhtml+xml")
                if spine is not None:
                    idrefs = {attr(i, "idref") for i in spine.iter() if local(i) == "itemref"}
                    if IMAGE_APPENDIX_ID not in idrefs:
                        ref = etree.SubElement(spine, tag(opf_root, "itemref"))
                        ref.set("idref", IMAGE_APPENDIX_ID)

        # Optional end-of-book term concordance. A previous export may already
        # carry one; dropping it removes both the file and its OPF references.
        termbook_path = (posixpath.join(opf_dir, TERMBOOK_APPENDIX_NAME)
                         if opf_dir else TERMBOOK_APPENDIX_NAME)
        manifest = next((e for e in opf_root.iter() if local(e) == "manifest"), None)
        spine = next((e for e in opf_root.iter() if local(e) == "spine"), None)
        if termbook_xhtml:
            modified[termbook_path] = termbook_xhtml.encode("utf-8")
            report["termbook_appendix"] = termbook_xhtml.count("<tr>") - 1
            if manifest is not None:
                ids = {attr(i, "id") for i in manifest.iter() if local(i) == "item"}
                if TERMBOOK_APPENDIX_ID not in ids:
                    item = etree.SubElement(manifest, tag(opf_root, "item"))
                    item.set("id", TERMBOOK_APPENDIX_ID)
                    item.set("href", posixpath.relpath(termbook_path, start=opf_dir or "."))
                    item.set("media-type", "application/xhtml+xml")
                if spine is not None:
                    idrefs = {attr(i, "idref") for i in spine.iter() if local(i) == "itemref"}
                    if TERMBOOK_APPENDIX_ID not in idrefs:
                        ref = etree.SubElement(spine, tag(opf_root, "itemref"))
                        ref.set("idref", TERMBOOK_APPENDIX_ID)
        else:
            if manifest is not None:
                for item in list(manifest):
                    if local(item) == "item" and attr(item, "id") == TERMBOOK_APPENDIX_ID:
                        manifest.remove(item)
            if spine is not None:
                for ref in list(spine):
                    if local(ref) == "itemref" and attr(ref, "idref") == TERMBOOK_APPENDIX_ID:
                        spine.remove(ref)

        # Optional translator/credits page, always last in the spine.
        info_path = (posixpath.join(opf_dir, TRANSLATOR_INFO_NAME)
                     if opf_dir else TRANSLATOR_INFO_NAME)
        manifest = next((e for e in opf_root.iter() if local(e) == "manifest"), None)
        spine = next((e for e in opf_root.iter() if local(e) == "spine"), None)
        if translator_info:
            modified[info_path] = _translator_info_xhtml(
                translator_info, target_lang, ms).encode("utf-8")
            report["translator_info"] = True
            if manifest is not None:
                ids = {attr(i, "id") for i in manifest.iter() if local(i) == "item"}
                if TRANSLATOR_INFO_ID not in ids:
                    item = etree.SubElement(manifest, tag(opf_root, "item"))
                    item.set("id", TRANSLATOR_INFO_ID)
                    item.set("href", posixpath.relpath(info_path, start=opf_dir or "."))
                    item.set("media-type", "application/xhtml+xml")
                if spine is not None:
                    idrefs = {attr(i, "idref") for i in spine.iter() if local(i) == "itemref"}
                    if TRANSLATOR_INFO_ID not in idrefs:
                        ref = etree.SubElement(spine, tag(opf_root, "itemref"))
                        ref.set("idref", TRANSLATOR_INFO_ID)
            meta = next((e for e in opf_root.iter() if local(e) == "metadata"), None)
            if meta is not None:
                contributor = etree.SubElement(meta, tag(opf_root, "contributor"))
                contributor.text = str(translator_info).strip()
        else:
            report["translator_info"] = False
            if manifest is not None:
                for item in list(manifest):
                    if local(item) == "item" and attr(item, "id") == TRANSLATOR_INFO_ID:
                        manifest.remove(item)
            if spine is not None:
                for ref in list(spine):
                    if local(ref) == "itemref" and attr(ref, "idref") == TRANSLATOR_INFO_ID:
                        spine.remove(ref)
        modified[ms.opf_path] = etree.tostring(opf_root, encoding="utf-8", xml_declaration=True)
    except Exception:
        report["unparsed"].append(ms.opf_path)

    marker = {
        "book_id": ms.book_id,
        "generator": "ebook-translator/stage1",
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "source_language": getattr(ms, "source_language", "en"),
        "target_language": target_lang,
        "unit_count": len(ms.all_units()),
    }

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
        names = [n for n in entries if n not in {"mimetype", PROJECT_MARKER}]
        if not termbook_xhtml:
            names = [n for n in names if not n.endswith(TERMBOOK_APPENDIX_NAME)]
        names += [n for n in modified if n not in names]  # generated appendix
        zout.writestr(zipfile.ZipInfo("mimetype"), entries.get("mimetype", b"application/epub+zip"),
                      compress_type=zipfile.ZIP_STORED)
        for name in names:
            zout.writestr(name, modified.get(name, entries.get(name, b"")))
        zout.writestr(PROJECT_MARKER, json.dumps(marker, ensure_ascii=False).encode("utf-8"))

    return out_path, report


def units_id(doc: Document, order: int) -> str:
    return f"{doc.doc_id}-u{order:04d}"


def verify_epub(path: Path, ms: Manuscript | None = None) -> dict[str, Any]:
    """Stage-0 / post-export structural check, including note link targets."""
    entries = read_entries(Path(path))
    id_map: dict[str, set[str]] = {}
    doc_paths: set[str] = set()
    # Parse every XML entry exactly once and reuse the cached roots below.
    parsed_roots: dict[str, Any] = {}
    for name, data in entries.items():
        if not name.lower().endswith((".xhtml", ".html", ".htm", ".opf", ".ncx")):
            continue
        try:
            root, _ = parse_xml(data)
        except Exception:
            continue
        parsed_roots[name] = root
        ids = {e.get("id") for e in root.iter() if isinstance(getattr(e, "tag", None), str) and e.get("id")}
        id_map[posixpath.normpath(name)] = ids
        doc_paths.add(posixpath.normpath(name))
    id_map = {k: v for k, v in id_map.items()}

    result: dict[str, Any] = {
        "documents": len([n for n in entries if n.lower().endswith((".xhtml", ".html", ".htm"))]),
        "entries": len(entries),
        "mimetype_ok": entries.get("mimetype") == b"application/epub+zip",
        "has_project_marker": PROJECT_MARKER in entries,
        "image_appendix": any(n.endswith(IMAGE_APPENDIX_NAME) for n in entries),
        "termbook_appendix": any(n.endswith(TERMBOOK_APPENDIX_NAME) for n in entries),
        "note_links": 0, "valid_links": 0, "broken_links": [],
        "backlinks": 0, "broken_backlinks": [], "translated_markers": 0,
        "translator_notes": 0, "outline_leak": False,
        "toc_labels": 0, "toc_labels_total": 0,
    }
    for name in entries:
        low = name.lower()
        if "et-outline" in low or low.endswith(("outline.json", "facts.json")):
            result["outline_leak"] = True
        if low.endswith(".ncx"):
            root = parsed_roots.get(name)
            if root is None:
                continue
            for nl in root.iter():
                if local(nl) != "navlabel":
                    continue
                label = next((c for c in nl if local(c) == "text"), None)
                if label is None:
                    continue
                text = "".join(label.itertext()).strip()
                if not text:
                    continue
                result["toc_labels_total"] += 1
                orig_label = "".join(label.itertext())
                if bool(text.strip()) and text.strip() != orig_label.strip():
                    result["toc_labels"] += 1
    for name, data in entries.items():
        if name.lower().endswith((".xhtml", ".html", ".htm")):
            root = parsed_roots.get(name)
            if root is None:
                continue
            result["translated_markers"] += sum(1 for e in root.iter() if e.get("data-et-unit"))
            result["translator_notes"] += sum(1 for e in root.iter()
                                              if e.get("data-et-translator-note"))
            for a in root.iter():
                if local(a) != "a":
                    continue
                st = semantic_type(a)
                href = attr(a, "href")
                if "backlink" in st:
                    result["backlinks"] += 1
                    brel, _, banchor = href.partition("#")
                    btarget = (posixpath.normpath(posixpath.join(posixpath.dirname(name), brel))
                               if brel else posixpath.normpath(name))
                    if not (btarget in id_map and (not banchor or banchor in id_map[btarget])):
                        result["broken_backlinks"].append({"from": name, "href": href})
                if "noteref" not in st and "footnote-ref" not in st:
                    continue
                result["note_links"] += 1
                rel, _, anchor = href.partition("#")
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), rel)) if rel else posixpath.normpath(name)
                ok = target in id_map and (not anchor or anchor in id_map[target])
                if ok:
                    result["valid_links"] += 1
                else:
                    result["broken_links"].append({"from": name, "href": href})
    return result


def read_exported_units(path: Path) -> dict[str, Any]:
    """Re-import an exported EPUB and recover unit_id -> current visible text."""
    entries = read_entries(Path(path))
    marker = json.loads(entries[PROJECT_MARKER].decode("utf-8")) if PROJECT_MARKER in entries else {}
    out: dict[str, str] = {}
    for name, data in entries.items():
        if name.endswith(IMAGE_APPENDIX_NAME) or not name.lower().endswith((".xhtml", ".html", ".htm")):
            continue
        try:
            root, _ = parse_xml(data)
        except Exception:
            continue
        for i, s in enumerate(scan_document(root)):
            uid = "" if s.kind == "orphan" else (s.marker_el.get("data-et-unit") or "")
            text = "".join((getattr(n, w) or "") for n, w in s.slots).replace("↩", "")
            if uid:
                out[uid] = text
    return {"book_id": marker.get("book_id", ""), "units": out, "has_marker": bool(marker)}
