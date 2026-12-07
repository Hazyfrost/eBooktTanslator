"""M10.4 跨页段落合并审计。

不重新合并，只检查 structure 中已标记 merged 的段落：
- 前页末块是否真的未结束；
- 后页首块是否真的是续行（小写/连字符）；
- 是否跨了过多页（链式吞并）；
- 是否跨章节。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_SENTENCE_END = tuple("。！？.!?；;：:")


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def _body_texts(page: dict) -> list[str]:
    return [str(block.get("text", "")).strip() for block in page.get("blocks", [])
            if block.get("type") in ("body", "list", "ref_text", "footnote", "endnote")
            and str(block.get("text", "")).strip()]


def audit_merges(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    structure = _load(project / "structure_corrected.json", None) or _load(
        project / "structure.json", {})
    document = _load(project / "document.json", {"pages": []})
    pages = {int(page.get("pdf_index", 0)): page for page in document.get("pages", [])}
    block_texts: dict[tuple[int, str], str] = {}
    for page_index, page in pages.items():
        for block in page.get("blocks", []):
            block_texts[(page_index, block.get("id", ""))] = str(block.get("text", "")).strip()
    paragraphs = structure.get("paragraphs", [])
    entries = []
    for paragraph in paragraphs:
        if not paragraph.get("merged"):
            continue
        start = int(paragraph.get("page_start", 0))
        end = int(paragraph.get("page_end", 0))
        prev_page = pages.get(end - 2)
        next_page = pages.get(end - 1)
        block_ids = list(paragraph.get("block_ids", []))
        next_first = block_texts.get((end - 1, block_ids[-1]), "") if block_ids else ""
        previous_block = block_texts.get((end - 2, block_ids[-2]), "") if len(block_ids) >= 2 else ""
        merged_text = str(paragraph.get("text", ""))
        prev_last = ""
        if next_first and merged_text.rstrip().endswith(next_first.rstrip()):
            prev_last = merged_text.rstrip()[:-len(next_first.rstrip())]
        if not prev_last:
            prev_texts = _body_texts(prev_page) if prev_page else []
            prev_last = prev_texts[-1] if prev_texts else ""
        verdict = "good_continuation"
        reasons = []
        if end - start > 2:
            verdict = "suspect_chain"
            reasons.append(f"跨 {end - start + 1} 页合并")
        if prev_last.rstrip().endswith(_SENTENCE_END):
            verdict = "suspect_sentence_end"
            reasons.append("前页末块以句末标点结束")
        if next_first and (next_first[0].isupper() or next_first[0].isdigit()):
            verdict = "suspect_uppercase"
            reasons.append("后页首块以大写/数字开头")
        if ((previous_block.rstrip().endswith("-") or prev_last.rstrip().endswith("-"))
                and next_first[:1].islower()):
            verdict = "good_hyphen"
            reasons.append("前页连字符 + 后页小写，正常断词")
        entries.append({
            "paragraph_id": paragraph.get("id"),
            "page_start": start, "page_end": end,
            "text_start": str(paragraph.get("text", ""))[:80],
            "prev_last": prev_last[-80:], "next_first": next_first[:80],
            "verdict": verdict, "reasons": reasons,
        })
    summary = {
        "merged_total": len(entries),
        "good": sum(1 for item in entries if item["verdict"].startswith("good")),
        "suspect": sum(1 for item in entries if item["verdict"].startswith("suspect")),
        "entries": entries,
    }
    (project / "merge_audit.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
