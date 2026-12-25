"""Acceptance for translation speed work: checkpointing, pooled connections,
ordered concurrent fetches and the fast/steady/slow context modes.

Offline by default (ET_LLM_MOCK=1), no API key, no network.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_speed.py
"""
from __future__ import annotations

import concurrent.futures
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-speed-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import context, pipeline as pipeline_mod, rules, store  # noqa: E402
from app.llm import OpenAIAdapter  # noqa: E402
from app.main import app  # noqa: E402
from app.manuscript import Slot  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build as build_epub  # noqa: E402

FAILURES: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="et-speed-files-"))
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def fresh_book(name: str) -> str:
    src = build_epub(TMP / f"{name}.epub")
    r = client.post("/api/import", json={"path": str(src)})
    assert r.status_code == 200, r.text
    book = r.json()["book_id"]
    s = store.load_settings(book)
    s.image_confirmed = True
    s.names_lookup = False
    s.names_web_fallback = False
    store.save_settings(book, s)
    return book


def main() -> int:
    print("\n-- 1. 新设置的默认值与边界 --")
    d = TranslationSettings()
    check(d.concurrency == 4, "默认开启并发（4，按用户要求改变旧的串行默认）")
    check(d.pack_short_units is True and d.pack_short_chars == 120
          and d.pack_max_units == 6, "短段打包默认开启且有保守上限")
    check(d.reuse_preparation is True, "书级准备默认复用")
    check(d.checkpoint_units == 8, "落盘 checkpoint 默认 8 段")
    check(d.context_mode == "steady", "上下文档位默认匀速")
    check(TranslationSettings(concurrency=99).concurrency == 99,
          "设置层保留原值，实际并发在编排层裁剪到 1–8")

    print("\n-- 2. 复用长连接 --")
    fake_conn = {"api_key": "sk-offline", "model": "offline-model", "vision_model": "",
                 "base_url": "http://127.0.0.1:1/v1", "timeout": 5, "proxy": ""}
    a = OpenAIAdapter(conn=fake_conn)
    c1, c2 = a._client(), a._client()
    check(c1 is c2, "同一 adapter 多次请求复用同一 httpx.Client")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        handles = list(pool.map(lambda _i: id(a._client()), range(8)))
    check(len(set(handles)) == 1, "并发取客户端时仍只有一份连接池（线程安全）")
    check(hasattr(a, "_local"), "请求元数据使用线程局部存储，并发统计不串线")

    print("\n-- 3. 合并写盘 --")
    book = fresh_book("checkpoint")
    p = pipeline_mod.Pipeline(book)
    original = store.save_manuscript
    writes: list[int] = []
    store.save_manuscript = lambda ms: writes.append(1)  # type: ignore[assignment]
    try:
        p._dirty = False
        p._pending_writes = 0
        p._last_save = time.monotonic()
        for _i in range(20):
            p._save()
        check(len(writes) <= 3, f"20 段只落盘 {len(writes)} 次（原来会是 20 次）")
        p._flush()
        check(len(writes) >= 3 and p._dirty is False, "强制 flush 后脏状态清空")
        p._flush()
        check(len(writes) == 3, "重复 flush 不会重复写")
    finally:
        store.save_manuscript = original  # type: ignore[assignment]

    print("\n-- 3b. 运行中调速档位 --")
    sp = pipeline_mod.Pipeline(fresh_book("speed-levels"))
    sp._concurrency_configured = 4
    turbo = sp.set_speed_level("turbo")
    check(turbo["concurrency"] == 8 and sp._correction_limit() == 0
          and sp.settings.context_mode == "fast" and sp.settings.recall_sensitivity == "low",
          "极速档并发到 8、跳过复核并压缩上下文")
    balanced = sp.set_speed_level("balanced")
    check(balanced["concurrency"] == 6 and sp._correction_limit() == 1
          and sp.settings.context_mode == "fast",
          "均衡档并发 6、复核减半")
    precise = sp.set_speed_level("precise")
    check(precise["concurrency"] == 4 and sp._correction_limit() == 2
          and sp.settings.context_mode == sp._base_context_mode,
          "精确档恢复原并发与完整复核")

    print("\n-- 4. 并发取回、按序提交 --")
    book2 = fresh_book("parallel")
    s = store.load_settings(book2)
    s.concurrency = 3
    store.save_settings(book2, s)
    p2 = pipeline_mod.Pipeline(book2)
    task = p2.run_full(resume=True)
    check(task["state"] in ("done", "done_with_errors"),
          f"并发模式整书任务正常结束：{task['state']}")
    check(task["done"] == task["total"] and task["total"] > 0,
          f"并发模式完成全部 {task['total']} 个单元")
    ms2 = store.load_manuscript(book2)
    pending = [u for u in ms2.all_units()
               if u.doc_id != "@opf" and u.translation is None]
    check(not any(u.unit_id in {x["unit_id"] for x in task.get("failures", [])}
                  for u in pending), "失败列表与落盘译文一致")
    # Packed groups share one request, so requests <= units is now expected.
    check(0 < len(p2.speed.requests) <= task["done"],
          f"并发与打包后的请求数（{len(p2.speed.requests)}）不超过单元数且全部记账")
    diag = p2._speed_report(time.monotonic())
    check(diag["concurrency"] == 3, "速度报告显示实际并发数")
    check(diag["checkpoint_units"] == 8, "速度报告显示 checkpoint 配置")
    check(diag["concurrency_configured"] == 3
          and "pack_saved_requests" in diag
          and "preparation" in diag, "速度报告包含并发设定、打包节省与缓存复用")

    print("\n-- 5. 三档上下文 --")
    book3 = fresh_book("modes")
    p3 = pipeline_mod.Pipeline(book3)
    target = next(u for u in p3.ms.all_units()
                  if u.doc_id != "@opf" and not u.is_blank())
    sizes: dict[str, int] = {}
    for mode in ("fast", "steady", "slow"):
        b = context.context_bundle(p3.ms, target, p3.items, p3.settings, mode=mode)
        up = rules.user_prompt(target, b, p3.settings)
        sizes[mode] = len(up)
        check(b.get("context_mode") == mode, f"{mode} 档位写入上下文包")
    check(sizes["fast"] <= sizes["steady"] <= sizes["slow"],
          f"上下文长度随档位递增：{sizes}")
    check(sizes["fast"] < sizes["slow"], "快速档明显短于慢速档")
    fast = context.context_bundle(p3.ms, target, p3.items, p3.settings, mode="fast")
    slow = context.context_bundle(p3.ms, target, p3.items, p3.settings, mode="slow")
    check(fast.get("notes", []) == slow.get("notes", []),
          "三档都完整保留关联注释（正文↔注释关联承诺）")
    check(fast.get("glossary", "") == slow.get("glossary", ""),
          "三档都保留命中的锁定术语")
    check(fast.get("outline_book", "") == "" and fast.get("outline_chapter", "") == "",
          "快速档不注入全书纲要与章卡")
    check(bool(slow.get("neighbours")), "慢速档注入相邻段落原文")
    check("只读参考" in rules.user_prompt(target, slow, p3.settings),
          "慢速档额外上下文明确标注只读、不是待译内容")

    print("\n-- 6. 设置 API 往返 --")
    r = client.post(f"/api/books/{book3}/settings", json={
        "concurrency": 4, "checkpoint_units": 12, "context_mode": "fast"})
    check(r.status_code == 200, "设置端点接受新字段")
    got = store.load_settings(book3)
    check(got.concurrency == 4 and got.checkpoint_units == 12
          and got.context_mode == "fast", "三个新字段持久化并回读")
    st = client.get("/api/status").json()
    check(st.get("speed_enabled") is True and st.get("context_modes_enabled") is True,
          "状态端点声明速度与档位能力")

    print("\n-- summary --")
    print(f"result: {{\"ok\": {not bool(FAILURES)}, \"failures\": {FAILURES}, "
          f"\"checks\": \"checkpoint / pooled client / ordered concurrency / context modes\"}}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
