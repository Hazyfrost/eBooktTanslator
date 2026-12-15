"""双页展开（two-page spread）检测。

不靠单一宽高比：综合
- 页面宽高比；
- 灰度/墨量垂直投影（中缝低谷）；
- 垂直边缘密度；
- 中央阴影/背景变化；
- 左右文字量平衡。
可选：OCR/MinerU/视觉模型的置信度提示由调用方叠加。

输出的是候选与置信度，是否分割由 split.py 结合验证决定。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

# 权重可调；阈值见 config.spread。
W_ASPECT = 0.20
W_BALANCE = 0.30
W_GAP = 0.30
W_SHADOW = 0.20


@dataclass
class GutterCandidate:
    x_ratio: float
    score: float
    gap_ratio: float
    balance: float
    shadow: float
    edge_density: float

    def to_dict(self) -> dict:
        return {"x_ratio": round(self.x_ratio, 4), "score": round(self.score, 4),
                "gap_ratio": round(self.gap_ratio, 4),
                "balance": round(self.balance, 4),
                "shadow": round(self.shadow, 4),
                "edge_density": round(self.edge_density, 4)}


@dataclass
class SpreadDetection:
    is_spread: bool
    confidence: float
    gutter_x: float          # ratio 0..1
    aspect_ratio: float
    candidates: list[GutterCandidate] = field(default_factory=list)
    signals: dict[str, float] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"is_spread": self.is_spread,
                "confidence": round(self.confidence, 4),
                "gutter_x": round(self.gutter_x, 4),
                "aspect_ratio": round(self.aspect_ratio, 4),
                "signals": {k: round(v, 4) for k, v in self.signals.items()},
                "reasons": self.reasons,
                "candidates": [candidate.to_dict() for candidate in self.candidates]}


def _load_gray(image: np.ndarray) -> np.ndarray:
    if image.ndim == 3:
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return image


def _projection(ink: np.ndarray) -> np.ndarray:
    profile = ink.mean(axis=0).astype(np.float32)
    return cv2.GaussianBlur(profile.reshape(1, -1), (1, 9), 0).ravel()


def _gap_width(profile: np.ndarray, x: int) -> int:
    positive = profile[profile > 0]
    median = float(np.median(positive)) if positive.size else 0.0
    threshold = max(0.002, median * 0.25)
    left = x
    while left > 0 and profile[left] < threshold:
        left -= 1
    right = x
    while right < len(profile) - 1 and profile[right] < threshold:
        right += 1
    return right - left


def _shadow_score(gray: np.ndarray, x: int, width: int) -> float:
    band = max(2, width // 120)
    left = max(0, x - band)
    right = min(width, x + band)
    center = float(gray[:, left:right].mean()) if right > left else 255.0
    sides = np.concatenate([gray[:, :max(1, width // 6)].ravel(),
                            gray[:, -max(1, width // 6):].ravel()])
    background = float(np.median(sides)) if sides.size else 255.0
    return max(0.0, min(1.0, (background - center) / 60.0))


def detect_spread(image: np.ndarray, *, min_aspect: float = 1.05,
                  threshold: float = 0.55) -> SpreadDetection:
    gray_full = _load_gray(image)
    height, width = gray_full.shape[:2]
    if width < 40 or height < 40:
        return SpreadDetection(False, 0.0, 0.5, width / max(1, height),
                               reasons=["页面过小"])

    aspect = width / max(1, height)
    if aspect < min(0.85, min_aspect * 0.8):
        return SpreadDetection(
            False, 0.0, 0.5, aspect,
            reasons=[f"竖版单页（宽高比 {aspect:.2f}），跳过双页切分"])

    scale = 1200 / width
    gray = cv2.resize(gray_full, (1200, max(1, int(height * scale))))
    h, w = gray.shape
    # Text mask, not raw darkness: a dark gutter shadow (gray ~160) must not
    # look like ink. Cap the Otsu threshold so shadows are excluded.
    otsu_level, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    level = min(140.0, float(otsu_level))
    ink = (gray < level).astype(np.float32)
    ink = cv2.GaussianBlur(ink, (3, 3), 0)
    # Full-height dark columns are binding shadows / scanner edges, not text.
    shadow_columns = ink.mean(axis=0) > 0.8
    if shadow_columns.any():
        ink = ink.copy()
        ink[:, shadow_columns] = 0.0
    profile = _projection(ink)
    total_ink = float(ink.sum())
    # Compute the full-image horizontal Sobel once; reuse per candidate column.
    sobel_x = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))

    candidates: list[GutterCandidate] = []
    lo, hi = int(w * 0.33), int(w * 0.67)
    positive = profile[profile > 0]
    threshold_ink = max(0.002, float(np.median(positive)) * 0.45) if positive.size else 0.002
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for x in range(lo, hi):
        if profile[x] < threshold_ink:
            if start is None:
                start = x
        elif start is not None:
            runs.append((start, x))
            start = None
    if start is not None:
        runs.append((start, hi))
    for start, end in runs:
        gap_ratio = (end - start) / w
        if gap_ratio < 0.008:
            continue
        x = (start + end) // 2
        left_ink = float(ink[:, :x].sum())
        right_ink = float(ink[:, x:].sum())
        if left_ink <= 0 or right_ink <= 0:
            continue
        balance = min(left_ink, right_ink) / max(left_ink, right_ink)
        shadow = _shadow_score(gray, x, w)
        edge = float(sobel_x[:, x].mean()) / 255.0
        score = (W_BALANCE * balance + W_GAP * min(1.0, gap_ratio / 0.02)
                 + W_SHADOW * shadow)
        candidates.append(GutterCandidate(x / w, score, gap_ratio, balance, shadow, edge))

    if not candidates:
        return SpreadDetection(False, 0.0, 0.5, aspect, reasons=["中央区域无有效墨量"])

    candidates.sort(key=lambda candidate: candidate.score, reverse=True)
    best = candidates[0]
    aspect_score = min(1.0, max(0.0, (aspect - 0.9) / 0.4))
    confidence = (best.score * (1 - W_ASPECT) + W_ASPECT * aspect_score)
    reasons: list[str] = []
    if aspect < min_aspect:
        reasons.append(f"宽高比 {aspect:.2f} 偏小（竖版也可能双页）")
    if best.balance < 0.18:
        reasons.append("左右墨量差异过大")
    if best.gap_ratio < 0.008:
        reasons.append("中央缺少明显空隙")

    is_spread = (confidence >= threshold and best.balance >= 0.6
                 and best.gap_ratio >= 0.006 and total_ink > 0)
    return SpreadDetection(
        is_spread=is_spread, confidence=confidence, gutter_x=best.x_ratio,
        aspect_ratio=aspect, candidates=candidates[:5],
        signals={"aspect": aspect, "balance": best.balance,
                 "gap_ratio": best.gap_ratio, "shadow": best.shadow,
                 "edge_density": best.edge_density,
                 "ink_fraction": float(ink.mean())},
        reasons=reasons)
