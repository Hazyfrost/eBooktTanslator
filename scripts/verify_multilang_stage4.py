"""Verify Multi-Language Stage 4 (Contract v4) — hermetic, offline.

Covers:
  4.1 alignment_cache  : CACHE_VERSION == "align-v4"; (source_lang, target_lang)
                         participates in the cache key so identical content in
                         different language pairs never collides.
  4.2 references       : EN / JA reference text passes extraction + sampling
                         (no legacy `_cjk_ratio >= 0.15` gate); ZH still works;
                         sentence splitting honours English `.?!`.
  4.3 template_learner : `_is_platitude()` accepts concrete non-Chinese craft
                         rules (→ / quotes / concrete lexical choices) and still
                         rejects vague platitudes; profile carries source_lang
                         and target_lang.
  4.4 studio           : `_sentences(..., target_lang="en")` splits on `.?!`;
                         `_sample_signals(..., target_lang="en")` does not count
                         English text as foreign `latin_pairs`; `_pair_terms`
                         does not inject EN->ZH CORE_TERMS on zh-Hans->en.
  4.5 templates        : FIELD_KEYS / SYNTAX_KEYS additions; merging tpl-physics
                         with zh-Hans->en drops the EN->ZH glossary, en->zh-Hans
                         keeps it.
  4.6 skill_recall     : HARD TARGET-LANGUAGE GATE.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_multilang_stage4.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-stage4-"))))


def check(failures: list[str], ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        failures.append(label)


EN_REF = (
    "The argument of this book is simple and it is stated at the outset. "
    "Every claim about the past is a claim about evidence, and evidence is never neutral. "
    "Historians who forget this mistake their own archive for the world itself. "
    "The chapters that follow trace how that mistake was made, defended, and finally exposed. "
    "None of this is new, but the sequence matters more than the individual facts. "
    "A reader who follows the sequence will see why the conclusion is hard to avoid."
)
JA_REF = (
    "この本の議論は単純であり、冒頭で述べられている。"
    "過去についての主張はすべて証拠についての主張であり、証拠は決して中立ではない。"
    "このことを忘れた歴史家は、自らの文書庫を世界そのものと取り違える。"
    "以下の章では、その取り違えがどのように生まれ、擁護され、最後に暴かれたのかをたどる。"
    "目新しい話ではないが、個々の事実よりも順序が重要である。"
)
ZH_REF = (
    "本书的论证很简单，而且一开头就说明了。"
    "关于过去的一切主张都是关于证据的主张，而证据从来不是中立的。"
    "忘记这一点的史家，会把自己的档案误当成世界本身。"
    "以下各章追溯这一误认如何产生、如何被辩护、又如何最终被揭穿。"
    "这些都不新鲜，但顺序比单个事实更重要。"
)


def main() -> int:
    failures: list[str] = []

    from app import alignment_cache, core_terms, languages, references, skill_recall
    from app import studio, template_learner, templates

    # ---------------- 4.1 alignment_cache --------------------------------
    check(failures, alignment_cache.CACHE_VERSION == "align-v4",
          "4.1 CACHE_VERSION == 'align-v4'")

    ref_text, src_text = "reference body", "source body"
    k_en_zh = alignment_cache.key(ref_text, src_text, None, 40, "en", "zh-Hans")
    k_en_ja = alignment_cache.key(ref_text, src_text, None, 40, "en", "ja")
    k_zh_en = alignment_cache.key(ref_text, src_text, None, 40, "zh-Hans", "en")
    check(failures, k_en_zh != k_en_ja,
          "4.1 same content, (en,zh-Hans) vs (en,ja) -> different cache keys")
    check(failures, k_en_zh != k_zh_en,
          "4.1 same content, (en,zh-Hans) vs (zh-Hans,en) -> different cache keys")
    check(failures, k_en_zh == alignment_cache.key(ref_text, src_text, None, 40, "en", "zh-Hans"),
          "4.1 cache key is stable for the same pair")
    check(failures, k_en_zh == alignment_cache.key(ref_text, src_text, None, 40, "en", "zh"),
          "4.1 cache key normalizes language codes (zh == zh-Hans)")

    alignment_cache.put(k_en_zh, {"pairs": ["zh-result"]})
    alignment_cache.put(k_en_ja, {"pairs": ["ja-result"]})
    got_zh = alignment_cache.get(k_en_zh) or {}
    got_ja = alignment_cache.get(k_en_ja) or {}
    check(failures, got_zh.get("pairs") == ["zh-result"] and got_ja.get("pairs") == ["ja-result"],
          "4.1 cache entries for different pairs do not collide on disk")

    # ---------------- 4.2 references -------------------------------------
    tmp = Path(tempfile.mkdtemp(prefix="et-stage4-ref-"))
    for name, body, lang in (("en.txt", EN_REF, "en"),
                             ("ja.txt", JA_REF, "ja"),
                             ("zh.txt", ZH_REF, "zh-Hans")):
        path = tmp / name
        path.write_text(body, encoding="utf-8")
        paras = references.extract(path, ".txt", lang)
        samples = references._pick_samples(paras, lang)
        check(failures, bool(paras) and bool(samples),
              f"4.2 {lang} reference text passes extraction + sampling "
              f"({len(paras)} paras / {len(samples)} samples)")

    en_paras = references.extract(tmp / "en.txt", ".txt", "en")
    check(failures, references._cjk_ratio(" ".join(en_paras)) < 0.15,
          "4.2 English reference has cjk_ratio < 0.15 (old gate would have rejected it)")
    check(failures, references._script_ok(EN_REF, "en") is True,
          "4.2 _script_ok(EN text, 'en') is True")
    check(failures, references._script_ok(JA_REF, "ja") is True,
          "4.2 _script_ok(JA text, 'ja') is True")
    check(failures, references._script_ok(ZH_REF, "zh-Hans") is True,
          "4.2 _script_ok(ZH text, 'zh-Hans') is True")

    en_sents = references._split_sentences(EN_REF, "en")
    check(failures, len(en_sents) >= 5,
          f"4.2 English sentence split on '.?!' -> {len(en_sents)} sentences")
    zh_sents = references._split_sentences(ZH_REF, "zh-Hans")
    check(failures, len(zh_sents) >= 4,
          f"4.2 Chinese sentence split still works -> {len(zh_sents)} sentences")

    # ---------------- 4.3 template_learner -------------------------------
    concrete_rules = [
        {"trigger": "English relative clause after a noun",
         "operation": "split at the relative pronoun → two sentences, main clause first",
         "literal_pitfall": "keeping the clause chain produces a top-heavy sentence"},
        {"trigger": "Japanese 連体修飾 chain",
         "operation": "「〜という」を切り、修飾節を後置する",
         "literal_pitfall": "直訳すると主語が最後まで現れない"},
        {"trigger": "nominalization of the verb",
         "operation": "restore the verb: 'the implementation of' → 'implement'",
         "literal_pitfall": "noun stacking hides the agent"},
    ]
    for rule in concrete_rules:
        check(failures, template_learner._is_platitude(rule) is False,
              f"4.3 concrete non-Chinese rule accepted: {rule['trigger'][:40]}")
    vague_rules = [
        {"trigger": "长句", "operation": "通顺自然", "literal_pitfall": ""},
        {"trigger": "long sentence", "operation": "be natural and fluent", "literal_pitfall": ""},
        {"trigger": "any", "operation": "faithful to the original", "literal_pitfall": ""},
    ]
    for rule in vague_rules:
        check(failures, template_learner._is_platitude(rule) is True,
              f"4.3 vague platitude still rejected: {rule['operation'][:40]}")

    samples = [
        {"source": "The committee, which had met twice, rejected the proposal.",
         "target": "Der Ausschuss, der zweimal getagt hatte, lehnte den Vorschlag ab."},
        {"source": "He was given the award by the society.",
         "target": "Die Gesellschaft verlieh ihm den Preis."},
    ]
    learned = template_learner.learn_v3(samples, adapter=None, level="quick",
                                        source_lang="en", target_lang="de")
    profile = learned.get("profile") or {}
    check(failures, profile.get("source_lang") == "en" and profile.get("target_lang") == "de",
          "4.3 learned profile includes source_lang / target_lang metadata")

    # ---------------- 4.4 studio -----------------------------------------
    n_en = studio._sentences("First sentence. Second sentence! Third?", target_lang="en")
    check(failures, n_en == 3, f"4.4 _sentences(..., target_lang='en') == 3 (got {n_en})")
    n_zh = studio._sentences("第一句。第二句！第三句？", target_lang="zh-Hans")
    check(failures, n_zh == 3, f"4.4 _sentences(..., target_lang='zh-Hans') == 3 (got {n_zh})")

    en_samples = [
        {"source": "The committee rejected the proposal after two long meetings.",
         "target": "The committee rejected the proposal after two long meetings."},
        {"source": "He was given the award by the society last year.",
         "target": "He was given the award by the society last year."},
    ]
    sig_en = studio._sample_signals(en_samples, target_lang="en")
    check(failures, sig_en.get("latin_pairs") == 0,
          f"4.4 _sample_signals(target_lang='en') latin_pairs == 0 (got {sig_en.get('latin_pairs')})")
    check(failures, sig_en.get("target_sentences", 0) >= 2,
          "4.4 _sample_signals(target_lang='en') counts English sentences")
    zh_samples = [{"source": "The committee rejected the proposal.",
                   "target": "委员会否决了该提案。"}]
    sig_zh = studio._sample_signals(zh_samples, target_lang="zh-Hans")
    check(failures, sig_zh.get("pairs") == 1, "4.4 _sample_signals(target_lang='zh-Hans') still works")

    pairs = [{"source": "The proletariat and the bourgeoisie.",
              "target": "The proletariat and the bourgeoisie."}]
    terms_zh_en = studio._pair_terms(pairs, "zh-Hans", "en")
    check(failures, not terms_zh_en,
          f"4.4 _pair_terms does not inject EN->ZH CORE_TERMS on zh-Hans->en (got {len(terms_zh_en)})")
    check(failures, bool(core_terms.terms_for_pair("en", "zh-Hans")),
          "4.4 core_terms.terms_for_pair('en','zh-Hans') is non-empty (control)")

    # ---------------- 4.5 templates --------------------------------------
    check(failures, "source_lang" in templates.FIELD_KEYS and "target_lang" in templates.FIELD_KEYS,
          "4.5 FIELD_KEYS contains source_lang / target_lang")
    check(failures, "target_idiomatic" in templates.SYNTAX_KEYS
          and "source_faithful" in templates.SYNTAX_KEYS,
          "4.5 SYNTAX_KEYS contains target_idiomatic / source_faithful")

    templates.load()
    tpl = templates.save_template({"name": "Stage4 merge target", "kind": "custom",
                                   "fields": {"style": "balanced"}})
    target_id = tpl["id"]
    merged_zh_en = templates.merge_templates("tpl-physics", target_id,
                                             source_lang="zh-Hans", target_lang="en")
    fields_zh_en = (merged_zh_en.get("template") or {}).get("fields") or {}
    gloss_zh_en = fields_zh_en.get("glossary") or []
    check(failures, not gloss_zh_en,
          f"4.5 merge zh-Hans->en excludes EN->ZH physics glossary (got {len(gloss_zh_en)} rows)")

    merged_en_zh = templates.merge_templates("tpl-physics", target_id,
                                             source_lang="en", target_lang="zh-Hans")
    fields_en_zh = (merged_en_zh.get("template") or {}).get("fields") or {}
    gloss_en_zh = fields_en_zh.get("glossary") or []
    sources = {str(r.get("source", "")).lower() for r in gloss_en_zh if isinstance(r, dict)}
    check(failures, "mass" in sources and "energy" in sources,
          f"4.5 merge en->zh-Hans keeps EN->ZH physics glossary (got {len(gloss_en_zh)} rows)")

    # ---------------- 4.6 skill_recall -----------------------------------
    def learned_tpl(tid: str, target: str, keyword: str) -> dict:
        return {
            "id": tid, "name": tid, "enabled": True, "allow_cross_recall": True,
            "target_lang": target,
            "learned_profile": {
                "schema": "learned-template/v3",
                "source_lang": "en", "target_lang": target,
                "genre_craft": [{
                    "dimension": "句法重组",
                    "trigger": f"relative clause handling for {keyword}",
                    "operation": f"split the clause before {keyword}",
                    "literal_pitfall": "top-heavy sentence",
                    "trigger_keywords": [keyword],
                }],
                "exemplars": [{"source": f"The {keyword} was rejected.",
                               "target": f"The {keyword} was rejected.",
                               "note": "split"}],
            },
        }

    all_tpls = [
        learned_tpl("tpl-zh", "zh-Hans", "committee"),
        learned_tpl("tpl-en", "en", "committee"),
        learned_tpl("tpl-universal", "", "committee"),
    ]
    idx_en = skill_recall.build_skill_index(all_tpls, set(), target_lang="en")
    ids_en = {s.template_id for s in idx_en.skills}
    check(failures, "tpl-en" in ids_en and "tpl-universal" in ids_en,
          f"4.6 target_lang='en' index includes en + universal templates (got {sorted(ids_en)})")
    check(failures, "tpl-zh" not in ids_en,
          "4.6 target_lang='en' NEVER recalls the zh-Hans template")
    check(failures, ids_en <= {"tpl-en", "tpl-universal"},
          "4.6 target_lang='en' index contains ONLY en + universal templates")

    idx_tw = skill_recall.build_skill_index(all_tpls, set(), target_lang="zh-TW")
    ids_tw = {s.template_id for s in idx_tw.skills}
    check(failures, "tpl-zh" not in ids_tw,
          f"4.6 target_lang='zh-TW' NEVER recalls the zh-Hans template (got {sorted(ids_tw)})")
    check(failures, "tpl-universal" in ids_tw,
          "4.6 target_lang='zh-TW' still recalls the universal template")

    hit = skill_recall.recall_for_text(idx_en, "The committee was rejected.")
    hit_ids = {s["template_id"] for s in (hit or {}).get("skills", [])}
    check(failures, "tpl-zh" not in hit_ids,
          "4.6 recall_for_text on the en index never returns the zh-Hans template")

    print()
    if failures:
        print(f"FAILED {len(failures)} check(s):")
        for f in failures:
            print("  - " + f)
        return 1
    print("ALL CHECKS PASSED (Contract v4 stage 4)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
