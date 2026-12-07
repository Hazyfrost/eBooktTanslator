"""OCR 行与 MinerU 版面块的融合（M3 改进版）。

在 M2 基础上增加：
- MinerU 行级碎片合并：标题页/封面页常被 MinerU 拆成很多单行块，先按同类型、
  同栏、相邻间距合并，再做行归属，避免大量 orphan；
- OCR 与 MinerU 文本交叉校验：相似度写入块，低于阈值标记 conflict（只标记，不自动改字）；
- 无 MinerU 时退化为逐行分块，保证 OCR 单独可用。
"""

from __future__ import annotations

from difflib import SequenceMatcher

from ..ocr.base import OcrPageResult
from ..parser.mineru import MineruBlock, MineruPage
from .model import LayoutBlock, LayoutLine, PageLayout

# 参与碎片合并的类型：标题/页眉等结构块不合并，避免把页眉和正文粘在一起。
_MERGEABLE = {"body", "list", "caption", "footnote", "endnote", "reference"}
_LINE_LIKE_RATIO = 0.055     # 高度小于页高 5.5% 视为「行级碎片」
_CONFLICT_SIMILARITY = 0.5


def _area(bbox: list[float]) -> float:
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])


def _intersection(a: list[float], b: list[float]) -> float:
    width = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return width * height


def normalize_text(text: str) -> str:
    """比较用归一化：去掉空白与常见标点，保留文字/数字。"""
    return "".join(ch for ch in text.lower()
                   if not ch.isspace() and ch not in "，。、；：！？,.;:!?\"'“”‘’（）()[]【】<>《》")


def text_similarity(a: str, b: str) -> float:
    left, right = normalize_text(a), normalize_text(b)
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def _can_merge(previous: LayoutBlock, current: LayoutBlock,
               page_height_px: int) -> bool:
    if previous.type != current.type or previous.type not in _MERGEABLE:
        return False
    if previous.orphan or current.orphan:
        return False
    h1 = previous.bbox_px[3] - previous.bbox_px[1]
    h2 = current.bbox_px[3] - current.bbox_px[1]
    line_like_1 = h1 < page_height_px * _LINE_LIKE_RATIO
    line_like_2 = h2 < page_height_px * _LINE_LIKE_RATIO
    # 至少一方是行级碎片；两个完整段落不合并（避免吞掉段落边界）。
    if not (line_like_1 or line_like_2):
        return False
    gap = current.bbox_px[1] - previous.bbox_px[3]
    if gap < -max(h1, h2) * 0.2 or gap > max(h1, h2) * 2.4:
        return False
    overlap = (min(previous.bbox_px[2], current.bbox_px[2])
               - max(previous.bbox_px[0], current.bbox_px[0]))
    width = min(previous.bbox_px[2] - previous.bbox_px[0],
                current.bbox_px[2] - current.bbox_px[0])
    return overlap >= 0.4 * max(1.0, width)


def _merge_fragments(blocks: list[LayoutBlock], page_height_px: int) -> list[LayoutBlock]:
    merged: list[LayoutBlock] = []
    for block in blocks:
        if merged and _can_merge(merged[-1], block, page_height_px):
            previous = merged[-1]
            previous.bbox_px = [
                min(previous.bbox_px[0], block.bbox_px[0]),
                min(previous.bbox_px[1], block.bbox_px[1]),
                max(previous.bbox_px[2], block.bbox_px[2]),
                max(previous.bbox_px[3], block.bbox_px[3]),
            ]
            previous.bbox_pt = [
                min(previous.bbox_pt[0], block.bbox_pt[0]),
                min(previous.bbox_pt[1], block.bbox_pt[1]),
                max(previous.bbox_pt[2], block.bbox_pt[2]),
                max(previous.bbox_pt[3], block.bbox_pt[3]),
            ]
            previous.mineru_text = (previous.mineru_text + "\n" + block.mineru_text).strip()
            previous.source_type = previous.source_type or block.source_type
            continue
        merged.append(block)
    return merged


def _same_paragraph(previous: LayoutLine, current: LayoutLine) -> bool:
    height = previous.bbox_px[3] - previous.bbox_px[1]
    gap = current.bbox_px[1] - previous.bbox_px[3]
    if gap < -height * 0.5 or gap > max(height * 1.6, 20):
        return False
    overlap = (min(previous.bbox_px[2], current.bbox_px[2])
               - max(previous.bbox_px[0], current.bbox_px[0]))
    width = min(previous.bbox_px[2] - previous.bbox_px[0],
                current.bbox_px[2] - current.bbox_px[0])
    return overlap >= 0.5 * max(1.0, width)


def _group_orphans(lines: list[LayoutLine]) -> list[list[LayoutLine]]:
    """把相邻的孤立行合成段落，避免阅读顺序里出现大量单行块。"""
    groups: list[list[LayoutLine]] = []
    for line in lines:
        if groups and _same_paragraph(groups[-1][-1], line):
            groups[-1].append(line)
        else:
            groups.append([line])
    return groups


def fuse_page(
    pdf_index: int,
    ocr: OcrPageResult | None,
    mineru_page: MineruPage | None,
    *,
    width_pt: float,
    height_pt: float,
    width_px: int,
    height_px: int,
) -> PageLayout:
    sx = width_pt / max(1, width_px)
    sy = height_pt / max(1, height_px)
    def to_pt(bbox: list[float]) -> list[float]:
        return [bbox[0] * sx, bbox[1] * sy, bbox[2] * sx, bbox[3] * sy]

    blocks: list[LayoutBlock] = []
    if mineru_page is not None:
        for block in mineru_page.blocks:
            bbox_px = [block.bbox_norm[0] * width_px, block.bbox_norm[1] * height_px,
                       block.bbox_norm[2] * width_px, block.bbox_norm[3] * height_px]
            blocks.append(LayoutBlock(
                id=f"b{block.index:04d}", type=block.type, bbox_px=bbox_px,
                bbox_pt=to_pt(bbox_px), order=block.index,
                mineru_text=block.text, source_type=block.source_type,
            ))
        blocks = _merge_fragments(blocks, max(1, height_px))

    lines = list(ocr.lines) if ocr else []
    orphans: list[LayoutLine] = []
    if blocks:
        for index, line in enumerate(lines):
            area = max(1.0, _area(line.bbox))
            best, best_score = None, 0.0
            for block in blocks:
                score = _intersection(line.bbox, block.bbox_px) / area
                if score > best_score:
                    best, best_score = block, score
            target = LayoutLine(text=line.text, bbox_px=list(line.bbox),
                                bbox_pt=to_pt(line.bbox), score=line.score)
            if best is not None and best_score >= 0.5:
                best.lines.append(target)
            else:
                target.order = index
                orphans.append(target)
    else:
        for index, line in enumerate(lines):
            bbox = list(line.bbox)
            block = LayoutBlock(
                id=f"o{index:04d}", type="body", bbox_px=bbox,
                bbox_pt=to_pt(bbox), order=index, orphan=True,
            )
            block.lines.append(LayoutLine(text=line.text, bbox_px=bbox,
                                          bbox_pt=to_pt(bbox), score=line.score))
            blocks.append(block)

    for block in blocks:
        block.lines.sort(key=lambda item: (round(item.bbox_px[1], 1), item.bbox_px[0]))
        if block.lines and block.mineru_text:
            similarity = text_similarity(block.text, block.mineru_text)
            block.mineru_similarity = similarity
            block.conflict = (similarity < _CONFLICT_SIMILARITY
                              and min(len(block.text), len(block.mineru_text)) >= 8)

    blocks.sort(key=lambda item: item.order)
    next_order = max((block.order for block in blocks), default=-1) + 1
    orphans.sort(key=lambda item: (round(item.bbox_px[1], 1), item.bbox_px[0]))
    for index, group in enumerate(_group_orphans(orphans)):
        bbox_px = [min(line.bbox_px[0] for line in group),
                   min(line.bbox_px[1] for line in group),
                   max(line.bbox_px[2] for line in group),
                   max(line.bbox_px[3] for line in group)]
        block = LayoutBlock(
            id=f"x{index:04d}", type="body", bbox_px=bbox_px,
            bbox_pt=to_pt(bbox_px), order=next_order + index, orphan=True,
            lines=list(group), source_type="orphan",
        )
        blocks.append(block)

    counter = 0
    for block in blocks:
        for line in block.lines:
            line.order = counter
            counter += 1
    blocks.sort(key=lambda item: item.order)

    return PageLayout(
        pdf_index=pdf_index, width_pt=width_pt, height_pt=height_pt,
        width_px=width_px, height_px=height_px, blocks=blocks,
        ocr_elapsed_sec=ocr.elapsed_sec if ocr else 0.0,
        ocr_model=ocr.model if ocr else "",
    )
