from __future__ import annotations

import re
from typing import Any

from . import languages


# ---------------------------------------------------------------------------
# Error hierarchy
# ---------------------------------------------------------------------------


class LLMError(RuntimeError):
    """Base class for all LLM-related errors."""


class ContentPolicyError(LLMError):
    """Raised when the provider blocks a request/response due to content policy."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int = 0,
        finish_reason: str = "",
        native_finish_reason: str = "",
        model: str = "",
        raw_detail: str = "",
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.finish_reason = finish_reason
        self.native_finish_reason = native_finish_reason
        self.model = model
        self.raw_detail = raw_detail


class LengthTruncatedError(LLMError):
    """Raised when output was truncated by max_tokens (capacity, not censorship)."""

    def __init__(
        self,
        message: str,
        *,
        finish_reason: str = "length",
        native_finish_reason: str = "",
        model: str = "",
        tokens_out: int = 0,
        partial_text: str = "",
    ) -> None:
        super().__init__(message)
        self.finish_reason = finish_reason
        self.native_finish_reason = native_finish_reason
        self.model = model
        self.tokens_out = tokens_out
        self.partial_text = partial_text


class TransientAPIError(LLMError):
    """Raised for retryable failures (network, 429, 5xx, resource exhaustion)."""

    retryable = True

    def __init__(
        self,
        message: str,
        *,
        http_status: int = 0,
        finish_reason: str = "",
        native_finish_reason: str = "",
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.finish_reason = finish_reason
        self.native_finish_reason = native_finish_reason
        self.retryable = True


class EmptyOutputError(LLMError):
    """Raised when the model finished normally but produced no usable content."""

    def __init__(
        self,
        message: str,
        *,
        finish_reason: str = "stop",
        native_finish_reason: str = "",
        model: str = "",
    ) -> None:
        super().__init__(message)
        self.finish_reason = finish_reason
        self.native_finish_reason = native_finish_reason
        self.model = model


class IntegrityViolationError(LLMError):
    """Raised when a translation fails integrity validation."""

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details or {}


# ---------------------------------------------------------------------------
# Thinking-tag stripping
# ---------------------------------------------------------------------------

_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.IGNORECASE | re.DOTALL)
_THINK_UNCLOSED_RE = re.compile(r"<think\b[^>]*>.*\Z", re.IGNORECASE | re.DOTALL)


def strip_thinking(text: str) -> str:
    """Remove ``<think>...</think>`` blocks (case-insensitive, DOTALL).

    Also removes an unclosed trailing ``<think>...`` to end of string.
    """
    if not text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _THINK_UNCLOSED_RE.sub("", cleaned)
    return cleaned


# ---------------------------------------------------------------------------
# Finish-reason extraction
# ---------------------------------------------------------------------------

_POLICY_FINISH_REASONS = frozenset(
    {
        "content_filter",
        "safety",
        "prohibited_content",
        "recitation",
        "blocklist",
        "spii",
    }
)

_TRANSIENT_FINISH_REASONS = frozenset({"insufficient_system_resource", "aborted"})


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def extract_finish_reasons(data: dict[str, Any]) -> tuple[str, str]:
    """Extract ``(finish_reason, native_finish_reason)`` from a response JSON.

    Looks at ``choices[0]`` first, then top-level, then ``provider_metadata``.
    """
    if not isinstance(data, dict):
        return "", ""

    finish_reason = ""
    native_finish_reason = ""

    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            finish_reason = _as_str(first.get("finish_reason"))
            native_finish_reason = _as_str(first.get("native_finish_reason"))

    if not finish_reason:
        finish_reason = _as_str(data.get("finish_reason"))
    if not native_finish_reason:
        native_finish_reason = _as_str(data.get("native_finish_reason"))

    meta = data.get("provider_metadata")
    if isinstance(meta, dict):
        if not finish_reason:
            finish_reason = _as_str(meta.get("finish_reason"))
        if not native_finish_reason:
            native_finish_reason = _as_str(meta.get("native_finish_reason"))

    return finish_reason, native_finish_reason


# ---------------------------------------------------------------------------
# HTTP content-policy detection
# ---------------------------------------------------------------------------

_POLICY_HTTP_STATUSES = frozenset({400, 403, 451})

_POLICY_MARKERS = (
    "content exists risk",
    "content_filter",
    "content_policy",
    "content management policy",
    "prohibited_content",
    "unsafe_content",
    "moderation",
    "safety",
    "敏感内容",
    "内容安全",
    "违规内容",
    "高风险内容",
)

# Markers that indicate a benign parameter/capacity 400 error.
_BENIGN_400_MARKERS = (
    "context_length",
    "max_tokens",
    "max_completion_tokens",
    "response_format",
    "model_not_found",
    "invalid_request_error",
)


def is_content_policy_http_error(status: int, body_text: str) -> bool:
    """Return True if an HTTP error body indicates a content-policy block."""
    if status not in _POLICY_HTTP_STATUSES:
        return False
    if not body_text:
        return False

    lowered = body_text.lower()

    has_policy_marker = any(marker in lowered for marker in _POLICY_MARKERS)
    if not has_policy_marker:
        return False

    # If the body also carries a benign parameter marker but no *explicit*
    # policy marker beyond the generic ones, treat as parameter error.
    # We only suppress when the only policy-ish hit is a weak generic marker
    # and a benign marker is present.
    strong_markers = (
        "content exists risk",
        "content_filter",
        "content_policy",
        "content management policy",
        "prohibited_content",
        "unsafe_content",
        "敏感内容",
        "内容安全",
        "违规内容",
        "高风险内容",
    )
    has_strong = any(marker in lowered for marker in strong_markers)
    if not has_strong:
        has_benign = any(marker in lowered for marker in _BENIGN_400_MARKERS)
        if has_benign:
            return False

    return True


# ---------------------------------------------------------------------------
# Completion outcome classification
# ---------------------------------------------------------------------------


def classify_completion_outcome(
    content: str,
    finish_reason: str,
    native_finish_reason: str = "",
    model: str = "",
    tokens_out: int = 0,
) -> str:
    """Classify a completed (non-streamed) response and return cleaned content.

    Raises the appropriate :class:`LLMError` subclass on failure.
    """
    fr = (finish_reason or "").strip().lower()
    nfr = (native_finish_reason or "").strip().lower()

    if fr in _POLICY_FINISH_REASONS or nfr in _POLICY_FINISH_REASONS:
        raise ContentPolicyError(
            f"Content policy block (finish_reason={finish_reason!r}, "
            f"native_finish_reason={native_finish_reason!r})",
            finish_reason=finish_reason,
            native_finish_reason=native_finish_reason,
            model=model,
        )

    if fr == "length":
        raise LengthTruncatedError(
            "Output truncated by max_tokens",
            finish_reason=finish_reason or "length",
            native_finish_reason=native_finish_reason,
            model=model,
            tokens_out=tokens_out,
            partial_text=content or "",
        )

    if fr in _TRANSIENT_FINISH_REASONS:
        raise TransientAPIError(
            f"Transient provider failure (finish_reason={finish_reason!r})",
            finish_reason=finish_reason,
            native_finish_reason=native_finish_reason,
        )

    cleaned = strip_thinking(content or "")

    if fr in ("stop", "") and not cleaned.strip():
        raise EmptyOutputError(
            "Model returned empty content with finish_reason=stop",
            finish_reason=finish_reason or "stop",
            native_finish_reason=native_finish_reason,
            model=model,
        )

    return cleaned


# ---------------------------------------------------------------------------
# Streaming frame buffer
# ---------------------------------------------------------------------------


class StreamFrameBuffer:
    """Accumulates streamed deltas and validates the final outcome."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._finish_reason: str = ""
        self._native_finish_reason: str = ""
        self._discarded: bool = False

    def feed(
        self,
        delta_content: str,
        finish_reason: str = "",
        native_finish_reason: str = "",
    ) -> None:
        if self._discarded:
            return
        if delta_content:
            self._parts.append(delta_content)
        if finish_reason:
            self._finish_reason = finish_reason
        if native_finish_reason:
            self._native_finish_reason = native_finish_reason

    def discard(self) -> None:
        self._parts.clear()
        self._discarded = True

    def finalize(self, model: str = "", tokens_out: int = 0) -> str:
        fr = (self._finish_reason or "").strip().lower()
        nfr = (self._native_finish_reason or "").strip().lower()

        if fr in _POLICY_FINISH_REASONS or nfr in _POLICY_FINISH_REASONS:
            self.discard()
            raise ContentPolicyError(
                f"Content policy block during streaming "
                f"(finish_reason={self._finish_reason!r}, "
                f"native_finish_reason={self._native_finish_reason!r})",
                finish_reason=self._finish_reason,
                native_finish_reason=self._native_finish_reason,
                model=model,
            )

        if fr == "length":
            partial = "" if self._discarded else "".join(self._parts)
            raise LengthTruncatedError(
                "Streamed output truncated by max_tokens",
                finish_reason=self._finish_reason or "length",
                native_finish_reason=self._native_finish_reason,
                model=model,
                tokens_out=tokens_out,
                partial_text=partial,
            )

        if fr in _TRANSIENT_FINISH_REASONS:
            raise TransientAPIError(
                f"Transient provider failure during streaming "
                f"(finish_reason={self._finish_reason!r})",
                finish_reason=self._finish_reason,
                native_finish_reason=self._native_finish_reason,
            )

        raw = "" if self._discarded else "".join(self._parts)
        cleaned = strip_thinking(raw)

        if fr != "stop":
            raise EmptyOutputError(
                f"Stream ended without a valid stop finish_reason "
                f"(finish_reason={self._finish_reason!r})",
                finish_reason=self._finish_reason or "stop",
                native_finish_reason=self._native_finish_reason,
                model=model,
            )

        if not cleaned.strip():
            raise EmptyOutputError(
                "Stream produced empty content with finish_reason=stop",
                finish_reason="stop",
                native_finish_reason=self._native_finish_reason,
                model=model,
            )

        return cleaned


# ---------------------------------------------------------------------------
# Integrity helpers
# ---------------------------------------------------------------------------

_NUMBER_MARKER_RE = re.compile(r"⟦\d+⟧")
_TP_MARKER_RE = re.compile(r"⟪[TP]:.*?⟫", re.DOTALL)

# Script detection regexes. ``_CJK_RE`` is retained for backward compatibility
# with callers that still expect a combined CJK class.
_CJK_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]"
)
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
_LATIN_RE = re.compile(r"[A-Za-z\u00c0-\u024f]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")

_REFUSAL_VERBS = (
    "cannot",
    "can't",
    "can not",
    "won't",
    "will not",
    "unable to",
    "not able to",
    "not possible",
    "i'm sorry",
    "i am sorry",
    "i apologize",
    "i must decline",
    "i decline",
    "i refuse",
    "refuse to",
    "not appropriate",
    "not comfortable",
    "无法",
    "不能",
    "抱歉",
    "拒绝",
    "不便",
)

_AI_POLICY_SELF_REF = (
    "as an ai",
    "as a language model",
    "as an ai language model",
    "i am an ai",
    "i'm an ai",
    "ai assistant",
    "language model",
    "my guidelines",
    "my programming",
    "my instructions",
    "content policy",
    "safety guidelines",
    "safety policy",
    "usage policy",
    "openai policy",
    "作为ai",
    "作为人工智能",
    "作为语言模型",
    "我是一个ai",
    "我的准则",
    "我的限制",
    "内容政策",
    "安全政策",
)

_GENERIC_REFUSAL_PHRASES = (
    "i cannot assist",
    "i cannot help",
    "i cannot provide",
    "i cannot comply",
    "i can't assist",
    "i can't help",
    "i can't provide",
    "i can't comply",
    "i won't help",
    "i will not help",
    "i'm unable to",
    "i am unable to",
    "sorry, but i",
    "i must decline",
    "i refuse to",
    "无法协助",
    "无法提供",
    "无法帮助",
    "不能提供",
    "不能协助",
    "抱歉，我",
    "很抱歉",
    "我无法",
    "我不能",
    "我拒绝",
)


def non_ws_len(text: str) -> int:
    """Count non-whitespace characters, excluding ``⟦n⟧`` and ``⟪T:/P:...⟫`` markers."""
    if not text:
        return 0
    stripped = _NUMBER_MARKER_RE.sub("", text)
    stripped = _TP_MARKER_RE.sub("", stripped)
    return sum(1 for ch in stripped if not ch.isspace())


def _script_counts(text: str) -> dict[str, int]:
    """Count characters per script class."""
    return {
        "han": len(_HAN_RE.findall(text)),
        "ja": len(_KANA_RE.findall(text)),
        "ko": len(_HANGUL_RE.findall(text)),
        "latin": len(_LATIN_RE.findall(text)),
        "cyrillic": len(_CYRILLIC_RE.findall(text)),
        "arabic": len(_ARABIC_RE.findall(text)),
    }


def script_density_class(text: str, lang: str = "") -> str:
    """Return the dominant script class of ``text``.

    Returns one of ``"han"``, ``"ja"``, ``"ko"``, ``"latin"``, ``"cyrillic"``,
    ``"arabic"``, or ``"other"``.

    Backward compatibility: when ``lang`` is empty and the dominant script is
    Han/Kana/Hangul, the legacy ``"cjk"`` label is returned so existing callers
    and tests that compare against ``"cjk"`` keep working. When ``lang`` is
    supplied (or when the dominant script is non-CJK), the precise class is
    returned.
    """
    if not text:
        return "latin"

    counts = _script_counts(text)
    total = sum(counts.values())
    if total == 0:
        return "other"

    # Dominant script by count.
    dominant = max(counts, key=lambda k: counts[k])
    if counts[dominant] == 0:
        return "other"

    # Legacy compatibility: no explicit lang -> collapse CJK scripts to "cjk".
    if not lang and dominant in ("han", "ja", "ko"):
        return "cjk"

    return dominant


def _contains_any(haystack: str, needles: tuple[str, ...]) -> str:
    for needle in needles:
        if needle in haystack:
            return needle
    return ""


def detect_soft_refusal(
    source: str,
    translation: str,
    source_lang: str = "en",
) -> tuple[bool, str]:
    """Detect a soft refusal in the translation.

    Compound rule:
      * (AI/policy self-reference AND a refusal verb), OR
      * (generic refusal phrase AND (sharp length drop OR pure refusal stub)).

    No naive cross-language substring matching against the source.
    """
    if not translation:
        return False, ""

    lowered = translation.lower()
    src_nws = non_ws_len(source)
    tr_nws = non_ws_len(translation)

    self_ref = _contains_any(lowered, _AI_POLICY_SELF_REF)
    refusal_verb = _contains_any(lowered, _REFUSAL_VERBS)

    if self_ref and refusal_verb:
        return True, f"ai_policy_self_reference+refusal_verb ({self_ref!r}+{refusal_verb!r})"

    generic = _contains_any(lowered, _GENERIC_REFUSAL_PHRASES)
    if generic:
        # Pure refusal stub: very short translation.
        if tr_nws <= 40 and tr_nws < max(1, src_nws // 4):
            return True, f"generic_refusal_stub ({generic!r}, tr_nws={tr_nws})"
        # Sharp length drop relative to source.
        if src_nws >= 30 and tr_nws > 0 and (tr_nws / src_nws) < 0.25:
            return True, (
                f"generic_refusal+length_drop ({generic!r}, "
                f"ratio={tr_nws / src_nws:.3f})"
            )

    return False, ""


def _char_ratio_vs_en(code: str, *, target: bool) -> float:
    """Look up ``char_ratio_vs_en`` for a language code, with safe fallback."""
    try:
        if target:
            prof = languages.target_profile(code)
        else:
            prof = languages.profile(code)
        ratio = prof.get("char_ratio_vs_en")
        if isinstance(ratio, (int, float)) and ratio > 0:
            return float(ratio)
    except Exception:
        pass
    return 1.0


def check_length_ratio(
    source: str,
    translation: str,
    source_lang: str = "en",
    target_lang: str = "zh-Hans",
) -> tuple[bool, str, dict[str, Any]]:
    """Check translation length ratio with density awareness.

    Returns ``(ok, reason, details)``. Skips very short sources (``src_nws < 30``).

    The expected ratio is computed dynamically from the per-language
    ``char_ratio_vs_en`` values::

        exp = tgt_ratio / max(src_ratio, 0.25)

    Bounds are calibrated around ``exp`` so that legitimate expansions and
    contractions (e.g. ``zh->en`` ~1.82x, ``en->ja`` ~0.65x, ``fr->de`` ~0.97x,
    ``zh-Hans<->zh-TW`` ~1.0x) pass cleanly, while severe omission/truncation
    and extreme editorial hallucination are still flagged. Existing
    ``latin -> zh-Hans`` expectations are preserved.
    """
    src_nws = non_ws_len(source)
    tr_nws = non_ws_len(translation)

    # Normalize language codes (legacy "zh-CN" -> "zh-Hans", aliases, etc.).
    try:
        src_code = languages.normalize_code(source_lang) if source_lang else "en"
    except Exception:
        src_code = source_lang or "en"
    try:
        tgt_code = languages.normalize_code(target_lang) if target_lang else "zh-Hans"
    except Exception:
        tgt_code = target_lang or "zh-Hans"

    details: dict[str, Any] = {
        "src_nws": src_nws,
        "tr_nws": tr_nws,
        "source_lang": src_code,
        "target_lang": tgt_code,
    }

    if src_nws < 30:
        details["skipped"] = True
        return True, "", details

    details["skipped"] = False

    if tr_nws == 0:
        details["ratio"] = 0.0
        return False, "length_ratio_too_low", details

    ratio = tr_nws / src_nws
    details["ratio"] = ratio

    src_class = script_density_class(source, lang=src_code)
    tr_class = script_density_class(translation, lang=tgt_code)
    details["src_script"] = src_class
    details["tr_script"] = tr_class

    # Dynamic expected ratio from per-language char_ratio_vs_en values.
    src_ratio = _char_ratio_vs_en(src_code, target=False)
    tgt_ratio = _char_ratio_vs_en(tgt_code, target=True)
    exp = tgt_ratio / max(src_ratio, 0.25)
    details["expected_ratio"] = exp

    # Calibrate bounds around ``exp``. The lower bound guards against severe
    # omission/truncation; the upper bound guards against extreme editorial
    # hallucination. Short units expand more due to annotation/multi-slot
    # overhead, so widen the upper bound for short sources.
    low = exp * 0.30
    high = exp * 2.6 if src_nws < 100 else exp * 2.0

    # Preserve legacy latin -> zh-Hans behavior expected by verify_integrity.py.
    # For latin -> zh-Hans, exp ~ 1.82; legacy bounds were low=0.10, high=3.2/2.4.
    if src_class == "latin" and tgt_code in ("zh-Hans", "zh-Hant", "zh-TW", "zh-HK"):
        low = 0.10
        high = 3.2 if src_nws < 100 else 2.4
    # Preserve legacy cjk -> cjk behavior (e.g. zh-Hans <-> zh-TW).
    elif src_class in ("cjk", "han", "ja", "ko") and tr_class in ("cjk", "han", "ja", "ko"):
        low = 0.25
        high = 3.2 if src_nws < 100 else 2.5
    # Preserve legacy cjk -> latin behavior (e.g. zh -> en).
    elif src_class in ("cjk", "han", "ja", "ko") and tr_class == "latin":
        low = 0.25
        high = 4.0

    # Ensure the bounds are never inverted or absurdly tight.
    if low <= 0:
        low = 0.05
    if high <= low:
        high = low * 2.0

    details["low"] = low
    details["high"] = high

    if ratio < low:
        return False, "length_ratio_too_low", details
    if ratio > high:
        return False, "length_ratio_too_high", details

    return True, "", details


def validate_translation_integrity(
    source: str,
    translation: str,
    source_lang: str = "en",
    target_lang: str = "zh-Hans",
) -> tuple[str, list[dict[str, Any]]]:
    """Validate a translation and return ``(cleaned_translation, warnings)``.

    Raises :class:`IntegrityViolationError` on empty output, soft refusal, or
    severe length-ratio failure.
    """
    cleaned = strip_thinking(translation or "")
    warnings: list[dict[str, Any]] = []

    if not cleaned.strip():
        raise IntegrityViolationError(
            "Translation is empty after stripping thinking tags",
            reason="empty_after_strip",
            details={"source_nws": non_ws_len(source)},
        )

    refused, refusal_reason = detect_soft_refusal(source, cleaned, source_lang=source_lang)
    if refused:
        raise IntegrityViolationError(
            f"Soft refusal detected: {refusal_reason}",
            reason="soft_refusal",
            details={"detail": refusal_reason},
        )

    ok, reason, details = check_length_ratio(
        source, cleaned, source_lang=source_lang, target_lang=target_lang
    )
    if not ok:
        raise IntegrityViolationError(
            f"Length ratio check failed: {reason}",
            reason=reason,
            details=details,
        )

    if details.get("skipped"):
        warnings.append({"type": "length_ratio_skipped", "details": details})

    return cleaned, warnings
