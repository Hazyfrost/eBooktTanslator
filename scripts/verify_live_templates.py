"""Opt-in, minimal-cost live acceptance for templates + reference translations.

Proves that a real gateway, when the prompt contains a template card and a few
read-only samples from another Chinese translation, still:
  * translates only <SOURCE_MARKED>, keeps every ⟦n⟧ placeholder,
  * does not copy the reference wording or any prompt header into the output,
  * produces a same-format export with zero style leakage.

Never part of the default suite. Run explicitly (a few paid requests):
    ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_templates.py

The key is copied into a throwaway ET_DATA_DIR and is never printed; the
user's real projects, saved model choice and template library are untouched.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if os.getenv("ET_LIVE_ACCEPT", "0") != "1":
    print(json.dumps({"skipped": True,
                      "reason": "需要显式设置 ET_LIVE_ACCEPT=1 才会发起付费的真实联网请求"},
                     ensure_ascii=False))
    raise SystemExit(0)

DEFAULT_CONN = ROOT / "data" / "connection.json"
if not DEFAULT_CONN.exists():
    print(json.dumps({"ok": False, "error": "本机未找到 data/connection.json"},
                     ensure_ascii=False))
    raise SystemExit(1)
_tmp = Path(tempfile.mkdtemp(prefix="et-live-tpl-"))
_conn = json.loads(DEFAULT_CONN.read_text(encoding="utf-8"))
_saved_model = str(_conn.get("model", ""))
if _saved_model.lower().endswith(":batch"):
    _conn["model"] = _saved_model[:-len(":batch")]
    print("note: 已保存模型 " + _saved_model + " 是异步批量变体，本次临时改用 " + _conn["model"])
if os.getenv("ET_LIVE_MODEL"):
    _conn["model"] = os.environ["ET_LIVE_MODEL"]
if str(_conn.get("vision_model", "")).lower().endswith(":batch"):
    _conn["vision_model"] = ""
(_tmp / "connection.json").write_text(json.dumps(_conn, ensure_ascii=False),
                                      encoding="utf-8")
os.environ["ET_DATA_DIR"] = str(_tmp)
os.environ["ET_LLM_MOCK"] = "0"

from app import connections, references, rules, store, templates  # noqa: E402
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
"""

REFERENCE = """价值形式并不是一个单纯的名称，它表示的是商品之间在交换中取得的那种社会关系的规定性。

马克思在这里把使用价值和交换价值区分开来，并且指出二者的对立并不是概念上的对立，而是现实运动中的对立。

因此，当我们考察资本的循环时，必须把流通过程与生产过程同时纳入分析，不能把其中任何一环抽掉。

这一论断在《政治经济学批判大纲》中已经以另一种方式出现，但只有在成熟的叙述里才获得严格的形式。

黑格尔所谓扬弃并不是简单的取消，而是把先前的环节保留在更高的规定之中，这一点必须准确译出。
"""


def main() -> int:
    status = connections.status()
    check(status.get("mode") == "live" and bool(status.get("has_key")),
          "本机连接为真实联网模式且密钥已配置")
    print("endpoint: " + str(status.get("base_url")) +
          " | model: " + str(status.get("model")))

    folder = Path(tempfile.mkdtemp(prefix="et-live-tpl-src-"))
    source = folder / "live_template_sample.md"
    source.write_bytes(fmt_common.encode_text(SAMPLE, "utf-8"))
    ms, info = import_book(source)
    check(info.get("format") == "md" and info.get("units", 0) >= 2,
          "小样本被正确解析为可翻译单元")
    bid = ms.book_id

    ref = references.upload("other_zh_translation.txt", REFERENCE.encode("utf-8"))
    check(ref["ok"] and ref["reference"]["stats"]["samples"] >= 3,
          "参考中译本提取到中文风格样例")
    rid = ref["id"]
    learned = references.learn(rid, None, False)
    check(learned["learned_by"] == "local", "方法要点已归纳（不额外消耗请求）")

    tpl = templates.save_template({
        "name": "联网验收 · 历史学细化模板", "kind": "school",
        "parent": "tpl-history",
        "fields": {"custom_instructions": "引文与作者转述必须可区分；纪年与编号照原文保留。"},
        "reference_ids": [rid],
    })
    bound = templates.bind(bid, tpl["id"], [rid])
    check(bound["template"]["depth"] == 2 and rid in bound["template"]["reference_ids"],
          "本书绑定学科级子模板并挂载参考译本")

    pipe = Pipeline(bid)
    check(pipe.template is not None and bool(pipe.style_ctx["samples"]),
          "翻译流程读到模板卡与只读风格样例")
    system = rules.system_prompt(
        pipe.settings, "", templates.prompt_text(pipe.template),
        references.method_text(pipe.style_ctx))
    check("【翻译模板" in system and "【参考中译本的翻译方法" in system,
          "真实调用的系统提示词包含模板与方法边界")

    try:
        sample = pipe.trial(limit=1)
    except Exception as exc:
        print(json.dumps({"ok": False,
                          "error": f"真实试译失败：{type(exc).__name__}: {exc}"},
                         ensure_ascii=False))
        return 1
    rows = sample.get("samples", [])
    check(bool(rows) and rows[0].get("status") == "ok",
          "真实模型在带模板与样例的提示词下返回译文")
    text = str(rows[0].get("translation", "")) if rows else ""
    check(bool(re.search(r"[\u4e00-\u9fff]", text)), "译文确为简体中文")
    check("价值形式并不是一个单纯的名称" not in text
          and "黑格尔所谓扬弃" not in text
          and all(p not in text for p in rules.STYLE_LEAK_PATTERNS),
          "真实模型没有抄写参考译本词句，也没有输出提示词标题")
    check("⟦" not in text, "界面展示的译文已正确还原占位符")

    unit = pipe.ms.unit(rows[0]["unit_id"])
    check(unit is not None and rules.validate_markers(unit, unit.translation or ""),
          "真实译文逐片段保留全部 ⟦数字⟧ 标记")
    task = pipe.run_full()
    check(task.get("state") == "done" and not task.get("failures"),
          "真实模型完成整本小样本翻译")
    report = pipe.export("联网模板小样本.md")
    check(bool(report["ok"]) and report["style_leak"]["count"] == 0,
          "导出校验通过且模板／样例零泄漏")
    body = Path(report["export_path"]).read_bytes().decode("utf-8", "replace")
    check("联网验收 · 历史学细化模板" not in body
          and "价值形式并不是一个单纯的名称" not in body
          and references.STYLE_HEADER not in body,
          "导出文件不含模板名、参考译本词句或样例标题")
    print("sample_translation: " + json.dumps(text[:160], ensure_ascii=False))

    usage = pipe.ms.usage
    print("result: " + json.dumps({
        "ok": not FAILURES, "failures": FAILURES,
        "model": status.get("model"), "tokens_in": usage.get("tokens_in", 0),
        "tokens_out": usage.get("tokens_out", 0),
        "requests": usage.get("requests", 0),
        "cost_usd_estimate": usage.get("cost_usd", 0),
    }, ensure_ascii=False))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
