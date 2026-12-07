"""Request / response shapes for the local API."""
from __future__ import annotations

import os
from typing import Any, Literal

from pydantic import BaseModel, Field

_IS_MOBILE = os.environ.get("ET_MOBILE") == "1"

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
    # Target stays Simplified Chinese; only the source language is extensible.
    source_language: Literal["en", "fr", "de", "ru", "ja", "it", "es"] = "en"
    target_language: Literal["zh-Hans"] = "zh-Hans"
    style: Literal["literal", "balanced", "popular", "popular_science"] = "literal"
    # How the sentence is rebuilt. "chinese" (default) splits the source's
    # nested clauses and reorders them the way Chinese prose works (time /
    # condition first, main clause last, short clauses in sequence), converts
    # abstract noun phrases into verb phrases, turns avoidable passives into
    # active or subjectless sentences, drops meaningless articles and repeated
    # pronouns, and connects clauses with Chinese function words instead of
    # translating every and/but/which. "source" keeps the source word order.
    syntax_mode: Literal["chinese", "source"] = "chinese"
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


class ConnectionPayload(BaseModel):
    """UI-editable connection settings. An empty api_key means 'keep the saved key'."""
    provider: str = "openai"
    base_url: str = ""
    api_key: str = ""
    clear_key: bool = False
    model: str = ""
    vision_model: str = ""
    fallback_models: list[str] = Field(default_factory=list)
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
    dpi: int = 400
    image_profile: str = "old_book"
    detect_spread: bool = True
    preserve_pdf_layout: bool = False
    ai_correct: bool = False
    ai_notes: bool = False
    auto_import: bool = True
    # Vision mode token-saving options
    page_range: str = ""
    max_side: int = 1280
    prefer_text_layer: bool = True
    two_up: bool = True
    concurrency: int = 3


class PdfOcrEstimateRequest(BaseModel):
    path: str = ""
    page_range: str = ""
    prefer_text_layer: bool = True
    two_up: bool = True
