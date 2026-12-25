"""Offline acceptance for the token-saving batch translation contract.

Covers:
A. Chapter-level exact skip (h1 > h2 > html_title, exact trimmed lowercase match, Notes safe)
B. Conservative paragraph filter + Notes Priority
C. Greedy same-chapter batch packing + structural boundary preservation
D. JSON 1-to-1 protocol + response_format / max_completion_tokens + strict parser
E. Failure recovery + binary bisection + immediate commit of winning sub-batches
F. End-to-end EPUB (footnotes, inline HTML, cache across batch sizes, resume, stats)

Offline by default (ET_LLM_MOCK=1): no API key, no network, no cost.

Run:  .venv\\Scripts\\python.exe scripts/verify_token_opt.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-tokenopt-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import batch_runner, batching, store  # noqa: E402
from app import pipeline as pipeline_mod  # noqa: E402
from app.llm import LLMResult, MockAdapter, OpenAIAdapter  # noqa: E402
from app.main import app  # noqa: E402
from app.manuscript import Document, Slot, Unit  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-tokenopt-files-"))
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def make_unit(
    i: int,
    text: str,
    doc: str = "d000",
    kind: str = "para",
    slots: int | list[Slot] = 1,
    tag: str = "p",
    chapter: str = "Chapter One",
    **kwargs: Any,
) -> Unit:
    if isinstance(slots, list):
        made = slots
    else:
        parts = (
            [text]
            if slots == 1
            else [text[: max(1, len(text) // 2)], text[max(1, len(text) // 2) :]]
        )
        made = [Slot(index=n, original=p) for n, p in enumerate(parts)]
    return Unit(
        unit_id=f"{doc}-u{i:04d}",
        doc_id=doc,
        kind=kind,
        chapter=chapter,
        tag=tag,
        order=i,
        slots=made,
        **kwargs,
    )


def make_heading(i: int, text: str, tag: str = "h1", doc: str = "d000") -> Unit:
    return make_unit(i, text, doc=doc, kind="heading", tag=tag)


def make_doc(doc_id: str, path: str, units: list[Unit], html_title: str = "") -> Document:
    return Document(doc_id=doc_id, path=path, units=units, html_title=html_title)


# --------------------------------------------------------------------------- #
# A. Chapter-level exact skip & notes priority
# --------------------------------------------------------------------------- #
def test_chapter_skip() -> None:
    print("\n-- A1. 章节标题独立精确匹配 (<title> / h1 / h2) --")
    d1 = make_doc(
        "d000",
        "references.xhtml",
        [
            make_heading(0, "Chapter 1", tag="h1", doc="d000"),
            make_heading(1, "Section 1", tag="h2", doc="d000"),
            make_unit(2, "Some real argument text.", doc="d000"),
        ],
        html_title="Chapter 1",
    )
    check(batching.extract_chapter_title(d1) == "Chapter 1", "h1 优先于 h2 与 html_title")
    check(batching.should_skip_chapter(d1) is False, "仅文件名为 references.xhtml 但标题是 Chapter 1 时必须翻译")

    d1b = make_doc(
        "d000b",
        "ch1.xhtml",
        [make_heading(0, "Chapter 1", tag="h1", doc="d000b")],
        html_title="References",
    )
    check(batching.should_skip_chapter(d1b) is True, "<title> 单独精确匹配 References 时也跳过")

    d2 = make_doc(
        "d001",
        "c2.xhtml",
        [make_heading(0, "References", tag="h2", doc="d001")],
        html_title="Some Body Title",
    )
    check(batching.extract_chapter_title(d2) == "References", "无 h1 时回退到 h2")
    check(batching.should_skip_chapter(d2) is True, "h2 精确匹配 References 时跳过")

    d3 = make_doc("d002", "c3.xhtml", [make_unit(0, "Only body paragraph", doc="d002")], html_title="  Bibliography  ")
    check(batching.extract_chapter_title(d3) == "Bibliography", "无 h1/h2 时回退到 html_title")
    check(batching.should_skip_chapter(d3) is True, "html_title 精确匹配 Bibliography 时跳过")

    print("\n-- A2. 跳过关键词精确匹配（大小写/空白不敏感） --")
    skip_words = [
        "Index",
        "Bibliography",
        "REFERENCES",
        "Works Cited",
        "Further Reading",
        "Copyright",
        "Acknowledgments",
        "  references  ",
    ]
    for w in skip_words:
        dd = make_doc("d100", "skip.xhtml", [make_heading(0, w, tag="h1", doc="d100")])
        check(batching.should_skip_chapter(dd) is True, f"章节标题 {w!r} 跳过")

    print("\n-- A3. 非跳过章节与 Notes 章节必须翻译 --")
    keep_words = [
        "The Problem of References",
        "Notes on Historical Materialism",
        "Introduction",
        "Notes",
        "Footnotes",
        "Endnotes",
        "Explanatory Notes",
    ]
    for w in keep_words:
        dd = make_doc("d200", "keep.xhtml", [make_heading(0, w, tag="h1", doc="d200")])
        check(batching.should_skip_chapter(dd) is False, f"章节标题 {w!r} 不跳过")

    notes_doc = make_doc("d201", "notes.xhtml", [make_heading(0, "Explanatory Notes", tag="h1", doc="d201")])
    check(batching.is_note_chapter(notes_doc) is True, "Explanatory Notes 识别为注释章")


# --------------------------------------------------------------------------- #
# B. Conservative paragraph filter & notes priority
# --------------------------------------------------------------------------- #
def test_paragraph_filter() -> None:
    print("\n-- B1. 正文中的确定性噪声被过滤 --")
    noise = [
        "123",
        "***",
        "p. 12",
        "- 14 -",
        "14, 28–31, 102n",
        "Marx, 14, 28, 102–105",
        "Ibid., p. 45.",
        "op. cit.",
    ]
    for t in noise:
        skip, _reason = batching.should_filter_unit(make_unit(0, t))
        check(skip is True, f"正文噪声 {t!r} 被过滤")

    print("\n-- B2. 短标题与有意义短语不得误过滤 --")
    keep = ["Introduction", "Chapter One", "The State", "However", "In other words"]
    for t in keep:
        skip, _reason = batching.should_filter_unit(make_unit(0, t))
        check(skip is False, f"短标题/过渡语 {t!r} 保留翻译")

    print("\n-- B3. Notes 优先级：解释性/混合注释必须翻译 --")
    explanatory = [
        "This concept was first developed in the early manuscripts. See Marx, Economic and Philosophic Manuscripts of 1844, p. 112.",
        "This distinction is important because it reveals the historical character of the relation. Ibid., p. 115.",
        "Yes.",
    ]
    for t in explanatory:
        skip_note, _ = batching.should_filter_unit(make_unit(0, t, kind="note"))
        skip_sec, _ = batching.should_filter_unit(make_unit(0, t), in_note_chapter=True)
        check(skip_note is False and skip_sec is False, f"解释性注释/短注释不跳过：{t[:42]!r}")

    print("\n-- B4. Notes 优先级：独立 Ibid./op. cit. 跳过，含 pp./Vol./et al. 的正常句子不误杀 --")
    skip_note, _ = batching.should_filter_unit(make_unit(0, "Ibid., p. 45.", kind="note"))
    skip_sec, _ = batching.should_filter_unit(make_unit(0, "Ibid., p. 45."), in_note_chapter=True)
    check(skip_note is True and skip_sec is True, "独立 Ibid., p. 45. 注释跳过")
    keep_bib_sent, _ = batching.should_filter_unit(
        make_unit(0, "See Marx et al., Collected Works, Vol. 1, pp. 12–14.", kind="note")
    )
    check(keep_bib_sent is False, "含 pp./Vol./et al. 的正常说明句不得跳过")


# --------------------------------------------------------------------------- #
# C. Greedy same-chapter packing & structure boundaries
# --------------------------------------------------------------------------- #
def test_packing() -> None:
    print("\n-- C1. 默认与自定义 pack_max_chars --")
    s = TranslationSettings()
    check(s.pack_max_chars == 2500, f"默认 pack_max_chars == 2500（实际 {s.pack_max_chars}）")
    units_4 = [make_unit(i, "A" * 60) for i in range(4)]
    s_small = TranslationSettings(pack_max_chars=180)
    groups_small = batching.plan_json_batches(units_4, s_small)
    check(len(groups_small) == 2 and all(len(g["units"]) == 2 for g in groups_small),
          f"自定义 pack_max_chars=180 正确分批：{len(groups_small)} 批")

    print("\n-- C2. 贪心同章节打包与不跨边界 --")
    mixed = [
        make_unit(0, "Short A.", doc="d000"),
        make_unit(1, "Short B.", doc="d000"),
        make_unit(2, "Short C.", doc="d001"),  # chapter change
        make_heading(3, "Section One", doc="d001"),
        make_unit(4, "Short D.", doc="d001"),
        make_unit(5, "Cell text", doc="d001", kind="table_cell"),
        make_unit(6, "Short E.", doc="d001"),
        make_unit(7, "Figure 1", doc="d001", kind="caption"),
        make_unit(8, "Short F.", doc="d001"),
        make_unit(9, "Explanatory note.", doc="d001", kind="note"),
        make_unit(10, "Short G.", doc="d001"),
        make_unit(11, "With noteref.", doc="d001", note_refs=["n1"]),
        make_unit(12, "Locked slot.", doc="d001", slots=[Slot(index=0, original="Locked slot.", locked=True)]),
        make_unit(13, "Short H.", doc="d001"),
        make_unit(14, "Short I.", doc="d001"),
    ]
    groups = batching.plan_json_batches(mixed, s)
    batches = [g for g in groups if g["kind"] == "batch"]
    check(len(batches) == 2, f"同章无隔离连续短段合并为 2 批（实际 {len(batches)}）")
    for g in batches:
        docs = {u.doc_id for u in g["units"]}
        kinds = {u.kind for u in g["units"]}
        check(len(docs) == 1, f"批次不跨章节：{docs}")
        check(not (kinds & {"heading", "table_cell", "caption", "note"}), f"批次不含结构节点：{kinds}")
        check(all(not u.note_refs and not any(sl.locked for sl in u.slots) for u in g["units"]),
              "批次不含 note_refs 或 locked 槽位")
    flat = [u.unit_id for g in groups for u in g["units"]]
    check(flat == [u.unit_id for u in mixed], "规划输出完全保持原始段落顺序")

    print("\n-- C3. 超长单元单独成组不截断、过滤单元不破坏顺序 --")
    long_txt = "Y" * 3000
    u_long = make_unit(0, long_txt)
    g_long = batching.plan_json_batches([u_long], s)
    check(len(g_long) == 1 and g_long[0]["kind"] == "single"
          and g_long[0]["units"][0].source_plain() == long_txt,
          "单段超 2500 字符作为 single 完整发送、不截断")
    g_filtered = batching.plan_json_batches(
        [make_unit(0, "One"), make_unit(1, "123"), make_unit(2, "Two")],
        s,
        filter_decisions={"d000-u0001": "digits_or_symbols"},
    )
    check([u.unit_id for g in g_filtered for u in g["units"]] == ["d000-u0000", "d000-u0002"]
          and len(g_filtered) == 2,
          "过滤单元在计划中被跳过并阻断误合并，同时不打乱邻接顺序")

    groups_ctx = batching.plan_json_batches(units_4, s, model_context_tokens=500)
    check(isinstance(groups_ctx, list) and sum(len(g["units"]) for g in groups_ctx) == 4,
          "model_context_tokens 安全钳制不丢失单元")


# --------------------------------------------------------------------------- #
# D. JSON 1-to-1 protocol & strict validator
# --------------------------------------------------------------------------- #
def test_json_protocol() -> None:
    print("\n-- D1. JSON 1-to-1 提示词与输出 Token 预算 --")
    s = TranslationSettings()
    units = [make_unit(0, "First short line."), make_unit(1, "Second short line.")]
    prompt, key_map = batching.build_json_batch_prompt(units, s, book_title="A Book")
    check("【短段合并翻译】" in prompt, "提示词保留【短段合并翻译】兼容标记")
    check(prompt.count("<SOURCE_JSON>") == 1 and prompt.count("</SOURCE_JSON>") == 1,
          "提示词仅含唯一 <SOURCE_JSON> 区块")
    body = prompt.split("<SOURCE_JSON>")[1].split("</SOURCE_JSON>")[0]
    check(list(json.loads(body).keys()) == ["0", "1"], "键名为字符串 0, 1")
    check(len(key_map) == 2 and batching.batch_output_max_tokens(units, "zh") >= 4096,
          "batch_output_max_tokens 下限 >= 4096")

    print("\n-- D2. OpenAIAdapter response_format 与 max_completion_tokens --")
    captured_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        if len(captured_bodies) == 1:
            return httpx.Response(
                400,
                json={"error": {"message": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."}},
            )
        return httpx.Response(
            200,
            json={
                "model": "gpt-test",
                "choices": [{"message": {"content": '{"0": "译文一", "1": "译文二"}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    adapter = OpenAIAdapter(
        model="gpt-test",
        conn={
            "provider": "openai",
            "base_url": "https://mock.invalid/v1",
            "api_key": "sk-mock",
            "model": "gpt-test",
            "vision_model": "gpt-test",
        },
        max_attempts=3,
    )
    adapter._http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        res = adapter.complete("sys", "user", purpose="translate", max_tokens=4096)
        check(len(captured_bodies) == 2, f"OpenAIAdapter 遇 400 自动转换重发（请求 {len(captured_bodies)} 次）")
        check(captured_bodies[0].get("response_format") == {"type": "json_object"},
              "首次请求开启 response_format=json_object")
        check("max_completion_tokens" in captured_bodies[1]
              and captured_bodies[1]["max_completion_tokens"] == 4096
              and "max_tokens" not in captured_bodies[1]
              and captured_bodies[1].get("response_format") == {"type": "json_object"},
              "400 后将 max_tokens 转为 max_completion_tokens 且保留 json_object")
        check(res.payload == {"0": "译文一", "1": "译文二"}, "成功解析回包")
    finally:
        adapter._http.close()

    print("\n-- D3. parse_json_batch_response 严格校验 --")
    exp = {"0": units[0], "1": units[1]}
    exp1 = {"0": units[0]}

    ok, _ = batching.parse_json_batch_response('{"0": "⟦0⟧译一", "1": "⟦0⟧译二"}', None, exp)
    check(ok == {"0": "⟦0⟧译一", "1": "⟦0⟧译二"}, "接受合法原始 JSON")

    ok, _ = batching.parse_json_batch_response('```json\n{"0": "⟦0⟧译一", "1": "⟦0⟧译二"}\n```', None, exp)
    check(ok == {"0": "⟦0⟧译一", "1": "⟦0⟧译二"}, "仅剥离单层外部 markdown 围栏")

    check(batching.parse_json_batch_response("not json", None, exp)[0] is None, "拒绝非法 JSON")
    check(batching.parse_json_batch_response('["⟦0⟧a", "⟦0⟧b"]', None, exp)[0] is None, "拒绝非 dict 根对象")
    check(batching.parse_json_batch_response('{"0": "⟦0⟧译一"}', None, exp)[0] is None, "拒绝缺少 Key")
    check(batching.parse_json_batch_response('{"0": "⟦0⟧a", "1": "⟦0⟧b", "2": "c"}', None, exp)[0] is None, "拒绝多余 Key")
    check(batching.parse_json_batch_response('{"0": "⟦0⟧a", "0": "⟦0⟧b"}', None, exp1)[0] is None, "检测并拒绝重复 Key")
    check(batching.parse_json_batch_response('{"0": 123, "1": "⟦0⟧b"}', None, exp)[0] is None, "拒绝非字符串值")
    check(batching.parse_json_batch_response('{"0": "   ", "1": "⟦0⟧b"}', None, exp)[0] is None, "拒绝非空原文返回空译文")

    ok_short, _ = batching.parse_json_batch_response('{"0": "⟦0⟧短", "1": "⟦0⟧也短"}', None, exp)
    check(ok_short == {"0": "⟦0⟧短", "1": "⟦0⟧也短"}, "不以译文长度差误杀合法短译文")


# --------------------------------------------------------------------------- #
# E. Binary bisection recovery & immediate commit
# --------------------------------------------------------------------------- #
def test_bisection() -> None:
    print("\n-- E1. 二分恢复与子批即时保存 --")
    s = TranslationSettings()
    units = [make_unit(i, f"Paragraph number {i}.") for i in range(4)]
    batch_calls: list[list[str]] = []
    single_calls: list[str] = []
    committed: list[tuple[str, str]] = []

    def complete_fn(prompt: str, *, purpose: str = "translate", max_tokens: int | None = None) -> LLMResult:
        body = prompt.split("<SOURCE_JSON>")[1].split("</SOURCE_JSON>")[0]
        parsed = json.loads(body)
        batch_calls.append(list(parsed.keys()))
        # Initial 4-unit batch fails (both initial + 1 repair retry).
        if len(parsed) == 4:
            return LLMResult(raw="{bad json", payload={}, model="mock", purpose=purpose)
        # Left 2-unit batch (Paragraph number 0 & 1) succeeds immediately!
        if any("Paragraph number 0." in str(v) for v in parsed.values()):
            return LLMResult(
                raw=json.dumps({"0": "⟦0⟧第零段", "1": "⟦0⟧第一段"}, ensure_ascii=False),
                payload={"0": "⟦0⟧第零段", "1": "⟦0⟧第一段"},
                model="mock",
                purpose=purpose,
            )
        # Right 2-unit batch (Paragraph number 2 & 3) keeps failing -> bisects down to single!
        return LLMResult(raw="not-json", payload={}, model="mock", purpose=purpose)

    def single_fetch_fn(u: Unit) -> dict[str, Any]:
        single_calls.append(u.unit_id)
        return {
            "caption": False,
            "text": f"⟦0⟧单段兜底_{u.unit_id}",
            "result": None,
            "results": [],
            "t0": 0.0,
            "recall_hit": False,
            "samples_shown": False,
        }

    def on_commit_unit(u: Unit, payload: dict[str, Any]) -> None:
        text = str(payload.get("text") or payload.get("translation") or "")
        committed.append((u.unit_id, text))

    out = batch_runner.execute_json_batch(
        units,
        complete_fn=complete_fn,
        single_fetch_fn=single_fetch_fn,
        on_commit_unit=on_commit_unit,
        book_title="Test",
        settings=s,
        recent=[],
        glossary=[],
        rules_list=[],
        target_lang="zh-Hans",
    )
    check(batch_calls[0] == ["0", "1", "2", "3"] and batch_calls[1] != ["0", "1", "2", "3"],
          f"容量失败禁止原样重发同一批次，立即二分（调用序列 {batch_calls[:3]}）")
    check(["d000-u0000", "d000-u0001"] == [c[0] for c in committed[:2]],
          "左侧 2 段子批成功后立即提交保存，未被重翻")
    check(single_calls == ["d000-u0002", "d000-u0003"],
          f"右侧继续失败二分到单个单元后回退单段路径：{single_calls}")
    check(len(out["committed_ids"]) == 4 and out["fallbacks"] >= 1 and len(batch_calls) <= 4,
          f"有限重试无死循环：batch_calls={len(batch_calls)}, fallbacks={out['fallbacks']}")


# --------------------------------------------------------------------------- #
# F. End-to-end EPUB + footnotes + cache + resume + stats
# --------------------------------------------------------------------------- #
def _build_epub(path: Path) -> None:
    container = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/opf" version="3.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="id">urn:uuid:test-token-opt</dc:identifier>
    <dc:title>Token Opt Book</dc:title>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="c1" href="01_intro.xhtml" media-type="application/xhtml+xml"/>
    <item id="c2" href="02_refs.xhtml" media-type="application/xhtml+xml"/>
    <item id="c3" href="03_notes.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="c1"/>
    <itemref idref="c2"/>
    <itemref idref="c3"/>
  </spine>
</package>"""
    nav = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/ops">
<head><title>Nav</title></head>
<body><nav epub:type="toc"><ol>
<li><a href="01_intro.xhtml">Introduction</a></li>
<li><a href="02_refs.xhtml">References</a></li>
<li><a href="03_notes.xhtml">Notes</a></li>
</ol></nav></body></html>"""
    intro = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/ops">
<head><title>Introduction</title></head>
<body>
<h1>Introduction</h1>
<p>First short introduction sentence.</p>
<p>Second short introduction sentence.</p>
<p>Third paragraph with <em>italic emphasis</em> and a note reference<a epub:type="noteref" href="#fn1" id="ref1">1</a>.</p>
<p>123</p>
<aside epub:type="footnote" id="fn1"><p>This footnote explains the historical argument carefully.</p></aside>
</body></html>"""
    refs = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Bibliography</title></head>
<body>
<h1>REFERENCES</h1>
<p>Marx, K. Capital. London: Penguin, 1976.</p>
</body></html>"""
    notes = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Notes</title></head>
<body>
<h1>Notes</h1>
<p>This distinction is important because it reveals the historical character of the relation. Ibid., p. 115.</p>
<p>Ibid., p. 45.</p>
</body></html>"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/nav.xhtml", nav)
        zf.writestr("OEBPS/01_intro.xhtml", intro)
        zf.writestr("OEBPS/02_refs.xhtml", refs)
        zf.writestr("OEBPS/03_notes.xhtml", notes)


def test_end_to_end() -> None:
    print("\n-- F1. 端到端 EPUB 导入与整书运行 --")
    epub_path = TMP / "token_opt.epub"
    _build_epub(epub_path)
    r = client.post("/api/import", json={"path": str(epub_path)})
    check(r.status_code == 200, f"EPUB 导入成功：{r.status_code}")
    if r.status_code != 200:
        return
    book = r.json()["book_id"]
    s = store.load_settings(book)
    s.image_confirmed = True
    s.names_lookup = False
    s.names_web_fallback = False
    s.concurrency = 1
    store.save_settings(book, s)

    original_adapter = pipeline_mod.get_adapter
    try:
        class SpyAdapter(MockAdapter):
            def __init__(self) -> None:
                super().__init__("en")
                self.prompts: list[str] = []

            def complete(self, system: str, user: str, purpose: str = "translate",
                         timeout: float | None = None, max_tokens: int | None = None,
                         use_json_object: bool = True) -> LLMResult:
                self.prompts.append(user)
                return super().complete(system, user, purpose, timeout=timeout,
                                      max_tokens=max_tokens, use_json_object=use_json_object)

        spy = SpyAdapter()
        pipeline_mod.get_adapter = lambda *a, _x=spy, **k: _x
        p = pipeline_mod.Pipeline(book)
        task = p.run_full(resume=True)
    finally:
        pipeline_mod.get_adapter = original_adapter

    check(task["state"] == "done", f"整书翻译完成：{task['state']}")
    check(not any("London: Penguin, 1976" in pr for pr in spy.prompts),
          "跳过章节 REFERENCES 原文未发给任何模型请求")

    ms = store.load_manuscript(book)
    docs = {d.path.split("/")[-1]: d for d in ms.documents}
    intro_doc = docs.get("01_intro.xhtml")
    refs_doc = docs.get("02_refs.xhtml")
    notes_doc = docs.get("03_notes.xhtml")
    check(refs_doc is not None and all(u.translation == u.source_marked() and u.status == "locked" for u in refs_doc.units),
          "REFERENCES 章节原文保留且状态 locked")

    p123 = next((u for u in (intro_doc.units if intro_doc else []) if u.source_plain().strip() == "123"), None)
    check(p123 is not None and p123.translation == p123.source_marked() and p123.status == "locked",
          "正文噪声 '123' 过滤保留原文且锁定")

    if intro_doc:
        para_units = [u for u in intro_doc.units if "italic emphasis" in u.source_plain()]
        check(bool(para_units) and all(
            "⟦0⟧" in (u.translation or "") and "⟦1⟧" in (u.translation or "") and "⟦2⟧" in (u.translation or "")
            for u in para_units),
            "内联 HTML 与 noteref 槽位标记全部保留")

    if notes_doc:
        mixed_note = next((u for u in notes_doc.units if "historic" in u.source_plain().lower()), None)
        pure_ibid = next((u for u in notes_doc.units if u.source_plain().strip() == "Ibid., p. 45."), None)
        check(mixed_note is not None and mixed_note.status == "translated" and mixed_note.translation != mixed_note.source_marked(),
              "Notes 章节中解释性/混合注释正常翻译")
        check(pure_ibid is not None and pure_ibid.status == "locked" and pure_ibid.translation == pure_ibid.source_marked(),
              "Notes 章节中纯书目引用 Ibid., p. 45. 安全过滤保留")

    print("\n-- F2. 导出 EPUB 结构与预处理统计日志 --")
    rep = p.export("token_opt_out")
    check(bool(rep.get("ok")), f"EPUB 导出成功：{rep}")
    out_path = Path(rep.get("export_path") or rep.get("primary_export_path") or "")
    if out_path.exists():
        with zipfile.ZipFile(out_path) as zf:
            names = zf.namelist()
            check(any(n.endswith(".opf") for n in names), "导出包包含 OPF")
            xhtml_names = [n for n in names if n.endswith((".xhtml", ".html"))]
            check(len(xhtml_names) >= 3, f"导出含 >=3 个 XHTML（{len(xhtml_names)}）")
            all_xml_ok = True
            for xn in xhtml_names:
                try:
                    ET.fromstring(zf.read(xn))
                except ET.ParseError:
                    all_xml_ok = False
            check(all_xml_ok, "导出 EPUB 全部 XHTML XML 合法")

    stats = task.get("preprocess_stats") or {}
    expected_keys = ["total_units", "chapter_skipped_units", "filtered_units",
                     "cache_hit_units", "pending_units", "batch_requests"]
    check(all(k in stats for k in expected_keys), f"preprocess_stats 包含统计字段：{stats}")
    check(stats.get("chapter_skipped_units", 0) >= 2 and stats.get("filtered_units", 0) >= 2,
          f"章节跳过({stats.get('chapter_skipped_units')})与段落过滤({stats.get('filtered_units')})统计准确")
    log_text = str(task.get("preprocess_log") or "")
    for label in ("总段数", "章节跳过段数", "段落过滤段数", "缓存命中段数", "实际待翻段数", "合并后 API 请求总数"):
        check(label in log_text, f"统计日志含指标：{label}")

    print("\n-- F3. 跨批次大小的段落缓存命中 --")
    ms2 = store.load_manuscript(book)
    pending_before = 0
    for u in ms2.all_units():
        if u.status == "translated":
            u.translation = None
            u.status = "pending"
            pending_before += 1
    store.save_manuscript(ms2)
    s2 = store.load_settings(book)
    s2.pack_max_chars = 350
    store.save_settings(book, s2)
    try:
        spy2 = SpyAdapter()
        pipeline_mod.get_adapter = lambda *a, _x=spy2, **k: _x
        p2 = pipeline_mod.Pipeline(book)
        task2 = p2.run_full(resume=True)
    finally:
        pipeline_mod.get_adapter = original_adapter
    stats2 = task2.get("preprocess_stats") or {}
    check(stats2.get("cache_hit_units", 0) == pending_before and stats2.get("pending_units", -1) == 0,
          f"改变 pack_max_chars 后全部 {pending_before} 段命中单段缓存：{stats2}")
    check(len(spy2.prompts) == 0, f"全缓存命中时 0 次 LLM 调用（实际 {len(spy2.prompts)}）")

    print("\n-- F4. 中断与断点续传保护 --")
    ms3 = store.load_manuscript(book)
    for u in ms3.all_units():
        if u.doc_id in ("d001", "d003") and u.status == "translated":
            u.translation = None
            u.status = "pending"
    store.save_manuscript(ms3)
    cache_file = store.project_dir(book) / batch_runner.CACHE_FILENAME
    if cache_file.exists():
        cache_file.unlink()

    # Keep d001 intro partially translated before resume to verify non-reset / skip re-translation.
    ms_pre = store.load_manuscript(book)
    intro_keep = next(u for u in ms_pre.documents if "01_intro" in u.path).units[1]
    intro_keep.translation = "⟦0⟧手工已译段落（断点保留）"
    intro_keep.status = "translated"
    keep_id = intro_keep.unit_id
    store.save_manuscript(ms_pre)

    try:
        spy3 = SpyAdapter()
        pipeline_mod.get_adapter = lambda *a, _x=spy3, **k: _x
        p3 = pipeline_mod.Pipeline(book)
        task3 = p3.run_full(resume=True)
    finally:
        pipeline_mod.get_adapter = original_adapter
    ms_done = store.load_manuscript(book)
    kept_unit = ms_done.unit(keep_id)
    check(kept_unit is not None and kept_unit.translation == "⟦0⟧手工已译段落（断点保留）",
          "断点续传不重置/覆盖已译段落")
    check(not any("First short introduction sentence." in pr for pr in spy3.prompts),
          "断点续传不对已译段落重发 API 请求")
    check(task3["state"] == "done", f"续传完成整书：{task3['state']}")


def main() -> int:
    test_chapter_skip()
    test_paragraph_filter()
    test_packing()
    test_json_protocol()
    test_bisection()
    test_end_to_end()
    print("\n-- summary --")
    print(f"result: {json.dumps({'ok': not FAILURES, 'failures': FAILURES}, ensure_ascii=False)}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
