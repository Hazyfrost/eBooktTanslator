"""Offline checks for rhetoric awareness, reader-friendly styles and guard rails.

Covers the user request:
  * recognise metaphors / proverbs / jokes instead of translating them word by
    word;
  * two new presets: 通俗性著作 and 科普性著作;
  * allow sentence splitting / merging only when meaning is untouched;
  * forbid over-localisation (slang, internet memes, Chinese allusions) and
    keep the foreign voice and professional tone.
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-rhetoric-"))))
os.environ.setdefault("ET_LLM_MOCK", "1")

from app import config, qa, rules, store, templates  # noqa: E402
from app.manuscript import Document, Manuscript, Slot, Unit  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def prompt(settings: TranslationSettings) -> str:
    return rules.system_prompt(settings, "", "", "", "")


def fake_ms(texts: list[str], translations: list[str]) -> Manuscript:
    units = [Unit(unit_id=f"d000-u{i:04d}", doc_id="d000", kind="paragraph",
                  chapter="Ch", order=i, slots=[Slot(0, t, False)],
                  translation=f"⟦0⟧{z}" if z else None)
             for i, (t, z) in enumerate(zip(texts, translations))]
    return Manuscript(book_id="rhetoric-check", title="T", source_epub="", opf_path="",
                      documents=[Document(doc_id="d000", path="d000.xhtml",
                                          title="Ch", spine_order=0, units=units)])


def main() -> int:
    # 1. Settings accept all four styles and the new rhetoric dial.
    defaults = TranslationSettings()
    check(defaults.style == "literal" and defaults.rhetoric == "aware",
          "默认仍是直译优先，修辞识别默认开启")
    for style in ("literal", "balanced", "popular", "popular_science"):
        check(TranslationSettings(style=style).style == style,
              f"文风档位可用：{style}")
    for mode in ("aware", "conservative", "off"):
        check(TranslationSettings(rhetoric=mode).rhetoric == mode,
              f"修辞档位可用：{mode}")

    # 2. Prompt text: reader-friendly presets add sentence flow, others don't.
    p_lit = prompt(TranslationSettings())
    p_pop = prompt(TranslationSettings(style="popular"))
    p_sci = prompt(TranslationSettings(style="popular_science"))
    check("严格直译优先" in p_lit and "【中文句法" in p_lit
          and "【中文句式】" not in p_lit,
          "直译档保留用词直译，句法仍按中文习惯重组")
    check("通俗性著作" in p_pop and "【中文句式】" in p_pop,
          "通俗档明确允许拆长句／并短句")
    check("科普性著作" in p_sci and "限定条件" in p_sci and "【中文句式】" in p_sci,
          "科普档要求定义与限定条件不丢")
    p_off = prompt(TranslationSettings(style="popular", rhetoric="off"))
    check("不做修辞层面的改写" in p_off and "【中文句式】" not in p_off,
          "关闭修辞改写时连句式调整一并关闭")

    # 2b. Chinese syntax rebuilding is the default, logic fidelity always on.
    check(defaults.syntax_mode == "chinese", "默认按中文句法重组语序")
    check("【逻辑保真" in p_lit and "限定与量化" in p_lit
          and "不得把并列改成因果" in p_lit, "逻辑保真常驻且高于文风")
    for token in ("时间、地点、条件", "抽象名词短语改成中文动词短语",
                  "不必要的被动语态", "省掉重复的第三人称代词",
                  "不要见 and／but／which", "汉语虚词是重建句法",
                  "语气词", "「了」不只表示过去式", "的／地／得", "别……了",
                  "原文的破折号", "不要逐字照搬成「——」"):
        check(token in p_lit, f"中文句法规则包含：{token}")
    check("同专制制度作斗争" in p_lit, "抽象名词转动词短语给出示例")
    p_src = prompt(TranslationSettings(syntax_mode="source"))
    check("【源语序保留】" in p_src and "【中文句法" not in p_src,
          "选保留源语序后不再要求重组句法")
    check("【逻辑保真" in p_src, "保留源语序时逻辑保真仍然常驻")

    # 3. Rhetoric and anti-localisation rules survive every combination.
    aware = prompt(TranslationSettings(rhetoric="aware"))
    check("主动识别修辞" in aware and "明喻" in aware and "幽默" in aware
          and "反讽" in aware and "双关" in aware,
          "识别修辞档覆盖比喻、谚语、幽默、反讽与双关")
    check("表达效果与意象" in aware and "不硬套成语" in aware,
          "以表达效果为准，不硬套中文成语")
    check("对仗工整" in aware and "它们已经被打破了" in aware,
          "修辞档要求对仗与音韵，并给出排比示例")
    check("不要一句被动一句主动" in aware, "防止同一复现句式一半被动一半主动")
    check("不要换成本土笑话" in aware, "幽默不换成本土笑话")
    for name, text in (("literal", p_lit), ("popular", p_pop),
                       ("popular_science", p_sci), ("off", p_off)):
        check("禁止过度本土化" in text and "网络用语" in text
              and "外国文风" in text and "专业性" in text,
              f"{name} 档都保留本土化边界与专业性平衡")

    # 4. The unique <SOURCE_MARKED> contract is untouched by the new blocks.
    unit = Unit(unit_id="d000-u0000", doc_id="d000", kind="paragraph",
                chapter="Ch", order=0, slots=[Slot(0, "He fought like a lion.", False)])
    up = rules.user_prompt(unit, {}, TranslationSettings(style="popular"), "T")
    check(up.count("<SOURCE_MARKED>") == 1 and up.count("</SOURCE_MARKED>") == 1,
          "新增提示词区块没有伪造第二个待译区块")

    # 5. Templates: whitelist, inheritance, prompt card and old-install seeding.
    check("rhetoric" in templates.FIELD_KEYS, "模板字段白名单包含修辞档位")
    norm = templates.normalize_fields({"style": "popular_science", "rhetoric": "aware"})
    check(norm.get("style") == "popular_science" and norm.get("rhetoric") == "aware",
          "模板正确保存新文风与修辞值")
    check("rhetoric" not in templates.normalize_fields({"rhetoric": "wild"}),
          "未知修辞值被白名单拒绝")
    applied = templates.apply_fields(TranslationSettings(), {
        "style": "popular", "rhetoric": "conservative"})
    check(applied.style == "popular" and applied.rhetoric == "conservative",
          "套用模板会写入本书设置")
    card = templates.prompt_text({"enabled": True, "name": "科普", "kind": "discipline",
                                  "chain": ["科普"], "fields": {
                                      "style": "popular_science", "rhetoric": "aware"}})
    check("文风=科普著作" in card and "修辞=识别修辞" in card,
          "模板卡对模型明确标出文风与修辞")

    os.environ["ET_DATA_DIR"] = str(Path(tempfile.mkdtemp(prefix="et-rhetoric-seed-")))
    store.save_json(config.TEMPLATES_FILE, {
        "version": 1, "seeded": True, "seed_version": 1,
        "requirements": [], "templates": [], "bindings": {},
    })
    seeded = templates.load()
    ids = {str(t.get("id", "")) for t in seeded["templates"]}
    check("tpl-popular" in ids and "tpl-popsci" in ids,
          "老用户的模板库也一次性补入通俗／科普模板")
    check(seeded.get("seed_version") == 2, "迁移只做一次")
    store.save_json(config.TEMPLATES_FILE, seeded)
    data2 = store.read_json(config.TEMPLATES_FILE, {})
    data2["templates"] = [t for t in data2["templates"]
                          if t.get("id") not in ("tpl-popular", "tpl-popsci")]
    store.save_json(config.TEMPLATES_FILE, data2)
    ids2 = {str(t.get("id", "")) for t in templates.load()["templates"]}
    check("tpl-popular" not in ids2, "用户删掉的内置模板不会被复活")

    # 6. QA hints: clear over-localisation and lost similes, but no false alarm
    #    on ordinary Chinese idioms, and no structural failure from a hint.
    ms = fake_ms(
        ["This plan is a Trojan horse. It works like a machine.",
         "The two sides reached the same conclusion.",
         "His argument is like a castle in the air."],
        ["这个方案是特洛伊木马，像机器一样运转。",
         "双方得出了同样的结论，真是一石二鸟。",
         "他的论证直接封神。"],
    )
    report = qa.run_checks(ms, [])
    check(report["ok"] is True, "文风提示不影响结构通过判定")
    risk_units = {x["unit_id"] for x in report["localization_risks"]}
    check("d000-u0002" in risk_units, "网络用语「直接封神」被提示")
    check("d000-u0001" not in risk_units, "普通成语「一石二鸟」不误报")
    hint_units = {x["unit_id"] for x in report["rhetoric_hints"]}
    check("d000-u0001" not in hint_units, "保留「像机器一样」不算意象丢失")
    check("d000-u0002" in hint_units, "明喻译成无意象表达时给出提示")

    # 7. UI wiring.
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="draftRhetoric"', 'value="popular"', 'value="popular_science"',
                  'id="tplRhetoric"', 'id="draftSyntax"', 'id="tplSyntax"'):
        check(token in html, f"界面包含 {token}")
    for token in ('rhetoric: $("draftRhetoric").value',
                  '$("draftRhetoric").value = f.rhetoric',
                  'put("rhetoric", $("tplRhetoric").value)',
                  'syntax_mode: $("draftSyntax").value',
                  '$("draftSyntax").value = f.syntax_mode',
                  'put("syntax_mode", $("tplSyntax").value)'):
        check(token in js, f"前端读写 {token}")

    check("syntax_mode" in templates.FIELD_KEYS,
          "模板字段白名单包含句法档位")
    check(templates.normalize_fields({"syntax_mode": "wild"}) == {},
          "未知句法值被白名单拒绝")
    check(templates.normalize_fields({"syntax_mode": "source"}).get("syntax_mode") == "source",
          "模板可保存「保留源语序」")
    check(templates.apply_fields(TranslationSettings(), {"syntax_mode": "source"}).syntax_mode == "source",
          "套用模板会写入句法档位")
    card2 = templates.prompt_text({"enabled": True, "name": "句法", "kind": "custom",
                                   "chain": ["句法"], "fields": {"syntax_mode": "chinese"}})
    check("句法=中文句法重组" in card2, "模板卡标出句法档位")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "style presets / rhetoric / localisation guard / templates / QA / UI"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
