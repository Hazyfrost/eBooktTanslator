"""Terminology CSV interchange (export/import)."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-termcsv-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import termbook  # noqa: E402
from app.main import app  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402

FAILURES: list[str] = []
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    src = Path(tempfile.mkdtemp(prefix="et-termcsv-src-")) / "book.epub"
    build(src)
    book = client.post("/api/import", json={"path": str(src)}).json()["book_id"]
    termbook.save(book, {"version": 1, "items": [
        {"id": "tb-1", "source": "value", "target": "价值", "note": "", "status": "confirmed"},
        {"id": "tb-2", "source": "capital", "target": "资本", "note": "", "status": "auto"},
    ]})

    print("---------- 1. 导出 ----------")
    r = client.get(f"/api/books/{book}/termbook/export")
    check(r.status_code == 200 and "attachment" in r.headers.get("content-disposition", ""),
          "导出 CSV 响应可下载")
    text = r.content.decode("utf-8-sig")
    check("source,target,note,status" in text and "value,价值" in text,
          "CSV 含表头和已有术语")

    print("---------- 2. 导入与合并 ----------")
    csv_text = "source,target,note,status\nvalue,价值（改）,备注,confirmed\nnew term,新术语,,confirmed\n,空行,,\n"
    imp = client.post(f"/api/books/{book}/termbook/import", json={"text": csv_text}).json()
    check(imp.get("updated") == 1 and imp.get("created") == 1 and imp.get("skipped") == 1,
          f"导入统计：{imp}")
    items = {x["source"]: x for x in termbook.load(book)["items"]}
    check(items["value"]["target"] == "价值（改）" and items["value"]["status"] == "confirmed",
          "已有术语被更新且标记人工决定")
    check(items["new term"]["target"] == "新术语", "新术语被追加")

    print("---------- 3. 界面 ----------")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="btnTermCsvExport"', 'id="btnTermCsvImport"', 'id="termCsvFile"'):
        check(token in html, f"界面包含 {token}")
    check("/termbook/export" in js and "/termbook/import" in js, "前端接线导入导出")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "csv export / merge import / ui"}, ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
