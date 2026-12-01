"""Verify stage-1 workflow additions without any external API key.

Covers: cancellation + resume, transient rate-limit / quota notices, token and
ETA accounting, Markdown preview (no unit ids / no blank units), first-mention
person-name annotation, and the rule that round/square bracket text must be
translated instead of being deleted or left in English.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_workflow.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-workflow-"))))

from app import config, epub_io, markdown as md, rules, store  # noqa: E402
from app.llm import LLMCancelled, LLMQuotaError, LLMResult, OpenAIAdapter  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402


def check(failures: list[str], ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        failures.append(label)


class Gateway(BaseHTTPRequestHandler):
    """Local OpenAI-compatible endpoint with programmable status sequence."""

    statuses: list[int] = [200]
    hits: list[dict] = []
    lock = threading.Lock()

    def log_message(self, *args):  # keep test output clean
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        with Gateway.lock:
            Gateway.hits.append({"model": body.get("model"), "path": self.path})
            status = Gateway.statuses.pop(0) if Gateway.statuses else 200
        if status >= 400:
            payload = json.dumps({"error": {"message": "insufficient credits" if status == 402
                                                        else "rate limit exceeded"}}).encode()
        else:
            payload = json.dumps({
                "model": body.get("model", "test"),
                "choices": [{"message": {"content": '{"text":"ok"}'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 7},
            }).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def local_gateway() -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def fake_conn(port: int) -> dict:
    return {
        "provider": "custom", "label": "local", "base_url": f"http://127.0.0.1:{port}/v1",
        "api_key": "sk-local-test", "model": "test/model", "vision_model": "test/model",
        "timeout": 5, "mock": False, "proxy": "", "site_url": "", "site_title": "",
        "price_in": 0.001, "price_out": 0.002, "note": "",
    }


class MarkerAdapter:
    """Deterministic stand-in that echoes the marked source as its translation."""

    name = "mock"  # skip the bracket corrective retry in these unit tests
    notice = None
    cancel = None

    def __init__(self, fail_after: int | None = None, kind: str = "quota"):
        self.calls = 0
        self.fail_after = fail_after
        self.kind = kind

    def complete(self, system, user, purpose="translate"):
        if purpose != "translate" or "<SOURCE_MARKED>" not in user:
            # Book-level preparation calls (analyze, terms, outline, style)
            # are not translated units; keep them out of the unit quota budget.
            if purpose == "terms":
                return LLMResult(payload={"terms": [
                    {"source": "value-form", "target": "价值形式", "note": ""}]},
                    tokens_in=5, tokens_out=3, model="fake")
            if purpose == "analyze":
                return LLMResult(payload={"summary": "测试摘要", "concepts": []},
                                 tokens_in=5, tokens_out=3, model="fake")
            return LLMResult(payload={}, tokens_in=5, tokens_out=3, model="fake")
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise LLMQuotaError("测试：账户额度不足或持续限流", kind=self.kind)
        import re
        m = re.search(r"<SOURCE_MARKED>\s*(.*?)\s*</SOURCE_MARKED>", user, re.S)
        text = m.group(1) if m else ""
        return LLMResult(payload={"text": text, "terms_used": []},
                         tokens_in=30, tokens_out=12, model="fake")

    def complete_vision(self, system, user, image, mime, purpose="image"):
        return LLMResult(payload={"has_text": False}, tokens_in=1, tokens_out=1, model="fake")


def fresh_book(label: str):
    src = ROOT / "data" / "sample" / f"workflow_{label}.epub"
    shutil.copy2(ROOT / "data" / "sample" / "sample.epub", src)
    ms, _ = import_book(src)
    # These legacy checks assert EXACTLY one translated unit per request (cancel
    # after 2, quota after 2). Pin the strict serial / no-packing mode for them;
    # the new default concurrency and short-unit packing are verified separately
    # in verify_speed.py / verify_packing.py.
    store.save_settings(ms.book_id, TranslationSettings(
        image_confirmed=True, concurrency=1, pack_short_units=False))
    return ms


def main() -> int:
    failures: list[str] = []
    sample = ROOT / "data" / "sample" / "sample.epub"
    build(sample)

    # ---- 1. bracket text is real translatable content ----------------------
    parsed, _ = epub_io.parse_epub(sample)
    bracket_unit = next((u for u in parsed.all_units() if "Ricardo" in u.source_plain()), None)
    check(failures, bracket_unit is not None, "样例书含有圆括号与方括号文字的段落")
    if bracket_unit:
        unlocked = [s.original for s in bracket_unit.slots
                    if not s.locked and any(w in s.original for w in ("Ricardo", "emphasis", "Hegel"))]
        check(failures, bool(unlocked), "括号内自然语言片段没有被误判为 locked")
    src_text = "Marx (1817) and Ricardo [1817, p. 42] treat it (a purely social relation) differently [see Chapter Two]."
    check(failures, len(rules.bracket_bodies(src_text)) >= 3, "圆括号与方括号内容都能被识别")

    kept, removed = rules.dedupe_annotations(
        "⟦0⟧这是（see above）与［强调为原文所加］（another note）")
    check(failures, "（see above）" in kept and "（another note）" in kept and removed == 0,
          "原文自带括号不再被括注去重逻辑删除")
    check(failures, "［强调为原文所加］" in kept, "方括号内容保持完整")

    residue_en = rules.untranslated_brackets(src_text, "马克思 (1817) 和李嘉图 [1817, p. 42] (a purely social relation) 不同 [see Chapter Two]")
    residue_zh = rules.untranslated_brackets(src_text, "马克思（1817年）与李嘉图［1817，第42页］论述不同（一种纯粹的社会关系）［见第二章］")
    check(failures, len(residue_en) >= 2 and not residue_zh,
          "括号内残留英文可被检出，译成中文后不再报警")
    prompt = rules.system_prompt(TranslationSettings(), "")
    check(failures, "方括号" in prompt and "⟪P:" in prompt and "⟪T:" in prompt,
          "系统提示词明确要求翻译括号文字并输出人名/术语标记")

    # ---- 2. person-name annotation: first occurrence in the whole book -----
    seen: set[str] = set()
    t1, n1, _ = rules.process_annotations(
        "⟦0⟧马克思⟪P:Marx⟫讨论价值形式⟪T:value-form⟫与马克思⟪P:Marx⟫。⟪T:value-form⟫", seen)
    check(failures, "（Marx）" in t1 and "（value-form）" in t1 and n1 == ["marx"],
          "人名与难译术语的显式标记被转成括号注释")
    check(failures, t1.count("（Marx）") == 1 and t1.count("（value-form）") == 1,
          "同段内重复的人名与术语标记被去重")
    t2, n2, _ = rules.process_annotations("⟦0⟧马克思⟪P:Marx⟫再次出现", seen)
    check(failures, "（Marx）" not in t2 and n2 == [], "全书第二次出现的人名不再括注原名")
    check(failures, "⟪" not in t1 + t2, "没有标记残留到译文中")
    check(failures, rules.marker_indices(t1) == {0}, "注释处理没有破坏 ⟦数字⟧ 占位符")

    # ---- 3. Markdown preview: compact, no ids, no blank units --------------
    blank = [u for u in parsed.all_units() if u.is_blank()]
    check(failures, len(blank) >= 1, "样例书含空白段落用于过滤")
    payload = md.visible_payload(parsed, 0, 1000)
    check(failures, payload["hidden_blank"] == len(blank), "空白段落被隐藏并有计数")
    check(failures, "-u0" not in payload["markdown"], "Markdown 预览不含内部单元编号")
    check(failures, all(u["source"].strip() or u["translation"].strip()
                        for u in payload["units"]), "可见单元列表中不含纯空白单元")
    full = md.book_markdown(parsed)
    check(failures, "# " in full and "## " in full, "Markdown 保留标题层级")

    # ---- 4. normal run: token usage + ETA + report -------------------------
    book = fresh_book("normal")
    p = Pipeline(book.book_id)
    task = p.run_full()
    check(failures, task["state"] == "done", "整书翻译正常完成")
    usage = task.get("usage", {})
    check(failures, usage.get("tokens_total", 0) > 0 and usage.get("tokens_in", 0) > 0,
          "任务过程中记录本次输入/输出/合计 token")
    check(failures, "elapsed_text" in usage and "eta_text" in usage and "cumulative" in usage,
          "记录了已耗时、预计剩余时间与全书累计消耗")
    check(failures, usage.get("cost_usd", 0) > 0, "记录了本次估算费用")
    report = store.read_json(store.p_report(book.book_id), {})
    check(failures, report.get("last_run", {}).get("state") == "done",
          "完成后报告保留本次任务摘要")
    check(failures, report.get("usage", {}).get("tokens_total", 0) > 0,
          "报告展示累计 token 合计")
    check(failures, "bracket_residues" in report, "报告包含括号内疑似未翻译提示项")

    # ---- 5. cancellation + resume ------------------------------------------
    cancelled_book = fresh_book("cancel")
    state = {"done": 0}
    p2 = Pipeline(cancelled_book.book_id)
    task2 = p2.run_full(progress=lambda t: state.update(done=t.get("done", 0)),
                        cancel=lambda: state["done"] >= 2)
    check(failures, task2["state"] == "cancelled", "翻译过程中可取消，任务状态为已取消")
    check(failures, 0 < task2["done"] < task2["total"], "取消发生在中途而非开头或结尾")
    ms2 = store.load_manuscript(cancelled_book.book_id)
    check(failures, any(u.translation is None for u in ms2.all_units()),
          "取消后未完成段落仍保持未翻译")
    check(failures, any(u.translation is not None for u in ms2.all_units()),
          "取消不会丢失已完成译文")
    resumed = Pipeline(cancelled_book.book_id).run_full()
    check(failures, resumed["state"] == "done" and resumed["done"] > 0,
          "取消后可「继续」把剩余段落翻译完")

    # ---- 6. quota / rate-limit stop cleanly, notices are surfaced ----------
    import app.pipeline as pipeline_mod
    original_get_adapter = pipeline_mod.get_adapter
    try:
        for kind, expected in (("quota", "quota_stopped"), ("rate_limit", "rate_limited")):
            b = fresh_book(kind)
            adapter = MarkerAdapter(fail_after=2, kind=kind)
            pipeline_mod.get_adapter = lambda *a, _a=adapter, **k: _a
            t = Pipeline(b.book_id).run_full()
            check(failures, t["state"] == expected, f"{kind} 触发安全暂停（{expected}）")
            check(failures, not t["failures"], f"{kind} 不计入普通单元失败，可继续")
            check(failures, bool(t.get("notice")) and t["notice"]["kind"] == kind,
                  f"{kind} 有明确的临时提示")
            check(failures, t["done"] == 2, f"{kind} 保留了已完成的译文")
    finally:
        pipeline_mod.get_adapter = original_get_adapter

    # ---- 7. real adapter: 429 retry notices, 402 quota, cancel in wait -----
    server, port = local_gateway()
    conn = fake_conn(port)
    try:
        notices = []
        Gateway.statuses = [429, 429, 200]
        a = OpenAIAdapter(conn=conn)
        a.notice = lambda n: notices.append(n)
        result = a.complete("sys", "user")
        check(failures, result.tokens_in == 12 and result.tokens_out == 7,
              "限流重试后仍能正常返回并计入 token")
        check(failures, sum(1 for n in notices if n["kind"] == "rate_limit") >= 2,
              "429 发出限流临时提示并自动重试")

        Gateway.statuses = [402]
        notices.clear()
        a2 = OpenAIAdapter(conn=conn)
        a2.notice = lambda n: notices.append(n)
        quota_raised = False
        try:
            a2.complete("sys", "user")
        except LLMQuotaError as exc:
            quota_raised = exc.kind == "quota"
        check(failures, quota_raised and any(n["kind"] == "quota" for n in notices),
              "402 / 额度不足立即安全暂停并给出提示，不空耗重试")

        Gateway.statuses = [429]
        a3 = OpenAIAdapter(conn=conn)
        counter = {"n": 0}

        def cancel_later():
            counter["n"] += 1
            return counter["n"] > 1

        a3.cancel = cancel_later
        cancel_raised = False
        try:
            a3.complete("sys", "user")
        except LLMCancelled:
            cancel_raised = True
        check(failures, cancel_raised, "等待重试期间取消可立即生效")
    finally:
        server.shutdown()
        server.server_close()

    result = {"ok": not failures, "failures": failures,
              "usage_tokens": usage.get("tokens_total", 0),
              "eta_text": usage.get("eta_text"),
              "cancelled_done": task2.get("done"), "cancelled_total": task2.get("total"),
              "hidden_blank": payload["hidden_blank"],
              "mode": config.llm_status()["mode"]}
    print("result:", json.dumps(result, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
