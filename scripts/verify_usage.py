"""Token ledger, cost windows, hourly/daily series and status-bar wiring."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-usage-"))))

from fastapi.testclient import TestClient  # noqa: E402

from app import config, store, usage  # noqa: E402
from app.main import app  # noqa: E402

FAILURES: list[str] = []
client = TestClient(app, base_url="http://127.0.0.1")


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    project = config.DATA_DIR / "projects" / "legacy-book"
    project.mkdir(parents=True)
    store.save_json(project / "manuscript.json", {
        "usage": {"tokens_in": 1000, "tokens_out": 200, "cost_usd": 0.012,
                  "requests": 2}})
    store.save_json(project / "settings.json", {"model": "legacy-model"})
    old = time.time() - 7200
    os.utime(project / "manuscript.json", (old, old))

    print("---------- 1. 历史用量基线 ----------")
    s = usage.summary()
    check(s["total_tokens"] == 1200, f"历史用量进入累计：{s['total_tokens']}")
    check(abs(s["total_cost_usd"] - 0.012) < 1e-9, "历史成本进入累计")
    check(s["events"] == 1, "基线只写一次")

    print("---------- 2. 新请求与窗口 ----------")
    row = usage.record(300, 100, model="test-model", purpose="translate", book_id="legacy-book")
    check(row is not None and row.get("model") == "test-model"
          and row.get("tokens_total") == 400, "调用记录写入实际模型与 token 数")
    s2 = usage.summary()
    check(s2["total_tokens"] == 1600, "新请求累计叠加")
    check(s2["total_cost_usd"] > 0.012, "新请求按当前价格计费")
    check(s2["windows"]["hour"]["tokens"] == 400, "最近一小时只统计新请求")
    check(s2["rate_tokens_per_min"] > 0, "五分钟速率可计算")
    check(any(k == "test-model" for k in s2["by_model"]), "按模型汇总存在")
    check(s2["by_model"].get("test-model", {}).get("cost_usd", 0) > 0,
          "按模型累计费用")
    # Seed marker prevents a second copy of legacy usage.
    s3 = usage.summary()
    check(s3["total_tokens"] == 1600, "重复读取不会重复计入历史")

    print("---------- 3. 小时/天与指标 ----------")
    hour = usage.series("hour", "tokens")
    day = usage.series("day", "cost")
    rate = usage.series("hour", "rate")
    check(len(hour["labels"]) == 24 and len(hour["values"]) == 24, "小时图 24 个桶")
    check(len(day["labels"]) == 30 and len(day["values"]) == 30, "按天图 30 个桶")
    check(sum(hour["values"]) >= 400, "小时图包含新请求")
    check(rate["unit"] == "tok/分", "速率单位正确")

    print("---------- 4. API 与状态栏 ----------")
    r = client.get("/api/usage", params={"interval": "hour", "metric": "tokens"})
    check(r.status_code == 200 and "summary" in r.json(), "用量接口可用")
    check(client.get("/api/usage", params={"interval": "day", "metric": "cost"}).status_code == 200,
          "按天/花费接口可用")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    for token in ('id="statusbar"', 'id="sbModel"', 'id="sbTask"', 'id="sbRate"',
                  'id="sbTokens"', 'id="usageChart"', 'id="usageHour"', 'id="usageDay"',
                  'id="usageModels"'):
        check(token in html, f"界面包含 {token}")
    for token in ("function renderStatusBar", "function loadUsage",
                  "function renderUsageChart", "/api/usage"):
        check(token in js, f"前端包含 {token}")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "seed / ledger / windows / series / api / ui"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
