"""Offline checks for the paired Chinese-edition feature (translation memory).

An existing Chinese translation of *the same book* is uploaded in the template
tab, aligned paragraph by paragraph against the untranslated source, confirmed
by a human, and then injected only for the matching unit. The checks below pin
that contract: conservative alignment, human confirmation, per-unit injection,
no leaking into other units, and a template that carries the derived method.
"""
from __future__ import annotations

import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-parallel-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import batching, parallel, references, rules, store, templates  # noqa: E402
from app.main import app  # noqa: E402
from app.manuscript import Document, Manuscript, Slot, Unit  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-parallel-files-"))
client = TestClient(app, base_url="http://127.0.0.1")

CONTAINER = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"
         version="2.0" unique-identifier="bookid">
  <metadata><dc:title>Parallel Fixture</dc:title><dc:language>en</dc:language>
    <dc:identifier id="bookid">et-parallel-fixture</dc:identifier></metadata>
  <manifest><item id="ch1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="ch1"/></spine>
</package>"""

PARAS = [
    ("p1", "In 1917 the Bolsheviks took power in Petrograd."),
    ("p2", "Trotsky wrote in 1923 about the plan for industry."),
    ("p3", "Lenin argued that the state would wither away."),
    ("p4", "By 1936 the five-year plan had failed."),
]
DOC = ('<?xml version="1.0" encoding="utf-8"?>\n'
       '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch</title></head><body>'
       + "".join(f"<p id='{pid}'>{text}</p>" for pid, text in PARAS)
       + "</body></html>")

ZH = [
    "1917 年，布尔什维克在彼得格勒夺取了政权。",
    "1923 年，托洛茨基写到了工业计划。",
    "列宁认为，国家将会消亡。",
    "到 1936 年，五年计划已经失败。",
]


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def fake_ms(texts: list[str], translated: int = 0) -> Manuscript:
    units = []
    for i, text in enumerate(texts):
        u = Unit(unit_id=f"d000-u{i:04d}", doc_id="d000", kind="paragraph",
                 chapter="Ch", order=i, slots=[Slot(0, text, False)])
        if i < translated:
            u.translation = f"⟦0⟧已有译文 {i}"
        units.append(u)
    return Manuscript(book_id="parallel-check", title="T", source_epub="",
                      opf_path="", source_language="en",
                      documents=[Document(doc_id="d000", path="d000.xhtml",
                                          title="Ch", spine_order=0, units=units)])


def make_source(path: Path) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER.encode("utf-8"))
        z.writestr("content.opf", OPF.encode("utf-8"))
        z.writestr("text/ch1.xhtml", DOC.encode("utf-8"))
    return path


def main() -> int:
    print("---------- 1. 对齐算法 ----------")
    ms = fake_ms([t for _pid, t in PARAS])
    paras = parallel.clean_paragraphs(ZH)
    result = parallel.align(ms, paras)
    pairs = result["pairs"]
    stats = result["stats"]
    check(len(pairs) == 4 and stats["coverage"] == 1.0,
          f"同一版本的四个段落全部配对（实际 {len(pairs)}，覆盖率 {stats['coverage']}）")
    check([p["unit_id"] for p in pairs] == [u.unit_id for u in ms.all_units()],
          "配对严格按原文顺序，不跨段错位")
    strong = [p for p in pairs if p["confidence"] in ("high", "medium")]
    check(len(strong) >= 3,
          f"有数字／专名锚点的段落给高或中置信度：{[p['confidence'] for p in pairs]}")
    check(any(p["confidence"] == "low" for p in pairs),
          "没有任何锚点的段落只给低置信度，供人工决定是否采用")
    check(all(p["confirmed"] is False for p in pairs),
          "对齐结果默认未确认，必须人工勾选才生效")

    unrelated = parallel.clean_paragraphs([
        "这本书讨论的是十九世纪俄国农村公社的演变。",
        "作者反驳了把农民运动简单归因于外部煽动的说法。",
    ])
    weak = parallel.align(ms, unrelated)
    check(len(weak["pairs"]) <= 1,
          f"毫无共同锚点的段落不会被硬配对（实际 {len(weak['pairs'])} 段）")

    only_untranslated = parallel.align(fake_ms([t for _pid, t in PARAS], translated=1), paras)
    check(len(only_untranslated["pairs"]) == 3
          and all(p["unit_id"] != "d000-u0000" for p in only_untranslated["pairs"]),
          "默认只对齐未译单元，已译单元不进入配对")

    print("---------- 2. 存储、索引与清除 ----------")
    try:
        references.upload("too-short.txt", "只有一句话。".encode("utf-8"))
        rejected = False
    except ValueError:
        rejected = True
    check(rejected, "普通参考译本仍要求足够长的中文样例，不被短句占位")
    ref = references.upload("manifesto-zh.txt", "\n\n".join(ZH).encode("utf-8"),
                            require_samples=False)
    rid = ref["id"]
    saved = parallel.save_alignment(rid, ms.book_id, pairs, stats)
    check(saved["stored"] == 4, "确认后的配对写入参考译本记录")
    idx = parallel.index(ms.book_id)
    check(len(idx) == 4 and idx["d000-u0002"]["target"] == ZH[2],
          "按 unit_id 建索引，只取该段参考译文")
    check(parallel.public(ms.book_id)["items"][0]["pairs"] == 4,
          "本书配对汇总可用于界面展示")
    check(parallel.clear(ms.book_id, rid)["removed"] == 1
          and parallel.index(ms.book_id) == {},
          "可清除本书配对，参考译本本身保留")
    parallel.save_alignment(rid, ms.book_id, pairs, stats)

    print("---------- 3. 提示词注入与安全边界 ----------")
    pair = {**idx["d000-u0002"], "reference": "中译本"}
    block = parallel.prompt_pair(pair)
    check(ZH[2] in block and "只读参考" in block and "以本段原文为准" in block,
          "配对提示词标明只读、同段原文与冲突以原文为准")
    check("⟦数字⟧" in block, "提示词要求保留占位符标记")

    settings = TranslationSettings()
    unit = ms.all_units()[2]
    prompt_with = rules.user_prompt(
        unit, {"parallel_reference": block}, settings, "T")
    prompt_without = rules.user_prompt(ms.all_units()[0], {}, settings, "T")
    check(ZH[2] in prompt_with and prompt_with.count("<SOURCE_MARKED>") == 1,
          "带配对的单元在提示词里出现参考译文，且只有一个待译区块")
    check(ZH[2] not in prompt_without, "没有配对的单元不会看到别人的参考译文")

    pack_unit = Unit(unit_id="d000-u0099", doc_id="d000", kind="paragraph",
                     chapter="Ch", order=99, slots=[Slot(0, "Short line.", False)])
    check(batching.is_packable(pack_unit, settings),
          "普通短段可以打包")
    check(not batching.is_packable(pack_unit, settings, blocked={"d000-u0099"}),
          "带配对译文的短段不参与短段打包")

    print("---------- 4. 由配对生成模板（词条必须有原文佐证） ----------")
    from app.schemas import GlossaryEntry
    known = [
        GlossaryEntry(source="five-year plan", target="五年计划"),
        GlossaryEntry(source="state", target="国家"),
        GlossaryEntry(source="industry", target="产业"),
    ]
    fields = parallel.build_fields(pairs, {"method": ["句式偏短"], "avoid": ["不照抄"]}, known)
    rows = {r["source"]: r["target"] for r in fields.get("glossary") or []}
    check("five-year plan" in rows and rows["five-year plan"] == "五年计划",
          f"参考译本逐段佐证过的译法才进模板：{rows}")
    check("industry" not in rows,
          "参考译文里没有出现该译法的词条不写入模板（不凭术语表硬塞）")
    many_pairs = pairs[:1] + [dict(pairs[1], unit_id=f"d000-x{i:04d}") for i in range(5)]
    big_rows = {r["source"]: r["target"] for r in
                (parallel.build_fields(many_pairs, {}, known).get("glossary") or [])}
    check("five-year plan" not in big_rows,
          "整书规模下只出现一次的词条不算佐证（需两段以上）")
    check("已与本书原文配对 4 段" in fields["custom_instructions"]
          and "句式偏短" in fields["custom_instructions"],
          "模板要求里写明配对段数与参考译本方法")

    print("---------- 5. HTTP 全流程 ----------")
    src = make_source(TMP / "source.epub")
    imported = client.post("/api/import", json={"path": str(src)})
    check(imported.status_code == 200, f"导入样例书：{imported.text[:120]}")
    book_id = imported.json()["book_id"]

    up = client.post(f"/api/books/{book_id}/parallel/align",
                     files={"file": ("manifesto-zh.txt", "\n\n".join(ZH).encode("utf-8"),
                                     "text/plain")},
                     params={"scope": "untranslated", "limit": 100})
    body = up.json()
    check(up.status_code == 200 and body.get("pairs_total") == 4,
          f"上传中译本并预览对齐：{up.text[:160]}")
    check(body.get("reference_name") and body.get("fields", {}).get("custom_instructions"),
          "预览同时给出参考译本名称与模板草案")

    empty = client.post(f"/api/books/{book_id}/parallel/confirm",
                        json={"reference_id": body["reference_id"], "pairs": []})
    check(empty.status_code == 400, "没有勾选任何配对时拒绝确认")

    confirm = client.post(f"/api/books/{book_id}/parallel/confirm", json={
        "reference_id": body["reference_id"],
        "pairs": body["pairs"],
        "create_template": True,
        "name": "配对模板A",
        "kind": "discipline",
        "bind": True,
    })
    conf = confirm.json()
    check(confirm.status_code == 200 and conf.get("stored") == 4,
          f"确认配对写入存储：{confirm.text[:140]}")
    tpl = conf.get("template") or {}
    check(tpl.get("name") == "配对模板A" and body["reference_id"] in (tpl.get("reference_ids") or []),
          "同时生成模板并关联该参考译本")
    check(tpl.get("fields", {}).get("custom_instructions"),
          "模板字段包含配对说明与参考方法")
    state = client.get(f"/api/books/{book_id}/parallel").json()
    check(state["items"] and state["items"][0]["pairs"] == 4,
          "本书配对汇总可查询")
    bound = client.get(f"/api/books/{book_id}/template").json()
    check((bound.get("binding") or {}).get("template_id") == conf.get("template_id"),
          "生成后自动绑定到本书")

    pipe_pairs = __import__("app.pipeline", fromlist=["Pipeline"]).Pipeline(book_id).parallel_pairs
    check(len(pipe_pairs) == 4, "翻译管线加载到本书的四个配对")
    check(all(pipe_pairs[k].get("reference") for k in pipe_pairs),
          "配对照带来源译本名称，提示词可标注出处")

    removed = client.delete(f"/api/books/{book_id}/parallel/{body['reference_id']}")
    check(removed.status_code == 200 and removed.json().get("removed") == 1,
          "界面可清除本书配对")

    print("---------- 6. 界面与交付清单 ----------")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="learnRefs"', 'id="learnOrigs"', 'id="btnLearnAnalyze"',
                  'id="parMethodList"', 'id="learnPanel"'):
        check(token in html, f"界面包含 {token}")
    for token in ('/api/template-studio/queue', 'function addLearnJob',
                  'function loadStudio', 'function saveStudioTemplate'):
        check(token in js, f"前端调用 {token}")
    check(html.index('id="learnRefs"') > html.index('id="viewTemplates"'),
          "统一学习入口已移到独立的模板编辑器视图")
    run_doc = (ROOT / "run.py").read_text(encoding="utf-8")
    check("verify_parallel.py" in run_doc, "交付清单包含 verify_parallel.py")

    print("result:", __import__("json").dumps(
        {"ok": not FAILURES, "failures": FAILURES,
         "checks": "alignment / confirmation / per-unit prompt / packing / template / API / UI"},
        ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())

