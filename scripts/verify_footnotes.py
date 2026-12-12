# -*- coding: utf-8 -*-
"""verify_footnotes.py -- 5-scenario acceptance for footnote marker realignment."""
from __future__ import annotations
import copy, os, re, sys, tempfile, traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

from app import ai_review, epub_io, footnotes, pipeline, qa, store
from app.llm import LLMResult
from app.manuscript import Document, Manuscript, Slot, Unit
from app.schemas import FeedbackRequest

RESULTS = []
def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (("  | " + str(detail)[:300]) if detail else ""))

def U(uid, slots, translation=None, doc="d1", kind="para", order=0):
    return Unit(unit_id=uid, doc_id=doc, kind=kind, chapter="c", order=order,
                slots=[Slot(index=i, original=o, locked=l) for i, o, l in slots],
                translation=translation)

def plain(u):
    return u.translation_plain()

# ---------------------------------------------------------------- scenario 1
def scenario1():
    print("\n=== 1) [83][84][85] inline labels + end pile ===")
    u = U("u1", [(0, "The first claim was made in 1901", False),
                 (1, "[83]", True),
                 (2, " and the second in 1902", False),
                 (3, "[84]", True),
                 (4, " while the third came later", False),
                 (5, "[85]", True),
                 (6, ".", False)],
          translation="⟦0⟧第一项论断提出于1901年[83]⟦1⟧[83]⟦2⟧第二项论断提出于1902年[84]⟦3⟧[84]"
                      "⟦4⟧第三项论断出现得更晚[85]⟦5⟧[85]⟦6⟧. [83][84][85]")
    # The model duplicated every label as plain text inside the prose AND piled
    # them again at the paragraph end; the locked slots keep their source label.
    info = footnotes.detect_misplaced_footnotes(u)
    check("1a detect_misplaced_footnotes hits", info is not None, info)
    check("1a reasons include duplicate_inline_label",
          info and "duplicate_inline_label" in info["reasons"], info and info["reasons"])
    aligned, ok = footnotes.align_text_by_footnote_anchors(u, plain(u))
    check("1b align_text_by_footnote_anchors ok", ok, aligned)
    probe = copy.copy(u); probe.translation = aligned; probe.downgraded = False
    check("1c realigned unit no longer misplaced",
          footnotes.detect_misplaced_footnotes(probe) is None,
          footnotes.detect_misplaced_footnotes(probe))
    segs = probe.translation_segments()
    body = "".join(segs.get(s.index, "") for s in probe.slots if not s.locked)
    check("1d no duplicate [83] in prose", body.count("[83]") == 0, body)
    check("1e no end pile '. [83][84][85]'", not re.search(r"\[\s*83\s*\][\s.。]*\[\s*84\s*\][\s.。]*\[\s*85\s*\]\s*$", body), body[-40:])
    check("1f labels sit at their original boundaries",
          segs.get(0, "").rstrip().endswith("1901年") and segs.get(2, "").strip().startswith("第二项"),
          {k: v for k, v in segs.items()})
    check("1g markers still valid", __import__("app.rules", fromlist=["x"]).validate_markers(probe, aligned), aligned)
    return u

# ---------------------------------------------------------------- scenario 2
def scenario2():
    print("\n=== 2) [81][82] no inline anchors, locked pile at end ===")
    u = U("u2", [(0, "Alpha sentence one", False),
                 (1, "[81]", True),
                 (2, " beta sentence two", False),
                 (3, "[82]", True),
                 (4, " gamma sentence three", False)],
          translation="⟦0⟧没有官方信息说明他们的下落。同样，很可能他们已被送往劳动营。"
                      "⟦1⟧[81]⟦2⟧⟦3⟧[82]⟦4⟧")
    info = footnotes.detect_misplaced_footnotes(u)
    check("2a detect_misplaced_footnotes hits", info is not None, info)
    check("2a reason end_piled_footnotes", info and "end_piled_footnotes" in info["reasons"], info and info["reasons"])
    aligned, ok = footnotes.align_text_by_footnote_anchors(u, plain(u))
    check("2b anchor alignment refuses (no inline anchors)", not ok, aligned)
    out, changed = pipeline._downgrade_markers(u, plain(u))
    check("2c _downgrade_markers refuses blind collapse to slot 0", not changed, out)
    check("2d slot 0 not stuffed with the whole paragraph",
          "丙句三" not in (u.translation_segments().get(0) or ""), u.translation_segments().get(0))
    check("2e has_mid_prose_footnotes True", footnotes.has_mid_prose_footnotes(u))

# ---------------------------------------------------------------- scenario 3
class FakeAdapter:
    """Model stub: re-aligns piled labels back onto their source boundaries."""
    name = "fake"
    model = "fake-1"
    notice = None
    cancel = None
    rate_limit_events = 0
    def __init__(self):
        self.calls = 0
    def rate_limit_count(self): return 0
    def abort(self): return None
    def reset(self): return None
    def clone_with_model(self, model): return self
    def complete(self, system, user, purpose="translate", **kw):
        self.calls += 1
        m = re.search(r"<SOURCE_MARKED>\s*(.*?)\s*</SOURCE_MARKED>", user, re.S)
        src = m.group(1) if m else ""
        # Build a correct translation: keep every marker, translate prose, keep
        # locked labels exactly where the source put them.
        parts = re.split(r"(⟦\d+⟧)", src)
        out = []
        for p in parts:
            if re.fullmatch(r"⟦\d+⟧", p or ""):
                out.append(p)
            elif p.strip():
                out.append("译文" + re.sub(r"[^\w\[\]]", "", p)[:12])
        text = "".join(out)
        return LLMResult(payload={"text": text}, raw=text, tokens_in=10, tokens_out=10,
                         model="fake-1", purpose=purpose, finish_reason="stop")

def scenario3():
    print("\n=== 3) book-wide revision, 60 misplaced units, no 50 cap ===")
    book_id = "verify_fn_" + str(os.getpid())
    tmp = Path(tempfile.mkdtemp(prefix="verify_fn_"))
    src = tmp / "src.epub"
    src.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    store.create_project(src, book_id, ".epub")
    units = []
    for i in range(60):
        # 30 units: labels still inline (local anchor fix, 0 tokens)
        # 30 units: labels piled at the end (needs the model)
        if i % 2 == 0:
            u = U(f"a{i}", [(0, f"Alpha {i} one", False), (1, f"[{i}]", True),
                            (2, f" beta {i} two", False)],
                  translation=f"⟦0⟧甲{i}一[{i}]⟦1⟧[{i}]⟦2⟧乙{i}二 . [{i}]")
        else:
            u = U(f"a{i}", [(0, f"Alpha {i} one", False), (1, f"[{i}]", True),
                            (2, f" beta {i} two", False)],
                  translation=f"⟦0⟧甲{i}一。乙{i}二。整段译文都被塞进了首槽。⟦1⟧[{i}]⟦2⟧")
        units.append(u)
    ms = Manuscript(book_id=book_id, title="t", source_epub=str(src),
                    opf_path="OEBPS/content.opf",
                    documents=[Document(doc_id="d1", path="OEBPS/c1.xhtml", units=units)])
    store.save_manuscript(ms)
    store.save_settings(book_id, store.default_settings())
    pipe = pipeline.Pipeline(book_id)
    fake = FakeAdapter()
    pipe.adapter = fake
    misplaced_before = [u.unit_id for u in pipe.ms.all_units()
                        if footnotes.detect_misplaced_footnotes(u)]
    check("3a 60 misplaced units detected", len(misplaced_before) == 60, len(misplaced_before))
    fb = FeedbackRequest(unit_id="", selected_text="",
                         comment="把段末的注释标记改回原文对应的注释位置", scope="book")
    res = pipe.create_revision(fb)
    check("3b revision works with no unit selected", res.get("revision_id") != "", res.get("notice"))
    check("3c not truncated at 50", res.get("target_count") == 60 and not res.get("truncated"),
          (res.get("target_count"), res.get("truncated")))
    check("3d every unit got a proposal", res.get("proposal_count") == 60, res.get("proposal_count"))
    check("3e local anchor tier used", res.get("anchor_fixed", 0) >= 30, res.get("anchor_fixed"))
    check("3f model re-alignment tier used", res.get("llm_fixed", 0) >= 30, res.get("llm_fixed"))
    if not res.get("revision_id"):
        check("3g misplaced count is zero after accept", False, "no revision created")
        return book_id, pipe.ms
    pipe.accept_revision(res["revision_id"], True)
    ms2 = store.load_manuscript(book_id)
    still = [u.unit_id for u in ms2.all_units() if footnotes.detect_misplaced_footnotes(u)]
    check("3g misplaced count is zero after accept", not still, still[:5])
    check("3h downgraded=False after accept", not any(u.downgraded for u in ms2.all_units()),
          [u.unit_id for u in ms2.all_units() if u.downgraded][:5])
    check("3i all units translated", all(u.status == "translated" for u in ms2.all_units()))
    return book_id, ms2

# ---------------------------------------------------------------- scenario 4
def scenario4(book_id, ms2):
    print("\n=== 4) ai_review / qa / real epub_io export path ===")
    u = U("r1", [(0, "Alpha one", False), (1, "[7]", True), (2, " beta two", False)],
          translation="⟦0⟧甲一⟦1⟧[7]⟦2⟧乙二 . [7]")
    ai_review._write_plain_translation(u, "甲一[7]乙二")
    segs = u.translation_segments()
    check("4a ai_review keeps multi-slot structure", u.downgraded is False and u.status == "translated",
          (u.translation, u.downgraded))
    check("4b ai_review put prose in both slots",
          segs.get(0, "").strip() and segs.get(2, "").strip(), segs)
    check("4c ai_review did not duplicate the label", segs.get(0, "").count("[7]") == 0, segs.get(0))

    rep = qa.run_checks(ms2, [])
    check("4d qa.run_checks exposes misplaced_footnotes", "misplaced_footnotes" in rep,
          list(rep)[:6])
    check("4e misplaced_footnotes empty after repair", rep.get("misplaced_footnotes") == [],
          rep.get("misplaced_footnotes"))
    bad = U("q1", [(0, "Alpha one", False), (1, "[9]", True), (2, " beta two", False)],
            translation="⟦0⟧甲一⟦1⟧[9]⟦2⟧乙二 . [9]")
    ms3 = copy.deepcopy(ms2); ms3.documents[0].units.append(bad)
    rep2 = qa.run_checks(ms3, [])
    check("4f qa flags a still-misplaced unit",
          any(x.get("unit_id") == "q1" for x in rep2.get("misplaced_footnotes", [])),
          rep2.get("misplaced_footnotes"))

    # real export path: build_epub must realign instead of piling labels
    out = Path(tempfile.mkdtemp(prefix="verify_fn_out_")) / "out.epub"
    try:
        path, brep = epub_io.build_epub(ms2, out, source_epub=Path(ms2.source_epub))
        check("4g epub_io.build_epub ran", path.exists(), brep.get("translated"))
        check("4h export reports no downgraded units", not brep.get("downgraded"), brep.get("downgraded"))
    except Exception as exc:
        check("4g epub_io.build_epub ran", False, repr(exc)[:200])

# ---------------------------------------------------------------- scenario 5
def scenario5():
    print("\n=== 5) French 1er regression ===")
    u = U("f1", [(0, "Le 1", False), (1, "er", True), (2, " avril 1809", False)],
          translation="⟦0⟧1809年4月1日⟦1⟧er⟦2⟧")
    out, changed = pipeline._downgrade_markers(u, "1809年4月1日")
    check("5a French 1er still degrades", changed, out)
    check("5b ordinal residue dropped", "er" not in out.replace("⟦1⟧", ""), out)
    check("5c prose kept in slot 0", "1809年4月1日" in out, out)
    check("5d no footnote misplacement reported", footnotes.detect_misplaced_footnotes(u) is None,
          footnotes.detect_misplaced_footnotes(u))
    check("5e align refuses for ordinal slot",
          footnotes.align_text_by_footnote_anchors(u, "1809年4月1日")[1] is False)

def main():
    scenario1(); scenario2()
    book_id, ms2 = scenario3()
    scenario4(book_id, ms2)
    scenario5()
    failed = [n for n, ok, _ in RESULTS if not ok]
    print("\n---- %d checks, %d passed, %d failed" % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    if failed:
        print("FAILED:", failed)
        return 1
    print("ALL SCENARIOS PASSED")
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
