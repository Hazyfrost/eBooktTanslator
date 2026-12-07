"""页面质量分析（阶段 M2 的前置，M1 先落地基础指标）。

输出可直接驱动预处理选择：每个问题包含类型、严重度、度量值与建议动作。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

# 阈值集中在这里，后续按语料校准（PLAN §12）。
BLUR_MIN = 120.0
CONTRAST_MIN = 100.0
BRIGHTNESS_MIN = 90.0
BRIGHTNESS_MAX = 253.5
YELLOW_B_MAX = 138.0
BORDER_DARK_RATIO = 0.02
SHADOW_DELTA_MAX = 28.0
NOISE_MAX = 6.0
SKEW_WARN_DEG = 1.5
SKEW_ERROR_DEG = 4.0


@dataclass
class Issue:
    type: str
    severity: str          # info | warn | error
    value: float
    message: str

    def to_dict(self) -> dict:
        return {"type": self.type, "severity": self.severity,
                "value": round(self.value, 3), "message": self.message}


@dataclass
class QualityReport:
    width_px: int
    height_px: int
    ppi: float | None
    skew_deg: float
    blur: float
    contrast: float
    brightness: float
    yellow_b: float
    border_ratio: float
    shadow_delta: float
    noise: float
    ink_ratio: float = 0.0
    blank: bool = False
    issues: list[Issue] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)

    @property
    def needs_preprocess(self) -> bool:
        if self.blank:
            return False
        return any(issue.severity in ("warn", "error") for issue in self.issues)

    def to_dict(self) -> dict:
        return {
            "width_px": self.width_px, "height_px": self.height_px,
            "ppi": round(self.ppi, 1) if self.ppi else None,
            "skew_deg": round(self.skew_deg, 3), "blur": round(self.blur, 2),
            "contrast": round(self.contrast, 2), "brightness": round(self.brightness, 2),
            "yellow_b": round(self.yellow_b, 2), "border_ratio": round(self.border_ratio, 4),
            "shadow_delta": round(self.shadow_delta, 2), "noise": round(self.noise, 2),
            "ink_ratio": round(self.ink_ratio, 4), "blank": self.blank,
            "issues": [issue.to_dict() for issue in self.issues],
            "actions": self.actions,
            "needs_preprocess": self.needs_preprocess,
        }


def load_image(path: str | Path) -> np.ndarray:
    # Pillow handles large PNG chunks from PDF renderers that OpenCV's decoder
    # warns about; convert to BGR for the rest of the pipeline.
    from PIL import Image

    with Image.open(path) as image:
        array = np.array(image.convert("RGB"))
    return array[:, :, ::-1].copy()


def _estimate_skew(gray: np.ndarray) -> float:
    """Projection-variance search on a downscaled, binarized page."""
    height, width = gray.shape[:2]
    scale = 1000 / max(1, width)
    small = cv2.resize(gray, (int(width * scale), int(height * scale)))
    binary = cv2.threshold(small, 0, 255,
                           cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    # Ignore thin noise; text rows dominate the projection.
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    best_angle, best_score = 0.0, -1.0
    for angle in np.arange(-6.0, 6.01, 0.5):
        matrix = cv2.getRotationMatrix2D((binary.shape[1] / 2, binary.shape[0] / 2),
                                         angle, 1.0)
        rotated = cv2.warpAffine(binary, matrix, (binary.shape[1], binary.shape[0]),
                                 flags=cv2.INTER_NEAREST, borderValue=0)
        profile = rotated.sum(axis=1, dtype=np.float64)
        score = float(np.var(profile))
        if score > best_score:
            best_angle, best_score = float(angle), score
    return best_angle


def _border_dark_ratio(gray: np.ndarray) -> float:
    height, width = gray.shape[:2]
    margin = max(2, int(min(height, width) * 0.015))
    bands = [gray[:margin, :], gray[-margin:, :], gray[:, :margin], gray[:, -margin:]]
    dark = sum(int((band < 40).sum()) for band in bands)
    total = sum(band.size for band in bands)
    return dark / max(1, total)


def _shadow_delta(gray: np.ndarray) -> float:
    height, width = gray.shape[:2]
    band = max(4, width // 10)
    left = float(gray[:, :band].mean())
    right = float(gray[:, -band:].mean())
    return abs(left - right)


def _noise_level(gray: np.ndarray) -> float:
    blurred = cv2.medianBlur(gray, 3)
    return float(np.std(gray.astype(np.int16) - blurred.astype(np.int16)))


def analyze_image(image: np.ndarray, *, size_pt: tuple[float, float] | None = None) -> QualityReport:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    height, width = gray.shape[:2]
    ppi = None
    if size_pt and size_pt[0] > 0:
        ppi = width / (size_pt[0] / 72.0)

    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB) if image.ndim == 3 else None
    yellow_b = float(lab[:, :, 2].mean()) if lab is not None else 128.0
    report = QualityReport(
        width_px=width, height_px=height, ppi=ppi,
        skew_deg=_estimate_skew(gray),
        blur=float(cv2.Laplacian(gray, cv2.CV_64F).var()),
        contrast=float(np.percentile(gray, 99.9) - np.percentile(gray, 0.1)),
        brightness=float(gray.mean()),
        yellow_b=yellow_b,
        border_ratio=_border_dark_ratio(gray),
        shadow_delta=_shadow_delta(gray),
        noise=_noise_level(gray),
    )
    report.ink_ratio = float((gray < 128).mean())
    if float(gray.std()) < 5.0:
        # Blank/empty page: preprocessing cannot create text and "overexposed"
        # warnings would be noise in the review queue.
        report.blank = True
        report.issues.append(Issue("blank", "info", report.ink_ratio, "空白/无文字页"))
        return report

    if abs(report.skew_deg) >= SKEW_ERROR_DEG:
        report.issues.append(Issue("skew", "error", report.skew_deg,
                                   f"页面倾斜 {report.skew_deg:.1f}°"))
    elif abs(report.skew_deg) >= SKEW_WARN_DEG:
        report.issues.append(Issue("skew", "warn", report.skew_deg,
                                   f"页面轻微倾斜 {report.skew_deg:.1f}°"))
    if report.blur < BLUR_MIN:
        report.issues.append(Issue("blur", "warn", report.blur,
                                   "图像偏模糊，文字边缘不锐利"))
    if report.contrast < CONTRAST_MIN:
        report.issues.append(Issue("contrast", "warn", report.contrast,
                                   "对比度偏低（可能褪色/曝光不足）"))
    if report.brightness < BRIGHTNESS_MIN:
        report.issues.append(Issue("dark", "warn", report.brightness, "整体偏暗"))
    elif report.brightness > BRIGHTNESS_MAX:
        report.issues.append(Issue("bright", "warn", report.brightness, "整体过曝"))
    if report.yellow_b > YELLOW_B_MAX:
        report.issues.append(Issue("yellow", "info", report.yellow_b,
                                   "纸张泛黄（旧书常见，可做背景白化）"))
    if report.border_ratio > BORDER_DARK_RATIO:
        report.issues.append(Issue("border", "warn", report.border_ratio,
                                   "扫描黑边/边缘占比偏高"))
    if report.shadow_delta > SHADOW_DELTA_MAX:
        report.issues.append(Issue("shadow", "warn", report.shadow_delta,
                                   "左右亮度差偏大（装订阴影/侧光）"))
    if report.noise > NOISE_MAX:
        report.issues.append(Issue("noise", "info", report.noise, "扫描噪点偏多"))
    if ppi is not None and ppi < 200:
        report.issues.append(Issue("resolution", "warn", ppi,
                                   f"有效分辨率约 {ppi:.0f} ppi（低于 200）"))

    actions: list[str] = []
    if report.border_ratio > BORDER_DARK_RATIO:
        actions.append("crop_border")
    if abs(report.skew_deg) >= SKEW_WARN_DEG:
        actions.append("deskew")
    if report.shadow_delta > SHADOW_DELTA_MAX:
        actions.append("remove_shadow")
    if report.contrast < CONTRAST_MIN or report.yellow_b > YELLOW_B_MAX:
        actions.append("clahe")
    if report.noise > NOISE_MAX:
        actions.append("denoise")
    if report.blur < BLUR_MIN:
        actions.append("sharpen")
    report.actions = actions
    return report


def analyze_page_image(path: str | Path, size_pt: tuple[float, float] | None = None) -> QualityReport:
    return analyze_image(load_image(path), size_pt=size_pt)
