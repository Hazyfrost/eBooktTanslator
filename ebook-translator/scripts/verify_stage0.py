"""Stage-0 gate: EPUB round-trip, note links, markers and re-import.

Run:  .venv/Scripts/python.exe scripts/verify_stage0.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import epub_io  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402


def visible(ms) -> dict[str, str]:
    return {u.unit_id: u.source_plain().replace("↩", "") for u in ms.all_units()}


def main() -> int:
    sample_dir = ROOT / "data" / "sample"
    src = sample_dir / "sample.epub"
    build(src)
    ms, parse_report = epub_io.parse_epub(src)
    ms.book_id = "stage0-sample"
    print("parse:", json.dumps(parse_report, ensure_ascii=False))

    failures: list[str] = []
    if parse_report["resolved_note_links"] < 1:
        failures.append("note references were not resolved to note units")
    if parse_report["unparsed_documents"]:
        failures.append(f"unparsed documents: {parse_report['unparsed_documents']}")

    # 1) Pure round-trip with no translation at all.
    out1 = sample_dir / "roundtrip.epub"
    epub_io.build_epub(ms, out1, src)
    v1 = epub_io.verify_epub(out1, ms)
    print("roundtrip:", json.dumps(v1, ensure_ascii=False))
    ms1, _ = epub_io.parse_epub(out1)
    if visible(ms) != visible(ms1):
        a, b = visible(ms), visible(ms1)
        changed = [k for k in a if a.get(k) != b.get(k)]
        failures.append(f"visible text changed in round-trip: {changed[:5]}")

    # 2) Apply synthetic translations to every unit (mock-model stand-in).
    for u in ms.all_units():
        chunks = []
        for s in u.slots:
            body = s.original if s.locked else "【译文】" + s.original.strip()[:24]
            chunks.append(f"⟦{s.index}⟧{body}")
        u.translation = "".join(chunks)
        u.status = "translated"

    out2 = sample_dir / "translated.epub"
    _, build_report = epub_io.build_epub(ms, out2, src)
    v2 = epub_io.verify_epub(out2, ms)
    print("build:", json.dumps(build_report, ensure_ascii=False))
    print("verify:", json.dumps(v2, ensure_ascii=False))

    if v2["broken_links"]:
        failures.append(f"broken note links after export: {v2['broken_links']}")
    if v2["note_links"] and v2["valid_links"] != v2["note_links"]:
        failures.append("note link validity is not 100%")
    if v2["backlinks"] < 1:
        failures.append("no back-links were added to footnotes")
    if not v2["mimetype_ok"]:
        failures.append("mimetype is not stored as the first entry")
    if build_report["marker_failures"]:
        failures.append(f"marker failures: {build_report['marker_failures'][:5]}")
    if v2["translated_markers"] < 1:
        failures.append("no data-et-unit markers survived export")

    # 3) Re-import the exported file and recover the visible text.
    back = epub_io.read_exported_units(out2)
    matched = 0
    for uid, text in back["units"].items():
        u = ms.unit(uid)
        if u and text.replace("↩", "").strip() == u.translation_plain().strip():
            matched += 1
    print("reimport:", {"book_id": back["book_id"], "units": len(back["units"]), "matched": matched})
    if matched < 1:
        failures.append("re-import could not match exported text back to units")

    result = {"ok": not failures, "failures": failures,
              "units": parse_report["units"], "note_links": parse_report["note_links"],
              "resolved_note_links": parse_report["resolved_note_links"],
              "export_note_links": v2["note_links"], "valid_links": v2["valid_links"],
              "backlinks": v2["backlinks"], "reimport_matched": matched}
    (sample_dir / "stage0_report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("result:", json.dumps(result, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
