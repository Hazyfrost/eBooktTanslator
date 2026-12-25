"""Many-to-many editions: many Chinese volumes <> many originals."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-multi-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402

FAILURES: list[str] = []
client = TestClient(app, base_url="http://127.0.0.1")
ZH1 = ("第一章\n\n商品首先是一个外界的对象，一个靠自己的属性来满足人的某种需要的物。\n\n"
       "第二章\n\n交换价值首先表现为一种使用价值同另一种使用价值相交换的量的关系。").encode("utf-8")
ZH2 = ("第三章\n\n资本是能够带来剩余价值的价值。\n\n"
       "第四章\n\n社会关系与抽象劳动在商品生产中出现。").encode("utf-8")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    src = Path(tempfile.mkdtemp(prefix="et-multi-src-")) / "original.epub"
    build(src)
    orig = src.read_bytes()

    print("---------- 1. 多本中译本 ↔ 多本原版 ----------")
    files = [
        ("references", ("zh1.txt", ZH1, "text/plain")),
        ("references", ("zh2.txt", ZH2, "text/plain")),
        ("originals", ("orig1.epub", orig, "application/epub+zip")),
        ("originals", ("orig2.epub", orig, "application/epub+zip")),
    ]
    groups = [{"name": "年代四部曲", "references": [0, 1], "originals": [0, 1]}]
    r = client.post("/api/template-studio/analyze-groups", files=files,
                    data={"groups": json.dumps(groups), "name": "合集模板",
                          "use_model": "true"})
    check(r.status_code == 200, f"合集分析接口成功：{r.text[:160]}")
    session = (r.json() or {}).get("session") or {}
    check((session.get("stats") or {}).get("books") == 1, "一组多对多只生成一条学习记录")
    books = session.get("books") or []
    check(bool(books) and len(books[0].get("source_books") or []) == 4,
          f"记录两本中译本与两本原版（{len((books[0] if books else {}).get('source_books') or [])}）")
    check(session.get("groups") and session["groups"][0]["name"] == "年代四部曲",
          "分组信息被保留")

    print("---------- 2. 中译本合集 ↔ 多本原版 ----------")
    files2 = [
        ("references", ("omnibus.txt", ZH1 + b"\n\n" + ZH2, "text/plain")),
        ("originals", ("vol1.epub", orig, "application/epub+zip")),
        ("originals", ("vol2.epub", orig, "application/epub+zip")),
        ("originals", ("vol3.epub", orig, "application/epub+zip")),
    ]
    groups2 = [{"name": "中文合集对英文四卷", "references": [0], "originals": [0, 1, 2]}]
    r2 = client.post("/api/template-studio/analyze-groups", files=files2,
                     data={"groups": json.dumps(groups2), "name": "合集模板2",
                           "use_model": "true"})
    check(r2.status_code == 200, f"一本中译本对多本原版成功：{r2.text[:120]}")
    s2 = (r2.json() or {}).get("session") or {}
    b2 = (s2.get("books") or [{}])[0]
    check(len(b2.get("source_books") or []) == 4, "记录一本中译本与三本原版")

    print("---------- 2b. 无原版文件时借用项目 ----------")
    book = client.post("/api/import", json={"path": str(src)}).json()["book_id"]
    r3 = client.post("/api/template-studio/analyze-groups",
                     files=[("references", ("zh-only.txt", ZH1, "text/plain"))],
                     data={"groups": json.dumps([{"references": [0], "originals": []}]),
                           "name": "借用项目", "book_id": book, "use_model": "false"})
    check(r3.status_code == 200, f"无原版文件但选择项目时可用：{r3.text[:120]}")
    s3 = (r3.json() or {}).get("session") or {}
    check(len(((s3.get("books") or [{}])[0].get("source_books") or [])) == 1,
          "借用项目时只记录中译本")

    print("---------- 3. 保存模板与学习书目 ----------")
    sid = session.get("id", "")
    saved = client.post(f"/api/template-studio/{sid}/save",
                        json={"name": "多对多模板", "kind": "custom", "parent": ""}).json()
    tid = saved.get("template_id", "")
    lib = client.get("/api/templates").json().get("templates") or []
    row = next((x for x in lib if x.get("id") == tid), {})
    learned = row.get("learned_books") or []
    check(len(learned) == 4, f"模板记录全部学习用书（{len(learned)}）")
    check(any(x.get("name") == "zh1" for x in learned), "记录第一本中译本")
    check(any(x.get("name") == "zh2" for x in learned), "记录第二本中译本")

    print("---------- 4. 参数保护与界面 ----------")
    bad = client.post("/api/template-studio/analyze-groups",
                      files=[("references", ("zh.txt", ZH1, "text/plain")),
                             ("originals", ("en.epub", orig, "application/epub+zip"))],
                      data={"groups": json.dumps([{"references": [9], "originals": [0]}]),
                            "name": "bad", "use_model": "false"})
    check(bad.status_code == 400, "引用不存在的文件被拒绝")
    empty = client.post("/api/template-studio/analyze-groups",
                        files=[("references", ("zh.txt", ZH1, "text/plain"))],
                        data={"groups": json.dumps([]), "name": "只学中译本", "use_model": "false"})
    check(empty.status_code == 200, f"只导入中译本时按风格学习：{empty.text[:100]}")
    ref_session = (empty.json() or {}).get("session") or {}
    check(ref_session.get("kind") == "reference" and ref_session.get("samples"),
          "只学中译本的会话带中文风格样例")

    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="learnRefs"', 'id="learnOrigs"', 'id="queueList"',
                  'id="btnLearnAnalyze"', 'id="btnQueueStart"'):
        check(token in html, f"界面包含 {token}")
    check("function addLearnJob" in js and "/api/template-studio/queue" in js
          and "function startLearnQueue" in js, "前端接线统一学习、待办与开始")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "many-to-many / omnibus / template books / guards / ui"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
