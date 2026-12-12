"""Offline checks for person-name candidate precision.

Regression for three reported failures:
  * "According" / "Accordingly" were queried as names, then cached as
    "keep the Latin original", which actively leaked English into translations;
  * "Athenian" was looked up as a place and became 「雅典」 instead of 「雅典人」;
  * "Napoleon's" was queried with the possessive suffix attached.

Only name strings are ever used here; no network access, no API keys.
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-names-filter-"))))
os.environ.setdefault("ET_LLM_MOCK", "1")

from app import connections, names, store  # noqa: E402
from app.manuscript import Document, Manuscript, Slot, Unit  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def fake_ms(texts: list[str]) -> Manuscript:
    units = [Unit(unit_id=f"d000-u{i:04d}", doc_id="d000", kind="paragraph",
                  chapter="Ch", order=i, slots=[Slot(0, t, False)])
             for i, t in enumerate(texts)]
    return Manuscript(book_id="names-filter", title="T", source_epub="", opf_path="",
                      documents=[Document(doc_id="d000", path="d000.xhtml",
                                          title="Ch", spine_order=0, units=units)])


def main() -> int:
    # 1. Capitalisation alone is never enough.
    ordinary = (
        "According to Marx, the form changes. Accordingly, the state withdrew. "
        "However, Hegel and Ricardo disagreed. Moreover, Engels added a note. "
        "Nevertheless, the Chapter continued. Figure 2 shows the Result. "
        "In January, the University Press issued a Review."
    )
    cands = names.extract_candidates(ordinary, "en")
    check("According" not in cands, "句首 According 不再是人名候选")
    check("Accordingly" not in cands, "Accordingly 不再因首字母大写被当成人名")
    check("However" not in cands and "Moreover" not in cands
          and "Nevertheless" not in cands, "常见句首副词／连词被过滤")
    check("Result" not in cands, "抽象名词形态（-lt/-t 等普通词）不进入候选")
    for real in ("Marx", "Hegel", "Ricardo", "Engels"):
        check(real in cands, f"真正的人名 {real} 仍被识别")

    # 2. Possessive suffix is stripped before detection / lookup / caching.
    for text, expected in (("Napoleon's army advanced.", "Napoleon"),
                           ("Napoleon’s armyadvanced.", "Napoleon"),
                           ("Marx' notebooks survive.", "Marx")):
        got = names.extract_candidates(text, "en")
        check(expected in got and not any("'" in c or "’" in c for c in got),
              f"所有格只查词干：{text.strip()!r} → {expected}")
    check(names.strip_possessive("Napoleon’s") == "Napoleon"
          and names.strip_possessive("Napoleon's") == "Napoleon",
          "strip_possessive 同时处理直角与弯引号")

    # 3. Group labels (peoples, parties, religions) are resolved from the local
    #    dictionary before Wikipedia can redirect them to a place or a person.
    check(hasattr(names, "PEOPLE_LABEL_ZH") and not hasattr(names, "DEMONYM_ZH"),
          "民族形容词表已改名为通用的人群称谓词典")
    check(len(names.PEOPLE_LABEL_ZH) >= 100,
          f"词典覆盖民族／党派／宗教等 {len(names.PEOPLE_LABEL_ZH)} 条")
    check(len(names.CANONICAL_ZH) >= 120,
          f"标准译名表覆盖常见人物 {len(names.CANONICAL_ZH)} 条")
    demo = names.extract_candidates("The Athenian assembly voted.", "en")
    check("Athenian" in demo, "Athenian 仍被识别为需要给出标准译法的词")
    reps = names.extract_candidates("The Republican candidate spoke.", "en")
    check("Republican" in reps, "Republican 作为人群称谓被识别")
    check(names.canonical_rendering("Athenian") == "雅典人"
          and names.canonical_rendering("Republican") == "共和党人",
          "民族与党派称谓都优先命中本地词典")
    check(names.canonical_rendering("Schumpeter") == "熊彼特"
          and names.canonical_rendering("Kautsky") == "考茨基",
          "常见经济学家／工人运动人物优先命中标准译名表")

    original_client = names.httpx.Client
    original_mock = connections.is_mock

    class NoNetwork:
        def __init__(self, *a, **kw):
            raise AssertionError("canonical rendering must not touch the network")

    names.httpx.Client = NoNetwork  # type: ignore[assignment,misc]
    connections.is_mock = lambda: False
    try:
        rows = {name: names.lookup(name, TranslationSettings(names_lookup=True))
                for name in ("Athenian", "Republican", "Schumpeter")}
    finally:
        names.httpx.Client = original_client
        connections.is_mock = original_mock
    for source, expected in (("Athenian", "雅典人"),
                             ("Republican", "共和党人"),
                             ("Schumpeter", "熊彼特")):
        row = rows[source]
        check(row["origin"] == "canonical" and row["target"] == expected
              and row["status"] == names.STATUS_LOCKED,
              f"查证 {source} 不发网络请求，直接得到「{expected}」")

    # 4. Full names teach their surname to later units of the same book.
    ms = fake_ms(["Tony Cliff wrote this book.", "Cliff later revised it."])
    first = names.extract_candidates(ms.all_units()[0].source_plain(), "en")
    aliases = names.person_aliases(first)
    check("Tony Cliff" in first and "cliff" in aliases,
          "多词人名的姓氏被记为别名")
    second = names.extract_candidates(ms.all_units()[1].source_plain(), "en",
                                      known_people=aliases)
    check("Cliff" in second, "后文单独出现的 Cliff 仍被识别（复用全书决定）")

    # 5. Caches from the old detector heal themselves and stop leaking English.
    bad = {
        "version": 1, "updated_at": "old", "items": {
            "According": {"source": "According", "target": "", "status": "keep_original",
                          "origin": "not_found", "confidence": "none"},
            "Accordingly": {"source": "Accordingly", "target": "", "status": "keep_original",
                            "origin": "not_found", "confidence": "none"},
            "Athenian": {"source": "Athenian", "target": "雅典", "status": "locked",
                         "origin": "enwiki", "confidence": "high"},
            "Republican": {"source": "Republican", "target": "共和党", "status": "locked",
                           "origin": "enwiki", "confidence": "high"},
            "Stakhanov": {"source": "Stakhanov", "target": "斯达汉诺夫", "status": "locked",
                          "origin": "human", "confidence": "high"},
        },
    }
    store.save_json(store.p_names(ms.book_id), bad)
    fake = fake_ms(["According to the author, Athenian policy changed."])
    _, stats = names.prepare(ms.book_id, fake, list(fake.all_units()),
                             TranslationSettings(names_lookup=False))
    healed = store.read_json(store.p_names(ms.book_id), {})["items"]
    check("According" not in healed and "Accordingly" not in healed,
          "旧缓存里的普通词被清除")
    check(stats["pruned_non_persons"] >= 2, "清理数量写入统计")
    check(healed.get("Athenian", {}).get("target") == "雅典人",
          "旧缓存里的「雅典」被纠正为「雅典人」")
    check(healed.get("Republican", {}).get("target") == "共和党人",
          "旧缓存里的「共和党」被纠正为「共和党人」")
    check(healed.get("Stakhanov", {}).get("target") == "斯达汉诺夫",
          "人工填写的译法不被覆盖")
    hint = names.hints_text([healed["Athenian"], healed["Republican"]])
    check("雅典人" in hint and "共和党人" in hint and "所有格" in hint,
          "提示词说明群体称谓与所有格形态")

    guard = names.system_block()
    check("According" in guard and "Napoleon's" in guard
          and "雅典人" in guard and "共和党人" in guard,
          "本地硬规则覆盖误判、所有格、民族与党派称谓")

    # Regression from the first real Communist Manifesto run: an ordinary
    # publishing phrase was sent to Chinese Wikipedia and cached as a mountain
    # pass name, leaking into the translated title.
    check(not names.extract_candidates("BookCaps™ Study Guides", "en"),
          "Study Guides 不是人名候选，不再发百科查询")
    check(names._is_definitely_not_person("Study Guides"),
          "旧缓存里的 Study Guides 会被清理")

    check(not names.extract_candidates("formed Trades Unions", "en"),
          "Trades Unions 是组织普通词，不再被当作人名")
    check(not names.extract_candidates("All the Powers of old Europe", "en"),
          "the Powers 是政治普通词，不再进入人名缓存")
    real_get_json = names._get_json
    try:
        names._get_json = lambda *a, **k: {"query": {"search": [{
            "title": "吐尔尕特山口", "snippet": "位于新疆的山口"}]}}
        check(names._try_zhwiki(object(), "Study Guides", 1.0) is None,
              "中文维基无拉丁名证据时拒绝采用条目")
        names._get_json = lambda *a, **k: {"query": {"search": [{
            "title": "托尼·克利夫", "snippet": "Tony Cliff 是英国马克思主义者"}]}}
        hit = names._try_zhwiki(object(), "Tony Cliff", 1.0)
        check(bool(hit) and hit[0] == "托尼·克利夫",
              "中文维基有拉丁名证据时仍可采用译名")
    finally:
        names._get_json = real_get_json

    stale = fake_ms(["The English and the French arrived."])
    stale.all_units()[0].translation = "⟦0⟧英国人和法国人到了。"
    data = store.read_json(store.p_names(stale.book_id), {})
    data.setdefault("items", {})["English"] = {
        "source": "English", "target": "", "status": "keep_original",
        "origin": "phase_timeout", "confidence": "none"}
    store.save_json(store.p_names(stale.book_id), data)
    check(not any(x.get("kind") == "unverified_rendering"
                  for x in names.audit(stale, stale.book_id)),
          "旧缓存中的群体称谓不会在报告里刷出几十条误报")

    # 6. Capitalised *topics* are not people. A real Communist Manifesto run
    #    cached 57 such phrases as "keep the Latin original" and the report
    #    showed 60 hints of which nearly all were this class.
    topics = ("Prison Reform was their slogan.",
              "Home Colonies were founded in the west.",
              "Human Nature does not change.",
              "Mother Church blessed the arrangement.",
              "The German Philistines complained bitterly.",
              "French Legitimists joined the spectacle.",
              "Little Icaria collapsed soon after.",
              "They spoke of Socialists, Reason and Commanders.",
              "Hard-won property was defended.")
    for text in topics:
        got = [c for c in names.extract_candidates(text, "en")
               if c not in ("German", "French")]
        check(not got, f"大写普通短语不是人名候选：{text.strip()!r} → {got}")
    for name in ("Reason", "Prison Reform", "Human Nature", "Hard-won",
                 "German Philistines", "French Legitimists", "Little Icaria",
                 "Home Colonies", "Mother Church", "Socialists", "Bolsheviks",
                 "Russia’s", "White Armies", "People’s Commissar"):
        check(names._is_definitely_not_person(name),
              f"旧缓存里的「{name}」会被清理，不再刷报告")
    for name in ("Tony Cliff", "Adam Smith", "Leon Trotsky", "van der Waals",
                 "Saint-Simon", "Petrovsky", "Max Weber"):
        check(names._is_person_candidate(name), f"真人名仍被识别：{name}")

    # 7. One unresolved name may occur in hundreds of units; the report keeps a
    #    few examples per name instead of the first 60 hits of one name.
    many = fake_ms([f"Petrovsky spoke in unit {i}." for i in range(12)])
    for u in many.all_units():
        u.translation = "⟦0⟧他在会上发言。"
    data = store.read_json(store.p_names("names-cap"), {})
    data.setdefault("items", {})["Petrovsky"] = {
        "source": "Petrovsky", "target": "", "status": "keep_original",
        "origin": "not_found", "confidence": "none"}
    store.save_json(store.p_names("names-cap"), data)
    capped = names.audit(many, "names-cap")
    check(len([x for x in capped if "Petrovsky" in x["detail"]]) == 3,
          f"同一个人名最多提示 3 条，实际 {len(capped)} 条")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "false positives / demonyms / possessive / cache healing / wiki evidence / audit / topic phrases"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
