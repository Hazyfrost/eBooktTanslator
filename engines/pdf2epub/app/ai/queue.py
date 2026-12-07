"""复核队列：把 AI 不确定、OCR 低置信、版面冲突、未匹配脚注集中到一个列表。

队列只读现有结果，不改动文本；M6 GUI 会把它作为人工复核入口。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .corrector import Correction


def build_review_queue(project_dir: str | Path, structure: dict[str, Any],
                       corrections: list[Correction], *,
                       low_confidence: float = 0.85) -> list[dict[str, Any]]:
    project = Path(project_dir)
    queue: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, item_id: str, page: int, text: str, reason: str,
            score: float | None = None) -> None:
        key = (kind, item_id)
        if key in seen:
            return
        seen.add(key)
        queue.append({"type": kind, "id": item_id, "page": page, "text": text[:500],
                      "reason": reason,
                      "score": round(score, 4) if score is not None else None})

    for correction in corrections:
        if correction.status in ("review", "rejected"):
            add("ai_correction", correction.paragraph_id, correction.page,
                correction.original,
                f"{correction.status}: {correction.reason}", correction.confidence)

    for note in structure.get("notes", []):
        if not note.get("matched"):
            add("unmatched_note", note.get("id", ""), int(note.get("page", 0)),
                note.get("text", ""), "脚注未匹配到正文标记")

    document_path = project / "document.json"
    if document_path.is_file():
        document = json.loads(document_path.read_text(encoding="utf-8"))
        for page in document.get("pages", []):
            for block in page.get("blocks", []):
                if block.get("conflict"):
                    add("layout_conflict", block.get("id", ""),
                        int(page.get("pdf_index", 0)) + 1, block.get("text", ""),
                        "OCR 与 MinerU 文本不一致",
                        block.get("confidence"))
                elif block.get("lines") and block.get("confidence", 1.0) < low_confidence:
                    add("low_confidence_block", block.get("id", ""),
                        int(page.get("pdf_index", 0)) + 1, block.get("text", ""),
                        "块平均置信度偏低", block.get("confidence"))

    for paragraph in structure.get("paragraphs", []):
        if (paragraph.get("type") == "body"
                and paragraph.get("confidence", 1.0) < low_confidence):
            add("low_confidence_paragraph", paragraph.get("id", ""),
                int(paragraph.get("page_start", 0)), paragraph.get("text", ""),
                "段落置信度偏低", paragraph.get("confidence"))

    queue.sort(key=lambda item: (item["page"], item["type"], item["id"]))
    return queue
