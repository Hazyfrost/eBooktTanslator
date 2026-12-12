from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EPUB = Path(r"c:\Users\Chirnelle\Downloads\Communist Manifesto (Marx, Engels) (z-library.sk, 1lib.sk, z-lib.sk).epub")


def load_deepseek_key() -> str:
    env_file = Path.home() / ".deepseek_env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DEEPSEEK_API_KEY="):
                return line.split("=", 1)[1].strip()
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def main() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="et_cm_bench_"))
    os.environ["ET_DATA_DIR"] = str(tmp_dir)
    os.environ["ET_MOBILE"] = "1"
    os.environ["ET_LLM_MOCK"] = "0"

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from app import connections, store
    from app.pipeline import Pipeline, import_book

    key = load_deepseek_key()
    assert key, "DEEPSEEK_API_KEY not found"
    connections.save({
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": key,
        "model": "deepseek-chat",
        "mock": False,
        "timeout": 45,
    })

    t0 = time.perf_counter()
    ms, _meta = import_book(EPUB)
    t_imp = time.perf_counter() - t0
    print(f"[IMPORT] book_id={ms.book_id}, units={len(ms.all_units())}, time={t_imp:.2f}s", flush=True)

    cfg = store.load_settings(ms.book_id)
    cfg.image_confirmed = True
    store.save_settings(ms.book_id, cfg)
    print(f"[SETTINGS] concurrency={cfg.concurrency}, checkpoint={cfg.checkpoint_units}, "
          f"context_mode={cfg.context_mode}, names_web_fallback={cfg.names_web_fallback}, "
          f"pack_short={getattr(cfg, 'pack_short_units', None)}", flush=True)

    # Cold Pipeline open benchmark
    tp0 = time.perf_counter()
    pipe = Pipeline(ms.book_id)
    print(f"[OPEN] Cold Pipeline() init took {(time.perf_counter() - tp0)*1000:.1f}ms", flush=True)

    stage_times: dict[str, float] = {}
    last_stage = ""
    last_t = time.perf_counter()
    last_print = 0.0

    def on_progress(task: dict) -> None:
        nonlocal last_stage, last_t, last_print
        now = time.perf_counter()
        st = str(task.get("stage") or "")
        if st != last_stage:
            if last_stage:
                stage_times[last_stage] = stage_times.get(last_stage, 0.0) + (now - last_t)
            print(f"[STAGE] -> {st}: {task.get('message')} (done={task.get('done')}/{task.get('total')})", flush=True)
            last_stage = st
            last_t = now
        elif now - last_print >= 5.0:
            print(f"  [PROG] {st} done={task.get('done')}/{task.get('total')} "
                  f"overall={task.get('overall_done')}/{task.get('overall_total')} "
                  f"msg={task.get('message')}", flush=True)
            last_print = now

    t_run0 = time.perf_counter()
    result = pipe.run_full(resume=True, progress=on_progress)
    now = time.perf_counter()
    if last_stage:
        stage_times[last_stage] = stage_times.get(last_stage, 0.0) + (now - last_t)
    total_sec = now - t_run0

    report = store.read_json(store.p_report(ms.book_id), {})
    print("\n=== BENCHMARK SUMMARY ===")
    print(f"Data dir: {tmp_dir}")
    print(f"Total elapsed: {total_sec:.2f}s | State: {result.get('state')} | Done: {result.get('done')}/{result.get('total')} | Failures: {len(result.get('failures') or [])}")
    print("Stage breakdown (wall sec):", {k: round(v, 2) for k, v in stage_times.items()})
    print("Speed diagnostics:", json.dumps(report.get("speed_diagnostics", {}), ensure_ascii=False, indent=2))
    print("Usage:", json.dumps(result.get("usage", {}), ensure_ascii=False, indent=2))
    print("QA checks summary:", json.dumps({k: v for k, v in report.items() if k not in ("speed_diagnostics", "last_run", "items", "issues")}, ensure_ascii=False, indent=2)[:1500])


if __name__ == "__main__":
    main()
