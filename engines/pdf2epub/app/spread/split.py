"""按检测到的中缝分割双页，并做几何/内容验证。

关键约束：
- 不默认 50/50；中缝位置来自检测候选，并在原始分辨率上细化到“墨量最低的列带”；
- 分割前可选择纠偏（页面倾斜时）；
- 原图只读，输出 left/right 新图；
- 分割后验证：两侧是否有内容、长宽比是否合理、中缝是否切到文字；不通过则回退单页。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .detect import SpreadDetection


@dataclass
class SplitValidation:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    left_ink: float = 0.0
    right_ink: float = 0.0
    seam_ink: float = 0.0
    left_aspect: float = 0.0
    right_aspect: float = 0.0

    def to_dict(self) -> dict:
        return {"ok": self.ok, "reasons": self.reasons,
                "left_ink": round(self.left_ink, 4),
                "right_ink": round(self.right_ink, 4),
                "seam_ink": round(self.seam_ink, 4),
                "left_aspect": round(self.left_aspect, 3),
                "right_aspect": round(self.right_aspect, 3)}


@dataclass
class SplitResult:
    split: bool
    left_path: Path | None
    right_path: Path | None
    crop_left: list[int]
    crop_right: list[int]
    confidence: float
    validation: SplitValidation
    detection: SpreadDetection
    gutter_x: int = 0
    deskew_angle: float = 0.0

    def to_dict(self) -> dict:
        return {"split": self.split,
                "left": str(self.left_path) if self.left_path else None,
                "right": str(self.right_path) if self.right_path else None,
                "crop_left": self.crop_left, "crop_right": self.crop_right,
                "gutter_x": self.gutter_x,
                "deskew_angle": round(self.deskew_angle, 3),
                "confidence": round(self.confidence, 4),
                "validation": self.validation.to_dict(),
                "detection": self.detection.to_dict()}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _estimate_skew(gray: np.ndarray) -> float:
    height, width = gray.shape[:2]
    scale = 800 / max(1, width)
    small = cv2.resize(gray, (int(width * scale), int(height * scale)))
    _, binary = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    best, best_score = 0.0, -1.0
    for angle in np.arange(-4.0, 4.01, 1.0):
        matrix = cv2.getRotationMatrix2D((binary.shape[1] / 2, binary.shape[0] / 2), angle, 1.0)
        rotated = cv2.warpAffine(binary, matrix, (binary.shape[1], binary.shape[0]),
                                 flags=cv2.INTER_NEAREST, borderValue=0)
        score = float(np.var(rotated.sum(axis=1, dtype=np.float64)))
        if score > best_score:
            best, best_score = float(angle), score
    return best


def _deskew(image: np.ndarray, angle: float) -> np.ndarray:
    height, width = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
    return cv2.warpAffine(image, matrix, (width, height),
                          flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def _ink_ratio(gray: np.ndarray) -> float:
    return float((gray < 128).mean())


def _seam_ink(gray: np.ndarray, x: int, width: int) -> float:
    band = max(3, int(width * 0.015))
    left = max(0, x - band)
    right = min(width, x + band)
    return _ink_ratio(gray[:, left:right]) if right > left else 0.0


def _text_crosses_seam(gray: np.ndarray, seam_x: int, width: int) -> bool:
    """Detect a text line whose connected component spans the seam."""
    mask = (gray < 140).astype(np.uint8)
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, 8)
    for index in range(1, count):
        x, y, w, h, area = stats[index]
        if area < 50 or h < 8 or h > gray.shape[0] * 0.06:
            continue
        if x < seam_x < x + w and width * 0.015 < w < width * 0.6:
            return True
    return False


def _validate(left: np.ndarray, right: np.ndarray, seam_gray: np.ndarray,
              seam_x: int, width: int) -> SplitValidation:
    reasons: list[str] = []
    left_ink, right_ink = _ink_ratio(left), _ink_ratio(right)
    seam = _seam_ink(seam_gray, seam_x, width)
    left_aspect = left.shape[1] / max(1, left.shape[0])
    right_aspect = right.shape[1] / max(1, right.shape[0])
    if left_ink < 0.002:
        reasons.append("左页几乎没有内容")
    if right_ink < 0.002:
        reasons.append("右页几乎没有内容")
    if seam > 0.12:
        reasons.append(f"中缝墨量 {seam:.3f} 偏高，可能切到文字")
    for label, aspect in (("左页", left_aspect), ("右页", right_aspect)):
        if not 0.2 <= aspect <= 1.4:
            reasons.append(f"{label}宽高比 {aspect:.2f} 不合理")
    return SplitValidation(not reasons, reasons, left_ink, right_ink, seam,
                           left_aspect, right_aspect)


def _refine_gutter(gray: np.ndarray, ratio: float) -> int:
    height, width = gray.shape[:2]
    center = int(ratio * width)
    radius = max(8, int(width * 0.035))
    lo, hi = max(1, center - radius), min(width - 1, center + radius)
    ink = (255.0 - gray.astype(np.float32)) / 255.0
    profile = ink.mean(axis=0)
    window = profile[lo:hi]
    if window.size == 0:
        return center
    threshold = float(window.min()) + (float(window.max()) - float(window.min())) * 0.25
    mask = window <= threshold
    best_start = best_len = 0
    start = None
    for index, flag in enumerate(mask):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            if index - start > best_len:
                best_start, best_len = start, index - start
            start = None
    if start is not None and len(mask) - start > best_len:
        best_start, best_len = start, len(mask) - start
    return lo + best_start + best_len // 2


def split_spread(image_path: str | Path, out_dir: str | Path,
                 detection: SpreadDetection, *, margin_ratio: float = 0.002,
                 deskew: bool = True) -> SplitResult:
    path = Path(image_path)
    data = np.fromfile(str(path), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"无法读取图像: {path}")
    gray_original = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    angle = _estimate_skew(gray_original) if deskew else 0.0
    if abs(angle) >= 1.0:
        image = _deskew(image, angle)
        gray_original = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    candidates = [detection] + [
        SpreadDetection(True, candidate.score, candidate.x_ratio,
                        detection.aspect_ratio)
        for candidate in detection.candidates[1:3]
    ]
    best_result: SplitResult | None = None
    for candidate in candidates:
        gutter = _refine_gutter(gray_original, candidate.gutter_x)
        margin = max(1, int(gray_original.shape[1] * margin_ratio))
        left = image[:, :max(1, gutter - margin)]
        right = image[:, min(image.shape[1] - 1, gutter + margin):]
        validation = _validate(
            cv2.cvtColor(left, cv2.COLOR_BGR2GRAY),
            cv2.cvtColor(right, cv2.COLOR_BGR2GRAY), gray_original, gutter,
            image.shape[1])
        confidence = detection.confidence * (1.0 if validation.ok else 0.4)
        result = SplitResult(False, None, None, [0, 0, gutter - margin, image.shape[0]],
                             [gutter + margin, 0, image.shape[1], image.shape[0]],
                             confidence, validation, detection, gutter, angle)
        if validation.ok:
            left_path = out / "left.png"
            right_path = out / "right.png"
            cv2.imwrite(str(left_path), left)
            cv2.imwrite(str(right_path), right)
            result.split = True
            result.left_path, result.right_path = left_path, right_path
            return result
        if best_result is None or validation.seam_ink < best_result.validation.seam_ink:
            best_result = result
    if best_result is None:
        raise RuntimeError("没有可用的分割候选")
    return best_result
