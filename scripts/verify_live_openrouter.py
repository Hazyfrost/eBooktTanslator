"""Opt-in, minimal-cost live acceptance against the configured real endpoint.

Most verification runs stay offline with ET_LLM_MOCK=1. This one deliberately
sends a *tiny* book to the user-configured OpenAI-compatible / OpenRouter
endpoint to prove the real path works end to end: connectivity, stage-2 term
concordance, one translated unit, placeholder survival and same-format export.

It is never part of the default suite. Run explicitly (costs a few requests):
    ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_openrouter.py

The API key is copied into a throwaway ET_DATA_DIR and is never printed. The
user's real project list is left untouched.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if os.getenv("ET_LIVE_ACCEPT", "0") != "1":
    print(json.dumps({"skipped": True,
                      "reason": "需要显式设置 ET_LIVE_ACCEPT=1 才会发起付费的真实联网请求"},
                     ensure_ascii=False))
    raise SystemExit(0)

# Resolve the real connection *before* importing any app module, then isolate
# all generated projects/exports in a throwaway data directory.
DEFAULT_CONN = ROOT / "data" / "connection.json"
if not DEFAULT_CONN.exists():
    print(json.dumps({"ok": False, "error": "本机未找到 data/connection.json"},
                     ensure_ascii=False))
    raise SystemExit(1)
_tmp = Path(tempfile.mkdtemp(prefix="et-live-accept-"))
_conn = json.loads(DEFAULT_CONN.read_text(encoding="utf-8"))
_saved_model = str(_conn.get("model", ""))
if _saved_model.lower().endswith(":batch"):
    # A :batch variant rejects synchronous chat/completions (HTTP 404). Only
    # this throwaway copy is changed; the user's saved choice is untouched.
    _conn["model"] = _saved_model[:-len(":batch")]
    print("note: 已保存的模型 " + _saved_model + " 是异步批量变体，"
          "本次验收临时改用同名实时模型 " + _conn["model"])
if os.getenv("ET_LIVE_MODEL"):
    _conn["model"] = os.environ["ET_LIVE_MODEL"]
if _conn.get("vision_model", "").lower().endswith(":batch"):
    _conn["vision_model"] = ""
(_tmp / "connection.json").write_text(json.dumps(_conn, ensure_ascii=False),
                                      encoding="utf-8")
os.environ["ET_DATA_DIR"] = str(_tmp)
os.environ["ET_LLM_MOCK"] = "0"

from app import connections, formats, rules, termbook  # noqa: E402
from app.formats import common as fmt_common  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


SAMPLE = """# On the value-form

Marx argues that the value-form (the social form of the commodity) is not a
thing but a relation between persons. See also [the classical discussion].

Use-value and exchange-value must be distinguished before capital is analysed.
The same point (often ignored by Ricardo) appears in the Grundrisse.
"""


def main() -> int:
    status = connections.status()
    check(status.get("mode") == "live" and bool(status.get("has_key")),
          "本机连接为真实联网模式且密钥已配置")
    print("endpoint: " + str(status.get("base_url")) +
          " | model: " + str(status.get("model")))

    ping = connections.test_connection(with_chat=False)
    check(bool(ping.get("ok")), "模型目录接口可用（未发送书稿）")

    folder = Path(tempfile.mkdtemp(prefix="et-live-src-"))
    source = folder / "live_sample.md"
    source.write_bytes(fmt_common.encode_text(SAMPLE, "utf-8"))

    ms, info = import_book(source)
    check(info.get("format") == "md" and info.get("units", 0) >= 2,
          "小样本被正确解析为可翻译单元")

    pipe = Pipeline(ms.book_id)
    try:
        sample = pipe.trial(limit=1)
    except Exception as exc:  # network / provider errors must be explicit
        print(json.dumps({"ok": False, "error": f"真实试译失败：{type(exc).__name__}: {exc}"},
                         ensure_ascii=False))
        return 1
    rows = sample.get("samples", [])
    check(bool(rows) and rows[0].get("status") == "ok",
          "真实模型返回了一段译文")
    if rows and rows[0].get("status") == "ok":
        translated = str(rows[0].get("translation", ""))
        check(bool(re.search(r"[\u4e00-\u9fff]", translated)),
              "译文确为简体中文而非原文回显")
        check(translated.strip() != str(rows[0].get("source", "")).strip(),
              "译文不是原文照抄")

    data = termbook.load(ms.book_id)
    items = data.get("items", [])
    check(0 < len(items) <= termbook.MAX_TERMS,
          f"真实模型生成了术语表且不超过 {termbook.MAX_TERMS} 条（实际 {len(items)}）")
    src_blob = " ".join(u.source_plain() for u in ms.all_units())
    check(all(str(it.get("source", "")) and
              re.search(re.escape(str(it.get("source", ""))), src_blob, re.I)
              for it in items),
          "术语表中的原词都真实出现在书稿里")
    check(len(pipe.items) >= len(items),
          "术语表已并入翻译时使用的术语集")

    # Finish the tiny book so the export is a complete translation (a
    # trial-only export would legitimately report untranslated units).
    task = pipe.run_full()
    check(task.get("state") == "done" and not task.get("failures"),
          "真实模型完成整本小样本翻译（含大纲预分析）")
    print("sample_translation: " + json.dumps(
        (rows[0].get("translation", "") if rows else "")[:160], ensure_ascii=False))

    report = pipe.export("联网小样本.md")
    check(bool(report["ok"]) and not report.get("marker_failures")
          and not report.get("missing_units"),
          "真实译文导出后占位符与结构校验通过")
    v = report["verify"]
    check(v.get("structure_preserved") is True
          and v.get("unit_count_matches") is True
          and not v.get("outline_leak"),
          "导出物结构、单元数与大纲不泄漏均合格")
    out = Path(report["export_path"])
    check(out.suffix.lower() == ".md" and out.exists(),
          "输出与输入同为 Markdown")
    text = out.read_bytes().decode("utf-8", "replace")
    check(bool(re.search(r"[\u4e00-\u9fff]", text)),
          "导出文件中可见真实中文译文")

    usage = pipe.ms.usage
    summary = {
        "ok": not FAILURES, "failures": FAILURES,
        "mode": status.get("mode"), "model": status.get("model"),
        "terms": len(items), "translated_units": len(rows),
        "tokens_in": usage.get("tokens_in", 0),
        "tokens_out": usage.get("tokens_out", 0),
        "requests": usage.get("requests", 0),
        "cost_usd_estimate": usage.get("cost_usd", 0),
    }
    print("result: " + json.dumps(summary, ensure_ascii=False))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
