"""Automatic volume/part ordering for multi-volume collections."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-volmap-"))))

from app import studio  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    folder = Path(tempfile.mkdtemp(prefix="et-volmap-files-"))
    zh1 = folder / "第一部.txt"
    zh1.write_text("第一部 古代\n\n人口与价格在古代社会中缓慢变化。\n\n制度延续。", encoding="utf-8")
    zh2 = folder / "第二部.txt"
    zh2.write_text("第二部 近代\n\n近代人口增长与价格革命改变社会结构。\n\n制度随之改变。", encoding="utf-8")
    en1 = folder / "part-one.txt"
    en1.write_text("Part I Ancient\n\nPopulation and prices changed slowly.\n\nInstitutions persisted.", encoding="utf-8")
    en2 = folder / "part-two.txt"
    en2.write_text("Part II Modern\n\nPopulation growth changed society.\n\nInstitutions followed.", encoding="utf-8")

    refs = studio._order_volumes([zh2, zh1], reference=True)
    origs = studio._order_volumes([en2, en1], reference=False)
    check([p.name for p in refs] == ["第一部.txt", "第二部.txt"],
          f"中译本按部次排序：{[p.name for p in refs]}")
    check([p.name for p in origs] == ["part-one.txt", "part-two.txt"],
          f"原版按 Part 顺序排序：{[p.name for p in origs]}")
    check(studio._first_ordinal("第二十三章 结论") == 23, "中文数字章节号可解析")
    check(studio._first_ordinal("Volume IV") == 4, "罗马数字分卷号可解析")

    session = studio.analyze_groups([{
        "name": "年代四部曲", "references": [zh2, zh1],
        "originals": [en2, en1],
    }], adapter=None, name="分卷自动映射")
    groups = session.get("groups") or []
    check(bool(groups), "分组信息保留")
    check(groups[0]["references"] == ["第一部", "第二部"],
          f"会话记录中译本顺序：{groups[0]['references']}")
    check(groups[0]["originals"] == ["part-one", "part-two"],
          f"会话记录原版顺序：{groups[0]['originals']}")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "Chinese ordinal / Roman volume / group order"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
