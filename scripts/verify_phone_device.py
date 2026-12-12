from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import httpx

ADB = r"C:\Users\Chirnelle\AndroidPort\sdk\platform-tools\adb.exe"
SERIAL = "R5CW141ZANR"
EPUB = Path(r"c:\Users\Chirnelle\Downloads\Communist Manifesto (Marx, Engels) (z-library.sk, 1lib.sk, z-lib.sk).epub")
BASE = "http://127.0.0.1:18766"
SCREENSHOT = Path(r"C:\Users\Chirnelle\.gemini\antigravity\brain\a580d667-056c-48ae-871b-0519ed5f7383\phone_communist_manifesto.png")


def adb(*args: str) -> str:
    proc = subprocess.run([ADB, "-s", SERIAL, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return (proc.stdout or "").strip()


def load_deepseek_key() -> str:
    env_file = Path.home() / ".deepseek_env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DEEPSEEK_API_KEY="):
                return line.split("=", 1)[1].strip()
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def get_pids() -> dict[str, int]:
    out = adb("shell", "ps -A | grep com.ebooktranslator.offline")
    pids: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 9:
            name = parts[-1]
            try:
                pids[name] = int(parts[1])
            except ValueError:
                pass
    return pids


def main() -> None:
    adb("shell", "am", "force-stop", "com.ebooktranslator.offline")
    time.sleep(0.5)
    adb("shell", "am", "start", "-n", "com.ebooktranslator.offline/.MainActivity")
    adb("forward", "tcp:18766", "tcp:18765")

    client = httpx.Client(base_url=BASE, timeout=30.0)
    ready = False
    t0 = time.perf_counter()
    for _ in range(90):
        try:
            r = client.get("/api/projects")
            if r.status_code == 200:
                ready = True
                break
        except Exception:
            pass
        time.sleep(0.5)
    assert ready, "Phone engine did not become ready within 45s"
    print(f"[OK] Phone engine ready in {time.perf_counter() - t0:.2f}s")

    pids = get_pids()
    print("[OK] Processes:", pids)

    ocr_st = client.get("/api/pdf-ocr/status").json()
    print("[OK] /api/pdf-ocr/status:", {
        "available": ocr_st.get("available"),
        "vision_available": ocr_st.get("vision_available"),
        "default_mode": ocr_st.get("default_mode"),
    })

    key = load_deepseek_key()
    if key:
        conn = client.post("/api/connection", json={
            "provider": "deepseek",
            "model": "deepseek-chat",
            "api_key": key,
            "base_url": "https://api.deepseek.com/v1",
            "mock": False,
            "timeout": 45,
        })
        assert conn.status_code == 200, conn.text
        print("[OK] DeepSeek connection configured on phone")
    else:
        print("[WARN] No DEEPSEEK_API_KEY found; running in mock mode")

    t_up = time.perf_counter()
    with EPUB.open("rb") as f:
        up = client.post("/api/upload", files={"file": (EPUB.name, f, "application/epub+zip")})
    assert up.status_code == 200, up.text
    up_path = up.json()["path"]

    imp = client.post("/api/import", json={"path": up_path})
    assert imp.status_code == 200, imp.text
    book_id = imp.json()["book_id"]
    print(f"[OK] Imported '{EPUB.name}' -> book_id={book_id} in {time.perf_counter() - t_up:.2f}s")

    t_meta = time.perf_counter()
    meta = client.get(f"/api/books/{book_id}?limit=0").json()
    print(f"[OK] Metadata (?limit=0) in {(time.perf_counter() - t_meta)*1000:.1f}ms: "
          f"total_units={meta.get('total_units')}, chapters={len(meta.get('chapters') or [])}")

    cfg = client.get(f"/api/books/{book_id}/settings").json()["settings"]
    print("[OK] Mobile defaults:", {
        "concurrency": cfg.get("concurrency"),
        "checkpoint_units": cfg.get("checkpoint_units"),
        "context_mode": cfg.get("context_mode"),
        "names_web_fallback": cfg.get("names_web_fallback"),
    })
    cfg["image_confirmed"] = True
    client.post(f"/api/books/{book_id}/settings", json=cfg).raise_for_status()

    # Run a quick trial translation (first 3 units)
    t_tr = time.perf_counter()
    tr = client.post(f"/api/books/{book_id}/trial", json={"limit": 3, "doc_id": ""}, timeout=90.0)
    assert tr.status_code == 200, tr.text
    tr_data = tr.json()
    elapsed = time.perf_counter() - t_tr
    samples = tr_data.get("samples") or []
    print(f"[OK] Trial translation finished in {elapsed:.2f}s: {len(samples)} sample(s)")
    for s in samples:
        src = (s.get("source") or "").replace("\n", " ")[:60]
        dst = (s.get("target") or "").replace("\n", " ")[:60]
        print(f"  - [{s.get('status')}] {src!r} -> {dst!r}")

    # Capture phone screenshot
    raw_png = subprocess.run([ADB, "-s", SERIAL, "exec-out", "screencap", "-p"], capture_output=True).stdout
    if raw_png:
        SCREENSHOT.write_bytes(raw_png)
        print(f"[OK] Screenshot saved -> {SCREENSHOT} ({len(raw_png)} bytes)")


if __name__ == "__main__":
    main()
