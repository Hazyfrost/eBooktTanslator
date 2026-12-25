"""Running cancellation, queue cancel, and merge preview."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-cancel-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import formats, parallel, studio, templates  # noqa: E402
from app.main import app  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402

FAILURES: list[str] = []
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    folder = Path(tempfile.mkdtemp(prefix="et-cancel-files-"))
    src = folder / "source.epub"
    build(src)
    ms, _ = formats.parse(src)
    try:
        parallel.align(ms, ["这是一段中文参考译文，用于验证取消。"], cancel=lambda: True)
        check(False, "取消回调应立即中止对齐")
    except parallel.CancelledError:
        check(True, "取消回调应立即中止对齐")

    zh = folder / "zh.txt"
    zh.write_text("第一章 需求\n\n人口、价格与制度之间的关系是经济史研究中最核心也最复杂的问题，"
                  "必须放在具体的历史时期中考察，不能只用单一变量解释。\n\n"
                  "第二章 供给\n\n技术变化会通过价格与工资影响人口结构，而制度惯性又会使这种影响"
                  "呈现出明显的地区差异，因此需要同时考察长时段结构与短期事件。", encoding="utf-8")
    files = [("references", ("zh.txt", zh.read_bytes(), "text/plain")),
             ("originals", ("orig.epub", src.read_bytes(), "application/epub+zip"))]
    draft = client.post("/api/template-studio/queue", files=files,
                        data={"groups": json.dumps([{"references": [0], "originals": [0]}]),
                              "name": "取消草稿", "use_model": "false", "autostart": "false"})
    job = (draft.json() or {}).get("job") or {}
    check(job.get("status") == "draft", "草稿待办已创建")
    cancelled = client.delete(f"/api/template-studio/queue/{job.get('id')}")
    check(cancelled.status_code == 200 and cancelled.json()["job"]["status"] == "cancelled",
          "待办可以取消")

    session = studio.analyze_groups(
        [{"references": [zh], "originals": None}], adapter=None, name="合并预览会话")
    target = templates.save_template({
        "name": "既有模板", "kind": "custom",
        "fields": {"custom_instructions": "原有要求：保留因果链。"}})
    preview = studio.merge_preview(session["id"], target["id"])
    check(preview["template_name"] == "既有模板", "预览识别目标模板")
    check(preview["counts"]["methods"] >= 1, f"预览显示新增方法：{preview['counts']}")
    check(preview["counts"]["books"] >= 1, "预览显示学习书目")
    merged = studio.merge_into_template(session["id"], target["id"])
    after = next(x for x in templates.public()["templates"] if x["id"] == target["id"])
    custom = (after.get("fields") or {}).get("custom_instructions") or ""
    check("原有要求" in custom and "§LEARNED_FROM" in custom, "确认合并保留原要求并追加符号块")

    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="mergePreview"', 'id="queueList"', 'id="btnQueueStart"'):
        check(token in html, f"界面包含 {token}")
    for token in ("function showMergePreview", "merge-preview", "qmerge",
                  "取消当前学习"):
        check(token in js, f"前端包含 {token}")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "cancel / queue cancel / preview / merge / ui"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
