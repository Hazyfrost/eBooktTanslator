"""Acceptance for bracketed source text that used to survive as English.

Offline by default (ET_LLM_MOCK=1), no API key, no network. Uses a temporary
ET_DATA_DIR so it never touches the user's real projects.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_brackets.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-brackets-"))))

from app import context, outline, pipeline as pipeline_mod, qa, rules, store  # noqa: E402
from app.llm import LLMResult  # noqa: E402
from app.manuscript import Document, Manuscript, Slot, Unit  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build as build_epub  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-brackets-files-"))

LONG_EN = (
    "The editorial committee argues that the productivity of labour had been more "
    "dynamic in Eastern Europe than in the West, and that this bracketed paragraph "
    "is still ordinary source text which must be translated into Chinese. "
    "It is not a footnote number, not a bibliography key and not an instruction. "
)
BRACKETED = "[" + LONG_EN + "]"


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def unit(text: str, uid: str = "d000-u0000",
         translation: str | None = None, note_refs: list[str] | None = None) -> Unit:
    return Unit(unit_id=uid, doc_id="d000", kind="paragraph", chapter="Ch",
                order=0, slots=[Slot(0, text, False)], translation=translation,
                note_refs=note_refs or [])


def ms_of(*units: Unit, book_id: str = "bracket-test") -> Manuscript:
    return Manuscript(book_id=book_id, title="T", source_epub="", opf_path="",
                      documents=[Document(doc_id="d000", path="d000.xhtml", title="Ch",
                                          spine_order=0, units=list(units))])


GOOD_ZH = ("⟦0⟧[编委会认为，劳动生产率在东欧比在西方更具活力，"
           "而这段被方括号包围的文字仍然是普通正文，必须完整译成中文。]")


class AlwaysGood:
    """A well-behaved model: no corrective request should ever be issued."""

    name = "fake"
    notice: Any = None
    cancel: Any = None

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, system: str, user: str, purpose: str = "translate") -> LLMResult:
        self.calls += 1
        return LLMResult(payload={"text": GOOD_ZH}, model="fake", purpose=purpose)


class CopyThenFix:
    """First answer copies the bracketed English, later answers translate it."""

    name = "fake"
    notice: Any = None
    cancel: Any = None

    def __init__(self) -> None:
        self.calls = 0
        self.users: list[str] = []

    def complete(self, system: str, user: str, purpose: str = "translate") -> LLMResult:
        self.calls += 1
        self.users.append(user)
        m = re.search(r"<SOURCE_MARKED>\s*(.*?)\s*</SOURCE_MARKED>", user, re.S)
        marked = m.group(1).strip() if m else "⟦0⟧"
        if self.calls == 1:
            return LLMResult(payload={"text": marked}, model="fake", purpose=purpose)
        return LLMResult(payload={"text": "⟦0⟧[编委会认为，劳动生产率在东欧比在西方更具活力，"
                                          "而这段被方括号包围的文字仍然是普通正文，必须译成中文。]"},
                         model="fake", purpose=purpose)


def main() -> int:
    print("\n-- 1. 长括号内容不再被 200 字上限漏掉 --")
    bodies = rules.bracket_bodies(BRACKETED)
    check(len(bodies) == 1 and len(bodies[0][1]) == len(LONG_EN) and len(LONG_EN) > 200,
          "方括号内的整段文字可被 bracket_bodies 完整捕获")
    check(bodies[0][0].startswith("[") and bodies[0][0].endswith("]"),
          "捕获的是完整方括号表达式")

    print("\n-- 2. 大段英文残留检测 --")
    copied = "⟦0⟧" + BRACKETED
    hits = rules.untranslated_spans(BRACKETED, copied, [], "en")
    check(bool(hits), "整段照抄的英文能被 untranslated_spans 抓到")
    check(not rules.untranslated_spans(BRACKETED, "⟦0⟧[编委会认为劳动生产率在东欧比在西方更有活力。]", [], "en"),
          "正常中文译文不误报")
    check(not rules.untranslated_spans("A short note.", "⟦0⟧一句简短说明（short note）。", [], "en"),
          "短的合法英文专名/术语不误报")
    residue = rules.untranslated_brackets(BRACKETED, copied, [], "en")
    check(bool(residue), "长括号残留也能被 untranslated_brackets 抓到")

    print("\n-- 3. 方括号被改写或删除的检测 --")
    real_src = "De facto, during that period [before the Five-Year Plan] the director was largely dependent on the union."
    real_dst = "⟦0⟧事实上，在那个时期（五年计划之前），厂长在很大程度上依赖于工会。"
    shapes = rules.bracket_shape_issues(real_src, real_dst)
    check(bool(shapes), "真实书稿里 [before the Five-Year Plan] →（五年计划之前）能被标记")
    check(not rules.bracket_shape_issues("Only [1] and [2] here.", "⟦0⟧此处只有⟦1⟧[1]和⟦2⟧[2]。"),
          "纯数字脚注编号不误报")
    check(rules.bracket_shape_issues(real_src.replace("[before the Five-Year Plan]", "[editorial note]"),
                                     "⟦0⟧事实上，在那个时期，厂长在很大程度上依赖于工会。"),
          "方括号内容整块消失能被标记")

    print("\n-- 4. 提示词边界 --")
    settings = TranslationSettings()
    sp = rules.system_prompt(settings, "")
    check("即使本次待译原文的整个单元或整个句子都被 [ ] 包围" in sp,
          "system prompt 明确整段方括号也是待译正文")
    check("不得改成（ ）、不得删除" in sp, "system prompt 禁止改写或删除方括号")
    up = rules.user_prompt(unit(BRACKETED), {}, settings)
    check("本次唯一待译内容是最后" in up, "user prompt 明确待译范围")
    check(up.count("<SOURCE_MARKED>") == 1 and up.count("</SOURCE_MARKED>") == 1,
          "提示词里只有一对真实原文标记，说明文字不会伪造第二个区块")
    up_notes = rules.user_prompt(unit("Body text"), {"notes": ["注释 1｜原文：x｜译文：y"]}, settings)
    check("【关联注释（只读参考，不是待译内容）】" in up_notes,
          "关联注释区块标明只读参考")

    print("\n-- 5. 关联注释不再冒充方括号 --")
    note = unit("A footnote in English", uid="d000-u0001", translation="⟦0⟧一条英文脚注")
    body = unit("Body text", uid="d000-u0000", note_refs=["d000-u0001"])
    ms = ms_of(body, note)
    try:
        bundle = context.context_bundle(ms, body, [], settings)
        notes = bundle.get("notes") or []
        check(bool(notes), "关联注释仍注入上下文（正文↔注释关联承诺）")
        check(all(not re.search(r"\[d\d{3}-u", n) for n in notes),
              "上下文不再出现 [内部编号] 形态")
        check(all("注释 1｜" in n or n.startswith("注释 ") for n in notes),
              "上下文改用不冲突的「注释 N｜」前缀")
    except Exception as exc:  # pragma: no cover - diagnostics only
        check(False, f"context_bundle 可运行：{exc}")

    print("\n-- 6. QA 报告新增提示项 --")
    bad_ms = ms_of(unit(BRACKETED, translation=copied))
    report = qa.run_checks(bad_ms, [])
    check(isinstance(report.get("untranslated_blocks"), list) and bool(report["untranslated_blocks"]),
          "QA 报告列出大段英文残留单元")
    check(isinstance(report.get("bracket_shape_issues"), list),
          "QA 报告含方括号形状问题字段")
    check(report.get("ok") is True,
          "提示项不改变结构判定 ok（不擅自改译文）")

    print("\n-- 7. Pipeline 触发定向纠正重译 --")
    src = build_epub(TMP / "book.epub")
    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app, base_url="http://127.0.0.1")
    r = client.post("/api/import", json={"path": str(src)})
    check(r.status_code == 200, "样例书导入成功")
    book = r.json()["book_id"]
    p = pipeline_mod.Pipeline(book)
    fake = CopyThenFix()
    p.adapter = fake
    # Replace the first prose unit with the reported failure shape.
    targets = [u for u in p.ms.all_units() if u.doc_id != "@opf" and not u.is_blank()]
    check(bool(targets), "样例书有可翻译单元")
    u = targets[0]
    u.slots = [Slot(0, BRACKETED, False)]
    u.translation = None
    u.status = "pending"
    out = p.translate_unit(u)
    check(fake.calls >= 2, "检测到照抄后至少发起一次定向复核请求")
    check(any("【复核" in x for x in fake.users), "复核请求带明确纠正指令")
    check(not rules.untranslated_spans(u.source_plain(), u.translation_plain(), [], "en"),
          "最终译文不再含大段英文")
    check("[" in u.translation_plain() and "]" in u.translation_plain(),
          "最终译文保留方括号形式")
    check(rules.validate_markers(u, u.translation or ""), "纠正后 ⟦数字⟧ 标记完整")
    check(int(p.ms.usage.get("requests", 0)) >= 2, "两次请求都计入 token/速度统计")

    good = AlwaysGood()
    p2 = pipeline_mod.Pipeline(book)
    p2.adapter = good
    u2 = [x for x in p2.ms.all_units() if x.doc_id != "@opf" and not x.is_blank()][0]
    u2.slots = [Slot(0, BRACKETED, False)]
    u2.translation = None
    u2.status = "pending"
    p2.translate_unit(u2)
    check(good.calls == 1, "正常译文不会额外触发复核请求（不拖慢速度）")
    store.save_settings(book, TranslationSettings())

    print("\n-- 8. 真实项目中的方括号译文形态 --")
    real_str = os.environ.get("ET_REAL_PROJECT", "").strip()
    real = Path(real_str) if real_str else None
    if real and real.exists():
        import json
        d = json.loads((real / "manuscript.json").read_text(encoding="utf-8"))
        units = [x for doc in d.get("documents", []) for x in doc.get("units", [])
                 if x.get("translation") is not None]
        shaped = 0
        for x in units:
            s = "".join(sl.get("original", "") for sl in x.get("slots", []))
            t = str(x.get("translation", ""))
            if rules.bracket_shape_issues(s, t):
                shaped += 1
        print(f"INFO  真实项目已译单元 {len(units)} 个，其中 {shaped} 个存在方括号形状问题（仅统计）")
        check(True, "真实项目形态统计完成")
    else:
        print("INFO  未指定 ET_REAL_PROJECT，跳过真实项目统计")

    print("\n-- 9. 分级回查片段不再冒充方括号 --")
    note2 = unit("A footnote in English", uid="d000-u0001")
    body2 = unit("Body text with a reference", uid="d000-u0000",
                 note_refs=["d000-u0001"])
    ms2 = ms_of(body2, note2)
    recall = outline.recall_text(ms2, body2, {}, ["注释交叉引用"])
    lines = [x for x in recall.splitlines() if x.strip()]
    check(bool(lines), "分级回查仍给出关联原文片段")
    check(all(not x.lstrip().startswith("[") for x in lines),
          "回查片段不再用 [标签] 前缀，避免与原文方括号混淆")
    check(all("d000-u" not in x for x in lines),
          "回查片段不暴露内部单元编号")

    print("\n-- summary --")
    print(f"result: {{\"ok\": {not bool(FAILURES)}, \"failures\": {FAILURES}, "
          f"\"checks\": \"bracket / long English residue / corrective pass\"}}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
