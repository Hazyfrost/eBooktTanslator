"""OCR 辅助的中缝判定（M8.1）。

几何检测会把黑色装订阴影当成“高墨量”而否决分割；这里用 OCR 区分：
- 中缝带 OCR 到文字 → 真有文字跨缝，不能切；
- 左右各自有文字、中缝带无文字 → 阴影，可以切；
- 只有一侧有文字 → 单页/空白侧；
- 都没有文字 → 图版/空白，无法判断。
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from ..ocr.base import OcrEngine, OcrPageResult

MIN_SCORE = 0.5


@dataclass
class SeamSide:
    lines: int
    chars: int
    text: str = ""
    confidence: float = 0.0


@dataclass
class OcrSeamVerdict:
    decision: str          # split | single | uncertain
    confidence: float
    left: SeamSide
    right: SeamSide
    center: SeamSide
    seam_x: int = 0
    coverage: float = 0.0
    reasons: list[str] = field(default_factory=list)
    crops: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        def side(value: SeamSide) -> dict:
            return {"lines": value.lines, "chars": value.chars,
                    "confidence": round(value.confidence, 4),
                    "text": value.text}
        return {"decision": self.decision,
                "confidence": round(self.confidence, 4),
                "left": side(self.left), "right": side(self.right),
                "center": side(self.center), "seam_x": self.seam_x,
                "coverage": round(self.coverage, 4),
                "reasons": self.reasons,
                "crops": self.crops}


def _side(result: OcrPageResult) -> SeamSide:
    valid = [line for line in result.lines
             if line.score >= MIN_SCORE and len(line.text.strip()) >= 2]
    text = "\n".join(line.text for line in valid)
    confidence = (sum(line.score for line in valid) / len(valid)) if valid else 0.0
    return SeamSide(len(valid), len(text.replace("\n", "")), text, confidence)


def _crop(image: Image.Image, box: tuple[int, int, int, int], path: Path) -> None:
    left, top, right, bottom = box
    right = max(left + 1, min(image.width, right))
    bottom = max(top + 1, min(image.height, bottom))
    image.crop((left, top, right, bottom)).save(path)


def validate_seam_with_ocr(image_path: str | Path, gutter_x: int,
                           engine: OcrEngine, *, workdir: str | Path | None = None,
                           center_band_ratio: float = 0.02,
                           min_side_lines: int = 2) -> OcrSeamVerdict:
    image_path = Path(image_path)
    with Image.open(image_path) as image:
        image = image.convert("RGB")
        width, height = image.size
    initial = max(1, min(width - 1, int(gutter_x)))
    margin = max(6, int(width * 0.01))

    page = engine.recognize(str(image_path), page_index=0)

    def classify(x: int):
        left = [line for line in page.lines
                if line.score >= MIN_SCORE and len(line.text.strip()) >= 2
                and line.bbox[2] <= x - margin]
        right = [line for line in page.lines
                 if line.score >= MIN_SCORE and len(line.text.strip()) >= 2
                 and line.bbox[0] >= x + margin]
        crossing = [line for line in page.lines
                    if line.score >= MIN_SCORE and len(line.text.strip()) >= 3
                    and line.bbox[0] < x - margin and line.bbox[2] > x + margin]
        covered = sum(1 for line in page.lines
                      if line.score >= MIN_SCORE and len(line.text.strip()) >= 2
                      and line.bbox[0] <= x <= line.bbox[2])
        return left, right, crossing, covered

    # Choose the seam that leaves balanced text on both sides and cuts the
    # fewest OCR lines, searching around the geometric candidate.
    best_x, best_score = initial, -1e9
    step = max(2, width // 400)
    for x in range(max(int(width * 0.30), 1), min(int(width * 0.70), width - 1) + 1, step):
        left, right, crossing, covered = classify(x)
        if not left or not right:
            continue
        score = (min(len(left), len(right)) - 2.5 * len(crossing)
                 - 0.4 * abs(len(left) - len(right)) - 5.0 * covered)
        if score > best_score:
            best_x, best_score = x, score
    left_lines, right_lines, crossing, covered = classify(best_x)
    valid_total = max(1, sum(1 for line in page.lines if line.score >= MIN_SCORE and len(line.text.strip()) >= 2))
    coverage = covered / valid_total

    def side(lines) -> SeamSide:
        text = "\n".join(line.text for line in lines)
        confidence = (sum(line.score for line in lines) / len(lines)) if lines else 0.0
        return SeamSide(len(lines), len(text.replace("\n", "")), text, confidence)

    left, right = side(left_lines), side(right_lines)
    center = SeamSide(len(crossing), sum(len(line.text.replace("\n", "")) for line in crossing),
                      "\n".join(line.text for line in crossing),
                      (sum(line.score for line in crossing) / len(crossing)) if crossing else 0.0)

    with Image.open(image_path) as image:
        image = image.convert("RGB")
        temp = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="ip2e-seam-"))
        temp.mkdir(parents=True, exist_ok=True)
        paths = {"left": temp / "left.png", "right": temp / "right.png",
                 "center": temp / "center.png"}
        band = max(4, int(width * center_band_ratio))
        _crop(image, (0, 0, best_x, height), paths["left"])
        _crop(image, (best_x, 0, width, height), paths["right"])
        _crop(image, (best_x - band, 0, best_x + band, height), paths["center"])

    reasons: list[str] = []
    if crossing:
        decision = "single"
        reasons.append(f"有 {len(crossing)} 行 OCR 文字跨过中缝")
        confidence = 0.85
    elif left.lines >= min_side_lines and right.lines >= min_side_lines:
        balance = min(left.lines, right.lines) / max(left.lines, right.lines)
        if coverage > 0.15:
            decision = "single"
            reasons.append(f"中缝仍被 {coverage:.0%} 的文字行覆盖，按单页处理")
            confidence = 0.6
        elif balance < 0.35:
            decision = "uncertain"
            reasons.append(f"左右文字量失衡（{left.lines}/{right.lines}），无法确认")
            confidence = 0.35
        else:
            decision = "split"
            reasons.append(f"左右各有 {left.lines}/{right.lines} 行文字，无跨缝行")
            confidence = min(0.95, 0.55 + 0.1 * min(left.lines, right.lines))
    elif (left.lines == 0) != (right.lines == 0):
        decision = "single"
        reasons.append("只有一侧有文字，按单页处理")
        confidence = 0.6
    else:
        decision = "uncertain"
        reasons.append("两侧文字不足，无法用 OCR 判断")
        confidence = 0.3
    return OcrSeamVerdict(
        decision=decision, confidence=confidence, left=left, right=right,
        center=center, seam_x=best_x, coverage=coverage, reasons=reasons,
        crops={"left": str(paths["left"]), "right": str(paths["right"]),
               "center": str(paths["center"])})