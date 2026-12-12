"""Real-network smoke test for person-name Chinese rendering lookup.

Only the *name string* leaves the machine: no API key, no book text, no model
calls and no cost. Opt-in with ET_LIVE_ACCEPT=1 so the default offline suite
never touches the network.

Wikipedia / Wikidata are unreachable behind some proxies. In that case this
script verifies the safe degradation (general-search fallback or keeping the
Latin original) rather than treating it as a failure.

Run:  ET_LIVE_ACCEPT=1 .venv/Scripts/python.exe scripts/verify_live_names.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-live-names-"))))
os.environ.pop("ET_LLM_MOCK", None)

from app import connections, names, store  # noqa: E402
from app.manuscript import Document, Manuscript, Slot, Unit  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def fake_ms() -> Manuscript:
    u = Unit(unit_id="d000-u0000", doc_id="d000", kind="paragraph", chapter="Ch",
             order=0, slots=[Slot(0, "Stakhanov and Hegel met Adam Smith.", False)])
    return Manuscript(book_id="live-names", title="T", source_epub="", opf_path="",
                      documents=[Document(doc_id="d000", path="d000.xhtml",
                                          title="Ch", spine_order=0, units=[u])])


def main() -> int:
    if os.getenv("ET_LIVE_ACCEPT") != "1":
        print("result:", json.dumps({"skipped": True,
                                    "reason": "set ET_LIVE_ACCEPT=1 to run the free network smoke test"}))
        return 0
    original_mock = connections.is_mock
    connections.is_mock = lambda: False
    settings = TranslationSettings(names_lookup=True, names_web_fallback=True,
                                   names_timeout=2.0)
    outcomes: list[dict[str, Any]] = []
    try:
        for name in ("Stakhanov", "Adam Smith", "Hegel", "Ricardo", "Zzzqqxx"):
            row = names.lookup(name, settings, 2.0)
            outcomes.append({"name": name, "origin": row["origin"],
                             "target": row["target"], "status": row["status"],
                             "sec": row["query_sec"]})
            check(isinstance(row, dict) and {"source", "target", "status",
                                             "origin", "query_sec"} <= set(row),
                  f"{name}：查询返回完整结构")
            check(row["status"] in (names.STATUS_LOCKED, names.STATUS_SUGGESTED,
                                    names.STATUS_KEEP),
                  f"{name}：状态合法")
            check(not row["target"] or any("\u4e00" <= c <= "\u9fff"
                                           for c in row["target"]),
                  f"{name}：非空译法必须含中文")
            check(row["query_sec"] <= 9.0, f"{name}：单次查询有硬超时")
        check(not next(o["target"] for o in outcomes if o["name"] == "Zzzqqxx"),
              "查不到的未知姓名原样保留拉丁原名")
        ricardo = next(o["target"] for o in outcomes if o["name"] == "Ricardo")
        check(ricardo == "李嘉图", "维基地区变体被校正为简体中文通行译法")
        stakhanov = next(o["target"] for o in outcomes if o["name"] == "Stakhanov")
        check(stakhanov == "斯达汉诺夫", "原文只写姓时不补出名字")
        disabled = names.lookup("Stakhanov",
                                TranslationSettings(names_lookup=False), 2.0)
        check(disabled["origin"] == "disabled" and not disabled["target"],
              "关闭查证时不联网且保留原文")
        t0 = time.monotonic()
        ms = fake_ms()
        _, stats = names.prepare("live-names", ms, list(ms.all_units()),
                                 settings, timeout=2.0)
        elapsed = time.monotonic() - t0
        check(elapsed <= stats["budget_sec"] + 2.0,
              "整轮查询不超过硬预算，不会拖慢翻译")
        check(bool(store.read_json(store.p_names("live-names"), {}).get("items")),
              "结果按书缓存，下一轮不重复查")
        check(stats["wiki_available"] in (True, False),
              "记录维基可达性以便速度报告解释")
        if stats["wiki_available"]:
            # A reachable host does not guarantee every per-name lookup beats
            # its short timeout; the local canonical table is a *higher*
            # priority source and must also count as a correct outcome.
            reliable = ("enwiki", "wikidata", "zhwiki", "canonical")
            check(any(o["origin"] in reliable for o in outcomes),
                  "能取得可靠中文译名（维基或本地经典标准译法表）")
            wiki_hits = sum(1 for o in outcomes
                            if o["origin"] in ("enwiki", "wikidata", "zhwiki"))
            print(f"INFO  维基命中 {wiki_hits}/{len(outcomes)}；"
                  "网络抖动时由本地标准译法表兜底，仍给出正确译名")
    finally:
        connections.is_mock = original_mock
    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "outcomes": outcomes}, ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
