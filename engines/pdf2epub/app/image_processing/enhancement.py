"""按页面质量选择预处理步骤（阶段 M1 基础版）。

所有步骤都产生新图；参数写入报告，便于复现。不会修改原始页图。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .quality import QualityReport

PROFILES = ("light", "old_book", "aggressive")


@dataclass
class PreprocessResult:
    image: np.ndarray
    actions: list[str]
    params: dict

    def to_dict(self) -> dict:
        return {"actions": self.actions, "params": self.params}


def _crop_to_content(image: np.ndarray) -> tuple[np.ndarray, dict]:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    rows = np.where(binary.sum(axis=1) > 0)[0]
    cols = np.where(binary.sum(axis=0) > 0)[0]
    if not len(rows) or not len(cols):
        return image, {"cropped": False}
    height, width = gray.shape
    top, bottom = int(rows[0]), int(rows[-1])
    left, right = int(cols[0]), int(cols[-1])
    pad_y = max(4, int(height * 0.005))
    pad_x = max(4, int(width * 0.005))
    top, left = max(0, top - pad_y), max(0, left - pad_x)
    bottom, right = min(height - 1, bottom + pad_y), min(width - 1, right + pad_x)
    if (bottom - top) * (right - left) < 0.5 * height * width:
        return image, {"cropped": False}
    return image[top:bottom + 1, left:right + 1], {
        "cropped": True, "box": [left, top, right, bottom]}


def _deskew(image: np.ndarray, angle: float) -> tuple[np.ndarray, dict]:
    height, width = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
    rotated = cv2.warpAffine(image, matrix, (width, height),
                             flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return rotated, {"angle": round(angle, 3)}


def _remove_shadow(image: np.ndarray) -> tuple[np.ndarray, dict]:
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lightness = lab[:, :, 0]
    sigma = max(15, min(lightness.shape) // 20)
    background = cv2.GaussianBlur(lightness, (0, 0), sigma)
    normalized = cv2.divide(lightness, background, scale=255)
    lab[:, :, 0] = np.clip(normalized, 0, 255).astype(np.uint8)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR), {"sigma": sigma}


def _clahe(image: np.ndarray, clip: float) -> tuple[np.ndarray, dict]:
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    equalizer = cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8))
    lab[:, :, 0] = equalizer.apply(lab[:, :, 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR), {"clip": clip}


def _denoise(image: np.ndarray, strength: int) -> tuple[np.ndarray, dict]:
    if strength >= 2:
        return (cv2.fastNlMeansDenoisingColored(image, None, 3, 3, 7, 21),
                {"method": "fastNlMeans", "strength": strength})
    return cv2.medianBlur(image, 3), {"method": "median", "strength": strength}


def _sharpen(image: np.ndarray, amount: float) -> tuple[np.ndarray, dict]:
    blurred = cv2.GaussianBlur(image, (0, 0), 1.0)
    sharpened = cv2.addWeighted(image, 1 + amount, blurred, -amount, 0)
    return sharpened, {"amount": amount}


def sauvola(image: np.ndarray, window: int = 31, k: float = 0.2) -> np.ndarray:
    """旧书常用的自适应二值化；返回灰度图（0/255）。"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    gray = gray.astype(np.float32)
    mean = cv2.boxFilter(gray, -1, (window, window), normalize=True)
    square = cv2.boxFilter(gray * gray, -1, (window, window), normalize=True)
    std = np.sqrt(np.maximum(square - mean * mean, 0))
    threshold = mean * (1 + k * (std / 128.0 - 1))
    return np.where(gray > threshold, 255, 0).astype(np.uint8)


def preprocess(image: np.ndarray, report: QualityReport,
               profile: str = "old_book") -> PreprocessResult:
    if profile not in PROFILES:
        raise ValueError(f"未知图像配置: {profile}")
    actions: list[str] = []
    params: dict = {"profile": profile}
    result = image

    if "crop_border" in report.actions:
        result, info = _crop_to_content(result)
        params["crop"] = info
        if info.get("cropped"):
            actions.append("crop_border")

    if "deskew" in report.actions:
        result, info = _deskew(result, -report.skew_deg)
        params["deskew"] = info
        actions.append("deskew")

    if "remove_shadow" in report.actions:
        result, info = _remove_shadow(result)
        params["shadow"] = info
        actions.append("remove_shadow")

    if "clahe" in report.actions:
        clip = {"light": 1.2, "old_book": 2.0, "aggressive": 3.0}[profile]
        result, info = _clahe(result, clip)
        params["clahe"] = info
        actions.append("clahe")

    if "denoise" in report.actions:
        strength = {"light": 1, "old_book": 1, "aggressive": 2}[profile]
        result, info = _denoise(result, strength)
        params["denoise"] = info
        actions.append("denoise")

    if "sharpen" in report.actions:
        amount = {"light": 0.6, "old_book": 0.9, "aggressive": 1.2}[profile]
        result, info = _sharpen(result, amount)
        params["sharpen"] = info
        actions.append("sharpen")

    if profile == "aggressive" and report.yellow_b > 145:
        result = _white_background(result)
        actions.append("white_background")
        params["white_background"] = True

    return PreprocessResult(result, actions, params)


def _white_background(image: np.ndarray) -> np.ndarray:
    """Scale channels so the paper estimate becomes neutral white."""
    channels = image.reshape(-1, 3).astype(np.float32)
    paper = np.percentile(channels, 95, axis=0)
    paper[paper < 1] = 255
    scale = 245.0 / paper
    return np.clip(image.astype(np.float32) * scale, 0, 255).astype(np.uint8)


def save_image(image: np.ndarray, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ok, buffer = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError(f"PNG 编码失败: {target}")
    target.write_bytes(buffer.tobytes())
    return target
