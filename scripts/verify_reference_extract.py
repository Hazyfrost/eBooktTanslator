"""Robust Chinese-edition extraction + Chinese-only template learning."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-extract-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import parallel, references, studio  # noqa: E402
from app.main import app  # noqa: E402

FAILURES: list[str] = []
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    folder = Path(tempfile.mkdtemp(prefix="et-extract-files-"))
    # One huge chapter-level paragraph: the strict filter used to drop it.
    long_text = "经济史研究必须同时处理价格、人口、技术与制度。" * 220
    long_path = folder / "经济史长段落.txt"
    long_path.write_text(long_text, encoding="utf-8")
    paras = parallel.extract_paragraphs(long_path)
    check(bool(paras), f"超长单段不再被整体丢弃（得到 {len(paras)} 段）")
    check(sum(len(x) for x in paras) >= 4000, "长段落被切分并保留正文")
    probe = parallel.probe_reference(long_path)
    check(probe["raw"] >= 1 and probe["relaxed"] >= 1,
          f"提取诊断可用：{probe}")

    # XHTML with an XML encoding declaration used to make lxml raise, which
    # silently reduced an entire Chinese EPUB to zero paragraphs.
    xhtml = folder / "xhtml-declaration.html"
    xhtml.write_text(
        "<?xml version='1.0' encoding='utf-8'?>\n"
        "<html xmlns='http://www.w3.org/1999/xhtml' lang='zh-CN'><body>"
        "<p>经济史研究必须同时处理价格、人口、技术与制度，"
        "并把它们放回具体的历史时期中考察。</p>"
        "<p>第二段用于确认带 XML 声明的 XHTML 也能正常提取中文正文。</p>"
        "</body></html>", encoding="utf-8")
    xparas = parallel.extract_paragraphs(xhtml)
    check(len(xparas) >= 2, f"带 XML 声明的 XHTML 可提取正文（{len(xparas)} 段）")

    print("---------- 只学中译本 ----------")
    via_session = studio.analyze_groups(
        [{"references": [long_path], "originals": []}],
        adapter=None, name="只学中译本")
    check(via_session.get("kind") == "reference" and via_session.get("samples"),
          "只导入中译本时生成风格会话")
    check(bool(via_session.get("method")), "风格会话包含可编辑方法要点")
    refs = client.get("/api/references").json().get("items") or []
    check(any(r.get("name") == "经济史长段落" for r in refs),
          "统一学习自动登记参考译本")
    tpl = client.post(f"/api/template-studio/{via_session['id']}/save",
                      json={"name": "经济史风格模板", "kind": "custom"}).json()
    tid = tpl.get("template_id")
    lib = client.get("/api/templates").json()["templates"]
    saved = next((x for x in lib if x.get("id") == tid), {})
    check(bool(saved.get("reference_ids")), "保存的模板自动带上参考译本（样例）")
    check(bool(saved.get("learned_books")), "保存的模板记录学习用书")

    print("---------- 合并进既有模板 ----------")
    target = client.post("/api/templates", json={
        "name": "既有经济史模板", "kind": "discipline",
        "fields": {"custom_instructions": "原有要求：价格与制度并重。"},
    }).json()
    target_id = target.get("id")
    merged = client.post(f"/api/template-studio/{via_session['id']}/merge",
                         json={"template_id": target_id})
    check(merged.status_code == 200, f"合并接口成功：{merged.text[:120]}")
    target_after = next((x for x in client.get("/api/templates").json()["templates"]
                         if x.get("id") == target_id), {})
    custom = ((target_after.get("fields") or {}).get("custom_instructions") or "")
    check("原有要求" in custom and "学习补充" in custom,
          "既有模板的要求被保留，并追加学习内容")
    check(curr_learned := bool(target_after.get("learned_books")),
          "既有模板记录本次学习用书")
    check(bool(target_after.get("reference_ids")), "既有模板合并参考译本样例")

    print("---------- 长段落原版也可用 ----------")
    # A long English-ish source text is accepted as an original; pairs may be
    # low but extraction must not fail with the old "no body" error.
    orig = folder / "long-source.txt"
    orig.write_text(("Economic history studies prices, population and institutions. " * 180),
                    encoding="utf-8")
    r = client.post("/api/template-studio/analyze-groups",
                    files=[("references", ("经济史长段落.txt", long_text.encode("utf-8"), "text/plain")),
                           ("originals", ("long-source.txt", orig.read_bytes(), "text/plain"))],
                    data={"groups": json.dumps([{"references": [0], "originals": [0]}]),
                          "name": "经济史配对", "use_model": "false"})
    check(r.status_code == 200, f"长段落中译本 + 原版可进入学习：{r.text[:120]}")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "long paragraph / diagnostics / Chinese-only / template refs"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
