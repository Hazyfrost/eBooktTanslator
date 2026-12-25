"""Global translation memory: exact repeated paragraphs + prompt hint."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-memory-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import context, memory, rules, store  # noqa: E402
from app.main import app  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402

FAILURES: list[str] = []
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    src = Path(tempfile.mkdtemp(prefix="et-memory-src-")) / "book.epub"
    build(src)
    book = client.post("/api/import", json={"path": str(src)}).json()["book_id"]
    client.post(f"/api/books/{book}/settings", json={"image_confirmed": True})
    trial = client.post(f"/api/books/{book}/trial",
                        json={"limit": 3, "doc_id": ""}).json()
    samples = [s for s in trial.get("samples", []) if s.get("translation")]
    check(bool(samples), "先产生几条译文作为记忆来源")
    if not samples:
        print("result:", json.dumps({"ok": False, "failures": FAILURES}))
        return 1

    print("---------- 1. 建立索引 ----------")
    stats = memory.refresh(force=True)
    check(len(stats.get("entries") or {}) > 0, f"索引条目 {len(stats['entries'])}")
    sample = samples[0]
    rows = memory.lookup(sample["source"])
    check(bool(rows) and rows[0]["target"] == sample["translation"],
          "相同原文命中旧译")
    check(rows[0]["book_id"] == book and rows[0]["unit_id"] == sample["unit_id"],
          "记忆条目带来源书与单元编号")

    print("---------- 2. 注入提示词 ----------")
    settings = store.load_settings(book)
    ms = store.load_manuscript(book)
    unit = ms.unit(sample["unit_id"])
    bundle = context.context_bundle(ms, unit, [], settings, mode="steady", outline_data={})
    check("memory_hint" in bundle and sample["translation"][:6] in bundle["memory_hint"],
          "上下文包携带翻译记忆")
    prompt = rules.user_prompt(unit, bundle, settings)
    check("翻译记忆" in prompt and "不是本书定稿" in prompt,
          "提示词把记忆标注为参考而非定稿")

    print("---------- 3. 接口与界面 ----------")
    api_stats = client.get("/api/memory").json()
    check(api_stats["entries"] >= 1, "记忆统计接口可用")
    rebuilt = client.post("/api/memory/rebuild").json()
    check(rebuilt.get("rebuilt") is True and rebuilt["entries"] >= 1, "重建接口可用")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    check('id="memoryStats"' in html and 'id="btnMemoryRebuild"' in html,
          "术语页显示翻译记忆统计与重建按钮")
    check("function loadMemoryStats" in js and "function rebuildMemory" in js,
          "前端接线读取与重建翻译记忆")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "index / exact lookup / prompt hint / api / ui"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
