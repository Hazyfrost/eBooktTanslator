"""Disk alignment cache: retries reuse the same alignment."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-acache-"))))

from app import alignment_cache, studio  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    folder = Path(tempfile.mkdtemp(prefix="et-acache-files-"))
    ref = folder / "ref.txt"
    ref.write_text(
        "第一章 需求\n\n人口、价格与制度之间的关系是经济史的核心问题。\n\n"
        "第二章 供给\n\n技术变化通过价格与工资影响人口结构。\n\n"
        "第三章 结论\n\n长时段结构与短期事件必须同时考虑。", encoding="utf-8")
    orig = folder / "orig.txt"
    orig.write_text(
        "Chapter 1 Demand\n\nPopulation, prices and institutions are central.\n\n"
        "Chapter 2 Supply\n\nTechnology changes affect population through prices.\n\n"
        "Chapter 3 Conclusion\n\nLong-term structures and short events matter.", encoding="utf-8")

    key = alignment_cache.key("ref", "src", {"a": "b"}, 400)
    alignment_cache.put(key, {"pairs": [], "differences": [], "stats": {}})
    check(alignment_cache.get(key) is not None, "对齐缓存可写入/读取")

    first = studio._run_one(ref, orig, adapter=None, name="缓存测试")
    second = studio._run_one(ref, orig, adapter=None, name="缓存测试")
    check(first["stats"].get("alignment_cache") == "miss", "首次对齐为 miss")
    check(second["stats"].get("alignment_cache") == "hit", "同文本再次对齐为 hit")
    check(second.get("pairs_total") == first.get("pairs_total"),
          "缓存命中保持配对数量一致")
    check(bool(list(alignment_cache.CACHE_DIR.glob("*.json"))),
          "磁盘上存在对齐缓存文件")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "cache api / miss / hit / retry consistency"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
