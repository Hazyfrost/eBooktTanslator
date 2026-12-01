"""Offline checks for emotional force and embedded foreign-language snippets."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-emotion-"))))
os.environ.setdefault("ET_LLM_MOCK", "1")

from app import foreign, qa, rules  # noqa: E402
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
    return Manuscript(book_id="emotion-foreign-check", title="T", source_epub="",
                      opf_path="", source_language="en",
                      documents=[Document(doc_id="d000", path="d000.xhtml",
                                          title="Ch", spine_order=0, units=units)])


def main() -> int:
    defaults = TranslationSettings()
    check(defaults.emotion_tone is True
          and defaults.foreign_language_policy == "keep_annotate",
          "感情色彩保留与外文括注默认开启")

    p = prompt(defaults)
    check("【感情色彩" in p and "反问句仍译成反问" in p and "煽动" in p,
          "系统提示词要求反问、号召、煽动保留原有力度")
    check("【非主语言片段" in p and "法语：中文译意" in p and "⟪T:⟫" in p,
          "系统提示词给出「原文（语种：译意）」格式并禁止用原词标记处理外语")
    p_off = prompt(TranslationSettings(emotion_tone=False, foreign_language_policy="off"))
    check("【感情色彩" not in p_off and "【非主语言片段" not in p_off,
          "两个开关关闭后相关规则不再注入")
    p_only = prompt(TranslationSettings(foreign_language_policy="translate_only"))
    check("直接译出外文片段" in p_only and "法语：中文译意" not in p_only,
          "只译模式不要求保留原文与语种")

    fr = foreign.detect_spans("We said c'est la lutte today.", "en")
    check(any(x["code"] == "fr" and x["text"] == "c'est la lutte" for x in fr),
          f"英语正文中的法语短语被识别：{fr}")
    de = foreign.detect_spans("Der Klassenkampf ist da.", "en")
    check(any(x["code"] == "de" for x in de),
          f"英语正文中的德语句子被识别：{de}")
    plain = foreign.detect_spans("The State will wither away.", "en")
    check(not plain, f"普通英语句子不误报为外文：{plain}")
    ru = foreign.detect_spans("Он писал о государстве.", "en")
    check(any(x["code"] == "ru" for x in ru), "西里尔字母片段识别为俄语")
    hint = foreign.prompt_hint("Il a dit c'est la lutte.", "en")
    check("法语" in hint and "原样保留" in hint, "单元提示给出语种与保留要求")
    check(not foreign.prompt_hint("Il a dit c'est la lutte.", "en", policy="off"),
          "关闭外文规则时不注入提示")

    bad = fake_ms(
        ["They said c'est la lutte!", "Comrades! How can you remain silent? We must rise!"],
        ["他们说这是斗争。", "同志们，请安静。"])
    rep = qa.run_checks(bad, [])
    check(len(rep["foreign_language_hints"]) >= 1
          and rep["foreign_language_hints"][0]["kind"] == "foreign_text_missing",
          f"外文原文被译掉时报告提示：{rep['foreign_language_hints']}")
    check(any(x["kind"] == "rhetorical_question_flattened"
              for x in rep["emotion_tone_hints"]),
          f"反问被压平为陈述时报告提示：{rep['emotion_tone_hints']}")
    check("foreign_language_hints" in rep and "emotion_tone_hints" in rep
          and "toc_labels" in rep,
          "报告新增外文、感情色彩、目录标签字段")

    good = fake_ms(
        ["They said c'est la lutte!", "Comrades! How can you remain silent? We must rise!"],
        ["他们说 c'est la lutte（法语：这是斗争）。",
         "同志们！你们怎么能沉默？我们必须起来！"])
    rep2 = qa.run_checks(good, [])
    check(not rep2["foreign_language_hints"],
          f"保留原文并标注语种后不再提示：{rep2['foreign_language_hints']}")
    check(not rep2["emotion_tone_hints"],
          f"反问与号召语气保留后不再提示：{rep2['emotion_tone_hints']}")

    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    main_py = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    for dom_id in ("emotionTone", "foreignPolicy"):
        check(dom_id in html and f'$("{dom_id}")' in js,
              f"前端控件接线完整：{dom_id}")
    check("foreign_language_policy:" in js and "emotion_tone:" in js,
          "前端设置读写包含新字段")
    check("emotion_tone_enabled" in main_py and "foreign_language_enabled" in main_py,
          "状态接口声明新能力")

    print(("PASS" if not FAILURES else "FAIL") + f" verify_emotion_foreign: {len(FAILURES)} failure(s)")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
