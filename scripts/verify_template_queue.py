"""Persistent template-learning queue with time/token estimates."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-queue-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402

FAILURES: list[str] = []
client = TestClient(app, base_url="http://127.0.0.1")
ZH = ("第一章\n\n商品首先是一个外界的对象，一个靠自己的属性来满足人的某种需要的物。\n\n"
      "第二章\n\n交换价值首先表现为一种使用价值同另一种使用价值相交换的量的关系。").encode("utf-8")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def wait_done(timeout: float = 30.0) -> list[dict]:
    end = time.time() + timeout
    while time.time() < end:
        items = client.get("/api/template-studio/queue").json()["items"]
        if items and all(x["status"] in ("done", "failed", "cancelled") for x in items):
            return items
        time.sleep(0.3)
    return client.get("/api/template-studio/queue").json()["items"]


def main() -> int:
    src = Path(tempfile.mkdtemp(prefix="et-queue-src-")) / "original.epub"
    build(src)
    orig = src.read_bytes()

    print("---------- 1. 入队与估算 ----------")
    files = [("references", ("zh1.txt", ZH, "text/plain")),
             ("originals", ("orig.epub", orig, "application/epub+zip"))]
    groups = [{"name": "第一组", "references": [0], "originals": [0]}]
    r1 = client.post("/api/template-studio/queue", files=files,
                     data={"groups": json.dumps(groups), "name": "待办一",
                           "use_model": "true"})
    check(r1.status_code == 200, f"入队接口成功：{r1.text[:160]}")
    job1 = (r1.json() or {}).get("job") or {}
    est1 = job1.get("estimate") or {}
    check(est1.get("seconds", 0) > 0 and est1.get("tokens", 0) > 0,
          f"返回预计时间与 token：{est1}")
    check(est1.get("use_model") is True and est1.get("books") == 2,
          "估算记录组数与书目")
    check(est1.get("model_pairs", 0) <= 32 and est1.get("seconds", 9999) < 300,
          "标准预估按实际抽样 32 对而非整本长度计算")

    files2 = [("references", ("zh2.txt", ZH, "text/plain")),
              ("originals", ("orig2.epub", orig, "application/epub+zip"))]
    r2 = client.post("/api/template-studio/queue", files=files2,
                     data={"groups": json.dumps([{"name": "第二组", "references": [0], "originals": [0]}]),
                           "name": "待办二", "use_model": "false"})
    check(r2.status_code == 200, "上一轮未完成时可继续入队")
    job2 = (r2.json() or {}).get("job") or {}
    check((job2.get("estimate") or {}).get("tokens") == 0, "本地归纳显示 0 token")

    print("---------- 2. 顺序完成 ----------")
    items = wait_done()
    check(len(items) == 2, f"队列保留两项（{len(items)}）")
    by_name = {x.get("name"): x for x in items}
    check(by_name.get("待办一", {}).get("status") == "done", "第一项完成")
    check(by_name.get("待办二", {}).get("status") == "done", "第二项完成")
    check(by_name.get("待办一", {}).get("session_id")
          and by_name.get("待办二", {}).get("session_id"), "两项都有分析结果")
    check(by_name.get("待办一", {}).get("elapsed", 0) >= 0, "记录实际耗时")
    sid = by_name["待办一"]["session_id"]
    check(client.get(f"/api/template-studio/{sid}").status_code == 200,
          "完成后可载入分析结果")

    saved = client.post(f"/api/template-studio/{sid}/save",
                        json={"name": "隐藏已完成待办", "kind": "custom"})
    check(saved.status_code == 200, "已完成学习可以保存为模板")
    visible_ids = [x.get("id") for x in client.get("/api/template-studio/queue").json()["items"]]
    check(by_name["待办一"].get("id") not in visible_ids,
          "保存到模板后已完成待办从队列隐藏")
    target_tid = saved.json().get("template_id")
    sid2 = by_name["待办二"].get("session_id")
    merged = client.post(f"/api/template-studio/{sid2}/merge",
                         json={"template_id": target_tid})
    check(merged.status_code == 200, "分析结果可合并到已有模板")
    after_merge = client.get("/api/template-studio/queue").json()["items"]
    row2 = next((x for x in after_merge if x.get("id") == by_name["待办二"].get("id")), {})
    check(bool(row2) and target_tid in (row2.get("merged_template_ids") or []),
          "合并到已有模板后分析结果保留在队列，可继续合并其他模板")

    print("---------- 2b. 待办需要开始按钮 ----------")
    draft = client.post("/api/template-studio/queue",
                        files=files2,
                        data={"groups": json.dumps([{"name": "等待开始", "references": [0], "originals": [0]}]),
                              "name": "待办三", "use_model": "false", "autostart": "false"})
    draft_job = (draft.json() or {}).get("job") or {}
    check(draft.status_code == 200 and draft_job.get("status") == "draft",
          "新待办默认停在「待开始」")
    time.sleep(0.6)
    pending = client.get("/api/template-studio/queue").json()["items"]
    check(any(x.get("id") == draft_job.get("id") and x.get("status") == "draft"
              for x in pending), "未点开始前不会自动学习")
    started = client.post("/api/template-studio/queue/start")
    check(started.status_code == 200 and started.json().get("started", 0) >= 1,
          "开始按钮把待办转入队列")
    wait_done()
    done = client.get("/api/template-studio/queue").json()["items"]
    check(any(x.get("id") == draft_job.get("id") and x.get("status") == "done"
              for x in done), "开始后待办完成")
    check(all(0 <= x.get("progress", 0) <= 100 for x in done),
          "进度值在 0–100 之间")

    print("---------- 3. 取消/错误保护 ----------")
    only_zh = client.post("/api/template-studio/queue",
                          files=[("references", ("zh-only.txt", ZH, "text/plain"))],
                          data={"groups": json.dumps([{"references": [0], "originals": []}]),
                                "name": "只学中译本", "use_model": "false"})
    check(only_zh.status_code == 200, "没有原版时按只学中译本入队")
    only_job = (only_zh.json() or {}).get("job") or {}
    check(only_job.get("estimate") and only_job["estimate"].get("pairs") == 0,
          "只学中译本估算记录 0 个配对")
    missing = client.delete("/api/template-studio/queue/no-such-job")
    check(missing.status_code == 400, "取消不存在的任务返回错误")

    print("---------- 3b. 已取消记录可删除 ----------")
    cancel_draft = client.post("/api/template-studio/queue", files=files2,
                               data={"groups": json.dumps([{"name": "取消后删除", "references": [0], "originals": [0]}]),
                                     "name": "取消后删除", "use_model": "false", "autostart": "false"})
    cancel_job = (cancel_draft.json() or {}).get("job") or {}
    cid = cancel_job.get("id")
    cancelled = client.delete(f"/api/template-studio/queue/{cid}")
    check(cancelled.status_code == 200
          and (cancelled.json().get("job") or {}).get("status") == "cancelled",
          "待办先正常取消")
    record = client.delete(f"/api/template-studio/queue/{cid}/record")
    check(record.status_code == 200, f"已取消记录可删除：{record.text[:120]}")
    ids_after = [x.get("id") for x in client.get("/api/template-studio/queue").json()["items"]]
    check(cid not in ids_after, "删除后队列不再包含该记录")

    protected = client.post("/api/template-studio/queue", files=files2,
                            data={"groups": json.dumps([{"name": "未取消保护", "references": [0], "originals": [0]}]),
                                  "name": "未取消保护", "use_model": "false", "autostart": "false"})
    protected_id = ((protected.json() or {}).get("job") or {}).get("id")
    blocked = client.delete(f"/api/template-studio/queue/{protected_id}/record")
    check(blocked.status_code == 400, "未取消的待办不能删除")
    client.delete(f"/api/template-studio/queue/{protected_id}")

    print("---------- 3c. 学习深度 ----------")
    for depth in ("quick", "deep"):
        lr = client.post("/api/template-studio/queue", files=files2,
                         data={"groups": json.dumps([{"name": depth, "references": [0], "originals": [0]}]),
                               "name": "深度测试 " + depth, "use_model": "false",
                               "autostart": "false", "learn_level": depth})
        lj = (lr.json() or {}).get("job") or {}
        check(lr.status_code == 200 and lj.get("learn_level") == depth,
              f"队列记录学习深度 {depth}")
        check((lj.get("estimate") or {}).get("level") == depth,
              f"估算记录学习深度 {depth}")
        client.delete(f"/api/template-studio/queue/{lj.get('id')}")
        client.delete(f"/api/template-studio/queue/{lj.get('id')}/record")

    print("---------- 4. 界面 ----------")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="queueList"', 'id="btnQueueRefresh"', 'id="learnEstimate"',
                  'id="btnQueueStart"', 'id="learnLevel"',
                  'id="parMergeTarget"', 'id="btnParMerge"', 'id="btnLearnCurrent"',
                  '保存为新模板后自动隐藏；合并到已有模板会保留', '进行合并', '保存为新模板'):
        check(token in html, f"界面包含 {token}")
    for token in ("function loadQueue", "/api/template-studio/queue",
                  "fmtDuration", "fmtTokens", "renderLearnEstimate",
                  "qdelete", "/record", "LEARN_LEVEL_LABEL", "learn_level", "mergeStudioSession"):
        check(token in js, f"前端包含 {token}")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "queue / estimates / sequential / UI"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
