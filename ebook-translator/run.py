"""Start the local workbench.

Setup (Python 3.11):
    python -m venv .venv
    .venv/Scripts/python.exe -m pip install -r requirements.txt
    python run.py                     ->  http://127.0.0.1:8765

API keys, provider (OpenAI / OpenRouter / DeepSeek / custom), model names and
proxy are configured in the UI at ''连接与模型'' and take effect immediately.
Without a key the app stays in offline mock mode and sends nothing.

Formats (native: same format in, same format out):
    EPUB / DOCX / HTML (.htm, .xhtml) / TXT (.text) / Markdown (.markdown, .mdown)

Stage 3 adds three source languages (en / fr / de -> Simplified Chinese) with
language-aware prompts, morphology, number formats, negation checks, graded
recall and bracket-residue checks. A text-layer PDF is input-only: PyMuPDF
extracts a normalised Markdown intermediate, a quality gate stops the job on
OCR nonsense / missing text layers, and legitimate no-punctuation line breaks
in headings, tables, lists, verse and footnotes are preserved. MOBI / AZW3 are
parsed through the locally installed Calibre (ebook-convert) and exported as a
derived file; Calibre can also produce extra formats and open a book in its
viewer. DRM is refused, derived files never overwrite the primary export, and
Calibre is optional -- without it, auto-conversion is simply disabled.

Stage 2 builds a book-wide term concordance on the first translation. Human
renderings are editable in the ''术语对照表'' tab and are propagated into already
translated units; whether the table is appended to the exported book is an
explicit human decision (pending / keep / drop). Confirmed translator notes are
written as separate, clearly marked blocks in all five containers.

Reusable translation templates live in data/templates.json. Typed requirements
are kept as history and can be fixed into discipline-level templates (历史学,
物理学) that are further refined into author/school-level children (黑格尔,
海德格尔); only explicitly set fields are inherited. Uploaded Chinese reference
translations in data/references/ supply a short method profile and a few
read-only style samples. Templates, method notes and samples only ever reach
the system/user prompt -- never the exported book, Markdown preview or report.

OpenRouter's '':batch'' variants only accept the asynchronous Batch API and are
rejected before any book text is sent; pick the same model without the suffix.

A trial now translates only *untranslated* units inside a chosen chapter (or
the whole book starting at the resume point) and streams progress to the UI.
Person names first seen in a run can be looked up on Wikipedia / Wikidata /
Chinese Wikipedia -- only the name string is sent -- with a general-search
fallback; unknown names keep their Latin spelling, canonical classics use the
standard Simplified Chinese rendering, and a local hard rule forbids turning
one person into another famous person. The ''翻译速度原因'' card attributes wall
time to per-unit model calls, book-level preparation, name lookups and local
work, and records retries, HTTP 429, timeouts and network errors.

Square brackets in academic books (editorial insertions, sometimes a whole
paragraph) are ordinary source text. Long bracket bodies, verbatim English
blocks and lost/rewritten brackets are detected, reported and repaired with a
targeted corrective request; context excerpts never use "[label]" prefixes
that could be mistaken for that source text.

Speed knobs live in ''翻译前要求'' -> ''速度与上下文''. First-tier optimisation is
on by default: concurrency 3 (always committing in source order, automatically
stepping down on HTTP 429 and gently recovering afterwards), short-unit packing
(2-4 consecutive short, note-free, bracket-free units share one request; every
segment is marker-validated or the whole batch falls back), one cached system
prompt with a compact glossary, one in-memory outline per run, and reuse of the
cached concordance / Chinese person-name renderings. The manuscript is written
at checkpoints instead of once per unit, and the HTTP client keeps its
connection alive. Three context depths remain available -- fast (short), steady
(default) and slow (long); all three keep locked terms, linked notes, bracket
rules and slot protection. The speed report now also shows the effective
concurrency, auto step-downs, requests saved by packing and cache reuse.

Useful checks (all offline unless explicitly noted):
    .venv/Scripts/python.exe scripts/verify_stage0.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_stage1.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_workflow.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_addons.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_outline.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_live_local.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_formats.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_termbook.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_stress.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_templates.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_stage3.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_quality.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_brackets.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_speed.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_packing.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_names_filter.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_rhetoric.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_v4.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_toc.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_emotion_foreign.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_parallel.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_template_studio.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_voice_batch.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_web_book.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_source_preview.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_models.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_termref.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_sampling.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_model_cache.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_volume_map.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_alignment_cache.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_cancel_merge.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_languages.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_search.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_memory.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_term_csv.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_delete_project.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_reference_extract.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_multi_template.py
    ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_template_queue.py
    .venv/Scripts/python.exe scripts/verify_ui_runtime.py
    # verify_stage3.py also exercises real Calibre conversions. Set
    # ET_STAGE3_CALIBRE=0 to skip them on machines without Calibre.
    # Real endpoint, tiny book, opt-in (does spend a few requests):
    ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_openrouter.py
    ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_templates.py
    ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_languages.py
    # Free Wikipedia/Wikidata smoke test (no API key, no book text, no cost):
    ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_names.py
    # One real packed-batch request, proving the model keeps the separator:
    ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_packing.py
"""
from __future__ import annotations

import os
import webbrowser

import uvicorn

if __name__ == "__main__":
    host = os.getenv("ET_HOST", "127.0.0.1")
    port = int(os.getenv("ET_PORT", "8765"))
    if os.getenv("ET_NO_BROWSER", "0") != "1":
        try:
            webbrowser.open(f"http://{host}:{port}/")
        except Exception:
            pass
    uvicorn.run("app.main:app", host=host, port=port, reload=False)
