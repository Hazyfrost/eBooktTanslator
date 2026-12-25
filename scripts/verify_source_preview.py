"""Offline checks for the original-text preview tab.

The preview sits before "准备翻译" and shows the source text only: no
translations, no markers, no writes. It has to work on a freshly imported book
that has nothing translated yet, page through units, and filter by chapter.
"""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-source-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import store  # noqa: E402
from app.main import app  # noqa: E402
from scripts.make_sample_epub import build as build_epub  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-source-files-"))
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def book_state(book_id: str) -> dict:
    return client.get(f"/api/books/{book_id}").json()


def main() -> int:
    print("---------- 1. 接口 ----------")
    epub = build_epub(TMP / "book.epub")
    imported = client.post("/api/import", json={"path": str(epub)}).json()
    book_id = imported["book_id"]
    ms = store.load_manuscript(book_id)
    check(ms is not None, "样例书导入成功")

    first = client.get(f"/api/books/{book_id}/source", params={"offset": 0, "limit": 5})
    check(first.status_code == 200, f"原文预览接口返回 200：{first.text[:120]}")
    data = first.json()
    check(data["total"] > 5 and data["count"] == 5,
          f"分页正确（total={data['total']}, count={data['count']}）")
    unit = data["units"][0]
    check(unit["text"] and "translation" not in unit,
          "只返回原文，不回传译文")
    check(not any("⟦" in u["text"] for u in data["units"]),
          "原文预览不包含占位符标记")
    check(len(data["documents"]) >= 1 and data["documents"][0]["units"] > 0,
          "返回章节列表与每章段数")

    second = client.get(f"/api/books/{book_id}/source", params={"offset": 5, "limit": 5}).json()
    check(second["offset"] == 5, "第二页从第 6 段开始")
    check({u["unit_id"] for u in first.json()["units"]} !=
          {u["unit_id"] for u in second["units"]}, "翻页返回不同单元")

    doc_id = data["documents"][0]["doc_id"]
    scoped = client.get(f"/api/books/{book_id}/source",
                        params={"doc_id": doc_id, "limit": 100}).json()
    check(scoped["units"] and all(u["doc_id"] == doc_id for u in scoped["units"]),
          "按章节筛选只返回该章单元")
    check(scoped["total"] == data["documents"][0]["units"],
          "章节筛选后的总数与章节统计一致")

    capped = client.get(f"/api/books/{book_id}/source", params={"limit": 9999}).json()
    check(capped["limit"] == 300, "单页条数上限 300")

    huge = client.get(f"/api/books/{book_id}/source", params={"offset": 99999, "limit": 10}).json()
    check(huge["offset"] <= max(0, huge["total"] - 1), "超大偏移量被夹回有效范围")

    missing = client.get("/api/books/no-such-book/source")
    check(missing.status_code == 404, "不存在的项目返回 404")

    print("---------- 2. 只读，不改变书稿 ----------")
    before = book_state(book_id)
    for _ in range(3):
        client.get(f"/api/books/{book_id}/source", params={"limit": 20})
    after = book_state(book_id)
    check(before["total_units"] == after["total_units"]
          and before["offset"] == after["offset"],
          "多次预览不会改变书稿结构")
    check(not any(u.get("translation") for u in after["units"]),
          "未翻译的书仍然没有译文（预览不写回）")

    print("---------- 3. 界面位置与接线 ----------")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    source_tab = html.index('data-tab="source"')
    check(source_tab < html.index('data-tab="settings"'),
          "「原文」排在「准备」之前")
    check(source_tab < html.index('data-tab="read"'),
          "「原文」排在「阅读与校订」之前")
    for token in ('id="tab-source"', 'id="sourceBody"', 'id="sourceDoc"',
                  'id="sourceLimit"', 'id="btnSourcePrev"', 'id="btnSourceNext"',
                  'id="btnSourceTop"', 'id="sourceShowIds"'):
        check(token in html, f"界面包含 {token}")
    for token in ("function loadSource", "function renderSource",
                  '/source?', '"source"', "sourceStep("):
        check(token in js, f"前端包含 {token}")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "source endpoint / paging / chapter filter / "
                                           "read-only / tab order / UI wiring"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
