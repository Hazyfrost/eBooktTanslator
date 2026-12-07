"""M5 编排：structure → 多轮 AI 校对（R1/R2/R3/R4）→ revisions / queue。

并发：按 ai.concurrency 分块用线程池；预算检查在块边界；结果保持原顺序。
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from ..config import Config
from .corrector import Correction, Corrector
from .provider import AIError, AIProvider
from .queue import build_review_queue

Progress = Callable[[str, int, int], None]


@dataclass
class ParagraphView:
    id: str
    text: str
    page_start: int
    confidence: float
    type: str = "body"
    block_ids: list[str] = field(default_factory=list)


@dataclass
class CorrectResult:
    project: Path
    revisions: list[dict[str, Any]]
    report: dict[str, Any]
    queue: list[dict[str, Any]]
    report_path: Path
    revisions_path: Path
    queue_path: Path

    def to_dict(self) -> dict:
        return {"stats": self.report,
                "revisions": str(self.revisions_path),
                "queue": str(self.queue_path)}


def _paragraphs(structure: dict[str, Any]) -> list[ParagraphView]:
    return [
        ParagraphView(id=str(item.get("id", "")), text=str(item.get("text", "")),
                      page_start=int(item.get("page_start", 0)),
                      confidence=float(item.get("confidence", 0.0) or 0.0),
                      type=str(item.get("type", "body")),
                      block_ids=list(item.get("block_ids", [])))
        for item in structure.get("paragraphs", [])
        if str(item.get("type", "body")) in ("body", "heading")
        and str(item.get("text", "")).strip()
    ]


def _load_terms(project: Path) -> list[dict[str, str]]:
    path = project / "terms.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return []
    items = data if isinstance(data, list) else data.get("terms", [])
    return [item for item in items if isinstance(item, dict)
            and item.get("source") and item.get("target")]


def _block_map(project: Path) -> dict[tuple[int, str], dict[str, Any]]:
    """block_id -> {image, bbox_px, page} for R4 image review."""
    document_path = project / "document.json"
    if not document_path.is_file():
        return {}
    document = json.loads(document_path.read_text(encoding="utf-8"))
    pages = document.get("pages", [])
    image_paths: dict[int, str] = {}
    logical = project / "logical_pages.json"
    if logical.is_file():
        for index, item in enumerate(json.loads(
                logical.read_text(encoding="utf-8"))["pages"]):
            image_paths[index] = item["image_path"]
    else:
        report = project / "report.json"
        if report.is_file():
            for item in json.loads(report.read_text(encoding="utf-8")).get("pages", []):
                image_paths[int(item["pdf_index"]) - 1] = item["original"]
    mapping: dict[tuple[int, str], dict[str, Any]] = {}
    for page in pages:
        index = int(page.get("pdf_index", 0))
        image = image_paths.get(index)
        if not image:
            continue
        for block in page.get("blocks", []):
            mapping[(index, block["id"])] = {"image": image, "bbox_px": block["bbox_px"],
                                    "page": int(page.get("source_pdf_page") or index + 1)}
    return mapping


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _context(paragraphs: list[ParagraphView], index: int, budget: int) -> str:
    parts: list[str] = []
    if index > 0:
        parts.append("前一段：\n" + _clip(paragraphs[index - 1].text, budget // 2))
    if index + 1 < len(paragraphs):
        parts.append("后一段：\n" + _clip(paragraphs[index + 1].text, budget // 2))
    return "\n\n".join(parts)[:budget]


def _crop(image_path: str, bbox: list[float], target: Path) -> None:
    with Image.open(image_path) as image:
        image.crop((max(0, int(bbox[0])), max(0, int(bbox[1])),
                    min(image.width, int(bbox[2])), min(image.height, int(bbox[3])))
                   ).save(target)


def _run_paragraph(corrector: Corrector, paragraph: ParagraphView, *,
                   context: str, terms: list[dict[str, str]],
                   rounds: tuple[str, ...], blocks: dict[str, dict[str, Any]],
                   vision_dir: Path, use_vision: bool) -> tuple[Correction | None, list[dict]]:
    history: list[dict[str, Any]] = []
    final: Correction | None = None

    def apply(correction: Correction) -> None:
        nonlocal final
        history.append(correction.to_dict())
        if final is None or (correction.diff.allowed
                             and correction.proposed.strip() != final.proposed.strip()):
            final = correction

    first = corrector.correct(paragraph, terms=terms if "round3" in rounds else None,
                              round_name="round3" if "round3" in rounds else "round1")
    apply(first)
    if "round2" in rounds:
        apply(corrector.correct(paragraph, context=context, round_name="round2"))
    if (use_vision and "round4" in rounds and final is not None
            and hasattr(corrector.provider, "complete_vision")):
        needs_vision = (final.status in ("review", "rejected")
                        or any(char.isdigit() for char in paragraph.text))
        mapping = next((blocks[(paragraph.page_start - 1, block_id)]
                        for block_id in paragraph.block_ids
                        if (paragraph.page_start - 1, block_id) in blocks), None)
        if needs_vision and mapping:
            target = vision_dir / f"{paragraph.id}.png"
            try:
                _crop(mapping["image"], mapping["bbox_px"], target)
                apply(corrector.vision_review(paragraph, str(target),
                                              mapping["bbox_px"], terms=terms))
            except (AIError, OSError):
                raise
    return final, history


def correct_project(project_dir: str | Path, cfg: Config, *,
                    provider: AIProvider, max_paragraphs: int | None = None,
                    rounds: tuple[str, ...] = ("round1",),
                    progress: Progress | None = None) -> CorrectResult:
    started = time.monotonic()
    project = Path(project_dir).expanduser().resolve()
    structure_path = project / "structure.json"
    if not structure_path.is_file():
        raise FileNotFoundError(f"缺少 structure.json，请先运行 structure: {structure_path}")
    structure = json.loads(structure_path.read_text(encoding="utf-8"))
    paragraphs = _paragraphs(structure)
    if max_paragraphs:
        paragraphs = paragraphs[:max_paragraphs]
    terms = _load_terms(project)
    blocks = _block_map(project)
    corrector = Corrector(cfg, provider)
    use_vision = bool(cfg.ai.enable_vision_review) and "round4" in rounds
    vision_dir = project / "vision_crops"
    vision_dir.mkdir(parents=True, exist_ok=True)

    workers = max(1, int(cfg.ai.concurrency))
    results: list[tuple[int, Correction | None, list[dict]]] = []
    budget_hit = False
    processed = 0

    for start in range(0, len(paragraphs), workers):
        if cfg.ai.budget_usd > 0 and getattr(provider, "cost_usd", 0.0) >= cfg.ai.budget_usd:
            budget_hit = True
            break
        chunk = list(enumerate(paragraphs[start:start + workers], start=start))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(_run_paragraph, corrector, paragraph,
                            context=_context(paragraphs, index, cfg.ai.context_chars),
                            terms=terms, rounds=rounds, blocks=blocks,
                            vision_dir=vision_dir, use_vision=use_vision)
                for index, paragraph in chunk
            ]
            for (index, paragraph), future in zip(chunk, futures):
                final, history = future.result()
                results.append((index, final, history))
                processed += 1
        if progress:
            progress("AI 校对", processed, len(paragraphs))

    revisions: list[dict[str, Any]] = []
    for _, final, history in sorted(results, key=lambda item: item[0]):
        if final is None or final.status == "unchanged":
            continue
        revisions.append({**final.to_dict(), "history": history})

    raw_calls = getattr(provider, "calls", 0)
    calls = len(raw_calls) if isinstance(raw_calls, list) else int(raw_calls)
    report = {
        "paragraphs_total": len(paragraphs),
        "paragraphs_processed": processed,
        "rounds": list(rounds),
        "terms": len(terms),
        "calls": calls,
        "tokens_in": getattr(provider, "tokens_in", 0),
        "tokens_out": getattr(provider, "tokens_out", 0),
        "cost_usd": round(getattr(provider, "cost_usd", 0.0), 6),
        "auto": sum(1 for revision in revisions if revision["status"] == "auto"),
        "review": sum(1 for revision in revisions if revision["status"] == "review"),
        "rejected": sum(1 for revision in revisions if revision["status"] == "rejected"),
        "unchanged": processed - len(revisions),
        "budget_exhausted": budget_hit,
        "elapsed_sec": round(time.monotonic() - started, 2),
    }
    queue = build_review_queue(project, structure,
                               [_correction_from_dict(item) for item in revisions],
                               low_confidence=cfg.ai.review_threshold)
    report["queue"] = len(queue)
    revisions_path = project / "revisions.json"
    revisions_path.write_text(json.dumps(
        {"stats": report, "revisions": revisions}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    calls_log: list[dict[str, Any]] = []
    for _, _, history in results:
        for item in history:
            calls_log.append({**item, "paragraph_id": item.get("paragraph_id", "")})
    (project / "model_calls.json").write_text(
        json.dumps(calls_log, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        from ..database import record_ai_calls
        record_ai_calls(project, calls_log)
    except Exception:
        pass
    queue_path = project / "review_queue.json"
    queue_path.write_text(json.dumps(queue, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    return CorrectResult(project, revisions, report, queue,
                         revisions_path, revisions_path, queue_path)


def _correction_from_dict(item: dict[str, Any]) -> Correction:
    from .diff import DiffVerdict

    diff = DiffVerdict(**{key: item["diff"][key] for key in (
        "allowed", "reason", "similarity", "change_ratio", "digit_changed",
        "length_delta")})
    return Correction(
        paragraph_id=item["paragraph_id"], page=item["page"],
        original=item["original"], proposed=item["proposed"],
        reason=item["reason"], round_name=item["round"], model=item["model"],
        ocr_confidence=item["ocr_confidence"], diff=diff,
        confidence=item["confidence"], status=item["status"],
        tokens_in=item.get("tokens_in", 0), tokens_out=item.get("tokens_out", 0),
        cost_usd=item.get("cost_usd", 0.0))
