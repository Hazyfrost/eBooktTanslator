"""Offline Mock verification for dynamic batching, pre-filtering & API downgrade (Sections 1-6).

Run: .venv\\Scripts\\python.exe scripts\\verify_dyn_batch.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-dynbatch-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import batch_runner, batching, store  # noqa: E402
from app import pipeline as pipeline_mod  # noqa: E402
from app.llm import (  # noqa: E402
    LLMCapacityError,
    LLMError,
    LLMNetworkError,
    LLMResult,
    LLMTimeoutError,
    MockAdapter,
    OpenAIAdapter,
)
from app.main import app  # noqa: E402
from app.manuscript import Document, Manuscript, Slot, Unit  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-dynbatch-files-"))
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def make_unit(
    i: int,
    text: str,
    *,
    doc: str = "d000",
    kind: str = "paragraph",
    tag: str = "p",
    chapter: str = "Chapter 1",
    slots: list[Slot] | None = None,
) -> Unit:
    made = slots if slots is not None else [Slot(index=0, original=text)]
    return Unit(
        unit_id=f"{doc}-u{i:04d}",
        doc_id=doc,
        kind=kind,
        chapter=chapter,
        tag=tag,
        order=i,
        slots=made,
    )


def make_doc(doc_id: str, path: str, units: list[Unit], html_title: str = "") -> Document:
    return Document(doc_id=doc_id, path=path, units=units, html_title=html_title)


# --------------------------------------------------------------------------- #
# §1. Appended System Prompt Preservation
# --------------------------------------------------------------------------- #
def test_section1_prompt_preservation() -> None:
    print("\n-- §1. System Prompt 保护性追加 --")
    src = TMP / "prompt_book.txt"
    src.write_text("Chapter One\n\nFirst line.\n\nSecond line.\n", encoding="utf-8")
    r = client.post("/api/import", json={"path": str(src)})
    check(r.status_code == 200, "导入测试文本用于检查 System Prompt")
    if r.status_code != 200:
        return
    book = r.json()["book_id"]
    s = store.load_settings(book)
    s.custom_instructions = "保留古典政治经济学译法风格"
    store.save_settings(book, s)
    p = pipeline_mod.Pipeline(book)
    base_sys = p._system_text()
    batch_sys = p._batch_system_text()
    check(batch_sys.startswith(base_sys), "Batch System Prompt 完整保留原有 System Prompt 前缀")
    check("保留古典政治经济学译法风格" in batch_sys and "【术语表（用户锁定项优先）】" in batch_sys,
          "Batch System Prompt 未覆盖文风、自定义规则与术语表")
    check(batch_sys.endswith(batching.BATCH_SYSTEM_APPEND),
          "Batch System Prompt 在末尾追加短序号 JSON 规则")


# --------------------------------------------------------------------------- #
# §2. Chapter Skip, Unicode Pre-Filter & Progress/Log
# --------------------------------------------------------------------------- #
def test_section2_prefilter() -> None:
    print("\n-- §2. 章节精确跳过、多语言 Unicode 过滤与统计日志 --")
    for w in ("Index", "Bibliography", "References", "Works Cited", "Further Reading",
              "Copyright", "Acknowledgments"):
        d_title = make_doc("d0", "x.xhtml", [], html_title=f"  {w}  ")
        d_h1 = make_doc("d1", "x.xhtml", [make_unit(0, w, kind="heading", tag="h1")])
        d_h2 = make_doc("d2", "x.xhtml", [make_unit(0, w, kind="heading", tag="h2")])
        check(
            batching.should_skip_chapter(d_title)
            and batching.should_skip_chapter(d_h1)
            and batching.should_skip_chapter(d_h2),
            f"章节 <title>/<h1>/<h2> 独立精确匹配跳过 {w!r}",
        )

    d_body = make_doc(
        "d3",
        "references.xhtml",
        [make_unit(0, "Chapter 1", kind="heading", tag="h1"), make_unit(1, "References")],
        html_title="Chapter 1",
    )
    check(batching.should_skip_chapter(d_body) is False, "严禁按文件名或正文内容触发章节跳过")
    d_sub = make_doc("d4", "x.xhtml", [make_unit(0, "The Problem of References", kind="heading", tag="h1")])
    check(batching.should_skip_chapter(d_sub) is False, "严禁使用子串匹配跳过标题")

    # Multi-language Unicode letter protection (CJK, Cyrillic, Japanese, Greek, short words).
    for txt in ("你好", "Привет", "こんにちは", "αβγ", "Yes", "The State", "Introduction"):
        skip, _ = batching.should_filter_unit(make_unit(0, txt))
        check(skip is False, f"多语言文字/短标题保留翻译：{txt!r}")

    for txt in ("123", "***", "— 14 —"):
        skip, _ = batching.should_filter_unit(make_unit(0, txt))
        check(skip is True, f"纯非文字段落跳过：{txt!r}")

    for txt in ("14, 28–31, 102n", "Marx, 14, 28, 102–105"):
        skip, _ = batching.should_filter_unit(make_unit(0, txt))
        check(skip is True, f"密集索引条目跳过：{txt!r}")

    for txt in ("Ibid.", "Ibid., p. 45.", "op. cit."):
        skip, _ = batching.should_filter_unit(make_unit(0, txt))
        check(skip is True, f"纯独立引用跳过：{txt!r}")

    for txt in ("See Smith et al., Vol. 1, pp. 12–14.", "Compare Marx, Capital, Vol. 1, pp. 44-45."):
        skip, _ = batching.should_filter_unit(make_unit(0, txt))
        check(skip is False, f"含 pp./Vol./et al. 普通句子不得跳过：{txt[:38]!r}")

    # Progress locking + pre-API stats log format.
    ms = Manuscript(
        book_id="pre-test",
        title="Pre",
        source_epub="pre.epub",
        opf_path="content.opf",
        documents=[
            make_doc("d0", "0.xhtml", [make_unit(0, "Preface", doc="d0", kind="heading", tag="h1"),
                                       make_unit(1, "Hello world.", doc="d0"),
                                       make_unit(2, "123", doc="d0")], html_title="Preface"),
            make_doc("d1", "1.xhtml", [make_unit(0, "Bibliography", doc="d1", kind="heading", tag="h1"),
                                       make_unit(1, "Entry 1.", doc="d1")], html_title="Bibliography"),
        ],
    )
    cache = batch_runner.BookUnitCache(TMP / "pre_cache.json")
    res = batch_runner.preprocess_and_plan(
        ms, TranslationSettings(), target_language="zh-Hans",
        style_sig="sig", adapter_mode="mock", cache=cache,
    )
    first_line = res["log"].splitlines()[0]
    check("总段数：5 / 跳过段数：3 / 待翻段数：2" == first_line,
          f"预处理统计行符合规范：{first_line}")
    check(ms.unit("d1-u0001").status == "locked" and ms.unit("d1-u0001").translation == "⟦0⟧Entry 1.",
          "跳过章节保留原文并标为 locked")
    res2 = batch_runner.preprocess_and_plan(
        ms, TranslationSettings(), target_language="zh-Hans",
        style_sig="sig", adapter_mode="mock", cache=cache,
    )
    check(res2["stats"]["pending_units"] == 2 and ms.unit("d0-u0002").status == "locked",
          "跳过状态保留且二次预处理不重复纳入待翻")


# --------------------------------------------------------------------------- #
# §3. Dynamic Batch Sizing State Machine + Error Classification
# --------------------------------------------------------------------------- #
def test_section3_dynamic_batching() -> None:
    print("\n-- §3. 动态批次调整、双上限缩容、稳态锁定与异常分类 --")
    ctrl = batch_runner.DynamicBatchController([])
    check(ctrl.target_chars == 8000 and ctrl.max_segs == 60,
          f"初始 target_chars={ctrl.target_chars}, max_segs={ctrl.max_segs}")
    ctrl.record_success()
    check(ctrl.target_chars == 10000, "首次成功升至 10000")
    ctrl.record_success()
    check(ctrl.target_chars == 12000, "二次成功升至 12000")
    ctrl.record_success()
    check(ctrl.target_chars == 12000, "封顶 12000 不再上升")

    # 3a. Hit max_segs=60 capacity failure -> target_chars -= 2000, max_segs = 60 // 2 = 30, steady locked.
    units60 = [make_unit(i, "Short.") for i in range(60)]
    ctrl2 = batch_runner.DynamicBatchController([])
    ctrl2.record_success()  # 10000
    left = ctrl2.record_capacity_failure(units60)
    check(ctrl2.locked_steady is True, "发生容量失败后立即稳态锁定")
    check(ctrl2.target_chars == 8000 and ctrl2.max_segs == 30,
          f"双维度缩容 target_chars={ctrl2.target_chars}, max_segs={ctrl2.max_segs}")
    check(len(left or []) == 30 and len(ctrl2._bisect_front) == 1 and len(ctrl2._bisect_front[0]) == 30,
          "二分拆分后半批插入待翻队列头部，前半批立即重试")
    ctrl2.record_success()
    check(ctrl2.target_chars == 8000 and ctrl2.max_segs == 30, "稳态锁定后不再向上试探")

    # 3b. Actual chars < new target_chars triggers max_segs = max(10, len // 2) floor.
    ctrl3 = batch_runner.DynamicBatchController([])
    small12 = [make_unit(i, "tiny") for i in range(12)]
    ctrl3.record_capacity_failure(small12)  # target: 6000, actual_chars << 6000 -> max_segs = max(10, 6) = 10
    check(ctrl3.max_segs == 10, f"实际字符低于新目标时同步下调 max_segs 并受下限 10 保护：{ctrl3.max_segs}")

    # 3c. Online bisection via execute_dynamic_batch: capacity failure NEVER resends exact failed batch!
    units4 = [make_unit(i, f"Paragraph {i}.") for i in range(4)]
    dyn_ctrl = batch_runner.DynamicBatchController(units4)
    seen_calls: list[list[str]] = []
    committed: list[str] = []

    def cap_complete(prompt: str, *, purpose: str = "translate", max_tokens: int | None = None) -> LLMResult:
        obj = json.loads(prompt.split("<SOURCE_JSON>")[1].split("</SOURCE_JSON>")[0])
        seen_calls.append(list(obj.keys()))
        if len(obj) == 4:
            # Truncated output (finish_reason=length) -> immediate bisect, NEVER resend length-4 batch!
            return LLMResult(raw='{"0": "⟦0⟧a"}', payload={}, finish_reason="length", model="mock")
        return LLMResult(
            raw=json.dumps({k: f"⟦0⟧译_{v[:6]}" for k, v in obj.items()}, ensure_ascii=False),
            payload={}, finish_reason="stop", model="mock",
        )

    out_all: list[dict[str, Any]] = []
    while dyn_ctrl.has_pending():
        grp = dyn_ctrl.next_batch()
        assert grp is not None
        out = batch_runner.execute_dynamic_batch(
            grp["units"],
            complete_fn=cap_complete,
            single_fetch_fn=lambda u: {"text": f"⟦0⟧兜底_{u.unit_id}"},
            on_commit_unit=lambda u, p: committed.append(u.unit_id),
            book_title="T", settings=TranslationSettings(), recent=[], glossary=[],
            rules_list=[], target_lang="zh-Hans", controller=dyn_ctrl, local_bisect=False,
        )
        out_all.append(out)
    check(seen_calls == [["0", "1", "2", "3"], ["0", "1"], ["0", "1"]],
          f"容量失败严禁重发原批次，先跑前半批再跑队列头部的后半批：{seen_calls}")
    check(committed == [u.unit_id for u in units4], f"全部段落按序提交：{committed}")

    # 3d. Non-capacity error (429 / network / 5xx / single timeout) retries WITHOUT shrinking or locking!
    slept: list[float] = []
    nc_ctrl = batch_runner.DynamicBatchController([make_unit(0, "Alpha"), make_unit(1, "Beta")])
    nc_attempts = {"n": 0}

    def nc_complete(prompt: str, *, purpose: str = "translate", max_tokens: int | None = None) -> LLMResult:
        nc_attempts["n"] += 1
        if nc_attempts["n"] == 1:
            raise LLMTimeoutError("single timeout")
        if nc_attempts["n"] == 2:
            raise LLMNetworkError("reset")
        if nc_attempts["n"] == 3:
            raise LLMError("HTTP 502 server error")
        return LLMResult(raw='{"0":"⟦0⟧甲","1":"⟦0⟧乙"}', payload={}, finish_reason="stop")

    g_nc = nc_ctrl.next_batch()
    assert g_nc is not None
    res_nc = batch_runner.execute_dynamic_batch(
        g_nc["units"], complete_fn=nc_complete, single_fetch_fn=lambda u: None,
        on_commit_unit=lambda u, p: None, book_title="T", settings=TranslationSettings(),
        recent=[], glossary=[], rules_list=[], target_lang="zh-Hans",
        controller=nc_ctrl, sleep_fn=slept.append, max_transient_retries=4,
    )
    check(len(res_nc["committed_ids"]) == 2 and len(slept) == 3,
          f"非容量错误退避重试后成功（退避次数 {len(slept)}）")
    check(nc_ctrl.locked_steady is False and nc_ctrl.max_segs == 60,
          "单次超时/网络/5xx 不触发缩容也不锁死稳态")

    # 3e. Consecutive timeouts escalate to capacity failure & downscale; single-unit failure terminates cleanly.
    to_ctrl = batch_runner.DynamicBatchController([make_unit(0, "P0"), make_unit(1, "P1")])
    g_to = to_ctrl.next_batch()
    assert g_to is not None

    def to_complete(*a: Any, **kw: Any) -> LLMResult:
        raise LLMTimeoutError("timed out")

    def to_single(u: Unit) -> Any:
        raise LLMTimeoutError("single timed out")

    res_to = batch_runner.execute_dynamic_batch(
        g_to["units"], complete_fn=to_complete, single_fetch_fn=to_single,
        on_commit_unit=lambda u, p: None, book_title="T", settings=TranslationSettings(),
        recent=[], glossary=[], rules_list=[], target_lang="zh-Hans",
        controller=to_ctrl, sleep_fn=lambda s: None, max_transient_retries=1, local_bisect=True,
    )
    check(to_ctrl.locked_steady is True and to_ctrl.target_chars == 6000,
          "连续超时判定为容量错误并触发缩容锁定")
    check(len(res_to["errors"]) >= 1 and len(res_to["committed_ids"]) == 0,
          "单段超时耗尽后明确记录错误且不卡死")


# --------------------------------------------------------------------------- #
# §4. Colon & List Boundary Protection + Single Over-Limit Unit
# --------------------------------------------------------------------------- #
def test_section4_colon_list_boundaries() -> None:
    print("\n-- §4. 冒号关联拉取、列表边界与超长单段 --")
    # Colon lookahead up to 1.5 * target_chars (150 * 1.5 = 225) for non-heading unit.
    q1 = [
        make_unit(0, "The core principles are:"),  # len=24 + 25 = 49
        make_unit(1, "X" * 110),                  # 49 + 135 = 184 (>150, <=225) -> MUST pull because previous ends ':'
        make_unit(2, "Later paragraph."),
    ]
    grp1, rest1 = batching.pull_next_json_batch(q1, target_chars=150, max_segs=60)
    check([u.unit_id for u in grp1["units"]] == ["d000-u0000", "d000-u0001"] and len(rest1) == 1,
          "冒号结尾允许 1.5 倍内将紧邻非标题段落拉入本批")

    q2 = [
        make_unit(0, "下一部分标题："),
        make_unit(1, "第二章", kind="heading", tag="h2"),
    ]
    grp2, rest2 = batching.pull_next_json_batch(q2, target_chars=150, max_segs=60)
    check([u.unit_id for u in grp2["units"]] == ["d000-u0000"] and len(rest2) == 1,
          "冒号后遇 h1-h6 标题绝不拉入同批")

    # Colon MUST NOT exceed hard max_segs (even within 1.5x chars).
    q3 = [make_unit(i, "Short:") for i in range(62)]
    grp3, rest3 = batching.pull_next_json_batch(q3, target_chars=8000, max_segs=60)
    check(len(grp3["units"]) == 60 and len(rest3) == 2,
          f"冒号拉取绝不突破 max_segs=60 硬上限（实际 {len(grp3['units'])}）")

    # List items split cleanly between full items; single over-limit runs unclipped.
    li_units = [make_unit(i, f"List item {i} content.", kind="list_item", tag="li") for i in range(4)]
    grp4, rest4 = batching.pull_next_json_batch(li_units, target_chars=110, max_segs=60)
    check(len(grp4["units"]) == 2 and len(rest4) == 2, "列表项按完整条目边界分批")
    big = [make_unit(0, "Z" * 9000)]
    grp5, rest5 = batching.pull_next_json_batch(big, target_chars=8000, max_segs=60)
    check(grp5["kind"] == "single" and len(grp5["units"][0].source_plain()) == 9000 and not rest5,
          "单段超限单独发送不截断")


# --------------------------------------------------------------------------- #
# §5 & §6. OpenAIAdapter Adaptive 400 Downgrade & Completeness Verification
# --------------------------------------------------------------------------- #
def test_section5_6_adapter_and_completeness() -> None:
    print("\n-- §5/6. OpenAIAdapter 参数自适应降级与完整性校验 --")
    seen_bodies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        seen_bodies.append(body)
        idx = len(seen_bodies)
        if idx == 1:
            return httpx.Response(400, json={"error": {"message": "Unrecognized request argument: thinking"}})
        if idx == 2:
            return httpx.Response(400, json={"error": {"message": "Use 'max_completion_tokens' instead of 'max_tokens'"}})
        if body.get("user_trigger_ctx") or ("CTX_ERR" in str(body.get("messages"))):
            return httpx.Response(400, json={"error": {"message": "This model's maximum context length is exceeded: context_length_exceeded"}})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"0": "⟦0⟧好"}'}, "finish_reason": "stop"}],
                  "usage": {"prompt_tokens": 5, "completion_tokens": 3}},
        )

    adapter = OpenAIAdapter(
        model="gpt-test",
        conn={"provider": "openai", "base_url": "https://mock.invalid/v1", "api_key": "k",
              "model": "gpt-test", "vision_model": "gpt-test"},
        max_attempts=3,
    )
    adapter._http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        res1 = adapter.complete("sys", "user1", max_tokens=4096)
        check(res1.finish_reason == "stop", "LLMResult 记录 finish_reason")
        check("thinking" in seen_bodies[0] and seen_bodies[0].get("response_format") == {"type": "json_object"},
              "首次请求开启 json_object 并关闭 thinking")
        check("thinking" not in seen_bodies[1], "HTTP 400 报错后自动剔除 thinking 重试")
        check("max_completion_tokens" in seen_bodies[2] and "max_tokens" not in seen_bodies[2],
              "HTTP 400 后切换为 max_completion_tokens")

        res2 = adapter.complete("sys", "user2", max_tokens=4096)
        check("thinking" not in seen_bodies[3] and "max_completion_tokens" in seen_bodies[3],
              "同一运行后续请求直接记住降级状态，不再发送被拒参数")

        raised_cap = False
        try:
            adapter.complete("sys", "CTX_ERR", max_tokens=4096)
        except LLMCapacityError:
            raised_cap = True
        check(raised_cap, "context_length HTTP 400 精准分类为 LLMCapacityError")
    finally:
        adapter._http.close()

    # §6 finish_reason == "length" rejected even with valid partial JSON.
    u0 = make_unit(0, "Hello")
    ok_trunc, reason_trunc = batching.parse_json_batch_response(
        '{"0": "⟦0⟧你好"}', None, {"0": u0}, finish_reason="length",
    )
    check(ok_trunc is None and reason_trunc == "truncated_length",
          f"即使 JSON 语法合法，finish_reason='length' 仍必须判定截断失败：{reason_trunc}")


def main() -> int:
    test_section1_prompt_preservation()
    test_section2_prefilter()
    test_section3_dynamic_batching()
    test_section4_colon_list_boundaries()
    test_section5_6_adapter_and_completeness()
    print("\n-- summary --")
    print(json.dumps({"ok": not FAILURES, "failures": FAILURES}, ensure_ascii=False))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
