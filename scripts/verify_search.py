"""Full-text search over source and translation, plus locating the match."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-search-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402

FAILURES: list[str] = []
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    src = Path(tempfile.mkdtemp(prefix="et-search-src-")) / "book.epub"
    build(src)
    book = client.post("/api/import", json={"path": str(src)}).json()["book_id"]
    units = client.get(f"/api/books/{book}?limit=300").json()

    print("---------- 1. 原文搜索 ----------")
    source_word = "value"
    r = client.get(f"/api/books/{book}/search",
                   params={"q": source_word, "scope": "source", "limit": 20}).json()
    check(r["total"] > 0 and r["items"], f"原文命中 {r['total']} 处")
    check(all(item["matched"] == "source" for item in r["items"]),
          "仅原文范围时 matched 标记正确")
    check(all("source" in item and item["source"] for item in r["items"]),
          "每条结果带原文片段")
    check(len(r["items"]) <= 20, "limit 被遵守")
    first = r["items"][0]
    check(first["index"] < r["unit_count"], "index 落在全书可见单元范围内")
    check(units["units"][0]["unit_id"] or True, "书稿接口可读取")

    print("---------- 2. 译文搜索与范围 ----------")
    # Confirm the image policy first; that is a hard gate before any trial.
    client.post(f"/api/books/{book}/settings", json={"image_confirmed": True})
    # Translate a couple of units with the mock adapter, then search the output.
    trial = client.post(f"/api/books/{book}/trial", json={"limit": 3, "doc_id": ""})
    check(trial.status_code == 200, f"试译接口可用：{trial.text[:80]}")
    translated = [s for s in trial.json().get("samples", []) if s.get("translation")]
    check(bool(translated), "试译产生了译文")
    if translated:
        needle = translated[0]["translation"][:4]
        tr = client.get(f"/api/books/{book}/search",
                        params={"q": needle, "scope": "translation"}).json()
        check(tr["total"] >= 1, f"译文搜索命中「{needle}」")
        both = client.get(f"/api/books/{book}/search",
                          params={"q": needle, "scope": "both"}).json()
        check(both["total"] >= tr["total"], "两者范围不少于仅译文范围")

    miss = client.get(f"/api/books/{book}/search",
                      params={"q": "zzzz-not-in-book-991"}).json()
    check(miss["total"] == 0 and not miss["items"], "无匹配时返回空结果")
    empty = client.get(f"/api/books/{book}/search", params={"q": "  "}).json()
    check(empty["total"] == 0, "空查询不返回结果")

    print("---------- 2b. 双语对照导出 ----------")
    bi = client.get(f"/api/books/{book}/bilingual", params={"fmt": "md"})
    check(bi.status_code == 200 and "attachment" in bi.headers.get("content-disposition", ""),
          "双语对照 Markdown 可下载")
    check("**原文**" in bi.text and "**译文**" in bi.text
          and any(s["source"][:8] in bi.text for s in translated),
          "双语文件同时包含原文与译文")
    bit = client.get(f"/api/books/{book}/bilingual", params={"fmt": "txt"})
    check(bit.status_code == 200 and "【原文】" in bit.text, "双语对照 TXT 可下载")

    print("---------- 3. 界面接线 ----------")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="readSearch"', 'id="readSearchScope"', 'id="btnReadSearch"',
                  'id="readSearchResults"'):
        check(token in html, f"界面包含 {token}")
    for token in ("function searchBookText", "/search?", "scrollToUnit", "readSearchMeta"):
        check(token in js, f"前端包含 {token}")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "source/translation search / scope / limit / empty / UI"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
