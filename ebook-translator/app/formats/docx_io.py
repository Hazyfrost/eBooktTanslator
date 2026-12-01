"""DOCX (.docx) adapter.

A DOCX is an OPC zip package. Only the text nodes (w:t) inside translatable XML
parts are rewritten; every other part - styles, numbering, relationships,
images, headers' binary payloads - is copied byte-for-byte. The project marker
lives in the zip archive comment, so no extra part is added to the package.
"""
from __future__ import annotations

import json
import posixpath
import re
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

from ..manuscript import Manuscript, NoteLink
from . import common as C, image_io as I, notes_io as N, termbook_io as TB

EXTENSIONS = (".docx",)
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{W_NS}}}"
XML_PARSER = etree.XMLParser(resolve_entities=False, recover=True,
                             huge_tree=True, remove_blank_text=False)
PART_RE = re.compile(r"^word/(document|footnotes|endnotes|header\d*|footer\d*)\.xml$", re.I)
MARKER_COMMENT = "et-project:"
STYLE_RE = re.compile(r"heading|title|titre", re.I)
NOTE_STYLE_RE = re.compile(r"footnote|endnote", re.I)


def local(el: Any) -> str:
    tag = getattr(el, "tag", "")
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def wattr(el: Any, name: str) -> str:
    return el.get(W + name) or el.get(name) or ""


def _text_parts(names: list[str]) -> list[str]:
    priority = {"document": 0, "footnotes": 1, "endnotes": 2,
                "header": 3, "footer": 4}

    def key(n: str) -> tuple[int, str]:
        m = PART_RE.match(n)
        base = m.group(1).lower().rstrip("0123456789") if m else "zzz"
        return (priority.get(base, 9), n.lower())

    return sorted((n for n in names if PART_RE.match(n)), key=key)


def _paragraphs(root: Any) -> list[Any]:
    return [el for el in root.iter() if el.tag == W + "p"]


def _nearest_p(el: Any) -> Any:
    cur = el.getparent()
    while cur is not None:
        if cur.tag == W + "p":
            return cur
        cur = cur.getparent()
    return None


def _style_kind(p: Any) -> tuple[str, str]:
    style = ""
    for child in p.iterchildren():
        if child.tag == W + "pPr":
            for node in child.iter():
                if node.tag == W + "pStyle":
                    style = wattr(node, "val")
                    break
            break
    low = style.lower()
    if STYLE_RE.search(low):
        level = re.search(r"(\d)", low)
        return "heading", "h" + (level.group(1) if level else "2")
    if NOTE_STYLE_RE.search(low):
        return "note", "p"
    if "caption" in low:
        return "caption", "p"
    if "list" in low or "listparagraph" in low:
        return "list_item", "li"
    return "para", "p"


def _container_kind(p: Any) -> str:
    """footnote / endnote separator paragraphs carry no prose."""
    cur = p.getparent()
    while cur is not None:
        if cur.tag in (W + "footnote", W + "endnote"):
            ctype = wattr(cur, "type").lower()
            if ctype in ("separator", "continuationseparator"):
                return "skip"
            break
        cur = cur.getparent()
    return "ok"


def scan_part(root: Any, doc_id: str, part_name: str,
              part_index: int) -> tuple[list[C.Block], dict[str, str]]:
    """Return blocks plus an XPath -> unit_id owner map for note linking.

    lxml element proxies are not guaranteed to keep a stable Python id(), so
    paths (not object identities) are used as keys.
    """
    blocks: list[C.Block] = []
    owner: dict[str, str] = {}
    tree = root.getroottree()
    paragraphs = _paragraphs(root)
    for p in paragraphs:
        if _container_kind(p) == "skip":
            continue
        slots: list[C.SlotRef] = []
        for el in p.iter():
            if el.tag != W + "t":
                continue
            if _nearest_p(el) is not p:
                continue
            text = el.text or ""
            if not text.strip():
                continue
            slots.append(C.SlotRef(original=text, node=el, attr="text"))
        if not slots:
            continue
        # order must be the *unit* index, not the paragraph index: context.card
        # looks up doc.units[unit.order - 1] for the previous translation.
        order = len(blocks)
        uid = C.unit_id(part_index, order)
        kind, tag = _style_kind(p)
        blocks.append(C.Block(
            unit_id=uid, doc_id=doc_id, kind=kind, chapter=part_name,
            order=order, slots=slots, tag=tag,
        ))
        owner[tree.getpath(p)] = uid
    return blocks, owner


def _read_entries(path: Path) -> tuple[dict[str, bytes], list[zipfile.ZipInfo], str]:
    with zipfile.ZipFile(path) as zin:
        infos = zin.infolist()
        entries = {i.filename: zin.read(i.filename) for i in infos}
        comment = (zin.comment or b"").decode("utf-8", "replace")
    return entries, infos, comment


def _marker(comment: str) -> dict[str, Any]:
    if not comment.startswith(MARKER_COMMENT):
        return {}
    try:
        data = json.loads(comment[len(MARKER_COMMENT):])
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def parse(path: Path) -> tuple[Manuscript, dict[str, Any]]:
    path = Path(path)
    entries, _infos, comment = _read_entries(path)
    marker = _marker(comment)
    parts = _text_parts(list(entries))
    if "word/document.xml" not in entries:
        raise ValueError("这不是有效的 .docx 文件（缺少 word/document.xml）")
    title = path.stem
    ms = C.new_manuscript(marker.get("book_id", ""), title, str(path), "docx")
    unparsed: list[str] = []
    all_owners: dict[str, str] = {}
    roots: dict[str, Any] = {}
    trees: dict[str, Any] = {}
    for i, part in enumerate(parts):
        try:
            root = etree.fromstring(TB.strip_docx_xml(entries[part]), XML_PARSER)
        except Exception:
            unparsed.append(part)
            continue
        roots[part] = root
        trees[part] = root.getroottree()
        blocks, owner = scan_part(root, f"d{i:03d}", part, i)
        all_owners.update(owner)
        ms.documents.append(C.document(f"d{i:03d}", part, part.rsplit("/", 1)[-1],
                                       blocks, spine_order=i))
        if i == 0:
            first = next((b for b in blocks if b.kind == "heading"), None)
            if first and first.slots:
                title = "".join(s.original for s in first.slots).strip()[:200]
                ms.title = title

    by_uid = {u.unit_id: u for u in ms.all_units()}
    note_units: dict[str, list[str]] = {}
    for part in parts:
        root = roots.get(part)
        if root is None or not re.search(r"(footnotes|endnotes)\.xml", part, re.I):
            continue
        tree = trees[part]
        for container in root.iter():
            if container.tag not in (W + "footnote", W + "endnote"):
                continue
            if wattr(container, "type").lower() in ("separator", "continuationseparator"):
                continue
            nid = wattr(container, "id")
            uids = [all_owners[tree.getpath(p)] for p in _paragraphs(container)
                    if tree.getpath(p) in all_owners]
            if nid and uids:
                note_units[f"{part}:{nid}"] = uids

    link_count = 0
    for part in parts:
        root = roots.get(part)
        if root is None:
            continue
        tree = trees[part]
        for ref in root.iter():
            if ref.tag not in (W + "footnoteReference", W + "endnoteReference"):
                continue
            p = _nearest_p(ref)
            from_uid = all_owners.get(tree.getpath(p)) if p is not None else ""
            if not from_uid:
                continue
            kind = "footnotes.xml" if ref.tag == W + "footnoteReference" else "endnotes.xml"
            ids = note_units.get(f"word/{kind}:{wattr(ref, 'id')}", [])
            u = by_uid.get(from_uid)
            if not u:
                continue
            for note_uid in ids[:1]:
                if note_uid not in u.note_refs:
                    u.note_refs.append(note_uid)
                nu = by_uid.get(note_uid)
                if nu and from_uid not in nu.linked_notes:
                    nu.linked_notes.append(from_uid)
                ms.note_links.append(NoteLink(
                    ref_id=f"et-ref-{link_count}", from_doc_id=u.doc_id,
                    from_unit_id=from_uid, href=f"#{wattr(ref, 'id')}",
                    note_doc_id=note_uid.split("-")[0], note_unit_id=note_uid,
                    note_anchor=wattr(ref, "id")))
                link_count += 1
    ms.toc = [{"label": u.source_plain()[:120], "href": ""}
              for u in ms.all_units() if u.kind == "heading"][:60]
    report = C.parse_report(ms, "docx", marker.get("book_id", ""), unparsed)
    return ms, report


def _rewrite_image_alts(root: Any, part: str, entries: dict[str, bytes],
                        images: list[dict[str, Any]] | None,
                        report: dict[str, Any]) -> None:
    """Only wp:docPr/@descr changes; the drawing and the image binary stay put."""
    by_name = I.alt_map(images)
    if not by_name:
        return
    by_path = {str(r.get("path", "")): str(r.get("translation", ""))
               for r in I.translated(images)}
    rel_name = posixpath.join(posixpath.dirname(part), "_rels",
                              posixpath.basename(part) + ".rels")
    rels: dict[str, str] = {}
    try:
        rel_root = etree.fromstring(entries[rel_name])
        for rel in rel_root:
            if rel.get("Id") and rel.get("Target"):
                rels[rel.get("Id")] = rel.get("Target")
    except Exception:
        pass
    for el in root.iter():
        if local(el) != "blip":
            continue
        rid = next((v for k, v in el.attrib.items()
                    if k.endswith("}embed") or k == "embed"), "")
        target = rels.get(rid, "").lstrip("/")
        path = posixpath.normpath(posixpath.join(posixpath.dirname(part), target)) if target else ""
        translation = by_path.get(path) or by_name.get(posixpath.basename(path), "")
        if not translation:
            continue
        for anc in el.iterancestors():
            # docPr is a sibling of a:graphic inside wp:inline, not an ancestor.
            docpr = (anc if local(anc) == "docPr" else
                     next((d for d in anc.iter() if local(d) == "docPr"), None))
            if docpr is not None:
                docpr.set("descr", translation[:400])
                report["image_alts"] += 1
                break


def _append_image_notes(root: Any, images: list[dict[str, Any]],
                        report: dict[str, Any]) -> None:
    body = next((e for e in root.iter() if e.tag == W + "body"), None)
    if body is None:
        return
    wrapper = etree.fromstring(
        '<root xmlns:w="' + W_NS + '">' + I.docx_paragraphs(images) + "</root>",
        XML_PARSER)
    sect = next((e for e in list(body) if e.tag == W + "sectPr"), None)
    at = list(body).index(sect) if sect is not None else len(body)
    for n, p in enumerate(list(wrapper)):
        body.insert(at + n, p)
    report["image_appendix"] = len(I.translated(images))


def build(ms: Manuscript, out_path: Path, source_path: Path | None = None,
          images: list[dict[str, Any]] | None = None,
          include_image_appendix: bool = True,
          translator_notes: dict[str, str] | None = None,
          termbook_rows: list[tuple[str, str]] | None = None,
          translator_info: str = "") -> tuple[Path, dict[str, Any]]:
    source = Path(source_path or ms.source_epub)
    entries, infos, _comment = _read_entries(source)
    parts = _text_parts(list(entries))
    report = C.build_report()
    modified: dict[str, bytes] = {}
    for i, part in enumerate(parts):
        doc_id = f"d{i:03d}"
        if ms.document(doc_id) is None:
            continue
        try:
            root = etree.fromstring(TB.strip_docx_xml(entries[part]), XML_PARSER)
        except Exception:
            report["unparsed"].append(part)
            continue
        blocks, owner = scan_part(root, doc_id, part, i)
        C.write_back(blocks, ms, report)
        if include_image_appendix:
            _rewrite_image_alts(root, part, entries, images, report)
        # A confirmed translator note becomes its own paragraph *after* the
        # unit's paragraph. Resolve every owner path before inserting: lxml
        # getpath() uses sibling positions, which shift as paragraphs are added.
        tree = root.getroottree()
        targets = [(p, (translator_notes or {}).get(owner.get(tree.getpath(p), "")))
                   for p in _paragraphs(root)]
        for p, note in targets:
            if not note or p.getparent() is None:
                continue
            wrapper = etree.fromstring(
                '<root xmlns:w="' + W_NS + '">' + N.docx_paragraph(note) + "</root>",
                XML_PARSER)
            parent = p.getparent()
            parent.insert(parent.index(p) + 1, wrapper[0])
            report["translator_notes"] += 1
        modified[part] = etree.tostring(root, encoding="UTF-8",
                                        xml_declaration=True, standalone=True)

    if termbook_rows and "word/document.xml" in modified:
        root = etree.fromstring(modified["word/document.xml"], XML_PARSER)
        body = next((e for e in root.iter() if e.tag == W + "body"), None)
        if body is not None:
            wrapper = etree.fromstring(
                '<root xmlns:w="' + W_NS + '">' + TB.docx_paragraphs(termbook_rows)
                + "</root>", XML_PARSER)
            sect = next((e for e in list(body) if e.tag == W + "sectPr"), None)
            at = list(body).index(sect) if sect is not None else len(body)
            for n, p in enumerate(list(wrapper)):
                body.insert(at + n, p)
            modified["word/document.xml"] = etree.tostring(
                root, encoding="UTF-8", xml_declaration=True, standalone=True)
            report["termbook_appendix"] = len(termbook_rows)

    if include_image_appendix and images and "word/document.xml" in modified:
        root = etree.fromstring(modified["word/document.xml"], XML_PARSER)
        _append_image_notes(root, images, report)
        modified["word/document.xml"] = etree.tostring(
            root, encoding="UTF-8", xml_declaration=True, standalone=True)

    if translator_info and "word/document.xml" in modified:
        from . import translator_io as TR
        root = etree.fromstring(modified["word/document.xml"], XML_PARSER)
        body = next((e for e in root.iter() if e.tag == W + "body"), None)
        xml = TR.docx_paragraphs(translator_info)
        if body is not None and xml:
            wrapper = etree.fromstring(
                '<root xmlns:w="' + W_NS + '">' + xml + "</root>", XML_PARSER)
            sect = next((e for e in list(body) if e.tag == W + "sectPr"), None)
            at = list(body).index(sect) if sect is not None else len(body)
            for n, p in enumerate(list(wrapper)):
                body.insert(at + n, p)
            modified["word/document.xml"] = etree.tostring(
                root, encoding="UTF-8", xml_declaration=True, standalone=True)
            report["translator_info"] = True

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    marker = C.marker_payload(ms.book_id, ms, "docx")
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
        zout.comment = (MARKER_COMMENT + json.dumps(marker, ensure_ascii=False,
                                                    separators=(",", ":"))).encode("utf-8")
        for info in infos:
            zout.writestr(info, modified.get(info.filename, entries[info.filename]))
    report["documents"] = len(parts)
    report["parts"] = parts
    return out_path, report


def _xml_skeleton(data: bytes) -> str:
    """Serialize with all w:t contents blanked: only text may differ."""
    try:
        root = etree.fromstring(TB.strip_docx_xml(data), XML_PARSER)
    except Exception:
        return ""
    xml = etree.tostring(root, encoding="UTF-8", xml_declaration=True,
                         standalone=True).decode("utf-8", "replace")
    xml = re.sub(r"(<[A-Za-z0-9_]+:t(?:\s[^>]*)?>)[\s\S]*?(</[A-Za-z0-9_]+:t>)",
                  r"\1\2", xml)
    # Image-text translation is allowed to change only the alt description.
    return re.sub(r'\sdescr="[^"]*"', "", xml)


def verify(path: Path, ms: Manuscript | None = None) -> dict[str, Any]:
    path = Path(path)
    result = C.verify_report()
    with zipfile.ZipFile(path) as zin:
        result["has_project_marker"] = bool(_marker((zin.comment or b"").decode("utf-8", "replace")))
        result["bad_zip_entry"] = zin.testzip()
        names = zin.namelist()
        result["entries"] = len(names)
        result["outline_leak"] = any("et-outline" in n.lower() or
                                     n.lower().endswith(("outline.json", "facts.json"))
                                     for n in names)
        parts = _text_parts(names)
        result["documents"] = len(parts)
        result["translated_markers"] = sum(
            1 for n in parts for _ in re.findall(rb"<w:t(?:\s[^>]*)?>",
                                                 TB.strip_docx_xml(zin.read(n))))
        result["termbook_appendix"] = b"ETTermbook" in zin.read("word/document.xml")
        result["image_appendix"] = b"ETImageNote" in zin.read("word/document.xml")
        result["translator_notes"] = sum(N.count_in_docx(zin.read(n)) for n in parts)
        result["structure_preserved"] = True
        result["parts"] = parts
        if ms and Path(ms.source_epub).exists():
            with zipfile.ZipFile(ms.source_epub) as src:
                for n in parts:
                    if n not in src.namelist():
                        result["structure_preserved"] = False
                        break
                    if _xml_skeleton(src.read(n)) != _xml_skeleton(zin.read(n)):
                        result["structure_preserved"] = False
                        break
    result["mimetype_ok"] = not result["bad_zip_entry"] and "word/document.xml" in names
    if ms and Path(ms.source_epub).exists():
        src_units = read_exported_units(Path(ms.source_epub))["units"]
        out_units = read_exported_units(path)["units"]
        result["unit_count_matches"] = set(src_units) == set(out_units)
    return result


def read_exported_units(path: Path) -> dict[str, Any]:
    path = Path(path)
    entries, _infos, comment = _read_entries(path)
    marker = _marker(comment)
    units: dict[str, str] = {}
    segments: dict[str, list[str]] = {}
    for i, part in enumerate(_text_parts(list(entries))):
        try:
            root = etree.fromstring(TB.strip_docx_xml(entries[part]), XML_PARSER)
        except Exception:
            continue
        blocks, _ = scan_part(root, f"d{i:03d}", part, i)
        for b in blocks:
            units[b.unit_id] = "".join(s.original for s in b.slots)
            segments[b.unit_id] = [s.original for s in b.slots]
    return {"book_id": marker.get("book_id", ""), "units": units,
            "segments": segments, "has_marker": bool(marker)}
