"""M10.2 孤立行归类与重绑。

孤立行 = OCR 行没有落入任何 MinerU 版面块。直接把它们当 body 会产生大量
碎片段落，也会破坏阅读顺序。这里按以下顺序处理：

1. 页码：顶部/底部短数字或罗马数字 → page_number；
2. 重复页眉/页脚：全书重复 ≥3 且位于页边 → header/footer；
3. 图表题注：靠近 figure/table 且以 Figure/Table/图/表 开头 → caption；
4. 重绑：与最近的正文块水平重叠、垂直间距合理 → 合并进该块；
5. 仍无法归类 → 保留为 orphan（不删除）。

所有操作只移动/归类文本，不删除文字。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from .model import LayoutBlock, PageLayout

_PAGE_NUMBER = re.compile(r"^\s*(?:\d{1,4}|[ivxlcdmIVXLCDM]{1,7})\s*$")
_CAPTION = re.compile(r"^\s*(?:figure|fig\.|table|plate|map|图|表|插图|图版)\b", re.I)


@dataclass
class OrphanReport:
    total: int = 0
    page_numbers: int = 0
    headers: int = 0
    captions: int = 0
    artifacts: int = 0
    rebound: int = 0
    unresolved: int = 0
    details: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"total": self.total, "page_numbers": self.page_numbers,
                "headers": self.headers, "captions": self.captions,
                "artifacts": self.artifacts,
                "rebound": self.rebound, "unresolved": self.unresolved}


def _overlap_ratio(a: list[float], b: list[float]) -> float:
    overlap = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    width = min(a[2] - a[0], b[2] - b[0])
    return overlap / max(1.0, width)


def _contains_point(block: LayoutBlock, x: float, y: float) -> bool:
    return block.bbox_px[0] <= x <= block.bbox_px[2] and block.bbox_px[1] <= y <= block.bbox_px[3]


def _is_edge(block: LayoutBlock, page: PageLayout) -> bool:
    height = max(1, page.height_px)
    center = (block.bbox_px[1] + block.bbox_px[3]) / 2
    return center < height * 0.10 or center > height * 0.90


def resolve_orphans(page: PageLayout, repeated_texts: set[str] | None = None) -> OrphanReport:
    repeated_texts = repeated_texts or set()
    height = max(1, page.height_px)
    report = OrphanReport(total=sum(1 for block in page.blocks if block.orphan))
    if not report.total:
        return report
    keep: list[LayoutBlock] = []
    targets = [block for block in page.blocks
               if not block.orphan and block.type not in ("header", "footer", "page_number")]

    for block in page.blocks:
        if not block.orphan:
            keep.append(block)
            continue
        text = (block.text or "").strip()
        normalized = " ".join(text.split()).lower()
        if not text:
            block.type = "artifact"
            block.classification_reason = "empty_orphan_block"
            block.classification_method = "orphan_rules_v1"
            block.orphan = False
            report.artifacts += 1
            report.details.append({"page": page.pdf_index + 1, "action": "artifact",
                                   "reason": block.classification_reason,
                                   "text": "", "bbox": block.bbox_px})
            keep.append(block)
            continue
        width = block.bbox_px[2] - block.bbox_px[0]
        block_height = block.bbox_px[3] - block.bbox_px[1]
        if (width < page.width_px * 0.08
                and (block.bbox_px[2] < page.width_px * 0.16
                     or block.bbox_px[0] > page.width_px * 0.84)):
            block.type = "artifact"
            block.classification_reason = "edge_strip_narrow"
            block.classification_method = "orphan_rules_v1"
            block.orphan = False
            report.artifacts += 1
            report.details.append({"page": page.pdf_index + 1, "action": "artifact",
                                   "reason": block.classification_reason,
                                   "text": text[:80], "bbox": block.bbox_px})
            keep.append(block)
            continue

        if _PAGE_NUMBER.match(text) and _is_edge(block, page):
            block.type = "page_number"
            block.classification_reason = "edge_page_number"
            block.classification_method = "orphan_rules_v1"
            block.orphan = False
            report.page_numbers += 1
            report.details.append({"page": page.pdf_index + 1, "action": "page_number",
                                   "reason": block.classification_reason,
                                   "text": text[:80], "bbox": block.bbox_px})
            keep.append(block)
            continue
        if normalized in repeated_texts and _is_edge(block, page):
            block.type = "header" if block.bbox_px[3] < height / 2 else "footer"
            block.classification_reason = "repeated_running_header"
            block.classification_method = "orphan_rules_v1"
            block.orphan = False
            report.headers += 1
            report.details.append({"page": page.pdf_index + 1, "action": "header",
                                   "reason": block.classification_reason,
                                   "text": text[:80], "bbox": block.bbox_px})
            keep.append(block)
            continue
        if _CAPTION.match(text):
            near = [target for target in targets
                    if target.type in ("figure", "table")
                    and _overlap_ratio(block.bbox_px, target.bbox_px) >= 0.2]
            if near:
                block.type = "caption"
                block.classification_reason = "caption_near_figure_or_table"
                block.classification_method = "orphan_rules_v1"
                block.orphan = False
                report.captions += 1
                report.details.append({"page": page.pdf_index + 1, "action": "caption",
                                       "reason": block.classification_reason,
                                       "text": text[:80], "bbox": block.bbox_px})
                keep.append(block)
                continue

        # Rebind to the closest body-like block above/below with horizontal overlap.
        line_height = max(1.0, block.bbox_px[3] - block.bbox_px[1])
        candidates: list[tuple[float, LayoutBlock]] = []
        for target in targets:
            if target.type not in ("body", "heading", "list", "caption"):
                continue
            ratio = _overlap_ratio(block.bbox_px, target.bbox_px)
            if ratio < 0.45:
                continue
            if block.bbox_px[1] >= target.bbox_px[3]:
                gap = block.bbox_px[1] - target.bbox_px[3]
            elif target.bbox_px[1] >= block.bbox_px[3]:
                gap = target.bbox_px[1] - block.bbox_px[3]
            else:
                gap = 0.0
            if gap > max(line_height * 1.8, height * 0.018):
                continue
            candidates.append((gap, target))
        if candidates and line_height < height * 0.08:
            _, target = min(candidates, key=lambda item: item[0])
            target.lines.extend(block.lines)
            target.lines.sort(key=lambda line: (round(line.bbox_px[1], 1), line.bbox_px[0]))
            target.bbox_px = [
                min(target.bbox_px[0], block.bbox_px[0]),
                min(target.bbox_px[1], block.bbox_px[1]),
                max(target.bbox_px[2], block.bbox_px[2]),
                max(target.bbox_px[3], block.bbox_px[3]),
            ]
            target.bbox_pt = [
                min(target.bbox_pt[0], block.bbox_pt[0]),
                min(target.bbox_pt[1], block.bbox_pt[1]),
                max(target.bbox_pt[2], block.bbox_pt[2]),
                max(target.bbox_pt[3], block.bbox_pt[3]),
            ]
            report.rebound += len(block.lines)
            block.classification_reason = "rebound_to_nearest_body"
            block.classification_method = "orphan_rules_v1"
            report.details.append({"page": page.pdf_index + 1, "action": "rebind",
                                   "reason": block.classification_reason,
                                   "text": text[:80], "bbox": block.bbox_px,
                                   "target": target.id})
            continue

        report.unresolved += len(block.lines)
        block.classification_reason = "unresolved_no_safe_target"
        block.classification_method = "orphan_rules_v1"
        report.details.append({"page": page.pdf_index + 1, "action": "unresolved",
                               "reason": block.classification_reason,
                               "text": text[:80], "bbox": block.bbox_px})
        keep.append(block)

    page.blocks = keep
    return report


def repeated_orphan_texts(pages: Iterable[PageLayout], minimum: int = 3) -> set[str]:
    counts: dict[str, int] = {}
    for page in pages:
        for block in page.blocks:
            if block.orphan:
                key = " ".join((block.text or "").split()).lower()
                if key and len(key) <= 80:
                    counts[key] = counts.get(key, 0) + 1
    return {text for text, count in counts.items() if count >= minimum}
