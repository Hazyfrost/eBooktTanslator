from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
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
from app import llm, pdf_ocr, pdf_vision_ocr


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

        client = TestClient(app, base_url="http://127.0.0.1")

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

        # 1b. Contract v1 §3.1/§3.2: engine discovery + status extension fields
        for key in ("engine_source", "paddle_available", "paddle_device",
                    "mineru_available", "local_mode_label", "default_mode"):
            assert key in st_data, (key, st_data)
        assert st_data["engine_source"] in ("embedded", "external", "missing"), st_data
        assert isinstance(st_data["paddle_available"], bool), st_data
        assert st_data["paddle_device"] in ("gpu", "cpu", "none"), st_data
        assert isinstance(st_data["mineru_available"], bool), st_data
        assert st_data["local_mode_label"] in (
            "本地 GPU (Paddle + MinerU)", "本地 GPU (Paddle)",
            "本地 CPU (Paddle)", "未安装 Paddle",
        ), st_data
        assert st_data["default_mode"] in ("local_gpu", "vision"), st_data
        if st_data["paddle_available"]:
            assert st_data["default_mode"] == "local_gpu", st_data
        else:
            assert st_data["default_mode"] == "vision", st_data
            assert st_data["paddle_device"] == "none", st_data
            assert st_data["local_mode_label"] == "未安装 Paddle", st_data
        print("[OK] status contract fields:", {
            "engine_source": st_data["engine_source"],
            "paddle_available": st_data["paddle_available"],
            "paddle_device": st_data["paddle_device"],
            "mineru_available": st_data["mineru_available"],
            "local_mode_label": st_data["local_mode_label"],
            "default_mode": st_data["default_mode"],
        })

        # 1c. Embedded engines/pdf2epub discovery (no .venv required)
        embedded = pdf_ocr._embedded_root()
        assert (embedded / "app" / "cli.py").is_file(), embedded
        saved_env = {k: os.environ.get(k) for k in (
            "ET_PDF2EPUB_DIR", "ET_PDF2EPUB_PYTHON", "ET_PDF2EPUB_OCR_PYTHON",
            "IP2E_OCR__PYTHON", "ET_PDF2EPUB_RUNTIME_DIR", "ET_PDF2EPUB_MINERU_CLI",
            "IP2E_PARSER__CLI", "ET_DATA_DIR",
        )}
        try:
            for k in list(saved_env):
                os.environ.pop(k, None)
            assert pdf_ocr.pdf2epub_root() == embedded, pdf_ocr.pdf2epub_root()
            assert pdf_ocr.engine_source() == "embedded", pdf_ocr.engine_source()
            assert pdf_ocr._engine_python(embedded) == Path(sys.executable), pdf_ocr._engine_python(embedded)
            env_clean = pdf_ocr._clean_env(embedded, None)
            assert env_clean["PYTHONPATH"] == str(embedded), env_clean.get("PYTHONPATH")
            print("[OK] embedded engine discovery:", embedded)

            # 1d. No-Paddle fallback -> default_mode == "vision"
            orig_ocr_python = pdf_ocr._ocr_python
            orig_probe = pdf_ocr._probe_paddle
            pdf_ocr._ocr_python = lambda _root: None
            pdf_ocr._probe_paddle = lambda _py: None
            try:
                st_np = pdf_ocr.status()
            finally:
                pdf_ocr._ocr_python = orig_ocr_python
                pdf_ocr._probe_paddle = orig_probe
            assert st_np["paddle_available"] is False, st_np
            assert st_np["paddle_device"] == "none", st_np
            assert st_np["default_mode"] == "vision", st_np
            assert st_np["local_mode_label"] == "未安装 Paddle", st_np
            assert st_np["engine_source"] == "embedded", st_np
            print("[OK] no-Paddle fallback -> vision:", {
                "paddle_available": st_np["paddle_available"],
                "default_mode": st_np["default_mode"],
            })

            # 1e. --no-mineru auto-append when MinerU CLI is absent
            assert pdf_ocr._mineru_cli(embedded) is None, pdf_ocr._mineru_cli(embedded)
            captured: list[list[str]] = []
            orig_run_step = pdf_ocr._run_step
            orig_launch_root = pdf_ocr.pdf2epub_root

            def fake_run_step(job, root, env, args, stage, p_start, p_end):
                captured.append(list(args))
                return "{}"

            pdf_ocr._run_step = fake_run_step
            pdf_ocr.pdf2epub_root = lambda: embedded
            try:
                jid_nm = f"no-mineru-{int(time.time() * 1000)}"
                jdir_nm = pdf_ocr.JOBS_DIR / jid_nm
                jdir_nm.mkdir(parents=True, exist_ok=True)
                job_nm = {
                    "job_id": jid_nm,
                    "title": "No MinerU Test",
                    "mode": "local_gpu",
                    "state": "running",
                    "stage": "准备中",
                    "progress": 2,
                    "message": "运行中",
                    "logs": [],
                    "cancel_requested": False,
                    "started_at": "2026-01-01T00:00:00",
                    "finished_at": "",
                    "pdf_path": str(pdf_path),
                    "project_dir": str(jdir_nm / "project"),
                    "epub_path": str(jdir_nm / "out.epub"),
                    "stats": {},
                    "options": {"mode": "local_gpu", "detect_spread": False, "auto_import": False},
                }
                with pdf_ocr._LOCK:
                    pdf_ocr._ACTIVE_JOBS.add(jid_nm)
                pdf_ocr._save_job(job_nm, preserve_cancel=False)
                pdf_ocr._launch_job(job_nm, import_fn=None)
                for _ in range(80):
                    if pdf_ocr.get_job(jid_nm)["state"] in ("done", "failed", "cancelled"):
                        break
                    time.sleep(0.05)
                jdata_nm = pdf_ocr.get_job(jid_nm)
                assert jdata_nm["state"] == "done", jdata_nm
                parse_calls = [a for a in captured if "parse" in a]
                assert parse_calls, captured
                assert "--no-mineru" in parse_calls[0], parse_calls[0]
                print("[OK] --no-mineru auto-appended when MinerU CLI absent:", parse_calls[0])
            finally:
                pdf_ocr._run_step = orig_run_step
                pdf_ocr.pdf2epub_root = orig_launch_root
                with pdf_ocr._LOCK:
                    pdf_ocr._ACTIVE_JOBS.discard(jid_nm)
                    pdf_ocr._PROCS.pop(jid_nm, None)
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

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
        orig_jobs_dir = pdf_ocr.JOBS_DIR
        pdf_ocr.JOBS_DIR = tmp_dir / "pdf_ocr_jobs"
        pdf_ocr.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        try:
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

            # Attempting to resume a completed job should return 400
            bad_resume = client.post(f"/api/pdf-ocr/jobs/{job_id}/resume")
            assert bad_resume.status_code == 400, bad_resume.text

            # 5. Test A: interrupted detection when disk has state="running" without active executor
            for mode in ("vision", "local_gpu"):
                jid_int = f"interrupted-{mode}-{int(time.time() * 1000)}"
                jdir_int = pdf_ocr.JOBS_DIR / jid_int
                jdir_int.mkdir(parents=True, exist_ok=True)
                fake_int = {
                    "job_id": jid_int,
                    "title": f"Interrupted {mode}",
                    "mode": mode,
                    "state": "running",
                    "stage": "视觉模型识图" if mode == "vision" else "MinerU 版面 + PP-OCRv6 识别",
                    "progress": 42,
                    "message": "模拟服务重启中断",
                    "logs": [],
                    "cancel_requested": False,
                    "started_at": "2026-01-01T00:00:00",
                    "finished_at": "",
                    "pdf_path": str(pdf_path),
                    "project_dir": str(jdir_int / "project"),
                    "epub_path": str(jdir_int / "out.epub"),
                    "stats": {},
                    "options": {"mode": mode},
                }
                (jdir_int / "job.json").write_text(json.dumps(fake_int, ensure_ascii=False), encoding="utf-8")
                with pdf_ocr._LOCK:
                    pdf_ocr._JOBS.pop(jid_int, None)
                    pdf_ocr._ACTIVE_JOBS.discard(jid_int)
                r_int = client.get(f"/api/pdf-ocr/jobs/{jid_int}")
                assert r_int.status_code == 200, r_int.text
                d_int = r_int.json()
                assert d_int["state"] == "interrupted", (mode, d_int)
                print(f"[OK] interrupted detection ({mode}):", d_int["state"])

            # 6. Test B: vision cancel mid-flight + /api/pdf-ocr/jobs/{job_id}/resume from ocr_pages.jsonl
            orig_complete_vision = llm.MockAdapter.complete_vision
            call_state = {"count": 0}
            second_entered = threading.Event()

            def controlled_complete_vision(self, system, user, image, mime, purpose="image"):
                call_state["count"] += 1
                if call_state["count"] == 1:
                    return orig_complete_vision(self, system, user, image, mime, purpose)
                second_entered.set()
                for _ in range(200):
                    cb = getattr(self, "cancel", None)
                    if callable(cb) and cb():
                        raise llm.LLMCancelled("cancelled by test")
                    time.sleep(0.05)
                raise llm.LLMCancelled("timeout waiting cancel")

            llm.MockAdapter.complete_vision = controlled_complete_vision
            try:
                start_b = client.post("/api/pdf-ocr/start", json={
                    "path": str(pdf_path),
                    "title": "Cancel Resume Test",
                    "mode": "vision",
                    "page_range": "1-4",
                    "max_side": 1024,
                    "prefer_text_layer": True,
                    "two_up": False,
                    "concurrency": 1,
                    "auto_import": False,
                })
                assert start_b.status_code == 200, start_b.text
                jid_b = start_b.json()["job_id"]
                ckpt_b = pdf_ocr.JOBS_DIR / jid_b / "ocr_pages.jsonl"

                assert second_entered.wait(timeout=15), "2nd vision call never started"
                # Ensure page 1 (first vision page) checkpoint is flushed before cancelling
                deadline = time.time() + 10
                while time.time() < deadline:
                    if ckpt_b.is_file():
                        pages_now = {
                            json.loads(ln)["page"]
                            for ln in ckpt_b.read_text(encoding="utf-8").splitlines()
                            if ln.strip()
                        }
                        if {0, 1, 2}.issubset(pages_now):
                            break
                    time.sleep(0.05)

                cancel_resp = client.post(f"/api/pdf-ocr/jobs/{jid_b}/cancel")
                assert cancel_resp.status_code == 200, cancel_resp.text
                assert cancel_resp.json()["ok"] is True

                jdata_b = {}
                for _ in range(120):
                    jr = client.get(f"/api/pdf-ocr/jobs/{jid_b}")
                    assert jr.status_code == 200
                    jdata_b = jr.json()
                    if jdata_b["state"] in ("cancelled", "failed", "done"):
                        break
                    time.sleep(0.1)
                assert jdata_b["state"] == "cancelled", jdata_b

                pages_after_cancel = {
                    json.loads(ln)["page"]
                    for ln in ckpt_b.read_text(encoding="utf-8").splitlines()
                    if ln.strip()
                }
                assert {0, 1, 2}.issubset(pages_after_cancel), pages_after_cancel
                assert 3 not in pages_after_cancel, pages_after_cancel
                print("[OK] /cancel stopped mid-flight with partial checkpoint:", sorted(pages_after_cancel))

                # Restore normal MockAdapter and resume same job_id
                llm.MockAdapter.complete_vision = orig_complete_vision
                resume_resp = client.post(f"/api/pdf-ocr/jobs/{jid_b}/resume")
                assert resume_resp.status_code == 200, resume_resp.text
                resumed = resume_resp.json()
                assert resumed["job_id"] == jid_b, resumed
                assert resumed["state"] == "running", resumed
                assert resumed["cancel_requested"] is False, resumed

                jdata_b2 = {}
                for _ in range(120):
                    jr = client.get(f"/api/pdf-ocr/jobs/{jid_b}")
                    assert jr.status_code == 200
                    jdata_b2 = jr.json()
                    if jdata_b2["state"] in ("done", "failed", "cancelled"):
                        break
                    time.sleep(0.1)
                assert jdata_b2["state"] == "done", jdata_b2
                vstats = (jdata_b2.get("stats") or {}).get("vision") or {}
                assert vstats.get("vision_requests") == 1, jdata_b2.get("stats")
                dl_b = client.get(f"/api/pdf-ocr/jobs/{jid_b}/download")
                assert dl_b.status_code == 200 and len(dl_b.content) > 200
                print("[OK] /resume completed from ocr_pages.jsonl checkpoint:", {
                    "job_id": jid_b,
                    "vision_requests": vstats.get("vision_requests"),
                    "epub_bytes": len(dl_b.content),
                })
            finally:
                llm.MockAdapter.complete_vision = orig_complete_vision

            # 7. Test C: local_gpu _run_step subprocess cancellation path
            fake_root = tmp_dir / "fake_pdf2epub"
            fake_root.mkdir(parents=True, exist_ok=True)
            (fake_root / "fake_cli.py").write_text(
                "import time\nprint('[1/10] running', flush=True)\ntime.sleep(30)\n",
                encoding="utf-8",
            )
            jid_c = f"localgpu-cancel-{int(time.time() * 1000)}"
            jdir_c = pdf_ocr.JOBS_DIR / jid_c
            jdir_c.mkdir(parents=True, exist_ok=True)
            job_c = {
                "job_id": jid_c,
                "title": "Local GPU Cancel Test",
                "mode": "local_gpu",
                "state": "running",
                "stage": "准备中",
                "progress": 5,
                "message": "运行中",
                "logs": [],
                "cancel_requested": False,
                "started_at": "2026-01-01T00:00:00",
                "finished_at": "",
                "pdf_path": str(pdf_path),
                "project_dir": str(jdir_c / "project"),
                "epub_path": str(jdir_c / "out.epub"),
                "stats": {},
            }
            orig_venv_python = pdf_ocr._venv_python
            pdf_ocr._venv_python = lambda _r: Path(sys.executable)
            step_exc: list[str] = []

            def run_fake_local() -> None:
                try:
                    pdf_ocr._run_step(job_c, fake_root, os.environ.copy(), ["fake_cli"], "模拟本地识别", 10, 80)
                except Exception as exc:
                    step_exc.append(str(exc))
                    if str(exc) == "CANCELLED":
                        job_c["state"] = "cancelled"
                        pdf_ocr._save_job(job_c)
                finally:
                    with pdf_ocr._LOCK:
                        pdf_ocr._ACTIVE_JOBS.discard(jid_c)

            try:
                with pdf_ocr._LOCK:
                    pdf_ocr._ACTIVE_JOBS.add(jid_c)
                pdf_ocr._save_job(job_c, preserve_cancel=False)
                t_c = threading.Thread(target=run_fake_local, daemon=True)
                t_c.start()

                deadline = time.time() + 10
                while time.time() < deadline:
                    with pdf_ocr._LOCK:
                        if jid_c in pdf_ocr._PROCS:
                            break
                    time.sleep(0.05)
                assert jid_c in pdf_ocr._PROCS, "fake local_gpu subprocess did not start"

                c_res = pdf_ocr.cancel_job(jid_c)
                assert c_res["cancel_requested"] is True, c_res
                t_c.join(timeout=10)
                assert not t_c.is_alive(), "fake local_gpu thread did not exit after cancel"
                assert step_exc == ["CANCELLED"], step_exc
                assert pdf_ocr.get_job(jid_c)["state"] == "cancelled"
                print("[OK] local_gpu subprocess cancel_job verified:", c_res)
            finally:
                pdf_ocr._venv_python = orig_venv_python
                with pdf_ocr._LOCK:
                    pdf_ocr._ACTIVE_JOBS.discard(jid_c)
                    proc_left = pdf_ocr._PROCS.pop(jid_c, None)
                if proc_left is not None and proc_left.poll() is None:
                    proc_left.kill()
        finally:
            pdf_ocr.JOBS_DIR = orig_jobs_dir


if __name__ == "__main__":
    main()
