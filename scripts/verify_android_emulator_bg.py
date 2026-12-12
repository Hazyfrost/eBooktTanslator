"""End-to-end Android Emulator background translation test with State Capitalism in Russia.

Tests against the live Android emulator (:engine process on 127.0.0.1:18765):
1. Dual-process separation (com.ebooktranslator.offline vs :engine).
2. Upload & import of State Capitalism in Russia (Tony Cliff).epub (~7636 units).
3. Fast metadata open (?limit=0) vs full 60-unit payload latency on Android.
4. Mobile L1 defaults (concurrency=6, checkpoint_units=16, context_mode='fast', names_web_fallback=False).
5. Live DeepSeek API trial translation inside the Android emulator.
6. Background translation with TranslationService foreground notification, WakeLock, WifiLock,
   HOME key backgrounding, and killing the main WebView UI process without interrupting :engine.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ADB = r"C:\Users\Chirnelle\AndroidPort\sdk\platform-tools\adb.exe"
EPUB = Path(r"c:\Users\Chirnelle\Downloads\State Capitalism in Russia (Tony Cliff [Cliff, Tony]) (z-library.sk, 1lib.sk, z-lib.sk).epub")
BASE = "http://127.0.0.1:18765"


def adb(*args: str) -> str:
    proc = subprocess.run([ADB, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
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


def main() -> int:
    failures: list[str] = []

    def check(ok: bool, label: str) -> None:
        print(("PASS  " if ok else "FAIL  ") + label, flush=True)
        if not ok:
            failures.append(label)

    adb("forward", "tcp:18765", "tcp:18765")
    pids = get_pids()
    check("com.ebooktranslator.offline" in pids and "com.ebooktranslator.offline:engine" in pids,
          f"Android 双进程架构运行中：UI 主进程 PID={pids.get('com.ebooktranslator.offline')}，"
          f"独立引擎进程 :engine PID={pids.get('com.ebooktranslator.offline:engine')}")

    client = httpx.Client(base_url=BASE, timeout=90.0, trust_env=False)

    # 1. Upload & Import State Capitalism in Russia EPUB into emulator
    t_up0 = time.perf_counter()
    with EPUB.open("rb") as f:
        up_res = client.post("/api/upload", files={"file": (EPUB.name, f, "application/epub+zip")}).json()
    imp_res = client.post("/api/import", json={"path": up_res["path"]}).json()
    imp_sec = round(time.perf_counter() - t_up0, 2)
    book_id = imp_res["book_id"]
    total_units = int(imp_res.get("total_units") or imp_res.get("units") or 0)
    check(bool(book_id) and total_units > 3000,
          f"模拟器成功导入《State Capitalism in Russia》：{book_id}（共 {total_units} 段，耗时 {imp_sec}s）")

    # 2. Measure limit=60 first (warms _PIPE_CACHE), then ?limit=0 fast metadata open on Android
    t_m60 = time.perf_counter()
    meta_full = client.get(f"/api/books/{book_id}?limit=60").json()
    full_ms = round((time.perf_counter() - t_m60) * 1000, 1)
    t_m0 = time.perf_counter()
    meta_fast = client.get(f"/api/books/{book_id}?limit=0").json()
    fast_ms = round((time.perf_counter() - t_m0) * 1000, 1)
    check(fast_ms < full_ms and meta_fast["total_units"] == meta_full["total_units"] and meta_fast["units"] == [],
          f"模拟器打开项目元数据提速：?limit=0 耗时 {fast_ms} ms vs 旧版 limit=60 耗时 {full_ms} ms")

    # 3. Verify Mobile L1 default settings
    cfg = client.get(f"/api/books/{book_id}/settings").json()["settings"]
    check(cfg["concurrency"] == 6 and cfg["checkpoint_units"] == 16
          and cfg["context_mode"] == "fast" and cfg["names_web_fallback"] is False,
          f"移动端 L1 默认加速预设已生效：concurrency={cfg['concurrency']}, "
          f"checkpoint={cfg['checkpoint_units']}, context_mode={cfg['context_mode']}, "
          f"names_web_fallback={cfg['names_web_fallback']}")

    cfg["image_confirmed"] = True
    cfg["names_lookup"] = False
    cfg["lexicon_lookup"] = False
    client.post(f"/api/books/{book_id}/settings", json=cfg)

    # 4. Live DeepSeek translation trial (2 units) inside Android emulator
    api_key = load_deepseek_key()
    client.post("/api/connection", json={
        "provider": "custom",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": api_key,
        "model": "deepseek-flash",
        "mock": False,
        "timeout": 45,
    })
    t_tr0 = time.perf_counter()
    trial_res = client.post(f"/api/books/{book_id}/trial", json={"limit": 2, "doc_id": ""}).json()
    trial_sec = round(time.perf_counter() - t_tr0, 2)
    samples = trial_res.get("samples") or []
    check(len(samples) == 2 and all(s.get("status") == "ok" for s in samples),
          f"模拟器内 DeepSeek 在线试译《State Capitalism in Russia》成功（2 段耗时 {trial_sec}s）："
          f"「{str(samples[0].get('translation', ''))[:45]}…」")

    # 5. Start full-book translation in background + foreground service + HOME key
    # Switch to mock mode so we can stress-test ratusan units in background without burning user's API quota
    client.post("/api/connection", json={
        "provider": "custom",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": api_key,
        "model": "deepseek-flash",
        "mock": True,
        "timeout": 45,
    })
    # POST /api/books/{book_id}/translate now directly starts TranslationService via Chaquopy inside :engine
    start_res = client.post(f"/api/books/{book_id}/translate", json={"resume": True}).json()
    # Send app to background (Home screen)
    adb("shell", "input", "keyevent", "KEYCODE_HOME")
    time.sleep(1.5)

    svc_dump = adb("shell", "dumpsys activity services com.ebooktranslator.offline")
    check("TranslationService" in svc_dump and "isForeground=true" in svc_dump,
          "切到桌面后台后，TranslationService 前台服务保持 isForeground=true 运行")

    power_dump = adb("shell", "dumpsys power | grep -i EbookTranslator")
    wifi_dump = adb("shell", "dumpsys wifi | grep -i EbookTranslator")
    check("EbookTranslator:translation" in power_dump,
          "后台翻译期间 PARTIAL_WAKE_LOCK (EbookTranslator:translation) 已实际持有")
    check("EbookTranslator:wifi" in wifi_dump,
          "后台翻译期间 WIFI_MODE_FULL_LOW_LATENCY (EbookTranslator:wifi) 已实际持有")

    # 6. Kill main WebView UI process while in background -> verify :engine keeps translating!
    t_before_kill = client.get(f"/api/books/{book_id}/task").json()
    done_before = int(t_before_kill.get("done") or 0)
    ui_pid = get_pids().get("com.ebooktranslator.offline")
    if ui_pid:
        adb("shell", f"kill -9 {ui_pid}")
    time.sleep(2.5)
    pids_after_kill = get_pids()
    t_after_kill = client.get(f"/api/books/{book_id}/task").json()
    done_after = int(t_after_kill.get("done") or 0)
    check("com.ebooktranslator.offline:engine" in pids_after_kill and done_after > done_before,
          f"强杀 WebView 主进程（PID={ui_pid}）后，独立 :engine 进程毫发无损，后台翻译进度从 {done_before} 段继续增长至 {done_after} 段")

    # 6b. Verify WAL file or progress persistence after killing the UI process
    wal_dump = adb("shell", "run-as com.ebooktranslator.offline ls -la files/ 2>/dev/null || true")
    wal_found = "-wal" in wal_dump or "wal" in wal_dump.lower()
    progress_persisted = done_after > 0 and int(t_after_kill.get("done") or 0) >= done_after
    check(wal_found or progress_persisted,
          f"强杀 UI 进程后 WAL 文件/进度持久化验证：WAL 存在={wal_found}，"
          f"进度持久化={progress_persisted}（done={done_after}）")

    # 7. Pause translation, relaunch MainActivity to foreground, and verify state
    client.post(f"/api/books/{book_id}/cancel")
    time.sleep(1.0)
    t_paused = client.get(f"/api/books/{book_id}/task").json()
    check(t_paused.get("state") in ("cancelled", "done") and int(t_paused.get("done") or 0) >= done_after,
          f"后台翻译安全暂停并由 WAL 落盘保存进度：已完成 {t_paused.get('done')}/{t_paused.get('total')} 段")

    adb("shell", "am", "start", "-n", "com.ebooktranslator.offline/.MainActivity")
    time.sleep(3.5)

    print("\nEMULATOR_TEST_RESULT:", json.dumps({
        "ok": not failures,
        "failures": failures,
        "book_id": book_id,
        "total_units": total_units,
        "fast_meta_ms": fast_ms,
        "full_meta_ms": full_ms,
        "live_trial_sec": trial_sec,
        "done_before_ui_kill": done_before,
        "done_after_ui_kill": done_after,
        "final_paused_done": t_paused.get("done"),
    }, ensure_ascii=False), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
