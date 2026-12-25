"""Opt-in, minimal-cost live check that a REAL model honours the packed-batch
contract (separator + globally shifted ⟦n⟧ markers).

Offline suites already prove the fallback path; this one proves the happy path
against the configured OpenAI-compatible endpoint. It sends one batch request,
or -- if the model mangles the separators -- one batch plus per-unit fallbacks.
The API key stays inside a throwaway ET_DATA_DIR and is never printed.

Never part of the default suite. Run explicitly (costs a few requests):
    ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_packing.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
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

_tmp = Path(tempfile.mkdtemp(prefix="et-live-packing-"))
_conn = json.loads(DEFAULT_CONN.read_text(encoding="utf-8"))
_saved_model = str(_conn.get("model", ""))
if _saved_model.lower().endswith(":batch"):
    _conn["model"] = _saved_model[:-len(":batch")]
if os.getenv("ET_LIVE_MODEL"):
    _conn["model"] = os.environ["ET_LIVE_MODEL"]
(_tmp / "connection.json").write_text(json.dumps(_conn, ensure_ascii=False),
                                      encoding="utf-8")
os.environ["ET_DATA_DIR"] = str(_tmp)
os.environ["ET_LLM_MOCK"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import connections, rules, store  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    from app.main import app
    tc = TestClient(app, base_url="http://127.0.0.1")
    src = _tmp / "live_packing.txt"
    src.write_text("A short heading about method.\n\n"
                   "A second short paragraph.\n\n"
                   "A third short paragraph.\n", encoding="utf-8")
    r = tc.post("/api/import", json={"path": str(src)})
    if r.status_code != 200:
        print(json.dumps({"ok": False, "error": "导入失败: " + r.text[:200]},
                         ensure_ascii=False))
        return 1
    book = r.json()["book_id"]
    settings = store.load_settings(book)
    settings.image_confirmed = True
    settings.names_lookup = False
    settings.names_web_fallback = False
    settings.concurrency = 1
    store.save_settings(book, settings)

    pipe = Pipeline(book)
    units = [u for u in pipe.ms.all_units() if not u.is_blank()
             and len(u.source_plain()) <= 80][:3]
    if len(units) < 2:
        print(json.dumps({"ok": False, "error": "没有足够的短单元"}, ensure_ascii=False))
        return 1

    started = time.monotonic()
    try:
        res = pipe._translate_batch(units)
    except Exception as exc:
        msg = str(exc)[:300]
        geo = "403" in msg or "not available in your region" in msg.lower()
        print(json.dumps({
            "ok": False,
            "error_type": "endpoint_unavailable" if geo else "request_failed",
            "error": msg, "model": _conn.get("model", ""),
            "hint": ("当前网关／地区不允许该模型，离线回归已覆盖打包与回退逻辑；"
                     "换一个可用模型后可用 ET_LIVE_MODEL=<id> 重跑本脚本。"
                     if geo else "检查 base_url、代理与超时后重跑。"),
        }, ensure_ascii=False))
        return 1
    elapsed = round(time.monotonic() - started, 2)

    check(len(res["payloads"]) == len(units), "每组返回的段落数与请求一致")
    check(all(rules.validate_markers(u, p["text"])
              for u, p in zip(units, res["payloads"])),
          "每个段落的 ⟦n⟧ 标记数量与顺序完整")
    zh = sum(1 for _u, p in zip(units, res["payloads"])
             if rules.CJK_RE.search(p["text"]))
    check(zh == len(units), "每段译文都含中文（没有整段照抄英文）")
    check(all(bool(p.get("batched")) == (not res["fallback"])
              for _u, p in zip(units, res["payloads"])),
          "成功打包时每段共享一次请求记账，回退时每段各自记账")
    print(f"INFO  本轮真实模型 {'遵守' if not res['fallback'] else '未遵守'}打包分隔契约；"
          f"用时 {elapsed} 秒，省下 {res['saved']} 次请求")
    print(json.dumps({
        "ok": not FAILURES, "failures": FAILURES, "elapsed_sec": elapsed,
        "packed_units": len(units), "fallback": res["fallback"],
        "saved_requests": res["saved"], "mode": connections.status().get("mode"),
        "model": _conn.get("model", ""),
    }, ensure_ascii=False))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
