"""AI 校对器（M5）：第一轮基础校对 + 第二轮上下文校对。

只做“恢复原文”的修改：每条修改都经过字符级门控（app/ai/diff.py），
并记录原文、模型输出、理由、置信度与最终状态；被拒绝的修改不会写回。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ..config import Config
from .diff import DiffVerdict, evaluate
from .provider import AIError, AIProvider

_SYSTEM = """你是旧书/学术文献的 OCR 校对器。你的唯一任务是恢复被 OCR 识别错的原文。

硬性规则：
1. 忠实原文高于通顺；不要改写、润色、总结、扩写或删减作者文字。
2. 不要修正作者语法、观点、历史用语或旧拼写。
3. 只修改有把握的 OCR 错误：形近字、漏字、多字、标点、断词、明显乱码。
4. 数字、年代、人名、书名、否定词如果没有把握，保持原样。
5. 保留原有标点风格与段落。

只输出 JSON（不要 markdown 代码块）：
{"corrected": "校对后的完整段落", "reason": "一句话说明修改依据；没有修改则写 none"}
"""

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


@dataclass
class Correction:
    paragraph_id: str
    page: int
    original: str
    proposed: str
    reason: str
    round_name: str
    model: str
    ocr_confidence: float
    diff: DiffVerdict
    confidence: float
    status: str          # unchanged | auto | review | rejected
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    requested_model: str = ""
    actual_model: str = ""
    base_url: str = ""
    latency_sec: float = 0.0
    call_status: str = "ok"

    @property
    def applied(self) -> bool:
        return self.status == "auto"

    def to_dict(self) -> dict:
        return {
            "paragraph_id": self.paragraph_id, "page": self.page,
            "original": self.original, "proposed": self.proposed,
            "reason": self.reason, "round": self.round_name, "model": self.model,
            "ocr_confidence": round(self.ocr_confidence, 4),
            "diff": self.diff.to_dict(),
            "confidence": round(self.confidence, 4), "status": self.status,
            "applied": self.applied,
            "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
            "cost_usd": round(self.cost_usd, 6),
            "requested_model": self.requested_model,
            "actual_model": self.actual_model,
            "base_url": self.base_url,
            "latency_sec": round(self.latency_sec, 3),
            "call_status": self.call_status,
        }


def _parse_response(text: str, original: str) -> tuple[str, str]:
    clean = _FENCE.sub("", text).strip()
    try:
        payload = json.loads(clean)
        corrected = payload.get("corrected")
        if isinstance(corrected, str):
            return corrected, str(payload.get("reason", ""))[:300]
    except (json.JSONDecodeError, AttributeError):
        pass
    # Tolerate a plain-text answer; it still has to pass the diff gate.
    if clean and not clean.startswith("{"):
        return clean, "模型返回纯文本"
    return original, "无法解析模型输出"


class Corrector:
    def __init__(self, cfg: Config, provider: AIProvider) -> None:
        self.cfg = cfg
        self.provider = provider

    def correct(self, paragraph: Any, *, context: str = "",
                terms: list[dict[str, str]] | None = None,
                round_name: str = "round1") -> Correction:
        user = paragraph.text
        sections: list[str] = []
        if context:
            sections.append("上下文（仅供判断断句/错序，不要复制进答案）：\n" + context)
        if terms:
            glossary = "\n".join(f"- {item.get('source', '')} → {item.get('target', '')}"
                                 for item in terms[:80])
            sections.append("全书术语表（必须保持统一，不要改写成其他译名）：\n" + glossary)
        sections.append("原文：\n" + paragraph.text)
        user = "\n\n".join(sections)
        try:
            response = self.provider.complete(_SYSTEM, user, json_mode=False)
        except AIError:
            raise
        corrected, reason = _parse_response(response.text, paragraph.text)
        diff = evaluate(paragraph.text, corrected,
                        max_change_ratio=self.cfg.ai.max_change_ratio,
                        min_similarity=0.6)
        confidence = (0.5 * paragraph.confidence + 0.5 * diff.similarity
                      if paragraph.confidence else diff.similarity)
        if corrected.strip() == paragraph.text.strip():
            status = "unchanged"
        elif not diff.allowed:
            status = "rejected"
        elif (confidence >= self.cfg.ai.auto_threshold and diff.change_ratio <= 0.15
              and not diff.punctuation_only):
            status = "auto"
        else:
            status = "review"
        return Correction(
            paragraph_id=paragraph.id, page=paragraph.page_start,
            original=paragraph.text, proposed=corrected, reason=reason or "none",
            round_name=round_name, model=response.model,
            ocr_confidence=paragraph.confidence, diff=diff, confidence=confidence,
            status=status, tokens_in=response.tokens_in,
            tokens_out=response.tokens_out, cost_usd=response.cost_usd,
            requested_model=response.requested_model or response.model,
            actual_model=response.model, base_url=response.base_url,
            latency_sec=response.latency_sec, call_status=response.call_status,
        )

    def vision_review(self, paragraph: Any, image_path: str, bbox: list[float],
                      *, terms: list[dict[str, str]] | None = None) -> Correction:
        """R4：把原页裁切图交给视觉模型，只读取该区域的文字。"""
        system = """你是旧书 OCR 视觉校对器。你只能根据图像中指定区域的像素判断文字，
不能根据语义猜测、不能改写。只输出 JSON：
{"corrected": "你从图像读到的完整文字（保持原标点/大小写）", "reason": "图像依据"}
"""
        user = (f"区域（像素坐标 x0,y0,x1,y1）：{bbox}\n"
                f"OCR 当前结果（仅供对照，可能有错）：\n{paragraph.text}")
        if terms:
            user += "\n术语表：" + "; ".join(
                f"{item.get('source')}→{item.get('target')}" for item in terms[:40])
        try:
            response = self.provider.complete_vision(system, user, image_path)
        except AIError:
            raise
        corrected, reason = _parse_response(response.text, paragraph.text)
        diff = evaluate(paragraph.text, corrected,
                        max_change_ratio=self.cfg.ai.max_change_ratio,
                        min_similarity=0.5, allow_number_change=True)
        similarity = diff.similarity
        confidence = 0.7 * similarity + 0.3 * max(paragraph.confidence, 0.5)
        if corrected.strip() == paragraph.text.strip():
            status = "unchanged"
        elif not diff.allowed:
            status = "rejected"
        elif confidence >= self.cfg.ai.auto_threshold and not diff.punctuation_only:
            status = "auto"
        else:
            status = "review"
        return Correction(
            paragraph_id=paragraph.id, page=paragraph.page_start,
            original=paragraph.text, proposed=corrected,
            reason=(reason or "vision")[:300], round_name="round4",
            model=response.model, ocr_confidence=paragraph.confidence,
            diff=diff, confidence=confidence, status=status,
            tokens_in=response.tokens_in, tokens_out=response.tokens_out,
            cost_usd=response.cost_usd,
            requested_model=response.requested_model or response.model,
            actual_model=response.model, base_url=response.base_url,
            latency_sec=response.latency_sec, call_status=response.call_status)
