"""Delete a local project safely (confirm + path guard)."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-delproj-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import store  # noqa: E402
from app.main import app  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402

FAILURES: list[str] = []
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    src = Path(tempfile.mkdtemp(prefix="et-delproj-src-")) / "book.epub"
    build(src)
    book = client.post("/api/import", json={"path": str(src)}).json()["book_id"]
    path = store.project_dir(book)
    check(path.is_dir(), "项目目录存在")
    before = len(client.get("/api/projects").json())

    wrong = client.request("DELETE", f"/api/projects/{book}")
    check(wrong.status_code == 400, "缺少确认时拒绝删除")
    bad = client.request("DELETE", f"/api/projects/{book}", params={"confirm": "wrong"})
    check(bad.status_code == 400, "确认编号不一致时拒绝删除")
    traversal = client.request("DELETE", "/api/projects/..", params={"confirm": ".."})
    check(traversal.status_code in (400, 404), "路径穿越被拒绝")
    check(path.is_dir(), "拒绝删除后目录仍在")

    ok = client.request("DELETE", f"/api/projects/{book}", params={"confirm": book})
    check(ok.status_code == 200 and ok.json().get("deleted") is True, "确认后删除成功")
    check(not path.exists(), "项目目录已移除")
    after = client.get("/api/projects").json()
    check(len(after) == before - 1 and all(x["book_id"] != book for x in after),
          "项目列表不再包含已删除项目")
    again = client.request("DELETE", f"/api/projects/{book}", params={"confirm": book})
    check(again.status_code == 404, "重复删除返回不存在")

    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    check("btnProjects" in html, "项目列表刷新按钮存在")
    check("function deleteProject" in js and "projdel" in js and '"DELETE"' in js,
          "前端接线删除按钮与 DELETE 请求")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "confirm / path guard / delete / list / ui"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
