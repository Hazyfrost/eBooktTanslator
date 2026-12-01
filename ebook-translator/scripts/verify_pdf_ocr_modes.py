from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path

os.environ["ET_LLM_MOCK"] = "1"

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fitz
from fastapi.testclient import TestClient

from app.main import app
from app import pdf_vision_ocr


def make_test_pdf(path: Path) -> None:
    doc = fitz.open()
    # Page 1: clean native text layer (>= 160 non-whitespace chars)
    p1 = doc.new_page(width=595, height=842)
    text = (
        "Chapter One: Foundations of Political Economy. "
        "This paragraph has plenty of selectable text so the text-layer bypass "
        "can extract it directly with zero vision tokens required. "
        "Let us add one more sentence to ensure the character threshold is exceeded cleanly."
    )
    p1.insert_text((72, 100), text, fontsize=12)

    # Page 2: image-only page (no selectable text)
    p2 = doc.new_page(width=595, height=842)
    p2.draw_rect(fitz.Rect(100, 120, 480, 300), color=(0, 0, 0), width=2)
    p2.draw_line(fitz.Point(120, 160), fitz.Point(460, 160), color=(0.1, 0.1, 0.1), width=3)
    p2.draw_line(fitz.Point(120, 200), fitz.Point(420, 200), color=(0.1, 0.1, 0.1), width=3)

    # Page 3: completely blank white page
    doc.new_page(width=595, height=842)

    # Page 4: another image-only page
    p4 = doc.new_page(width=595, height=842)
    p4.draw_rect(fitz.Rect(90, 140, 500, 340), color=(0, 0, 0), width=2)
    p4.draw_line(fitz.Point(110, 180), fitz.Point(470, 180), color=(0.1, 0.1, 0.1), width=3)

    doc.save(str(path))
    doc.close()


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        pdf_path = tmp_dir / "sample_scan.pdf"
        make_test_pdf(pdf_path)

        client = TestClient(app)

        # 1. /api/pdf-ocr/status
        st = client.get("/api/pdf-ocr/status")
        assert st.status_code == 200, st.text
        st_data = st.json()
        assert st_data["vision_available"] is True, st_data
        print("[OK] /api/pdf-ocr/status:", {
            "available": st_data["available"],
            "vision_available": st_data["vision_available"],
            "default_mode": st_data["default_mode"],
        })

        # 2. /api/pdf-ocr/estimate
        est = client.post("/api/pdf-ocr/estimate", json={
            "path": str(pdf_path),
            "page_range": "",
            "prefer_text_layer": True,
            "two_up": True,
        })
        assert est.status_code == 200, est.text
        est_data = est.json()
        assert est_data["total_pages"] == 4, est_data
        assert est_data["selected_pages"] == 4, est_data
        assert est_data["text_layer_pages"] == 1, est_data
        assert est_data["vision_pages"] == 3, est_data
        assert est_data["batch_requests"] == 2, est_data
        print("[OK] /api/pdf-ocr/estimate:", est_data)

        # 3. Direct run_vision_ocr + checkpoint resume
        out_epub = tmp_dir / "out.epub"
        job_dir = tmp_dir / "work"
        logs: list[str] = []
        res1 = pdf_vision_ocr.run_vision_ocr(
            pdf_path=pdf_path,
            job_dir=job_dir,
            out_epub=out_epub,
            title="Test Vision Book",
            prefer_text_layer=True,
            two_up=True,
            progress=lambda stage, done, total, msg: logs.append(f"{stage}:{done}/{total}:{msg}"),
        )
        assert out_epub.exists() and out_epub.stat().st_size > 0, res1
        with zipfile.ZipFile(out_epub, "r") as zf:
            names = zf.namelist()
            assert "META-INF/container.xml" in names, names
            assert any(n.endswith(".xhtml") for n in names), names
        ckpt_file = job_dir / "ocr_pages.jsonl"
        assert ckpt_file.exists()
        ckpt_lines = [json.loads(line) for line in ckpt_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(ckpt_lines) == 4, ckpt_lines
        by_page = {row["page"]: row["text"] for row in ckpt_lines}
        assert "Foundations of Political Economy" in by_page[0], by_page[0]
        assert by_page[2] == "", f"expected blank page 2 skipped, got {by_page[2]!r}"
        assert by_page[1].strip(), by_page
        print("[OK] run_vision_ocr pass 1:", res1)

        # Re-run to verify checkpoint resume (all 4 pages loaded from checkpoint)
        logs2: list[str] = []
        res2 = pdf_vision_ocr.run_vision_ocr(
            pdf_path=pdf_path,
            job_dir=job_dir,
            out_epub=out_epub,
            title="Test Vision Book",
            prefer_text_layer=True,
            two_up=True,
            progress=lambda stage, done, total, msg: logs2.append(f"{stage}:{done}/{total}:{msg}"),
        )
        assert res2["vision_requests"] == 0, res2
        assert any("待识图 0 页" in ln for ln in logs2), logs2
        print("[OK] run_vision_ocr checkpoint resume:", res2)

        # 4. End-to-end /api/pdf-ocr/start (mode=vision, auto_import=False to avoid polluting library)
        start_resp = client.post("/api/pdf-ocr/start", json={
            "path": str(pdf_path),
            "title": "API Vision Test",
            "mode": "vision",
            "page_range": "1-4",
            "max_side": 1024,
            "prefer_text_layer": True,
            "two_up": True,
            "auto_import": False,
        })
        assert start_resp.status_code == 200, start_resp.text
        job = start_resp.json()
        job_id = job["job_id"]
        for _ in range(40):
            jr = client.get(f"/api/pdf-ocr/jobs/{job_id}")
            assert jr.status_code == 200
            jdata = jr.json()
            if jdata["state"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.15)
        assert jdata["state"] == "done", jdata
        dl = client.get(f"/api/pdf-ocr/jobs/{job_id}/download")
        assert dl.status_code == 200 and len(dl.content) > 200
        print("[OK] /api/pdf-ocr/start (vision) -> done & downloadable EPUB:", len(dl.content), "bytes")


if __name__ == "__main__":
    main()
