"""Verify the live networking path against a local OpenAI-compatible gateway.

No real API key and no internet access are needed: a tiny HTTP server on
127.0.0.1 answers /v1/models and /v1/chat/completions, then the real FastAPI
app is exercised end-to-end (connection save -> model discovery -> connection
test -> trial -> vision image translation -> export). This proves headers,
model names, JSON parsing, vision payloads and error handling are wired up.

Run:  .venv/Scripts/python.exe scripts/verify_live_local.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ["ET_DATA_DIR"] = str(Path(tempfile.mkdtemp(prefix="et-live-")))
os.environ.pop("ET_LLM_MOCK", None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"

from fastapi.testclient import TestClient  # noqa: E402
from app import connections  # noqa: E402
from app.main import app  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402

SEEN: list[dict] = []


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep test output clean
        pass

    def _send(self, payload: dict, code: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.endswith("/models"):
            self._send({"data": [
                {"id": "local/text-1", "name": "Local text model",
                 "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
                {"id": "local/vision-1", "name": "Local vision model",
                 "architecture": {"input_modalities": ["text", "image"]},
                 "pricing": {"prompt": "0.000003", "completion": "0.000006"}},
            ]})
        else:
            self._send({"error": "not found"}, 404)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        SEEN.append({"model": body.get("model"), "auth": self.headers.get("Authorization", ""),
                     "messages": body.get("messages", []),
                     "response_format": "response_format" in body})
        messages = body.get("messages", [])
        system = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
        user_parts = [m.get("content") for m in messages if m.get("role") == "user"]
        user_text = ""
        is_vision = False
        for part in user_parts:
            if isinstance(part, list):
                for p in part:
                    if p.get("type") == "text":
                        user_text += str(p.get("text", ""))
                    if p.get("type") == "image_url" and "base64," in str(p.get("image_url", {}).get("url", "")):
                        is_vision = True
            else:
                user_text += str(part)
        if "预分析" in system:
            content = {"summary": "（本地网关）本章讨论价值形式。", "concepts": ["value-form"]}
        elif is_vision or "插图" in system:
            content = {"has_text": True, "original_text": "Figure 2. Circuit of the value-form",
                       "translation": "图 2. 价值形式的循环", "note": ""}
        elif "Reply with the single word" in user_text:
            content = "ok"
        else:
            m = re.search(r"<SOURCE_MARKED>\s*(.*?)\s*</SOURCE_MARKED>", user_text, re.S)
            source = m.group(1) if m else ""
            content = {"text": re.sub(r"(⟦\d+⟧)", r"\1【本地网关译文】", source), "terms_used": []}
        self._send({"model": body.get("model"), "choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 60}})


def check(failures: list[str], ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        failures.append(label)


def main() -> int:
    failures: list[str] = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/v1"
    client = TestClient(app, base_url="http://127.0.0.1")
    try:
        r = client.post("/api/connection", json={
            "provider": "custom", "base_url": base, "api_key": "sk-local-test",
            "model": "local/text-1", "vision_model": "local/vision-1",
            "mock": False, "timeout": 20,
        })
        check(failures, r.status_code == 200 and r.json()["status"]["mode"] == "live",
              "保存连接后立即切换到联网模式（无需重启）")

        models = client.get("/api/models?refresh=1").json()
        vision = [m for m in models["models"] if m.get("vision")]
        check(failures, models["source"] == "live" and len(models["models"]) == 2 and len(vision) == 1,
              "在线拉取模型列表并识别可识图模型")
        check(failures, models["models"][0]["price_in"] == 0.001,
              "从网关价格换算为 USD/1K tokens")

        t = client.post("/api/connection/test", json={"with_chat": True}).json()
        check(failures, bool(t.get("ok")) and len(t.get("steps", [])) == 2,
              "连通性测试同时验证模型列表与真实模型调用")

        src = ROOT / "data" / "sample" / "sample.epub"
        build(src)
        imp = client.post("/api/import", json={"path": str(src)}).json()
        book = imp["book_id"]
        client.post(f"/api/books/{book}/settings", json={
            "style": "literal", "image_confirmed": True,
            "image_policy": "translate_selected_images", "include_image_appendix": True})
        trial = client.post(f"/api/books/{book}/trial", json={"limit": 2}).json()
        check(failures, all(s["status"] == "ok" for s in trial["samples"]),
              "联网模型完成试译且占位符校验通过")

        imgs = client.get(f"/api/books/{book}/images").json()["images"]
        target = next(x for x in imgs if x["filename"] == "figure2.png")
        client.post(f"/api/books/{book}/images/select", json={"image_ids": [target["image_id"]]})
        client.post(f"/api/books/{book}/images/translate", json={"image_ids": [target["image_id"]]})
        # Background thread: wait for its terminal state.
        import time
        for _ in range(40):
            it = client.get(f"/api/books/{book}/images/task").json()
            if it.get("state") in ("done", "done_with_errors", "failed", "budget_stopped"):
                break
            time.sleep(0.2)
        after = client.get(f"/api/books/{book}/images").json()["images"]
        rec = next(x for x in after if x["image_id"] == target["image_id"])
        check(failures, it.get("state") == "done" and rec["status"] == "translated"
              and "价值形式" in rec["translation"], "视觉模型调用返回图内文字译文")
        check(failures, any(call["model"] == "local/vision-1" for call in SEEN),
              "图片翻译使用了单独指定的视觉模型")
        check(failures, any("base64," in str(p.get("image_url", {}).get("url", ""))
                           for call in SEEN if call["model"] == "local/vision-1"
                           for m in call["messages"] if isinstance(m.get("content"), list)
                           for p in m["content"]), "图片以 base64 视觉消息发送")
        check(failures, all(call["auth"].startswith("Bearer ") for call in SEEN),
              "所有请求都携带本机保存的密钥")

        client.post(f"/api/books/{book}/translate", json={"resume": True})
        for _ in range(60):
            tk = client.get(f"/api/books/{book}/task").json()
            if tk.get("state") in ("done", "done_with_errors", "failed", "budget_stopped"):
                break
            time.sleep(0.2)
        ex = client.post(f"/api/books/{book}/export",
                         json={"filename": "live_smoke.epub", "include_image_appendix": True}).json()
        if not (ex.get("ok") and ex["valid_links"] == ex["note_links"]):
            print("export debug:", json.dumps({k: ex.get(k) for k in
                  ["ok", "units", "translated", "missing_units", "marker_failures",
                   "broken_links", "broken_backlinks", "unparsed_documents", "note_links",
                   "valid_links", "warning"]}, ensure_ascii=False))
            print("task debug:", json.dumps({k: tk.get(k) for k in
                  ["state", "done", "total", "message", "failures"]}, ensure_ascii=False)[:1200])
        check(failures, bool(ex.get("ok")) and ex["valid_links"] == ex["note_links"],
              "联网翻译后导出结构与注释链接仍然完整")
        check(failures, bool(ex["images"]["appendix_written"]), "联网译文写入图片文字附录")
    finally:
        server.shutdown()
        server.server_close()

    print("result:", json.dumps({"ok": not failures, "failures": failures,
                                 "requests_seen": len(SEEN)}, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
