"""Stage-1 orchestration: trial, whole-book translation, feedback, export, re-import."""
from __future__ import annotations

import copy
import hashlib
import inspect
import json
import logging
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import (batch_runner, batching, chinese, config, connections, context, epub_io, facts, footnotes, foreign, formats,
               glossary, languages, images as image_mod, names, outline, parallel, qa,
               routing,
               termref, references, rules, script_convert, skill_recall, speed, store, templates,
               termbook, usage)
try:
    from .core_terms import CORE_TERMS
    from . import core_terms
except ImportError:  # packaged mobile builds must still boot if the dict is absent
    CORE_TERMS = {}
    core_terms = None
from .llm import (Adapter, LLMCancelled, LLMError, LLMQuotaError, cost_of, get_adapter)
from .integrity import (
    ContentPolicyError,
    LengthTruncatedError,
    TransientAPIError,
    EmptyOutputError,
    IntegrityViolationError,
    strip_thinking,
    validate_translation_integrity,
)
from .manuscript import Manuscript
from .schemas import DEFAULT_CONCURRENCY, FeedbackRequest, TranslationSettings

Progress = Callable[[dict[str, Any]], None]
Cancel = Callable[[], bool]
Notice = Callable[[dict[str, Any]], None]

PLACEHOLDER_RE = re.compile(r"⟦(\d+)⟧")
# Ordinal / superscript fragments ("1<sup>er</sup>", "2nd", "3º") are locked slots
# that must never be re-inserted into a natural target-language rendering.
_ORDINAL_LOCKED_RE = re.compile(r"^(?:er|ère|re|e|es|st|nd|rd|th|º|ª)$", re.IGNORECASE)
_LOG = logging.getLogger(__name__)


def _recover_markers_strict(unit: Any, text: str) -> tuple[str, bool]:
    """Salvage a valid translation when the model omits or drops optional slot markers.

    Handles:
    1. Single unlocked slot + locked tails when text sits outside ``⟦n⟧``.
    2. Single-slot unit whose leading ``⟦0⟧`` was omitted.
    3. Multi-slot ascending marker subsequences (e.g. model omitted ``⟦0⟧`` at
       index 0 or merged optional unlocked emphasis spans) while preserving
       every locked slot verbatim and ensuring no prose is stranded in a locked slot.
    """
    if rules.validate_markers(unit, text):
        return text, False
    matches = list(PLACEHOLDER_RE.finditer(text or ""))
    unlocked = [s for s in unit.slots if not s.locked]
    if not unlocked:
        return text, False
    if not matches:
        if len(unit.slots) == 1 and not unit.slots[0].locked and (text or "").strip():
            return f"⟦{unit.slots[0].index}⟧{text.strip()}", True
        return text, False
    indices = [int(m.group(1)) for m in matches]
    expected = [s.index for s in unit.slots]
    expected_set = set(expected)
    if len(indices) != len(set(indices)) or not set(indices).issubset(expected_set):
        return text, False

    segments: dict[int, str] = {}
    leading = text[:matches[0].start()]
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        segments[int(m.group(1))] = text[m.end():end]

    # Single-unlocked-slot fast path (handles out-of-order marker tails like URLs).
    if len(unlocked) == 1 and set(indices) == expected_set:
        loose = [leading.strip()] if leading.strip() else []
        prose = segments.get(unlocked[0].index, "").strip() or (loose[0] if loose else "")
        if not prose or len(prose) > 4000:
            return text, False
        rebuilt = "".join(
            f"⟦{s.index}⟧" + (prose if s.index == unlocked[0].index else s.original)
            for s in unit.slots)
        if rules.validate_markers(unit, rebuilt):
            return rebuilt, True
        return text, False

    # Multi-slot rescue: require locked slots to remain strictly in source order
    # while allowing unlocked emphasis slots to be normalized cleanly.
    locked_seen = [idx for idx in indices if idx in {s.index for s in unit.slots if s.locked}]
    if locked_seen != sorted(locked_seen):
        return text, False
    if indices != sorted(indices):
        # If no locked slot is crossed out of order, place any unlocked slot text
        # into ascending slot order; if all slots are unlocked, fold smoothly.
        slot_by_idx_tmp = {s.index: s for s in unit.slots}
        ordered_segments: dict[int, str] = {}
        cur_locked_pos = -1
        for m_idx in indices:
            if slot_by_idx_tmp[m_idx].locked:
                ordered_segments[m_idx] = segments[m_idx]
                cur_locked_pos = m_idx
            else:
                # Attach to same index if after previous locked anchor, else merge
                # into nearest missing unlocked slot in ascending order.
                if m_idx > cur_locked_pos:
                    ordered_segments[m_idx] = ordered_segments.get(m_idx, "") + segments[m_idx]
                else:
                    nxt = next((s.index for s in unit.slots
                                if not s.locked and s.index > cur_locked_pos and s.index not in ordered_segments), None)
                    if nxt is not None:
                        ordered_segments[nxt] = ordered_segments.get(nxt, "") + segments[m_idx]
                    else:
                        return text, False
        segments = ordered_segments
        indices = sorted(segments.keys())

    slot_by_idx = {s.index: s for s in unit.slots}
    # Guard locked slots against containing unplaced Chinese prose.
    for pos_in_unit, s in enumerate(unit.slots):
        if not s.locked or s.index not in segments:
            continue
        seg_val = segments[s.index]
        orig_stripped = s.original.strip()
        # Strip exact locked content first to inspect anything leftover inside locked marker.
        leftover = seg_val.replace(orig_stripped, "", 1) if orig_stripped else seg_val
        if re.search(r"[\u4e00-\u9fff]", leftover):
            # Only salvage if we can move leftover into an immediately following missing unlocked slot.
            next_present = next((idx for idx in indices if idx > s.index), None)
            target_u = next(
                (cand.index for cand in unit.slots[pos_in_unit + 1:]
                 if not cand.locked and cand.index not in segments
                 and (next_present is None or cand.index < next_present)),
                None,
            )
            if target_u is None:
                return text, False
            idx_orig = seg_val.find(orig_stripped) if orig_stripped else -1
            if idx_orig < 0:
                return text, False
            trailing = seg_val[idx_orig + len(orig_stripped):]
            if seg_val[:idx_orig].strip():
                return text, False
            segments[target_u] = trailing

    if leading.strip():
        first_idx = indices[0]
        target_lead = next(
            (s.index for s in unit.slots if s.index < first_idx and not s.locked),
            None,
        )
        if target_lead is not None:
            segments[target_lead] = leading + segments.get(target_lead, "")
        elif not slot_by_idx[first_idx].locked:
            segments[first_idx] = leading + segments.get(first_idx, "")
        else:
            return text, False

    if not any(segments.get(s.index, "").strip() for s in unlocked):
        return text, False

    rebuilt = "".join(
        f"⟦{s.index}⟧" + (s.original if s.locked else segments.get(s.index, ""))
        for s in unit.slots)
    if rules.validate_markers(unit, rebuilt):
        return rebuilt, True


def _downgrade_markers(unit: Any, text: str) -> tuple[str, bool]:
    """Last-resort degradation: keep a complete natural translation even when
    the model dropped every ⟦n⟧ marker (e.g. French "1<sup>er</sup> avril 1809"
    or italic "a posteriori"). Prose goes into the first unlocked slot, ordinal /
    superscript locked residue is dropped, and important locked slots such as a
    footnote "[12]" or a URL are kept verbatim."""
    if rules.validate_markers(unit, text):
        return text, False
    # Footnote-aware first step: if the model kept the inline footnote labels as
    # plain text, split the paragraph at those anchors and map each chunk back
    # onto its exact slot. Zero model cost, no end-piled markers.
    aligned, ok = footnotes.align_text_by_footnote_anchors(unit, text)
    if ok:
        return aligned, True
    # A paragraph whose footnote slots sit mid-prose must never be collapsed
    # into slot 0: that is exactly what piles every label at the paragraph end.
    # Returning the raw text lets the caller's marker-retry prompt make the
    # model restore ⟦n⟧ instead. Non-footnote cases (French "1er", italics)
    # keep the original degradation below.
    if footnotes.has_mid_prose_footnotes(unit):
        return text, False
    unlocked = [s for s in unit.slots if not s.locked]
    # Keep the prose in the first unlocked slot, drop ordinal/superscript locked
    # residue (never inject a stray "er" into "1809年4月1日"), and keep genuinely
    # important locked slots such as footnote "[12]" or URLs verbatim.
    cleaned = PLACEHOLDER_RE.sub("", text or "").strip()
    if cleaned and unlocked:
        rebuilt = "".join(
            f"⟦{s.index}⟧" + (
                cleaned if s.index == unlocked[0].index else
                ("" if (not s.original.strip()
                        or _ORDINAL_LOCKED_RE.fullmatch(s.original.strip()))
                 else s.original) if s.locked else "")
            for s in unit.slots)
        if rules.validate_markers(unit, rebuilt):
            return rebuilt, True
    return text, False


def _recover_markers(unit: Any, text: str) -> tuple[str, bool]:
    """Strict marker recovery first, then a safe degradation fallback."""
    out, recovered = _recover_markers_strict(unit, text)
    if recovered or rules.validate_markers(unit, out):
        return out, recovered
    return _downgrade_markers(unit, text)

# Never hold unflushed translations longer than this many seconds, even when
# the unit-count checkpoint has not been reached yet.
CHECKPOINT_SEC = 15.0
# Book-level preparation (name candidates, recurring foreign spans) scans the
# whole manuscript before the first request. On a phone that can be minutes for
# a 10k-unit book, and the UI looks frozen with "0 model requests". Bound the
# scan; names/terms beyond it are still handled by the glossary and per-unit
# prompts, they just don't get a pre-computed hint.
PREP_SCAN_LIMIT = 2500
# A single unit that trips a format/policy guard is NOT an outage: it must never
# count towards the consecutive-request-failure circuit breaker.
_NON_OUTAGE_ERROR_MARKERS = (
    "markers were not preserved",
    "did not preserve markers",
    "contentpolicyerror",
    "integrityviolationerror",
    "策略隔离",
    "内容审查",
    "soft refusal",
    "content policy",
)


def _is_non_outage_unit_error(err_msg: str) -> bool:
    """True when the failure is a per-unit format/policy issue, not an outage."""
    low = str(err_msg or "").lower()
    return any(m in low for m in _NON_OUTAGE_ERROR_MARKERS)


MAX_CONSECUTIVE_FAILURES = 5


def human_seconds(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "—"
    total = int(round(seconds))
    if total < 60:
        return f"约 {total} 秒"
    if total < 3600:
        return f"约 {total // 60} 分 {total % 60} 秒"
    return f"约 {total // 3600} 小时 {(total % 3600) // 60} 分"



# Word boundaries that treat CJK/fullwidth characters as separators: Python's
# Unicode ``\w`` matches 汉字, so ``(?<!\w)Marx`` fails on "读了Marx的书".
_NONCJK_WORD = r"[^\W\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]"
TERM_LB = r"(?<!" + _NONCJK_WORD + r")"
TERM_LA = r"(?!" + _NONCJK_WORD + r")"
_PAREN_SEG_RE = re.compile(r"[（(][^（）()]*[)）]")


def _sub_outside_parens(pattern: "re.Pattern[str]", repl: str, text: str) -> tuple[str, int]:
    """``pattern.subn`` that leaves parenthetical annotations （原词） intact."""
    out: list[str] = []
    total = 0
    pos = 0
    for m in _PAREN_SEG_RE.finditer(text):
        part, n = pattern.subn(lambda _m: repl, text[pos:m.start()])
        out.append(part); out.append(m.group(0)); total += n; pos = m.end()
    part, n = pattern.subn(lambda _m: repl, text[pos:])
    out.append(part); total += n
    return "".join(out), total


class _AccountingAdapter:
    """Forward outline calls through the pipeline's usage/speed accounting."""

    def __init__(self, inner: Any, pipe: Any):
        self.inner = inner
        self.pipe = pipe
        self.name = getattr(inner, "name", "openai-compatible")
        self.model = getattr(inner, "model", "")

    def complete(self, *args: Any, **kwargs: Any) -> Any:
        result = self.inner.complete(*args, **kwargs)
        try:
            self.pipe._account(result)
        except Exception:
            pass
        return result

    def complete_vision(self, *args: Any, **kwargs: Any) -> Any:
        result = self.inner.complete_vision(*args, **kwargs)
        try:
            self.pipe._account(result)
        except Exception:
            pass
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class Pipeline:
    def __init__(self, book_id: str):
        self.ms: Manuscript = store.load_manuscript(book_id)
        self.settings: TranslationSettings = store.load_settings(book_id)
        # The manuscript carries the language so glossary / QA / termbook stay
        # consistent even when they are called outside a Pipeline.
        self.ms.source_language = languages.normalize_code(self.settings.source_language)
        self.adapter: Adapter = self._strong_adapter() or get_adapter(
            self.settings.model, self.settings.vision_model,
            source_language=self.ms.source_language)
        # Stage 2: the generated concordance joins the manual glossary. It is
        # refreshed after ensure_termbook() so the very next unit sees it.
        # Reusable template + uploaded reference translations. Both are
        # prompt-only: they never reach the manuscript or an exported file.
        state = templates.active_for_book(book_id)
        self.template_state = state
        # The book's temporary template (workbench editor) is layered over the
        # bound global template; ``effective`` is what the model receives.
        self.template = state.get("effective") or state.get("template")
        # Cross-template skill recall: learned skills from OTHER templates are
        # indexed once per run and matched against each unit's source text.
        self._skill_index = None
        if getattr(self.settings, "cross_template_recall", True):
            try:
                exclude_ids: set[str] = set()
                if isinstance(self.template, dict) and self.template.get("id"):
                    tid = str(self.template["id"])
                    exclude_ids.add(tid)
                    for _node in (templates.chain(tid) or []):
                        if isinstance(_node, dict) and _node.get("id"):
                            exclude_ids.add(str(_node["id"]))
                self._skill_index = skill_recall.build_skill_index(
                    templates.public().get("templates") or [],
                    exclude_ids=exclude_ids,
                    target_lang=getattr(self.settings, "target_language", "zh-Hans"))
            except Exception:
                self._skill_index = None
        template_terms = (templates.glossary_entries(self.template["fields"])
                          if self.template else [])
        # Priority: book/manual glossary -> confirmed termbook -> template
        # glossary -> automatic termbook suggestions.
        self.items = termbook.entries(self.settings, self.ms, book_id,
                                      template_entries=template_terms)
        self.style_ctx = references.style_context(state["reference_ids"])
        # Few-shot samples are expensive: the short method profile always goes
        # into the system prompt, while full samples are shown for the first
        # few units (and any outline-marked key sentence) of this run.
        self._style_sample_budget = 3
        self.notices: list[dict[str, Any]] = []
        self.speed = speed.Recorder()
        self.name_hints: dict[str, str] = {}
        self.name_stats: dict[str, Any] = {}
        self._dirty = False
        self._pending_writes = 0
        self._last_save = time.monotonic()
        # ---- first-tier speed work ----
        # The system prompt (including the whole locked-term list) is identical
        # for every unit of a run; building the string thousands of times was
        # pure local overhead, and its verbose glossary was pure token overhead.
        self._system_text_cache: str | None = None
        self._system_hits = 0
        self._outline_data: dict[str, Any] | None = None
        self._outline_loads_saved = 0
        self._preparation: dict[str, Any] = {}
        self._concurrency_configured = self._clamp_concurrency(
            getattr(self.settings, "concurrency", DEFAULT_CONCURRENCY))
        self._concurrency_effective = self._concurrency_configured
        self._concurrency_drops = 0
        self._concurrency_recoveries = 0
        self._packed_units = 0
        self._pack_saved = 0
        self._pack_fallbacks = 0
        self._commit_lock = threading.RLock()
        self._unit_cache: batch_runner.BookUnitCache | None = None
        self._preprocess_stats: dict[str, Any] = {}
        # Runtime speed profile: changing this never rewrites the book settings.
        self._speed_level = "precise"
        self._speed_generation = 0
        self._base_context_mode = str(getattr(self.settings, "context_mode", "steady") or "steady")
        self._base_recall = str(getattr(self.settings, "recall_sensitivity", "medium") or "medium")
        self.foreign_annotated: set[str] = set()
        self.frequent_foreign: list[dict[str, Any]] = []
        self.frequent_foreign_annotated: set[str] = set()
        self._context_mode_override = ""
        # Human-confirmed translation-memory pairs: unit_id -> published Chinese
        # wording of that exact paragraph. Prompt-only, never exported.
        self.parallel_pairs = parallel.index(book_id)
        # Session-level dynamic soft term memory: un-locked terms emitted in
        # ``terms_used`` by earlier units are propagated to later units so
        # secondary terms stay consistent across chapters.
        self._known_glossary_sources: set[str] = {
            str(getattr(e, "source", "")).strip().lower()
            for e in self.items if getattr(e, "source", "")
        }
        self._session_term_counts: dict[str, dict[str, int]] = {}
        self._session_soft_terms: dict[str, tuple[str, str]] = {}
        # Anti-censorship bookkeeping (Contract v1).
        self._policy_blocked: list[dict[str, Any]] = []
        self._fallback_model_hits: int = 0
        self._fallback_adapters: dict[str, Any] = {}
        # Tiered routing (strong/light model). ``_route`` is thread-local so
        # each worker picks its own adapter without touching shared state.
        self._route = threading.local()
        self._tiers: dict[str, str] = {}
        self._light_model: str = ""
        self._tier_stats: dict[str, int] = {}
        self._tier_escalations: int = 0
        # Paragraphs a batch returned in the source language: asked again once.
        self._copy_retries: int = 0
        self._copy_fixed: int = 0
        self._copy_pending: set[str] = set()
        self._light_adapter: Any = None

    def _fallback_models(self) -> list[str]:
        """Ordered, deduplicated fallback model names (excluding the active one)."""
        active = str(getattr(self.adapter, "model", "") or "").strip()
        seen: set[str] = set()
        out: list[str] = []
        candidates: list[str] = []
        try:
            candidates.extend(list(getattr(self.settings, "fallback_models", []) or []))
        except Exception:
            pass
        try:
            candidates.extend(list(connections.fallback_models() or []))
        except Exception:
            pass
        for raw in candidates:
            name = str(raw or "").strip()
            if not name or name == active or name in seen:
                continue
            seen.add(name)
            out.append(name)
        return out

    def _log(self, msg: str) -> None:
        # Called by skill recall and routing; it was referenced but never
        # defined, so a recall hit raised AttributeError and failed the unit.
        _LOG.info("[%s] %s", self.ms.book_id, msg)

    def _routing_report(self) -> dict[str, Any]:
        if not self._tiers:
            return {"enabled": False}
        return {"enabled": True, **self._tier_stats,
                "escalations": self._tier_escalations}

    def _strong_adapter(self) -> Any:
        """With tiered routing on and a strong model picked (possibly on another
        provider), that model becomes this pipeline's main adapter, so outline,
        terms and every non-routed call use it too."""
        try:
            cfg = connections.tiered()
            ref = cfg.get("strong") or {}
            if not cfg.get("enabled") or not ref.get("model"):
                return None
            return get_adapter(ref["model"], self.settings.vision_model,
                               conn=connections.profile_effective(ref["provider_id"]),
                               source_language=self.ms.source_language)
        except Exception as exc:
            _LOG.warning("strong model unavailable, using main model: %s", exc)
            return None

    def _ref_adapter(self, ref: dict[str, str]) -> Any:
        """Adapter for a ``{provider_id, model}`` reference (cached per run)."""
        pid = ref.get("provider_id") or connections.MAIN_PROVIDER_ID
        if pid == connections.MAIN_PROVIDER_ID:
            return self._get_fallback_adapter(ref["model"])
        key = f"{pid}::{ref['model']}"
        cached = self._fallback_adapters.get(key)
        if cached is None:
            cached = get_adapter(ref["model"], conn=connections.profile_effective(pid),
                                 source_language=self.settings.source_language)
            notice = getattr(self.adapter, "notice", None)
            if notice is not None:
                cached.notice = notice
            cached.cancel = getattr(self.adapter, "cancel", None)
            self._fallback_adapters[key] = cached
        return cached

    def _setup_routing(self, targets: list[Any]) -> None:
        """Decide strong/light per unit for this run (0 tokens)."""
        self._tiers, self._tier_stats, self._light_model = {}, {}, ""
        self._light_adapter = None
        try:
            cfg = connections.tiered()
        except Exception:
            return
        ref = cfg.get("light") or {}
        light = str(ref.get("model") or "").strip()
        active = str(getattr(self.adapter, "model", "") or "").strip()
        if not cfg.get("enabled") or not light or not targets:
            return
        if light == active and ref.get("provider_id") == (cfg.get("strong") or {}).get("provider_id"):
            return
        try:
            self._light_adapter = self._ref_adapter(ref)
        except Exception as exc:
            _LOG.warning("light model unavailable, routing off: %s", exc)
            return
        self._light_model = light
        self._tiers, self._tier_stats = routing.plan(
            list(targets), outline_data=self._outline(), glossary=self.items,
            title_unit_id=str(getattr(self.ms, "title_unit_id", "") or ""))
        self._tier_stats["strong_model"] = active  # type: ignore[assignment]
        self._tier_stats["light_model"] = light  # type: ignore[assignment]
        self._log(f"tiered routing: {self._tier_stats}")

    def _get_fallback_adapter(self, model_name: str) -> Any:
        """Return (and cache) an adapter bound to ``model_name``."""
        cached = self._fallback_adapters.get(model_name)
        if cached is not None:
            return cached
        adapter: Any = None
        clone = getattr(self.adapter, "clone_with_model", None)
        if callable(clone):
            try:
                adapter = clone(model_name)
            except Exception:
                adapter = None
        if adapter is None:
            adapter = get_adapter(
                model=model_name,
                source_language=self.settings.source_language)
        self._fallback_adapters[model_name] = adapter
        return adapter

    def _record_policy_blocked(self, unit_id: str, exc: Exception,
                               tried_fallbacks: list[str]) -> None:
        """Record an isolated policy/integrity block for reporting."""
        entry = {
            "unit_id": str(unit_id),
            "model": str(getattr(exc, "model", "") or getattr(self.adapter, "model", "") or ""),
            "http_status": int(getattr(exc, "http_status", 0) or 0),
            "finish_reason": str(getattr(exc, "finish_reason", "") or ""),
            "native_finish_reason": str(getattr(exc, "native_finish_reason", "") or ""),
            "reason": str(getattr(exc, "reason", "") or type(exc).__name__),
            "tried_fallbacks": list(tried_fallbacks),
            "ts": datetime.now().isoformat(timespec="seconds"),
        }
        self._policy_blocked.append(entry)
        try:
            path = store.project_dir(self.book_id) / "policy_blocked.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass

    @property
    def book_id(self) -> str:
        return str(getattr(self.ms, "book_id", "") or "")

    def _validate_payload_text(self, unit: Any, payload: dict[str, Any]) -> dict[str, Any]:
        """Strip thinking tags and validate integrity BEFORE caching/committing."""
        translation = payload.get("translation")
        if not isinstance(translation, str):
            return payload
        cleaned, _warnings = validate_translation_integrity(
            unit.source_plain(),
            translation,
            source_lang=self.settings.source_language,
            target_lang=self.settings.target_language,
        )
        payload["translation"] = cleaned
        return payload

    @staticmethod
    def _clamp_concurrency(value: Any) -> int:
        return max(1, min(8, int(value or DEFAULT_CONCURRENCY)))

    def _script_convert_plan(self) -> script_convert.ScriptConvertPlan:
        """Contract v1 §1.5: resolve the Chinese script-conversion plan once."""
        cached = getattr(self, "_script_plan_cache", None)
        if cached is not None:
            return cached
        source = str(getattr(self.settings, "source_language", "") or "")
        if source.strip().lower() in ("", "auto"):
            source = str(getattr(self.ms, "source_language", "") or "en")
        try:
            plan = script_convert.resolve_plan(
                source,
                str(getattr(self.settings, "target_language", "zh-Hans") or "zh-Hans"),
                script_convert_mode=str(getattr(self.settings, "script_convert_mode", "auto") or "auto"),
                preserve_source_terms=getattr(self.settings, "preserve_source_terms", None),
            )
        except Exception:
            plan = script_convert.resolve_plan("en", "zh-Hans")
        self._script_plan_cache = plan
        return plan

    SPEED_LEVELS = {
        "precise": "精确",
        "balanced": "均衡",
        "turbo": "极速",
    }

    def _target_concurrency(self) -> int:
        if self._speed_level == "turbo":
            return 8
        if self._speed_level == "balanced":
            return self._clamp_concurrency(max(6, self._concurrency_configured))
        return self._concurrency_configured

    def _correction_limit(self) -> int:
        if self._speed_level == "turbo":
            return 0
        if self._speed_level == "balanced":
            return 1
        return 2

    def speed_state(self) -> dict[str, Any]:
        return {
            "level": self._speed_level,
            "label": self.SPEED_LEVELS.get(self._speed_level, self._speed_level),
            "concurrency": self._target_concurrency(),
            "correction_passes": self._correction_limit(),
            "context_mode": str(getattr(self.settings, "context_mode", "")),
        }

    def set_speed_level(self, level: str) -> dict[str, Any]:
        """Change quality/speed trade-off while a run is in progress."""
        level = str(level or "").strip().lower()
        if level not in self.SPEED_LEVELS:
            raise ValueError("未知速度档位")
        self._speed_level = level
        self._speed_generation += 1
        if level == "precise":
            self.settings.context_mode = self._base_context_mode
            self.settings.recall_sensitivity = self._base_recall
        else:
            self.settings.context_mode = "fast"
            if level == "turbo":
                self.settings.recall_sensitivity = "low"
            else:
                self.settings.recall_sensitivity = self._base_recall
        return self.speed_state()

    def _system_text(self) -> str:
        """One cached system prompt per run, with a compact glossary."""
        if self._system_text_cache is None:
            plan = self._script_convert_plan()
            if plan.active and plan.engine == "llm":
                self._system_text_cache = script_convert.build_system_prompt(
                    plan,
                    custom_instructions=str(getattr(self.settings, "custom_instructions", "") or ""),
                    ui_language=str(getattr(self.settings, "ui_language", "zh-Hans") or "zh-Hans"))
                return self._system_text_cache
            self._system_text_cache = rules.system_prompt(
                self.settings, glossary.compact_for_prompt(self.items),
                templates.prompt_text(self.template),
                references.method_text(self.style_ctx),
                name_guard=names.system_block(),
                emotion_tone=getattr(self.settings, "emotion_tone", True),
                foreign_language_policy=getattr(
                    self.settings, "foreign_language_policy", "keep_annotate"))
        else:
            self._system_hits += 1
        return self._system_text_cache

    def _outline(self) -> dict[str, Any]:
        """One in-memory outline per run instead of one disk read per unit."""
        if self._outline_data is None:
            self._outline_data = outline.load(self.ms.book_id) or {}
        else:
            self._outline_loads_saved += 1
        return self._outline_data

    def _rate_limit_events(self) -> int:
        fn = getattr(self.adapter, "rate_limit_count", None)
        if callable(fn):
            try:
                return int(fn() or 0)
            except Exception:
                return 0
        return int(getattr(self.adapter, "rate_limit_events", 0) or 0)

    def _save(self, force: bool = False, unit: Any = None) -> None:
        """Coalesce manuscript writes into checkpoints with incremental WAL.

        A large book's manuscript.json is several MB; rewriting it after every
        single paragraph costs more than a short model call. We keep resume
        safety by appending a tiny WAL record per unit and flushing the full
        manuscript at task boundaries, on cancellation and at most every
        ``checkpoint_units`` units / ``CHECKPOINT_SEC`` seconds.
        """
        self._dirty = True
        self._pending_writes += 1
        limit = max(1, min(64, int(getattr(self.settings, "checkpoint_units", 8) or 8)))
        if (not force and self._pending_writes < limit
                and time.monotonic() - self._last_save < CHECKPOINT_SEC):
            if unit is not None:
                store.append_unit_wal(self.ms.book_id, unit)
            return
        self._flush()

    def _flush(self) -> None:
        if not self._dirty:
            return
        store.save_manuscript(self.ms)
        self._dirty = False
        self._pending_writes = 0
        self._last_save = time.monotonic()

    def _collect_notice(self, note: dict[str, Any]) -> None:
        note = {**note, "at": datetime.now().isoformat(timespec="seconds")}
        self.notices.append(note)
        self.notices = self.notices[-12:]

    def _account(self, result: Any) -> None:
        self.speed.add_request(result)
        u = self.ms.usage
        u["requests"] = u.get("requests", 0) + 1
        u["tokens_in"] = u.get("tokens_in", 0) + result.tokens_in
        u["tokens_out"] = u.get("tokens_out", 0) + result.tokens_out
        u["cached_tokens"] = u.get("cached_tokens", 0) + int(getattr(result, "cached_tokens", 0) or 0)
        u["cost_usd"] = round(cost_of(u["tokens_in"], u["tokens_out"]), 6)
        usage.record(
            int(getattr(result, "tokens_in", 0) or 0),
            int(getattr(result, "tokens_out", 0) or 0),
            model=str(getattr(result, "model", "") or getattr(self.adapter, "model", "") or ""),
            purpose=str(getattr(result, "purpose", "") or "translate"),
            book_id=str(getattr(self.ms, "book_id", "") or ""))

    def _budget_reached(self, done: int) -> bool:
        """Budget/unit caps are intentionally disabled for whole-book runs.

        A full translation stops only on manual cancellation or when the
        provider reports exhausted quota/credits.  Old projects may still have
        budget_usd/max_units in their settings; they are deliberately ignored.
        """
        return False

    def _allowed_latin(self, unit: Any) -> list[str]:
        out = list(unit.annotated_names or [])
        out += [getattr(i, "source", "") for i in self.items]
        out += [str(t.get("source", "")) for t in (unit.terms_used or []) if isinstance(t, dict)]
        return [x for x in out if x]

    def _complete(self, system: str, user: str, purpose: str,
                  max_tokens: int | None = None,
                  raw_response: bool = False) -> Any:
        """Call the model, recording failures in the speed report.

        Failed/timed-out calls used to leave no trace in the recorder, so a run
        where every request failed showed "0 requests" and blamed local CPU.
        """
        started = time.monotonic()
        try:
            extra: dict[str, Any] = {}
            adapter = getattr(self._route, "adapter", None) or self.adapter
            if max_tokens is not None or raw_response:
                target = getattr(getattr(adapter, "inner", adapter),
                                 "complete", adapter.complete)
                try:
                    params = inspect.signature(target).parameters.values()
                    names = {p.name for p in params}
                    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
                except (TypeError, ValueError):
                    names = set()
                    has_var_kw = False
                if max_tokens is not None and (has_var_kw or "max_tokens" in names):
                    extra["max_tokens"] = max_tokens
                if raw_response and (has_var_kw or "raw_response" in names):
                    extra["raw_response"] = True
            return adapter.complete(system, user, purpose, **extra)
        except LLMCancelled:
            raise
        except LLMError as exc:
            self.speed.add_failure(purpose, time.monotonic() - started, str(exc))
            raise

    def _translate_fetch(self, unit: Any, extra_instruction: str = "",
                         allow_samples: bool = True,
                         bare_context: bool = False) -> dict[str, Any]:
        """Network phase only: safe to run concurrently.

        Nothing here mutates shared book state. Name dedupe, usage accounting,
        status and speed records all happen in ``_commit_unit``, which the
        caller always invokes in source order.

        ``bare_context=True`` strips previous context, outline/chapter cards
        and recall references from the user message (anti history-poisoning).
        """
        t0 = time.monotonic()
        plan = self._script_convert_plan()
        if plan.active and plan.engine == "opencc":
            # 0-Token local pure-script conversion (never s2twp/tw2sp).
            converted = script_convert.convert_text_opencc(unit.source_marked(), plan)
            if not rules.validate_markers(unit, converted):
                converted, _rec = _recover_markers(unit, converted)
            if not rules.validate_markers(unit, converted):
                raise LLMError(f"unit {unit.unit_id}: OpenCC conversion broke markers")
            return {"caption": (unit.kind == "caption"
                                and self.settings.image_policy == "keep_images_and_captions"),
                    "local_script_convert": True, "text": converted,
                    "result": None, "results": [], "t0": t0,
                    "recall_hit": False, "samples_shown": False}
        # Explicit user choice: captions stay untouched, but still count as
        # processed so the QA report never reports a silent omission.
        if unit.kind == "caption" and self.settings.image_policy == "keep_images_and_captions":
            return {"caption": True, "text": unit.source_marked(), "t0": t0,
                    "results": [], "result": None, "recall_hit": False,
                    "samples_shown": False}
        if bare_context:
            bundle: dict[str, Any] = {}
        else:
            bundle = context.context_bundle(
                self.ms, unit, self.items, self.settings,
                mode=self._context_mode_override or None,
                outline_data=self._outline())
        if not bare_context and self._session_soft_terms:
            src_low = unit.source_plain().lower()
            soft_hits = [
                f"{raw_src} → {tgt}（前文已采用译法）"
                for k, (raw_src, tgt) in list(self._session_soft_terms.items())
                if k in src_low
            ][:10]
            if soft_hits:
                existing_hints = str(bundle.get("term_hints") or "").strip()
                joined_soft = "\n".join(soft_hits)
                bundle["term_hints"] = (existing_hints + "\n" + joined_soft).strip() if existing_hints else joined_soft
        if not bare_context:
            reference_pair = self.parallel_pairs.get(unit.unit_id)
            if reference_pair:
                # A human-confirmed pair from an existing Chinese translation of
                # this same book: the strongest possible wording evidence, and it
                # only ever appears for its own unit.
                bundle["parallel_reference"] = parallel.prompt_pair(reference_pair)
            foreign_policy = getattr(self.settings, "foreign_language_policy", "keep_annotate")
            foreign_term_hint = foreign.term_hint(unit.source_plain(), foreign_policy)
            if foreign_term_hint:
                bundle["foreign_terms"] = foreign_term_hint
            if foreign_policy == "keep_annotate":
                foreign_hint = foreign.prompt_hint(
                    unit.source_plain(), self.ms.source_language, policy=foreign_policy)
                if foreign_hint:
                    bundle["foreign_languages"] = foreign_hint
        system = self._system_text()
        show_samples = (not bare_context and allow_samples
                        and bool(self.style_ctx.get("samples"))
                        and (self._style_sample_budget > 0 or bool(bundle.get("key_unit"))))
        if self._skill_index:
            try:
                hit = skill_recall.recall_for_text(self._skill_index, unit.source_plain())
            except Exception:
                hit = None
            if hit:
                bundle["skill_hints"] = skill_recall.format_recall_block(hit)
                _names = [str(s.get("name") or s.get("id") or "") for s in (hit.get("skills") or [])]
                self._log(f"skill recall: {unit.unit_id} <- {', '.join(n for n in _names if n) or 'hit'}")
        if plan.active and plan.engine == "llm":
            prev_source = ""
            try:
                prev_source = str(getattr(unit, "prev_source", "") or "")
            except Exception:
                prev_source = ""
            user = script_convert.build_user_prompt(
                unit.source_marked(), plan,
                prev_source=prev_source, extra_instruction=extra_instruction)
        else:
            user = rules.user_prompt(unit, bundle, self.settings, self.ms.title,
                                     self.ms.annotated_names,
                                     self.style_ctx if show_samples else None,
                                     name_hints=self.name_hints.get(unit.unit_id, ""))
        if extra_instruction and not (plan.active and plan.engine == "llm"):
            user += f"\n\n【用户对本次译文的修改意见】{extra_instruction}\n请据此重译本单元，其余规则不变。"

        text = ""
        result = None
        results: list[Any] = []
        actual_model = ""
        for _attempt in range(2):
            try:
                result = self._complete(system, user, "revise" if extra_instruction else "translate")
            except LengthTruncatedError:
                # Capacity, not censorship: retry once with boosted max_tokens.
                # The first call used the provider default (often >=8k), so the
                # retry must ask for MORE; the adapter clamps to the model cap.
                boosted = max(8192, min(32768, len(user) * 2))
                result = self._complete(
                    system, user,
                    "revise" if extra_instruction else "translate",
                    max_tokens=boosted)
            except (ContentPolicyError, IntegrityViolationError) as exc:
                is_soft = (isinstance(exc, IntegrityViolationError)
                           and getattr(exc, "reason", "") == "soft_refusal")
                if not (isinstance(exc, ContentPolicyError) or is_soft):
                    raise
                # Step 1: retry once with bare_context on the current model.
                if not bare_context:
                    try:
                        return self._translate_fetch(
                            unit, extra_instruction, allow_samples,
                            bare_context=True)
                    except (ContentPolicyError, IntegrityViolationError) as exc2:
                        exc = exc2
                # Step 2: single-unit fallback models.
                tried: list[str] = []
                last_exc: Exception = exc
                for fb_model in self._fallback_models():
                    tried.append(fb_model)
                    try:
                        fb_adapter = self._get_fallback_adapter(fb_model)
                        fb_result = fb_adapter.complete(
                            system, user,
                            "revise" if extra_instruction else "translate")
                        fb_text = str(fb_result.payload.get("text", ""))
                        if not rules.validate_markers(unit, fb_text):
                            fb_text, _rec = _recover_markers(unit, fb_text)
                        if not rules.validate_markers(unit, fb_text):
                            last_exc = LLMError(
                                f"unit {unit.unit_id}: fallback {fb_model} "
                                "did not preserve markers")
                            continue
                        self._fallback_model_hits += 1
                        return {
                            "caption": False,
                            "text": fb_text,
                            "result": fb_result,
                            "results": [fb_result],
                            "t0": t0,
                            "recall_hit": False,
                            "samples_shown": False,
                            "actual_model": fb_model,
                        }
                    except (ContentPolicyError, IntegrityViolationError) as fb_exc:
                        last_exc = fb_exc
                        continue
                    except Exception as fb_exc:
                        last_exc = fb_exc
                        continue
                self._record_policy_blocked(unit.unit_id, last_exc, tried)
                raise last_exc
            results.append(result)
            text = str(result.payload.get("text", ""))
            if rules.validate_markers(unit, text):
                break
            user += "\n\n上一次输出没有完整保留 ⟦数字⟧ 标记，请严格按照标记重新输出。"
        text, recovered = _recover_markers(unit, text)
        if recovered:
            self.ms.usage["marker_recoveries"] = int(
                self.ms.usage.get("marker_recoveries", 0)) + 1
        if not rules.validate_markers(unit, text):
            raise LLMError(f"unit {unit.unit_id}: markers were not preserved after retry")

        # Three independent signals for the reported failure class: verbatim
        # bracket residue, a whole source-language block copied into the
        # translation, and square brackets lost or rewritten. Two targeted
        # corrective passes, each only adopted when markers stay intact.
        if (not extra_instruction and not (plan.active and plan.engine == "llm")
                and getattr(self.adapter, "name", "mock") != "mock"):
            lang = self.ms.source_language
            pl = languages.profile(lang)["prompt_label"]
            allowed = self._allowed_latin(unit)

            def issues(t: str) -> list[str]:
                dst = PLACEHOLDER_RE.sub("", t)
                return (rules.untranslated_brackets(unit.source_plain(), dst, allowed, lang)
                        + rules.untranslated_spans(unit.source_plain(), dst, allowed, lang)
                        + rules.untranslated_phrases(unit.source_plain(), dst, allowed, lang)
                        + rules.bracket_shape_issues(unit.source_plain(), dst))

            previous: list[str] | None = None
            for _pass in range(2):
                found = issues(text)
                if not found:
                    break
                # If the previous corrective pass changed nothing, another
                # request only adds latency (and cost) without improving output.
                if previous is not None and len(found) >= len(previous):
                    break
                previous = found
                retry_user = user + (
                    f"\n\n【复核（第 {_pass + 1} 次）】上一版译文仍有问题："
                    + "；".join(str(x)[:120] for x in found[:5])
                    + f"。请把涉及的{pl}原文完整译成简体中文：被 [ ] 包围的整段文字也是待译正文，"
                      "必须逐字翻译；保留 [ ] 形式、不得改成圆括号、不得删除、不得照抄原文；"
                      "保留全部 ⟦数字⟧ 标记及其顺序与数量。只输出 JSON。")
                r2 = self._complete(system, retry_user, "translate")
                t2 = str(r2.payload.get("text", ""))
                results.append(r2)
                if rules.validate_markers(unit, t2):
                    text, result = t2, r2

        out: dict[str, Any] = {"caption": False, "text": text, "result": result,
                               "results": results, "t0": t0,
                               "recall_hit": bool(bundle.get("recall_hit")),
                               "samples_shown": show_samples}
        if actual_model:
            out["actual_model"] = actual_model
        return out

    def _commit_unit(self, unit: Any, payload: dict[str, Any]) -> str:
        """Ordered, single-threaded state commit."""
        t0 = float(payload["t0"])
        results: list[Any] = payload["results"]
        result = payload["result"]
        text = str(payload["text"])
        plan = self._script_convert_plan()
        if payload.get("local_script_convert"):
            # 0-Token OpenCC path: no LLM accounting, no legacy chinese.convert.
            if not rules.validate_markers(unit, text):
                text, _rec = _recover_markers(unit, text)
            if not rules.validate_markers(unit, text):
                raise LLMError(f"unit {unit.unit_id}: OpenCC conversion broke markers")
            unit.translation = text
            unit.status = "locked" if payload.get("caption") else "translated"
            unit.terms_used = []
            self.speed.add_unit(unit.unit_id, time.monotonic() - t0, 0.0,
                                len(unit.source_plain()))
            return text
        if payload.get("caption"):
            text = chinese.convert(
                text, str(getattr(self.settings, "chinese_variant", "none")))
            unit.translation = text
            unit.status = "locked"
            self.speed.add_unit(unit.unit_id, time.monotonic() - t0, 0.0,
                                len(unit.source_plain()))
            return text
        if payload.get("recall_hit"):
            self.ms.usage["recall_hits"] = self.ms.usage.get("recall_hits", 0) + 1
        if payload.get("samples_shown") and self._style_sample_budget > 0:
            self._style_sample_budget -= 1
        # Only model-emitted markers are deduplicated. Original parentheses
        # (including square brackets) are left exactly as translated.
        seen_names = set(self.ms.annotated_names) - set(unit.annotated_names or [])
        text, new_names, _removed = rules.process_annotations(
            text, seen_names,
            terms_enabled=self.settings.annotation_per_paragraph,
            names_enabled=self.settings.annotate_person_names,
        )
        foreign_policy = str(getattr(self.settings, "foreign_language_policy",
                                      "keep_annotate"))
        if not plan.active:
            text = foreign.apply_terms(
                unit.source_plain(), text, self.foreign_annotated, foreign_policy)
            text = foreign.apply_frequent(
                text, self.frequent_foreign, self.frequent_foreign_annotated,
                annotate=(foreign_policy == "keep_annotate"))
        text = self._apply_locked_glossary(unit, text)
        if not plan.active:
            # Context-aware localization must never be overwritten by blind
            # s2twp/tw2sp legacy conversion.
            text = chinese.convert(
                text, str(getattr(self.settings, "chinese_variant", "none")))
        if not rules.validate_markers(unit, text):
            raise LLMError(f"unit {unit.unit_id}: annotation cleanup broke markers")
        # Strip thinking tags and validate integrity BEFORE persisting.
        text = strip_thinking(text)
        text, _warnings = validate_translation_integrity(
            unit.source_plain(),
            text,
            source_lang=self.settings.source_language,
            target_lang=self.settings.target_language,
        )
        for r in results:
            self._account(r)
        self.ms.annotated_names = sorted(set(self.ms.annotated_names) | seen_names)
        unit.annotated_names = sorted(new_names)
        unit.translation = text
        unit.status = "translated"
        # A packed request is accounted ONCE at group level, not once per unit.
        # Sharing its terms_used across every unit would also fabricate QA rows.
        batched = bool(payload.get("batched"))
        unit.terms_used = ([] if batched else
                           [p for p in (result.payload.get("terms_used") or [])
                            if isinstance(p, dict)] if result else [])
        for row in unit.terms_used:
            raw_src = str(row.get("source") or "").strip()
            raw_tgt = str(row.get("target") or "").strip()
            key = raw_src.lower()
            if (len(key) >= 3 and raw_tgt and len(raw_tgt) <= 24
                    and key not in self._known_glossary_sources
                    and re.search(r"[\u4e00-\u9fff]", raw_tgt)):
                bucket = self._session_term_counts.setdefault(key, {})
                bucket[raw_tgt] = bucket.get(raw_tgt, 0) + 1
                best_tgt = max(bucket.items(), key=lambda kv: kv[1])[0]
                self._session_soft_terms[key] = (raw_src, best_tgt)
        if results:
            self._collect_side_channels(results, unit)
        llm_sec = (float(payload.get("llm_share", 0) or 0) if batched else
                   sum(float(getattr(r, "elapsed_sec", 0) or 0) for r in results))
        self.speed.add_unit(unit.unit_id, time.monotonic() - t0, llm_sec,
                            len(unit.source_plain()))
        return text

    def translate_unit(self, unit: Any, extra_instruction: str = "") -> str:
        return self._commit_unit(unit, self._translate_fetch(unit, extra_instruction))

    # ---------- short-unit packing & JSON batching ----------

    def _style_signature(self) -> str:
        locked_glossary = sorted(
            (str(getattr(e, "source", "")), str(getattr(e, "target", "")))
            for e in (self.items or [])
            if getattr(e, "status", "locked") == "locked"
        )
        sig_payload = {
            "src": getattr(self.settings, "source_language", "en"),
            "tgt": getattr(self.settings, "target_language", "zh-Hans"),
            "style": getattr(self.settings, "style", "literal"),
            "syntax": getattr(self.settings, "syntax_mode", "chinese"),
            "rhetoric": getattr(self.settings, "rhetoric", "aware"),
            "emotion": bool(getattr(self.settings, "emotion_tone", True)),
            "foreign": getattr(self.settings, "foreign_language_policy", "keep_annotate"),
            "variant": getattr(self.settings, "chinese_variant", "none"),
            "custom": str(getattr(self.settings, "custom_instructions", "") or ""),
            "tpl": str((self.template or {}).get("id", "") if isinstance(self.template, dict) else ""),
            "gloss": locked_glossary,
        }
        raw = json.dumps(sig_payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _adapter_mode(self) -> str:
        name = str(getattr(self.adapter, "name", "") or "")
        model = str(getattr(self.adapter, "model", "") or "")
        return f"{name}:{model}"

    def _ensure_unit_cache(self) -> batch_runner.BookUnitCache:
        if self._unit_cache is None:
            cache_path = store.project_dir(self.ms.book_id) / batch_runner.CACHE_FILENAME
            self._unit_cache = batch_runner.BookUnitCache(cache_path)
        return self._unit_cache

    def _put_unit_cache(self, unit: Any) -> None:
        if getattr(unit, "status", "") != "translated" or not getattr(unit, "translation", None):
            return
        cache = self._ensure_unit_cache()
        target_lang = str(getattr(self.settings, "target_language", "zh-Hans") or "zh-Hans")
        key = cache.make_key(unit, target_lang, self._style_signature(), self._adapter_mode())
        cache.put(key, unit.translation, list(getattr(unit, "terms_used", None) or []))

    def _batch_system_text(self) -> str:
        """Append batch JSON protocol to the existing system prompt without overwriting it."""
        return self._system_text() + "\n\n" + batching.BATCH_SYSTEM_APPEND

    def _is_untranslated(self, unit: Any, text: str) -> bool:
        # The offline stub leaves the source in place on purpose.
        if (self._script_convert_plan().active
                or getattr(self.adapter, "name", "mock") == "mock"):
            return False
        return rules.is_untranslated_copy(
            unit.source_plain(), PLACEHOLDER_RE.sub("", text or ""),
            str(getattr(self.ms, "source_language", "") or "en"),
            str(getattr(self.settings, "target_language", "zh-Hans") or "zh-Hans"))

    def _translate_batch(
        self,
        units: list[Any],
        *,
        controller: batch_runner.DynamicBatchController | None = None,
        local_bisect: bool = False,
        on_unit_committed: Callable[[Any], None] | None = None,
    ) -> dict[str, Any]:
        """Execute a JSON 1-to-1 batch with dynamic scaling and bisection recovery."""
        t0 = time.monotonic()
        results_log: list[Any] = []
        recent = [
            {"text": u.translation}
            for u in units[:1]
            if getattr(u, "translation", None)
        ]

        _batch_skill_block = ""
        if self._skill_index:
            try:
                _combined_src = "\n".join(str(u.source_plain() or "") for u in units)
                _hit = skill_recall.recall_for_text(self._skill_index, _combined_src)
            except Exception:
                _hit = None
            if _hit:
                _batch_skill_block = "\n\n" + skill_recall.format_recall_block(_hit)
                _names = [str(s.get("name") or s.get("id") or "") for s in (_hit.get("skills") or [])]
                self._log(f"skill recall (batch {len(units)}u): {', '.join(n for n in _names if n) or 'hit'}")

        def complete_fn(prompt: str, *, purpose: str = "translate",
                        max_tokens: int | None = None) -> Any:
            res = self._complete(self._batch_system_text(), prompt, purpose,
                                 max_tokens=max_tokens, raw_response=True)
            with self._commit_lock:
                self._account(res)
                results_log.append(res)
            return res

        def _complete_with_skill(prompt: str, *, purpose: str = "translate",
                                 max_tokens: int | None = None) -> Any:
            if _batch_skill_block:
                prompt = str(prompt) + _batch_skill_block
            return complete_fn(prompt, purpose=purpose, max_tokens=max_tokens)

        def single_fetch_fn(unit: Any) -> dict[str, Any]:
            # A unit the batch could not settle is escalated to the strong
            # model: the light model already had its chance in the batch.
            prev = getattr(self._route, "adapter", None)
            if prev is not None:
                with self._commit_lock:
                    self._tier_escalations += 1
            self._route.adapter = None
            try:
                return self._translate_fetch(unit, "", False, bare_context=False)
            finally:
                self._route.adapter = prev

        def redo_fn(unit: Any, text: str) -> bool:
            if not self._is_untranslated(unit, text):
                return False
            with self._commit_lock:
                # A book full of text that stays as it is (quotations, lists of
                # names) must not pay twice for every paragraph.
                if self._copy_retries >= 20 and self._copy_fixed < self._copy_retries * 0.2:
                    return False
                self._copy_retries += 1
                self._copy_pending.add(str(unit.unit_id))
            return True

        def on_commit_unit(unit: Any, raw_payload: dict[str, Any]) -> None:
            if "text" in raw_payload:
                commit_payload = raw_payload
                with self._commit_lock:
                    if str(unit.unit_id) in self._copy_pending:
                        self._copy_pending.discard(str(unit.unit_id))
                        if not self._is_untranslated(unit, str(raw_payload["text"])):
                            self._copy_fixed += 1
            else:
                text = str(raw_payload.get("translation") or "")
                if not rules.validate_markers(unit, text):
                    text, recovered = _recover_markers(unit, text)
                    if recovered:
                        with self._commit_lock:
                            self.ms.usage["marker_recoveries"] = int(
                                self.ms.usage.get("marker_recoveries", 0)) + 1
                # Validate integrity BEFORE committing/caching.
                try:
                    self._validate_payload_text(unit, {"translation": text})
                    text = strip_thinking(text)
                    text, _w = validate_translation_integrity(
                        unit.source_plain(), text,
                        source_lang=self.settings.source_language,
                        target_lang=self.settings.target_language)
                except IntegrityViolationError:
                    raise
                commit_payload = {
                    "caption": False,
                    "text": text,
                    "result": None,
                    "results": [],
                    "t0": t0,
                    "recall_hit": False,
                    "samples_shown": False,
                    "batched": True,
                    "llm_share": 0.0,
                }
            with self._commit_lock:
                if unit.translation is not None and unit.status == "translated":
                    return
                self._commit_unit(unit, commit_payload)
                self._put_unit_cache(unit)
                self._save(unit=unit)
                if on_unit_committed:
                    on_unit_committed(unit)

        res = batch_runner.execute_dynamic_batch(
            units,
            complete_fn=_complete_with_skill,
            single_fetch_fn=single_fetch_fn,
            on_commit_unit=on_commit_unit,
            book_title=self.ms.title,
            settings=self.settings,
            recent=recent,
            glossary=self.items,
            rules_list=[],
            target_lang=str(getattr(self.settings, "target_language", "zh-Hans") or "zh-Hans"),
            outline_data=self._outline(),
            controller=controller,
            local_bisect=local_bisect,
            redo_fn=redo_fn,
        )
        committed_ids = set(res.get("committed_ids") or ())
        requeued_ids = set(res.get("requeued_ids") or ())
        with self._commit_lock:
            if res["fallbacks"]:
                self._pack_fallbacks += int(res["fallbacks"])
            ok_count = len(committed_ids)
            if ok_count >= 2:
                saved = max(0, ok_count - max(1, len(results_log)))
                self._packed_units += ok_count
                self._pack_saved += saved
            else:
                saved = 0
        err_summary = "; ".join(res.get("errors") or []) or "batch translation failed"
        failed_units = [
            (u, err_summary)
            for u in units
            if str(getattr(u, "unit_id", "")) not in committed_ids
            and str(getattr(u, "unit_id", "")) not in requeued_ids
        ]
        return {
            "payloads": res["payloads"],
            "shared_results": [],
            "committed_ids": committed_ids,
            "failed_units": failed_units,
            "saved": saved,
            "fallback": bool(res["fallbacks"]),
        }

    def _fetch_group(self, group: dict[str, Any],
                     allow_samples: bool = True,
                     controller: batch_runner.DynamicBatchController | None = None,
                     local_bisect: bool = False,
                     on_unit_committed: Callable[[Any], None] | None = None) -> dict[str, Any]:
        """Network phase for one work item; safe to run in a worker thread."""
        tier = group.get("tier") or (self._tiers.get(str(group["units"][0].unit_id))
                                     if group.get("units") else None)
        self._route.adapter = (self._light_adapter
                               if tier == routing.LIGHT and self._light_model else None)
        try:
            return self._fetch_group_routed(group, allow_samples, controller,
                                            local_bisect, on_unit_committed)
        finally:
            self._route.adapter = None

    def _fetch_group_routed(self, group: dict[str, Any], allow_samples: bool,
                            controller: Any, local_bisect: bool,
                            on_unit_committed: Callable[[Any], None] | None) -> dict[str, Any]:
        units = group["units"]
        if group["kind"] == "batch" and len(units) >= 2:
            return self._translate_batch(
                units, controller=controller, local_bisect=local_bisect,
                on_unit_committed=on_unit_committed,
            )
        unit = units[0]
        return {"payloads": [(unit, self._translate_fetch(unit, "", allow_samples))],
                "shared_results": [], "saved": 0, "fallback": False}

    def _collect_side_channels(self, results: list[Any], unit: Any) -> None:
        """Outline patches and factual doubts are suggestions, never edits."""
        patches: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        for r in results:
            p = getattr(r, "payload", {})
            if not isinstance(p, dict):
                continue
            for x in (p.get("outline_patch") or [])[:4]:
                if isinstance(x, dict) and x.get("replacement"):
                    patches.append({**{k: x.get(k) for k in
                                       ("type", "chapter_id", "target", "replacement", "reason")},
                                    "evidence_unit_ids": x.get("evidence_unit_ids") or [],
                                    "confidence": float(x.get("confidence", 0) or 0),
                                    "unit_id": unit.unit_id, "at": datetime.now().isoformat(timespec="seconds"),
                                    "status": "pending"})
            for x in (p.get("fact_issues") or [])[:4]:
                if isinstance(x, dict):
                    issues.append({**x, "unit_id": str(x.get("unit_id") or unit.unit_id),
                                   "origin": "model"})
        data = outline.load(self.ms.book_id)
        version = int(data.get("version", 0))
        if issues:
            facts.add_many(self.ms.book_id, self.ms, issues, version)
        if patches:
            auto = [p for p in patches if p.get("type") in {"chapter_step", "term"}
                    and p.get("confidence", 0) >= 0.85 and p.get("evidence_unit_ids")]
            if auto:
                outline.apply_patches(self.ms.book_id, auto)
                for p in auto:
                    p["status"] = "auto_applied"
                data = outline.load(self.ms.book_id)
                version = int(data.get("version", 0))
            data["suggestions"] = ((data.get("suggestions") or []) + patches)[-40:]
            store.save_outline(self.ms.book_id, data)

    def ensure_termbook(self, progress: Callable[[str], None] | None = None) -> dict[str, Any]:
        """First translation builds the concordance; later runs reuse it."""
        info = termbook.ensure(
            self.ms.book_id, self.ms, self.adapter, self.settings,
            progress=progress, on_result=self._account)
        self.items = termbook.entries(self.settings, self.ms, self.ms.book_id)
        # The compact glossary in the cached system prompt depends on items.
        self._system_text_cache = None
        self._preparation["cached_terms"] = bool(info.get("cached"))
        self._save(force=True)
        return info

    def prepare(self, progress: Progress | None = None, cancel: Cancel | None = None,
                tick: Progress | None = None, force: bool = False) -> dict[str, Any]:
        """Reuse the cached three-layer outline unless an explicit refresh is due.

        ``reuse_preparation=False`` is the user's explicit "re-analyse the book"
        switch. It never resets the concordance: human term decisions are
        governed by termbook.ensure() and survive every kind of re-run.
        """
        data = outline.load(self.ms.book_id)
        reuse = bool(getattr(self.settings, "reuse_preparation", True))
        if data.get("version") and not force and reuse:
            self.ms.usage["outline_version"] = data.get("version", 0)
            self._outline_data = data
            self._preparation["cached_outline"] = True
            return {"cached": True, "version": data.get("version"),
                    "chapters": len(data.get("chapters", []))}
        emit = tick or (lambda t: progress(t) if progress else None)
        prep_adapter = (_AccountingAdapter(self.adapter, self)
                        if self.adapter is not None else None)
        info = context.prepare_book(
            self.ms, prep_adapter, self.settings,
            lambda msg: emit({"message": msg}) if emit else None,
            cancel,
        )
        self._outline_data = outline.load(self.ms.book_id) or {}
        self._preparation["cached_outline"] = False
        self._save(force=True)
        return {"cached": False, **info}

    def _preparation_note(self) -> str:
        warm = [label for key, label in (
            ("cached_outline", "大纲"), ("cached_terms", "术语表"),
            ("cached_names", "人名缓存")) if self._preparation.get(key)]
        return ("复用已缓存的" + "／".join(warm) + "（本次不重复书级模型调用）"
                if warm else "首次生成书级准备（以后会复用）")

    def _prepare_names(self, targets: list[Any],
                       progress: Progress | None = None) -> None:
        """Look up Chinese renderings only for names first seen in this run."""
        known = {glossary.normalize(e.source).lower() for e in self.items}
        scan = targets
        skipped = 0
        if len(targets) > PREP_SCAN_LIMIT:
            scan = targets[:PREP_SCAN_LIMIT]
            skipped = len(targets) - len(scan)
            self._preparation["names_scan_limited"] = skipped
            if progress:
                progress({"message": f"人名扫描只覆盖前 {PREP_SCAN_LIMIT} 段"
                                     f"（全书 {len(targets)} 段），其余段落不做预查询"})
        t0 = time.monotonic()
        self.name_hints, self.name_stats = names.prepare(
            self.ms.book_id, self.ms, scan, self.settings,
            known_terms=known, timeout=float(self.settings.names_timeout or 4.0))
        self.speed.name_stats = self.name_stats
        self.speed.add_prep("names", time.monotonic() - t0)
        self._preparation["cached_names"] = not bool(self.name_stats.get("queried"))
        if progress and self.name_stats.get("queried"):
            progress({"message": f"已查证 {self.name_stats['queried']} 个人名中文译名"})

    def prepare_frequent_foreign(self, tick: Progress | None = None) -> None:
        """Learn Chinese renderings for foreign spans recurring across the book."""
        policy = str(getattr(self.settings, "foreign_language_policy", "keep_annotate"))
        if policy == "off":
            return
        try:
            terms = foreign.collect_frequent(self.ms, min_count=3, limit=40,
                                             max_units=PREP_SCAN_LIMIT)
            if not terms:
                return
            if tick:
                tick({"message": f"检测到 {len(terms)} 个反复出现的外文词/词组，正在统一译法"})
            self.frequent_foreign = foreign.translate_frequent(terms, self.adapter)
            if tick and self.frequent_foreign:
                tick({"message": f"已统一 {len(self.frequent_foreign)} 个高频外文词/词组"})
        except Exception:
            self.frequent_foreign = []

    def backfill_foreign_terms(self) -> int:
        """Translate known foreign terms and enforce their first-use gloss."""
        self.foreign_annotated = set()
        self.frequent_foreign_annotated = set()
        changed = 0
        policy = str(getattr(self.settings, "foreign_language_policy", "keep_annotate"))
        for unit in self.ms.all_units():
            if unit.translation is None or unit.status in ("locked", "blank"):
                continue
            new = foreign.apply_terms(unit.source_plain(), unit.translation,
                                      self.foreign_annotated, policy)
            new = foreign.apply_frequent(
                new, self.frequent_foreign, self.frequent_foreign_annotated,
                annotate=(policy == "keep_annotate"))
            if new != unit.translation:
                unit.translation = new
                changed += 1
        if changed:
            self._save(force=True)
        return changed

    def _apply_locked_glossary(self, unit: Any, text: str) -> str:
        """Replace an untranslated locked source term with its fixed Chinese."""
        out = str(text or "")
        for entry in self.items:
            if getattr(entry, "status", "") != "locked":
                continue
            source = str(getattr(entry, "source", "") or "").strip()
            target = str(getattr(entry, "target", "") or "").strip()
            if len(source) < 2 or not target:
                continue
            if not re.search(re.escape(source), unit.source_plain(), re.IGNORECASE):
                continue
            # Fix EVERY leftover occurrence (not just "target absent"), but keep
            # （原词） annotations untouched.
            pattern = re.compile(TERM_LB + re.escape(source) + TERM_LA, re.IGNORECASE)
            out, _n = _sub_outside_parens(pattern, target, out)
        # A small built-in dictionary covers common political/historical terms
        # that otherwise survive verbatim even when a glossary entry is absent.
        for source, target in core_terms.terms_for_pair(getattr(self.settings, "source_language", "en"), getattr(self.settings, "target_language", "zh-Hans")).items():
            if not source or not target:
                continue
            pattern = re.compile(TERM_LB + re.escape(source) + TERM_LA, re.IGNORECASE)
            if not pattern.search(unit.source_plain()):
                continue
            out, _n = _sub_outside_parens(pattern, target, out)
        return out

    def backfill_person_names(self) -> int:
        """Replace Latin names in already-translated units after lookup.

        The first occurrence is often translated before its Chinese rendering is
        available; a later lookup then only helps later occurrences. This pass
        walks completed units with the cached *locked* renderings and replaces
        the source spelling, keeping the rest of the translation untouched.
        """
        rows = [r for r in names.resolved(self.ms.book_id).values()
                if r.get("source") and r.get("target")
                and str(r.get("status", "")) == names.STATUS_LOCKED]
        if not rows:
            return 0
        changed_units = 0
        for unit in self.ms.all_units():
            if unit.translation is None or unit.status in ("locked", "blank"):
                continue
            text = unit.translation
            source = unit.source_plain()
            new = text
            for row in rows:
                name = str(row.get("source") or "").strip()
                target = str(row.get("target") or "").strip()
                if len(name) < 2 or not target:
                    continue
                if not re.search(re.escape(name), source, re.IGNORECASE):
                    continue
                escaped = re.escape(name)
                # Replace every bare prose occurrence; a parenthetical
                # （Karl Marx） is normally the annotation, not the rendering.
                bare = re.compile(TERM_LB + escaped + TERM_LA + r"(?![’']s\b)",
                                  re.IGNORECASE)
                candidate, hits = _sub_outside_parens(bare, target, new)
                if hits:
                    new = candidate
                if target not in new:
                    candidate, hits = re.subn(escaped, target, new,
                                              flags=re.IGNORECASE)
                    if hits:
                        new = candidate
            if new != text:
                unit.translation = new
                changed_units += 1
        if changed_units:
            self.ms.usage["name_backfills"] = int(
                self.ms.usage.get("name_backfills", 0)) + changed_units
            self._save(force=True)
        return changed_units

    def speed_config(self) -> dict[str, Any]:
        """Everything the live and saved speed reports need to explain a run."""
        return {
            "concurrency": self._concurrency_effective,
            "concurrency_configured": self._concurrency_configured,
            "concurrency_drops": self._concurrency_drops,
            "concurrency_recoveries": self._concurrency_recoveries,
            "packed_units": self._packed_units,
            "pack_saved_requests": self._pack_saved,
            "pack_fallbacks": self._pack_fallbacks,
            "preparation": dict(self._preparation),
        }

    def _speed_report(self, started: float) -> dict[str, Any]:
        d = self.speed.diagnostics(
            time.monotonic() - started,
            int(self.ms.usage.get("tokens_in", 0) or 0),
            int(self.ms.usage.get("tokens_out", 0) or 0),
            config=self.speed_config())
        d["checkpoint_units"] = max(1, min(64, int(getattr(self.settings, "checkpoint_units", 8) or 8)))
        d["context_mode"] = str(getattr(self.settings, "context_mode", "steady") or "steady")
        d["system_prompt_cache_hits"] = self._system_hits
        d["cached_tokens"] = int(self.ms.usage.get("cached_tokens", 0) or 0)
        d["outline_loads_saved"] = self._outline_loads_saved
        return d

    def normalize_blank_units(self) -> int:
        """Finish structural units that contain no readable source text.

        Empty paragraphs still carry XML markup but have zero translation slots.
        Sending them to a model produces text without the required ⟦n⟧ markers
        and repeats "markers were not preserved after retry".  They need no
        translation, so record them as completed (empty translation) once.
        """
        changed = 0
        for unit in self.ms.all_units():
            if unit.translation is None and unit.is_blank():
                # Keep translation=None so export/QA skip the structural node;
                # the explicit status lets project completion count it done.
                unit.status = "blank"
                changed += 1
        if changed:
            self._save(force=True)
        return changed

    def mark_units_pending(self, unit_ids: list[str]) -> dict[str, Any]:
        """Clear selected translations so the next resume retranslates them.

        Used when a wrong source-language setting produced foreign-language
        residue. Refuses locked units and takes a rollback snapshot first.
        """
        requested = [str(x) for x in (unit_ids or []) if str(x).strip()]
        if not requested:
            return {"ok": True, "cleared": [], "snapshot": "", "count": 0}
        snapshot = store.snapshot(self.ms, "language repair: clear selected units")
        cleared: list[str] = []
        for uid in requested:
            unit = self.ms.unit(uid)
            if unit is None or unit.status == "locked" or unit.is_blank():
                continue
            unit.translation = None
            unit.status = "pending"
            unit.terms_used = []
            cleared.append(uid)
        if cleared:
            self._save(force=True)
        return {"ok": True, "cleared": cleared, "count": len(cleared),
                "snapshot": snapshot}

    def clear_translation_products(self) -> int:
        """Delete every translated paragraph for this book.

        Used only by the explicit hard-cancel action. A rollback snapshot is
        kept by the caller's history policy; source text, settings, template
        bindings and preparation caches are left untouched.
        """
        store.snapshot(self.ms, "hard cancel: clear translations")
        changed = 0
        for unit in self.ms.all_units():
            if unit.is_blank():
                continue
            if unit.translation is not None or unit.status != "pending":
                unit.translation = None
                unit.status = "pending"
                unit.terms_used = []
                changed += 1
        self.ms.usage = {}
        self._save(force=True)
        return changed

    def trial(self, limit: int = 3, progress: Progress | None = None,
              doc_id: str = "") -> dict[str, Any]:
        """Translate the first N *untranslated* units of one chapter (or the whole book)."""
        started = time.monotonic()
        # A trial is a small, strictly serial quality sample; concurrency and
        # packing are whole-book optimisations and are reported as such.
        self._concurrency_effective = 1
        self.adapter.notice = self._collect_notice
        plan = self._script_convert_plan()
        script_only = bool(plan.active)
        self.normalize_blank_units()
        if not script_only:
            self.prepare_frequent_foreign()
            self.backfill_foreign_terms()
            self.ensure_termbook(lambda msg: progress({"message": msg}) if progress else None)
        units = [u for u in self.ms.all_units() if u.doc_id != "@opf"]
        if doc_id:
            units = [u for u in units if u.doc_id == doc_id]
        pending = [u for u in units
                   if u.translation is None and u.status != "locked" and not u.is_blank()]
        # The scope starts where the work left off: never re-translate already
        # finished units and never silently restart from the first chapter.
        targets = pending[:max(1, limit)]
        if progress:
            progress({"done": 0, "total": len(targets),
                      "message": f"试译准备：本章共 {len(pending)} 个待译单元，本次取 {len(targets)} 段"})
        if not script_only:
            self._prepare_names(targets, progress)
        out = []
        for i, u in enumerate(targets):
            try:
                self.translate_unit(u)
                out.append({"index": i + 1, "unit_id": u.unit_id, "source": u.source_plain(),
                            "translation": u.translation_plain(), "status": "ok",
                            "doc_id": u.doc_id})
            except LLMCancelled as exc:
                out.append({"index": i + 1, "unit_id": u.unit_id,
                            "status": "cancelled", "error": str(exc)})
                break
            except LLMQuotaError as exc:
                out.append({"index": i + 1, "unit_id": u.unit_id, "status": "quota", "error": str(exc)})
                break
            except Exception as exc:
                out.append({"index": i + 1, "unit_id": u.unit_id, "status": "error", "error": str(exc)})
            self._save()
            if progress:
                progress({"done": i + 1, "total": len(targets), "message": "试译中"})
        self._flush()
        report = qa.run_checks(self.ms, self.items)
        report["speed_diagnostics"] = self._speed_report(started)
        report["policy_blocked_count"] = len(self._policy_blocked)
        report["fallback_model_hits"] = self._fallback_model_hits
        store.save_json(store.p_report(self.ms.book_id), report)
        return {"samples": out, "notice": self.notices[-1] if self.notices else None,
                "doc_id": doc_id, "total_pending": len(pending),
                "selected": len(targets),
                "scope": "chapter" if doc_id else "book",
                "speed": report["speed_diagnostics"],
                "policy_blocked_count": len(self._policy_blocked),
                "fallback_model_hits": self._fallback_model_hits}

    @staticmethod
    def _token_warning(task: dict[str, Any]) -> dict[str, Any] | None:
        usage = task.get("usage") or {}
        total = int(usage.get("tokens_total", 0) or 0)
        done = int(task.get("done", 0) or 0)
        if done <= 0 or total <= 0:
            return None
        # Minimum sample size: with concurrency > 1 the first few requests are
        # still in flight, so 1-4 finished units would report a bogus
        # "tens of thousands of tokens per unit".
        if done < 5 and total < 2_500_000:
            return None
        per_unit = total / done
        if total < 2_500_000 and per_unit < 12_000:
            return None
        cached = int(usage.get("cached_tokens", 0) or 0)
        return {
            "level": "high",
            "tokens_total": total,
            "tokens_per_unit": round(per_unit, 1),
            "cached_tokens": cached,
            "message": (
                f"本次 Token 消耗偏高：{total:,} tokens（每段约 {per_unit:,.0f}）"
                + (f"（含缓存命中 {cached:,}）" if cached > 0 else "")
                + "。建议把上下文切到「快速翻译」、并发降到 2，并检查网络是否反复重试。"
            ),
        }

    def _maybe_token_guard(self, task: dict[str, Any]) -> None:
        """After warm-up, switch to compact context if the run is burning tokens."""
        if self._context_mode_override:
            return
        done = int(task.get("done", 0) or 0)
        if done < 20:
            return
        usage = task.get("usage") or {}
        total = int(usage.get("tokens_total", 0) or 0)
        if total / max(1, done) < 9_000:
            return
        if str(getattr(self.settings, "context_mode", "steady")) == "fast":
            return
        self._context_mode_override = "fast"
        task["token_warning"] = {
            **(task.get("token_warning") or {}),
            "level": "high",
            "auto_saving": True,
            "message": (
                f"检测到每段约 {total / max(1, done):,.0f} tokens，"
                "后续单元已自动切换到「快速翻译」上下文以降低消耗；"
                "可以在设置里改回。"
            ),
        }

    def _usage_stats(self, task: dict[str, Any], started: float,
                     baseline: dict[str, Any]) -> dict[str, Any]:
        u = self.ms.usage
        din = u.get("tokens_in", 0) - baseline.get("tokens_in", 0)
        dout = u.get("tokens_out", 0) - baseline.get("tokens_out", 0)
        dreq = u.get("requests", 0) - baseline.get("requests", 0)
        elapsed = time.monotonic() - started
        done = task.get("done", 0)
        remaining = max(0, task.get("total", 0) - done)
        avg = elapsed / done if done else 0.0
        eta: float | None = avg * remaining if done else None
        dtotal = din + dout
        return {
            "tokens_in": din, "tokens_out": dout, "tokens_total": dtotal,
            "tokens_per_unit": round(dtotal / done, 1) if done else 0,
            "cached_tokens": max(0, int(u.get("cached_tokens", 0)) -
                                 int(baseline.get("cached_tokens", 0))),
            "requests": dreq, "cost_usd": round(cost_of(din, dout), 6),
            "elapsed_sec": round(elapsed, 1), "elapsed_text": human_seconds(elapsed),
            "eta_sec": round(eta, 1) if eta is not None else None,
            "eta_text": human_seconds(eta),
            "eta_total_sec": round(elapsed + eta, 1) if eta is not None else None,
            "avg_sec_per_unit": round(avg, 2),
            "cumulative": {
                "tokens_in": u.get("tokens_in", 0), "tokens_out": u.get("tokens_out", 0),
                "tokens_total": u.get("tokens_in", 0) + u.get("tokens_out", 0),
                "requests": u.get("requests", 0), "cost_usd": u.get("cost_usd", 0.0),
            },
        }

    def run_full(self, resume: bool = True, progress: Progress | None = None,
                 cancel: Cancel | None = None) -> dict[str, Any]:
        started = time.monotonic()
        baseline = dict(self.ms.usage)
        live = connections.effective()
        task: dict[str, Any] = {
            "state": "running", "done": 0, "total": 0, "message": "准备中",
            "stage": "准备", "model": str(getattr(self.adapter, "model", "") or live["model"]),
            "provider_label": live["label"], "model_role": "model",
            "failures": [], "notices": [], "notice": None,
            "started_at": datetime.now().isoformat(timespec="seconds"),
        }

        def notice(note: dict[str, Any]) -> None:
            entry = {**note, "at": datetime.now().isoformat(timespec="seconds")}
            task["notices"] = (task.get("notices") or [])[-7:] + [entry]
            task["notice"] = entry
            task["message"] = str(note.get("message", task.get("message", "")))
            task["updated_at"] = entry["at"]
            store.save_task(self.ms.book_id, task)

        def tick(update: dict[str, Any]) -> None:
            task.update(update)
            if "overall_base" in task:
                task["overall_done"] = int(task.get("overall_base", 0)) + int(task.get("done", 0))
            task["updated_at"] = datetime.now().isoformat(timespec="seconds")
            task["usage"] = self._usage_stats(task, started, baseline)
            warning = self._token_warning(task)
            if warning and self._context_mode_override:
                warning = {**warning, "auto_saving": True,
                           "message": "检测到 Token 消耗偏高，后续单元已自动切换到「快速翻译」上下文。"}
            task["token_warning"] = warning
            self._maybe_token_guard(task)
            store.save_task(self.ms.book_id, task)
            if progress:
                progress(task)

        self.adapter.notice = notice
        self.adapter.cancel = cancel
        store.save_task(self.ms.book_id, task)
        blank_count = self.normalize_blank_units()
        unit_cache = self._ensure_unit_cache()
        plan_res = batch_runner.preprocess_and_plan(
            self.ms,
            self.settings,
            target_language=str(getattr(self.settings, "target_language", "zh-Hans") or "zh-Hans"),
            style_sig=self._style_signature(),
            adapter_mode=self._adapter_mode(),
            cache=unit_cache,
            blocked=set(self.parallel_pairs),
        )
        p_stats = dict(plan_res["stats"])
        p_log = str(plan_res["log"])
        self._preprocess_stats = p_stats
        task["preprocess_stats"] = p_stats
        task["preprocess_log"] = p_log
        if (p_stats["chapter_skipped_units"] + p_stats["filtered_units"] + p_stats["cache_hit_units"]) > 0:
            self._save(force=True)
        _LOG.info("\n%s", p_log)
        if p_log:
            print(p_log.splitlines()[0], flush=True)

        all_units = self.ms.all_units()
        already_done = sum(1 for u in all_units
                           if u.translation is not None or u.status == "blank")
        task.update({"overall_done": already_done, "overall_total": len(all_units),
                     "overall_base": already_done,
                     "preprocess_stats": p_stats, "preprocess_log": p_log})
        groups = plan_res["groups"]
        targets = list(plan_res.get("pending_units_list")
                       or [u for g in groups for u in g["units"]])
        task["total"] = len(targets)
        if blank_count:
            tick({"message": f"已跳过 {blank_count} 个空白单元（无需翻译）"})
        tick({"stage": "预处理统计", "preprocess_stats": p_stats,
              "preprocess_log": p_log, "message": p_log})

        script_plan = self._script_convert_plan()
        script_only = bool(script_plan.active)
        if targets and not script_only:
            self.prepare_frequent_foreign(tick)
            foreign_changed = self.backfill_foreign_terms()
            if foreign_changed:
                tick({"message": f"已统一 {foreign_changed} 个已译单元中的外语术语"})
            tick({"stage": "生成大纲", "model_role": "model",
                  "message": "正在生成全书大纲…"})
            self.prepare(cancel=cancel, tick=tick)
            tick({"stage": "生成术语表", "model_role": "model",
                  "message": "正在生成术语对照表…"})
            self.ensure_termbook(lambda msg: tick({"message": msg}))
            tick({"message": self._preparation_note()})
            tick({"message": f"待翻译 {len(targets)} 个单元"})
            tick({"stage": "查询术语与人名", "model_role": "web",
                  "message": "正在查询术语词典与维基参考"})
            tt0 = time.monotonic()
            self._preparation["term_hints"] = termref.ensure(
                self.ms.book_id, self.ms, self.settings, self.adapter,
                progress=lambda msg: tick({"message": msg}), cancel=cancel)
            self.speed.add_prep("termref", time.monotonic() - tt0)
            tick({"stage": "查询术语与人名", "model_role": "web",
                  "message": "正在查证人名中文译名…"})
            self._prepare_names(targets, tick)
            backfilled = self.backfill_person_names()
            if backfilled:
                tick({"message": f"已补译 {backfilled} 个先前已译单元中的人名"})
            tick({"message": self._preparation_note()})
            # Warm cached system prompt and outline before concurrent dispatch.
            self._system_text()
            self._outline()
        elif targets:
            tick({"stage": "字形转换", "model_role": "local",
                  "message": f"中文字形转换模式（{script_plan.engine}）：跳过书级准备，"
                             f"共 {len(targets)} 个单元"})
        packed = sum(1 for g in groups if g["kind"] == "batch")
        tick({"stage": "翻译正文", "model_role": "model",
              "message": f"开始翻译，共 {len(targets)} 个单元／{len(groups)} 个请求组"
                         + (f"（其中 {packed} 组短段合并）" if packed else "")})

        terminal: tuple[str, str] | None = None
        concurrency = self._clamp_concurrency(getattr(self.settings, "concurrency",
                                                      DEFAULT_CONCURRENCY))
        self._concurrency_effective = concurrency
        CANCELLED = ("cancelled", "已暂停；已完成译文已保存，点「继续未完成的单元」可接着翻译")
        BUDGET = ("budget_stopped", "已达到预算或单元数上限，可稍后继续")

        # Live progress: units committed inside a concurrent batch must bump
        # task["done"] immediately (not only when the group is drained), and
        # must never be counted twice by commit_group/finish_one.
        counted_ids: set[str] = set()
        last_live_tick = [0.0]

        def on_unit_committed(unit: Any) -> None:
            nonlocal failure_streak
            uid = str(getattr(unit, "unit_id", ""))
            with self._commit_lock:
                if uid in counted_ids:
                    return
                counted_ids.add(uid)
                task["done"] = int(task.get("done", 0) or 0) + 1
                failure_streak = 0
                now = time.monotonic()
                if now - last_live_tick[0] >= 0.8 or last_live_tick[0] == 0.0:
                    last_live_tick[0] = now
                    tick({"stage": "翻译正文", "model_role": "model",
                          "current_unit": uid,
                          "message": f"已完成第 {task['done']}/{len(targets)} 段"})

        def finish_one(unit: Any, payload: dict[str, Any],
                       index: int) -> tuple[str, str] | None:
            """Commit in source order; return a terminal state on fatal errors."""
            try:
                with self._commit_lock:
                    self._commit_unit(unit, payload)
                    self._put_unit_cache(unit)
                uid = str(getattr(unit, "unit_id", ""))
                if uid not in counted_ids:
                    counted_ids.add(uid)
                    task["done"] += 1
                task["notice"] = None  # transient hint clears once a unit succeeds
            except LLMCancelled:
                return CANCELLED
            except LLMQuotaError as exc:
                state = "quota_stopped" if exc.kind == "quota" else "rate_limited"
                notice({"kind": exc.kind, "message": str(exc), "retry_in": 0})
                return (state, str(exc))
            except Exception as exc:
                task["failures"] = (task.get("failures", [])
                                    + [{"unit_id": unit.unit_id, "error": str(exc)}])
            with self._commit_lock:
                self._save(unit=unit)
            tick({"stage": "翻译正文", "model_role": "model",
                  "current_unit": unit.unit_id,
                  "message": f"已完成第 {index + 1}/{len(targets)} 段"})
            return None

        def fatal(exc: BaseException) -> tuple[str, str]:
            if isinstance(exc, LLMCancelled):
                return CANCELLED
            if isinstance(exc, LLMQuotaError):
                state = "quota_stopped" if exc.kind == "quota" else "rate_limited"
                notice({"kind": exc.kind, "message": str(exc), "retry_in": 0})
                return (state, str(exc))
            raise exc  # handled by the caller's generic branch

        failure_streak = 0
        last_failure = ""

        def group_failed(group: dict[str, Any], exc: Exception) -> None:
            nonlocal failure_streak, last_failure
            # A per-unit format/policy rejection is not an outage: record it and
            # keep going without touching the circuit breaker.
            non_outage = (isinstance(exc, (ContentPolicyError, IntegrityViolationError))
                          or _is_non_outage_unit_error(str(exc)))
            if not non_outage:
                failure_streak += 1
                last_failure = str(exc)
            for unit in group["units"]:
                task["failures"] = (task.get("failures", [])
                                    + [{"unit_id": unit.unit_id, "error": str(exc)}])
            self._save()
            if non_outage:
                tick({"message": f"{len(group['units'])} 段因格式/策略校验未通过而跳过，继续后续单元"})
            else:
                tick({"message": f"{len(group['units'])} 段请求失败（连续 {failure_streak} 次），继续后续单元"})

        def too_many_failures() -> tuple[str, str] | None:
            if failure_streak < MAX_CONSECUTIVE_FAILURES:
                return None
            return ("failed",
                    f"连续 {failure_streak} 次模型请求失败，已自动暂停以免空跑整本书："
                    f"{last_failure[:200]}")

        def commit_group(res: dict[str, Any],
                         base: int) -> tuple[tuple[str, str] | None, int]:
            """Account shared requests once, then commit units in source order."""
            nonlocal failure_streak, last_failure
            committed_ids = set(res.get("committed_ids") or ())
            for r in res.get("shared_results") or []:
                self._account(r)
            stop: tuple[str, str] | None = None
            for j, (unit, payload) in enumerate(res["payloads"]):
                if cancel and cancel():
                    stop = CANCELLED
                    break
                if self._budget_reached(task["done"]):
                    stop = BUDGET
                    break
                if str(getattr(unit, "unit_id", "")) in committed_ids:
                    uid = str(getattr(unit, "unit_id", ""))
                    if uid not in counted_ids:
                        counted_ids.add(uid)
                        task["done"] += 1
                    task["notice"] = None
                    tick({"stage": "翻译正文", "model_role": "model",
                          "current_unit": unit.unit_id,
                          "message": f"已完成第 {base + j + 1}/{len(targets)} 段"})
                    failure_streak = 0
                    continue
                stop = finish_one(unit, payload, base + j)
                if stop:
                    break
                failure_streak = 0
            failed_units = list(res.get("failed_units") or [])
            for fu, err_msg in failed_units:
                task["failures"] = (task.get("failures", [])
                                    + [{"unit_id": fu.unit_id, "error": str(err_msg)}])
            if failed_units:
                with self._commit_lock:
                    self._save()
            # Any successful unit in this group proves the endpoint is healthy.
            if committed_ids or res.get("payloads"):
                failure_streak = 0
            elif failed_units:
                # Count ONE failure per group (not per failed unit) and only for
                # genuine request/network errors.
                real = [str(e) for _u, e in failed_units
                        if not _is_non_outage_unit_error(str(e))]
                if real:
                    failure_streak += 1
                    last_failure = real[0]
            return stop, base + len(res["payloads"]) + len(failed_units)

        dyn_max_segs = (batching.HARD_MAX_SEGS
                        if (getattr(self.settings, "pack_short_units", True)
                            and not script_only)
                        else 1)
        self._setup_routing(targets)
        controller = batch_runner.DynamicBatchController(
            targets,
            blocked=set(self.parallel_pairs),
            max_segs=dyn_max_segs,
            tier_of=((lambda u: self._tiers.get(str(u.unit_id), routing.STRONG))
                     if self._tiers else None),
        )

        try:
            if concurrency == 1:
                # Even a strictly serial run packs short units dynamically: it
                # saves whole round-trips, scales 8000->12000, and bisects on failures.
                base = 0
                while controller.has_pending():
                    if cancel and cancel():
                        terminal = CANCELLED
                        break
                    if self._budget_reached(task["done"]):
                        terminal = BUDGET
                        break
                    group = controller.next_batch()
                    if not group or not group.get("units"):
                        continue
                    first_unit = group["units"][0]
                    tick({"stage": "翻译正文", "model_role": "model",
                          "current_unit": first_unit.unit_id,
                          "message": f"正在翻译第 {base + 1}/{len(targets)} 段"
                                     + ("（短段合并）" if group["kind"] == "batch" else "")})
                    try:
                        res = self._fetch_group(
                            group, allow_samples=True,
                            controller=controller, local_bisect=False,
                            on_unit_committed=on_unit_committed,
                        )
                    except (LLMCancelled, LLMQuotaError) as exc:
                        terminal = fatal(exc)
                        break
                    except Exception as exc:
                        group_failed(group, exc)
                        base += len(group["units"])
                        terminal = too_many_failures()
                        if terminal:
                            break
                        continue
                    terminal, base = commit_group(res, base)
                    if terminal:
                        break
            else:
                # Pull dynamic batches on demand up to concurrency slots, while
                # ALWAYS committing in source order so first-occurrence annotations
                # and manuscript ordering stay deterministic.
                from collections import deque
                from concurrent.futures import ThreadPoolExecutor

                def make_pool(n: int) -> Any:
                    return ThreadPoolExecutor(max_workers=n)

                effective = concurrency
                pool: Any = make_pool(effective)
                last_429 = self._rate_limit_events()
                clean_batches = 0
                base = 0
                committed_since_adapt = 0
                in_flight: deque[tuple[dict[str, Any], Any]] = deque()
                window_cap = max(1, effective)
                try:
                    while controller.has_pending() and len(in_flight) < window_cap:
                        if (cancel and cancel()) or self._budget_reached(task["done"]):
                            break
                        g = controller.next_batch()
                        if not g or not g.get("units"):
                            continue
                        in_flight.append((g, pool.submit(
                            self._fetch_group, g, False, controller, True,
                            on_unit_committed,
                        )))
                    if in_flight:
                        tick({"stage": "翻译正文", "model_role": "model",
                              "current_unit": in_flight[0][0]["units"][0].unit_id,
                              "message": f"并行翻译中（并发 {effective}，滑动窗口 {len(in_flight)} 组）"})

                    while in_flight:
                        if cancel and cancel():
                            terminal = CANCELLED
                            break
                        if self._budget_reached(task["done"]):
                            terminal = BUDGET
                            break
                        group, fut = in_flight.popleft()
                        try:
                            res = fut.result()
                        except (LLMCancelled, LLMQuotaError) as exc:
                            terminal = fatal(exc)
                            break
                        except Exception as exc:
                            group_failed(group, exc)
                            base += len(group["units"])
                            terminal = too_many_failures()
                            if terminal:
                                break
                        else:
                            terminal, base = commit_group(res, base)
                            if terminal:
                                break
                        committed_since_adapt += 1
                        while controller.has_pending() and len(in_flight) < window_cap:
                            if (cancel and cancel()) or self._budget_reached(task["done"]):
                                break
                            g = controller.next_batch()
                            if not g or not g.get("units"):
                                continue
                            in_flight.append((g, pool.submit(
                                self._fetch_group, g, False, controller, True,
                                on_unit_committed,
                            )))
                        if committed_since_adapt >= 24 or not in_flight:
                            committed_since_adapt = 0
                            # ---- adaptive 429 step-down / gentle recovery ----
                            now_429 = self._rate_limit_events()
                            if now_429 > last_429 and effective > 1:
                                effective -= 1
                                self._concurrency_drops += 1
                                clean_batches = 0
                                notice({"kind": "speed", "retry_in": 0,
                                        "message": f"检测到 {now_429 - last_429} 次限流，"
                                                   f"并发已自动降到 {effective}；已取回译文不受影响"})
                            elif now_429 == last_429:
                                clean_batches += 1
                                if clean_batches >= 8 and effective < concurrency:
                                    effective += 1
                                    self._concurrency_recoveries += 1
                                    clean_batches = 0
                            last_429 = now_429
                            self._concurrency_effective = effective
                            window_cap = max(1, effective)
                finally:
                    # Drop queued work, interrupt in-flight requests on cancel,
                    # and WAIT for running workers: they commit units into
                    # self.ms via on_commit_unit, so flushing while they run
                    # could serialize a half-mutated manuscript.
                    if terminal == CANCELLED or (cancel and cancel()):
                        for _ad in [self.adapter, *self._fallback_adapters.values()]:
                            try:
                                _ad.abort()
                            except Exception:
                                pass
                    pool.shutdown(wait=True, cancel_futures=True)
        finally:
            with self._commit_lock:
                self._flush()
            unit_cache.flush()

        if terminal:
            task["state"], task["message"] = terminal
        else:
            task["state"] = "done_with_errors" if task.get("failures") else "done"
            task["message"] = "整书翻译完成" if not task.get("failures") else "完成，但有部分单元失败（见报告）"
            left = sum(1 for u in self.ms.all_units()
                       if u.status == "translated" and u.translation
                       and self._is_untranslated(u, u.translation))
            task["untranslated_left"] = left
            if left:
                task["message"] += f"；{left} 段仍像是原文，请在质检报告里核对"
        task["untranslated_retries"] = self._copy_retries
        task["finished_at"] = datetime.now().isoformat(timespec="seconds")
        task["usage"] = self._usage_stats(task, started, baseline)
        task["policy_blocked_count"] = len(self._policy_blocked)
        task["fallback_model_hits"] = self._fallback_model_hits
        task["tier_routing"] = self._routing_report()
        self._save(force=True)
        facts.programmatic(self.ms, self.ms.book_id,
                           int(outline.load(self.ms.book_id).get("version", 0)))
        report = qa.run_checks(self.ms, self.items)
        report["policy_blocked_count"] = len(self._policy_blocked)
        report["fallback_model_hits"] = self._fallback_model_hits
        report["tier_routing"] = self._routing_report()
        diagnostics = self._speed_report(started)
        report["speed_diagnostics"] = diagnostics
        if self._preprocess_stats:
            report["preprocess_stats"] = dict(self._preprocess_stats)
            task["preprocess_stats"] = dict(self._preprocess_stats)
        task["speed_bottleneck"] = diagnostics["bottleneck"]
        report["last_run"] = {
            "state": task["state"], "done": task["done"], "total": task["total"],
            "started_at": task["started_at"], "finished_at": task["finished_at"],
            "elapsed_sec": task["usage"]["elapsed_sec"],
            "elapsed_text": task["usage"]["elapsed_text"],
            "usage": task["usage"],
            "speed_bottleneck": diagnostics["bottleneck"],
        }
        store.save_json(store.p_report(self.ms.book_id), report)
        store.save_task(self.ms.book_id, task)
        if progress:
            progress(task)
        return task

    def _tick(self, task: dict[str, Any], update: dict[str, Any], progress: Progress | None) -> None:
        task.update(update)
        task["updated_at"] = datetime.now().isoformat(timespec="seconds")
        store.save_task(self.ms.book_id, task)
        if progress:
            progress(task)

    # ---------- feedback loop ----------

    def _locate_unit(self, fb: FeedbackRequest) -> Any:
        if fb.unit_id:
            u = self.ms.unit(fb.unit_id)
            if u:
                return u
        needle = fb.selected_text.strip()[:80]
        if needle:
            for u in self.ms.all_units():
                if needle in u.translation_plain() or needle in u.source_plain():
                    return u
        return None

    def _scope_units(self, fb: FeedbackRequest, unit: Any) -> list[Any]:
        if unit is None:
            return []
        if fb.scope == "unit":
            return [unit]
        if fb.scope == "chapter":
            return [u for u in self.ms.all_units() if u.doc_id == unit.doc_id]
        if fb.scope == "term":
            needle = fb.selected_text.strip()[:60]
            return [u for u in self.ms.all_units()
                    if needle and (needle in u.source_plain() or needle in u.translation_plain())]
        return [u for u in self.ms.all_units() if u.translation is not None]

    def create_revision(self, fb: FeedbackRequest) -> dict[str, Any]:
        fn_mode = footnotes.is_footnote_alignment_feedback(fb.comment)
        unit = self._locate_unit(fb)
        if unit is None and not (fn_mode and fb.scope == "book"):
            raise ValueError("无法定位所选文本对应的单元，请直接在阅读界面选中该段")
        if fn_mode:
            return self._create_footnote_revision(fb, unit)
        self.adapter.notice = self._collect_notice
        targets = self._scope_units(fb, unit)
        limit = 1 if fb.scope == "unit" else (20 if fb.scope in {"chapter", "term"} else 50)
        selected = targets[:limit]
        proposals: dict[str, str] = {}
        errors: list[dict[str, str]] = []
        for u in selected:
            try:
                proposals[u.unit_id] = self.translate_unit(u, fb.comment)
            except Exception as exc:
                errors.append({"unit_id": u.unit_id, "error": str(exc)})
        rev = {
            "revision_id": datetime.now().strftime("%Y%m%d-%H%M%S-%f"),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "feedback": fb.dict(),
            "located_unit": unit.unit_id,
            "target_count": len(targets),
            "proposal_count": len(proposals),
            "truncated": len(targets) > limit,
            "proposals": proposals,
            "errors": errors,
            "applied": False,
        }
        path = store.p_revisions(self.ms.book_id)
        all_revs = store.read_json(path, [])
        all_revs.append(rev)
        store.save_json(path, all_revs)
        return {
            "revision_id": rev["revision_id"], "located_unit": unit.unit_id,
            "target_count": len(targets), "proposal_count": len(proposals),
            "truncated": rev["truncated"], "errors": errors, "applied": False,
            "notice": self.notices[-1] if self.notices else None,
            "samples": [{"index": n + 1, "translation": re.sub(r"⟦\d+⟧", "", text)[:300]}
                        for n, (uid, text) in enumerate(list(proposals.items())[:5])],
        }

    # ---------- footnote marker realignment (book-wide revision) ----------

    FOOTNOTE_LLM_CAP = 200

    def _create_footnote_revision(self, fb: FeedbackRequest, unit: Any) -> dict[str, Any]:
        """Book/chapter/term/unit-wide repair of misplaced footnote markers.

        Two tiers, cheapest first: a local exact anchor alignment (0 tokens) for
        paragraphs that still carry the labels inline, then a model re-alignment
        for paragraphs whose labels were all piled at the end. The 50-unit cap
        of ordinary feedback does not apply: a whole-book scan must reach every
        broken paragraph.
        """
        self.adapter.notice = self._collect_notice
        # ``_scope_units`` bails out on ``unit is None``; a book-wide repair has
        # no located unit, so scan every translated unit directly.
        if fb.scope == "book" or unit is None:
            scope_units = [u for u in self.ms.all_units() if u.translation is not None]
        else:
            scope_units = self._scope_units(fb, unit)
        targets = [u for u in scope_units
                   if u.translation is not None
                   and footnotes.detect_misplaced_footnotes(u)]
        proposals: dict[str, str] = {}
        errors: list[dict[str, str]] = []
        anchor_fixed = 0
        llm_fixed = 0
        llm_cap = self.FOOTNOTE_LLM_CAP
        llm_calls = 0
        for u in targets:
            aligned, ok = footnotes.align_text_by_footnote_anchors(
                u, u.translation_plain())
            if ok:
                # Probe on a throwaway copy: the live unit is only touched by
                # accept_revision, never by a dry run.
                probe = copy.copy(u)
                probe.translation = aligned
                probe.downgraded = False
                if footnotes.detect_misplaced_footnotes(probe) is None:
                    proposals[u.unit_id] = aligned
                    anchor_fixed += 1
                    continue
            if llm_calls >= llm_cap:
                continue
            llm_calls += 1
            try:
                proposals[u.unit_id] = self.translate_unit(
                    u, footnotes.build_footnote_realign_instruction(u, fb.comment))
                llm_fixed += 1
            except Exception as exc:
                errors.append({"unit_id": u.unit_id, "error": str(exc)})
        located = unit.unit_id if unit else (targets[0].unit_id if targets else "")
        if not targets:
            return {
                "revision_id": "", "located_unit": located,
                "target_count": 0, "proposal_count": 0, "truncated": False,
                "errors": [], "applied": False, "samples": [],
                "notice": {"message": "已扫描所选范围，未发现注释标记错位或堆在段末的段落。"},
            }
        rev = {
            "revision_id": datetime.now().strftime("%Y%m%d-%H%M%S-%f"),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "feedback": fb.dict(),
            "located_unit": located,
            "target_count": len(targets),
            "proposal_count": len(proposals),
            "truncated": False,
            "proposals": proposals,
            "errors": errors,
            "applied": False,
            "footnote_mode": True,
            "anchor_fixed": anchor_fixed,
            "llm_fixed": llm_fixed,
        }
        path = store.p_revisions(self.ms.book_id)
        all_revs = store.read_json(path, [])
        all_revs.append(rev)
        store.save_json(path, all_revs)
        return {
            "revision_id": rev["revision_id"], "located_unit": located,
            "target_count": len(targets), "proposal_count": len(proposals),
            "truncated": False, "errors": errors, "applied": False,
            "anchor_fixed": anchor_fixed, "llm_fixed": llm_fixed,
            "notice": {"message": (
                f"注释位置扫描完成：发现 {len(targets)} 处错位"
                f"（本地精确归位 {anchor_fixed} 处，模型重对齐 {llm_fixed} 处），"
                "点击「接受修订」即可应用。")},
            "samples": [{"index": n + 1, "translation": re.sub(r"⟦\d+⟧", "", text)[:300]}
                        for n, (uid, text) in enumerate(list(proposals.items())[:5])],
        }

    def accept_revision(self, revision_id: str, accept: bool = True) -> dict[str, Any]:
        revs: list[dict[str, Any]] = store.read_json(store.p_revisions(self.ms.book_id), [])
        rev = next((r for r in revs if r["revision_id"] == revision_id), None)
        if rev is None:
            raise FileNotFoundError("修订记录不存在")
        if rev.get("applied"):
            return {"revision_id": revision_id, "applied": True, "changed": 0, "note": "已应用过"}
        if accept:
            store.snapshot(self.ms, f"revision {revision_id}")
            for uid, text in rev.get("proposals", {}).items():
                u = self.ms.unit(uid)
                if u:
                    u.translation = text
                    u.status = "translated"
                    # A proposal that restores every ⟦n⟧ marker is no longer a
                    # degraded paragraph; keep the flag honest for QA/export.
                    if rules.validate_markers(u, text):
                        u.downgraded = False
            self._save(force=True)
        rev["applied"] = accept
        store.save_json(store.p_revisions(self.ms.book_id), revs)
        sync: dict[str, Any] = {}
        if accept:
            fb = rev.get("feedback") or {}
            if fb.get("sync_glossary"):
                sync = self._sync_feedback_glossary(fb)
        updates: dict[str, str] = {}
        if accept:
            for uid in rev.get("proposals", {}):
                u = self.ms.unit(uid)
                if u is not None:
                    updates[uid] = u.translation_plain()
        return {"revision_id": revision_id, "applied": accept,
                "changed": len(rev.get("proposals", {})) if accept else 0,
                "updates": updates, "glossary_sync": sync}

    def _sync_feedback_glossary(self, fb: dict[str, Any]) -> dict[str, Any]:
        """Apply an explicit "change this term/name everywhere" request."""
        source = str(fb.get("glossary_source", "") or "").strip()
        target = str(fb.get("glossary_target", "") or "").strip()
        kind = str(fb.get("glossary_kind", "term") or "term")
        if not source or not target:
            return {"ok": False, "note": "未填写原文词和统一译名"}
        if kind == "name":
            names.set_items(self.ms.book_id, [{
                "source": source, "target": target, "status": names.STATUS_LOCKED,
            }])
            return {"ok": True, "kind": "name", "source": source, "target": target}
        data = termbook.load(self.ms.book_id)
        items = data.setdefault("items", [])
        hit = None
        for it in items:
            if str(it.get("source", "")).strip().casefold() == source.casefold():
                hit = it
                break
        if hit is not None:
            termbook.set_items(self.ms.book_id, self.ms, {
                "items": [{"id": hit.get("id", ""), "target": target}],
            })
            return {"ok": True, "kind": "term", "source": source, "target": target,
                    "id": hit.get("id", "")}
        item_id = "manual-" + str(int(time.time() * 1000))
        items.append({
            "id": item_id, "source": source, "target": target,
            "status": "locked", "origin": "human", "confidence": "high",
            "evidence": "预览修改意见要求全书统一", "note": "",
        })
        termbook.save(self.ms.book_id, data)
        return {"ok": True, "kind": "term", "source": source, "target": target,
                "id": item_id}

    # ---------- export / re-import ----------

    def export(self, filename: str = "", include_image_appendix: bool = True,
               target_format: str = "", translator_info: str = "",
               progress_cb: Callable[[str, str, int], None] | None = None) -> dict[str, Any]:
        fmt = self.ms.source_format or "epub"
        ext = formats.output_extension(self.ms)
        stem = Path(filename).stem if filename else f"{self.ms.title[:40] or 'book'}_zh"
        name = re.sub(r"[^\w\u4e00-\u9fff.\-]", "_", stem)[:80] + ext
        out = config.export_root() / self.ms.book_id / name

        # Images are EPUB-only for now. Confirmed translator notes are written
        # into every supported container; warn if a future format cannot.
        image_records = (store.load_images(self.ms.book_id)
                         if formats.supports_images(fmt) else [])
        all_notes = facts.annotated_notes(self.ms.book_id)
        notes = all_notes if formats.supports_translator_notes(fmt) else {}
        skipped_notes = len(all_notes) - len(notes)

        # Stage 2: the concordance is appended only after an explicit human
        # decision. "Undecided" never silently produces an appendix.
        decision = termbook.appendix_decision(self.ms.book_id)
        all_rows = termbook.appendix_rows(self.ms.book_id)
        rows = (all_rows if decision == termbook.APPENDIX_KEEP
                and formats.supports_termbook_appendix(fmt) else [])

        if progress_cb is not None:
            progress_cb("building", "正在生成电子书文件…", 20)
        path, build_report = formats.build(
            self.ms, out, Path(self.ms.source_epub),
            images=image_records, include_image_appendix=include_image_appendix,
            translator_notes=notes, termbook_rows=rows or None,
            translator_info=translator_info,
        )
        if progress_cb is not None:
            progress_cb("verifying", "正在校验电子书结构…", 55)
        verify = formats.verify(path, self.ms)
        if progress_cb is not None:
            progress_cb("checking_qa", "正在生成全书质检报告…", 75)
        report = qa.run_checks(self.ms, self.items, build_report, verify,
                               images=image_records,
                               outline_data=outline.load(self.ms.book_id),
                               facts_data=facts.load(self.ms.book_id),
                               translator_notes=notes)
        previous = store.read_json(store.p_report(self.ms.book_id), {})
        if previous.get("last_run"):
            report["last_run"] = previous["last_run"]
        # Export regenerates the QA report; keep the speed explanation so the
        # user can still see why the preceding run was slow.
        if previous.get("speed_diagnostics"):
            report["speed_diagnostics"] = previous["speed_diagnostics"]
        report["build"] = build_report
        report["verify"] = verify
        report["export_path"] = str(path)
        report["format"] = fmt
        report["format_label"] = formats.info(fmt)["label"]
        report["export_extension"] = ext
        report["download_path"] = str(path)
        report["download_label"] = formats.info(fmt)["label"]
        report["download_extension"] = ext
        report["primary_format"] = fmt
        report["primary_export_path"] = str(path)
        requested = str(target_format or "").strip().lower()
        if requested and requested != fmt:
            from . import calibre  # deferred: optional integration
            if progress_cb is not None:
                progress_cb("converting", "正在转换目标格式…", 90)
            conv = calibre.convert(path, requested)
            report["download_path"] = str(conv["path"])
            report["download_label"] = str(conv.get("label", requested))
            report["download_extension"] = Path(str(conv["path"])).suffix.lower()
            report["format"] = requested
            report["format_label"] = str(conv.get("label", requested))
            report["export_extension"] = report["download_extension"]
            report["conversion"] = {
                k: conv.get(k) for k in ("target", "label", "path", "filename",
                                         "size", "warning", "note", "source")}
            if conv.get("warning"):
                report["warning"] = ((report.get("warning") or "") + " " +
                                     str(conv["warning"])).strip()
        report["translator_notes_skipped"] = skipped_notes
        report["termbook"] = {
            "appendix": decision, "rows": len(all_rows),
            "written": len(rows), "decided": decision != termbook.APPENDIX_PENDING,
            "in_export": bool(verify.get("termbook_appendix")
                              or build_report.get("termbook_appendix")),
        }
        if report["missing_units"]:
            report["warning"] = ("尚有 " + str(len(report["missing_units"])) +
                                 " 个单元未翻译，本次导出不是完整译本，请勿标记为完成。")
        elif not report["ok"]:
            report["warning"] = "结构校验未通过，请查看报告中的问题项，暂不要作为成书使用。"
        if skipped_notes:
            report["warning"] = ((report.get("warning") or "") +
                                 f" 已确认的 {skipped_notes} 条译者注未写入："
                                 f"{formats.info(fmt)['label']} 暂不支持独立译者注。").strip()
        if decision == termbook.APPENDIX_PENDING and all_rows:
            report["warning"] = ((report.get("warning") or "") +
                                 " 尚未决定是否保留术语对照表，本次导出未在书末写入；"
                                 "可在「术语对照表」页明确选择保留或不保留。").strip()
        self._calibre_after_export(path, report)
        if progress_cb is not None:
            progress_cb("saving", "正在保存报告与缓存…", 95)
        store.save_json(store.p_report(self.ms.book_id), report)
        store.save_manuscript(self.ms)
        return report

    def _calibre_after_export(self, path: Path, report: dict[str, Any]) -> None:
        """Optional derived formats. The primary export is never overwritten."""
        from . import calibre  # deferred: optional integration
        state = calibre.probe()
        targets: list[str] = []
        chosen = self.settings.calibre_target
        origin = str((self.ms.layout or {}).get("input_format", ""))
        if origin in ("mobi", "azw3"):
            # A MOBI/AZW3 book should also come back in its own container.
            targets.append(origin)
        info: dict[str, Any] = {
            "installed": state["installed"], "message": state["message"],
            "source": state["source"], "auto_enabled": self.settings.calibre_auto_convert,
            "requested": chosen, "targets": targets, "items": [], "errors": [],
        }
        if not state["installed"]:
            if targets:
                info["errors"].append("本机未找到 Calibre，已跳过自动转换；主导出文件不受影响。")
                report["warning"] = ((report.get("warning") or "") +
                                     " 未找到 Calibre，本次未生成额外格式；可手动填写安装目录后重新导出。").strip()
            report["calibre"] = info
            return
        stem = Path(path).stem
        folder = Path(path).parent
        for target in targets:
            try:
                suffix = calibre.target_suffix(target)
                dest = folder / f"{stem}_{target}{suffix}"
                item = calibre.convert(path, target, dest)
                info["items"].append(item)
            except Exception as exc:
                info["errors"].append(f"{target}：{exc}")
        if info["items"]:
            store.save_json(store.p_derived(self.ms.book_id),
                            {"at": datetime.now().isoformat(timespec="seconds"),
                             "primary": str(path), "items": info["items"]})
        report["derived"] = info["items"]
        if info["errors"]:
            report["warning"] = ((report.get("warning") or "") +
                                 " Calibre 转换提示：" + "；".join(info["errors"][:2])).strip()
        if self.settings.calibre_open_after:
            try:
                calibre.open_in_viewer(path)
                info["opened"] = True
            except Exception as exc:
                info["errors"].append(f"打开阅读器失败：{exc}")
        info["errors"] = info["errors"][:5]
        report["calibre"] = info

    def sync_external(self, path: Path) -> dict[str, Any]:
        """Re-read a generated file; bring externally edited text back as locked units."""
        data = formats.read_exported_units(Path(path))
        segments: dict[str, list[str]] = data.get("segments", {}) or {}
        changed: list[str] = []
        matched = 0
        for uid, text in data.get("units", {}).items():
            u = self.ms.unit(uid)
            if u is None:
                continue
            matched += 1
            if text.strip() == u.translation_plain().strip():
                continue
            per_slot = segments.get(uid)
            if isinstance(per_slot, list) and len(per_slot) == len(u.slots):
                # Plain formats expose the exact per-slot text, so a multi-line
                # paragraph keeps its layout instead of collapsing into slot 0.
                parts = [f"⟦{s.index}⟧" + (s.original if s.locked else val)
                         for s, val in zip(u.slots, per_slot)]
                u.downgraded = False
            else:
                first = True
                parts = []
                for s in u.slots:
                    if s.locked:
                        body = s.original
                    elif first:
                        body, first = text, False
                    else:
                        body = ""
                    parts.append(f"⟦{s.index}⟧{body}")
                u.downgraded = sum(1 for s in u.slots if not s.locked) > 1
            u.translation = "".join(parts)
            u.status = "locked"
            changed.append(uid)
        if changed:
            store.snapshot(self.ms, "external edits from exported EPUB")
            self._save(force=True)
        # Image appendix text can also be edited externally; bring it back.
        image_edits: list[str] = []
        appendix = formats.read_image_appendix(Path(path))
        if appendix:
            records = store.load_images(self.ms.book_id)
            for r in records:
                item = appendix.get(r["image_id"])
                if not item:
                    continue
                if (item["original_text"] != r.get("original_text", "")
                        or item["translation"] != r.get("translation", "")):
                    r["original_text"] = item["original_text"]
                    r["translation"] = item["translation"]
                    r["status"] = "translated" if item["translation"].strip() else "pending"
                    r["manual"] = True
                    image_edits.append(r["image_id"])
            if image_edits:
                store.save_images(self.ms.book_id, records)
        note = ("外部编辑已按单元锁定；多内联标签单元可能降级为单槽位，可在界面继续提出修改意见。"
                if changed else "导出文件与当前项目一致，无需改动。")
        if image_edits:
            note += f" 另有 {len(image_edits)} 张图片的译文从附录同步回来。"
        return {
            "book_id": self.ms.book_id, "has_marker": data.get("has_marker", False),
            "matched_units": matched, "external_edits": changed[:50],
            "external_edit_count": len(changed),
            "image_edit_count": len(image_edits), "image_edits": image_edits[:50],
            "note": note,
        }


def import_book(source: Path) -> tuple[Manuscript, dict[str, Any]]:
    """Create or reopen a local project from any supported source format."""
    source = Path(source)
    fmt = formats.detect(source)
    if not fmt:
        raise ValueError(f"不支持的文件格式：{source.suffix or '(无扩展名)'}；"
                         f"目前支持 {', '.join(formats.supported_suffixes())}")
    ms, report = formats.parse(source)
    # epub_io's own report did not carry the legacy "format" key; normalise it
    # so the import API answers identically for every container.
    report["format"] = fmt
    existing = report.get("existing_book_id", "")
    book_id = existing or store.new_book_id(source)
    ms.book_id = book_id
    ext = source.suffix.lower()
    original = store.p_original(book_id, ext)
    ms.source_epub = str(original)
    store.create_project(source, book_id, ext)
    # Text containers reference images by relative path. Copy those assets into
    # the private project so export / image preview keep working even if the
    # original folder is moved; the source file itself is never modified.
    if fmt in ("html", "txt", "md"):
        for asset in source.parent.iterdir():
            if (asset.is_file() and asset.suffix.lower() in image_mod.IMAGE_EXTS
                    and not (store.project_dir(book_id) / asset.name).exists()):
                shutil.copy2(asset, store.project_dir(book_id) / asset.name)
    if store.p_manuscript(book_id).exists() and existing:
        # Re-import of our own export: keep translated project, do not overwrite it.
        return store.load_manuscript(book_id), {"reused_project": True, **report}

    # Stage 3 containers are parsed through a normalised intermediate. Keep a
    # private copy inside the project so export re-scans exactly the file the
    # units were built from, even if the shared intermediate cache is cleared.
    origin = str((ms.layout or {}).get("origin_format", "")) or fmt
    intermediate = str(report.get("intermediate_path", "") or "")
    if origin in ("pdf", "mobi", "azw3") and intermediate and Path(intermediate).is_file():
        target_ext = ".md" if origin == "pdf" else ".epub"
        local = store.project_dir(book_id) / ("source" + target_ext)
        shutil.copy2(intermediate, local)
        ms.source_epub = str(local)
        ms.source_format = "md" if origin == "pdf" else "epub"
        ms.layout["original_container"] = str(original)
        ms.layout["input_format"] = origin
        report["output_format"] = ms.source_format
        report["output_extension"] = target_ext
        if origin == "pdf":
            store.save_json(store.p_pdf_quality(book_id),
                            report.get("pdf_quality") or {})
    defaults = store.default_settings()
    # Advisory only: never silently override the source language the user picks.
    sample = " ".join(u.source_plain() for u in ms.all_units()[:120])[:20000]
    detection = languages.detect(sample)
    report["language_detection"] = detection
    ms.source_language = defaults.source_language
    store.save_settings(book_id, defaults)
    store.save_manuscript(ms)
    if formats.supports_images(ms.source_format):
        image_mod.scan_for_book(ms, Path(ms.source_epub))
    else:
        # Non-EPUB containers have no embedded image inventory; keep the tab empty.
        store.save_images(book_id, [])
    report["images"] = len(store.load_images(book_id))
    store.save_json(store.p_report(book_id), qa.run_checks(ms, glossary.entries(defaults)))
    return ms, {"reused_project": False, **report}
