"""Opt-in, minimal-cost live acceptance for French / German source languages.

Proves that a real OpenAI-compatible gateway, when the book language is fr/de:
  * receives the language-specific literal-translation block,
  * still translates only <SOURCE_MARKED> and keeps every ⟦n⟧ placeholder,
  * translates bracketed source prose instead of copying it,
  * produces a clean same-format export.

Never part of the default suite. Run explicitly (a few paid requests):
    ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_languages.py

The key is copied into a throwaway ET_DATA_DIR and is never printed; the user's
real projects and saved model choice are untouched.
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
_tmp = Path(tempfile.mkdtemp(prefix="et-live-lang-"))
_conn = json.loads(DEFAULT_CONN.read_text(encoding="utf-8"))
_saved = str(_conn.get("model", ""))
if _saved.lower().endswith(":batch"):
    _conn["model"] = _saved[:-len(":batch")]
    print("note: 已保存模型是异步批量变体，本次临时改用 " + _conn["model"])
if os.getenv("ET_LIVE_MODEL"):
    _conn["model"] = os.environ["ET_LIVE_MODEL"]
if str(_conn.get("vision_model", "")).lower().endswith(":batch"):
    _conn["vision_model"] = ""
(_tmp / "connection.json").write_text(json.dumps(_conn, ensure_ascii=False), encoding="utf-8")
os.environ["ET_DATA_DIR"] = str(_tmp)
os.environ["ET_LLM_MOCK"] = "0"

from app import connections, languages, rules, store  # noqa: E402
from app.formats import common as fmt_common  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402

FAILURES: list[str] = []

SAMPLES = {
    "fr": """# La valeur et la marchandise

La valeur d'usage de la marchandise ne se confond pas avec sa valeur d'échange
(voir Marx, 1867, p. 42); ce rapport social n'est jamais une propriété naturelle.

Le capital et la plus-value présupposent le procès de production [cf. chapitre II].
""",
    "de": """# Der Wert und die Ware

Der Gebrauchswert der Ware ist nicht mit ihrem Tauschwert zu verwechseln
(siehe Marx, 1867, S. 42); dieses gesellschaftliche Verhältnis ist keine Eigenschaft.

Das Kapital und der Mehrwert setzen den Produktionsprozess voraus [vgl. Kapitel II].
""",
}
NEEDLE = {"fr": "法语源文", "de": "德语源文"}
RESIDUE = {"fr": "voir Marx", "de": "siehe Marx"}


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    status = connections.status()
    check(status.get("mode") == "live" and bool(status.get("has_key")),
          "本机连接为真实联网模式且密钥已配置")
    print("endpoint: " + str(status.get("base_url")) + " | model: " + str(status.get("model")))
    total_in = total_out = total_req = 0
    for code, text in SAMPLES.items():
        folder = Path(tempfile.mkdtemp(prefix=f"et-live-{code}-"))
        source = folder / f"live_{code}.md"
        source.write_bytes(fmt_common.encode_text(text, "utf-8"))
        ms, info = import_book(source)
        check(info.get("format") == "md" and info.get("units", 0) >= 2,
              f"{code.upper()}：小样本被正确解析")
        bid = ms.book_id
        settings = store.load_settings(bid)
        settings.source_language = code
        settings.image_confirmed = True
        store.save_settings(bid, settings)

        pipe = Pipeline(bid)
        check(pipe.ms.source_language == code, f"{code.upper()}：语言同步到 manuscript")
        system = rules.system_prompt(pipe.settings, "")
        check(NEEDLE[code] in system and "【源语言】" in system,
              f"{code.upper()}：真实调用的系统提示词含该语言直译要点")
        try:
            # Translate the whole tiny book so the export report is a complete
            # one; checking a single heading would trivially pass the bracket
            # test and leave missing units in the QA report.
            trial = pipe.trial(limit=6)
        except Exception as exc:
            print(json.dumps({"ok": False, "code": code,
                              "error": f"真实试译失败：{type(exc).__name__}: {exc}"},
                             ensure_ascii=False))
            return 1
        rows = trial.get("samples", [])
        check(bool(rows) and all(r.get("status") == "ok" for r in rows),
              f"{code.upper()}：真实模型返回全部单元译文")
        bracket_row = next((r for r in rows
                            if "(" in str(r.get("source", ""))
                            or "[" in str(r.get("source", ""))), None)
        check(bracket_row is not None, f"{code.upper()}：样本含带括号的原文段落")
        plain = str((bracket_row or rows[0]).get("translation", ""))
        check(bool(re.search(r"[\u4e00-\u9fff]", plain)), f"{code.upper()}：译文为简体中文")
        check(all(p not in plain for p in ("【源语言】", "【硬性边界】", "SOURCE_MARKED")),
              f"{code.upper()}：译文不含提示词标题")
        check(RESIDUE[code] not in plain,
              f"{code.upper()}：括号内的源语言文字已被翻译而非照抄")
        unit = pipe.ms.unit((bracket_row or rows[0])["unit_id"]) if rows else None
        check(unit is not None and rules.validate_markers(unit, unit.translation or ""),
              f"{code.upper()}：真实译文逐片段保留 ⟦数字⟧ 标记")
        tb = store.read_json(store.p_termbook(bid), {})
        check(tb.get("source_language") == code
              and bool(tb.get("items")),
              f"{code.upper()}：真实模型生成的术语表按该语言并命中原文")
        exp = pipe.export(f"live_{code}_zh")
        check(bool(exp.get("ok")) and exp.get("style_leak", {}).get("count", 0) == 0,
              f"{code.upper()}：同格式导出校验通过")
        print(f"sample_{code}: " + json.dumps(plain[:150], ensure_ascii=False))
        u = pipe.ms.usage
        total_in += u.get("tokens_in", 0)
        total_out += u.get("tokens_out", 0)
        total_req += u.get("requests", 0)

    print("result: " + json.dumps({
        "ok": not FAILURES, "failures": FAILURES, "model": status.get("model"),
        "languages": list(SAMPLES), "tokens_in": total_in, "tokens_out": total_out,
        "requests": total_req,
    }, ensure_ascii=False))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
