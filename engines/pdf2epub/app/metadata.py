"""M8.4 元数据识别与校验。

优先级：用户覆盖 > PDF 内嵌元数据 > 文件名/文本推断。
无法确认的作者留空（绝不使用软件名）；冲突与来源写入 metadata.json。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pymupdf as fitz

_CJK = re.compile(r"[\u3400-\u9fff]")
_LATIN = re.compile(r"[A-Za-z]")


def _clean_title(value: str) -> str:
    value = re.sub(r"\.pdf$", "", value, flags=re.I)
    value = re.sub(r"[_]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip(" -_")
    return value


def _pdf_metadata(project: Path) -> dict[str, Any]:
    for candidate in (project / "pdf" / "repaired.pdf", project / "pdf" / "original.pdf"):
        if candidate.is_file():
            try:
                document = fitz.open(candidate)
                try:
                    return dict(document.metadata or {})
                finally:
                    document.close()
            except Exception:
                continue
    return {}


def _text_language(project: Path) -> tuple[str, float]:
    structure = project / "structure.json"
    if not structure.is_file():
        structure = project / "structure_corrected.json"
    text = ""
    if structure.is_file():
        try:
            data = json.loads(structure.read_text(encoding="utf-8"))
            text = "\n".join(item.get("text", "")
                             for item in data.get("paragraphs", [])[:200])
        except (json.JSONDecodeError, OSError):
            text = ""
    if not text:
        return "", 0.0
    cjk = len(_CJK.findall(text))
    latin = len(_LATIN.findall(text))
    total = max(1, cjk + latin)
    if cjk / total > 0.25:
        return "zh", cjk / total
    if latin / total > 0.5:
        return "en", latin / total
    return "", 0.0


def detect_metadata(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    override = {}
    override_path = project / "metadata_override.json"
    if override_path.is_file():
        try:
            override = json.loads(override_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            override = {}
    pdf = _pdf_metadata(project)
    cover = _cover_fields(project)
    filename = _filename_fields(project)
    text_lang, lang_ratio = _text_language(project)
    source = {
        "pdf_title": pdf.get("title", "") or "",
        "pdf_author": pdf.get("author", "") or "",
        "pdf_language": pdf.get("language", "") or "",
        "text_language": text_lang,
    }

    title = str(override.get("title") or "").strip()
    if not title:
        title = str(pdf.get("title") or "").strip()
    if not title:
        title = cover.get("title", "")
    if not title:
        title = filename.get("title", "")
    if not title:
        title = _source_title(project) or _clean_title(project.name)
    if not title:
        title = "Untitled"

    authors: list[str] = []
    if isinstance(override.get("authors"), list):
        authors = [str(item).strip() for item in override["authors"] if str(item).strip()]
    elif isinstance(override.get("author"), str) and override["author"].strip():
        authors = [override["author"].strip()]
    elif str(pdf.get("author") or "").strip():
        authors = [str(pdf["author"]).strip()]
    elif cover.get("authors"):
        authors = list(cover["authors"])
    elif filename.get("authors"):
        authors = list(filename["authors"])

    language = str(override.get("language") or "").strip()
    if not language:
        language = str(pdf.get("language") or "").strip()
    if not language and text_lang:
        language = text_lang
    if not language:
        language = "zh"

    payload = {
        "title": title,
        "subtitle": str(override.get("subtitle") or "").strip() or cover.get("subtitle", ""),
        "authors": authors,
        "translators": list(override.get("translators") or filename.get("translators") or []),
        "publisher": str(override.get("publisher") or "").strip(),
        "year": str(override.get("year") or "").strip(),
        "language": language,
        "original_language": str(override.get("original_language") or "").strip(),
        "isbn": str(override.get("isbn") or "").strip(),
        "edition": str(override.get("edition") or "").strip(),
        "sources": source,
        "language_confidence": round(lang_ratio, 3),
        "overridden": bool(override),
    }
    output_path = project / "metadata.json"
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    return payload


def _cover_fields(project: Path) -> dict:
    document = project / "document.json"
    if not document.is_file():
        return {}
    try:
        pages = json.loads(document.read_text(encoding="utf-8")).get("pages", [])
    except (json.JSONDecodeError, OSError):
        return {}
    if not pages:
        return {}
    blocks = pages[0].get("blocks", [])
    title_index = next((index for index, block in enumerate(blocks)
                        if block.get("type") == "title"
                        and len((block.get("text") or "").strip()) >= 6), None)
    if title_index is None:
        return {}
    title = " ".join((blocks[title_index].get("text") or "").split())
    if not re.search(r"[A-Za-z]", title):
        return {}
    authors: list[str] = []
    for block in blocks[:title_index]:
        if block.get("type") != "body":
            continue
        for line in (block.get("text") or "").splitlines():
            line = " ".join(line.split())
            words = line.split()
            if (2 <= len(words) <= 3 and line.isupper()
                    and re.fullmatch(r"[A-Z.'-]+(?: [A-Z.'-]+)*", line)
                    and not {"THE", "OF", "AND"} & set(words)):
                authors.append(line.title())
                break
        if authors:
            break
    subtitle = ""
    for block in blocks[title_index + 1:]:
        if block.get("type") != "body":
            continue
        for line in (block.get("text") or "").splitlines():
            line = " ".join(line.split())
            if line.isupper() and 4 <= len(line) <= 120 and "COPY" not in line:
                subtitle = line.title()
                break
        if subtitle:
            break
    return {"title": title, "authors": authors, "subtitle": subtitle}


def _source_title(project: Path) -> str:
    report = project / "report.json"
    if report.is_file():
        try:
            source = json.loads(report.read_text(encoding="utf-8")).get("source", "")
            if source:
                return _clean_title(Path(source).stem)
        except (json.JSONDecodeError, OSError):
            pass
    return ""

def _filename_fields(project: Path) -> dict:
    report = project / "report.json"
    raw = project.name
    if report.is_file():
        try:
            raw = Path(json.loads(report.read_text(encoding="utf-8")).get("source", "")).stem or raw
        except (json.JSONDecodeError, OSError):
            pass
    text = _clean_title(raw)
    text = re.sub(r"\((?:z-library|1lib|z-lib)[^)]*\)", "", text, flags=re.I)
    text = re.sub(r"\(\d+\)\s*$", "", text).strip()
    text = re.sub(r"^\[[^\]]{1,60}\]\s*[A-Za-z]?\d*\s*", "", text).strip()
    authors: list[str] = []
    translators: list[str] = []
    match = re.search(r"\(([^()]*(?:译|著)[^()]*)\)", text)
    title = text
    if match:
        segment = match.group(1)
        title = text[:match.start()].strip()
        parts = re.split(r"[；;]", segment)
        for part in parts:
            part = part.strip()
            if "译" in part:
                translator = re.sub(r"\[[^\]]*\]", "", part).replace("译", "").strip(" 、，,")
                if translator:
                    translators.append(translator)
            elif "著" in part:
                author = re.sub(r"\[[^\]]*\]", "", part).replace("著", "").strip(" 、，,")
                if author:
                    authors.append(author)
        if not authors and parts:
            first = re.sub(r"\[[^\]]*\]", "", parts[0]).replace("著", "").strip(" 、，,")
            if first and "译" not in first and 1 < len(first) <= 30:
                authors.append(first)
    title = title.strip(" -_")
    return {"title": title, "authors": authors, "translators": translators}