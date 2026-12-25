"""Request / response shapes for the local API."""
from __future__ import annotations

import os
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, validator

_IS_MOBILE = os.environ.get("ET_MOBILE") == "1"

# ---------------------------------------------------------------------------
# Contract v1 §1.2 — language codes & syntax mode
#
# The 12 first-class built-in languages (bidirectional source & target) plus
# arbitrary valid custom BCP-47 tags. Normalisation is done here with a pure
# regex/dict helper so importing this module never pulls in ``app.languages``
# (which would risk a circular import); ``app.languages`` is only consulted
# lazily, inside a validator, as a best-effort cross-check.
# ---------------------------------------------------------------------------

BUILTIN_LANGUAGES: tuple[str, ...] = (
    "zh-Hans", "zh-Hant", "zh-TW", "zh-HK",
    "en", "ja", "ko", "fr", "de", "es", "it", "ru",
)
CHINESE_VARIANTS: tuple[str, ...] = ("zh-Hans", "zh-Hant", "zh-TW", "zh-HK")
# Legacy 7-language source list, kept for reference/backward compatibility.
LEGACY_SOURCE_LANGUAGES: tuple[str, ...] = ("en", "fr", "de", "ru", "ja", "it", "es")

DEFAULT_SOURCE_LANGUAGE = "en"
DEFAULT_TARGET_LANGUAGE = "zh-Hans"
DEFAULT_UI_LANGUAGE = "zh-Hans"

# BCP-47 shape: 2-3 letter primary subtag + optional alphanumeric subtags.
_BCP47_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
# Anything that is not a letter/digit/hyphen (control chars, spaces, …).
_BAD_CODE_RE = re.compile(r"[^A-Za-z0-9-]")

# Case-insensitive aliases -> canonical built-in code.
_LANGUAGE_ALIASES: dict[str, str] = {
    "zh": "zh-Hans",
    "zh-cn": "zh-Hans",
    "zh_cn": "zh-Hans",
    "zh-sg": "zh-Hans",
    "zh-sg-hans": "zh-Hans",
    "zh-hans": "zh-Hans",
    "zh-hans-cn": "zh-Hans",
    "zh-hant": "zh-Hant",
    "zh-hant-tw": "zh-TW",
    "zh-tw": "zh-TW",
    "zh_tw": "zh-TW",
    "zh-hk": "zh-HK",
    "zh_hk": "zh-HK",
    "zh-mo": "zh-HK",
    "zh-hant-hk": "zh-HK",
    "en": "en", "en-us": "en", "en-gb": "en", "en_us": "en", "en_gb": "en",
    "ja": "ja", "ja-jp": "ja", "jp": "ja",
    "ko": "ko", "ko-kr": "ko", "kr": "ko",
    "fr": "fr", "fr-fr": "fr",
    "de": "de", "de-de": "de",
    "es": "es", "es-es": "es",
    "it": "it", "it-it": "it",
    "ru": "ru", "ru-ru": "ru",
}

# Canonical casing for the built-ins (and the common custom tags we know).
_CANONICAL_CASE: dict[str, str] = {code.lower(): code for code in BUILTIN_LANGUAGES}
_CANONICAL_CASE.update({
    "pt-br": "pt-BR", "pt-pt": "pt-PT", "ar": "ar", "nl": "nl", "vi": "vi",
    "pl": "pl", "tr": "tr", "th": "th", "id": "id", "uk": "uk", "he": "he",
    "fa": "fa", "ur": "ur", "hi": "hi", "sv": "sv", "da": "da", "fi": "fi",
    "no": "no", "cs": "cs", "el": "el", "hu": "hu", "ro": "ro", "bg": "bg",
})


def _canonical_case(tag: str) -> str:
    """Return ``tag`` with conventional BCP-47 casing (``pt-br`` -> ``pt-BR``)."""
    known = _CANONICAL_CASE.get(tag.lower())
    if known:
        return known
    parts = tag.split("-")
    out = [parts[0].lower()]
    for part in parts[1:]:
        if len(part) == 4 and part.isalpha():
            out.append(part.capitalize())      # script subtag: Hans, Hant, Latn
        elif len(part) == 2 and part.isalpha():
            out.append(part.upper())           # region subtag: TW, HK, BR
        else:
            out.append(part.lower())
    return "-".join(out)


def normalize_language_code(
    lang: Any,
    *,
    allow_auto: bool = False,
    allow_custom: bool = True,
    default: str = DEFAULT_SOURCE_LANGUAGE,
) -> str:
    """Normalise a language code without importing ``app.languages``.

    * case-insensitive aliases (``zh-cn`` -> ``zh-Hans``, ``zh-tw`` -> ``zh-TW``,
      ``zh-hk`` -> ``zh-HK``, ``zh-hant`` -> ``zh-Hant``, ``zh`` -> ``zh-Hans``)
    * ``"auto"`` is returned as ``"auto"`` only when ``allow_auto`` is true
    * valid custom BCP-47 tags are returned with canonical casing
    * anything else (empty, control chars, malformed) falls back to ``default``
    """
    if lang is None:
        return default
    raw = str(lang).strip()
    if not raw:
        return default
    if _BAD_CODE_RE.search(raw):
        return default
    key = raw.lower()
    if key == "auto":
        return "auto" if allow_auto else default
    alias = _LANGUAGE_ALIASES.get(key)
    if alias:
        return alias
    if not allow_custom:
        return default
    # Underscore-separated tags (zh_tw, zh_hk, en_us) are aliases, not BCP-47.
    tag = raw.replace("_", "-")
    if not _BCP47_RE.match(tag):
        return default
    return _canonical_case(tag)


def _languages_module_normalize(code: str) -> str:
    """Best-effort cross-check against ``app.languages`` (lazy import).

    ``app.languages`` is only consulted for codes this module does not already
    know (i.e. custom BCP-47 tags), and only when it advertises the Contract v1
    ``BUILTIN_LANGUAGES`` tuple — an older ``languages.py`` that still collapses
    everything to ``"en"`` must never override the local normalisation.

    Never raises: a missing/older ``app.languages`` (or a circular import at
    call time) simply leaves the locally normalised code untouched.
    """
    if code in BUILTIN_LANGUAGES or code == "auto":
        return code
    try:  # pragma: no cover - depends on the surrounding app package
        from app import languages as _languages  # noqa: PLC0415 (lazy on purpose)

        if not hasattr(_languages, "BUILTIN_LANGUAGES"):
            return code
        fn = getattr(_languages, "normalize_code", None)
        if callable(fn):
            try:
                out = fn(code, allow_custom=True, allow_auto=False)
            except TypeError:
                out = fn(code)
            if isinstance(out, str) and out:
                return out
    except Exception:
        pass
    return code


def normalize_source_language(lang: Any) -> str:
    """Source language: built-ins, ``"auto"`` or a valid custom BCP-47 tag."""
    code = normalize_language_code(lang, allow_auto=True, allow_custom=True,
                                   default=DEFAULT_SOURCE_LANGUAGE)
    if code == "auto":
        return code
    return _languages_module_normalize(code)


def normalize_target_language(lang: Any) -> str:
    """Target language: built-ins or a valid custom BCP-47 tag; ``"auto"`` is rejected."""
    code = normalize_language_code(lang, allow_auto=False, allow_custom=True,
                                   default=DEFAULT_TARGET_LANGUAGE)
    return _languages_module_normalize(code)


def normalize_ui_language(lang: Any) -> str:
    """UI/meta language: same rules as the target language."""
    return normalize_target_language(lang)


# ---- syntax mode (Contract v1 §1.2) ---------------------------------------

SYNTAX_MODES: tuple[str, ...] = (
    "target_idiomatic", "source_faithful", "chinese", "source",
)
DEFAULT_SYNTAX_MODE = "target_idiomatic"
# Legacy values stay accepted and map cleanly onto the new names.
SYNTAX_MODE_ALIASES: dict[str, str] = {
    "chinese": "target_idiomatic",
    "source": "source_faithful",
}


def normalize_syntax_mode(mode: Any) -> str:
    """Map legacy ``"chinese"``/``"source"`` onto the Contract v1 names."""
    if mode is None:
        return DEFAULT_SYNTAX_MODE
    key = str(mode).strip().lower()
    if not key:
        return DEFAULT_SYNTAX_MODE
    return SYNTAX_MODE_ALIASES.get(key, key)


def is_idiomatic_syntax(mode: str) -> bool:
    """True when ``mode`` asks for target-idiomatic (Chinese-style) syntax."""
    return normalize_syntax_mode(mode) == "target_idiomatic"


# ---- script conversion (Contract v1 §1.2) ---------------------------------

SCRIPT_CONVERT_MODES: tuple[str, ...] = ("auto", "llm", "opencc")
DEFAULT_SCRIPT_CONVERT_MODE = "auto"

# Shared so the speed report and the settings UI never disagree about the
# out-of-the-box value. Keep it modest on desktop (4); mobile defaults to 6
# with fast context and larger checkpoints to cut Flash I/O and RTT overhead.
DEFAULT_CONCURRENCY = 6 if _IS_MOBILE else 4


class GlossaryEntry(BaseModel):
    source: str
    target: str
    domain: str = ""
    note: str = ""
    forbidden: list[str] = Field(default_factory=list)
    status: Literal["locked", "suggested", "conflict"] = "locked"


class TranslationSettings(BaseModel):
    # Contract v1 §1.2: 12 first-class built-in languages (bidirectional) plus
    # arbitrary valid custom BCP-47 tags. The source additionally accepts
    # "auto" (auto-detect); the target rejects "auto" and falls back to
    # "zh-Hans". Codes are normalised case-insensitively (zh-cn -> zh-Hans,
    # zh-tw -> zh-TW, zh-hk -> zh-HK, zh-hant -> zh-Hant, zh -> zh-Hans).
    source_language: str = DEFAULT_SOURCE_LANGUAGE
    target_language: str = DEFAULT_TARGET_LANGUAGE
    # Reserved for future UI i18n; outline/UI labels stay Chinese for now.
    ui_language: str = DEFAULT_UI_LANGUAGE
    style: Literal["literal", "balanced", "popular", "popular_science"] = "literal"
    # How the sentence is rebuilt. "target_idiomatic" (default) splits the
    # source's nested clauses and reorders them the way the target language's
    # prose works (time / condition first, main clause last, short clauses in
    # sequence), converts abstract noun phrases into verb phrases, turns
    # avoidable passives into active or subjectless sentences, drops
    # meaningless articles and repeated pronouns, and connects clauses with
    # native function words instead of translating every and/but/which.
    # "source_faithful" keeps the source word order. The legacy values
    # "chinese" and "source" remain accepted and are mapped onto the new names
    # by the validator below.
    syntax_mode: Literal["target_idiomatic", "source_faithful",
                         "chinese", "source"] = DEFAULT_SYNTAX_MODE
    # Chinese script conversion engine (only active for Chinese script pairs):
    # "auto" = directional default, "llm" = context-aware localisation,
    # "opencc" = 0-token pure-script conversion.
    script_convert_mode: Literal["auto", "llm", "opencc"] = DEFAULT_SCRIPT_CONVERT_MODE
    # None = directional default (True for 繁→简, False for 简→繁);
    # an explicit True/False overrides that default.
    preserve_source_terms: bool | None = None
    # How far the translator may go when the author uses a metaphor, proverb,
    # joke or irony. "aware" is the default: recognise the device and convey
    # its effect instead of translating the words mechanically. "off" keeps
    # strictly to the surface wording; "conservative" only adjusts when the
    # literal version is broken Chinese.
    rhetoric: Literal["aware", "conservative", "off"] = "aware"
    # Rhetorical force (rhetorical questions, exhortation, irony, propagandistic
    # or inflammatory wording) keeps its original direction and intensity.
    emotion_tone: bool = True
    # Snippets in a language other than the source language: keep the original
    # text and add a Chinese gloss with the language name, translate it only,
    # or leave the rule out entirely.
    foreign_language_policy: Literal["keep_annotate", "translate_only", "off"] = "keep_annotate"
    # Character/vocabulary variant applied to model output; "none" keeps simplified.
    chinese_variant: str = "none"
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    annotation_per_paragraph: bool = True
    annotation_scope: Literal["hard_terms", "all_untranslatable"] = "hard_terms"
    annotate_person_names: bool = True
    image_policy: Literal["keep_images", "keep_images_and_captions",
                          "translate_selected_images"] = "keep_images"
    image_confirmed: bool = False
    include_image_appendix: bool = True
    custom_instructions: str = ""
    model: str = ""
    vision_model: str = ""
    # Ordered fallback models for a single unit that the primary model refuses
    # or fails on. Empty list keeps the previous single-model behaviour.
    fallback_models: list[str] = Field(default_factory=list)
    budget_usd: float | None = None
    max_units: int | None = None
    points_per_chapter: int = 5
    key_sentence_ratio: float = 0.05
    recall_sensitivity: Literal["low", "medium", "high"] = "medium"
    cross_template_recall: bool = True
    # Text-PDF quality gate and Calibre-derived export (per book).
    pdf_quality_block: bool = True
    pdf_gibberish_threshold: float = 0.28
    pdf_repair_breaks: bool = True
    calibre_auto_convert: bool = False
    calibre_target: Literal["none", "epub", "mobi", "azw3", "pdf",
                            "docx", "txt", "html", "md"] = "none"
    calibre_open_after: bool = False
    # Person-name Chinese rendering lookup. Only the name string is sent out.
    names_lookup: bool = True
    names_web_fallback: bool = not _IS_MOBILE
    names_timeout: float = 4.0
    # ---- Translation speed (first-tier optimisations) ----
    # Concurrency is ON by default. Units are fetched in parallel but ALWAYS
    # committed in source order, so first-occurrence person-name annotations,
    # usage accounting and the manuscript ordering stay deterministic. A
    # transient HTTP 429 automatically steps the effective concurrency down.
    concurrency: int = DEFAULT_CONCURRENCY
    # Several tiny structural units (headings, short captions, one-line notes)
    # can share one model request. Only safe, note-free, bracket-free units are
    # eligible; every returned segment is marker-validated before it is used.
    pack_short_units: bool = True
    pack_short_chars: int = 120
    pack_max_units: int = 6
    pack_max_chars: int = 2500
    # A large manuscript is several MB; rewriting it after every single unit
    # dominates wall-clock time. Coalesce writes, always flush at boundaries.
    checkpoint_units: int = 16 if _IS_MOBILE else 8
    # Reuse the cached outline / concordance / name cache. Turning this off
    # forces one explicit outline rebuild; human term decisions are never reset.
    reuse_preparation: bool = True
    # How much outline/context reaches the model for every unit.
    context_mode: Literal["fast", "steady", "slow"] = "fast" if _IS_MOBILE else "steady"
    # Completion notices: an in-page banner is always shown; the browser's
    # system notification is only used after the user grants permission.
    notify_completion: bool = True
    # Unknown-word lookup: book concordance -> a word-only model dictionary
    # query -> low-confidence candidate awaiting human confirmation. No book
    # text is sent in the dictionary step and no offline dictionary is bundled.
    lexicon_lookup: bool = True
    lexicon_max: int = 12

    # ---- Contract v1 §1.2 validators -------------------------------------
    @validator("source_language", pre=True)
    @classmethod
    def _normalize_source_language(cls, value: Any) -> str:
        return normalize_source_language(value)

    @validator("target_language", pre=True)
    @classmethod
    def _normalize_target_language(cls, value: Any) -> str:
        return normalize_target_language(value)

    @validator("ui_language", pre=True)
    @classmethod
    def _normalize_ui_language(cls, value: Any) -> str:
        return normalize_ui_language(value)

    @validator("syntax_mode", pre=True)
    @classmethod
    def _normalize_syntax_mode(cls, value: Any) -> str:
        # "chinese" -> "target_idiomatic", "source" -> "source_faithful".
        return normalize_syntax_mode(value)

    @staticmethod
    def is_idiomatic_syntax(mode: str) -> bool:
        """Same contract as the module-level helper, reachable off the model."""
        return is_idiomatic_syntax(mode)

    @validator("script_convert_mode", pre=True)
    @classmethod
    def _normalize_script_convert_mode(cls, value: Any) -> str:
        if value is None:
            return DEFAULT_SCRIPT_CONVERT_MODE
        key = str(value).strip().lower()
        return key if key in SCRIPT_CONVERT_MODES else DEFAULT_SCRIPT_CONVERT_MODE

    @validator("preserve_source_terms", pre=True)
    @classmethod
    def _normalize_preserve_source_terms(cls, value: Any) -> bool | None:
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        key = str(value).strip().lower()
        if key in ("", "none", "null", "auto", "default"):
            return None
        if key in ("1", "true", "yes", "on"):
            return True
        if key in ("0", "false", "no", "off"):
            return False
        return None


class ConnectionPayload(BaseModel):
    """UI-editable connection settings. An empty api_key means 'keep the saved key'."""
    provider: str = "openai"
    base_url: str = ""
    api_key: str = ""
    clear_key: bool = False
    model: str = ""
    vision_model: str = ""
    fallback_models: list[str] = Field(default_factory=list)
    # Strong/light routing: strong = ``model``, light = ``light_model``.
    tiered_enabled: bool = False
    light_model: str = ""
    timeout: float = 120
    mock: bool = False
    proxy: str = ""
    site_url: str = ""
    site_title: str = ""
    local_enabled: bool = False
    local_auto_review: bool = False
    local_base_url: str = ""
    local_model: str = ""
    local_api_key: str = ""
    clear_local_key: bool = False
    local_timeout: float = 120
    price_in: float | None = None
    price_out: float | None = None


class ConnectionTestRequest(BaseModel):
    with_chat: bool = False


class ImageSelectionRequest(BaseModel):
    image_ids: list[str] = Field(default_factory=list)
    select_all: bool = False
    select_pending: bool = False


class ImageTranslateRequest(BaseModel):
    image_ids: list[str] = Field(default_factory=list)
    force: bool = False


class ImageEditRequest(BaseModel):
    original_text: str = ""
    translation: str = ""
    note: str = ""


class ImportRequest(BaseModel):
    path: str
    reuse_project: bool = True
    # Plain-text exports carry no embedded project marker; the UI supplies the
    # currently open project so those files can still be re-read.
    book_id: str = ""


class TrialRequest(BaseModel):
    limit: int = 3
    # Restrict the trial to a single chapter. An empty value means the whole
    # book, but still starting from the first *untranslated* unit rather than
    # from the beginning of the file.
    doc_id: str = ""


class TranslateRequest(BaseModel):
    resume: bool = True


class FeedbackRequest(BaseModel):
    unit_id: str = ""
    selected_text: str
    comment: str
    scope: Literal["unit", "chapter", "term", "book"] = "unit"
    accept_directly: bool = False
    sync_glossary: bool = False
    glossary_kind: Literal["term", "name"] = "term"
    glossary_source: str = ""
    glossary_target: str = ""


class ApplyRevisionRequest(BaseModel):
    revision_id: str = ""
    accept: bool = True


class ChineseVariantRequest(BaseModel):
    variant: str = "none"


class ExportRequest(BaseModel):
    filename: str = ""
    include_image_appendix: bool = True
    translator_info: str = ""
    # Empty means the native/source format. Other values require Calibre.
    target_format: str = ""


class SettingsResponse(BaseModel):
    settings: TranslationSettings
    llm: dict[str, Any]


class OutlineEditRequest(BaseModel):
    book: dict[str, Any] | None = None
    chapters: list[dict[str, Any]] | None = None
    reason: str = ""


class TextRequest(BaseModel):
    text: str = ""
    chapter_id: str = ""


class FactDecisionRequest(BaseModel):
    fact_id: str
    status: Literal["pending", "ignored", "recorded", "annotated"]
    note_text: str = ""


class ParamsRequest(BaseModel):
    points_per_chapter: int = 5
    key_sentence_ratio: float = 0.05
    recall_sensitivity: Literal["low", "medium", "high"] = "medium"


class PatchesRequest(BaseModel):
    patches: list[dict[str, Any]] = Field(default_factory=list)


class TermbookEditRequest(BaseModel):
    """Human decisions: changed renderings and the end-of-book appendix choice."""
    items: list[dict[str, Any]] = Field(default_factory=list)
    appendix: str = ""


class TermbookDecisionRequest(BaseModel):
    decision: Literal["pending", "keep", "drop"] = "keep"


class TermIdRequest(BaseModel):
    term_id: str = ""


class RetranslateRequest(BaseModel):
    unit_ids: list[str] = Field(default_factory=list)


class DoubtDecisionRequest(BaseModel):
    """Human decisions on 待补词条: accept into the termbook or ignore."""
    items: list[dict[str, Any]] = Field(default_factory=list)


class DoubtScanRequest(BaseModel):
    use_model: bool = True
    limit: int = 60


# ---------- reusable templates, requirement history, reference translations ----------

class TemplateSaveRequest(BaseModel):
    id: str = ""
    name: str = ""
    kind: str = "custom"
    parent: str = ""
    tags: Any = Field(default_factory=list)
    notes: str = ""
    fields: dict[str, Any] = Field(default_factory=dict)
    reference_ids: list[str] = Field(default_factory=list)
    enabled: bool = True


class TemplateBindRequest(BaseModel):
    template_id: str = ""
    reference_ids: list[str] = Field(default_factory=list)
    apply_fields: bool = False


class RequirementSaveRequest(BaseModel):
    text: str = ""
    title: str = ""
    book_id: str = ""


class RequirementTemplateRequest(BaseModel):
    name: str = ""
    kind: str = "custom"
    parent: str = ""


class ReferenceUpdateRequest(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    method: Any = None
    samples: list[dict[str, Any]] | None = None


class ReferenceLearnRequest(BaseModel):
    use_model: bool = True
    book_id: str = ""


# ---------- parallel (translation-memory) alignment with a Chinese edition ----------

class ParallelAlignRequest(BaseModel):
    """Align an already uploaded reference translation with this book."""
    reference_id: str = ""
    scope: Literal["untranslated", "all"] = "untranslated"
    limit: int = 400


class ParallelConfirmRequest(BaseModel):
    """Human-confirmed pairs; optionally turn them into a reusable template."""
    reference_id: str = ""
    pairs: list[dict[str, Any]] = Field(default_factory=list)
    create_template: bool = True
    name: str = ""
    kind: str = "custom"
    parent: str = ""
    bind: bool = True


class WebDiscoverRequest(BaseModel):
    url: str = ""
    use_model: bool = True


class WebImportRequest(BaseModel):
    url: str = ""
    items: list[dict[str, Any]] = Field(default_factory=list)
    title: str = ""
    author: str = ""
    use_model: bool = True
    # Keep the generated EPUB without creating a workbench project (useful when
    # the user only wants to save the book somewhere).
    import_project: bool = True


class WebExportRequest(BaseModel):
    source: str = ""
    target: str = ""
    overwrite: bool = False


class WebRevealRequest(BaseModel):
    path: str = ""


# ---------- stage 3: source languages, text PDF gate and Calibre ----------

class CalibreConfigRequest(BaseModel):
    path: str = ""
    last_target: str = ""


class CalibreConvertRequest(BaseModel):
    target: Literal["epub", "mobi", "azw3", "pdf", "docx",
                    "txt", "html", "md"] = "epub"
    filename: str = ""


class CalibreOpenRequest(BaseModel):
    filename: str = ""


class PdfQualityRequest(BaseModel):
    block: bool | None = None
    gibberish_threshold: float | None = None
    repair_breaks: bool | None = None


# ---------- person-name renderings and speed diagnostics ----------

class NameEditRequest(BaseModel):
    """Human overrides for Chinese person-name renderings.

    ``refresh=True`` forgets the cached result for the listed names so the next
    run looks them up again; it never invents a rendering on its own.
    """
    items: list[dict[str, Any]] = Field(default_factory=list)
    refresh: bool = False


class PdfOcrStartRequest(BaseModel):
    path: str = ""
    title: str = ""
    mode: Literal["auto", "local_gpu", "vision"] = "auto"
    ocr_model: str = "PP-OCRv6_medium"
    dpi: int = 250
    image_profile: str = "old_book"
    detect_spread: bool = True
    use_mineru: bool = False
    preserve_pdf_layout: bool = False
    ai_correct: bool = False
    ai_notes: bool = False
    auto_import: bool = True
    # Vision mode token-saving options
    page_range: str = ""
    max_side: int = 1280
    prefer_text_layer: bool = True
    two_up: bool = True
    concurrency: int = 6


class PdfOcrEstimateRequest(BaseModel):
    path: str = ""
    page_range: str = ""
    prefer_text_layer: bool = True
    two_up: bool = True
