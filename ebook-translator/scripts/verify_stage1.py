"""End-to-end stage-1 check in offline mock mode (no API key needed).

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_stage1.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-verify-"))))

from app import config, epub_io, store  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402
from app.schemas import FeedbackRequest, GlossaryEntry, TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402


def main() -> int:
    src = ROOT / "data" / "sample" / "sample.epub"
    build(src)
    failures: list[str] = []

    ms, imported = import_book(src)
    print("import:", json.dumps(imported, ensure_ascii=False))
    settings = TranslationSettings(
        style="literal", image_policy="keep_images", image_confirmed=True,
        glossary=[GlossaryEntry(source="value-form", target="价值形式",
                                domain="政治经济学", forbidden=["价值形态"])],
        custom_instructions="保留德文书名原文",
    )
    store.save_settings(ms.book_id, settings)

    p = Pipeline(ms.book_id)
    if config.MOCK_MODE is not True:
        failures.append("verification must run in mock mode")

    trial = p.trial(2)
    print("trial:", json.dumps(trial, ensure_ascii=False)[:400])
    if not all(s["status"] == "ok" for s in trial["samples"]):
        failures.append("trial produced errors")

    task = p.run_full()
    print("task:", json.dumps({k: v for k, v in task.items() if k != "failures"}, ensure_ascii=False))
    if task["state"] not in {"done", "done_with_errors"}:
        failures.append(f"translation did not finish: {task['state']}")
    if task.get("failures"):
        failures.append(f"unit failures: {task['failures'][:3]}")

    exported = p.export("验证译本.epub")
    print("export:", json.dumps({k: exported.get(k) for k in
                                ["ok", "units", "translated", "note_links", "valid_links",
                                 "backlinks", "export_path"]}, ensure_ascii=False))
    if not exported["ok"]:
        failures.append("export report marked structural failure")
    if exported["note_links"] and exported["valid_links"] != exported["note_links"]:
        failures.append("note links are not 100% valid after export")
    if exported["broken_links"]:
        failures.append("broken note links after export")
    if exported["marker_failures"]:
        failures.append("marker failures on export")
    epub_path = Path(exported["export_path"])
    if not epub_path.exists():
        failures.append("exported EPUB missing")

    # Feedback loop: locate a translated unit, propose a revision, accept it.
    target = next(u for u in p.ms.all_units() if u.translation and u.doc_id != "@opf")
    fb = FeedbackRequest(unit_id=target.unit_id,
                         selected_text=target.translation_plain()[:20],
                         comment="请把这一段的语序调整得更贴近原文，术语保持不变。",
                         scope="unit")
    rev = p.create_revision(fb)
    print("revision:", json.dumps({k: v for k, v in rev.items() if k != "samples"}, ensure_ascii=False))
    if rev["proposal_count"] < 1:
        failures.append("feedback did not produce a revision proposal")
    accepted = p.accept_revision(rev["revision_id"], True)
    if accepted["changed"] < 1:
        failures.append("revision was not applied")
    if not store.list_history(ms.book_id):
        failures.append("no rollback point was saved")

    # Re-import the generated EPUB and compare.
    sync = Pipeline(ms.book_id).sync_external(epub_path)
    print("sync:", json.dumps(sync, ensure_ascii=False))
    if sync["matched_units"] < 1:
        failures.append("re-import matched no units")

    # Re-export after revision, links must still hold.
    final = Pipeline(ms.book_id).export("验证译本_修订.epub")
    if final["valid_links"] != final["note_links"] or final["broken_links"]:
        failures.append("note links broke after the feedback loop")

    result = {"ok": not failures, "failures": failures,
              "units": exported["units"], "translated": exported["translated"],
              "note_links": exported["note_links"], "valid_links": exported["valid_links"],
              "backlinks": exported["backlinks"], "reimport_matched": sync["matched_units"],
              "mode": config.llm_status()["mode"]}
    print("result:", json.dumps(result, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
