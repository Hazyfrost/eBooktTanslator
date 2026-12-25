"""Import a web book: follow an index page, collect chapters, build an EPUB.

Some classics are published as a tree of HTML pages rather than a file: an
index page links a preface and numbered chapters, each chapter has its own
notes, and "next" links chain the pages together. This module fetches that
tree (same host, under the index directory), extracts the readable text,
keeps footnotes as real noteref/note pairs, and assembles a normal EPUB that
the workbench imports like any other book.

Politeness and safety:
  * same host and under the index path only; no external crawling;
  * one request at a time with a small delay, a page-size cap and a hard
    page count cap;
  * links are never executed; only text and images are kept.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import zipfile
from dataclasses import dataclass, field
from . import system_open
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from lxml import etree, html as lhtml

from . import config, references, usage

USER_AGENT = ("EbookTranslator/0.5 (personal local use; one page at a time) "
              "python-httpx")
MAX_PAGES = 120
MAX_BYTES = 8 * 1024 * 1024
MAX_IMAGES = 40
MAX_IMAGE_BYTES = 3 * 1024 * 1024
DELAY_SEC = 0.3
TIMEOUT = 25.0

NAV_WORDS = ("home", "search", "contact", "donate", "next", "previous", "prev",
             "up", "top", "contents", "table of contents", "buy", "download")
BLOCK_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "blockquote", "li",
              "pre", "figcaption", "caption", "dt", "dd"}
INLINE_KEEP = {"em", "i", "strong", "b", "cite", "sup", "sub", "br", "span"}
DROP_TAGS = {"script", "style", "noscript", "nav", "header", "footer", "form",
             "iframe", "svg", "button", "input", "select", "textarea"}
NOTE_ID_RE = re.compile(r"^(?:fn|note|footnote|endnote)[-_]?\d+$", re.I)
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}


@dataclass
class WebPage:
    url: str
    title: str = ""
    kind: str = "body"
    include: bool = True
    order: int = 0
    blocks: list[Any] = field(default_factory=list)
    notes: list[dict[str, str]] = field(default_factory=list)
    images: list[tuple[str, str]] = field(default_factory=list)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, follow_redirects=True,
                        headers={"User-Agent": USER_AGENT})


def _fetch(client: httpx.Client, url: str) -> tuple[bytes, str, str]:
    response = client.get(url)
    response.raise_for_status()
    content_type = (response.headers.get("content-type") or "").lower()
    raw = response.content
    if len(raw) > MAX_BYTES:
        raw = raw[:MAX_BYTES]
    return raw, str(response.url), content_type


def _decode(raw: bytes) -> str:
    return references._decode(raw)


def _html_root(raw: bytes) -> Any:
    """Parse HTML bytes; drop the XML declaration lxml refuses on str input."""
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", _decode(raw))
    return lhtml.fromstring(text)


def _same_book(url: str, index_url: str) -> bool:
    target, base = urlparse(url), urlparse(index_url)
    if target.scheme not in ("http", "https") or target.netloc != base.netloc:
        return False
    prefix = base.path if base.path.endswith("/") else base.path.rsplit("/", 1)[0] + "/"
    return target.path.startswith(prefix)


def _norm(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(fragment="", query=parsed.query).geturl()


def _link_rows(doc: Any, base_url: str, index_url: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for anchor in doc.xpath("//a[@href]"):
        href = (anchor.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        absolute = urljoin(base_url, href)
        if not _same_book(absolute, index_url):
            continue
        path = urlparse(absolute).path.lower()
        if path.endswith((".pdf", ".zip", ".epub", ".mobi", ".azw3")):
            continue
        text = re.sub(r"\s+", " ", "".join(anchor.itertext())).strip()
        rows.append({"url": _norm(absolute), "title": text[:160]})
    return rows


def classify_link(title: str, url: str) -> str:
    text = f"{title} {url}".casefold()
    # An alternate text of the same chapter ("as per First German Edition") is
    # a version variant, not a chapter in the reading order.
    if re.search(r"as per .*edition|variant|alternative (?:version|text)|"
                 r"first .*edition|earlier version|original text|异文|版本对照", text):
        return "variant"
    if re.search(r"preface|foreword|introduction|prologue|序|前言|导言|引言|出版说明|编者", text):
        return "preface"
    if re.search(r"\bnotes?\b|endnotes|footnotes|注释|尾注|注\b", text):
        return "notes"
    if re.search(r"appendix|appendices|afterword|epilogue|glossary|bibliography|"
                 r"附录|后记|跋|词汇表|参考书目", text):
        return "appendix"
    if re.search(r"index|索引", text) and not re.search(r"chapter|章节", text):
        return "index"
    if re.search(r"chapter|part|book|section|\bch\.?\s*\d|第[一二三四五六七八九十百\d]+[章节篇]", text):
        return "body"
    return "body"


def _classify_with_model(adapter: Any, rows: list[dict[str, Any]]) -> None:
    if adapter is None or not rows:
        return
    listing = "\n".join(
        f"<ITEM {i + 1}>标题：{r['title'][:120]}\n网址：{r['url']}</ITEM {i + 1}>"
        for i, r in enumerate(rows[:80]))
    system = (
        "你在为一本网页版书籍整理目录。输入是索引页上的链接（标题＋网址）。"
        "请判断每个链接属于：preface（序言／前言／导言）、body（正文／章节）、"
        "appendix（附录／后记／参考书目）、notes（注释页）、index（索引）、other（站点导航等无关页）。"
        "保持原有顺序，只输出 JSON。\n"
        '输出：{"items":[{"i":1,"kind":"body","why":"简短依据"}]}'
    )
    try:
        result = adapter.complete(system, listing, "web_toc")
        usage.record(int(getattr(result, "tokens_in", 0) or 0),
                     int(getattr(result, "tokens_out", 0) or 0),
                     model=str(getattr(result, "model", "") or getattr(adapter, "model", "")),
                     purpose="web_toc")
        payload = result.payload if isinstance(result.payload, dict) else {}
        allowed = {"preface", "body", "appendix", "notes", "index", "other"}
        for item in payload.get("items") or []:
            try:
                index = int(item.get("i", 0)) - 1
            except (TypeError, ValueError):
                continue
            kind = str(item.get("kind", ""))
            if 0 <= index < len(rows) and kind in allowed:
                rows[index]["kind"] = kind
                rows[index]["why"] = str(item.get("why", ""))[:80]
                rows[index]["by"] = "model"
    except Exception:
        pass


def discover(url: str, use_model: bool = False, adapter: Any = None,
             follow_next: bool = True, max_pages: int = MAX_PAGES,
             delay: float = DELAY_SEC) -> dict[str, Any]:
    """Find the chapter pages linked from an index URL, in reading order."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("请填写完整的 http(s) 网址")
    with _client() as client:
        raw, final_url, content_type = _fetch(client, url)
        if "html" not in content_type and not raw[:1] == b"<":
            raise ValueError("该地址不是 HTML 页面")
        doc = _html_root(raw)
        title_el = doc.find(".//title")
        book_title = (re.sub(r"\s+", " ", title_el.text_content()).strip()
                      if title_el is not None else final_url)
        rows = _link_rows(doc, final_url, final_url)
        seen: set[str] = set()
        items: list[dict[str, Any]] = []
        for row in rows:
            link = row["url"]
            if link in seen or link.rstrip("/") == final_url.rstrip("/"):
                continue
            if row["title"].casefold().strip(" .·") in NAV_WORDS:
                continue
            if not row["title"]:
                continue
            seen.add(link)
            items.append({
                "url": link,
                "title": row["title"],
                "kind": classify_link(row["title"], link),
                "include": classify_link(row["title"], link) in
                           ("preface", "body", "appendix", "notes"),
                "by": "rule",
            })
            if len(items) >= max_pages:
                break
        if use_model:
            _classify_with_model(adapter, items)
            for item in items:
                if item.get("kind") == "other":
                    item["include"] = False
        # A "next" chain catches chapters missing from the index page.
        if follow_next and items:
            extra = _follow_next(client, items[-1]["url"], final_url, seen,
                                 max_pages=max_pages, delay=delay)
            items.extend(extra)
    for index, item in enumerate(items):
        item["order"] = index
    counts: dict[str, int] = {}
    for item in items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return {"ok": True, "url": final_url, "title": book_title,
            "items": items, "stats": {"links": len(items), "kinds": counts},
            "note": "章节顺序按索引页出现顺序排列；可取消勾选不想要的页面。"}


def _follow_next(client: httpx.Client, last_url: str, index_url: str,
                 seen: set[str], max_pages: int, delay: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    current = last_url
    for _ in range(30):
        if len(seen) >= max_pages:
            break
        try:
            time.sleep(max(0.0, delay))
            raw, final_url, content_type = _fetch(client, current)
        except (httpx.HTTPError, ValueError):
            break
        if "html" not in content_type and not raw[:1] == b"<":
            break
        doc = _html_root(raw)
        nxt = None
        for anchor in doc.xpath("//a[@href]"):
            label = re.sub(r"\s+", " ", "".join(anchor.itertext())).strip().casefold()
            if label in ("next", "next chapter", "next page", "→", "›", "下一章", "下一页"):
                candidate = _norm(urljoin(final_url, anchor.get("href") or ""))
                if _same_book(candidate, index_url) and candidate not in seen:
                    nxt = candidate
                    break
        if not nxt:
            break
        seen.add(nxt)
        title = nxt.rsplit("/", 1)[-1]
        out.append({"url": nxt, "title": title, "kind": "body",
                    "include": True, "by": "next"})
        current = nxt
    return out


# ---------- page extraction ----------

def _pick_root(doc: Any) -> Any:
    """Prefer a real content container; fall back to the largest block."""
    for expr in ("//article", "//main", "//*[@id='content']", "//*[@id='main']",
                 "//*[contains(@class,'content')]", "//*[contains(@class,'article')]"):
        nodes = doc.xpath(expr)
        best = max(nodes, key=lambda n: len("".join(n.itertext())), default=None)
        if best is not None and len("".join(best.itertext())) >= 300:
            return best
    body = doc.find(".//body")
    return body if body is not None else doc


def _clean_tree(root: Any) -> None:
    for node in list(root.iter()):
        tag = node.tag.lower() if isinstance(node.tag, str) else ""
        if tag in DROP_TAGS:
            node.drop_tree()
    for node in list(root.iter()):
        tag = node.tag.lower() if isinstance(node.tag, str) else ""
        if tag == "a" or tag in INLINE_KEEP:
            continue
        for attr in list(node.attrib):
            if attr not in ("href", "src", "alt", "id", "epub:type"):
                del node.attrib[attr]


def _note_id(node: Any) -> str:
    return (node.get("id") or "").strip()


def _note_ref_keys(root: Any) -> set[str]:
    """Keys targeted by note-like links only (numbers, [n], sup.enote).

    A cross-reference such as ``[note]`` or ``[S1]`` must not become a footnote.
    """
    keys: set[str] = set()
    pattern = re.compile(r"^\s*[\[(]?\s*\d{1,4}[a-z]?\s*[\])]?\.?\s*$", re.I)
    for anchor in root.xpath(".//a[starts-with(@href, '#')]"):
        key = (anchor.get("href") or "")[1:]
        if not key:
            continue
        text = " ".join("".join(anchor.itertext()).split())
        classes = ((anchor.get("class") or "") + " " +
                   ((anchor.getparent().get("class") or "") if anchor.getparent() is not None else "")).casefold()
        if pattern.match(text) or "enote" in classes or "footnote" in classes or "noteref" in classes:
            keys.add(key)
    return keys


def _collect_notes(root: Any) -> list[dict[str, str]]:
    """Find note blocks by their target key; the block must be a real block.

    Covers Marxists.org's ``<p class="information"><span class="info">…``
    notes as well as classic ``id="fn1"`` footnotes. Only links that look like
    note references are considered, so cross-references stay in the text.
    """
    targets = _note_ref_keys(root)
    notes: list[dict[str, str]] = []
    seen: set[str] = set()
    for element in list(root.iter()):
        if not isinstance(element.tag, str):
            continue
        key = (element.get("name") or element.get("id") or "").strip()
        if not key or key not in targets or key in seen:
            continue
        block = None
        for ancestor in element.iterancestors():
            tag = ancestor.tag.lower() if isinstance(ancestor.tag, str) else ""
            if tag not in ("p", "div", "li", "blockquote"):
                continue
            classes = (ancestor.get("class") or "").casefold()
            text = " ".join("".join(ancestor.itertext()).split())
            looks_note = any(word in classes for word in
                             ("information", "note", "footnote", "endnote", "info"))
            numbered = bool(re.match(r"^\s*\d+[.)]\s*", text))
            if looks_note or numbered:
                block = ancestor
                break
        if block is None:
            continue
        text = " ".join("".join(block.itertext()).split())
        text = re.sub(r"^\d+[.)]\s*", "", text).strip()
        if len(text) < 4:
            continue
        notes.append({"id": key, "text": text[:1200]})
        seen.add(key)
        if block.getparent() is not None:
            block.drop_tree()
    return notes


def _serialize_blocks(root: Any, chapter_href: str, notes_page: str,
                      note_ids: dict[str, int], ref_counter: list[int],
                      images: list[tuple[str, str]], page_url: str) -> list[str]:
    out: list[str] = []
    if root is None:
        return out

    def render_inline(node: Any) -> str:
        tag = node.tag.lower() if isinstance(node.tag, str) else ""
        if tag == "a":
            href = node.get("href") or ""
            ident = href.split("#")[-1]
            if href.startswith("#") and ident in note_ids:
                ref_counter[0] += 1
                number = note_ids[ident]
                return (f'<a epub:type="noteref" href="{notes_page}#n{number}" '
                        f'id="r{ref_counter[0]}">[{number}]</a>')
            absolute = urljoin(page_url, href) if href else ""
            text = _escape("".join(node.itertext()))
            return f'<a href="{_escape(absolute)}">{text}</a>' if absolute else text
        if tag == "br":
            return "<br/>"
        inner = _escape(node.text or "") + "".join(
            render_inline(child) + _escape(child.tail or "") for child in node)
        if tag in ("em", "i", "cite"):
            return f"<em>{inner}</em>"
        if tag in ("strong", "b"):
            return f"<strong>{inner}</strong>"
        if tag in ("sup", "sub"):
            return f"<{tag}>{inner}</{tag}>"
        return inner

    blocks = [node for node in root.iter()
              if isinstance(node.tag, str) and node.tag.lower() in BLOCK_TAGS]
    for node in blocks:
        tag = node.tag.lower()
        # Skip a block nested inside another selected block (except quotes).
        skip = False
        for parent in node.iterancestors():
            ptag = parent.tag.lower() if isinstance(parent.tag, str) else ""
            if ptag in BLOCK_TAGS:
                if not (tag == "p" and ptag == "blockquote"):
                    skip = True
                break
        if skip:
            continue
        if tag == "img":
            continue
        inner = ""
        if node.text:
            inner += _escape(node.text)
        for child in node:
            ctag = child.tag.lower() if isinstance(child.tag, str) else ""
            if ctag == "img":
                src = child.get("src") or ""
                absolute = urljoin(page_url, src)
                if absolute:
                    images.append((absolute, child.get("alt") or ""))
                    number = len(images)
                    inner += f'<img src="images/img{number}{_image_ext(absolute)}" alt="{_escape(child.get("alt") or "")}"/>'
            else:
                inner += render_inline(child)
            inner += _escape(child.tail or "")
        text = re.sub(r"\s+", " ", "".join(node.itertext())).strip()
        if not text:
            continue
        out.append(f"<{tag}>{inner}</{tag}>")
        if len(out) >= 400:
            break
    return out


def _image_ext(url: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    return suffix if suffix in IMAGE_EXT else ".png"


def _escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def extract_page(url: str, raw: bytes, chapter_href: str) -> dict[str, Any]:
    doc = _html_root(raw)
    title = ""
    for tag in ("h1", "h2", "title"):
        node = doc.find(f".//{tag}") if tag != "title" else doc.find(".//title")
        if node is not None:
            text = re.sub(r"\s+", " ", "".join(node.itertext())).strip()
            if text:
                title = text[:160]
                break
    root = _pick_root(doc)
    _clean_tree(root)
    notes = _collect_notes(root)
    note_ids = {note["id"]: index + 1 for index, note in enumerate(notes)}
    images: list[tuple[str, str]] = []
    ref_counter = [0]
    blocks = _serialize_blocks(root, chapter_href, "notes.xhtml", note_ids,
                               ref_counter, images, url)
    return {"title": title, "blocks": blocks, "notes": notes, "images": images}


# ---------- EPUB ----------

CONTAINER = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""


def _xhtml(title: str, body: str, extra_ns: bool = True) -> str:
    ns = ' xmlns:epub="http://www.idpf.org/2007/ops"' if extra_ns else ""
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml"{ns} lang="en">\n'
            f'<head><title>{_escape(title)}</title></head>\n<body>\n{body}\n</body></html>')


def build_epub(pages: list[WebPage], title: str = "", author: str = "",
               out_path: Path | None = None, delay: float = DELAY_SEC,
               local_images: dict[str, bytes] | None = None) -> Path:
    """Assemble the fetched pages into a valid EPUB 3 (with real note links).

    ``local_images`` maps names already used in the blocks (``images/x.jpg``) to
    their bytes, for callers that have the pictures at hand.
    """
    pages = [page for page in pages if page.include and page.blocks]
    if not pages:
        raise ValueError("没有可导入的正文页面")
    out_path = Path(out_path or (config.DATA_DIR / "web_books" /
                                 f"web-{int(time.time())}.epub"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    book_title = title or pages[0].title or "Web book"

    image_files: dict[str, str] = {}      # url -> "images/imgN.ext"
    image_blobs: list[tuple[str, bytes]] = list((local_images or {}).items())
    chapter_docs: list[tuple[str, str, str]] = []
    note_rows: list[tuple[str, int, int, str]] = []   # chapter, local ref, number, text
    note_number = 0
    with _client() as client:
        for index, page in enumerate(pages, 1):
            href = f"ch{index:03d}.xhtml"
            blocks = list(page.blocks)
            # Images belong to this page in the order the extractor met them.
            for local, (url, alt) in enumerate(page.images, 1):
                if url not in image_files:
                    if len(image_files) >= MAX_IMAGES:
                        continue
                    try:
                        time.sleep(max(0.0, delay))
                        raw, _final, _ctype = _fetch(client, url)
                    except (httpx.HTTPError, ValueError):
                        continue
                    if not raw or len(raw) > MAX_IMAGE_BYTES:
                        continue
                    ext = _image_ext(url)
                    name = f"images/img{len(image_files) + 1}{ext}"
                    image_files[url] = name
                    image_blobs.append((name, raw))
                target = image_files.get(url)
                if target and local <= len(page.images):
                    ext = _image_ext(url)
                    blocks = [block.replace(f"images/img{local}{ext}\"", target + "\"")
                              for block in blocks]
            # Footare renumbered globally; backlinks point at the chapter.
            local_notes = {}
            for local in range(1, len(page.notes) + 1):
                note_number += 1
                local_notes[local] = note_number
                note_rows.append((href, local, note_number,
                                  page.notes[local - 1].get("text", "")))
            for local, number in local_notes.items():
                blocks = [block.replace(f"notes.xhtml#n{local}\"",
                                        f"notes.xhtml#n{number}\"") for block in blocks]
            chapter_docs.append((href, page.title or f"第 {index} 节", "\n".join(blocks)))

    notes_doc = ""
    if note_rows:
        items = [f'<aside epub:type="footnote" id="n{number}">'
                 f'<p><a epub:type="backlink" href="{chapter}#r{local}">↩</a> '
                 f'{_escape(text)}</p></aside>'
                 for chapter, local, number, text in note_rows]
        notes_doc = _xhtml("注释", "\n".join(items))

    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>']
    spine = []
    for index, (href, _title, _body) in enumerate(chapter_docs, 1):
        manifest.append(f'<item id="ch{index}" href="{href}" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="ch{index}"/>')
    for index, (name, _raw) in enumerate(image_blobs, 1):
        ext = Path(name).suffix.lower().strip(".")
        media = "image/svg+xml" if ext == "svg" else f"image/{'jpeg' if ext == 'jpg' else ext}"
        manifest.append(f'<item id="img{index}" href="{name}" media-type="{media}"/>')
    if notes_doc:
        manifest.append('<item id="notes" href="notes.xhtml" media-type="application/xhtml+xml"/>')
        spine.append('<itemref idref="notes"/>')

    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="en">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>{_escape(book_title)}</dc:title>
    <dc:language>en</dc:language>
    <dc:creator>{_escape(author or "")}</dc:creator>
    <dc:identifier id="bookid">et-web-{int(time.time())}</dc:identifier>
  </metadata>
  <manifest>
    {chr(10).join("    " + x for x in manifest)}
  </manifest>
  <spine toc="ncx">
    {chr(10).join("    " + x for x in spine)}
  </spine>
</package>"""

    nav_items = "\n".join(
        f'<li><a href="{href}">{_escape(title_)}</a></li>'
        for href, title_, _body in chapter_docs)
    nav = _xhtml("目录", f'<nav epub:type="toc"><h1>目录</h1><ol>{nav_items}</ol></nav>')
    ncx_points = "\n".join(
        f'<navPoint id="p{i}" playOrder="{i}"><navLabel><text>{_escape(t)}</text></navLabel>'
        f'<content src="{h}"/></navPoint>'
        for i, (h, t, _b) in enumerate(chapter_docs, 1))
    ncx = f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head/><docTitle><text>{_escape(book_title)}</text></docTitle>
  <navMap>{ncx_points}</navMap>
</ncx>"""

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/nav.xhtml", nav)
        z.writestr("OEBPS/toc.ncx", ncx)
        for href, title_, body in chapter_docs:
            z.writestr(f"OEBPS/{href}", _xhtml(title_, body))
        if notes_doc:
            z.writestr("OEBPS/notes.xhtml", notes_doc)
        for name, raw in image_blobs:
            z.writestr(f"OEBPS/{name}", raw)
    return out_path


# ---------- export the generated EPUB ----------

WEB_DIR = config.DATA_DIR / "web_books"


def _safe_title(text: str, fallback: str = "web-book") -> str:
    name = re.sub(r"[^\w.\-\u4e00-\u9fff ]+", "_", str(text or "")).strip(" ._")
    return (name or fallback)[:80]


def _web_source(source: str | Path) -> Path:
    """Only files this feature generated may be exported/downloaded."""
    resolved = Path(source).expanduser().resolve()
    root = WEB_DIR.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("只能导出由「从网页导入一本书」生成的文件") from exc
    if not resolved.is_file():
        raise ValueError("要导出的 EPUB 已不存在，请重新生成")
    return resolved


def _epub_title(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if name.endswith(".opf"):
                    text = z.read(name).decode("utf-8", "replace")
                    match = re.search(r"<dc:title[^>]*>(.*?)</dc:title>", text, re.S)
                    if match:
                        return re.sub(r"\s+", " ", match.group(1)).strip()[:120]
    except (zipfile.BadZipFile, KeyError, OSError):
        pass
    return path.stem


def list_books(limit: int = 30) -> dict[str, Any]:
    WEB_DIR.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for path in sorted(WEB_DIR.glob("*.epub"), key=lambda p: p.stat().st_mtime,
                       reverse=True)[:max(1, min(limit, 100))]:
        try:
            stat = path.stat()
        except OSError:
            continue
        rows.append({"path": str(path), "filename": path.name,
                     "title": _epub_title(path), "size": stat.st_size,
                     "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")})
    documents = Path.home() / "Documents"
    return {"items": rows, "total": len(rows),
            "default_dir": str(documents if documents.is_dir() else Path.home())}


def export_epub(source: str | Path, target: str | Path,
                overwrite: bool = False) -> dict[str, Any]:
    """Copy a generated web-book EPUB to a user-chosen location."""
    src = _web_source(source)
    raw = str(target or "").strip()
    if not raw:
        raise ValueError("请填写保存位置")
    dest = Path(os.path.expandvars(os.path.expanduser(raw)))
    looks_file = dest.suffix.lower() == ".epub"
    if not looks_file:
        dest = dest / f"{_safe_title(_epub_title(src), src.stem)}.epub"
    if dest.exists() and not overwrite:
        raise ValueError(f"目标已存在：{dest}\n如需覆盖，请勾选「覆盖同名文件」")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    except PermissionError as exc:
        raise ValueError(
            f"当前运行的程序账户没有写入权限：{dest}\n"
            "请改用「选择位置保存…」（由浏览器写入，Chrome/Edge 支持），"
            "或把目标改到工作区目录/下载目录。") from exc
    return {"ok": True, "path": str(dest), "size": dest.stat().st_size,
            "source": str(src), "title": _epub_title(src)}


def _launch_explorer(folder: Path, select: bool = False) -> None:
    """Open a folder with the system file manager.

    ``os.startfile`` is used for folders: it goes through the shell and does
    not depend on ``explorer.exe`` argument quoting (which silently fails for
    paths containing spaces). Selecting a file is not required by the UI.
    """
    system_open.open_folder(folder, select=select)


def reveal(path: str | Path) -> dict[str, Any]:
    """Open the containing folder of a generated/exported EPUB."""
    raw = str(path or "").strip()
    if not raw:
        raise ValueError("请提供要打开的路径")
    target = Path(os.path.expandvars(os.path.expanduser(raw))).resolve()
    if not target.exists():
        raise ValueError(f"路径不存在：{target}")
    folder = target.parent if target.is_file() else target
    try:
        _launch_explorer(folder, False)
        return {"ok": True, "opened": True, "path": str(target),
                "folder": str(folder), "selected": False}
    except OSError as exc:
        # Sandboxed/limited accounts cannot start a shell process. Return the
        # folder so the UI can copy the path for the user instead of failing.
        return {"ok": False, "opened": False, "path": str(target),
                "folder": str(folder), "selected": False,
                "error": f"当前运行环境不允许打开资源管理器（{exc}）；可复制文件夹路径后手动打开。"}


# ---------- orchestration ----------

def import_web_book(url: str, items: list[dict[str, Any]] | None = None,
                    title: str = "", author: str = "", use_model: bool = False,
                    adapter: Any = None, import_project: bool = True) -> dict[str, Any]:
    """Discover (unless items are given), fetch, build the EPUB and import it."""
    data = discover(url, use_model=use_model, adapter=adapter) if not items else {
        "items": items, "title": title, "url": url}
    chosen = [item for item in (items or data["items"]) if item.get("include", True)]
    if not chosen:
        raise ValueError("没有选中任何章节")
    pages: list[WebPage] = []
    with _client() as client:
        for index, item in enumerate(chosen):
            page_url = item.get("url", "")
            if not page_url:
                continue
            try:
                time.sleep(DELAY_SEC)
                raw, final_url, content_type = _fetch(client, page_url)
            except (httpx.HTTPError, ValueError) as exc:
                pages.append(WebPage(url=page_url, title=item.get("title", ""),
                                     kind=item.get("kind", "body"), order=index,
                                     blocks=[f"<p>（抓取失败：{_escape(str(exc))[:120]}）</p>"]))
                continue
            if "html" not in content_type and not raw[:1] == b"<":
                continue
            extracted = extract_page(final_url, raw, f"ch{index + 1:03d}.xhtml")
            pages.append(WebPage(url=final_url,
                                 title=item.get("title") or extracted["title"],
                                 kind=item.get("kind", "body"), order=index,
                                 blocks=extracted["blocks"],
                                 notes=extracted["notes"],
                                 images=extracted["images"]))
    epub = build_epub(pages, title=title or data.get("title", ""), author=author)
    documents_dir = Path.home() / "Documents"
    suggested = (documents_dir if documents_dir.is_dir() else Path.home()) / (
        _safe_title(_epub_title(epub), "web-book") + ".epub")
    if not import_project:
        from . import epub_io
        parsed, report = epub_io.parse_epub(epub)
        return {
            "ok": True, "imported": False, "book_id": "", "title": parsed.title,
            "documents": len(parsed.documents),
            "units": sum(len(doc.units) for doc in parsed.documents),
            "note_links": report.get("note_links", 0),
            "epub_path": str(epub), "suggested_path": str(suggested),
            "pages": [{"url": page.url, "title": page.title, "kind": page.kind,
                       "notes": len(page.notes), "images": len(page.images)}
                      for page in pages],
            "report": report,
        }
    from .pipeline import import_book
    ms, report = import_book(epub)
    return {
        "ok": True, "imported": True, "book_id": ms.book_id, "title": ms.title,
        "documents": len(ms.documents),
        "units": sum(len(doc.units) for doc in ms.documents),
        "note_links": report.get("note_links", 0),
        "epub_path": str(epub), "suggested_path": str(suggested),
        "pages": [{"url": page.url, "title": page.title, "kind": page.kind,
                   "notes": len(page.notes), "images": len(page.images)}
                  for page in pages],
        "report": report,
    }
