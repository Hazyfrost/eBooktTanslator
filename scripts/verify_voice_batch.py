"""Offline checks: author-voice filtering and batch category templates.

A published book contains the translator's preface, editor notes and publisher
matter. Learning a "translation method" from those imitates the wrong voice, so
the studio classifies each block and excludes everything that is not the
author's own text (or a quotation the author chose to include).

Batch mode pairs several (original, Chinese edition) couples and merges their
method into one category-level template, with terms kept only when the same
rendering appears in more than one book.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-voice-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import studio, voice  # noqa: E402
from app.main import app  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-voice-files-"))
client = TestClient(app, base_url="http://127.0.0.1")

CONTAINER = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""


def make_epub(path: Path, title: str, paragraphs: list[str]) -> Path:
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"
         version="2.0" unique-identifier="b">
  <metadata><dc:title>{title}</dc:title><dc:language>en</dc:language>
    <dc:identifier id="b">{title}</dc:identifier></metadata>
  <manifest><item id="c" href="c.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="c"/></spine>
</package>"""
    doc = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>C</title></head><body>'
           + "".join(f"<p>{p}</p>" for p in paragraphs) + "</body></html>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("content.opf", opf)
        z.writestr("c.xhtml", doc)
    return path


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    print("---------- 1. 内容归属分类 ----------")
    cases = [
        ("译者序\n本书的翻译历时三年。", voice.TRANSLATOR),
        ("译者注：此处原文为拉丁语。", voice.TRANSLATOR),
        ("编者按：本篇曾刊于 1932 年。", voice.EDITOR),
        ("Foreword by Eric Hobsbawm", voice.EDITOR),
        ("出版说明\n本书根据 1932 年德文版排印。", voice.PUBLISHER),
        ("All rights reserved. ISBN 978-0-00-000000-0", voice.PUBLISHER),
        ("The state is a product of society at a certain stage of development.", voice.AUTHOR),
        ('“History repeats itself, first as tragedy, then as farce.”', voice.QUOTED),
    ]
    for text, expected in cases:
        row = voice.classify(text, "en" if text.isascii() else "zh")
        check(row["voice"] == expected, f"分类 {text[:22]!r} → {row['voice']}（期望 {expected}）")
    check(voice.allowed(voice.AUTHOR) and voice.allowed(voice.QUOTED)
          and not voice.allowed(voice.TRANSLATOR)
          and not voice.allowed(voice.PUBLISHER),
          "只有作者与作者引文可用于学习")

    # model refinement on an ambiguous front-matter block
    class FakeAdapter:
        name = "fake"
        def complete(self, system, user, purpose="translate"):
            class R: payload = {"blocks": [{"i": 1, "voice": "translator", "why": "译者说明"}]}
            return R()
    rows = [{"excerpt": "A note about this edition.", "voice": voice.UNKNOWN,
             "confidence": "low", "reason": "前置"}]
    voice.refine(FakeAdapter(), rows)
    check(rows[0]["voice"] == voice.TRANSLATOR, "低置信度的前置内容交给模型判定")

    print("---------- 2. 单本学习会剔除译者与出版方内容 ----------")
    body = ["The state is a product of society at a certain stage of development.",
            "In 1917 the Bolsheviks took power in Petrograd.",
            "Trotsky wrote in 1923 about the plan for industry.",
            "By 1936 the five-year plan had failed."]
    original = make_epub(TMP / "book1.epub", "Voice Book",
                         ["Publisher's Note: This edition is licensed. All rights reserved. ISBN.",
                          *body])
    reference = TMP / "book1-zh.txt"
    reference.write_text("\n\n".join([
        "译者序\n本书的翻译历时三年，个别术语按通行译法处理。",
        "出版说明\n本书根据 1932 年德文版排印。",
        "国家是社会发展一定阶段的产物。",
        "1917 年，布尔什维克在彼得格勒夺取了政权。",
        "1923 年，托洛茨基写到了工业计划。",
        "到 1936 年，五年计划已经失败。",
        "译者附言：本版有删节。",
    ]), encoding="utf-8")
    with reference.open("rb") as fh:
        r = client.post("/api/template-studio/analyze",
                        files={"reference": ("book1-zh.txt", fh, "text/plain"),
                               "original": ("book1.epub", original.read_bytes(),
                                            "application/epub+zip")},
                        data={"name": "Voice 单本", "book_id": "", "use_model": "true"})
    check(r.status_code == 200, f"单本分析成功：{r.text[:140]}")
    session = r.json()["session"]
    stats = session.get("stats") or {}
    check(stats.get("author_pairs", 0) >= 3,
          f"作者的三个正文段落仍被用于学习（{stats.get('author_pairs')}）")
    excluded = session.get("excluded") or []
    voices = {x.get("voice") for x in excluded}
    check(voice.TRANSLATOR in voices, "译者序／译注被排除")
    check(voice.PUBLISHER in voices, "出版说明被排除")
    joined = json.dumps(session.get("samples"), ensure_ascii=False)
    check("本书的翻译历时三年" not in joined and "本版有删节" not in joined,
          "译者增补段落没有进入学习样例")
    check("1932 年德文版排印" not in joined, "出版说明没有进入学习样例")
    check(session.get("voice_stats", {}).get(voice.TRANSLATOR, 0) >= 1,
          "会话统计里记录了译者内容数量")

    print("---------- 3. 批量合并为一类书籍模板 ----------")
    original2 = make_epub(TMP / "book2.epub", "Second Book", [
        "The party is the vanguard of the working class.",
        "In 1905 the first soviet appeared in Petersburg.",
        "The state withered away after the revolution.",
    ])
    reference2 = TMP / "book2-zh.txt"
    reference2.write_text("\n\n".join([
        "译者序\n本卷据 1951 年俄文版译出。",
        "党是工人阶级的先锋队。",
        "1905 年，第一个苏维埃在彼得堡出现。",
        "革命之后，国家逐渐消亡。",
    ]), encoding="utf-8")
    files = [("references", ("book1-zh.txt", reference.read_bytes(), "text/plain")),
             ("references", ("book2-zh.txt", reference2.read_bytes(), "text/plain")),
             ("originals", ("book1.epub", original.read_bytes(), "application/epub+zip")),
             ("originals", ("book2.epub", original2.read_bytes(), "application/epub+zip"))]
    rb = client.post("/api/template-studio/analyze-batch", files=files,
                     data={"original_map": "0,1", "name": "通用历史学模板",
                           "use_model": "true"})
    check(rb.status_code == 200, f"批量接口成功：{rb.text[:160]}")
    batch = rb.json()["session"]
    check(batch.get("kind") == "category", "批量结果是「一类书籍」模板会话")
    check(len(batch.get("books") or []) == 2, "两本书都记录在会话里")
    check(all(not b.get("error") for b in batch.get("books") or []), "两本书都配对成功")
    check(bool(batch.get("method")), "合并出了通用方法要点")
    check((batch.get("stats") or {}).get("pairs", 0) >= 5,
          f"两本书累计配对 {((batch.get('stats') or {}).get('pairs'))} 段")
    ex_voices = {x.get("voice") for x in (batch.get("excluded") or [])}
    check(voice.TRANSLATOR in ex_voices,
          f"批量结果在会话级汇总排除项，含译者内容：{sorted(ex_voices)}")
    check(bool(batch.get("voice_stats")), "批量结果汇总了内容归属统计")
    saved = client.post(f"/api/template-studio/{batch['id']}/save",
                        json={"name": "通用历史学模板", "kind": "discipline"}).json()
    fields = (saved.get("template") or {}).get("fields") or {}
    check("适用范围" in fields.get("custom_instructions", ""),
          "通用模板里注明适用范围与书籍数量")
    check("通用" in fields.get("custom_instructions", "")
          or "方法" in fields.get("custom_instructions", ""),
          "通用模板包含合并后的方法要点")

    print("---------- 4. 术语合并与冲突 ----------")
    merged, conflicts = studio._merge_glossary([
        {"name": "A", "glossary": [{"source": "capital", "target": "资本"},
                                   {"source": "state", "target": "国家"}]},
        {"name": "B", "glossary": [{"source": "capital", "target": "资本"},
                                   {"source": "state", "target": "政权"}]},
        {"name": "C", "glossary": [{"source": "capital", "target": "资本"}]},
    ])
    pairs = {row["source"]: row["target"] for row in merged}
    check(pairs.get("capital") == "资本", "两本以上一致的术语进入通用术语表")
    check(len([c for c in conflicts if c["source"] == "state"]) == 1,
          "同一术语的多种译法记为冲突而不是强行合并")
    single, _ = studio._merge_glossary([{"name": "A", "glossary": [
        {"source": "party", "target": "党"}]}])
    check(single and single[0]["source"] == "party", "只有一本书时保留该书术语")

    print("---------- 5. 失败与界面 ----------")
    bad_ref = TMP / "bad.txt"
    bad_ref.write_text("只有一句中文，没有对应原文。", encoding="utf-8")
    bad = client.post("/api/template-studio/analyze-batch",
                      files=[("references", ("bad.txt", bad_ref.read_bytes(), "text/plain"))],
                      data={"original_map": "-1", "name": "失败批次", "use_model": "false"})
    check(bad.status_code == 400, "没有任何一本配对成功时明确报错")

    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="queueList"', 'id="btnQueueStart"', 'id="btnLearnAnalyze"',
                  'id="learnRefs"', 'id="parDiffs"'):
        check(token in html, f"界面包含 {token}")
    for token in ("function loadQueue", "function addLearnJob",
                  "/api/template-studio/queue",
                  "已排除的非作者内容", "class='excluded-fold'"):
        check(token in js, f"前端包含 {token}")
    css = (ROOT / "app/static/style.css").read_text(encoding="utf-8")
    check(".excluded-fold" in css and ".excluded-list" in css,
          "已排除内容默认折叠且可展开")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "voice classification / exclusion / "
                                           "author pairs / batch merge / glossary conflict / UI"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
