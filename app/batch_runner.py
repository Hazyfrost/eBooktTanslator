"""Modular batch execution helpers: per-book unit cache, preprocessing/planning,
and JSON batch execution with dynamic sizing, capacity classification, bisection
re-queue and immediate sub-batch commit.

Design notes
------------
* ``BookUnitCache`` is a thread-safe, per-book on-disk cache keyed by a hash of
  the unit's marked source plus target language, style signature and adapter
  mode. It is deliberately independent of batch size / ``pack_max_chars`` so
  cache hits survive batch-size changes.
* ``preprocess_and_plan`` walks the manuscript in exact source order, applies
  chapter-level skip and paragraph filtering (locking those units verbatim),
  resolves cache hits, then plans JSON batches over the remaining pending
  units while preserving structural boundaries.
* ``DynamicBatchController`` owns the adaptive ``target_chars`` / ``max_segs``
  state machine, the pending queue and a bisect-front deque for right halves.
* ``execute_dynamic_batch`` classifies capacity vs transient errors, retries
  transient failures with bounded backoff, and on capacity failure shrinks the
  controller and re-queues the right half ahead of the pending queue.
* ``ContentPolicyError`` is treated as immediate single-unit isolation: a
  multi-unit batch that trips content policy is split with ZERO batch retries
  so unaffected units still succeed and only the triggering unit goes through
  single-unit fallback.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from . import batching, rules
from .integrity import (
    ContentPolicyError,
    EmptyOutputError,
    IntegrityViolationError,
    LengthTruncatedError,
    TransientAPIError,
)
from .manuscript import Manuscript, Unit, save_json
from .schemas import TranslationSettings

CACHE_FILENAME = "unit_cache.json"


# ---------------------------------------------------------------------------
# Per-book unit cache
# ---------------------------------------------------------------------------

class BookUnitCache:
    """Thread-safe per-book translation cache stored in ``cache_path``."""

    def __init__(self, cache_path: Path) -> None:
        self.cache_path = Path(cache_path)
        self._lock = threading.RLock()
        self._data: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self._load()

    def _load(self) -> None:
        try:
            if self.cache_path.exists():
                import json
                raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = {
                        str(k): v for k, v in raw.items()
                        if isinstance(v, dict) and isinstance(v.get("translation"), str)
                    }
        except Exception:
            self._data = {}

    def flush(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            payload = dict(self._data)
            self._dirty = False
        try:
            save_json(self.cache_path, payload)
        except Exception:
            pass

    @staticmethod
    def make_key(unit: Unit, target_language: str, style_sig: str,
                 adapter_mode: str) -> str:
        raw = (
            unit.source_marked()
            + "|" + (target_language or "")
            + "|" + (style_sig or "")
            + "|" + (adapter_mode or "")
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._data.get(key)
            if not isinstance(entry, dict):
                return None
            return dict(entry)

    def put(self, key: str, translation: str,
            terms_used: list[dict[str, str]] | None = None) -> None:
        if not isinstance(translation, str) or not translation:
            return
        with self._lock:
            self._data[key] = {
                "translation": translation,
                "terms_used": list(terms_used or []),
            }
            self._dirty = True


# ---------------------------------------------------------------------------
# Preprocessing & planning
# ---------------------------------------------------------------------------

def _is_pending(unit: Unit) -> bool:
    return unit.translation is None and unit.status != "locked" and not unit.is_blank()


def preprocess_and_plan(
    ms: Manuscript,
    settings: TranslationSettings,
    *,
    target_language: str,
    style_sig: str,
    adapter_mode: str,
    cache: BookUnitCache,
    blocked: set[str] | None = None,
    model_context_tokens: int = 0,
) -> dict[str, Any]:
    """Apply skip/filter/cache, then plan JSON batches over pending units."""
    total_units = 0
    chapter_skipped_units = 0
    filtered_units = 0
    cache_hit_units = 0
    resume_hit_units = 0

    ordered_pending: list[Unit] = []

    for doc in ms.documents:
        is_opf = getattr(doc, "doc_id", "") == "@opf"
        skip_chapter = False if is_opf else batching.should_skip_chapter(doc)
        in_notes = False if is_opf else batching.is_note_chapter(doc)

        for unit in doc.units:
            if unit.is_blank():
                continue
            total_units += 1

            if unit.translation is not None and unit.status == "translated":
                resume_hit_units += 1
                continue

            if not _is_pending(unit):
                continue

            if skip_chapter:
                unit.translation = unit.source_marked()
                unit.status = "locked"
                chapter_skipped_units += 1
                continue

            if batching.should_filter_unit(unit, in_note_chapter=in_notes)[0]:
                unit.translation = unit.source_marked()
                unit.status = "locked"
                filtered_units += 1
                continue

            key = cache.make_key(unit, target_language, style_sig, adapter_mode)
            hit = cache.get(key)
            if hit is not None:
                cached_tr = hit.get("translation")
                if isinstance(cached_tr, str) and cached_tr and rules.validate_markers(unit, cached_tr):
                    unit.translation = cached_tr
                    terms = hit.get("terms_used")
                    if isinstance(terms, list):
                        unit.terms_used = [t for t in terms if isinstance(t, dict)]
                    unit.status = "translated"
                    cache_hit_units += 1
                    continue

            ordered_pending.append(unit)

    init_max_segs = (
        batching.HARD_MAX_SEGS
        if getattr(settings, "pack_short_units", True)
        else 1
    )
    groups: list[dict[str, Any]] = []
    q = list(ordered_pending)
    while q:
        grp, q = batching.pull_next_json_batch(
            q,
            target_chars=batching.INITIAL_TARGET_CHARS,
            max_segs=init_max_segs,
            blocked=blocked,
        )
        if grp["units"]:
            groups.append(grp)

    pending_units = len(ordered_pending)
    stats = {
        "total_units": total_units,
        "chapter_skipped_units": chapter_skipped_units,
        "filtered_units": filtered_units,
        "cache_hit_units": cache_hit_units + resume_hit_units,
        "pending_units": pending_units,
        "batch_requests": len(groups),
    }
    skipped_total = chapter_skipped_units + filtered_units
    formatted_log = (
        f"总段数：{total_units} / 跳过段数：{skipped_total} / 待翻段数：{pending_units}\n"
        f"章节跳过段数：{chapter_skipped_units} / 段落过滤段数：{filtered_units} / "
        f"缓存命中段数：{stats['cache_hit_units']} / 实际待翻段数：{pending_units} / "
        f"合并后 API 请求总数：{stats['batch_requests']}"
    )
    return {
        "groups": groups,
        "pending_units_list": ordered_pending,
        "stats": stats,
        "log": formatted_log,
    }


# ---------------------------------------------------------------------------
# Dynamic batch controller
# ---------------------------------------------------------------------------

class DynamicBatchController:
    """Thread-safe adaptive batch sizing state machine."""

    def __init__(
        self,
        units: list[Unit],
        blocked: set[str] | None = None,
        *,
        initial_target_chars: int = batching.INITIAL_TARGET_CHARS,
        max_segs: int = batching.HARD_MAX_SEGS,
        tier_of: Any = None,
    ) -> None:
        self._lock = threading.RLock()
        # Optional unit -> "strong"/"light" routing. Batches never mix tiers:
        # a pulled batch is cut at the first tier change and the rest goes
        # back to the front of its queue.
        self.tier_of = tier_of
        self.target_chars = max(
            batching.MIN_TARGET_CHARS,
            min(batching.MAX_TARGET_CHARS, int(initial_target_chars)),
        )
        self.max_segs = max(1, min(batching.HARD_MAX_SEGS, int(max_segs)))
        self.min_target_chars = batching.MIN_TARGET_CHARS
        self.max_target_chars = batching.MAX_TARGET_CHARS
        self.min_max_segs = min(self.max_segs, batching.MIN_MAX_SEGS)
        self.locked_steady = False
        self.blocked = blocked
        self._main_queue: list[Unit] = list(units)
        self._bisect_front: deque[list[Unit]] = deque()

    def has_pending(self) -> bool:
        with self._lock:
            return bool(self._bisect_front or self._main_queue)

    def next_batch(self) -> dict[str, Any] | None:
        with self._lock:
            if self._bisect_front:
                chunk = self._bisect_front.popleft()
                group, rest = batching.pull_next_json_batch(
                    chunk,
                    target_chars=self.target_chars,
                    max_segs=min(self.max_segs, len(chunk)),
                    blocked=self.blocked,
                )
                group, back = self._split_by_tier(group)
                rest = back + rest
                if rest:
                    self._bisect_front.appendleft(rest)
                return group
            if not self._main_queue:
                return None
            group, rest = batching.pull_next_json_batch(
                self._main_queue,
                target_chars=self.target_chars,
                max_segs=self.max_segs,
                blocked=self.blocked,
            )
            group, back = self._split_by_tier(group)
            self._main_queue = back + rest
            return group

    def _split_by_tier(self, group: dict[str, Any]) -> tuple[dict[str, Any], list[Unit]]:
        units = list(group.get("units") or [])
        if self.tier_of is None or not units:
            return group, []
        tier = self.tier_of(units[0])
        cut = len(units)
        for i, u in enumerate(units[1:], start=1):
            if self.tier_of(u) != tier:
                cut = i
                break
        head, back = units[:cut], units[cut:]
        kind = group.get("kind", "batch") if len(head) >= 2 else "single"
        return {**group, "kind": kind, "units": head, "tier": tier}, back

    def record_success(self) -> None:
        with self._lock:
            if not self.locked_steady:
                self.target_chars = min(self.max_target_chars, self.target_chars + 2000)

    def record_capacity_failure(self, failed_units: list[Unit],
                                *, push_right: bool = True) -> list[Unit] | None:
        with self._lock:
            self.locked_steady = True
            prev_max_segs = self.max_segs
            new_target_chars = max(self.min_target_chars, self.target_chars - 2000)
            actual_chars = sum(len(u.source_marked()) for u in failed_units)
            if len(failed_units) >= prev_max_segs or actual_chars < new_target_chars:
                self.max_segs = max(self.min_max_segs, len(failed_units) // 2)
            self.target_chars = new_target_chars
            if len(failed_units) > 1:
                mid = len(failed_units) // 2
                right = failed_units[mid:]
                if push_right:
                    self._bisect_front.appendleft(list(right))
                return list(failed_units[:mid])
            return None


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------

_CAPACITY_MARKERS = (
    "context_length", "maximum context", "too many tokens", "prompt is too long",
)


def is_capacity_exception(exc: BaseException) -> bool:
    """Return True if ``exc`` signals a capacity/bisect condition.

    ``LengthTruncatedError`` is a capacity signal (output truncated by
    ``max_tokens``), NOT censorship: it must trigger batch split / bisection.
    """
    if isinstance(exc, LengthTruncatedError):
        return True
    if type(exc).__name__ in ("LLMCapacityError", "LengthTruncatedError"):
        return True
    msg = str(exc).lower()
    return any(m in msg for m in _CAPACITY_MARKERS)


def is_timeout_exception(exc: BaseException) -> bool:
    if type(exc).__name__ in ("LLMTimeoutError", "TimeoutError"):
        return True
    return "timeout" in str(exc).lower()


def _is_cancel_or_quota(exc: BaseException) -> bool:
    return type(exc).__name__ in ("LLMCancelled", "LLMQuotaError")


def _is_policy_error(exc: BaseException) -> bool:
    """Return True if ``exc`` is a content-policy block."""
    if isinstance(exc, ContentPolicyError):
        return True
    return type(exc).__name__ == "ContentPolicyError"


def _is_integrity_error(exc: BaseException) -> bool:
    """Return True if ``exc`` is a translation integrity violation."""
    if isinstance(exc, IntegrityViolationError):
        return True
    return type(exc).__name__ == "IntegrityViolationError"


def _is_retryable_single_error(exc: BaseException) -> bool:
    """Return True for errors that should be retried within ``max_transient_retries``."""
    if isinstance(exc, (EmptyOutputError, TransientAPIError)):
        return True
    return type(exc).__name__ in ("EmptyOutputError", "TransientAPIError")


def _expected_items(units: list[Any]) -> dict[str, Unit]:
    return {str(i): u for i, u in enumerate(units)}


def _coerce_single_payload(result: Any) -> dict[str, Any] | None:
    if result is None:
        return None
    if isinstance(result, dict):
        if isinstance(result.get("text"), str) and result["text"]:
            return dict(result)
        tr = result.get("translation")
        if isinstance(tr, str) and tr:
            out: dict[str, Any] = {"translation": tr}
            terms = result.get("terms_used")
            if isinstance(terms, list):
                out["terms_used"] = terms
            return out
        return None
    tr = getattr(result, "translation", None)
    if isinstance(tr, str) and tr:
        out = {"translation": tr}
        terms = getattr(result, "terms_used", None)
        if isinstance(terms, list):
            out["terms_used"] = terms
        return out
    if isinstance(result, str) and result:
        return {"translation": result}
    return None


# ---------------------------------------------------------------------------
# Dynamic batch execution
# ---------------------------------------------------------------------------

def execute_dynamic_batch(
    units: list[Any],
    *,
    complete_fn: Callable[..., Any],
    single_fetch_fn: Callable[[Any], Any],
    on_commit_unit: Callable[[Any, dict[str, Any]], None],
    book_title: str,
    settings: TranslationSettings,
    recent: list[dict[str, str]],
    glossary: list[dict[str, Any]],
    rules_list: list[str],
    target_lang: str,
    outline_data: dict[str, Any] | None = None,
    model_max_tokens: int = 0,
    controller: DynamicBatchController | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_transient_retries: int = 2,
    local_bisect: bool = False,
    redo_fn: Callable[[Any, str], bool] | None = None,
) -> dict[str, Any]:
    """Execute one batch with capacity/transient classification and bisection.

    ``redo_fn(unit, text)`` may turn down one unit's text; that unit alone is
    then requested again through ``single_fetch_fn``.
    """
    payloads: list[tuple[Any, dict[str, Any]]] = []
    shared_results: list[Any] = []
    errors: list[str] = []
    committed_ids: set[str] = set()
    requeued_ids: set[str] = set()
    fallbacks = 0

    def _commit(unit: Any, payload: dict[str, Any]) -> None:
        on_commit_unit(unit, payload)
        uid = getattr(unit, "unit_id", None)
        if uid is not None:
            committed_ids.add(str(uid))
        payloads.append((unit, payload))

    def _single_fallback(unit: Any) -> None:
        for attempt in range(max_transient_retries + 1):
            try:
                result = single_fetch_fn(unit)
            except BaseException as exc:
                if _is_cancel_or_quota(exc):
                    raise
                # Content policy: ZERO retries in batch_runner. single_fetch_fn
                # already handles bare-context retry + fallback_models.
                if _is_policy_error(exc):
                    errors.append(f"single_failed:ContentPolicyError:{exc}")
                    return
                # Integrity violation: ZERO retries in batch_runner.
                if _is_integrity_error(exc):
                    reason = getattr(exc, "reason", "") or ""
                    errors.append(f"single_failed:IntegrityViolationError:{reason}")
                    return
                # EmptyOutputError / TransientAPIError: retry normally.
                if _is_retryable_single_error(exc) and attempt < max_transient_retries:
                    sleep_fn(min(4.0, 0.5 * (2 ** attempt)))
                    continue
                if not is_capacity_exception(exc) and attempt < max_transient_retries:
                    sleep_fn(min(4.0, 0.5 * (2 ** attempt)))
                    continue
                errors.append(f"single_failed:{type(exc).__name__}")
                return
            payload = _coerce_single_payload(result)
            if payload is None:
                errors.append("single_invalid_payload")
                return
            _commit(unit, payload)
            return

    def _run(sub_units: list[Any]) -> None:
        nonlocal fallbacks
        if not sub_units:
            return
        expected = _expected_items(sub_units)

        # Single-unit path uses single_fetch_fn directly.
        if len(sub_units) == 1:
            _single_fallback(sub_units[0])
            return

        try:
            user, _key_map = batching.build_json_batch_prompt(
                sub_units,
                settings,
                book_title=book_title,
                recent=[r.get("text", "") if isinstance(r, dict) else str(r) for r in recent],
                glossary=glossary,
                rules_list=rules_list,
                lang=target_lang,
                outline_data=outline_data,
            )
        except Exception as exc:
            errors.append(f"prompt_error:{exc}")
            _bisect(sub_units, "prompt_error")
            return

        max_tokens = batching.batch_output_max_tokens(sub_units, target_lang, model_max_tokens)

        def _attempt(prompt: str) -> tuple[dict[str, str] | None, str, bool, bool]:
            """Return (mapping, reason, is_capacity, is_policy)."""
            try:
                res = complete_fn(prompt, purpose="translate", max_tokens=max_tokens)
            except BaseException as exc:
                if _is_cancel_or_quota(exc):
                    raise
                if _is_policy_error(exc):
                    return (None, f"policy:{type(exc).__name__}", False, True)
                if is_capacity_exception(exc):
                    return (None, f"capacity:{type(exc).__name__}", True, False)
                if is_timeout_exception(exc):
                    return (None, f"timeout:{type(exc).__name__}", False, False)
                return (None, f"llm_error:{type(exc).__name__}", False, False)
            raw = getattr(res, "raw", None)
            payload = getattr(res, "payload", None)
            finish_reason = getattr(res, "finish_reason", "") or ""
            if raw is None and payload is None and isinstance(res, dict):
                raw = res.get("raw")
                payload = res.get("payload")
                finish_reason = res.get("finish_reason", finish_reason) or ""
            mapping, reason = batching.parse_json_batch_response(
                raw, payload, expected, finish_reason=finish_reason,
            )
            if mapping is None:
                return (None, reason, True, False)
            return (mapping, "", False, False)

        mapping: dict[str, str] | None = None
        reason = ""
        is_capacity = False
        is_policy = False
        transient_attempts = 0
        consecutive_timeouts = 0
        while True:
            mapping, reason, is_capacity, is_policy = _attempt(user)
            if mapping is not None:
                break
            # Content policy: ZERO batch retries on same model. Immediately
            # bisect/split so unaffected units succeed and only the triggering
            # unit goes through single-unit fallback.
            if is_policy:
                break
            if is_capacity:
                break
            # Transient (timeout or non-capacity network/429/5xx error).
            if reason.startswith("timeout:"):
                consecutive_timeouts += 1
                if consecutive_timeouts >= 2:
                    is_capacity = True
                    reason = "consecutive_timeout"
                    break
            else:
                consecutive_timeouts = 0
            transient_attempts += 1
            if transient_attempts > max_transient_retries:
                break
            sleep_fn(min(8.0, 0.5 * (2 ** (transient_attempts - 1))))

        if mapping is not None:
            redo: list[Any] = []
            for idx, unit in enumerate(sub_units):
                if redo_fn is not None and redo_fn(unit, mapping[str(idx)]):
                    redo.append(unit)
                    continue
                _commit(unit, {"translation": mapping[str(idx)]})
            if controller is not None:
                controller.record_success()
            for unit in redo:
                _single_fallback(unit)
            return

        # Content policy failure: split immediately with ZERO batch retries.
        if is_policy:
            errors.append(f"batch_failed:{reason}:n={len(sub_units)}")
            fallbacks += 1
            if local_bisect:
                mid = len(sub_units) // 2
                _run(sub_units[:mid])
                _run(sub_units[mid:])
            else:
                mid = len(sub_units) // 2
                for ru in sub_units[mid:]:
                    uid = getattr(ru, "unit_id", None)
                    if uid is not None:
                        requeued_ids.add(str(uid))
                _run(sub_units[:mid])
            return

        # Non-capacity failure (429/5xx/network exhausted): NEVER shrink or bisect.
        if not is_capacity:
            errors.append(f"transient_failed:{reason}:n={len(sub_units)}")
            return

        # Capacity failure path: strictly never resend the exact same batch.
        errors.append(f"batch_failed:{reason}:n={len(sub_units)}")
        fallbacks += 1
        if controller is not None:
            left = controller.record_capacity_failure(
                sub_units, push_right=not local_bisect,
            )
            if left is not None:
                if local_bisect:
                    mid = len(sub_units) // 2
                    _run(sub_units[:mid])
                    _run(sub_units[mid:])
                else:
                    mid = len(sub_units) // 2
                    for ru in sub_units[mid:]:
                        uid = getattr(ru, "unit_id", None)
                        if uid is not None:
                            requeued_ids.add(str(uid))
                    _run(left)
                return
            if len(sub_units) == 1:
                _single_fallback(sub_units[0])
                return
        _bisect(sub_units, reason)

    def _bisect(sub_units: list[Any], reason: str) -> None:
        nonlocal fallbacks
        fallbacks += 1
        if len(sub_units) == 1:
            _single_fallback(sub_units[0])
            return
        mid = len(sub_units) // 2
        for half in (sub_units[:mid], sub_units[mid:]):
            if len(half) == 1:
                _single_fallback(half[0])
            else:
                _run(half)

    _run(list(units))

    return {
        "payloads": payloads,
        "shared_results": shared_results,
        "fallbacks": fallbacks,
        "errors": errors,
        "committed_ids": committed_ids,
        "requeued_ids": requeued_ids,
    }


def execute_json_batch(
    units: list[Any],
    *,
    complete_fn: Callable[..., Any],
    single_fetch_fn: Callable[[Any], Any],
    on_commit_unit: Callable[[Any, dict[str, Any]], None],
    book_title: str,
    settings: TranslationSettings,
    recent: list[dict[str, str]],
    glossary: list[dict[str, Any]],
    rules_list: list[str],
    target_lang: str,
    outline_data: dict[str, Any] | None = None,
    model_max_tokens: int = 0,
) -> dict[str, Any]:
    """Backward-compatible wrapper driving a local ``DynamicBatchController``."""
    controller = DynamicBatchController([])
    return execute_dynamic_batch(
        list(units),
        complete_fn=complete_fn,
        single_fetch_fn=single_fetch_fn,
        on_commit_unit=on_commit_unit,
        book_title=book_title,
        settings=settings,
        recent=recent,
        glossary=glossary,
        rules_list=rules_list,
        target_lang=target_lang,
        outline_data=outline_data,
        model_max_tokens=model_max_tokens,
        controller=controller,
        local_bisect=True,
    )
